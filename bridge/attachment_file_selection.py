"""Opt-in durable file-selection permit and UI observation, never send proof.

Only a consumed, explicitly approved attachment task can reach this session.
The old upload-intent receipt remains incapable of selecting files. Once the
new permit is committed, a lost reply or process exit requires review.
"""
import copy
import json
import time
import uuid

from .attachment_upload_intent import AttachmentUploadIntentSession, check_record
from .attachment_repository import require, hex_id, milliseconds
from .attachment_transfer import canonical, sha256
from .domain import BridgeError

INTENT_PHASE = 'FILE_SELECTION_INTENT'
OBSERVED_PHASE = 'FILE_CARDS_OBSERVED'
PHASES = {INTENT_PHASE: 'ATTACHMENT_FILE_SELECTION_INTENT',
          OBSERVED_PHASE: 'ATTACHMENT_FILE_CARDS_OBSERVED',
          'QUESTION_SUBMIT_INTENT': 'ATTACHMENT_QUESTION_SUBMIT_INTENT'}
AUDIT_INTENT = 'attachment_file_selection_intent'
AUDIT_RESULT = 'attachment_file_selection_result'
CONTEXT = ('tab_id', 'document_id', 'target_url', 'history_sha256')


def selection_request(intent, binding, request_id):
    return {'format': 'attachment_file_selection_request_v1', 'request_id': request_id,
        'intent_id': intent['intent_id'], **{k: intent['offer'][k] for k in
            ('context_id', 'manifest_sha256', 'deadline_ms')},
        **{k: binding[k] for k in CONTEXT}}


def observed_result():
    # Exact successful PoeFileSelection result. The true review flag reflects
    # that card observation alone cannot prove a completed upload or submission.
    return {'ok': True, 'state': 'OBSERVED', 'code': 'POE_FILE_SELECTION_CARDS_OBSERVED',
        'selection_attempted': True, 'input_bytes_verified': True, 'ui_cards_matched': True,
        'events_dispatched': 2, 'manual_review_required': True,
        'prepared_files': 0, 'buffered_bytes': 0, 'file_selection_enabled': False,
        'poe_send_enabled': False, 'upload_verified': False}


def result_request(permit, binding):
    return {'format': 'attachment_file_selection_result_v1',
        **{k: permit[k] for k in ('intent_id', 'selection_id', 'context_id', 'manifest_sha256', 'deadline_ms')},
        **{k: binding[k] for k in CONTEXT}, 'result': observed_result()}


def _same(actual, expected, code):
    require(canonical(actual) == canonical(expected), code)


def _audit(c, task_id, kind, previous, keys):
    code = 'ATTACHMENT_SELECTION_RECORD_CHANGED'
    rows = c.execute('SELECT * FROM review_audit WHERE object_type=? AND object_id=?', (kind, task_id)).fetchall()
    require(len(rows) == 1, code)
    row = rows[0]
    try:
        raw = row['decision']
        require(type(raw) is str and len(raw) <= 16000, code)
        record = json.loads(raw)
        require(type(record) is dict and set(record) == keys and canonical(record).decode() == raw
            and row['previous_state'] == previous and type(record['created_ms']) is int
            and 0 < record['created_ms'] <= milliseconds(time.time())
            and row['created'] == record['created_ms'] / 1000, code)
        return record
    except (ValueError, KeyError, TypeError, OverflowError):
        raise BridgeError(code) from None


def check_selection_records(c, rows, binding, proof):
    """Called inside the repository's existing write transaction."""
    code = 'ATTACHMENT_SELECTION_RECORD_CHANGED'
    intent = check_record(c, rows, binding, proof)
    task, job = rows[3], rows[4]
    require(job['phase'] in PHASES and proof['phase'] == PHASES[job['phase']], code)
    record = _audit(c, task['id'], AUDIT_INTENT, 'UPLOAD_INTENT',
        {'format', 'created_ms', 'intent_sha256', 'request', 'permit'})
    require(record['format'] == 'attachment_file_selection_record_v1'
        and record['intent_sha256'] == sha256(canonical(intent))
        and record['created_ms'] >= intent['created_ms'], code)
    request, permit = record['request'], record['permit']
    require(type(request) is dict and hex_id(request.get('request_id'))
        and type(permit) is dict and hex_id(permit.get('selection_id')), code)
    _same(request, selection_request(intent, binding, request['request_id']), code)
    _same(permit, {'format': 'attachment_file_selection_permit_v1', 'intent_id': intent['intent_id'],
        'selection_id': permit['selection_id'],
        **{k: intent['offer'][k] for k in ('context_id', 'manifest_sha256', 'deadline_ms')},
        'file_selection_enabled': True, 'poe_send_enabled': False, 'upload_verified': False}, code)
    require(record['created_ms'] < permit['deadline_ms'], code)
    observed = None
    if job['phase'] in (OBSERVED_PHASE, 'QUESTION_SUBMIT_INTENT'):
        observed = _audit(c, task['id'], AUDIT_RESULT, INTENT_PHASE,
            {'format', 'created_ms', 'selection_sha256', 'request'})
        require(observed['format'] == 'attachment_file_selection_observation_record_v1'
            and record['created_ms'] <= observed['created_ms'] < permit['deadline_ms']
            and observed['selection_sha256'] == sha256(canonical(record)), code)
        _same(observed['request'], result_request(permit, binding), code)
    else:
        require(c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
            (AUDIT_RESULT, task['id'])).fetchone() is None, code)
    return record, observed


