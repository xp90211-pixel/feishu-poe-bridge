"""Task-bound attachment diagnostics. Never grants or replays a browser action."""
import argparse
from contextlib import closing
import copy
import json
from pathlib import Path
import sqlite3
import time

from .attachment_notices import load_task
from .attachment_repository import require, hex_id
from .attachment_transfer import canonical, sha256
from .domain import BridgeError

CAPABILITY = 'attachment_browser_failure_v1'
BROWSER_AUDIT = 'attachment_browser_failure'
CLOSE_AUDIT = 'attachment_native_close'
# Fixed vocabulary shared with the packaged extension; no namespace wildcards.
FAILURE_PHASES = {
    "ATTACHMENT_COMPLETION_USER_INTERACTION": frozenset(["SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_PAGE_FAILED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_CLOCK_CHANGED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_EXPIRED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_DOCUMENT_CHANGED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_PAGE_CHANGED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_SELECTION_FAILED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_ACTION_ORDER": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "ATTACHMENT_COMPLETION_ANSWER_UNRECORDED": frozenset(["NOT_STARTED","SELECTING","PREPARING","SUBMITTING","CLICK_ATTEMPTED","OBSERVING"]),
    "POE_FILE_SELECTION_BYTES_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_DOCUMENT_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_DRAFT_NOT_EMPTY": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_FILES_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_INPUT_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_INPUT_NOT_EMPTY": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_MANIFEST_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_PERMIT_INVALID": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_PERMIT_USED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_UI_UNVERIFIED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_CLOCK_CHANGED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_EXPIRED": frozenset(["SELECTING"]),
    "POE_FILE_SELECTION_TIMEOUT": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_EVENT_INVALID": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_EVENT_REJECTED": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_LIST_INVALID": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_NODE_INVALID": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_PLATFORM_UNAVAILABLE": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_STAGE_FAILED": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_STAGE_INVALID": frozenset(["SELECTING"]),
    "POE_FILE_INPUT_STAGE_MISSING": frozenset(["SELECTING"]),
    "ATTACHMENT_PREPARATION_ALREADY_USED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_CLOCK_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DEADLINE_INVALID": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DOCUMENT_BUSY": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DOCUMENT_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DOM_FAILED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DRAFT_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_DRAFT_UNVERIFIED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_EXPIRED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_HISTORY_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_MANIFEST_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_PAGE_BLOCKED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_PANEL_TIMEOUT": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_PARAMETERS_CHANGED": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_READBACK_UNSTABLE": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_SELECTION_INVALID": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_TIMEOUT": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_PREPARATION_USER_INTERACTION": frozenset(["PREPARING","SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_CLOCK_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_CONTROL_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_DEADLINE_INVALID": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_DOCUMENT_ALREADY_USED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_DOCUMENT_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_DRAFT_MISMATCH": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_EXPIRED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_HISTORY_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_MANIFEST_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_PERMIT_INVALID": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_PREPARATION_CHANGED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_PREPARATION_INVALID": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_PREPARATION_REQUIRED": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_REQUEST_INVALID": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_SELECTION_INVALID": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_QUESTION_TIMEOUT": frozenset(["SUBMITTING","CLICK_ATTEMPTED"]),
    "ATTACHMENT_ANSWER_CHANGED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_CHAT_REQUIRED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_CLOCK_CHANGED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_COMPLETION_REVERSED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_DOCUMENT_CHANGED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_EVIDENCE_INVALID": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_EXPIRED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_MESSAGE_TOO_LARGE": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_PAGE_CHANGED": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_RECEIPT_INVALID": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_REQUEST_INVALID": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_STABILITY_INVALID": frozenset(["OBSERVING"]),
    "ATTACHMENT_ANSWER_TIMEOUT": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_BOT_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_COMPOSER_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_FORMAT_UNVERIFIED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_HISTORY_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_ID_INVALID": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_INSPECTION_FAILED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_PAGE_BLOCKED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_PAGE_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_ROLE_CHANGED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_ANSWER_TEXT_INVALID": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_COUNT_MISMATCH": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_DIMENSIONS_UNVERIFIED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_LINK_UNVERIFIED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_NAME_MISMATCH": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_SIZE_UNVERIFIED": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_POSTED_TYPE_MISMATCH": frozenset(["OBSERVING"]),
    "POE_ATTACHMENT_QUESTION_MISMATCH": frozenset(["OBSERVING"]),
}

FAILURE_PHASES.update({'ATTACHMENT_SELECTION_'+suffix: frozenset({'SELECTING'}) for suffix in (
    'CLOCK_CHANGED', 'EXPIRED', 'DOCUMENT_CHANGED', 'TIMEOUT', 'DRAFT_NOT_EMPTY', 'FILES_INVALID',
    'REQUEST_INVALID', 'INTENT_INVALID', 'PERMIT_INVALID', 'RESULT_UNVERIFIED', 'RECEIPT_INVALID')})
FAILURE_PHASES.update({code: FAILURE_PHASES['ATTACHMENT_PAGE_FAILED'] for code in (
    *('ATTACHMENT_COMPLETION_PAGE_'+suffix for suffix in ('CLOCK_CHANGED', 'EXPIRED', 'DOCUMENT_CHANGED',
      'HISTORY_CHANGED', 'TIMEOUT', 'JOB_INVALID', 'HIDDEN', 'HISTORY_UNVERIFIED', 'TRANSFER_INCOMPLETE',
      'REQUEST_REPEATED', 'REQUEST_CANCELLED', 'UNRECORDED', 'TRANSFER_CLOSED', 'TRANSFER_FAILED',
      'REQUEST_ALREADY_DELIVERED', 'RECEIPT_UNEXPECTED', 'CONCURRENT_REQUEST', 'REQUEST_INVALID',
      'START_REQUIRED', 'CHANNEL_CHANGED')),
    'ATTACHMENT_PAGE_MESSAGE_TOO_LARGE', 'ATTACHMENT_PAGE_JSON_INVALID', 'ATTACHMENT_PAGE_CONTEXT_INVALID')})
FAILURE_PHASES.update({'POE_'+suffix: frozenset({'PREPARING', 'SUBMITTING', 'CLICK_ATTEMPTED'}) for suffix in (
    'ACTION_REJECTED', 'BOT_NOT_CONFIRMED', 'CHAT_NOT_EMPTY', 'COMPOSER_NOT_READY', 'DOCUMENT_ALREADY_USED',
    'DOCUMENT_SESSION_LOST', 'DOM_CHANGED', 'DRAFT_MISMATCH', 'DRAFT_NOT_EMPTY', 'HISTORY_CHANGED', 'HISTORY_INVALID',
    'INPUT_UNSUPPORTED', 'PAGE_BLOCKED', 'PAGE_BUSY', 'PAGE_CHANGED', 'PAGE_LOADING', 'PAGE_NOT_VISIBLE',
    'PARAMETERS_ALREADY_SET', 'PARAMETERS_CONTROL_DISABLED', 'PARAMETERS_CONTROLS_CHANGED', 'PARAMETERS_INPUT_UNSUPPORTED',
    'PARAMETERS_JOB_INVALID', 'PARAMETERS_NOT_VERIFIED', 'PARAMETERS_OPTIONS_CHANGED', 'PARAMETERS_PANEL_CHANGED',
    'PARAMETERS_PANEL_NOT_READY', 'PARAMETERS_PANEL_UNAVAILABLE', 'PARAMETERS_READBACK_MISMATCH', 'PREPARATION_MODE_CHANGED',
    'PREPARATION_MODE_REQUIRED', 'PREPARE_CHANGED', 'URL_REJECTED')})

# The page counter is an observation, not permission or proof of a click.
STAGES = {
    ('NOT_STARTED', 0): {'TRANSFERRING', 'BYTES_TRANSFERRED'},
    ('SELECTING', 0): {'BYTES_TRANSFERRED'},
    ('SELECTING', 1): {'UPLOAD_INTENT'},
    ('SELECTING', 2): {'FILE_SELECTION_INTENT'},
    ('SELECTING', 3): {'FILE_CARDS_OBSERVED'},
    ('PREPARING', 3): {'FILE_CARDS_OBSERVED'},
    ('SUBMITTING', 3): {'FILE_CARDS_OBSERVED'},
    ('SUBMITTING', 4): {'QUESTION_SUBMIT_INTENT'},
    ('CLICK_ATTEMPTED', 4): {'QUESTION_SUBMIT_INTENT'},
    ('OBSERVING', 4): {'QUESTION_SUBMIT_INTENT'},
}
FIELDS = {'format', 'code', 'phase', 'native_requests', 'submit_attempted', 'completion_intent',
          'transfer_id', 'context_id', 'manifest_sha256', 'deadline_ms', 'tab_id', 'document_id'}
EXECUTION_PHASES = {phase: 'ATTACHMENT_'+phase for phases in STAGES.values() for phase in phases}
EXECUTION_PHASES['TRANSFERRING'] = 'ATTACHMENT_TRANSFER'


def valid_observation(request, job_phase):
    code = 'ATTACHMENT_BROWSER_FAILURE_INVALID'
    require(type(request) is dict and set(request) == FIELDS and request['format'] == CAPABILITY, code)
    require(type(request['code']) is str and type(request['phase']) is str
            and request['phase'] in FAILURE_PHASES.get(request['code'], ()), code)
    require(type(request['native_requests']) is int
            and job_phase in STAGES.get((request['phase'], request['native_requests']), ()), code)
    require(type(request['submit_attempted']) is bool and request['submit_attempted'] ==
            (request['phase'] in ('CLICK_ATTEMPTED', 'OBSERVING'))
            and request['completion_intent'] == 'NOT_REQUESTED', code)
    require(hex_id(request['transfer_id']) and all(type(request[k]) is str and len(request[k]) == 64
            and all(ch in '0123456789abcdef' for ch in request[k]) for k in ('context_id', 'manifest_sha256'))
            and type(request['deadline_ms']) is int and request['deadline_ms'] > 0
            and type(request['tab_id']) is int and 1 <= request['tab_id'] <= 2147483647
            and type(request['document_id']) is str and 1 <= len(request['document_id']) <= 128, code)


def _one(c, kind, task_id):
    rows = c.execute('SELECT * FROM review_audit WHERE object_type=? AND object_id=? ORDER BY id',
                     (kind, task_id)).fetchall()
    require(len(rows) <= 1, 'ATTACHMENT_DIAGNOSTIC_RECORD_CONFLICT')
    return rows[0] if rows else None


def _append(c, kind, task_id, phase, record):
    require(_one(c, kind, task_id) is None, 'ATTACHMENT_DIAGNOSTIC_ALREADY_RECORDED')
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              (kind, task_id, phase, canonical(record).decode(), record['created_ms']/1000))
    saved = _one(c, kind, task_id)
    require(saved['decision'] == canonical(record).decode() and saved['previous_state'] == phase,
            'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID')


class AttachmentFailureDiagnostics:
    """Mixin for explicitly negotiated completion sessions only."""
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.failure_diagnostics_enabled = False
        self._diagnostic_close_attempted = False

    def record_browser_failure(self, request):
        with self._mutex:
            require(self.failure_diagnostics_enabled and self._state == 'OPEN' and self._claim is not None
                    and self._transfer is not None and self._intent_offer is not None and self._completion is None,
                    'ATTACHMENT_BROWSER_FAILURE_CLOSED')
            self._time()
            with self.repository.store.transaction() as c:
                rows, binding = self.repository._bound(c, self._claim)
                job = rows[4]
                valid_observation(request, job['phase'])
                offer = self._intent_offer
                require(all(type(request[k]) is type(offer[k]) and request[k] == offer[k]
                            for k in ('transfer_id', 'context_id', 'manifest_sha256', 'deadline_ms'))
                        and all(request[k] == binding[k] for k in ('tab_id', 'document_id')),
                        'ATTACHMENT_BROWSER_FAILURE_BINDING_CHANGED')
                proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (binding['task_id'],)).fetchone()
                record = {'format': 'attachment_browser_failure_record_v1', 'created_ms': int(time.time()*1000),
                    **{k: binding[k] for k in ('task_id', 'run_id', 'native_session')},
                    'binding_sha256': sha256(canonical(binding)), 'job_phase': job['phase'],
                    'execution_phase': proof['phase'], 'request_sha256': sha256(canonical(request)),
                    'request': copy.deepcopy(request)}
                _append(c, BROWSER_AUDIT, binding['task_id'], job['phase'], record)
                # Persist the first observation and the existing stop transition atomically.
                # In particular, this never alters the persisted submit evidence.
                self.repository._hold(c, binding['task_id'], request['code'])
                require(_one(c, BROWSER_AUDIT, binding['task_id'])['decision'] == canonical(record).decode()
                        and dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?',
                                          (binding['task_id'],)).fetchone()) == dict(proof),
                        'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID')
                self._time()
            self._finish_locked(request['code'])
            return {'format': 'attachment_browser_failure_receipt_v1', 'request_sha256': record['request_sha256'],
                    'recorded': True, 'poe_send_enabled': False, 'file_selection_enabled': False}

    def close(self):
        with self._mutex:
            if self.failure_diagnostics_enabled and self._claim is not None and not self._diagnostic_close_attempted:
                self._diagnostic_close_attempted = True
                try:
                    with self.repository.store.transaction() as c:
                        task, job, *_ = load_task(c, self._claim['task_id'])
                        # A committed answer remains success, even if its receipt was lost.
                        if task['state'] in ('RUNNING', 'NEEDS_REVIEW'):
                            binding = json.loads(job['binding'])
                            require(all(binding.get(k) == v for k, v in self._claim.items()),
                                    'ATTACHMENT_BROWSER_FAILURE_BINDING_CHANGED')
                            first = _one(c, BROWSER_AUDIT, task['id'])
                            if _one(c, CLOSE_AUDIT, task['id']) is None:
                                proof = c.execute('SELECT phase FROM poe_execution WHERE task_id=?', (task['id'],)).fetchone()
                                _append(c, CLOSE_AUDIT, task['id'], job['phase'], {
                                    'format': 'attachment_native_close_record_v1', 'created_ms': int(time.time()*1000),
                                    **{k: binding[k] for k in ('task_id', 'run_id', 'native_session', 'tab_id', 'document_id')},
                                    'code': 'ATTACHMENT_HOST_DISCONNECTED', 'source': 'native_session_close',
                                    'job_phase': job['phase'], 'execution_phase': proof['phase'],
                                    'browser_failure_recorded': first is not None})
                except Exception:
                    # Diagnostic storage failure must never prevent the existing hold/cleanup.
                    # The read-only view will report missing evidence, not invent a cause.
                    pass
        super().close()


