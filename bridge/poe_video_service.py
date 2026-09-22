"""Atomic video enqueue, currently disconnected from SDK/CLI/Native entry points.

The cost verifier deliberately rejects every real request until an enforceable
Omni budget profile is implemented and verified. A stored declaration, browser
flag or successful unit test cannot enable it. Synthetic tests patch that
server-side verifier solely to check the surrounding SQLite transactions.
"""
import hashlib
import json
import math
import time

from .attachment_migration import _held
from .config import valid_identifier
from .domain import BridgeError, Incoming, Scope
from .poe_video_records import canonical, digest, require
from .poe_video_request import BOT_ID, CAPABILITY, MAX_SAFE_INTEGER, validate_video_request
from .poe_video_storage import VideoRecords

MODE = 'poe_owner_video'
GENERATION = {'task': 'Auto', 'resolution': '360p', 'aspect_ratio': '16:9'}
RECEIPT_FIELDS = {'ok', 'code', 'mode', 'state', 'task_id', 'scope', 'grant_id', 'request_sha256',
                  'source_sha256', 'outbox_id'}


def video_snapshot(scope, source_message_id, session_id, question):
    """Freeze server-selected first-MVP settings; these are not applied UI values."""
    require(type(scope) is Scope and type(source_message_id) is str and valid_identifier(source_message_id),
            'POE_VIDEO_SOURCE_REQUIRED')
    return {'mode': MODE, 'capability': CAPABILITY, 'bot': {'id': BOT_ID}, 'attachments': [],
            'session_id': session_id, 'reply_chat_id': scope.chat_id, 'source_message_id': source_message_id,
            'question': question, 'generation': dict(GENERATION)}


def require_video_cost_bound(request, grant, *, now):
    """No verified service-side cap exists. No flag or evidence hash unlocks it."""
    raise BridgeError('POE_VIDEO_COST_BOUND_UNAVAILABLE')


def _now(clock):
    value = clock()
    require(type(value) in (int, float) and 0 <= value <= MAX_SAFE_INTEGER and math.isfinite(value),
            'POE_VIDEO_CLOCK_INVALID')
    return value


def require_current_grant(grant, request, *, now, unused):
    require(grant is not None, 'POE_VIDEO_GRANT_REQUIRED')
    require(grant['scope'] == request['payload']['reference']['scope']
            and grant['request_sha256'] == request['request_sha256'], 'POE_VIDEO_GRANT_REQUEST_MISMATCH')
    require(not grant['revoked'] and grant['created'] <= now < grant['expires'], 'POE_VIDEO_GRANT_EXPIRED_OR_REVOKED')
    require(canonical(grant['budget_points']) == canonical(request['payload']['declared_budget_points']),
            'POE_VIDEO_BUDGET_DECLARATION_MISMATCH')
    if unused:
        require(grant['used'] == 0 and grant['consumed_task_id'] is None, 'POE_VIDEO_GRANT_ALREADY_CONSUMED')
    else:
        require(grant['used'] == 1 and grant['consumed_task_id'] == request['payload']['reference']['task_id'],
                'POE_VIDEO_JOB_GRANT_MISMATCH')


