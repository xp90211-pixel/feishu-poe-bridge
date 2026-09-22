"""Inactive first-turn attachment completion and atomic, frozen-route outbox.

Only an explicit v9 preview uses this class. It grants no further browser action.
"""
import copy
import json
import re
import time
import uuid

from .attachment_question_submit import AttachmentQuestionSubmitSession, check_submit_record, rounded_size_files, thumbnail_files
from .attachment_file_selection import _audit, _same
from .attachment_repository import require, hex_id, milliseconds
from .attachment_transfer import canonical, sha256
from .attachment_notices import DELIVERY_STATES
from .domain import BridgeError
from .poe_text import BOT, CHAT, MESSAGE, question_display, text_hash, text_valid
from .poe_test import fingerprint

AUDIT_TYPE = 'attachment_answer_complete'
EXECUTION_PHASE = 'ATTACHMENT_COMPLETED'


def answer_ui(chat_url, user_id, assistant_id, answer, file_count, rounded=0, thumbnails=0, *, png_source=None):
    return {'mode': 'poe_attachment_answer_inspection', 'poe_send_enabled': False,
        'file_selection_enabled': False, 'upload_verified': False, 'file_bytes_verified': False,
        'pre_submit_upload_verified': False, 'ok': True, 'code': 'POE_ATTACHMENT_ANSWER_OBSERVED' + ('_PNG_THUMBNAIL' if thumbnails else '_ROUNDED_SIZE' if rounded else ''),
        'complete': True, 'chat_url': chat_url, 'posted_files_observed': True,
        'posted_files': file_count, 'exact_metadata_match': rounded == thumbnails == 0,
        **({'thumbnail_files': thumbnails} if thumbnails else {}),
        **({'png_source': copy.deepcopy(png_source)} if png_source is not None else {}),
        **({'rounded_size_files': rounded} if rounded else {}),
        'user_message_id': user_id, 'assistant_message_id': assistant_id, 'answer': answer}


def complete_request(submit, binding, ui, request_id, interval_ms):
    permit = submit['permit']
    return {'format': 'attachment_answer_complete_request_v1', 'request_id': request_id,
        **{k: permit[k] for k in ('submit_id', 'intent_id', 'selection_id', 'context_id',
            'manifest_sha256', 'question_sha256', 'preparation_sha256', 'deadline_ms')},
        **{k: binding[k] for k in ('tab_id', 'document_id', 'target_url', 'history_sha256')},
        'first_observation_sha256': sha256(canonical(ui)), 'observation_interval_ms': interval_ms,
        'ui': copy.deepcopy(ui)}


def _valid_ui(value, files):
    code = 'ATTACHMENT_ANSWER_EVIDENCE_INVALID'
    require(type(value) is dict, code)
    url, uid, aid, answer = (value.get(k) for k in ('chat_url', 'user_message_id', 'assistant_message_id', 'answer'))
    require(type(url) is str and CHAT.fullmatch(url)
        and type(uid) is str and MESSAGE.fullmatch(uid) and type(aid) is str and MESSAGE.fullmatch(aid)
        and uid != aid and text_valid(answer, 4000) and '\x7f' not in answer, code)
    rounded = rounded_size_files(value, files, code)
    thumbnails = thumbnail_files(value, files, code)
    source = None
    if 'png_source' in value:
        source = value['png_source']
        require(len(files) == 1 and files[0]['mime'] == 'image/png' and type(source) is dict
                and set(source) == {'format', 'id'} and source['format'] == 'poe_png_source_v1'
                and type(source['id']) is str and re.fullmatch('[0-9a-f]{64}', source['id']), code)
    expected = answer_ui(url, uid, aid, answer, len(files), rounded, thumbnails, png_source=source)
    _same(value, expected, code)
    return expected


