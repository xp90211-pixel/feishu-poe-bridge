"""Explicit idle-refresh transactions. No browser launch, upload or question.

One origin can have one intent. Native observations remain unusable until the
exact development command's successful receipt is committed in the control DB.
"""
import argparse
from contextlib import closing, ExitStack
import json
from pathlib import Path
import sqlite3
import time
import uuid

from . import attachment_followup as followup
from . import attachment_refresh_records as records
from . import attachment_refresh_review as review
from .attachment_lifecycle import AttachmentLifecycle
from .attachment_repository import require
from .attachment_store import AttachmentStore7
from .domain import BridgeError, Scope
from .extension_dev import validate_report
from .lock import ProcessLock
from .owner_text_gateway7 import OwnerTextGatewayStore7, existing_text_context

ACTION = 'inspect-attachment-refresh'
PAGE_CODE = 'ATTACHMENT_REFRESH_PAGE_RECORDED'


def source_version():
    return json.loads((Path(__file__).resolve().parents[1] / 'extension/manifest.json').read_text(encoding='utf-8'))['version']


def control_read(root, instance_id, *, command_id=None):
    """Read an existing control DB; never initialize it or turn a session on."""
    require(records.matches(records.UUID, instance_id), 'ATTACHMENT_REFRESH_INSTANCE_INVALID')
    path = Path(root).absolute() / '.local/extension-dev/control.sqlite3'
    identity = AttachmentStore7._path_signature(path)
    with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)) as c:
        c.row_factory = sqlite3.Row
        c.execute('PRAGMA query_only=ON')
        c.execute('BEGIN')
        row = c.execute('SELECT * FROM clients WHERE id=?', (instance_id,)).fetchone()
        session = c.execute('SELECT * FROM sessions WHERE client_id=?', (instance_id,)).fetchone()
        now = time.time()
        require(row is not None and 0 <= now - row['seen'] <= 90 and
                session is not None and session['expires'] > now, 'ATTACHMENT_REFRESH_CONTROL_SESSION_REQUIRED')
        client = dict(row)
        client['report'] = json.loads(client['report'])
        validate_report(client['report'])
        require(client['report']['control_version'] in (5, 6) and client['report']['poe_permission'] is True and
                client['report']['manifest_version'] == client['report']['background_version'] == source_version(),
                'ATTACHMENT_REFRESH_EXTENSION_UPDATE_REQUIRED')
        command = None
        if command_id is not None:
            require(records.matches(records.UUID, command_id), 'ATTACHMENT_REFRESH_COMMAND_INVALID')
            row = c.execute('SELECT * FROM commands WHERE id=?', (command_id,)).fetchone()
            require(row is not None and row['client_id'] == instance_id and row['boot_id'] == client['boot_id'] and
                    row['deadline'] > now, 'ATTACHMENT_REFRESH_COMMAND_CHANGED')
            command = dict(row)
            command['params'] = json.loads(command['params'])
            command['result'] = json.loads(command['result']) if command['result'] is not None else None
        require(AttachmentStore7._path_signature(path) == identity, 'ATTACHMENT_REFRESH_CONTROL_CHANGED')
        return client, command


def _current(store, c, root, intent):
    now_ms = int(time.time() * 1000)
    require(now_ms < intent['expires_ms'], 'ATTACHMENT_REFRESH_EXPIRED')
    hashes = review._config_hashes(root)
    value = review._review(store, c, root, intent['origin_task_id'], pending_refresh_id=intent['refresh_id'])
    require(review._config_hashes(root) == hashes, 'ATTACHMENT_REFRESH_CONFIG_CHANGED')
    value['config_sha256'] = hashes
    require(value == intent['review'], 'ATTACHMENT_REFRESH_LOCAL_STATE_CHANGED')
    require(int(time.time() * 1000) < min(intent['expires_ms'], int(value['expires_at'] * 1000)),
            'ATTACHMENT_REFRESH_EXPIRED')
    return value


