"""Transactional attachment job core; no implicit migration or activation.

Only offline tests install PREVIEW_SCHEMA. The live gateway cannot activate this
repository: it does not advertise the required executor/mode. The opt-in
acceptance entry additionally binds schema7, one frozen case and the owner policy.
"""
from contextlib import contextmanager, closing
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .attachment_binding import BINDING_FIELDS, FrozenAttachmentBatch, GuardedAttachmentTransfer
from .attachment_migration import SCHEMA_7_SQL
from . import attachment_notices as notices
from .attachment_transfer import canonical, sha256
from .domain import BridgeError, Incoming, Scope
from .lock import ProcessLock
from .feishu_files import FILE_LIMIT, validate_text_file
from .attachment_formats import validate_file
from .poe_parameters import load_saved
from .poe_test import BOT, CHAT, DOCUMENT, ENTRY, fingerprint
from .poe_text import load_text_policy, history_hash, history_valid, TURN_LIMIT

MODE = 'POE_ATTACHMENT_REPOSITORY_PREVIEW'
EXECUTOR = 'browser_attachment_repository_preview'
PREVIEW_SCHEMA = SCHEMA_7_SQL  # Tests may still install the tables without marking schema7.


def require(value, code):
    if not value:
        raise BridgeError(code)


def hex_id(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{32}', value) is not None


def milliseconds(value):
    require(type(value) in (float, int) and math.isfinite(value) and 0 < value < 2**43,
            'ATTACHMENT_TIME_INVALID')
    return int(value * 1000)


def object_json(value, code):
    try:
        require(type(value) is str and len(value) <= 16000, code)
        result = json.loads(value)
        require(type(result) is dict, code)
        return result
    except (ValueError, TypeError):
        raise BridgeError(code) from None


def submission_hash(msg, upload_grant_id):
    require(type(msg) is Incoming and msg.kind == 'text' and msg.source_kind in (None, 'text')
            and type(msg.message_id) is str and re.fullmatch('[A-Za-z0-9_-]{1,256}', msg.message_id)
            and hex_id(upload_grant_id) and msg.text == '/files send ' + upload_grant_id
            and msg.input_error is None and msg.file_reference is None and msg.reply_to is None,
            'ATTACHMENT_SUBMISSION_INVALID')
    return sha256(canonical({'scope': msg.scope.key(), 'message_id': msg.message_id,
                            'upload_grant_id': upload_grant_id, 'text': msg.text}))


@contextmanager
def submission_savepoint(c):
    # Names contain only a fixed prefix and a locally generated hexadecimal ID.
    name = 'attachment_' + uuid.uuid4().hex
    c.execute('SAVEPOINT ' + name)
    try:
        yield
        c.execute('RELEASE SAVEPOINT ' + name)
    except BaseException:
        c.execute('ROLLBACK TO SAVEPOINT ' + name)
        c.execute('RELEASE SAVEPOINT ' + name)
        raise


class AttachmentJobRepository:
    def __init__(self, store, drafts):
        self.store, self.drafts = store, drafts
        self.root = Path(store.path).resolve().parent.parent
        require(Path(store.path).resolve() == self.root / '.local/state.sqlite3'
                and drafts.store is store, 'ATTACHMENT_REPOSITORY_CONTEXT_INVALID')

    @staticmethod
    def _runtime_compatible(health):
        return health.get('executor') == EXECUTOR and health.get('mode') == MODE

    def _context(self, c):
        row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        try:
            health = json.loads(row[0]) if row else {}
            require(self._runtime_compatible(health)
                    and health.get('gateway') == 'running' and health.get('worker') == 'running'
                    and hex_id(health.get('run_id')), 'ATTACHMENT_PREVIEW_GATEWAY_REQUIRED')
            require(type(health.get('heartbeat')) in (int, float)
                    and 0 <= time.time() - health['heartbeat'] < 15, 'ATTACHMENT_GATEWAY_STALE')
            policy, owner = load_text_policy(self.root, health.get('app_id'))
            principal = c.execute('SELECT * FROM principals WHERE scope=?', (policy['scope'],)).fetchone()
            require(principal is not None and all(principal[k] == owner[k] for k in ('app_id', 'tenant_key', 'user_id'))
                    and Scope(principal['app_id'], principal['tenant_key'], principal['user_id'], principal['chat_id']).key() == policy['scope'],
                    'ATTACHMENT_OWNER_CHANGED')
            grant = c.execute('SELECT * FROM poe_text_grants WHERE id=?', (policy['grant_id'],)).fetchone()
            require(grant is not None and grant['scope'] == policy['scope']
                    and grant['policy_hash'] == fingerprint(policy) == health.get('poe_policy_hash')
                    and grant['max_messages'] == policy['max_messages']
                    and type(grant['used']) is int and 0 <= grant['used'] <= grant['max_messages'],
                    'ATTACHMENT_TEXT_GRANT_CHANGED')
            return health, policy, principal, grant
        except (ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, BridgeError): raise
            raise BridgeError('ATTACHMENT_REPOSITORY_CONTEXT_INVALID') from None

    def _sealed(self, c, draft_id, policy, *, current=False, read_files=False):
        require(hex_id(draft_id), 'ATTACHMENT_BATCH_INVALID')
        row = c.execute('SELECT * FROM attachment_drafts WHERE id=?', (draft_id,)).fetchone()
        require(row is not None and row['scope'] == policy['scope'] and row['state'] == 'SEALED'
                and type(row['manifest']) is str and len(row['manifest']) <= 16000,
                'ATTACHMENT_SEALED_BATCH_REQUIRED')
        try:
            manifest = json.loads(row['manifest'])
            batch = FrozenAttachmentBatch(manifest, confirmed_at_ms=milliseconds(row['confirmed_at']),
                                          expires_at_ms=milliseconds(row['expires_at']))
            require(manifest['draft_id'] == row['id'] and manifest['scope'] == row['scope']
                    and manifest['session_id'] == row['session_id'] and manifest['bot_id'] == row['bot_id']
                    and manifest['version'] == row['version'] and manifest['parameter_version'] == row['parameter_version']
                    and manifest['parameters'] == json.loads(row['parameters']) and manifest['question'] == row['question'],
                    'ATTACHMENT_SEALED_BATCH_CHANGED')
            require(milliseconds(time.time()) < min(batch.expires_at_ms, milliseconds(policy['expires_at'])),
                    'ATTACHMENT_BATCH_EXPIRED')
            session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?', (row['session_id'],)).fetchone()
            require(session is not None and session['scope'] == policy['scope'], 'ATTACHMENT_TOPIC_CHANGED')
            if current:
                topic = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (policy['scope'],)).fetchone()
                version, settings = load_saved(c, policy['scope'])
                require(topic is not None and topic[0] == row['session_id']
                        and version == row['parameter_version'] and settings == manifest['parameters'], 'ATTACHMENT_DRAFT_CONTEXT_CHANGED')
            rows = c.execute('SELECT id,name,size,sha256,mime,source_message_id,app_id,state FROM attachment_files '
                             'WHERE draft_id=? ORDER BY created,id', (draft_id,)).fetchall()
            actual = [{k: file[k] for k in ('id', 'name', 'size', 'sha256', 'mime', 'source_message_id')} for file in rows]
            require(actual == manifest['files'] and all(f['state'] == 'READY' and f['app_id'] == policy_owner_app(c, policy) for f in rows),
                    'ATTACHMENT_FILE_SET_CHANGED')
            if read_files:
                for file in actual:
                    data = self.read_file(file['id'])
                    require(len(data) == file['size'] and sha256(data) == file['sha256'], 'ATTACHMENT_CACHE_CHANGED')
            return batch, session
        except (ValueError, TypeError, KeyError) as exc:
            if isinstance(exc, BridgeError): raise
            raise BridgeError('ATTACHMENT_SEALED_BATCH_CHANGED') from None

    def read_file(self, file_id):
        try:
            with closing(self.store.connect()) as c:
                row = c.execute('SELECT name,mime,state FROM attachment_files WHERE id=?', (file_id,)).fetchone()
                require(row is not None and row['state'] == 'READY', 'ATTACHMENT_CACHE_UNAVAILABLE')
            with self.drafts._path(file_id).open('rb') as stream:
                data = stream.read(FILE_LIMIT + 1)
            require(validate_file(row['name'], data, profile=self.drafts.profile) == row['mime'],
                'ATTACHMENT_CACHE_CHANGED')
            return data
        except OSError:
            raise BridgeError('ATTACHMENT_CACHE_UNAVAILABLE') from None

    def approve(self, draft_id, reviewed_manifest_sha256, *, confirmed=False):
        """Only a future explicit upload confirmation may call this on live data."""
        require(confirmed is True, 'ATTACHMENT_UPLOAD_CONFIRMATION_REQUIRED')
        with self.store.transaction() as c:
            return self.approve_in_transaction(c,draft_id,reviewed_manifest_sha256,confirmed=confirmed)

    def approve_in_transaction(self,c,draft_id,reviewed_manifest_sha256,*,confirmed=False):
        self.require_transaction(c)
        require(confirmed is True,'ATTACHMENT_UPLOAD_CONFIRMATION_REQUIRED')
        with submission_savepoint(c):
            _, policy, _, _ = self._context(c)
            batch, _ = self._sealed(c, draft_id, policy, current=True, read_files=True)
            require(reviewed_manifest_sha256 == batch.manifest_sha256, 'ATTACHMENT_REVIEW_CHANGED')
            require(c.execute('SELECT 1 FROM attachment_upload_grants WHERE draft_id=?', (draft_id,)).fetchone() is None,
                    'ATTACHMENT_BATCH_ALREADY_AUTHORIZED')
            require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone() is None,
                    'ATTACHMENT_PENDING_WORK')
            now, grant_id = time.time(), uuid.uuid4().hex
            c.execute('INSERT INTO attachment_upload_grants(id,scope,draft_id,text_grant_id,policy_hash,manifest_sha256,created,expires) '
                      'VALUES(?,?,?,?,?,?,?,?)', (grant_id, policy['scope'], draft_id, policy['grant_id'], fingerprint(policy),
                      batch.manifest_sha256, now, min(now + 300, batch.expires_at_ms / 1000, policy['expires_at'])))
            return grant_id

    def _grant(self, c, grant_id, policy):
        require(hex_id(grant_id), 'ATTACHMENT_UPLOAD_GRANT_INVALID')
        row = c.execute('SELECT * FROM attachment_upload_grants WHERE id=?', (grant_id,)).fetchone()
        now = time.time()
        require(row is not None and row['scope'] == policy['scope'] and row['text_grant_id'] == policy['grant_id']
                and row['policy_hash'] == fingerprint(policy) and row['revoked'] == 0
                and all(type(row[k]) in (int, float) and math.isfinite(row[k]) for k in ('created', 'expires'))
                and 0 < row['created'] <= now + 5 and row['created'] < row['expires'] <= row['created'] + 300
                and row['expires'] <= policy['expires_at'], 'ATTACHMENT_UPLOAD_GRANT_INVALID')
        require(now < row['expires'], 'ATTACHMENT_UPLOAD_GRANT_EXPIRED')
        return row

    def enqueue(self, msg, upload_grant_id):
        with self.store.transaction() as c:
            return self.enqueue_in_transaction(c, msg, upload_grant_id)

    def require_transaction(self, c):
        require(isinstance(c, sqlite3.Connection) and c.in_transaction, 'ATTACHMENT_TRANSACTION_REQUIRED')
        databases = c.execute('PRAGMA database_list').fetchall()
        main = [r[2] for r in databases if r[1] == 'main']
        require(len(main) == 1 and Path(main[0]).resolve() == Path(self.store.path).resolve()
                and c.execute('PRAGMA foreign_keys').fetchone()[0] == 1,
                'ATTACHMENT_TRANSACTION_DATABASE_MISMATCH')

    def enqueue_in_transaction(self, c, msg, upload_grant_id):
        """Join the caller's transaction, never commit it or open another DB.

        Callers should use Store.transaction (BEGIN IMMEDIATE). The savepoint
        also removes partial writes if a caller catches an error and commits
        unrelated work. A durable acknowledgement must share this transaction.
        """
        self.require_transaction(c)
        request_hash = submission_hash(msg, upload_grant_id)
        with submission_savepoint(c):
            _, policy, owner, text_grant = self._context(c)
            require(msg.scope.key() == policy['scope'], 'ATTACHMENT_OWNER_CHANGED')
            old = c.execute('SELECT scope,receipt FROM inbound WHERE app_id=? AND message_id=?',
                            (msg.scope.app_id, msg.message_id)).fetchone()
            if old:
                receipt = json.loads(old['receipt'])
                job = c.execute('SELECT request_sha256 FROM attachment_upload_jobs WHERE task_id=?', (receipt.get('task_id'),)).fetchone()
                require(old['scope'] == policy['scope'] and job is not None and job[0] == request_hash,
                        'ATTACHMENT_SOURCE_MESSAGE_REUSED')
                return {**receipt, 'duplicate': True}
            grant = self._grant(c, upload_grant_id, policy)
            require(grant['consumed_task_id'] is None, 'ATTACHMENT_UPLOAD_GRANT_CONSUMED')
            batch, session = self._sealed(c, grant['draft_id'], policy, current=True, read_files=True)
            # Cache I/O may outlast a heartbeat or grant. Re-read external
            # authority and deadlines before any irreversible budget write.
            _, current_policy, _, _ = self._context(c)
            require(fingerprint(current_policy) == fingerprint(policy), 'ATTACHMENT_TEXT_GRANT_CHANGED')
            grant = self._grant(c, upload_grant_id, current_policy)
            require(milliseconds(time.time()) < batch.expires_at_ms, 'ATTACHMENT_BATCH_EXPIRED')
            require(batch.manifest_sha256 == grant['manifest_sha256'], 'ATTACHMENT_REVIEW_CHANGED')
            require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone() is None,
                    'ATTACHMENT_PENDING_WORK')
            require(text_grant['used'] < text_grant['max_messages'], 'ATTACHMENT_TEXT_BUDGET_EXHAUSTED')
            history = json.loads(session['history'])
            require(history_valid(history) and len(history) < TURN_LIMIT, 'ATTACHMENT_TOPIC_LIMIT')
            manifest, task_id = batch.manifest, uuid.uuid4().hex
            snapshot = {k: owner[k] for k in ('app_id', 'tenant_key', 'user_id')}
            snapshot.update(mode='poe_owner_attachment_preview', reply_chat_id=owner['chat_id'], source_message_id=msg.message_id,
                session_id=manifest['session_id'], bot={'id': BOT, 'label': BOT, 'adapter': 'poe_attachment_preview_v1', 'url': ENTRY},
                question=manifest['question'], settings=manifest['parameters'], config_version=manifest['parameter_version'],
                parameters_schema=1, attachments=manifest['files'], draft_id=manifest['draft_id'],
                manifest_sha256=batch.manifest_sha256, grant_id=policy['grant_id'], upload_grant_id=upload_grant_id,
                policy_hash=fingerprint(policy))
            now = time.time()
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'QUEUED',?,?)",
                      (task_id, policy['scope'], canonical(snapshot).decode(), now))
            c.execute('INSERT INTO poe_text_jobs(task_id,grant_id,ordinal,session_id) VALUES(?,?,?,?)',
                      (task_id, policy['grant_id'], text_grant['used'] + 1, session['id']))
            c.execute("INSERT INTO attachment_upload_jobs(task_id,upload_grant_id,request_sha256,snapshot_sha256,phase,updated) VALUES(?,?,?,?,'QUEUED',?)",
                      (task_id, upload_grant_id, request_hash, sha256(canonical(snapshot)), now))
            c.execute('UPDATE poe_text_grants SET used=used+1 WHERE id=?', (policy['grant_id'],))
            c.execute('UPDATE attachment_upload_grants SET consumed_task_id=? WHERE id=? AND consumed_task_id IS NULL', (task_id, upload_grant_id))
            receipt = {'ok': True, 'task_id': task_id, 'preview': True}
            c.execute('INSERT INTO inbound(app_id,message_id,scope,receipt) VALUES(?,?,?,?)',
                      (msg.scope.app_id, msg.message_id, policy['scope'], json.dumps(receipt)))
            return receipt

    def _job(self, c, task_id):
        health, policy, owner, text_grant = self._context(c)
        task = c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
        job = c.execute('SELECT * FROM attachment_upload_jobs WHERE task_id=?', (task_id,)).fetchone()
        require(task is not None and job is not None and task['scope'] == policy['scope'], 'ATTACHMENT_TASK_INVALID')
        snap = object_json(task['snapshot'], 'ATTACHMENT_TASK_CHANGED')
        require(sha256(canonical(snap)) == job['snapshot_sha256'] and snap.get('mode') == 'poe_owner_attachment_preview'
                and all(snap.get(k) == owner[k] for k in ('app_id', 'tenant_key', 'user_id'))
                and snap.get('reply_chat_id') == owner['chat_id'] and snap.get('parameters_schema') == 1
                and snap.get('bot') == {'id': BOT, 'label': BOT, 'adapter': 'poe_attachment_preview_v1', 'url': ENTRY},
                'ATTACHMENT_TASK_CHANGED')
        grant = self._grant(c, job['upload_grant_id'], policy)
        require(grant['consumed_task_id'] == task_id and snap.get('upload_grant_id') == grant['id']
                and snap.get('grant_id') == policy['grant_id'] and snap.get('policy_hash') == fingerprint(policy), 'ATTACHMENT_TASK_GRANT_CHANGED')
        batch, session = self._sealed(c, grant['draft_id'], policy)
        manifest = batch.manifest
        require(batch.manifest_sha256 == grant['manifest_sha256'] == snap.get('manifest_sha256')
                and snap.get('draft_id') == manifest['draft_id'] and snap.get('session_id') == manifest['session_id']
                and snap.get('question') == manifest['question'] and snap.get('attachments') == manifest['files']
                and snap.get('settings') == manifest['parameters'] and snap.get('config_version') == manifest['parameter_version'],
                'ATTACHMENT_TASK_BATCH_CHANGED')
        ordinal = c.execute('SELECT * FROM poe_text_jobs WHERE task_id=?', (task_id,)).fetchone()
        require(ordinal is not None and ordinal['grant_id'] == policy['grant_id'] and ordinal['session_id'] == session['id']
                and 1 <= ordinal['ordinal'] <= text_grant['used'], 'ATTACHMENT_TASK_ORDINAL_INVALID')
        return health, policy, grant, task, job, batch, session, ordinal

    def claim(self, task_id, *, run_id, native_session, tab_id, document_id, target_url, observed_history_sha256):
        require(hex_id(task_id) and hex_id(run_id) and hex_id(native_session) and type(tab_id) is int and 1 <= tab_id <= 2147483647
                and type(document_id) is str and DOCUMENT.fullmatch(document_id), 'ATTACHMENT_DOCUMENT_INVALID')
        with self.store.transaction() as c:
            health, policy, grant, task, job, batch, session, _ = self._job(c, task_id)
            require(run_id == health['run_id'], 'ATTACHMENT_GATEWAY_CHANGED')
            require(task['state'] == job['phase'] == 'QUEUED' and job['binding'] is None, 'ATTACHMENT_TASK_ALREADY_CLAIMED')
            require(c.execute("SELECT 1 FROM tasks WHERE state IN ('RUNNING','NEEDS_REVIEW')").fetchone() is None,
                    'ATTACHMENT_PENDING_WORK')
            history = json.loads(session['history'])
            require(history_valid(history) and len(history) < TURN_LIMIT
                    and target_url == (session['chat_url'] or ENTRY)
                    and ((not history and session['chat_url'] is None) or (history and type(session['chat_url']) is str and CHAT.fullmatch(session['chat_url'])))
                    and observed_history_sha256 == history_hash(history), 'ATTACHMENT_HISTORY_CHANGED')
            now, lease = time.time(), uuid.uuid4().hex
            lease_until = min(now + 180, grant['expires'], policy['expires_at'], batch.expires_at_ms / 1000)
            binding = {'mode': 'poe_attachment_upload_v1', 'scope': policy['scope'], 'text_grant_id': policy['grant_id'],
                'text_policy_sha256': fingerprint(policy), 'upload_grant_id': grant['id'], 'sealed_manifest_sha256': batch.manifest_sha256,
                'task_id': task_id, 'lease': lease, 'run_id': run_id, 'native_session': native_session,
                'tab_id': tab_id, 'document_id': document_id, 'target_url': target_url, 'history_sha256': observed_history_sha256,
                'policy_expires_ms': milliseconds(policy['expires_at']), 'upload_expires_ms': milliseconds(grant['expires']),
                'lease_expires_ms': milliseconds(lease_until)}
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?", (lease, lease_until, task_id))
            c.execute('UPDATE poe_text_jobs SET target_url=?,base_history=? WHERE task_id=?', (target_url, session['history'], task_id))
            c.execute("INSERT INTO poe_execution(task_id,phase,document_id,tab_id,updated) VALUES(?,'ATTACHMENT_BOUND',?,?,?)",
                      (task_id, document_id, tab_id, now))
            c.execute("UPDATE attachment_upload_jobs SET phase='BOUND',binding=?,updated=? WHERE task_id=?",
                      (canonical(binding).decode(), now, task_id))
            return {'task_id': task_id, 'lease': lease, 'run_id': run_id, 'native_session': native_session}

    def _bound(self, c, claim):
        require(type(claim) is dict and set(claim) == {'task_id', 'lease', 'run_id', 'native_session'}
                and all(hex_id(v) for v in claim.values()), 'ATTACHMENT_CLAIM_INVALID')
        rows = self._job(c, claim['task_id'])
        health, policy, grant, task, job, batch, session, ordinal = rows
        require(task['state'] == 'RUNNING' and task['lease'] == claim['lease']
                and time.time() < task['lease_until'], 'ATTACHMENT_LEASE_INVALID')
        binding = object_json(job['binding'], 'ATTACHMENT_BINDING_CHANGED')
        require(type(binding) is dict and set(binding) == BINDING_FIELDS
                and binding['mode'] == 'poe_attachment_upload_v1'
                and all(binding.get(k) == v for k, v in claim.items()) and binding['run_id'] == health['run_id']
                and binding['scope'] == policy['scope'] and binding['text_grant_id'] == policy['grant_id']
                and binding['text_policy_sha256'] == fingerprint(policy) and binding['upload_grant_id'] == grant['id']
                and binding['sealed_manifest_sha256'] == batch.manifest_sha256
                and binding['lease_expires_ms'] == milliseconds(task['lease_until'])
                and binding['policy_expires_ms'] == milliseconds(policy['expires_at'])
                and binding['upload_expires_ms'] == milliseconds(grant['expires']), 'ATTACHMENT_BINDING_CHANGED')
        require(ordinal['base_history'] == session['history'] and ordinal['target_url'] == binding['target_url']
                and binding['history_sha256'] == history_hash(json.loads(session['history'])), 'ATTACHMENT_HISTORY_CHANGED')
        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (claim['task_id'],)).fetchone()
        expected_phase = {'BOUND': 'ATTACHMENT_BOUND', 'TRANSFERRING': 'ATTACHMENT_TRANSFER',
                          'BYTES_TRANSFERRED': 'ATTACHMENT_BYTES_TRANSFERRED',
                          'UPLOAD_INTENT': 'ATTACHMENT_UPLOAD_INTENT',
                          'FILE_SELECTION_INTENT': 'ATTACHMENT_FILE_SELECTION_INTENT',
                          'FILE_CARDS_OBSERVED': 'ATTACHMENT_FILE_CARDS_OBSERVED',
                          'QUESTION_SUBMIT_INTENT': 'ATTACHMENT_QUESTION_SUBMIT_INTENT'}.get(job['phase'])
        require(proof is not None and expected_phase is not None and proof['phase'] == expected_phase
                and proof['tab_id'] == binding['tab_id'] and proof['document_id'] == binding['document_id']
                and all(proof[k] is None for k in ('chat_url','user_message_id','assistant_message_id','answer_hash')),
                'ATTACHMENT_EXECUTION_CHANGED')
        if job['phase'] in ('UPLOAD_INTENT', 'FILE_SELECTION_INTENT', 'FILE_CARDS_OBSERVED', 'QUESTION_SUBMIT_INTENT'):
            from .attachment_upload_intent import check_record
            check_record(c, rows, binding, proof)
        else:
            require(proof['permit'] is None and c.execute("SELECT 1 FROM review_audit WHERE "
                    "object_type='attachment_upload_intent' AND object_id=?",(task['id'],)).fetchone() is None,
                    'ATTACHMENT_UPLOAD_INTENT_STATE_CONFLICT')
        if job['phase'] in ('FILE_SELECTION_INTENT', 'FILE_CARDS_OBSERVED', 'QUESTION_SUBMIT_INTENT'):
            from .attachment_file_selection import check_selection_records
            check_selection_records(c, rows, binding, proof)
        else:
            require(c.execute('SELECT 1 FROM review_audit WHERE object_type IN (?,?) AND object_id=?',
                ('attachment_file_selection_intent', 'attachment_file_selection_result', task['id'])).fetchone() is None,
                'ATTACHMENT_SELECTION_STATE_CONFLICT')
        if job['phase'] == 'QUESTION_SUBMIT_INTENT':
            from .attachment_question_submit import check_submit_record
            check_submit_record(c, rows, binding, proof)
        else:
            require(c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                ('attachment_question_submit_intent', task['id'])).fetchone() is None,
                'ATTACHMENT_QUESTION_SUBMIT_STATE_CONFLICT')
        return rows, binding

    def authority(self, claim):
        with self.store.transaction() as c:
            rows, binding = self._bound(c, claim)
            health, _, _, _, job, _, _, _ = rows
            require(job['phase'] == 'TRANSFERRING', 'ATTACHMENT_TRANSFER_NOT_STARTED')
            return {'binding': binding, 'gateway_ready': True, 'heartbeat_ms': milliseconds(health['heartbeat']),
                    'owner_authorized': True, 'upload_authorized': True, 'grant_consumed': True,
                    'batch_state': 'SEALED', 'task_state': 'RUNNING', 'execution_phase': 'ATTACHMENT_TRANSFER', 'cancelled': False}

    def begin_transfer(self, claim):
        # Persist once before any bytes are read. A failure leaves review state;
        # another connection cannot construct a second sender for this lease.
        with self.store.transaction() as c:
            rows, _ = self._bound(c, claim)
            job, batch = rows[4], rows[5]
            require(job['phase'] == 'BOUND', 'ATTACHMENT_TRANSFER_ALREADY_STARTED')
            c.execute("UPDATE attachment_upload_jobs SET phase='TRANSFERRING',updated=? WHERE task_id=?", (time.time(), claim['task_id']))
            c.execute("UPDATE poe_execution SET phase='ATTACHMENT_TRANSFER',updated=? WHERE task_id=?", (time.time(), claim['task_id']))
        try:
            frozen_claim = dict(claim)
            guard = GuardedAttachmentTransfer(batch, load_authority=lambda: self.authority(frozen_claim), read_file=self.read_file)
            return RepositoryTransfer(self, frozen_claim, guard)
        except Exception:
            self.hold(claim, 'ATTACHMENT_TRANSFER_START_FAILED')
            raise

    def hold(self, claim, code='ATTACHMENT_TRANSFER_INTERRUPTED'):
        require(type(code) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,63}', code), 'ATTACHMENT_ERROR_CODE_INVALID')
        require(type(claim) is dict and set(claim) == {'task_id', 'lease', 'run_id', 'native_session'}
                and all(hex_id(v) for v in claim.values()), 'ATTACHMENT_CLAIM_INVALID')
        with self.store.transaction() as c:
            row = c.execute("SELECT t.id,j.binding FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id "
                            "WHERE t.id=? AND t.lease=? AND t.state IN ('RUNNING','NEEDS_REVIEW')", (claim['task_id'], claim['lease'])).fetchone()
            if row:
                binding = object_json(row['binding'], 'ATTACHMENT_BINDING_CHANGED')
                require(all(binding.get(k) == v for k, v in claim.items()), 'ATTACHMENT_CLAIM_INVALID')
                self._hold(c, row['id'], code)

    def _hold(self, c, task_id, code):
        return notices.hold(self.store, c, notices.load_task(c, task_id), code)

    def transferred(self, claim):
        with self.store.transaction() as c:
            rows, _ = self._bound(c, claim)
            require(rows[4]['phase'] == 'TRANSFERRING', 'ATTACHMENT_TRANSFER_NOT_STARTED')
            c.execute("UPDATE attachment_upload_jobs SET phase='BYTES_TRANSFERRED',updated=? WHERE task_id=?", (time.time(), claim['task_id']))
            c.execute("UPDATE poe_execution SET phase='ATTACHMENT_BYTES_TRANSFERRED',updated=? WHERE task_id=?", (time.time(), claim['task_id']))

    def recover_previous_run(self):
        # A new gateway run invalidates old bindings. Same-run disconnects are
        # handled by RepositoryTransfer.cancel; no job returns to QUEUED.
        with self.store.transaction() as c:
            health, policy, _, _ = self._context(c)
            notices.check_pending_reviews(self.store, c, policy['scope'])
            rows = c.execute("SELECT t.id,j.binding FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id "
                             "WHERE t.scope=? AND t.state='RUNNING'", (policy['scope'],)).fetchall()
            count = 0
            for row in rows:
                try:
                    binding = object_json(row['binding'], 'ATTACHMENT_BINDING_CHANGED')
                    require(set(binding) == BINDING_FIELDS and hex_id(binding['run_id']), 'ATTACHMENT_BINDING_CHANGED')
                except BridgeError:
                    self._hold(c, row['id'], 'ATTACHMENT_BINDING_INVALID_ON_RECOVERY')
                    count += 1
                    continue
                if binding['run_id'] != health['run_id']:
                    self._hold(c, row['id'], 'ATTACHMENT_GATEWAY_RESTARTED')
                    count += 1
            return count

    def recover_native_session(self, *, run_id, native_session, executor_lock):
        """Caller must own the actual project lock before retiring an old port."""
        require(type(executor_lock) is ProcessLock and executor_lock.file is not None
                and not executor_lock.file.closed
                and executor_lock.path.resolve() == self.root / '.local/browser-executor.lock',
                'ATTACHMENT_EXECUTOR_LOCK_REQUIRED')
        require(hex_id(run_id) and hex_id(native_session), 'ATTACHMENT_CLAIM_INVALID')
        with self.store.transaction() as c:
            health, policy, _, _ = self._context(c)
            require(health['run_id'] == run_id, 'ATTACHMENT_GATEWAY_CHANGED')
            notices.check_pending_reviews(self.store, c, policy['scope'])
            rows = c.execute("SELECT t.id,j.binding FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id "
                             "WHERE t.scope=? AND t.state='RUNNING'", (policy['scope'],)).fetchall()
            count = 0
            for row in rows:
                try:
                    binding = object_json(row['binding'], 'ATTACHMENT_BINDING_CHANGED')
                    require(set(binding) == BINDING_FIELDS and hex_id(binding['run_id'])
                            and hex_id(binding['native_session']), 'ATTACHMENT_BINDING_CHANGED')
                    stale = binding['run_id'] != run_id or binding['native_session'] != native_session
                    code = 'ATTACHMENT_NATIVE_SESSION_RESTARTED'
                except BridgeError:
                    stale, code = True, 'ATTACHMENT_BINDING_INVALID_ON_RECOVERY'
                if stale:
                    self._hold(c, row['id'], code)
                    count += 1
            return count

    def check_host(self, run_id):
        with self.store.transaction() as c:
            health, _, _, _ = self._context(c)
            require(health['run_id'] == run_id, 'ATTACHMENT_GATEWAY_CHANGED')

    def check_claim(self, claim):
        with self.store.transaction() as c:
            self._bound(c, claim)