def read_failure_diagnostics(database, task_id):
    """Read only; no recovery, schema creation, credentials, question or file bytes."""
    require(hex_id(task_id), 'ATTACHMENT_DIAGNOSTIC_TASK_INVALID')
    with closing(sqlite3.connect(Path(database).resolve().as_uri()+'?mode=ro', uri=True)) as c:
        c.row_factory = sqlite3.Row
        c.execute('BEGIN')  # One coherent, read-only snapshot during concurrent close.
        task = c.execute('SELECT state FROM tasks WHERE id=?', (task_id,)).fetchone()
        job = c.execute('SELECT binding FROM attachment_upload_jobs WHERE task_id=?', (task_id,)).fetchone()
        require(task is not None and job is not None, 'ATTACHMENT_DIAGNOSTIC_TASK_INVALID')
        first, closed = (_one(c, kind, task_id) for kind in (BROWSER_AUDIT, CLOSE_AUDIT))
        browser = json.loads(first['decision']) if first else None
        close = json.loads(closed['decision']) if closed else None
        binding = json.loads(job['binding']) if job['binding'] else None
        if first is not None:
            require(type(browser) is dict and set(browser) == {'format', 'created_ms', 'task_id', 'run_id', 'native_session',
                    'binding_sha256', 'job_phase', 'execution_phase', 'request_sha256', 'request'}
                    and browser['format'] == 'attachment_browser_failure_record_v1'
                    and browser['binding_sha256'] == sha256(canonical(binding))
                    and browser['request_sha256'] == sha256(canonical(browser['request']))
                    and browser['job_phase'] == first['previous_state']
                    and browser['execution_phase'] == EXECUTION_PHASES.get(browser['job_phase'])
                    and type(browser['created_ms']) is int and browser['created_ms'] > 0
                    and browser['created_ms']/1000 == first['created'],
                    'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID')
            valid_observation(browser['request'], browser['job_phase'])
            require(all(browser[k] == binding[k] for k in ('task_id', 'run_id', 'native_session'))
                    and all(browser['request'][k] == binding[k] for k in ('tab_id', 'document_id')),
                    'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID')
        if closed is not None:
            require(type(close) is dict and set(close) == {'format', 'created_ms', 'task_id', 'run_id', 'native_session', 'tab_id',
                    'document_id', 'code', 'source', 'job_phase', 'execution_phase', 'browser_failure_recorded'}
                    and close['format'] == 'attachment_native_close_record_v1'
                    and close['code'] == 'ATTACHMENT_HOST_DISCONNECTED' and close['source'] == 'native_session_close'
                    and close['job_phase'] in {*EXECUTION_PHASES, 'NEEDS_REVIEW'}
                    and close['job_phase'] == closed['previous_state']
                    and close['execution_phase'] in EXECUTION_PHASES.values()
                    and type(close['created_ms']) is int and close['created_ms'] > 0
                    and close['created_ms']/1000 == closed['created']
                    and type(close['browser_failure_recorded']) is bool
                    and close['browser_failure_recorded'] == (browser is not None)
                    and all(close[k] == binding[k] for k in ('task_id', 'run_id', 'native_session', 'tab_id', 'document_id')),
                    'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID')
        specific = browser['request']['code'] if browser and browser['request']['code'] != 'ATTACHMENT_PAGE_FAILED' else None
        return {'task_id': task_id, 'task_state': task['state'],
                'browser_evidence': 'RECORDED' if browser else 'NOT_OBTAINED',
                'specific_browser_cause': 'RECORDED' if specific else 'NOT_OBTAINED',
                'specific_browser_code': specific, 'browser_failure': browser,
                'native_close_evidence': 'RECORDED' if close else 'NOT_OBTAINED', 'native_close': close,
                'browser_receipt_delivery': 'NOT_PROVEN', 'automatic_retry': False}


def main():
    parser = argparse.ArgumentParser(description='只读查看指定附件任务的首次浏览器失败及 Native 关闭证据；不执行核对或重试')
    parser.add_argument('--task-id', required=True)
    parser.add_argument('--database', type=Path, default=Path(__file__).resolve().parents[1]/'.local/state.sqlite3')
    args = parser.parse_args()
    try:
        print(json.dumps(read_failure_diagnostics(args.database, args.task_id), ensure_ascii=False))
        return 0
    except Exception as exc:
        print(json.dumps({'ok': False, 'code': exc.code if isinstance(exc, BridgeError)
                          else 'ATTACHMENT_DIAGNOSTIC_READ_FAILED'}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