def _command(root, intent, command_id, state):
    client, command = control_read(root, intent['instance_id'], command_id=command_id)
    require(client['boot_id'] == intent['boot_id'] and client['extension_id'] == intent['extension_id'] and
            command['action'] == ACTION and command['params'] == records.command_params(intent) and
            command['state'] == state, 'ATTACHMENT_REFRESH_COMMAND_CHANGED')
    if state == 'DISPATCHED':
        require(command['result'] is None, 'ATTACHMENT_REFRESH_COMMAND_CHANGED')
    else:
        require(command['result'] == {'ok': True, 'code': PAGE_CODE}, 'ATTACHMENT_REFRESH_COMMAND_UNCONFIRMED')
    return command


class RefreshTransactions:
    def __init__(self, root, gateway_lock, executor_lock):
        self.root = Path(root).absolute()
        self.store = OwnerTextGatewayStore7(self.root / '.local/state.sqlite3')
        self.gateway_lock, self.executor_lock = gateway_lock, executor_lock
        self.locks()

    def locks(self):
        AttachmentLifecycle(self.store)._locks(self.gateway_lock, self.executor_lock)

    def prepare(self, task_id, instance_id, expected_review_sha256):
        self.locks()
        require(records.matches(records.HEX32, task_id) and records.matches(records.HEX64, expected_review_sha256),
                'ATTACHMENT_REFRESH_REQUEST_INVALID')
        client, _ = control_read(self.root, instance_id)
        require(client['report']['business_busy'] is False and client['report']['owner_state'] in ('stopped', 'completed', 'failed'),
                'ATTACHMENT_REFRESH_EXECUTOR_BUSY')
        with self.store.transaction() as c:
            self.store.require_transaction(c)
            require(records.read(c, task_id) is None, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
            hashes = review._config_hashes(self.root)
            value = review._review(self.store, c, self.root, task_id)
            require(review._config_hashes(self.root) == hashes, 'ATTACHMENT_REFRESH_CONFIG_CHANGED')
            value['config_sha256'] = hashes
            require(records.digest(value) == expected_review_sha256, 'ATTACHMENT_REFRESH_LOCAL_STATE_CHANGED')
            now_ms = int(time.time() * 1000)
            intent = dict(format=records.FORMAT, refresh_id=uuid.uuid4().hex, origin_task_id=task_id,
                created_ms=now_ms, expires_ms=min(now_ms + 90000, int(value['expires_at'] * 1000)),
                instance_id=instance_id, boot_id=client['boot_id'], extension_id=client['extension_id'],
                source_version=source_version(), review=value, review_sha256=expected_review_sha256)
            records.append(c, 'INTENT', intent)
            self.locks()
        return {'ok': True, 'code': 'ATTACHMENT_REFRESH_INTENT_RECORDED', 'params': records.command_params(intent),
                'expires_ms': intent['expires_ms'], 'poe_send_enabled': False, 'file_selection_enabled': False,
                'quota_changed': False, 'automatic_retry': False}

    def _pending(self, c, task_id, refresh_id):
        self.store.require_transaction(c)
        stages = records.read(c, task_id)
        require(stages is not None and stages['INTENT']['refresh_id'] == refresh_id,
                'ATTACHMENT_REFRESH_INTENT_REQUIRED')
        require('ACTIVE' not in stages and 'CLOSED' not in stages, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
        _current(self.store, c, self.root, stages['INTENT'])
        return stages

    def page_job(self, task_id, refresh_id, command_id, extension_id):
        self.locks()
        with self.store.transaction() as c:
            stages = self._pending(c, task_id, refresh_id)
            require('OBSERVED' not in stages, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
            intent = stages['INTENT']
            require(extension_id == intent['extension_id'], 'ATTACHMENT_REFRESH_EXTENSION_CHANGED')
            _command(self.root, intent, command_id, 'DISPATCHED')
            policy, _, _ = existing_text_context(self.store, c)
            gate, origin, history = followup.context(c, self.root, policy, pending_refresh_id=refresh_id)
            args = {'task_id': refresh_id, 'question': 'Inspect completed attachment history only.',
                    'target_url': origin['chat_url'], 'history': history,
                    'attachment_followup': followup.make_link(gate, origin, history, origin['session_id'])}
            self.locks()
            return {'refresh_id': refresh_id, 'origin_task_id': task_id, 'command_id': command_id,
                    'expires_ms': intent['expires_ms'], 'review_sha256': intent['review_sha256'],
                    'tab_id': origin['tab_id'], 'old_document_id': origin['document_id'], 'args': args}

    def observe(self, task_id, refresh_id, command_id, observation):
        self.locks()
        require(records.exact(observation, ('document_id', 'frame_id', 'tab_id', 'target_url',
                                           'history_hash', 'empty_draft', 'attachment_evidence')),
                'ATTACHMENT_REFRESH_PAGE_EVIDENCE_INVALID')
        with self.store.transaction() as c:
            stages = self._pending(c, task_id, refresh_id)
            require('OBSERVED' not in stages, 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
            intent = stages['INTENT']
            _command(self.root, intent, command_id, 'DISPATCHED')
            value = {'format': records.FORMAT, 'refresh_id': refresh_id, 'origin_task_id': task_id,
                     'intent_sha256': records.digest(intent), 'command_id': command_id,
                     'observed_ms': int(time.time() * 1000), **observation}
            records.append(c, 'OBSERVED', value)
            self.locks()
        return {'ok': True, 'code': PAGE_CODE, 'poe_send_enabled': False, 'file_selection_enabled': False,
                'refresh_resume_enabled': False, 'automatic_retry': False}

    def activate(self, task_id, refresh_id, command_id):
        self.locks()
        with self.store.transaction() as c:
            stages = self._pending(c, task_id, refresh_id)
            require('OBSERVED' in stages and stages['OBSERVED']['command_id'] == command_id,
                    'ATTACHMENT_REFRESH_PAGE_EVIDENCE_REQUIRED')
            intent = stages['INTENT']
            receipt = _command(self.root, intent, command_id, 'DONE')
            value = dict(format=records.FORMAT, refresh_id=refresh_id, origin_task_id=task_id,
                         intent_sha256=records.digest(intent), observation_sha256=records.digest(stages['OBSERVED']),
                         activated_ms=int(time.time() * 1000), command_receipt=receipt)
            records.append(c, 'ACTIVE', value)
            self.locks()
        return {'ok': True, 'code': 'ATTACHMENT_REFRESH_BINDING_ACTIVE', 'refresh_id': refresh_id,
                'document_id': stages['OBSERVED']['document_id'], 'new_tasks_only': True,
                'poe_send_enabled': False, 'file_selection_enabled': False, 'quota_changed': False,
                'automatic_retry': False}

    def close_unconfirmed(self, task_id, refresh_id, reason):
        self.locks()
        with self.store.transaction() as c:
            self.store.require_transaction(c)
            stages = records.read(c, task_id)
            require(stages is not None and stages['INTENT']['refresh_id'] == refresh_id and
                    'ACTIVE' not in stages and 'CLOSED' not in stages, 'ATTACHMENT_REFRESH_CLOSE_REJECTED')
            intent = stages['INTENT']
            principals = c.execute('SELECT * FROM principals').fetchall()
            require(len(principals) == 1, 'ATTACHMENT_REFRESH_OWNER_CHANGED')
            principal = principals[0]
            scope = Scope(*(principal[k] for k in ('app_id', 'tenant_key', 'user_id', 'chat_id')))
            require(scope.key() == principal['scope'] == intent['review']['scope'], 'ATTACHMENT_REFRESH_OWNER_CHANGED')
            access = self.root / '.local/access.json'
            identity = AttachmentStore7._path_signature(access)
            with access.open('rb') as stream:
                raw = stream.read(65537)
            require(len(raw) <= 65536 and records.sha256(raw) == intent['review']['config_sha256']['access.json'] and
                    AttachmentStore7._path_signature(access) == identity, 'ATTACHMENT_REFRESH_OWNER_CHANGED')
            value = dict(format=records.FORMAT, refresh_id=refresh_id, origin_task_id=task_id,
                         intent_sha256=records.digest(intent),
                         observation_sha256=records.digest(stages['OBSERVED']) if 'OBSERVED' in stages else None,
                         closed_ms=int(time.time() * 1000), decision='close-without-retry', reason=reason)
            records.append(c, 'CLOSED', value)
            self.locks()
        return {'ok': True, 'code': 'ATTACHMENT_REFRESH_CLOSED_UNCONFIRMED', 'quota_changed': False,
                'poe_send_enabled': False, 'file_selection_enabled': False, 'automatic_retry': False}


def validate_start_target(root, params, instance_id=None):
    records.validate_params(params)
    store = OwnerTextGatewayStore7(Path(root) / '.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON')
        c.execute('BEGIN')
        stages = records.read(c, params['origin_task_id'])
        require(stages is not None and tuple(stages) == ('INTENT',), 'ATTACHMENT_REFRESH_ALREADY_RECORDED')
        intent = stages['INTENT']
        require(params == records.command_params(intent) and (instance_id is None or intent['instance_id'] == instance_id),
                'ATTACHMENT_REFRESH_REQUEST_CHANGED')
        _current(store, c, Path(root), intent)
        return intent


def main(argv=None):
    parser = argparse.ArgumentParser(description='One explicit idle attachment refresh; no upload, question, renewal or retry.')
    parser.add_argument('mode', choices=('prepare', 'activate', 'close-without-retry'))
    parser.add_argument('--root', type=Path, required=True)
    parser.add_argument('--task-id', required=True)
    parser.add_argument('--instance-id')
    parser.add_argument('--review-sha256')
    parser.add_argument('--refresh-id')
    parser.add_argument('--command-id')
    parser.add_argument('--reason')
    args = parser.parse_args(argv)
    try:
        required = {'prepare': ('instance_id', 'review_sha256'),
                    'activate': ('refresh_id', 'command_id'),
                    'close-without-retry': ('refresh_id', 'reason')}[args.mode]
        optional = ('instance_id', 'review_sha256', 'refresh_id', 'command_id', 'reason')
        require(all(getattr(args, k) is not None for k in required) and
                all(getattr(args, k) is None for k in optional if k not in required),
                'ATTACHMENT_REFRESH_REQUEST_INVALID')
        # Validate the existing database before lock construction can create a directory.
        OwnerTextGatewayStore7(args.root / '.local/state.sqlite3')
        with ExitStack() as stack:
            gateway = stack.enter_context(ProcessLock(args.root / '.local/gateway.lock'))
            executor = stack.enter_context(ProcessLock(args.root / '.local/browser-executor.lock'))
            tx = RefreshTransactions(args.root, gateway, executor)
            if args.mode == 'prepare':
                value = tx.prepare(args.task_id, args.instance_id, args.review_sha256)
            elif args.mode == 'activate':
                value = tx.activate(args.task_id, args.refresh_id, args.command_id)
            else:
                value = tx.close_unconfirmed(args.task_id, args.refresh_id, args.reason)
        print(json.dumps(value, ensure_ascii=False)); return 0
    except BridgeError as exc:
        code = exc.code
    except (OSError, ValueError, TypeError, KeyError, IndexError, RecursionError, sqlite3.Error):
        code = 'ATTACHMENT_REFRESH_OPERATION_FAILED'
    print(json.dumps({'ok': False, 'code': code, 'automatic_retry': False, 'poe_send_enabled': False})); return 1


if __name__ == '__main__':
    raise SystemExit(main())