def _terminal(c, before, record, *, pending=False):
    """Verify the atomic result without requiring a still-live grant after commit."""
    code = 'ATTACHMENT_COMPLETION_RECORD_CHANGED'
    task_id, ui = before['task']['id'], record['request']['ui']
    task = c.execute('SELECT * FROM tasks WHERE id=?', (task_id,)).fetchone()
    job = c.execute('SELECT * FROM attachment_upload_jobs WHERE task_id=?', (task_id,)).fetchone()
    proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()
    session = c.execute('SELECT * FROM poe_text_sessions WHERE id=?', (before['session']['id'],)).fetchone()
    require(all(r is not None for r in (task, job, proof, session)), code)
    now = record['created_ms'] / 1000
    expected_task = {**before['task'], 'state': 'SUCCEEDED', 'result': record['result'], 'finished': now}
    expected_job = {**before['job'], 'phase': 'SUCCEEDED', 'error': None, 'updated': now}
    expected_proof = {**before['proof'], 'phase': EXECUTION_PHASE, 'chat_url': ui['chat_url'],
        'user_message_id': ui['user_message_id'], 'assistant_message_id': ui['assistant_message_id'],
        'answer_hash': text_hash(ui['answer']), 'updated': now}
    expected_session = {**before['session'], 'chat_url': ui['chat_url'], 'history': canonical(record['history']).decode()}
    for actual, expected in ((task, expected_task), (job, expected_job), (proof, expected_proof), (session, expected_session)):
        _same(dict(actual), expected, code)
    stored = _audit(c, task_id, AUDIT_TYPE, 'QUESTION_SUBMIT_INTENT',
        {'format', 'completion_id', 'created_ms', 'submit_record_sha256', 'request', 'history', 'result', 'outbox_id'})
    _same(stored, record, code)
    for kind, expected in before['journals'].items():
        rows = c.execute('SELECT decision FROM review_audit WHERE object_type=? AND object_id=?', (kind, task_id)).fetchall()
        require(len(rows) == 1 and rows[0][0] == expected, code)
    outbox = c.execute('SELECT * FROM outbox WHERE id=?', (record['outbox_id'],)).fetchone()
    snapshot = json.loads(task['snapshot'])
    require(outbox is not None and outbox['scope'] == task['scope'] and outbox['chat_id'] == snapshot['reply_chat_id']
        and outbox['content'] == record['result'] and outbox['created'] == now
        and outbox['state'] in ({'PENDING'} if pending else DELIVERY_STATES), code)
    parameter = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?', (task_id,)).fetchone()
    _same(dict(parameter) if parameter is not None else None, before['parameter'], code)


