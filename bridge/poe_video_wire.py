"""Strict data for the guarded v14 video Native session.

The target comes from a server-side fixed-start record, never from the
page. Matching these fields does not authenticate an extension, verify costs or
establish a completion profile. No arbitrary script or upload action exists.
"""
from dataclasses import asdict, dataclass
import json
import re

from .domain import BridgeError
from .poe_video_observations import VideoDraft, VideoPosted, VideoPreparation, VideoProgress
from .poe_video_records import require
from .poe_video_request import CAPABILITY, MAX_SAFE_INTEGER
from .poe_video_result import LocationSource, PageLocationObservation, context_from_request
from .poe_video_service import MODE

VERSION = 14
MAX_FRAME_BYTES = 32768
MAX_FRAMES = 192
UUID = r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}'
ENVELOPE = {'v', 'mode', 'capability', 'action', 'nonce', 'seq', 'native_session',
            'run_id', 'command_id', 'browser_instance', 'task_id', 'request_sha256', 'payload'}
ACTIONS = {'hello', 'prepare', 'submit_intent', 'submitted', 'observe', 'stop'}


def matches(value, pattern):
    return type(value) is str and re.fullmatch(pattern, value) is not None


def shape(value, fields, code='POE_VIDEO_NATIVE_FRAME_INVALID'):
    require(type(value) is dict and all(type(k) is str for k in value) and set(value) == fields, code)


def encode(value):
    try:
        raw = json.dumps(value, ensure_ascii=False, separators=(',', ':'), allow_nan=False).encode('utf-8')
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise BridgeError('POE_VIDEO_NATIVE_JSON_INVALID') from None
    require(0 < len(raw) <= MAX_FRAME_BYTES, 'POE_VIDEO_NATIVE_FRAME_TOO_LARGE')
    return raw


def decode(raw):
    def unique(pairs):
        value = {}
        for key, item in pairs:
            require(key not in value, 'POE_VIDEO_NATIVE_DUPLICATE_KEY')
            value[key] = item
        return value
    require(type(raw) is bytes and 0 < len(raw) <= MAX_FRAME_BYTES, 'POE_VIDEO_NATIVE_FRAME_TOO_LARGE')
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                          parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        encode(value)
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise BridgeError('POE_VIDEO_NATIVE_JSON_INVALID') from None
    require(type(value) is dict, 'POE_VIDEO_NATIVE_FRAME_INVALID')
    return value


@dataclass(frozen=True, slots=True)
class VideoNativeTarget:
    task_id: str
    request_sha256: str
    grant_id: str
    case_id: str
    run_id: str
    command_id: str
    browser_instance: str
    extension_id: str
    source_sha256: str
    tab_id: int
    document_id: str


def target_data(target):
    require(type(target) is VideoNativeTarget, 'POE_VIDEO_NATIVE_TARGET_REQUIRED')
    for name in ('task_id', 'grant_id', 'case_id', 'run_id'):
        require(matches(getattr(target, name), r'[0-9a-f]{32}'), 'POE_VIDEO_NATIVE_TARGET_INVALID')
    for name in ('request_sha256', 'source_sha256'):
        require(matches(getattr(target, name), r'[0-9a-f]{64}'), 'POE_VIDEO_NATIVE_TARGET_INVALID')
    for name in ('command_id', 'browser_instance'):
        require(matches(getattr(target, name), UUID), 'POE_VIDEO_NATIVE_TARGET_INVALID')
    require(matches(target.extension_id, r'[a-p]{32}') and matches(target.document_id, r'[A-Za-z0-9-]{1,80}')
            and type(target.tab_id) is int and 0 < target.tab_id <= MAX_SAFE_INTEGER, 'POE_VIDEO_NATIVE_TARGET_INVALID')
    return asdict(target)


def frozen_request_json(request):
    """Preserve Python's hashed numeric spelling across Chrome JSON parsing.

    A supplied digest is not trusted: validate the original frozen request
    first. The browser hashes this UTF-8 string before reading its payload.
    """
    from .poe_video_request import validate_video_request
    request=validate_video_request(request)
    return json.dumps({'format':request['format'],'payload':request['payload']},
                      ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)


def check_frame(value, target, *, seq, native_session, seen):
    encode(value)
    shape(value, ENVELOPE)
    require(type(value['v']) is int and value['v'] == VERSION and value['mode'] == MODE
            and value['capability'] == CAPABILITY, 'POE_VIDEO_NATIVE_MODE_MISMATCH')
    require(type(value['seq']) is int and value['seq'] == seq and 1 <= seq <= MAX_FRAMES,
            'POE_VIDEO_NATIVE_SEQUENCE_MISMATCH')
    require(matches(value['nonce'], UUID) and value['nonce'] not in seen, 'POE_VIDEO_NATIVE_NONCE_REUSED')
    require(type(value['action']) is str and value['action'] in ACTIONS, 'POE_VIDEO_NATIVE_ACTION_INVALID')
    require(value['native_session'] == native_session and (native_session is not None or value['action'] == 'hello'),
            'POE_VIDEO_NATIVE_SESSION_MISMATCH')
    require(all(type(value[k]) is str and value[k] == getattr(target, k)
                for k in ('run_id', 'command_id', 'browser_instance', 'task_id', 'request_sha256')),
            'POE_VIDEO_NATIVE_TARGET_MISMATCH')
    if value['action'] in ('hello', 'stop'):
        shape(value['payload'], set())
    else:
        shape(value['payload'], {'observation'} | ({'permit'} if value['action'] == 'submitted' else set()))
    return value


def observation(action, value, request, target):
    base = {'tab_id', 'document_id', 'blocked', 'observed_at_ms'}
    extras = {
        'prepare': {'url', 'generation', 'empty_draft', 'attachment_count', 'message_count'},
        'submit_intent': {'url', 'generation', 'question', 'attachment_count', 'message_count'},
        'submitted': {'location_url', 'location_source', 'poe_user_message_id', 'question'},
        'observe': {'location_url', 'location_source', 'poe_user_message_id', 'question',
                    'video_count', 'completion_marker_visible'},
    }
    require(action in extras, 'POE_VIDEO_NATIVE_ACTION_INVALID')
    shape(value, base | extras[action], 'POE_VIDEO_NATIVE_OBSERVATION_INVALID')
    require(type(value['tab_id']) is int and value['tab_id'] == target.tab_id
            and value['document_id'] == target.document_id, 'POE_VIDEO_DOCUMENT_CHANGED')
    context = context_from_request(request, tab_id=target.tab_id, document_id=target.document_id,
                                   poe_user_message_id=value.get('poe_user_message_id'))
    if action in ('prepare', 'submit_intent'):
        args = (context, value['url'], value['generation'])
        tail = (value['attachment_count'], value['message_count'], value['blocked'], value['observed_at_ms'])
        if action == 'prepare': return VideoPreparation(*args, value['empty_draft'], *tail)
        return VideoDraft(*args, value['question'], *tail)
    require(value['location_source'] == LocationSource.BROWSER_LOCATION.value, 'POE_VIDEO_LOCATION_SOURCE_REJECTED')
    location = PageLocationObservation(context, value['location_url'], LocationSource.BROWSER_LOCATION)
    args = (context, location, value['question'])
    tail = (value['blocked'], value['observed_at_ms'])
    if action == 'submitted': return VideoPosted(*args, *tail)
    return VideoProgress(*args, value['video_count'], value['completion_marker_visible'], *tail)
