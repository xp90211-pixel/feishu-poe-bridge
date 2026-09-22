"""Explicit schema7 video ledger and atomic original-chat notifications.

No constructor initializes storage, creates grants or starts a browser. The
record mutation methods are internal transaction primitives; the forthcoming
typed Host must authenticate requests and costs before using them. Budget
references alone never grant permission to submit. All real entry points remain
disconnected from this module.
"""
from contextlib import contextmanager
import json
import uuid

from .attachment_migration import _held, plan_schema7
from .attachment_store import AttachmentStore7
from .domain import Scope
from .poe_video_records import (EXECUTION_TRANSITIONS, FIELDS, JOB_TRANSITIONS, NOTICE_TRANSITIONS, KEYS, LIMITS,
    MARKER, MAX_RECORD_BYTES, PREFIX, canonical, check_record, digest, execution_context,
    marker_value, record_key, require)
from .poe_video_request import BOT_ID, CAPABILITY
from .poe_video_result import (LocationSource, PageLocationObservation, SubmissionPhase, VideoStatus,
    bind_page_reference, notification_for_transition, render_status)


@contextmanager
def _atomic(c):
    name = 'poe_video_' + uuid.uuid4().hex
    c.execute('SAVEPOINT ' + name)
    try:
        yield
        c.execute('RELEASE SAVEPOINT ' + name)
    except BaseException:
        if c.in_transaction:
            c.execute('ROLLBACK TO SAVEPOINT ' + name)
            c.execute('RELEASE SAVEPOINT ' + name)
        raise


def initialize_video_storage(store, owner, *, gateway_lock=None, executor_lock=None):
    """Explicit owner-matched idle initialization. No DDL or legacy data edits."""
    require(isinstance(store, AttachmentStore7), 'POE_VIDEO_SCHEMA7_REQUIRED')
    expected = marker_value(owner)
    root = store._root
    _held(gateway_lock, root / '.local/gateway.lock')
    _held(executor_lock, root / '.local/browser-executor.lock')
    with store.transaction() as c:
        store.require_transaction(c)
        VideoRecords._owner(c, owner)
        require(plan_schema7(c)['ready'], 'POE_VIDEO_INITIALIZATION_REQUIRES_IDLE')
        marker = c.execute('SELECT CASE WHEN typeof(value)=\'text\' AND length(CAST(value AS BLOB))<=512 '
                           'THEN value ELSE NULL END FROM meta WHERE key=?', (MARKER,)).fetchone()
        if marker is not None:
            require(marker[0] == expected, 'POE_VIDEO_STORAGE_CHANGED')
            VideoRecords(store, owner).validate(c)
            changed = False
        else:
            require(c.execute('SELECT 1 FROM meta WHERE key GLOB ? LIMIT 1', (PREFIX + '*',)).fetchone() is None,
                    'POE_VIDEO_STORAGE_CHANGED')
            c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (MARKER, expected))
            changed = True
        _held(gateway_lock, root / '.local/gateway.lock')
        _held(executor_lock, root / '.local/browser-executor.lock')
    return {'changed': changed, 'business_schema': 7, 'capability': CAPABILITY,
            'video_submission_allowed': False, 'video_completion_verified': False}


