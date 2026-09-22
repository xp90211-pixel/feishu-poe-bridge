"""Typed video transaction core, not a registered Native or browser executor.

The normal cost verifier is unavailable, so claim/prepare/intent cannot run in
production. Tests replace that server verifier only inside isolated synthetic
fixtures. This core neither reads a web page nor certifies a completion layout.
"""
import hashlib
import hmac
import json
import re
import time
import uuid

from .attachment_migration import _held
from .domain import BridgeError
from .poe_video_observations import (VideoDraft, VideoPosted, VideoPreparation, VideoProgress, check_observation)
from .poe_video_records import canonical, execution_context, require
from .poe_video_request import ENTRY_URL
from .poe_video_result import (VideoStatus, bind_page_reference, require_verified_completion)
from . import poe_video_service as service
from .poe_video_storage import VideoRecords
from .poe_video_first_sample import record_first_sample, require_first_sample_plan

MAX_OBSERVATION_SECONDS = 900
MAX_OBSERVATIONS = 180
MIN_OBSERVATION_INTERVAL = 5


class VideoHost:
    def __init__(self, store, owner, *, executor_lock, clock=time.time):
        self.store, self.owner, self.executor_lock, self.clock = store, owner, executor_lock, clock
        self.records = VideoRecords(store, owner)
        self._lock()
        with store.transaction() as c: self.records.validate(c)

    def _lock(self):
        _held(self.executor_lock, self.store._root / '.local/browser-executor.lock')

    def _job(self, c, task_id):
        job = self.records.require_job(c, task_id)
        task = dict(c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone())
        snapshot = json.loads(task['snapshot'])
        require(snapshot.get('generation') == service.GENERATION, 'POE_VIDEO_PARAMETERS_MISMATCH')
        return job, task, snapshot

    def _grant(self, c, job, *, now, cost):
        grant = self.records.find(c, 'grant', id=job['grant_id'])
        service.require_current_grant(grant, job['request'], now=now, unused=False)
        if cost:
            service.require_video_cost_bound(job['request'], grant, now=now)
            require_first_sample_plan(self.records, c, job['task_id'], live_source=True)
        return grant

    def _bound(self, c, task_id, lease, *, phases, live):
        self._lock()
        require(type(lease) is str and re.fullmatch('[0-9a-f]{32}', lease), 'POE_VIDEO_LEASE_REQUIRED')
        job, task, snapshot = self._job(c, task_id)
        execution = self.records.find(c, 'execution', task_id=task_id)
        require(execution is not None and execution['phase'] in phases and task['state'] == 'RUNNING'
                and task['lease'] == lease == execution['lease_token']
                and task['lease_until'] == execution['observe_until'], 'POE_VIDEO_EXECUTION_CHANGED')
        require(job['request']['request_sha256'] == execution['request_sha256'], 'POE_VIDEO_EXECUTION_CHANGED')
        require(job['phase'] == {'CLAIMED':'QUEUED', 'PREPARED':'PREPARED', 'SUBMIT_INTENT':'SUBMIT_INTENT',
                                'SUBMITTED':'SUBMITTED'}[execution['phase']], 'POE_VIDEO_EXECUTION_CHANGED')
        now = service._now(self.clock)
        require(now >= execution['updated'], 'POE_VIDEO_CLOCK_REGRESSED')
        if live:
            require(now < execution['observe_until'], 'POE_VIDEO_OBSERVATION_EXPIRED')
            self._grant(c, job, now=now, cost=True)
        return job, task, snapshot, execution, now

    def claim(self, task_id):
        """Claim exactly the FIFO head once; never skip or recover another type."""
        self._lock()
        with self.store.transaction() as c:
            self.records.validate(c)
            if c.execute("SELECT 1 FROM tasks WHERE state IN ('RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone():
                return {'job': None, 'blocked': True, 'video_submission_allowed': False}
            head = c.execute("SELECT id FROM tasks WHERE state='QUEUED' ORDER BY created,id LIMIT 1").fetchone()
            if head is None: return {'job': None, 'blocked': False, 'video_submission_allowed': False}
            require(head['id'] == task_id, 'POE_VIDEO_FIFO_HEAD_MISMATCH')
            job, task, snapshot = self._job(c, task_id)
            require(job['phase'] == 'QUEUED' and task['lease'] is None
                    and self.records.find(c, 'execution', task_id=task_id) is None, 'POE_VIDEO_EXECUTION_ALREADY_REGISTERED')
            now = service._now(self.clock)
            grant = self._grant(c, job, now=now, cost=True)
            deadline = min(grant['expires'], now + MAX_OBSERVATION_SECONDS)
            token = uuid.uuid4().hex
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?", (token, deadline, task_id))
            self.records.insert(c, 'execution', {'task_id': task_id, 'scope': self.owner.key(),
                'request_sha256': job['request']['request_sha256'], 'phase': 'CLAIMED', 'tab_id': None,
                'document_id': None, 'lease_token': token, 'observe_until': deadline, 'permit_sha256': None,
                'chat_url': None, 'user_message_id': None, 'claimed_at': now, 'prepared_at': None,
                'submit_intent_at': None, 'submitted_at': None, 'observation_count': 0, 'updated': now})
            self._bound(c, task_id, token, phases={'CLAIMED'}, live=True)
        return {'job': {'task_id': task_id, 'lease': token, 'request': job['request'],
                        'target_url': ENTRY_URL, 'generation': snapshot['generation'], 'deadline_ms': int(deadline*1000)},
                'blocked': False, 'video_submission_allowed': False}

    def prepare(self, task_id, lease, observation):
        with self.store.transaction() as c:
            job, task, snapshot, execution, now = self._bound(c, task_id, lease, phases={'CLAIMED'}, live=True)
            context = check_observation(observation, VideoPreparation, job['request'], execution, snapshot,
                                        now=now, after=execution['claimed_at'])
            self.records.update(c, 'execution', execution, phase='PREPARED', tab_id=context.tab_id,
                                document_id=context.document_id, prepared_at=now, updated=now)
            self.records.update(c, 'job', job, phase='PREPARED', updated=now)
            self._bound(c, task_id, lease, phases={'PREPARED'}, live=True)
        return {'prepared': True, 'video_submission_allowed': False}

    def submit_intent(self, task_id, lease, observation):
        """Persist once, commit, then return a new one-use permit. Never replay it."""
        with self.store.transaction() as c:
            job, task, snapshot, execution, now = self._bound(c, task_id, lease, phases={'PREPARED'}, live=True)
            check_observation(observation, VideoDraft, job['request'], execution, snapshot,
                              now=now, after=execution['prepared_at'])
            permit = uuid.uuid4().hex
            self.records.update(c, 'execution', execution, phase='SUBMIT_INTENT',
                permit_sha256=hashlib.sha256(permit.encode()).hexdigest(), submit_intent_at=now, updated=now)
            self.records.update(c, 'job', job, phase='SUBMIT_INTENT', updated=now)
            self._bound(c, task_id, lease, phases={'SUBMIT_INTENT'}, live=True)
        return {'permit': permit, 'deadline_ms': int(execution['observe_until']*1000), 'automatic_retry': False}

    def submitted(self, task_id, lease, permit, observation):
        """Keep the original posted-question evidence even if the lease just expired."""
        with self.store.transaction() as c:
            job, task, snapshot, execution, now = self._bound(c, task_id, lease, phases={'SUBMIT_INTENT'}, live=False)
            require(type(permit) is str and re.fullmatch('[0-9a-f]{32}', permit)
                    and hmac.compare_digest(hashlib.sha256(permit.encode()).hexdigest(), execution['permit_sha256']),
                    'POE_VIDEO_PERMIT_MISMATCH')
            context = check_observation(observation, VideoPosted, job['request'], execution, snapshot,
                                        now=now, after=execution['submit_intent_at'])
            reference = bind_page_reference(context, observation.location)
            execution = self.records.update(c, 'execution', execution, phase='SUBMITTED', chat_url=reference.page_url,
                user_message_id=context.poe_user_message_id, submitted_at=now, updated=now)
            job = self.records.update(c, 'job', job, phase='SUBMITTED', updated=now)
            self.records.emit_status(c, task_id, VideoStatus.SUBMITTED, now=now)
            try:
                require(now < execution['observe_until'], 'POE_VIDEO_OBSERVATION_EXPIRED')
                self._grant(c, job, now=now, cost=False)
            except BridgeError as error:
                job = self.records.require_job(c, task_id)
                return self._stop(c, job, execution, error.code, now)
            self._lock()
        return {'state': 'SUBMITTED', 'next_action': 'observe_only', 'deadline_ms': int(execution['observe_until']*1000),
                'video_completion_verified': False, 'automatic_retry': False}

    def observe(self, task_id, lease, observation):
        """A bounded read result cannot become video completion without a profile."""
        if type(observation) is VideoProgress and observation.video_count == 1 and observation.completion_marker_visible is True:
            from .poe_video_completion import complete_video
            # Do not nest a second write transaction, or replay a completed
            # Host observation. The completion primitive rechecks all bindings.
            with self.store.transaction() as c:
                self._bound(c, task_id, lease, phases={'SUBMITTED'}, live=False)
                first_sample = require_first_sample_plan(self.records, c, task_id)
            if first_sample is None:
                try:
                    return complete_video(self, task_id, lease, observation)
                except BridgeError as error:
                    if error.code == 'POE_VIDEO_OBSERVATION_TOO_SOON': raise
                    with self.store.transaction() as c:
                        job, task, snapshot, execution, now = self._bound(c, task_id, lease, phases={'SUBMITTED'}, live=False)
                        return self._stop(c, job, execution, error.code, now)
        with self.store.transaction() as c:
            job, task, snapshot, execution, now = self._bound(c, task_id, lease, phases={'SUBMITTED'}, live=False)
            if now >= execution['observe_until'] or execution['observation_count'] >= MAX_OBSERVATIONS:
                return self._stop(c, job, execution, 'POE_VIDEO_OBSERVATION_EXPIRED', now)
            try:
                self._grant(c, job, now=now, cost=False)
                require(now - execution['updated'] >= MIN_OBSERVATION_INTERVAL, 'POE_VIDEO_OBSERVATION_TOO_SOON')
                context = check_observation(observation, VideoProgress, job['request'], execution, snapshot,
                                            now=now, after=execution['submitted_at'])
                reference = bind_page_reference(context, observation.location, bound_page_url=execution['chat_url'])
                self.records._execution_binding(c, execution)
                sample_plan = require_first_sample_plan(self.records, c, task_id, live_source=True)
            except BridgeError as error:
                if error.code == 'POE_VIDEO_OBSERVATION_TOO_SOON': raise
                return self._stop(c, job, execution, error.code, now)
            execution = self.records.update(c, 'execution', execution,
                                            observation_count=execution['observation_count']+1, updated=now)
            if sample_plan is not None and observation.video_count == 1:
                record_first_sample(self.records, c, sample_plan, job, execution, observation, now=now)
                return self._stop(c, job, execution, 'POE_VIDEO_FIRST_SAMPLE_RECORDED', now)
            if observation.video_count or observation.completion_marker_visible:
                try: require_verified_completion(context, reference)
                except BridgeError as error: return self._stop(c, job, execution, error.code, now)
                raise BridgeError('POE_VIDEO_COMPLETION_TRANSACTION_NOT_IMPLEMENTED')
            self._lock()
        return {'state': 'SUBMITTED', 'next_action': 'observe_only', 'deadline_ms': int(execution['observe_until']*1000),
                'remaining_observations': MAX_OBSERVATIONS-execution['observation_count'], 'video_completion_verified': False}

    def _stop(self, c, job, execution, code, now):
        require(type(code) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,127}', code), 'POE_VIDEO_ERROR_CODE_REQUIRED')
        task_id = job['task_id']
        if execution['phase'] in ('CLAIMED', 'PREPARED'):
            c.execute("UPDATE tasks SET state='CANCELLED',finished=? WHERE id=?", (now, task_id))
            self.records.update(c, 'job', job, phase='CANCELLED', first_error=job['first_error'] or code, updated=now)
            key = 'poe-video-stopped-v1:' + task_id
            text = '视频执行已停止，桥接器未发放提交许可。\n任务：' + task_id + '\n已用次数保留，请核对原网页。'
            self.store.emit(c, key, self.owner.key(), self.owner.chat_id, text)
            VideoRecords._outbox(c, {'outbox_id': hashlib.sha256(key.encode()).hexdigest()[:40],
                'scope': self.owner.key(), 'chat_id': self.owner.chat_id, 'content': text})
            state = 'CANCELLED'
        else:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (task_id,))
            self.records.update(c, 'job', job, phase='NEEDS_REVIEW', first_error=job['first_error'] or code, updated=now)
            self.records.emit_status(c, task_id, VideoStatus.NEEDS_REVIEW, now=now)
            state = 'NEEDS_REVIEW'
        self._lock()
        return {'state': state, 'code': code, 'automatic_retry': False, 'video_completion_verified': False,
                'server_cancellation_verified': False, 'usage_restored': False}

    def fail(self, task_id, lease, code):
        with self.store.transaction() as c:
            job, task, snapshot, execution, now = self._bound(c, task_id, lease,
                phases={'CLAIMED','PREPARED','SUBMIT_INTENT','SUBMITTED'}, live=False)
            return self._stop(c, job, execution, code, now)

    def recover_owned(self):
        """Explicit startup recovery under the executor lock; no automatic resume."""
        self._lock()
        with self.store.transaction() as c:
            jobs = self.records.all(c, 'job')
            pending = []
            for job in jobs:
                row = c.execute('SELECT state,lease FROM tasks WHERE id=?', (job['task_id'],)).fetchone()
                if row is not None and row['state'] == 'RUNNING':
                    job, task, snapshot, execution, checked_at = self._bound(c, job['task_id'], row['lease'],
                        phases={'CLAIMED','PREPARED','SUBMIT_INTENT','SUBMITTED'}, live=False)
                    pending.append((job, execution))
            now = service._now(self.clock)
            for job, execution in pending:
                require(now >= execution['updated'], 'POE_VIDEO_CLOCK_REGRESSED')
            results = [self._stop(c, job, execution, 'POE_VIDEO_PROCESS_RESTART', now) for job, execution in pending]
            self._lock()
        return {'recovered': len(results), 'results': results, 'automatic_resume': False, 'video_submission_allowed': False}
