"""Opt-in schema7 sequential text and one registered synthetic attachment case.

Both executors retain the shared process lock and the global FIFO head. A file
draft still blocks ordinary questions. Attachment conversations require /new
unless the separate, exact completed-task follow-up capability is enabled.
This module never starts a service, renews a policy or selects a browser file.
"""
import json
from pathlib import Path
import time
import uuid

from .attachment_acceptance import AttachmentAcceptanceRepository, load_case, case_profile
from .attachment_formats import TXT, PDF, PNG
from .attachment_acceptance_gateway import AcceptanceOwnerService
from .attachment_commands import AttachmentCommandRouter
from .attachment_lifecycle import AttachmentLifecycle
from .attachment_notices import load_task as attachment_task, hold, RUNNING_PHASES
from .attachment_repository import object_json, require, submission_savepoint
from .config import FeishuConfig
from .domain import BridgeError
from .feishu import Gateway
from .lock import ProcessLock
from .owner_text_gateway7 import (OwnerTextGatewayStore7, OwnerTextService7,
    existing_text_context, require_text_topic, text_route)
from .owner_text_schema7 import OwnerTextHost7, OwnerTextStore7
from .poe_test import fingerprint
from .poe_text import load_text_policy
from . import attachment_followup
from .attachment_followup_host import AttachmentFollowupHost

MODE = 'POE_OWNER_MIXED'
EXECUTOR = 'browser_owner_mixed'
HELP = ('本人文字与合成附件：同一网关按顺序处理。普通文字使用原有次数；'
        '附件限本机登记的一批TXT和一道问题。先/new，再/files new；按/files help收件、核对并提交。'
        '附件草稿期间普通问题暂停；附件话题默认先/new再发文字。'
        '本机明确启用的已完成附件话题可纯文字追问，沿用原附件参数。'
        '先停止当前执行器，再连接对应文字或附件执行器。未知结果不会自动重试。')


def mixed_case_profile(case):
    profile = case_profile(case)
    require(profile in (TXT, PDF, PNG), 'ATTACHMENT_MIXED_FORMAT_UNAVAILABLE')
    return profile


def mixed_health(health):
    return (health.get('mode') == MODE and health.get('executor') == EXECUTOR
        and health.get('schema7_owner_mixed') is True
        and all(health.get(key) is True for key in ('owner_text_enabled', 'poe_send_enabled',
            'attachment_acceptance_enabled', 'poe_attachment_upload_support')))


def typed_task(c, row):
    """Resolve persisted task type and original route before any recovery writes."""
    require(row is not None, 'MIXED_TASK_TYPE_REQUIRED')
    snapshot = object_json(row['snapshot'], 'MIXED_TASK_TYPE_REQUIRED')
    attached = c.execute('SELECT 1 FROM attachment_upload_jobs WHERE task_id=?', (row['id'],)).fetchone()
    if attached or snapshot.get('mode') == 'poe_owner_attachment_preview':
        loaded = attachment_task(c, row['id'])
        if row['state'] == 'RUNNING':
            require(loaded[1]['phase'] in RUNNING_PHASES, 'MIXED_TASK_STATE_CHANGED')
        return 'attachment', loaded
    task = text_route(c, row)
    job = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (row['id'],)).fetchone()
    grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (snapshot.get('grant_id'),)).fetchone()
    session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?', (snapshot.get('session_id'),)).fetchone()
    require(job is not None and grant is not None and session is not None
        and job['grant_id'] == grant['id'] and job['session_id'] == session['id']
        and row['scope'] == session['scope'] == grant['scope']
        and snapshot.get('policy_hash') == grant['policy_hash']
        and 1 <= job['ordinal'] <= grant['used'] <= grant['max_messages'], 'MIXED_TEXT_BINDING_CHANGED')
    return 'text', task


def active_tasks(c):
    return [(row, *typed_task(c, row)) for row in c.execute(
        "SELECT * FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW') ORDER BY created,id").fetchall()]


def retire_running(store, c, *, expired_only=False):
    store.require_transaction(c)
    loaded = active_tasks(c)  # Validate the whole mixed set before changing either type.
    retired = 0
    now = time.time()
    for row, kind, detail in loaded:
        if row['state'] != 'RUNNING' or expired_only and (row['lease_until'] is None or row['lease_until'] >= now):
            continue
        if kind == 'attachment':
            hold(store, c, detail, 'MIXED_EXECUTION_EXPIRED' if expired_only else 'MIXED_PROCESS_STOPPED', source='attachment_lifecycle')
        else:
            code = 'MIXED_EXECUTION_EXPIRED' if expired_only else 'MIXED_PROCESS_STOPPED'
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (row['id'],))
            store.emit(c, 'poe-text-paused:'+row['id']+':'+row['lease'], row['scope'],
                detail['snapshot']['reply_chat_id'], 'Poe 问答已暂停：'+code+'。请查看网页和 /status 核对；不会自动重发。')
        retired += 1
    return retired