class VideoRecords:
    def __init__(self, store, owner):
        require(isinstance(store, AttachmentStore7), 'POE_VIDEO_SCHEMA7_REQUIRED')
        self.store, self.owner, self.marker = store, owner, marker_value(owner)

    @staticmethod
    def _owner(c, owner):
        row = c.execute('SELECT * FROM principals WHERE scope=?', (owner.key(),)).fetchone()
        require(row is not None and all(row[name] == getattr(owner, name)
                for name in ('app_id', 'tenant_key', 'user_id', 'chat_id')), 'POE_VIDEO_ACCESS_DENIED')

    def validate(self, c):
        self.store.require_transaction(c)
        self._owner(c, self.owner)
        marker = c.execute('SELECT CASE WHEN typeof(value)=\'text\' AND length(CAST(value AS BLOB))<=512 '
                           'THEN value ELSE NULL END FROM meta WHERE key=?', (MARKER,)).fetchone()
        require(marker is not None and marker[0] == self.marker, 'POE_VIDEO_STORAGE_REQUIRED')
        # Inspect sizes before retrieving values, including records of another
        # kind. A corrupt or unexpected entry cannot hide behind a targeted read.
        rows = c.execute('SELECT key,typeof(value) AS typ,length(CAST(value AS BLOB)) AS bytes '
            'FROM meta WHERE key GLOB ? ORDER BY key LIMIT ?', (PREFIX + '*', sum(LIMITS.values()) + 2)).fetchall()
        counts = {kind: 0 for kind in FIELDS}
        for row in rows:
            if row['key'] == MARKER: continue
            suffix = row['key'][len(PREFIX):].split(':')
            require(len(suffix) == 2 and suffix[0] in FIELDS, 'POE_VIDEO_STORAGE_CHANGED')
            kind = suffix[0]; counts[kind] += 1
            require(counts[kind] <= LIMITS[kind], 'POE_VIDEO_RECORD_LIMIT')
            require(row['typ'] == 'text' and row['bytes'] <= MAX_RECORD_BYTES, 'POE_VIDEO_RECORD_INVALID')
            self._decode(kind, c.execute('SELECT key,value FROM meta WHERE key=?', (row['key'],)).fetchone())

    def _decode(self, kind, row):
        def unique_pairs(pairs):
            require(len(pairs) == len({key for key, _ in pairs}), 'POE_VIDEO_RECORD_INVALID')
            return dict(pairs)
        try:
            require(type(row['value']) is str and len(row['value'].encode('utf-8')) <= MAX_RECORD_BYTES)
            value = check_record(kind, json.loads(row['value'], object_pairs_hook=unique_pairs), self.owner)
            require(row['key'] == record_key(kind, value))
            return value
        except (UnicodeError, json.JSONDecodeError, RecursionError):
            require(False)

    def all(self, c, kind):
        require(type(kind) is str and kind in FIELDS)
        self.validate(c)
        return [self._decode(kind, row) for row in c.execute('SELECT key,value FROM meta WHERE key GLOB ? ORDER BY key',
                                                             (PREFIX + kind + ':*',))]

    def find(self, c, kind, **key):
        require(type(kind) is str and kind in KEYS and set(key) == set(KEYS[kind]))
        self.validate(c)
        row = c.execute('SELECT key,value FROM meta WHERE key=?', (record_key(kind, key),)).fetchone()
        return self._decode(kind, row) if row else None

    def insert(self, c, kind, value):
        """Insert a checked internal row in the caller's existing transaction."""
        self.validate(c); value = check_record(kind, value, self.owner)
        rows = self.all(c, kind)
        require(len(rows) < LIMITS[kind], 'POE_VIDEO_RECORD_LIMIT')
        key = record_key(kind, value)
        require(all(record_key(kind, row) != key for row in rows), 'POE_VIDEO_RECORD_EXISTS')
        if kind == 'intake':
            require(value['state'] == 'PENDING', 'POE_VIDEO_INTAKE_INVALID')
            require(not any(row['state'] == 'PENDING' for row in rows), 'POE_VIDEO_INTAKE_PENDING')
            require(all(all(row[k] != value[k] for k in ('task_id','session_id','grant_id','case_id')) for row in rows),
                    'POE_VIDEO_INTAKE_ALREADY_REGISTERED')
            require(c.execute('SELECT 1 FROM tasks WHERE id=?', (value['task_id'],)).fetchone() is None
                    and c.execute('SELECT 1 FROM poe_text_sessions WHERE id=?', (value['session_id'],)).fetchone() is None,
                    'POE_VIDEO_INTAKE_ALREADY_REGISTERED')
            require(all(row['id'] != value['grant_id'] and row['case_id'] != value['case_id'] for row in self.all(c,'grant'))
                    and all(row['session_id'] != value['session_id'] for row in self.all(c,'job')),
                    'POE_VIDEO_INTAKE_ALREADY_REGISTERED')
        elif kind == 'grant':
            require(value['used'] == 0 and not value['revoked'])
            require(all(row['case_id'] != value['case_id'] and row['request_sha256'] != value['request_sha256']
                        for row in rows), 'POE_VIDEO_GRANT_ALREADY_REGISTERED')
        elif kind == 'job':
            require(value['phase'] == 'QUEUED' and value['notice_status'] is None and value['first_error'] is None)
            self._check_job(c, value)
            require(all(row['grant_id'] != value['grant_id'] for row in rows), 'POE_VIDEO_GRANT_ALREADY_CONSUMED')
        elif kind == 'execution':
            require(value['phase'] in ('CLAIMED', 'PREPARED') and value['observation_count'] == 0)
            job = self.require_job(c, value['task_id'])
            require(job['phase'] == ('QUEUED' if value['phase'] == 'CLAIMED' else 'PREPARED'))
            require(job['request']['request_sha256'] == value['request_sha256'])
            if value['phase'] == 'PREPARED': execution_context(job, value)
        elif kind == 'completion':
            from .poe_video_completion_data import check_completion_binding
            job = self.require_job(c, value['task_id'])
            require(job['phase'] == value['previous_phase'], 'POE_VIDEO_COMPLETION_PHASE_CHANGED')
            execution = self.find(c, 'execution', task_id=value['task_id'])
            check_completion_binding(value, job, execution)
        elif kind == 'first_sample_plan':
            from .poe_video_first_sample import check_plan_binding
            intake = self.require_intake(c, value['intake_id'])
            require(intake['state'] == 'PENDING', 'POE_VIDEO_INTAKE_ALREADY_CONSUMED')
            check_plan_binding(value, intake)
        elif kind == 'first_sample':
            from .poe_video_first_sample import check_sample_binding, require_first_sample_plan
            plan = require_first_sample_plan(self, c, value['task_id'], live_source=True)
            job = self.require_job(c, value['task_id'])
            require(job['phase'] == 'SUBMITTED', 'POE_VIDEO_FIRST_SAMPLE_POSTED_REQUIRED')
            execution = self.find(c, 'execution', task_id=value['task_id'])
            check_sample_binding(value, plan, job, execution)
        c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (key, canonical(value)))
        return value

    def update(self, c, kind, original, **changes):
        """Compare-and-replace, preserving immutable binding and irreversible state."""
        require(type(kind) is str and kind in ('intake', 'grant', 'job', 'execution'), 'POE_VIDEO_RECORD_IMMUTABLE')
        original = check_record(kind, original, self.owner)
        current = self.find(c, kind, **{key: original[key] for key in KEYS[kind]})
        require(current is not None and canonical(current) == canonical(original), 'POE_VIDEO_RECORD_STALE')
        mutable = {'intake': {'state','updated','source_message_id','source_event_id','source_created_at_ms','request_sha256'},
                   'grant': {'used', 'consumed_task_id', 'revoked'},
                   'job': {'phase', 'notice_status', 'first_error', 'updated'},
                   'execution': {'phase', 'permit_sha256', 'chat_url', 'user_message_id',
                                 'submit_intent_at', 'submitted_at', 'updated', 'tab_id', 'document_id',
                                 'prepared_at', 'observation_count'}}[kind]
        require(set(changes) <= mutable, 'POE_VIDEO_RECORD_IMMUTABLE')
        value = check_record(kind, {**original, **changes}, self.owner)
        if kind == 'intake':
            require(original['state'] == 'PENDING' and value['state'] in ('CONSUMED','CANCELLED','EXPIRED')
                    and value['updated'] >= original['updated'], 'POE_VIDEO_INTAKE_ALREADY_CONSUMED')
        elif kind == 'grant':
            require(value['used'] >= original['used'] and (not original['revoked'] or value['revoked']),
                    'POE_VIDEO_USAGE_CANNOT_RESET')
            require(not original['revoked'] or value['used'] == original['used'], 'POE_VIDEO_GRANT_REVOKED')
            require(original['consumed_task_id'] is None or original['consumed_task_id'] == value['consumed_task_id'],
                    'POE_VIDEO_USAGE_CANNOT_RESET')
        else:
            allowed = JOB_TRANSITIONS if kind == 'job' else EXECUTION_TRANSITIONS
            require(value['phase'] == original['phase'] or value['phase'] in allowed[original['phase']],
                    'POE_VIDEO_PHASE_TRANSITION_REJECTED')
            require(value['updated'] >= original['updated'])
            if kind == 'execution':
                require(all(original[key] is None or canonical(value[key]) == canonical(original[key])
                            for key in ('tab_id', 'document_id', 'prepared_at')), 'POE_VIDEO_RECORD_IMMUTABLE')
                require(original['observation_count'] <= value['observation_count'] <= original['observation_count'] + 1)
                require(value['observation_count'] == original['observation_count']
                        or value['phase'] == original['phase'] == 'SUBMITTED')
            once = ('first_error',) if kind == 'job' else ('permit_sha256', 'chat_url', 'user_message_id', 'submit_intent_at', 'submitted_at')
            require(all(original[key] is None or value[key] == original[key] for key in once), 'POE_VIDEO_ORIGINAL_EVIDENCE_REQUIRED')
            if kind == 'job':
                require(original['phase'] != 'COMPLETED' or canonical(value) == canonical(original),
                        'POE_VIDEO_COMPLETION_IMMUTABLE')
                if value['phase'] == 'COMPLETED':
                    self._check_completion(c, value)
                require(value['notice_status'] == original['notice_status']
                        or value['notice_status'] in NOTICE_TRANSITIONS[original['notice_status']],
                        'POE_VIDEO_NOTICE_TRANSITION_REJECTED')
            elif value['chat_url'] is not None:
                self._execution_binding(c, value)
        c.execute('UPDATE meta SET value=? WHERE key=?', (canonical(value), record_key(kind, original)))
        return value

    def _execution_binding(self, c, execution):
        """Reject known foreign claims; the Host must still prove first-page provenance."""
        if execution['chat_url'] is None: return
        require(c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=? LIMIT 1',
                          (execution['chat_url'],)).fetchone() is None, 'POE_VIDEO_PAGE_OWNERSHIP_CONFLICT')
        require(c.execute('SELECT 1 FROM poe_execution WHERE chat_url=? OR user_message_id=? LIMIT 1',
                          (execution['chat_url'], execution['user_message_id'])).fetchone() is None,
                'POE_VIDEO_PAGE_OWNERSHIP_CONFLICT')
        require(all(row['task_id'] == execution['task_id'] or
                    row['chat_url'] != execution['chat_url'] and row['user_message_id'] != execution['user_message_id']
                    for row in self.all(c, 'execution')), 'POE_VIDEO_PAGE_OWNERSHIP_CONFLICT')

    def _check_job(self, c, job):
        grant = self.find(c, 'grant', id=job['grant_id'])
        require(grant is not None and grant['used'] == 1 and grant['consumed_task_id'] == job['task_id']
                and grant['request_sha256'] == job['request']['request_sha256'], 'POE_VIDEO_JOB_GRANT_MISMATCH')
        task = c.execute('SELECT * FROM tasks WHERE id=?', (job['task_id'],)).fetchone()
        require(task is not None and task['scope'] == self.owner.key(), 'POE_VIDEO_JOB_TASK_MISMATCH')
        try: snapshot = json.loads(task['snapshot'])
        except (ValueError, TypeError): require(False, 'POE_VIDEO_JOB_TASK_MISMATCH')
        reference = job['request']['payload']['reference']
        require(type(snapshot) is dict and digest(snapshot) == reference['snapshot_sha256']
                and snapshot.get('mode') == 'poe_owner_video' and snapshot.get('capability') == CAPABILITY
                and snapshot.get('bot') == {'id': BOT_ID} and snapshot.get('attachments') == []
                and snapshot.get('question') == job['request']['payload']['question']
                and all(snapshot.get(key) == reference[key] for key in ('session_id', 'reply_chat_id', 'source_message_id')),
                'POE_VIDEO_JOB_TASK_MISMATCH')
        expected = {'QUEUED': ('QUEUED', 'RUNNING'), 'PREPARED': ('RUNNING',), 'SUBMIT_INTENT': ('RUNNING',),
                    'SUBMITTED': ('RUNNING',), 'NEEDS_REVIEW': ('NEEDS_REVIEW',),
                    'CLOSED_UNCONFIRMED': ('CLOSED_UNCONFIRMED',), 'CANCELLED': ('CANCELLED',),
                    'COMPLETED': ('SUCCEEDED',)}
        require(task['state'] in expected[job['phase']], 'POE_VIDEO_JOB_TASK_MISMATCH')
        for table in ('poe_text_jobs', 'poe_execution', 'attachment_upload_jobs'):
            require(c.execute('SELECT 1 FROM ' + table + ' WHERE task_id=?', (job['task_id'],)).fetchone() is None,
                    'POE_VIDEO_JOB_TYPE_MISMATCH')
        if job['phase'] == 'COMPLETED': self._check_completion(c, job)

    def _check_completion(self, c, job):
        from .poe_video_completion_data import check_completion_binding
        completion = self.find(c, 'completion', task_id=job['task_id'])
        execution = self.find(c, 'execution', task_id=job['task_id'])
        require(completion is not None, 'POE_VIDEO_COMPLETION_RECORD_REQUIRED')
        check_completion_binding(completion, job, execution)
        task = c.execute('SELECT state,result,finished FROM tasks WHERE id=?', (job['task_id'],)).fetchone()
        require(task is not None and task['state'] == 'SUCCEEDED' and task['result'] == completion['content']
                and task['finished'] == completion['completed_at'] and job['updated'] == completion['completed_at'],
                'POE_VIDEO_COMPLETION_TASK_CHANGED')
        self._execution_binding(c, execution)
        self._outbox(c, {**completion, 'chat_id': self.owner.chat_id})
        return completion

    def require_job(self, c, task_id):
        job = self.find(c, 'job', task_id=task_id)
        require(job is not None, 'POE_VIDEO_JOB_REQUIRED')
        self._check_job(c, job)
        return job

    def require_intake(self, c, intake_id):
        intake = self.find(c, 'intake', id=intake_id)
        require(intake is not None, 'POE_VIDEO_INTAKE_REQUIRED')
        if intake['state'] == 'CONSUMED':
            job = self.require_job(c, intake['task_id'])
            grant = self.find(c, 'grant', id=intake['grant_id'])
            require(grant is not None and grant['used'] == 1 and grant['consumed_task_id'] == intake['task_id']
                    and job['grant_id'] == intake['grant_id'] and job['session_id'] == intake['session_id']
                    and job['request']['request_sha256'] == grant['request_sha256'] == intake['request_sha256']
                    and job['request']['payload']['question'] == intake['question']
                    and job['request']['payload']['reference']['source_message_id'] == intake['source_message_id']
                    and all(canonical(grant[k]) == canonical(intake[k]) for k in
                            ('scope','case_id','budget_points','budget_evidence_sha256','created','expires')),
                    'POE_VIDEO_INTAKE_BINDING_CHANGED')
        else:
            require(self.find(c,'grant',id=intake['grant_id']) is None
                    and c.execute('SELECT 1 FROM tasks WHERE id=?',(intake['task_id'],)).fetchone() is None,
                    'POE_VIDEO_INTAKE_BINDING_CHANGED')
        return intake

    @staticmethod
    def _outbox(c, notice):
        row = c.execute('SELECT * FROM outbox WHERE id=?', (notice['outbox_id'],)).fetchone()
        require(row is not None and all(row[key] == notice[key] for key in ('scope', 'chat_id', 'content'))
                and row['state'] in ('PENDING', 'SENDING', 'SENT', 'DELIVERY_UNKNOWN', 'CLOSED_UNCONFIRMED'),
                'POE_VIDEO_NOTICE_OUTBOX_MISMATCH')

    def emit_status(self, c, task_id, status, *, now):
        """Commit the frozen status and original-chat outbox together; never send."""
        self.validate(c)
        with _atomic(c):
            job = self.require_job(c, task_id)
            execution = self.find(c, 'execution', task_id=task_id)
            require(execution is not None, 'POE_VIDEO_EXECUTION_REQUIRED')
            context = execution_context(job, execution)
            expected = {VideoStatus.NOT_SUBMITTED: {'PREPARED', 'CANCELLED'},
                        VideoStatus.COST_UNCONFIRMED: {'PREPARED', 'CANCELLED'},
                        VideoStatus.SUBMITTED: {'SUBMITTED'},
                        VideoStatus.NEEDS_REVIEW: {'NEEDS_REVIEW'},
                        VideoStatus.CLOSED_UNCONFIRMED: {'CLOSED_UNCONFIRMED'}}
            require(type(status) is VideoStatus and job['phase'] in expected[status], 'POE_VIDEO_NOTICE_PHASE_MISMATCH')
            phase = SubmissionPhase.NOT_SUBMITTED if execution['phase'] == 'PREPARED' else SubmissionPhase(execution['phase'])
            reference = None
            if execution['chat_url'] is not None:
                self._execution_binding(c, execution)
                reference = bind_page_reference(context, PageLocationObservation(context, execution['chat_url'],
                    LocationSource.BROWSER_LOCATION), bound_page_url=execution['chat_url'])
            previous = VideoStatus(job['notice_status']) if job['notice_status'] else None
            if previous is not None:
                persisted_previous = self.find(c, 'notice', task_id=task_id, status=previous.value)
                require(persisted_previous is not None, 'POE_VIDEO_NOTICE_RECORD_REQUIRED')
                self._outbox(c, persisted_previous)
            notice = notification_for_transition(context, previous, status, submission_phase=phase, reference=reference)
            if notice is None:
                persisted = self.find(c, 'notice', task_id=task_id, status=status.value)
                require(persisted is not None, 'POE_VIDEO_NOTICE_RECORD_REQUIRED')
                require(persisted['content'] == render_status(context, status, submission_phase=phase, reference=reference),
                        'POE_VIDEO_NOTICE_RECORD_CHANGED')
                self._outbox(c, persisted)
                return {'changed': False, 'outbox_id': persisted['outbox_id'], 'video_submission_allowed': False}
            row = {'task_id': task_id, 'scope': notice.scope_key, 'status': status.value,
                'previous_status': previous.value if previous else None, 'submission_phase': phase.value,
                'key': notice.key, 'outbox_id': notice.outbox_id, 'content': notice.content,
                'chat_id': notice.chat_id, 'source_message_id': notice.source_message_id, 'created': now}
            self.insert(c, 'notice', row)
            self.store.emit(c, notice.key, notice.scope_key, notice.chat_id, notice.content)
            self._outbox(c, row)
            self.update(c, 'job', job, notice_status=status.value, updated=now)
            return {'changed': True, 'outbox_id': notice.outbox_id, 'video_submission_allowed': False}

    def close_without_retry(self, c, task_id, *, operator, reason, expected_snapshot_sha256, now):
        """Close one exact pending-review record, preserving intent and usage."""
        require(type(operator) is Scope and operator == self.owner, 'POE_VIDEO_ACCESS_DENIED')
        self.validate(c)
        with _atomic(c):
            job = self.require_job(c, task_id)
            require(job['phase'] == 'NEEDS_REVIEW' and job['notice_status'] == 'NEEDS_REVIEW', 'POE_VIDEO_REVIEW_REQUIRED')
            snapshot = {'job': job, 'execution': self.find(c, 'execution', task_id=task_id),
                        'grant': self.find(c, 'grant', id=job['grant_id'])}
            require(digest(snapshot) == expected_snapshot_sha256, 'POE_VIDEO_REVIEW_SNAPSHOT_CHANGED')
            row = {'task_id': task_id, 'scope': self.owner.key(), 'operator': operator.key(),
                   'decision': 'close_without_retry', 'reason': reason, 'created': now,
                   'snapshot': snapshot, 'snapshot_sha256': expected_snapshot_sha256}
            self.insert(c, 'review', row)
            c.execute("UPDATE tasks SET state='CLOSED_UNCONFIRMED',finished=? WHERE id=?", (now, task_id))
            self.update(c, 'job', job, phase='CLOSED_UNCONFIRMED', updated=now)
            result = self.emit_status(c, task_id, VideoStatus.CLOSED_UNCONFIRMED, now=now)
            return {**result, 'state': 'CLOSED_UNCONFIRMED', 'resubmitted': False, 'usage_restored': False}