class VideoService:
    def __init__(self, store, owner, *, gateway_lock, clock=time.time):
        self.records = VideoRecords(store, owner)
        self.store, self.owner, self.gateway_lock, self.clock = store, owner, gateway_lock, clock
        self._lock()
        with store.transaction() as c:
            self.records.validate(c)

    def _lock(self):
        _held(self.gateway_lock, self.store._root / '.local/gateway.lock')

    def enqueue(self, incoming, request, *, grant_id):
        """One owner event, task, independent slot and notice in one transaction."""
        with self.store.transaction() as c:
            return self._enqueue_transaction(c, incoming, request, grant_id=grant_id)

    def _enqueue_transaction(self, c, incoming, request, *, grant_id):
        """One owner event, task, independent slot and notice in one transaction."""
        self.store.require_transaction(c)
        self._lock()
        require(type(incoming) is Incoming and type(incoming.scope) is Scope and incoming.scope == self.owner,
                'POE_VIDEO_ACCESS_DENIED')
        require(type(incoming.message_id) is str and valid_identifier(incoming.message_id), 'POE_VIDEO_SOURCE_REQUIRED')
        require(incoming.kind == 'text' and incoming.source_kind in (None, 'text')
                and incoming.file_reference is None and incoming.input_error is None and incoming.reply_to is None
                and type(incoming.text) is str and not incoming.text.strip().startswith('/'), 'POE_VIDEO_TEXT_ONLY')
        request = validate_video_request(request)
        reference = request['payload']['reference']
        require(reference['scope'] == incoming.scope.key() and reference['source_message_id'] == incoming.message_id
                and request['payload']['question'] == incoming.text, 'POE_VIDEO_SOURCE_REQUEST_MISMATCH')
        snapshot = video_snapshot(incoming.scope, incoming.message_id, reference['session_id'], incoming.text)
        require(digest(snapshot) == reference['snapshot_sha256'], 'POE_VIDEO_SNAPSHOT_MISMATCH')
        source_hash = digest({'scope': incoming.scope.key(), 'message_id': incoming.message_id,
                              'text': incoming.text, 'kind': 'text'})
        self.records.validate(c)
        existing = c.execute('SELECT scope,receipt FROM inbound WHERE app_id=? AND message_id=?',
                             (self.owner.app_id, incoming.message_id)).fetchone()
        if existing is not None:
            try: receipt = json.loads(existing['receipt'])
            except (TypeError, ValueError): raise BridgeError('POE_VIDEO_INBOUND_CONFLICT') from None
            require(type(receipt) is dict and set(receipt) == RECEIPT_FIELDS
                    and existing['receipt'] == canonical(receipt) and receipt['ok'] is True
                    and receipt['code'] == 'POE_VIDEO_QUEUED' and receipt['state'] == 'QUEUED'
                    and existing['scope'] == self.owner.key() and receipt['scope'] == self.owner.key()
                    and receipt['mode'] == MODE and receipt['source_sha256'] == source_hash
                    and receipt['task_id'] == reference['task_id'] and receipt['grant_id'] == grant_id
                    and receipt['request_sha256'] == request['request_sha256'], 'POE_VIDEO_INBOUND_CONFLICT')
            job = self.records.require_job(c, receipt['task_id'])
            require(job['request']['request_sha256'] == receipt['request_sha256'], 'POE_VIDEO_INBOUND_CONFLICT')
            self._queued_outbox(c, receipt['outbox_id'], reference['task_id'])
            self._lock()
            return {**receipt, 'duplicate': True}
        now = _now(self.clock)
        grant = self.records.find(c, 'grant', id=grant_id)
        require_current_grant(grant, request, now=now, unused=True)
        require_video_cost_bound(request, grant, now=now)
        require(c.execute('SELECT 1 FROM tasks WHERE id=?', (reference['task_id'],)).fetchone() is None,
                'POE_VIDEO_TASK_ALREADY_REGISTERED')
        task_id = reference['task_id']
        key = 'poe-video-queued-v1:' + task_id
        outbox_id = hashlib.sha256(key.encode()).hexdigest()[:40]
        require(c.execute('SELECT 1 FROM outbox WHERE id=?', (outbox_id,)).fetchone() is None,
                'POE_VIDEO_QUEUE_OUTBOX_ALREADY_EXISTS')
        require(c.execute('SELECT 1 FROM poe_text_sessions WHERE id=?', (reference['session_id'],)).fetchone() is None
                and all(row['session_id'] != reference['session_id'] for row in self.records.all(c, 'job')),
                'POE_VIDEO_SESSION_ALREADY_REGISTERED')
        require(c.execute("SELECT COUNT(*) FROM tasks WHERE scope=? AND state IN ('QUEUED','RUNNING','NEEDS_REVIEW')",
                          (self.owner.key(),)).fetchone()[0] < 3, 'POE_VIDEO_OWNER_QUEUE_LIMIT')
        self.records.update(c, 'grant', grant, used=1, consumed_task_id=task_id)
        c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                  (task_id, self.owner.key(), 'QUEUED', canonical(snapshot), now))
        self.records.insert(c, 'job', {'task_id': task_id, 'scope': self.owner.key(),
            'session_id': reference['session_id'], 'grant_id': grant_id, 'request': request,
            'phase': 'QUEUED', 'notice_status': None, 'first_error': None, 'created': now, 'updated': now})
        self.store.emit(c, key, self.owner.key(), self.owner.chat_id, self._queued_text(task_id))
        self._queued_outbox(c, outbox_id, task_id)
        receipt = {'ok': True, 'code': 'POE_VIDEO_QUEUED', 'mode': MODE, 'state': 'QUEUED',
            'task_id': task_id, 'scope': self.owner.key(), 'grant_id': grant_id,
            'request_sha256': request['request_sha256'], 'source_sha256': source_hash, 'outbox_id': outbox_id}
        c.execute('INSERT INTO inbound(app_id,message_id,scope,receipt) VALUES(?,?,?,?)',
                  (self.owner.app_id, incoming.message_id, self.owner.key(), canonical(receipt)))
        final_now = _now(self.clock)
        require(final_now >= now, 'POE_VIDEO_CLOCK_REGRESSED')
        consumed = self.records.find(c, 'grant', id=grant_id)
        require_current_grant(consumed, request, now=final_now, unused=False)
        require_video_cost_bound(request, consumed, now=final_now)
        self.records.require_job(c, task_id)
        self._lock()
        return {**receipt, 'duplicate': False}


    @staticmethod
    def _queued_text(task_id):
        return '视频任务已排队，尚未提交（' + BOT_ID + '）。\n任务：' + task_id + '\n本轮回传范围为原 Poe 会话页链接。'

    def _queued_outbox(self, c, outbox_id, task_id):
        expected = hashlib.sha256(('poe-video-queued-v1:' + task_id).encode()).hexdigest()[:40]
        require(outbox_id == expected, 'POE_VIDEO_INBOUND_CONFLICT')
        VideoRecords._outbox(c, {'outbox_id': outbox_id, 'scope': self.owner.key(),
            'chat_id': self.owner.chat_id, 'content': self._queued_text(task_id)})
