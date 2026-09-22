"""Explicit schema7 text mode. No migration, grant creation or file receiver."""
import json
import math
from pathlib import Path
import time

from .attachment_lifecycle import AttachmentLifecycle
from .attachment_store import AttachmentStore7, require
from .config import FeishuConfig
from .domain import BridgeError, Scope
from .feishu import Gateway
from .lock import ProcessLock
from .owner_text_schema7 import OwnerTextHost7, OwnerTextStore7
from .poe_parameters import load_saved
from .poe_test import fingerprint
from .poe_text import MODE, OwnerTextService, load_text_policy


def existing_text_context(store, c):
    """Validate existing identity/budget/topic without silently initializing them."""
    rows = c.execute('SELECT * FROM principals').fetchall()
    require(len(rows) == 1, 'SCHEMA7_TEXT_OWNER_CHANGED')
    principal = rows[0]
    root = Path(store.path).resolve().parent.parent
    policy, owner = load_text_policy(root, principal['app_id'])
    require(policy['scope'] == principal['scope'] and
            all(principal[k] == owner[k] for k in ('app_id','tenant_key','user_id')) and
            Scope(principal['app_id'], principal['tenant_key'], principal['user_id'], principal['chat_id']).key() == policy['scope'],
            'SCHEMA7_TEXT_OWNER_CHANGED')
    grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (policy['grant_id'],)).fetchone()
    require(grant is not None and grant['scope'] == policy['scope'] and grant['policy_hash'] == fingerprint(policy)
            and grant['max_messages'] == policy['max_messages'] and 0 <= grant['used'] <= grant['max_messages'],
            'SCHEMA7_TEXT_EXISTING_GRANT_REQUIRED')
    topic = c.execute('SELECT s.* FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id '
                      'WHERE k.scope=?', (policy['scope'],)).fetchone()
    require(topic is not None and topic['scope'] == policy['scope'], 'SCHEMA7_TEXT_EXISTING_TOPIC_REQUIRED')
    load_saved(c, policy['scope'])
    return policy, owner, grant


def text_route(c, row):
    task = OwnerTextStore7._text_task(c, row)
    snapshot = task['snapshot']
    p = c.execute('SELECT * FROM principals WHERE scope=?', (task['scope'],)).fetchone()
    require(p is not None and p['chat_id'] == snapshot.get('reply_chat_id') and
            all(p[k] == snapshot.get(k) for k in ('app_id','tenant_key','user_id')) and
            Scope(p['app_id'],p['tenant_key'],p['user_id'],p['chat_id']).key() == task['scope'],
            'SCHEMA7_TEXT_OWNER_CHANGED')
    return task


def check_text_work(c):
    require(c.execute("SELECT 1 FROM attachment_drafts WHERE state IN ('OPEN','BLOCKED','SEALED') LIMIT 1").fetchone() is None,
            'SCHEMA7_TEXT_ATTACHMENTS_PENDING')
    rows = c.execute("SELECT * FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW') ORDER BY created,id").fetchall()
    # Check the entire set before recovering anything; never skip mixed work.
    for row in rows: text_route(c, row)


def check_text_outbox(c, scope):
    """Only this already validated principal's original replies may be drained."""
    owner = c.execute('SELECT chat_id FROM principals WHERE scope=?', (scope,)).fetchone()
    require(owner is not None, 'SCHEMA7_TEXT_OWNER_CHANGED')
    replies = c.execute("SELECT scope,chat_id FROM outbox WHERE state IN "
                        "('PENDING','SENDING','DELIVERY_UNKNOWN')").fetchall()
    require(all(row['scope'] == scope and row['chat_id'] == owner['chat_id'] for row in replies),
            'SCHEMA7_TEXT_OUTBOX_TARGET_CHANGED')
    return len(replies)


def require_text_topic(c, session_id):
    require(c.execute('SELECT 1 FROM poe_text_jobs t JOIN attachment_upload_jobs a ON a.task_id=t.task_id '
                      'WHERE t.session_id=? LIMIT 1', (session_id,)).fetchone() is None,
            'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')


class OwnerTextGatewayStore7(AttachmentStore7):
    # Gateway may cancel typed, unclaimed text; execution remains Native-only.
    def cancel_queued(self, c, task_id, scope):
        text_route(c, c.execute('SELECT * FROM tasks WHERE id=? AND scope=?', (task_id,scope)).fetchone())
        from .store import Store
        return Store.cancel_queued(self, c, task_id, scope)


