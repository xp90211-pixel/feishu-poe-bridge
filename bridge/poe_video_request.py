"""Pure Omni request data and fail-closed evidence classification.

Hashes bind supplied data; they do not prove storage, ownership or authorization.
Page evidence is a reference to an observation, not a browser or billing check.
No verified per-message budget or video-completion profile exists here yet.
Adding one later requires its own evidence validation, not a caller trust flag.
"""
import hashlib
import json
import math
import re

from .domain import BridgeError, Scope
from .config import valid_identifier

BOT_ID = 'Gemini-Omni-1.1-Flash'
ENTRY_URL = 'https://poe.com/' + BOT_ID
CAPABILITY = 'poe_video_link_v1'
REQUEST_FORMAT = 'poe_video_request_v1'
OBSERVATION_FORMAT = 'poe_video_page_observation_v1'
MAX_QUESTION_CHARS = 2000
MAX_REQUEST_BYTES = 16384
MAX_SAFE_INTEGER = 2**53 - 1

_REFERENCE_FIELDS = {'app_id', 'tenant_key', 'user_id', 'reply_chat_id',
    'source_message_id', 'scope', 'task_id', 'session_id', 'snapshot_sha256'}
_PAYLOAD_FIELDS = {'reference', 'bot_id', 'entry_url', 'capability', 'input_kind',
    'question', 'output_kind', 'output_count', 'delivery_kind', 'declared_budget_points'}
_OBSERVATION_FIELDS = {'format', 'bot_id', 'entry_url', 'tab_id', 'document_id',
    'observed_at_ms', 'evidence_sha256', 'page_readable', 'controls', 'rates',
    'message_budget_evidence', 'completion_evidence'}


def _require(condition, code):
    if not condition:
        raise BridgeError(code)


def _shape(value, fields, code):
    _require(type(value) is dict and all(type(key) is str for key in value)
             and set(value) == fields, code)


def _text(value, limit, code, *, multiline=False):
    _require(type(value) is str and 0 < len(value) <= limit and bool(value.strip())
        and all((ord(ch) >= 32 or multiline and ch in '\n\t') and ord(ch) != 127
                and not 0xD800 <= ord(ch) <= 0xDFFF for ch in value), code)


def _hex(value, length, code):
    _require(type(value) is str and re.fullmatch('[0-9a-f]{' + str(length) + '}', value), code)


def _integer(value, code):
    _require(type(value) is int and 0 < value <= MAX_SAFE_INTEGER, code)


def _points(value, code):
    # This is a finite serialization range, never a supported price/budget range.
    _require(type(value) in (int, float) and 0 <= value <= MAX_SAFE_INTEGER
             and math.isfinite(value), code)


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def _reference(value):
    code = 'POE_VIDEO_REFERENCE_INVALID'
    _shape(value, _REFERENCE_FIELDS, code)
    for key in ('app_id', 'tenant_key', 'user_id', 'reply_chat_id', 'source_message_id'):
        # Use the SDK's identity domain throughout request and result routing.
        _require(type(value[key]) is str and valid_identifier(value[key]), code)
    for key in ('task_id', 'session_id'):
        _hex(value[key], 32, code)
    for key in ('scope', 'snapshot_sha256'):
        _hex(value[key], 64, code)
    expected_scope = Scope(value['app_id'], value['tenant_key'], value['user_id'],
                           value['reply_chat_id']).key()
    _require(value['scope'] == expected_scope, code)


def _payload(value):
    code = 'POE_VIDEO_REQUEST_INVALID'
    _shape(value, _PAYLOAD_FIELDS, code)
    _reference(value['reference'])
    expected = {'bot_id': BOT_ID, 'entry_url': ENTRY_URL, 'capability': CAPABILITY,
        'input_kind': 'text', 'output_kind': 'video',
        'delivery_kind': 'original_poe_page_link'}
    _require(all(type(value[key]) is str and value[key] == fixed
                 for key, fixed in expected.items()), code)
    _require(type(value['output_count']) is int and value['output_count'] == 1, code)
    _text(value['question'], MAX_QUESTION_CHARS, code, multiline=True)
    if value['declared_budget_points'] is not None:
        _points(value['declared_budget_points'], code)
    _require(len(_canonical(value)) <= MAX_REQUEST_BYTES, code)


def _request_hash(payload):
    return hashlib.sha256(_canonical({'format': REQUEST_FORMAT, 'payload': payload})).hexdigest()


def build_video_request(reference, question, *, declared_budget_points=None):
    """Freeze a desired single-video request; do not allocate a task or grant.

    A declared budget is only the caller's preference. Neither it nor the desired
    output count proves that Poe exposes or enforces the corresponding control.
    """
    payload = {'reference': reference, 'bot_id': BOT_ID, 'entry_url': ENTRY_URL,
        'capability': CAPABILITY, 'input_kind': 'text', 'question': question,
        'output_kind': 'video', 'output_count': 1,
        'delivery_kind': 'original_poe_page_link',
        'declared_budget_points': declared_budget_points}
    _payload(payload)
    payload = json.loads(_canonical(payload))
    return {'format': REQUEST_FORMAT, 'payload': payload, 'request_sha256': _request_hash(payload)}