class MixedStartupRecovery:
    def __init__(self, store):
        require(isinstance(store, OwnerTextGatewayStore7), 'MIXED_STORE_REQUIRED')
        self.store = store

    def retire(self, *, gateway_lock=None, executor_lock=None):
        lifecycle = AttachmentLifecycle(self.store)
        lifecycle._locks(gateway_lock, executor_lock)
        with self.store.transaction() as c:
            with submission_savepoint(c):
                retired = retire_running(self.store, c)
                lifecycle._locks(gateway_lock, executor_lock)
        return {'retired':retired, 'poe_resubmitted':False, 'quota_restored':False}


class MixedTextStore7(OwnerTextStore7):
    def claim(self, seconds=180, validator=None):
        require(type(seconds) is int and seconds == 180 and callable(validator), 'SCHEMA7_TEXT_VALIDATOR_REQUIRED')
        with self.transaction() as c:
            validator(c)
            retire_running(self, c, expired_only=True)
            loaded = active_tasks(c)
            if any(row['state'] in ('RUNNING','NEEDS_REVIEW') for row, _, _ in loaded): return None
            if not loaded or loaded[0][1] != 'text': return None
            row, _, task = loaded[0]
            self._task_validator(c, task)
            lease = uuid.uuid4().hex
            until = time.time()+seconds
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?", (lease,until,row['id']))
            return {**task, 'state':'RUNNING', 'lease':lease, 'lease_until':until}


class MixedTextHost7(AttachmentFollowupHost, OwnerTextHost7):
    _runtime_compatible = staticmethod(mixed_health)
    attachment_refresh_supported = True

    def _open_store(self, path):
        return MixedTextStore7(path, task_validator=self._validate_task)

    def _context(self, c):
        result = super()._context(c)
        health = json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
        case, checksum = load_case(self.root)
        require(checksum == health.get('attachment_acceptance_case')
            and case['scope'] == self.policy['scope'] and case['grant_id'] == self.policy['grant_id']
            and case['policy_sha256'] == fingerprint(self.policy), 'MIXED_CASE_CHANGED')
        return result

    def _validate_task(self, c, task):
        result = super()._validate_task(c, task)
        if 'attachment_followup' in task['snapshot']:
            if task['snapshot']['attachment_followup'].get('format') == 'attachment_text_followup_v2':
                require(getattr(self, 'attachment_refresh_capable', False), 'POE_TEXT_EXTENSION_UPDATE_REQUIRED')
            attachment_followup.validate_task(c, self.root, self.policy, task)
        else:
            require_text_topic(c, task['snapshot']['session_id'])
        return result


class MixedAttachmentRepository(AttachmentAcceptanceRepository):
    _runtime_compatible = staticmethod(mixed_health)

    def __init__(self, store, drafts):
        super().__init__(store, drafts)
        require(drafts.profile == mixed_case_profile(self.case), 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')

    def _job(self, c, task_id):
        result = super()._job(c, task_id)
        if result[3]['state'] == 'QUEUED':
            loaded = active_tasks(c)
            queued = [row for row, _, _ in loaded if row['state'] == 'QUEUED']
            require(queued and queued[0]['id'] == task_id, 'MIXED_FIFO_HEAD_REQUIRED')
        return result


class MixedOwnerService(AcceptanceOwnerService, OwnerTextService7):
    def _act(self, c, msg, p):
        text = msg.text.strip() if msg.kind == 'text' else ''
        if text in ('/help','/poe','设置'):
            require(msg.source_kind in (None,'text'), 'POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE')
            label = {TXT:'一批TXT', PDF:'单份PDF', PNG:'单张PNG'}[self.repository.drafts.profile]
            return {'ok':True, 'text':HELP.replace('一批TXT', label)}
        if msg.kind != 'text' or text.startswith('/files'):
            return super()._act(c, msg, p)
        if text and not text.startswith('/'):
            current = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (p['scope'],)).fetchone()
            attached = c.execute('SELECT 1 FROM poe_text_jobs j JOIN attachment_upload_jobs a ON a.task_id=j.task_id '
                'WHERE j.session_id=?', (current['session_id'],)).fetchone()
            if attached:
                return attachment_followup.enqueue(self, c, msg, p, current['session_id'])
        result = OwnerTextService7._act(self, c, msg, p)
        if result.get('ok') and text == '/new':
            result = {**result, 'text':'已开始新话题。可发送普通文字，或/files new创建本机登记的合成附件批次。'}
        if result.get('ok') and text == '/settings':
            value = json.loads(result['text'])
            value.update(mode=MODE, schema7_owner_mixed=True, attachment_mode=True,
                owner_text_enabled=True, poe_attachment_upload_enabled=True,
                attachment_topic_text_followup=attachment_followup.current_enabled(c,
                    self.repository.root, self.policy),
                case_id=self.repository.case['case_id'], max_case_questions=1,
                attachment_file_profile=self.repository.drafts.profile)
            result = {**result, 'text':json.dumps(value, ensure_ascii=False)}
        return result