class RepositoryTransfer:
    """Propagate transfer failures into durable review state without resending."""
    def __init__(self, repository, claim, guard):
        self._repository, self._claim, self._guard = repository, claim, guard
        self._terminal = None

    @property
    def offer(self): return self._guard.offer

    @property
    def state(self): return self._terminal or self._guard.state

    @property
    def buffered_bytes(self): return self._guard.buffered_bytes

    def request(self, request):
        try:
            require(self._terminal is None, 'ATTACHMENT_TRANSFER_CLOSED')
            frame = self._guard.request(request)
            if frame['kind'] == 'end':
                self._repository.transferred(self._claim)
            return frame
        except Exception:
            self._terminal = 'FAILED'
            self._guard.cancel()
            self._repository.hold(self._claim)
            raise

    def check_active(self):
        try:
            require(self._terminal is None, 'ATTACHMENT_TRANSFER_CLOSED')
            self._repository.check_claim(self._claim)
            if self._guard.state != 'DONE':
                self._guard.check_active()
        except Exception:
            self._terminal = 'FAILED'
            self._guard.cancel()
            self._repository.hold(self._claim)
            raise

    def cancel(self, code='ATTACHMENT_TRANSFER_INTERRUPTED'):
        self._terminal = 'CANCELLED'
        self._guard.cancel()
        self._repository.hold(self._claim, code)


def policy_owner_app(c, policy):
    row = c.execute('SELECT app_id FROM principals WHERE scope=?', (policy['scope'],)).fetchone()
    require(row is not None, 'ATTACHMENT_OWNER_CHANGED')
    return row[0]