def validate_video_request(request):
    """Return detached data after checking exact fields, identity and digest."""
    code = 'POE_VIDEO_REQUEST_INVALID'
    _shape(request, {'format', 'payload', 'request_sha256'}, code)
    _require(type(request['format']) is str and request['format'] == REQUEST_FORMAT, code)
    _payload(request['payload'])
    _hex(request['request_sha256'], 64, code)
    _require(request['request_sha256'] == _request_hash(request['payload']), code)
    return json.loads(_canonical(request))


def _evidence_reference(value, page_hash, *, budget=False):
    code = 'POE_VIDEO_OBSERVATION_INVALID'
    keys = {'kind', 'page_evidence_sha256', 'evidence_sha256'}
    _shape(value, keys | ({'observed_points', 'budget_scope'} if budget else set()), code)
    expected = 'poe_per_message_budget' if budget else 'poe_video_completion'
    _require(type(value['kind']) is str and value['kind'] == expected, code)
    _hex(value['page_evidence_sha256'], 64, code)
    _hex(value['evidence_sha256'], 64, code)
    _require(value['page_evidence_sha256'] == page_hash, code)
    if budget:
        # A global default is not proof of an accepted or enforced task budget.
        _require(type(value['budget_scope']) is str
                 and value['budget_scope'] in ('account_default', 'current_chat'), code)
        _points(value['observed_points'], code)


def _observation(value):
    code = 'POE_VIDEO_OBSERVATION_INVALID'
    _shape(value, _OBSERVATION_FIELDS, code)
    expected = {'format': OBSERVATION_FORMAT, 'bot_id': BOT_ID, 'entry_url': ENTRY_URL}
    _require(all(type(value[key]) is str and value[key] == fixed
                 for key, fixed in expected.items()), code)
    for key in ('tab_id', 'observed_at_ms'):
        _integer(value[key], code)
    _require(type(value['document_id']) is str
             and re.fullmatch('[a-zA-Z0-9-]{1,80}', value['document_id']), code)
    _hex(value['evidence_sha256'], 64, code)
    _require(type(value['page_readable']) is bool, code)
    if not value['page_readable']:
        _require(all(value[key] is None for key in
            ('controls', 'rates', 'message_budget_evidence', 'completion_evidence')), code)
    if value['controls'] is not None:
        _shape(value['controls'], {'task', 'resolution', 'aspect_ratio'}, code)
        for label in value['controls'].values():
            # Labels are observations, not an allowlist of supported settings.
            _text(label, 64, code)
    if value['rates'] is not None:
        _shape(value['rates'], {'basis', 'input', 'text_output', 'video_output'}, code)
        _require(type(value['rates']['basis']) is str
                 and value['rates']['basis'] == 'points_per_1000_tokens', code)
        for key in ('input', 'text_output', 'video_output'):
            _points(value['rates'][key], code)
    for key in ('message_budget_evidence', 'completion_evidence'):
        if value[key] is not None:
            _evidence_reference(value[key], value['evidence_sha256'],
                                budget=key == 'message_budget_evidence')


def preflight_video_request(request, observation=None):
    """Classify supplied evidence without granting execution or checking the UI.

    Budget and completion references stay pending until a separately implemented
    profile can validate the actual Poe controls and media. Observation timestamps
    are bounded data only; this function does not certify freshness or authenticity.
    """
    request = validate_video_request(request)
    if observation is not None:
        _observation(observation)
    readable = observation is not None and observation['page_readable']
    rates_visible = readable and observation['rates'] is not None
    budget_reference = readable and observation['message_budget_evidence'] is not None
    completion_reference = readable and observation['completion_evidence'] is not None
    code = ('POE_VIDEO_PAGE_UNAVAILABLE' if not readable else
            'POE_VIDEO_RATES_UNAVAILABLE' if not rates_visible else
            'POE_VIDEO_COST_BOUND_UNAVAILABLE')
    return {'format': 'poe_video_request_preflight_v1', 'request_sha256': request['request_sha256'],
        'capability': CAPABILITY, 'ready': False, 'code': code, 'poe_send_enabled': False,
        'page_state': 'not_observed' if observation is None else 'readable' if readable else 'unavailable',
        'page_readable': readable, 'rates_visible': rates_visible,
        'declared_budget_present': request['payload']['declared_budget_points'] is not None,
        'message_budget_evidence_state': 'pending_profile_verification' if budget_reference else 'not_observed',
        'message_budget_evidence_scope': observation['message_budget_evidence']['budget_scope'] if budget_reference else None,
        'single_message_cost_confirmed': False,
        'completion_evidence_state': 'pending_profile_verification' if completion_reference else 'not_observed',
        'completion_evidence_verified': False}
