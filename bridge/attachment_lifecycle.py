"""Explicit offline-preview cancellation/review/recovery, no runtime activation.

Task/job transitions, consumed-grant revocation, cleanup metadata, audit and
stable replies commit together. Files are removed later by the existing sweep.
"""
import json
from pathlib import Path
import re
import time

from .attachment_drafts import AttachmentDrafts
from . import attachment_notices as notices
from .attachment_repository import object_json, require
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical, sha256
from .config import load_access
from .domain import Incoming
from .lock import ProcessLock

COMMAND = re.compile(r'/cancel ([0-9a-f]{32})\Z')
FORMAT = 'attachment_cancel_preview_v1'
STATES = {'CANCELLED','NEEDS_REVIEW','CLOSED_UNCONFIRMED'}
RUNNING_PHASES = notices.RUNNING_PHASES


class AttachmentLifecycle:
    def __init__(self, store):
        require(isinstance(store, AttachmentStore7), 'ATTACHMENT_LIFECYCLE_STORE_REQUIRED')
        self.store = store
        self.root = Path(store.path).resolve().parent.parent

    def _load(self, c, task_id):
        rows = notices.load_task(c, task_id)
        scope = rows[4]
        allowed = load_access(self.root/'.local/access.json', scope.app_id)
        require(len(allowed) == 1 and all(allowed[0][k] == getattr(scope,k) for k in ('app_id','tenant_key','user_id')),
                'ATTACHMENT_LIFECYCLE_OWNER_CHANGED')
        return rows

    @staticmethod
    def _message(state):
        return notices.message(state)

    def _notice(self, c, task_id, scope, state, *, create=False):
        return notices.notice(self.store, c, task_id, scope, state, create=create)

    def _transition(self, c, rows, state, code):
        task, job, grant, draft, scope = rows
        require(state in STATES, 'ATTACHMENT_LIFECYCLE_STATE_INVALID')
        if state == 'NEEDS_REVIEW':
            return notices.hold(self.store, c, rows, code, source='attachment_lifecycle')
        c.execute('UPDATE tasks SET state=?,finished=? WHERE id=?',
                  (state, time.time(), task['id']))
        c.execute('UPDATE attachment_upload_jobs SET phase=?,error=?,updated=? WHERE task_id=?',
                  (state, code, time.time(), task['id']))
        c.execute('UPDATE attachment_upload_grants SET revoked=1 WHERE id=?', (grant['id'],))
        AttachmentDrafts._end(c, draft['id'], 'CANCELLED')
        # poe_execution retains the last observed progress; never invent success.
        decision = canonical({'action':code,'previous_phase':job['phase'],'state':state,
                              'quota_restored':False,'poe_resubmitted':False}).decode()
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                  ('attachment_lifecycle',task['id'],task['state'],decision,time.time()))
        self._notice(c, task['id'], scope, state, create=True)

    @staticmethod
    def _terminal(c, rows, state):
        task, job, grant, draft, _ = rows
        require(task['state'] == job['phase'] == state and grant['revoked'] == 1 and draft['state'] == 'CANCELLED'
                and c.execute("SELECT 1 FROM attachment_files WHERE draft_id=? AND (state<>'CANCELLED' OR file_key IS NOT NULL)",
                              (draft['id'],)).fetchone() is None,
                'ATTACHMENT_LIFECYCLE_STATE_CONFLICT')
        expected = 'ATTACHMENT_CANCELLED_BEFORE_CLAIM' if state == 'CANCELLED' else 'ATTACHMENT_REVIEW_CLOSED_WITHOUT_RETRY'
        audit = c.execute("SELECT decision FROM review_audit WHERE object_type='attachment_lifecycle' AND object_id=? ORDER BY id DESC LIMIT 1",
                          (task['id'],)).fetchone()
        require(audit is not None and object_json(audit[0],'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED').get('action') == expected,
                'ATTACHMENT_LIFECYCLE_AUDIT_CHANGED')

    def handle(self, msg):
        with self.store.transaction() as c:
            return self.handle_in_transaction(c, msg)

    def handle_in_transaction(self, c, msg):
        self.store.require_transaction(c)
        require(type(msg) is Incoming and type(msg.text) is str and msg.kind == 'text'
                and msg.source_kind in (None,'text') and msg.input_error is None and msg.file_reference is None
                and msg.reply_to is None and type(msg.message_id) is str
                and re.fullmatch('[A-Za-z0-9_-]{1,256}',msg.message_id), 'ATTACHMENT_CANCEL_MESSAGE_INVALID')
        match = COMMAND.fullmatch(msg.text)
        require(match is not None, 'ATTACHMENT_CANCEL_MESSAGE_INVALID')
        task_id = match.group(1); request_hash = sha256(canonical({'scope':msg.scope.key(),'message_id':msg.message_id,'text':msg.text}))
        rows = self._load(c, task_id); task, job, _, _, scope = rows
        require(msg.scope == scope, 'ATTACHMENT_LIFECYCLE_OWNER_CHANGED')
        old = c.execute('SELECT * FROM inbound WHERE app_id=? AND message_id=?', (scope.app_id,msg.message_id)).fetchone()
        if old:
            receipt = object_json(old['receipt'],'ATTACHMENT_CANCEL_RECEIPT_CHANGED')
            require(old['scope'] == scope.key() and receipt.get('format') == FORMAT and receipt.get('request_sha256') == request_hash,
                    'ATTACHMENT_CANCEL_RECEIPT_CHANGED')
            public = receipt.get('public')
            require(type(public) is dict and set(public) == {'ok','task_id','state','text'} and public['task_id'] == task_id
                    and public['ok'] is True and public['state'] == 'CANCELLED' and public['text'] == self._message('CANCELLED'),
                    'ATTACHMENT_CANCEL_RECEIPT_CHANGED')
            self._terminal(c, rows, 'CANCELLED')
            self._notice(c, task_id, scope, 'CANCELLED')
            return {**public,'duplicate':True}
        # Only provably unclaimed work can become CANCELLED. A possibly
        # executed task stays available to the explicit review path.
        if task['state'] == job['phase'] == 'CANCELLED':
            self._terminal(c, rows, 'CANCELLED')
            self._notice(c, task_id, scope, 'CANCELLED')
        else:
            require(task['state'] == job['phase'] == 'QUEUED' and task['lease'] is None and job['binding'] is None
                    and c.execute('SELECT 1 FROM poe_execution WHERE task_id=?',(task_id,)).fetchone() is None,
                    'ATTACHMENT_TASK_NOT_CANCELLABLE')
            self._transition(c, rows, 'CANCELLED', 'ATTACHMENT_CANCELLED_BEFORE_CLAIM')
        public = {'ok':True,'task_id':task_id,'state':'CANCELLED','text':self._message('CANCELLED')}
        c.execute('INSERT INTO inbound VALUES(?,?,?,?)', (scope.app_id,msg.message_id,scope.key(),
            json.dumps({'format':FORMAT,'request_sha256':request_hash,'public':public},ensure_ascii=False)))
        return {**public,'duplicate':False}

    def _locks(self, gateway_lock, executor_lock):
        for lock, name in ((gateway_lock,'gateway.lock'),(executor_lock,'browser-executor.lock')):
            require(type(lock) is ProcessLock and lock.file is not None and not lock.file.closed
                    and lock.path.resolve() == self.root/'.local'/name, 'ATTACHMENT_LIFECYCLE_LOCKS_REQUIRED')

    def close_review(self, task_id, *, confirmed=False, gateway_lock=None, executor_lock=None):
        require(confirmed is True, 'ATTACHMENT_REVIEW_CONFIRMATION_REQUIRED')
        self._locks(gateway_lock, executor_lock)
        with self.store.transaction() as c:
            rows = self._load(c, task_id); task, job, _, _, scope = rows
            if task['state'] == job['phase'] == 'CLOSED_UNCONFIRMED':
                self._terminal(c, rows, 'CLOSED_UNCONFIRMED')
                self._notice(c, task_id, scope, 'CLOSED_UNCONFIRMED')
                return {'ok':True,'state':'CLOSED_UNCONFIRMED','changed':False,'quota_restored':False}
            require(task['state'] == job['phase'] == 'NEEDS_REVIEW', 'ATTACHMENT_REVIEW_STATE_CONFLICT')
            notices.check_review(self.store, c, rows)
            self._transition(c, rows, 'CLOSED_UNCONFIRMED', 'ATTACHMENT_REVIEW_CLOSED_WITHOUT_RETRY')
            return {'ok':True,'state':'CLOSED_UNCONFIRMED','changed':True,'quota_restored':False}

    def recover(self, *, gateway_lock=None, executor_lock=None):
        self._locks(gateway_lock, executor_lock)
        with self.store.transaction() as c:
            notices.check_pending_reviews(self.store, c)
            rows = c.execute("SELECT t.id FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id WHERE t.state='RUNNING' ORDER BY t.created,t.id").fetchall()
            loaded = [self._load(c,row['id']) for row in rows]
            for task,job,*_ in loaded:
                require(job['phase'] in RUNNING_PHASES, 'ATTACHMENT_RECOVERY_STATE_CONFLICT')
            for row in loaded: self._transition(c,row,'NEEDS_REVIEW','ATTACHMENT_ORPHANED_PREVIEW')
            return {'ok':True,'recovered':len(loaded),'poe_resubmitted':False,'quota_restored':False}
