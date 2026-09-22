"""Bounded video ledger data. Stored budget references are not cost authority.

These records are internal transaction building blocks, not browser commands or
proof that any service enforces a budget. Completion records are internal
transaction data; the production completion verifier remains unavailable.
"""
import hashlib
import json
import math
import re

from .config import valid_identifier
from .domain import BridgeError, Scope
from .poe_video_request import CAPABILITY, MAX_SAFE_INTEGER, validate_video_request
from .poe_video_result import SubmissionPhase, VideoStatus, context_from_request

PREFIX = 'poe.video.v1:'
MARKER = PREFIX + 'schema'
FIELDS = {
    'intake': {'id', 'scope', 'format', 'bot_id', 'entry_url', 'capability', 'task_id', 'session_id',
        'grant_id', 'case_id', 'case_sha256', 'question', 'budget_points', 'budget_evidence_sha256',
        'created', 'expires', 'plan_sha256', 'state', 'updated', 'source_message_id', 'source_event_id',
        'source_created_at_ms', 'request_sha256'},
    'grant': {'id', 'scope', 'case_id', 'request_sha256', 'max_messages', 'used',
              'consumed_task_id', 'budget_points', 'budget_evidence_sha256', 'created', 'expires', 'revoked'},
    'job': {'task_id', 'scope', 'session_id', 'grant_id', 'request', 'phase',
            'notice_status', 'first_error', 'created', 'updated'},
    'execution': {'task_id', 'scope', 'request_sha256', 'phase', 'tab_id', 'document_id',
                  'lease_token', 'observe_until', 'permit_sha256', 'chat_url', 'user_message_id',
                  'claimed_at', 'prepared_at', 'submit_intent_at', 'submitted_at', 'observation_count', 'updated'},
    'notice': {'task_id', 'scope', 'status', 'previous_status', 'submission_phase', 'key',
               'outbox_id', 'content', 'chat_id', 'source_message_id', 'created'},
    'review': {'task_id', 'scope', 'operator', 'decision', 'reason', 'created',
               'snapshot', 'snapshot_sha256'},
    'completion': {'task_id', 'scope', 'request_sha256', 'grant_id', 'session_id',
                   'tab_id', 'document_id', 'chat_url', 'user_message_id', 'evidence',
                   'observed_at_ms', 'completed_at', 'previous_phase', 'previous_snapshot_sha256',
                   'operator', 'reason', 'key', 'outbox_id', 'content'},
    'first_sample_plan': {'task_id', 'scope', 'intake_id', 'case_id', 'case_sha256', 'intake_plan_sha256',
        'source_sha256', 'source_version', 'budget_points', 'budget_evidence_sha256', 'created', 'expires',
        'registered_at', 'format', 'max_submissions', 'max_samples', 'completion_profile_verified', 'sample_plan_sha256'},
    'first_sample': {'task_id', 'scope', 'sample_plan_sha256', 'request_sha256', 'tab_id', 'document_id',
        'chat_url', 'user_message_id', 'observation', 'recorded_at', 'format', 'verified', 'sample_sha256'},
}
KEYS = {'intake': ('id',), 'grant': ('id',), 'job': ('task_id',), 'execution': ('task_id',),
        'notice': ('task_id', 'status'), 'review': ('task_id',), 'completion': ('task_id',),
        'first_sample_plan': ('task_id',), 'first_sample': ('task_id',)}
LIMITS = {'intake': 128, 'grant': 128, 'job': 128, 'execution': 128, 'notice': 512, 'review': 128,
          'completion': 128, 'first_sample_plan': 128, 'first_sample': 128}
MAX_RECORD_BYTES = 32768
JOB_TRANSITIONS = {
    'QUEUED': {'PREPARED', 'CANCELLED'},
    'PREPARED': {'SUBMIT_INTENT', 'CANCELLED'},
    'SUBMIT_INTENT': {'SUBMITTED', 'NEEDS_REVIEW'},
    'SUBMITTED': {'NEEDS_REVIEW', 'COMPLETED'},
    'NEEDS_REVIEW': {'CLOSED_UNCONFIRMED', 'COMPLETED'},
    'CLOSED_UNCONFIRMED': set(), 'CANCELLED': set(), 'COMPLETED': set(),
}
EXECUTION_TRANSITIONS = {'CLAIMED': {'PREPARED'}, 'PREPARED': {'SUBMIT_INTENT'}, 'SUBMIT_INTENT': {'SUBMITTED'}, 'SUBMITTED': set()}
NOTICE_TRANSITIONS = {None: {'NOT_SUBMITTED', 'COST_UNCONFIRMED', 'SUBMITTED', 'NEEDS_REVIEW'},
    'NOT_SUBMITTED': {'COST_UNCONFIRMED', 'SUBMITTED', 'NEEDS_REVIEW'},
    'COST_UNCONFIRMED': {'SUBMITTED', 'NEEDS_REVIEW'}, 'SUBMITTED': {'NEEDS_REVIEW'},
    'NEEDS_REVIEW': {'CLOSED_UNCONFIRMED'}, 'CLOSED_UNCONFIRMED': set()}