class AttachmentFileSelectionSession(AttachmentUploadIntentSession):
    def __init__(self, repository, **kwargs):
        super().__init__(repository, **kwargs)
        self._selection_record = self._selection_result = None

    def _selection_ready(self):
        require(self._state == 'OPEN' and self._claim is not None and self._intent_record is not None,
            'ATTACHMENT_SELECTION_NOT_READY')
        require(self._process_lock.file is not None and not self._process_lock.file.closed,
            'ATTACHMENT_EXECUTOR_LOCK_REQUIRED')
        self._time()

    def authorize_file_selection(self, request):
        with self._mutex:
            try:
                self._selection_ready()
                require(self._selection_record is None, 'ATTACHMENT_SELECTION_ALREADY_AUTHORIZED')
                with self.repository.store.transaction() as c:
                    rows, binding = self.repository._bound(c, self._claim)
                    require(rows[4]['phase'] == 'UPLOAD_INTENT', 'ATTACHMENT_SELECTION_ALREADY_AUTHORIZED')
                    proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (self._claim['task_id'],)).fetchone()
                    intent = check_record(c, rows, binding, proof)
                    _same(intent, self._intent_record, 'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED')
                    require(type(request) is dict and hex_id(request.get('request_id')), 'ATTACHMENT_SELECTION_REQUEST_INVALID')
                    _same(request, selection_request(intent, binding, request['request_id']), 'ATTACHMENT_SELECTION_REQUEST_INVALID')
                    now = milliseconds(time.time())
                    permit = {'format': 'attachment_file_selection_permit_v1',
                        'intent_id': intent['intent_id'], 'selection_id': uuid.uuid4().hex,
                        **{k: intent['offer'][k] for k in ('context_id', 'manifest_sha256', 'deadline_ms')},
                        'file_selection_enabled': True, 'poe_send_enabled': False, 'upload_verified': False}
                    record = {'format': 'attachment_file_selection_record_v1', 'created_ms': now,
                        'intent_sha256': sha256(canonical(intent)), 'request': copy.deepcopy(request), 'permit': permit}
                    self._write(c, record, AUDIT_INTENT, 'UPLOAD_INTENT', INTENT_PHASE)
                    self.repository._bound(c, self._claim)
                    self._time()
                self._selection_record = copy.deepcopy(record)
                self._time(); self.repository.check_claim(self._claim); self._time()
                return copy.deepcopy(permit)
            except Exception as exc:
                self._selection_fail(exc)

    def _write(self, c, record, kind, previous, phase):
        task_id, now = self._claim['task_id'], record['created_ms'] / 1000
        c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
            (kind, task_id, previous, canonical(record).decode(), now))
        c.execute('UPDATE attachment_upload_jobs SET phase=?,updated=? WHERE task_id=?', (phase, now, task_id))
        c.execute('UPDATE poe_execution SET phase=?,updated=? WHERE task_id=?', (PHASES[phase], now, task_id))

    def record_file_selection(self, request):
        with self._mutex:
            try:
                self._selection_ready()
                require(self._selection_record is not None, 'ATTACHMENT_SELECTION_PERMIT_REQUIRED')
                require(self._selection_result is None, 'ATTACHMENT_SELECTION_RESULT_ALREADY_RECORDED')
                with self.repository.store.transaction() as c:
                    rows, binding = self.repository._bound(c, self._claim)
                    require(rows[4]['phase'] == INTENT_PHASE, 'ATTACHMENT_SELECTION_RESULT_ALREADY_RECORDED')
                    proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (self._claim['task_id'],)).fetchone()
                    record, _ = check_selection_records(c, rows, binding, proof)
                    _same(record, self._selection_record, 'ATTACHMENT_SELECTION_RECORD_CHANGED')
                    _same(request, result_request(record['permit'], binding), 'ATTACHMENT_SELECTION_RESULT_UNVERIFIED')
                    result = {'format': 'attachment_file_selection_observation_record_v1',
                        'created_ms': milliseconds(time.time()), 'selection_sha256': sha256(canonical(record)),
                        'request': copy.deepcopy(request)}
                    self._write(c, result, AUDIT_RESULT, INTENT_PHASE, OBSERVED_PHASE)
                    self.repository._bound(c, self._claim); self._time()
                self._selection_result = copy.deepcopy(result)
                self._time(); self.repository.check_claim(self._claim); self._time()
                return {'ok': True, 'code': 'ATTACHMENT_FILE_SELECTION_RECORDED',
                    **{k: record['permit'][k] for k in ('intent_id', 'selection_id', 'context_id', 'manifest_sha256', 'deadline_ms')},
                    'file_cards_observed': True, 'file_selection_enabled': False,
                    'poe_send_enabled': False, 'upload_verified': False}
            except Exception as exc:
                self._selection_fail(exc)

    def _selection_fail(self, exc):
        code = exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_SELECTION_FAILED'
        self._finish_locked(code)
        raise BridgeError(code) from None

    def check(self):
        with self._mutex:
            result = super().check()
            if self._state == 'OPEN' and self._selection_record is not None:
                try:
                    with self.repository.store.transaction() as c:
                        rows, binding = self.repository._bound(c, self._claim)
                        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (self._claim['task_id'],)).fetchone()
                        stored, observed = check_selection_records(c, rows, binding, proof)
                        _same(stored, self._selection_record, 'ATTACHMENT_SELECTION_RECORD_CHANGED')
                        _same(observed, self._selection_result, 'ATTACHMENT_SELECTION_RECORD_CHANGED')
                    self._time()
                except Exception as exc:
                    self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_SELECTION_FAILED')
                    result = self.status
            return result