class AttachmentCompletionSession(AttachmentQuestionSubmitSession):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._completion = None

    @staticmethod
    def _parameter_record(submit, binding, snapshot):
        return {'task_id': binding['task_id'], 'config_version': snapshot['config_version'],
            'expected_hash': fingerprint(snapshot['settings']), 'observed': canonical(snapshot['settings']).decode(),
            'document_id': binding['document_id'], 'tab_id': binding['tab_id'],
            'checked_at': submit['created_ms']/1000, 'before_submit_at': submit['created_ms']/1000}

    def _record_prepared_parameters(self, c, record, binding, snapshot):
        parameter = self._parameter_record(record, binding, snapshot)
        require(c.execute('SELECT 1 FROM poe_text_parameter_checks WHERE task_id=?',
            (binding['task_id'],)).fetchone() is None, 'ATTACHMENT_COMPLETION_PARAMETER_CONFLICT')
        c.execute('INSERT INTO poe_text_parameter_checks(task_id,config_version,expected_hash,observed,document_id,tab_id,checked_at,before_submit_at) '
            'VALUES(?,?,?,?,?,?,?,?)', tuple(parameter.values()))
        _same(dict(c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?',
            (binding['task_id'],)).fetchone()), parameter, 'ATTACHMENT_COMPLETION_PARAMETER_CHANGED')

    def complete_answer(self, request):
        with self._mutex:
            try:
                require(self._completion is None and self._state == 'OPEN', 'ATTACHMENT_COMPLETION_ALREADY_CLOSED')
                require(self._submit_record is not None, 'ATTACHMENT_COMPLETION_SUBMIT_REQUIRED')
                self._time()
                with self.repository.store.transaction() as c:
                    rows, binding = self.repository._bound(c, self._claim)
                    task, job, session = rows[3], rows[4], rows[6]
                    proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task['id'],)).fetchone()
                    submit = check_submit_record(c, rows, binding, proof)
                    _same(submit, self._submit_record, 'ATTACHMENT_QUESTION_SUBMIT_RECORD_CHANGED')
                    require(type(request) is dict and hex_id(request.get('request_id')),
                        'ATTACHMENT_COMPLETION_REQUEST_INVALID')
                    interval = request.get('observation_interval_ms')
                    require(type(interval) is int and 500 <= interval <= 5000, 'ATTACHMENT_COMPLETION_REQUEST_INVALID')
                    ui = _valid_ui(request.get('ui'), self._intent_manifest['files'])
                    _same(request, complete_request(submit, binding, ui, request['request_id'], interval),
                        'ATTACHMENT_COMPLETION_REQUEST_INVALID')
                    require(request['request_id'] not in {r['request']['request_id'] for r in
                        (self._intent_record, self._selection_record, self._submit_record)}, 'ATTACHMENT_COMPLETION_REQUEST_REUSED')
                    require(session['chat_url'] is None and json.loads(session['history']) == []
                        and json.loads(rows[7]['base_history']) == [], 'ATTACHMENT_COMPLETION_HISTORY_CHANGED')
                    require(c.execute('SELECT 1 FROM poe_text_sessions WHERE chat_url=? AND id<>?',
                        (ui['chat_url'], session['id'])).fetchone() is None
                        and c.execute('SELECT 1 FROM poe_execution WHERE task_id<>? AND (chat_url=? '
                            'OR user_message_id IN (?,?) OR assistant_message_id IN (?,?))',
                            (task['id'], ui['chat_url'], ui['user_message_id'], ui['assistant_message_id'],
                             ui['user_message_id'], ui['assistant_message_id'])).fetchone() is None,
                        'ATTACHMENT_COMPLETION_CHAT_ALREADY_BOUND')
                    snapshot = json.loads(task['snapshot']); now = milliseconds(time.time())
                    require(now < submit['permit']['deadline_ms'], 'ATTACHMENT_COMPLETION_EXPIRED')
                    require(now - submit['created_ms'] >= interval, 'ATTACHMENT_COMPLETION_OBSERVATION_TOO_EARLY')
                    outbox_id = sha256(('result:'+task['id']).encode())[:40]
                    require(c.execute('SELECT 1 FROM outbox WHERE id=?', (outbox_id,)).fetchone() is None
                        and c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                            (AUDIT_TYPE, task['id'])).fetchone() is None, 'ATTACHMENT_COMPLETION_RESULT_CONFLICT')
                    history = [{'user_message_id': ui['user_message_id'], 'assistant_message_id': ui['assistant_message_id'],
                        'question_hash': text_hash(question_display(snapshot['question'])), 'answer_hash': text_hash(ui['answer'])}]
                    record = {'format': 'attachment_answer_complete_record_v1', 'completion_id': uuid.uuid4().hex,
                        'created_ms': now, 'submit_record_sha256': sha256(canonical(submit)), 'request': copy.deepcopy(request),
                        'history': history, 'result': '[Poe / '+BOT+']\n'+ui['answer'], 'outbox_id': outbox_id}
                    parameter = self._parameter_record(submit, binding, snapshot)
                    saved_parameter = c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?', (task['id'],)).fetchone()
                    _same(dict(saved_parameter) if saved_parameter is not None else None, parameter,
                        'ATTACHMENT_COMPLETION_PARAMETER_CHANGED')
                    kinds = ('attachment_upload_intent', 'attachment_file_selection_intent',
                        'attachment_file_selection_result', 'attachment_question_submit_intent')
                    before = {'task': dict(task), 'job': dict(job), 'session': dict(session), 'proof': dict(proof),
                        'parameter': parameter, 'journals': {kind: c.execute('SELECT decision FROM review_audit WHERE '
                            'object_type=? AND object_id=?', (kind, task['id'])).fetchone()[0] for kind in kinds}}
                    before['draft']=dict(c.execute('SELECT * FROM attachment_drafts WHERE id=?',(snapshot['draft_id'],)).fetchone())
                    before['files']=[dict(row) for row in c.execute('SELECT * FROM attachment_files WHERE draft_id=? ORDER BY created,id',
                        (snapshot['draft_id'],)).fetchall()]
                    before['upload_grant']=dict(rows[2])
                    seconds = now/1000
                    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                        (AUDIT_TYPE, task['id'], 'QUESTION_SUBMIT_INTENT', canonical(record).decode(), seconds))
                    c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?", (record['result'], seconds, task['id']))
                    c.execute("UPDATE attachment_upload_jobs SET phase='SUCCEEDED',error=NULL,updated=? WHERE task_id=?", (seconds, task['id']))
                    c.execute('UPDATE poe_execution SET phase=?,chat_url=?,user_message_id=?,assistant_message_id=?,answer_hash=?,updated=? WHERE task_id=?',
                        (EXECUTION_PHASE, ui['chat_url'], ui['user_message_id'], ui['assistant_message_id'], text_hash(ui['answer']), seconds, task['id']))
                    c.execute('UPDATE poe_text_sessions SET chat_url=?,history=? WHERE id=?',
                        (ui['chat_url'], canonical(history).decode(), session['id']))
                    c.execute('INSERT INTO outbox(id,scope,chat_id,content,created) VALUES(?,?,?,?,?)',
                        (outbox_id, task['scope'], snapshot['reply_chat_id'], record['result'], seconds))
                    from .attachment_finalization import finalize_batch, check_finalized
                    finalize_batch(c,before,record); self._time()
                # No successful receipt is returned from an uncommitted transaction.
                self._completion = copy.deepcopy(record)
                with self.repository.store.transaction() as c: check_finalized(c, before, record)
                self._finish_locked('ATTACHMENT_HOST_DISCONNECTED')
                require(self._state == 'CLOSED', 'ATTACHMENT_COMPLETION_CLOSE_FAILED')
                self._code = 'ATTACHMENT_ANSWER_RECORDED'
                return {'format': 'attachment_answer_complete_receipt_v1', 'completion_id': record['completion_id'],
                    'submit_id': request['submit_id'], 'request_sha256': sha256(canonical(request)),
                    'answer_recorded': True, 'outbox_recorded': True, 'poe_send_enabled': False,
                    'file_selection_enabled': False, 'upload_verified': False}
            except Exception as exc:
                code = exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_COMPLETION_FAILED'
                self._finish_locked(code)
                raise BridgeError(code) from None