_STATUS = {value.value for value in VideoStatus}
_PHASE = {value.value for value in SubmissionPhase}
_CHAT = re.compile(r'https://poe\.com/chat/[A-Za-z0-9]{8,64}\Z')


def require(condition, code='POE_VIDEO_RECORD_INVALID'):
    if not condition:
        raise BridgeError(code)


def canonical(value):
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        raise BridgeError('POE_VIDEO_RECORD_INVALID') from None


def digest(value):
    return hashlib.sha256(canonical(value).encode('utf-8')).hexdigest()


def _hex(value, length):
    require(type(value) is str and re.fullmatch('[0-9a-f]{' + str(length) + '}', value) is not None)


def _time(value):
    require(type(value) in (int, float) and 0 <= value <= MAX_SAFE_INTEGER and math.isfinite(value))


def _identifier(value):
    require(type(value) is str and valid_identifier(value))


def _text(value, maximum):
    require(type(value) is str and 0 < len(value) <= maximum and bool(value.strip())
            and all((ord(ch) >= 32 or ch in '\n\t') and ord(ch) != 127
                    and not 0xD800 <= ord(ch) <= 0xDFFF for ch in value))


def marker_value(owner):
    require(type(owner) is Scope, 'POE_VIDEO_OWNER_REQUIRED')
    for name in ('app_id', 'tenant_key', 'user_id', 'chat_id'):
        _identifier(getattr(owner, name))
    return canonical({'version': 1, 'business_schema': 7, 'scope': owner.key(), 'capability': CAPABILITY})


def record_key(kind, value):
    require(type(kind) is str and kind in KEYS and type(value) is dict)
    require(set(KEYS[kind]) <= set(value))
    for key in KEYS[kind]:
        if key in ('id', 'task_id'): _hex(value[key], 32)
        else: require(type(value[key]) is str and value[key] in _STATUS)
    return PREFIX + kind + ':' + digest([value[key] for key in KEYS[kind]])


