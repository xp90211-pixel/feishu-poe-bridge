"""Opt-in question submit intent after a committed, complete file selection.

This stage permits one button attempt; it is not an upload or answer receipt.
The default Native host never instantiates this class. Lost acknowledgements,
disconnects and restarts keep the consumed job in review, without reissuing.
"""
import copy
import json
import time
import uuid

from .attachment_file_selection import (AttachmentFileSelectionSession,
    check_selection_records, _audit, _same)
from .attachment_repository import require, hex_id, milliseconds
from .attachment_transfer import canonical, sha256
from .domain import BridgeError
from .poe_text import ENTRY

PHASE = 'QUESTION_SUBMIT_INTENT'
EXECUTION_PHASE = 'ATTACHMENT_QUESTION_SUBMIT_INTENT'
AUDIT_TYPE = 'attachment_question_submit_intent'


def rounded_size_files(ui, files, code):
    """Validate UI-only rounding against an already verified frozen manifest."""
    require(type(ui) is dict, code)
    if 'rounded_size_files' not in ui:
        return 0
    count = ui['rounded_size_files']
    require(type(count) is int and 1 <= count <= sum(
        f['mime'] == 'text/plain' and f['size'] in (65536, 32768) or
        f['mime'] == 'application/pdf' and f['size'] in (1805, 1929, 1933, 65536) for f in files), code)
    return count


def thumbnail_files(ui, files, code):
    """PNG uses decoded thumbnail dimensions, never a displayed byte-size claim."""
    require(type(ui) is dict, code)
    if 'thumbnail_files' not in ui:
        require(not any(f['mime'] == 'image/png' for f in files), code)
        return 0
    count = ui['thumbnail_files']
    require(type(count) is int and count == 1 and len(files) == 1
        and files[0]['mime'] == 'image/png' and 'rounded_size_files' not in ui, code)
    return count


def question_ui(file_count, rounded=0, thumbnails=0):
    return {'mode': 'poe_attachment_question_ui_inspection', 'poe_send_enabled': False,
        'upload_verified': False, 'file_bytes_verified': False, 'context_verified': False,
        'ok': True, 'code': 'POE_ATTACHMENT_QUESTION_UI_MATCH' + ('_PNG_THUMBNAIL' if thumbnails else '_ROUNDED_SIZE' if rounded else ''),
        'draft_state': 'matching_question_and_files', 'visible_files': file_count,
        'exact_metadata_match': rounded == thumbnails == 0, 'send_control_enabled': True, 'question_matched': True,
        **({'thumbnail_files': thumbnails} if thumbnails else {}),
        **({'rounded_size_files': rounded} if rounded else {})}


def preparation_proof(intent, selection, binding, snapshot):
    return {'format': 'attachment_question_preparation_v1', 'task_id': binding['task_id'],
        'selection_id': selection['permit']['selection_id'],
        'manifest_sha256': intent['offer']['manifest_sha256'],
        'question_sha256': sha256(snapshot['question'].encode('utf-8')),
        'deadline_ms': intent['offer']['deadline_ms'],
        'parameters': copy.deepcopy(snapshot['settings']), 'parameter_version': snapshot['config_version'],
        'panel_closed': True, 'poe_send_enabled': False, 'file_selection_enabled': False, 'upload_verified': False}


def submit_request(intent, selection, binding, snapshot, request_id, rounded=0, thumbnails=0):
    return {'format': 'attachment_question_submit_request_v2', 'request_id': request_id,
        'intent_id': intent['intent_id'], 'selection_id': selection['permit']['selection_id'],
        **{k: intent['offer'][k] for k in ('context_id', 'manifest_sha256', 'deadline_ms')},
        **{k: binding[k] for k in ('tab_id', 'document_id', 'target_url', 'history_sha256')},
        'question_sha256': sha256(snapshot['question'].encode('utf-8')),
        'preparation': preparation_proof(intent, selection, binding, snapshot),
        'ui': question_ui(len(intent['byte_manifest']['files']), rounded, thumbnails)}


def submit_permit(request, submit_id):
    return {'format': 'attachment_question_submit_permit_v2', 'submit_id': submit_id,
        **{k: request[k] for k in ('intent_id', 'selection_id', 'context_id', 'manifest_sha256',
            'question_sha256', 'deadline_ms')},
        'request_sha256': sha256(canonical(request)), 'preparation_sha256': sha256(canonical(request['preparation'])), 'max_clicks': 1,
        'poe_send_enabled': True, 'file_selection_enabled': False, 'upload_verified': False}


def _snapshot(rows, binding):
    require(binding['target_url'] == ENTRY and json.loads(rows[6]['history']) == [],
        'ATTACHMENT_QUESTION_FIRST_TURN_REQUIRED')
    return json.loads(rows[3]['snapshot'])