class MixedOwnerGateway(Gateway):
    def __init__(self, store, catalog, config, transport, *, resource_source,
                 gateway_lock=None, executor_lock=None):
        require(isinstance(store, OwnerTextGatewayStore7) and resource_source is not None, 'MIXED_STORE_REQUIRED')
        self._mixed_root = Path(store.path).resolve().parent.parent
        case, self._case_sha256 = load_case(self._mixed_root)
        self._file_profile = mixed_case_profile(case)
        self._gateway_lock = gateway_lock
        lifecycle = AttachmentLifecycle(store)
        lifecycle._locks(gateway_lock, executor_lock)
        self.retirement = MixedStartupRecovery(store).retire(gateway_lock=gateway_lock, executor_lock=executor_lock)
        with store.transaction() as c:
            policy, owner, _ = existing_text_context(store, c)
            require(policy['v'] == 1, 'POE_MULTI_TEXT_PLAIN_GATEWAY_REQUIRED')
            require(type(config) is FeishuConfig and config.app_id == owner['app_id']
                and config.tenant_key == owner['tenant_key'] and config.allowed == [owner], 'MIXED_OWNER_CHANGED')
            active_tasks(c)
        require(case['scope'] == policy['scope'] and case['grant_id'] == policy['grant_id']
            and case['policy_sha256'] == fingerprint(policy), 'MIXED_CASE_CHANGED')
        super().__init__(store,catalog,config,transport,executor='browser_text',poe_policy=policy,
            parameters_enabled=True,attachment_drafts=True,resource_source=resource_source,
            file_profile=self._file_profile)
        self.repository = MixedAttachmentRepository(store,self.attachment_drafts)
        owner_service = MixedOwnerService(store,catalog,config.allowed,policy,parameters_enabled=True,
            attachment_drafts=self.attachment_drafts)
        owner_service.repository = self.repository
        self.service = AttachmentCommandRouter(self.repository,owner_service)
        self._identity = {'run_id':self._health['run_id'],'app_id':config.app_id,'poe_policy_hash':fingerprint(policy)}
        self.save_health()

    def save_health(self):
        require(type(self._gateway_lock) is ProcessLock and self._gateway_lock.file is not None
            and not self._gateway_lock.file.closed
            and self._gateway_lock.path.resolve() == self._mixed_root/'.local/gateway.lock', 'MIXED_GATEWAY_LOCK_REQUIRED')
        with self._health_lock:
            running = self._health['gateway'] == self._health['worker'] == 'running'
            if running:
                # Validate the frozen identity before distinguishing an expected
                # deadline from changed or invalid authorization. Native admission
                # still uses the non-expired loaders.
                policy, _ = load_text_policy(self._mixed_root,self._identity['app_id'],allow_expired=True)
                case, checksum = load_case(self._mixed_root,allow_expired=True)
                require(checksum == self._case_sha256 and fingerprint(policy) == self._identity['poe_policy_hash'], 'MIXED_CASE_CHANGED')
                if time.time() >= min(policy['expires_at'],case['expires_at']):
                    raise BridgeError('MIXED_AUTHORIZATION_EXPIRED')
            value = {**self._health,**self._identity,'heartbeat':time.time(),'mode':MODE,'executor':EXECUTOR,
                'schema7_owner_mixed':True,'owner_text_enabled':running,'poe_send_enabled':running,
                'attachment_acceptance_enabled':running,'attachment_acceptance_case':self._case_sha256,
                'poe_attachment_upload_support':running,'attachment_transfer_preview':False,
                'attachment_drafts_local_only':True,'text_post_support':True,'parameter_support':True,
                'attachment_file_profile':self._file_profile}
        self.store.set_health(value)