def check_record(kind, value, owner):
    """Return detached strict JSON, without authenticating its supplied claims."""
    marker_value(owner)
    require(type(kind) is str and kind in FIELDS and type(value) is dict
            and set(value) == FIELDS[kind] and all(type(key) is str for key in value))
    encoded = canonical(value)
    try:
        require(len(encoded.encode('utf-8')) <= MAX_RECORD_BYTES)
    except UnicodeError:
        raise BridgeError('POE_VIDEO_RECORD_INVALID') from None
    value = json.loads(encoded)
    require(value['scope'] == owner.key(), 'POE_VIDEO_SCOPE_MISMATCH')
    _hex(value['scope'], 64)
    if kind == 'intake':
        from .poe_video_intake_records import check_intake
        check_intake(value, owner)
    elif kind == 'grant':
        for key in ('id', 'case_id'): _hex(value[key], 32)
        for key in ('request_sha256', 'budget_evidence_sha256'): _hex(value[key], 64)
        require(type(value['max_messages']) is int and value['max_messages'] == 1)
        require(type(value['used']) is int and value['used'] in (0, 1) and type(value['revoked']) is bool)
        require((value['used'] == 0) == (value['consumed_task_id'] is None))
        if value['consumed_task_id'] is not None: _hex(value['consumed_task_id'], 32)
        for key in ('created', 'expires', 'budget_points'): _time(value[key])
        require(value['expires'] > value['created'] and value['budget_points'] > 0)
    elif kind == 'job':
        for key in ('task_id', 'session_id', 'grant_id'): _hex(value[key], 32)
        request = validate_video_request(value['request']); reference = request['payload']['reference']
        require(all(value[key] == reference[key] for key in ('task_id', 'scope', 'session_id')))
        require(type(value['phase']) is str and value['phase'] in JOB_TRANSITIONS)
        require(value['notice_status'] is None or type(value['notice_status']) is str and value['notice_status'] in _STATUS)
        if value['first_error'] is not None:
            require(type(value['first_error']) is str and re.fullmatch('[A-Z][A-Z0-9_]{0,127}', value['first_error']))
        if value['phase'] in ('NEEDS_REVIEW', 'CLOSED_UNCONFIRMED', 'CANCELLED'):
            require(value['first_error'] is not None)
        _time(value['created']); _time(value['updated']); require(value['updated'] >= value['created'])
    elif kind == 'execution':
        _hex(value['task_id'], 32); _hex(value['request_sha256'], 64); _hex(value['lease_token'], 32)
        require(type(value['phase']) is str and value['phase'] in EXECUTION_TRANSITIONS)
        for key in ('claimed_at', 'observe_until', 'updated'): _time(value[key])
        require(value['claimed_at'] < value['observe_until'] and value['updated'] >= value['claimed_at'])
        claimed = value['phase'] == 'CLAIMED'
        require(claimed == (value['prepared_at'] is None) == (value['tab_id'] is None) == (value['document_id'] is None))
        if not claimed:
            require(type(value['tab_id']) is int and 0 < value['tab_id'] <= MAX_SAFE_INTEGER)
            require(type(value['document_id']) is str and re.fullmatch('[A-Za-z0-9-]{1,80}', value['document_id']))
            _time(value['prepared_at'])
            require(value['claimed_at'] <= value['prepared_at'] < value['observe_until'] and value['updated'] >= value['prepared_at'])
        require(type(value['observation_count']) is int and 0 <= value['observation_count'] <= 180)
        require(value['phase'] == 'SUBMITTED' or value['observation_count'] == 0)
        intent = value['phase'] in ('SUBMIT_INTENT', 'SUBMITTED')
        submitted = value['phase'] == 'SUBMITTED'
        require(intent == (value['submit_intent_at'] is not None) == (value['permit_sha256'] is not None))
        require(submitted == (value['submitted_at'] is not None) == (value['user_message_id'] is not None)
                == (value['chat_url'] is not None))
        if intent:
            _time(value['submit_intent_at']); _hex(value['permit_sha256'], 64)
            require(value['prepared_at'] <= value['submit_intent_at'] <= value['updated'])
        if submitted:
            _time(value['submitted_at'])
            require(value['submit_intent_at'] <= value['submitted_at'] <= value['updated'])
            require(type(value['user_message_id']) is str and re.fullmatch('message-[1-9][0-9]{0,23}', value['user_message_id']))
            require(type(value['chat_url']) is str and _CHAT.fullmatch(value['chat_url']))
    elif kind == 'notice':
        _hex(value['task_id'], 32); _identifier(value['chat_id']); _identifier(value['source_message_id'])
        require(value['chat_id'] == owner.chat_id)
        require(type(value['status']) is str and value['status'] in _STATUS)
        require(value['previous_status'] is None or type(value['previous_status']) is str and value['previous_status'] in _STATUS)
        require(type(value['submission_phase']) is str and value['submission_phase'] in _PHASE)
        require((value['status'] in ('NOT_SUBMITTED', 'COST_UNCONFIRMED'))
                == (value['submission_phase'] == 'NOT_SUBMITTED'))
        if value['status'] == 'SUBMITTED': require(value['submission_phase'] == 'SUBMITTED')
        require(value['status'] in NOTICE_TRANSITIONS[value['previous_status']])
        expected = 'poe-video-status-v1:' + value['task_id'] + ':' + value['status']
        require(value['key'] == expected and value['outbox_id'] == hashlib.sha256(expected.encode()).hexdigest()[:40])
        _text(value['content'], 6000); _time(value['created'])
    elif kind == 'completion':
        from .poe_video_completion_data import check_completion_record
        check_completion_record(value, owner)
    elif kind in ('first_sample_plan', 'first_sample'):
        from .poe_video_first_sample import check_first_record
        check_first_record(kind, value)
    else:
        _hex(value['task_id'], 32)
        require(value['operator'] == owner.key() and value['decision'] == 'close_without_retry')
        _text(value['reason'], 1000); _time(value['created']); _hex(value['snapshot_sha256'], 64)
        require(type(value['snapshot']) is dict and set(value['snapshot']) == {'job', 'execution', 'grant'})
        require(digest(value['snapshot']) == value['snapshot_sha256'])
        job = check_record('job', value['snapshot']['job'], owner)
        execution = check_record('execution', value['snapshot']['execution'], owner)
        grant = check_record('grant', value['snapshot']['grant'], owner)
        require(job['phase'] == 'NEEDS_REVIEW' and execution['phase'] in ('SUBMIT_INTENT', 'SUBMITTED'))
        require(job['task_id'] == execution['task_id'] == grant['consumed_task_id'] == value['task_id'])
        require(job['grant_id'] == grant['id'] and grant['used'] == 1
                and grant['request_sha256'] == job['request']['request_sha256'])
        execution_context(job, execution)
    return value


def execution_context(job, execution):
    require(job['task_id'] == execution['task_id'] and job['scope'] == execution['scope']
            and job['request']['request_sha256'] == execution['request_sha256'])
    return context_from_request(job['request'], tab_id=execution['tab_id'], document_id=execution['document_id'],
                                poe_user_message_id=execution['user_message_id'])