class TextStartupRecovery7:
    def __init__(self, store):
        require(isinstance(store, OwnerTextGatewayStore7), 'SCHEMA7_TEXT_STORE_REQUIRED')
        self.store = store

    def retire(self, *, gateway_lock=None, executor_lock=None):
        AttachmentLifecycle(self.store)._locks(gateway_lock, executor_lock)
        with self.store.transaction() as c:
            rows = c.execute("SELECT * FROM tasks WHERE state='RUNNING' ORDER BY created,id").fetchall()
            tasks = [text_route(c, row) for row in rows]
            for task in tasks:
                c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (task['id'],))
                self.store.emit(c, 'poe-text-paused:'+task['id']+':'+task['lease'], task['scope'],
                    task['snapshot']['reply_chat_id'],
                    'Poe 问答已暂停：SCHEMA7_TEXT_PROCESS_STOPPED。请查看网页和 /status 核对；不会自动重发。')
            AttachmentLifecycle(self.store)._locks(gateway_lock, executor_lock)
        return {'retired':len(tasks), 'poe_resubmitted':False, 'quota_restored':False}


class OwnerTextService7(OwnerTextService):
    def _act(self, c, msg, p):
        if msg.kind == 'text' and msg.text.strip() and not msg.text.strip().startswith('/') and msg.text.strip() != '设置':
            current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (p['scope'],)).fetchone()
            require_text_topic(c, current['session_id'])
        result = super()._act(c, msg, p)
        if msg.kind == 'text' and msg.text.strip() == '/settings' and result.get('ok'):
            value = json.loads(result['text'])
            value.update(schema7_owner_text=True, attachment_mode=False, poe_attachment_upload_enabled=False)
            result = {**result, 'text':json.dumps(value, ensure_ascii=False)}
        return result


class OwnerTextGateway7(Gateway):
    def __init__(self, store, catalog, config, transport, *, resource_source=None, gateway_lock=None, executor_lock=None):
        require(isinstance(store, OwnerTextGatewayStore7) and resource_source is None, 'SCHEMA7_TEXT_STORE_REQUIRED')
        lifecycle = AttachmentLifecycle(store)
        lifecycle._locks(gateway_lock, executor_lock)
        require(type(config) is FeishuConfig, 'SCHEMA7_TEXT_OWNER_CHANGED')
        self._text_root = Path(store.path).resolve().parent.parent
        self._gateway_lock = gateway_lock
        with store.transaction() as c:
            policy, owner, _ = existing_text_context(store, c)
            require(config.app_id == owner['app_id'] and config.allowed == [owner] and config.tenant_key == owner['tenant_key'],
                    'SCHEMA7_TEXT_OWNER_CHANGED')
            check_text_work(c)
            check_text_outbox(c, policy['scope'])
        self.retirement = TextStartupRecovery7(store).retire(gateway_lock=gateway_lock, executor_lock=executor_lock)
        super().__init__(store, catalog, config, transport, executor='browser_text', poe_policy=policy, parameters_enabled=True)
        self.service = OwnerTextService7(store, catalog, config.allowed, policy, parameters_enabled=True)
        self._identity = {'run_id':self._health['run_id'], 'app_id':config.app_id, 'poe_policy_hash':fingerprint(policy)}
        self._authorization_expired = False
        lifecycle._locks(gateway_lock, executor_lock)
        self.save_health()

    def save_health(self):
        require(type(self._gateway_lock) is ProcessLock and self._gateway_lock.file is not None and
                not self._gateway_lock.file.closed and self._gateway_lock.path.resolve() == self._text_root/'.local/gateway.lock',
                'SCHEMA7_TEXT_GATEWAY_LOCK_REQUIRED')
        with self._health_lock:
            running = self._health['gateway'] == self._health['worker'] == 'running'
            if running:
                # Identify an unchanged deadline only after validating the full
                # policy. Admission elsewhere still rejects expired policies.
                policy, _ = load_text_policy(self._text_root, self._identity['app_id'], allow_expired=True)
                require(fingerprint(policy) == self._identity['poe_policy_hash'], 'POE_TEXT_GRANT_CHANGED')
                if time.time() >= policy['expires_at']:
                    self._authorization_expired = True
                    raise BridgeError('POE_TEXT_AUTHORIZATION_EXPIRED')
            value = {**self._health, **self._identity, 'heartbeat':time.time(), 'mode':MODE, 'executor':'browser_text',
                'schema7_owner_text':True, 'owner_text_enabled':running, 'poe_send_enabled':running,
                'text_post_support':True, 'parameter_support':True, 'attachment_drafts_local_only':False,
                'attachment_transfer_preview':False, 'attachment_acceptance_enabled':False,
                'poe_attachment_upload_support':False,
                'owner_text_stop_reason':('POE_TEXT_AUTHORIZATION_EXPIRED'
                    if not running and self._authorization_expired else None)}
        self.store.set_health(value)