def check_submit_record(c, rows, binding, proof):
    code = 'ATTACHMENT_QUESTION_SUBMIT_RECORD_CHANGED'
    selection, observed = check_selection_records(c, rows, binding, proof)
    require(rows[4]['phase'] == PHASE and proof['phase'] == EXECUTION_PHASE and observed is not None, code)
    record = _audit(c, rows[3]['id'], AUDIT_TYPE, 'FILE_CARDS_OBSERVED',
        {'format', 'created_ms', 'selection_sha256', 'observation_sha256', 'request', 'permit'})
    require(record['format'] == 'attachment_question_submit_record_v2'
        and record['selection_sha256'] == sha256(canonical(selection))
        and record['observation_sha256'] == sha256(canonical(observed))
        and observed['created_ms'] <= record['created_ms'] < selection['permit']['deadline_ms'], code)
    request, permit = record['request'], record['permit']
    require(type(request) is dict and hex_id(request.get('request_id'))
        and type(permit) is dict and hex_id(permit.get('submit_id')), code)
    from .attachment_upload_intent import check_record
    intent = check_record(c, rows, binding, proof)
    rounded = rounded_size_files(request.get('ui'), intent['byte_manifest']['files'], code)
    thumbnails = thumbnail_files(request.get('ui'), intent['byte_manifest']['files'], code)
    _same(request, submit_request(intent, selection, binding, _snapshot(rows, binding), request['request_id'], rounded, thumbnails), code)
    _same(permit, submit_permit(request, permit['submit_id']), code)
    require(permit['submit_id'] not in (permit['intent_id'], permit['selection_id'])
        and request['request_id'] not in (intent['request']['request_id'], selection['request']['request_id']), code)
    return record


class AttachmentQuestionSubmitSession(AttachmentFileSelectionSession):
    def __init__(self, repository, **kwargs):
        super().__init__(repository, **kwargs)
        self._submit_record = None

    def _record_prepared_parameters(self, c, record, binding, snapshot):
        """The v9 preview records readback in this same submit transaction."""


    def authorize_question_submit(self, request):
        with self._mutex:
            try:
                self._selection_ready()
                require(self._selection_result is not None, 'ATTACHMENT_QUESTION_SELECTION_REQUIRED')
                require(self._submit_record is None, 'ATTACHMENT_QUESTION_ALREADY_AUTHORIZED')
                with self.repository.store.transaction() as c:
                    rows, binding = self.repository._bound(c, self._claim)
                    require(rows[4]['phase'] == 'FILE_CARDS_OBSERVED', 'ATTACHMENT_QUESTION_ALREADY_AUTHORIZED')
                    proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (self._claim['task_id'],)).fetchone()
                    selection, observed = check_selection_records(c, rows, binding, proof)
                    _same(selection, self._selection_record, 'ATTACHMENT_SELECTION_RECORD_CHANGED')
                    _same(observed, self._selection_result, 'ATTACHMENT_SELECTION_RECORD_CHANGED')
                    require(type(request) is dict and hex_id(request.get('request_id')), 'ATTACHMENT_QUESTION_REQUEST_INVALID')
                    snapshot = _snapshot(rows, binding)
                    rounded = rounded_size_files(request.get('ui'), self._intent_record['byte_manifest']['files'],
                        'ATTACHMENT_QUESTION_REQUEST_INVALID')
                    thumbnails = thumbnail_files(request.get('ui'), self._intent_record['byte_manifest']['files'],
                        'ATTACHMENT_QUESTION_REQUEST_INVALID')
                    _same(request, submit_request(self._intent_record, selection, binding, snapshot, request['request_id'], rounded, thumbnails),
                        'ATTACHMENT_QUESTION_REQUEST_INVALID')
                    require(request['request_id'] not in (self._intent_record['request']['request_id'],
                        selection['request']['request_id']), 'ATTACHMENT_QUESTION_REQUEST_REUSED')
                    permit = submit_permit(request, uuid.uuid4().hex)
                    record = {'format': 'attachment_question_submit_record_v2',
                        'created_ms': milliseconds(time.time()),
                        'selection_sha256': sha256(canonical(selection)), 'observation_sha256': sha256(canonical(observed)),
                        'request': copy.deepcopy(request), 'permit': permit}
                    task_id, now = self._claim['task_id'], record['created_ms'] / 1000
                    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                        (AUDIT_TYPE, task_id, 'FILE_CARDS_OBSERVED', canonical(record).decode(), now))
                    c.execute('UPDATE attachment_upload_jobs SET phase=?,updated=? WHERE task_id=?', (PHASE, now, task_id))
                    c.execute('UPDATE poe_execution SET phase=?,updated=? WHERE task_id=?', (EXECUTION_PHASE, now, task_id))
                    self._record_prepared_parameters(c, record, binding, snapshot)
                    self.repository._bound(c, self._claim); self._time()
                # A caller never receives a permit from inside an uncommitted transaction.
                self._submit_record = copy.deepcopy(record)
                self._time(); self.repository.check_claim(self._claim); self._time()
                return copy.deepcopy(permit)
            except Exception as exc:
                code = exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_QUESTION_SUBMIT_FAILED'
                self._finish_locked(code)
                raise BridgeError(code) from None

    def check(self):
        with self._mutex:
            result = super().check()
            if self._state == 'OPEN' and self._submit_record is not None:
                try:
                    with self.repository.store.transaction() as c:
                        rows, binding = self.repository._bound(c, self._claim)
                        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (self._claim['task_id'],)).fetchone()
                        _same(check_submit_record(c, rows, binding, proof), self._submit_record,
                            'ATTACHMENT_QUESTION_SUBMIT_RECORD_CHANGED')
                    self._time()
                except Exception as exc:
                    self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_QUESTION_SUBMIT_FAILED')
                    result = self.status
            return result