class RuntimeOwnerTextHost7(OwnerTextHost7):
    def _disconnect_code(self, c, row):
        """Explain a proven expiry without using it as execution permission.

        Missing/changed evidence keeps the original disconnect diagnosis. The
        caller still preserves every submission phase and holds the task.
        """
        fallback = super()._disconnect_code(c, row)
        try:
            record = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
            health = json.loads(record[0]) if record else {}
            now = time.time()
            require(type(health) is dict and
                health.get('owner_text_stop_reason') == 'POE_TEXT_AUTHORIZATION_EXPIRED' and
                health.get('run_id') == self.run_id and self.run_id is not None and
                health.get('gateway') in ('stopping', 'stopped') and health.get('worker') == 'stopped' and
                type(health.get('heartbeat')) in (int, float) and math.isfinite(health['heartbeat']) and
                0 <= now - health['heartbeat'] < 15 and self._runtime_compatible(health) and
                health.get('schema7_owner_text') is True and health.get('owner_text_enabled') is False and
                health.get('poe_send_enabled') is False and health.get('poe_attachment_upload_support') is False,
                'EXPIRY_DIAGNOSTIC_UNVERIFIED')
            policy, owner = load_text_policy(self.root, health.get('app_id'), allow_expired=True)
            checksum = fingerprint(policy)
            task = text_route(c, row)
            snapshot = task['snapshot']
            grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (policy['grant_id'],)).fetchone()
            job = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (task['id'],)).fetchone()
            require(now >= policy['expires_at'] and checksum == fingerprint(self.policy) and
                checksum == health.get('poe_policy_hash') == snapshot.get('policy_hash') and
                snapshot.get('grant_id') == policy['grant_id'] and task['scope'] == policy['scope'] and
                all(snapshot.get(k) == owner[k] for k in ('app_id', 'tenant_key', 'user_id')) and
                grant is not None and grant['policy_hash'] == checksum and grant['scope'] == policy['scope'] and
                grant['max_messages'] == policy['max_messages'] and
                job is not None and job['grant_id'] == policy['grant_id'] and
                job['session_id'] == snapshot.get('session_id') and
                1 <= job['ordinal'] <= grant['used'] <= grant['max_messages'],
                'EXPIRY_DIAGNOSTIC_UNVERIFIED')
            return 'POE_TEXT_AUTHORIZATION_EXPIRED'
        except (BridgeError, ValueError, TypeError, KeyError, OverflowError):
            return fallback

    def _hello(self, *, capable=False):
        reply = super()._hello(capable=capable)
        # A successful hello owns the exclusive Native lock. Any earlier
        # RUNNING task is orphaned; retain it for review, never resume it here.
        with self.store.transaction() as c:
            self._context(c)
            check_text_work(c)
            rows = c.execute("SELECT * FROM tasks WHERE state='RUNNING' ORDER BY created,id").fetchall()
            tasks = [text_route(c, row) for row in rows]
            for task in tasks: self._validate_task(c, task)
            for task in tasks:
                c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (task['id'],))
                self.store.emit(c, 'poe-text-paused:' + task['id'] + ':' + task['lease'], task['scope'],
                    task['snapshot']['reply_chat_id'],
                    'Poe 问答已暂停：SCHEMA7_TEXT_NATIVE_INTERRUPTED。请查看网页和 /status 核对；不会自动重发。')
        return reply

    def _context(self, c):
        row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        health = json.loads(row[0]) if row else {}
        require(health.get('schema7_owner_text') is True and health.get('owner_text_enabled') is True
                and health.get('poe_send_enabled') is True and health.get('poe_attachment_upload_support') is False,
                'SCHEMA7_TEXT_GATEWAY_REQUIRED')
        return super()._context(c)

    def _validate_task(self, c, task):
        result = super()._validate_task(c, task)
        require_text_topic(c, task['snapshot']['session_id'])
        return result
