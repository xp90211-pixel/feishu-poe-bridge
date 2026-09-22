"""Pure Omni status/reference contracts; no submission or completion authority.

The caller supplies a server-frozen context and observations from its trusted
original-tab adapter. These types do not authenticate a browser observation or
prove Poe account ownership. A body URL must never be promoted to a location
observation. No live video completion profile has been verified, so this module
cannot produce a successful video result, even for a valid conversation link.

The caller owns persistence: compare the previous status and commit the next
status with its immutable notice in one transaction. A stable notice key is an
outbox identity, not permission to resend an unknown delivery or regenerate.
"""
from dataclasses import dataclass
from enum import Enum
import hashlib
import json
import re

from .domain import BridgeError, Scope
from .poe_video_request import BOT_ID as OMNI_BOT, MAX_SAFE_INTEGER, validate_video_request


_CHAT = re.compile(r'https://poe\.com/chat/[A-Za-z0-9]{8,64}\Z')
_HEX32 = re.compile(r'[0-9a-f]{32}\Z')
_HEX64 = re.compile(r'[0-9a-f]{64}\Z')
_IDENTIFIER = re.compile(r'[A-Za-z0-9_-]{1,128}\Z')
_DOCUMENT = re.compile(r'[A-Za-z0-9-]{1,80}\Z')
_MESSAGE = re.compile(r'message-[1-9][0-9]{0,23}\Z')
_LINK_ONLY = '本次只提供本人 Poe 原会话页链接，未向飞书上传视频文件。'


class VideoStatus(Enum):
    NOT_SUBMITTED = 'NOT_SUBMITTED'
    COST_UNCONFIRMED = 'COST_UNCONFIRMED'
    SUBMITTED = 'SUBMITTED'
    NEEDS_REVIEW = 'NEEDS_REVIEW'
    CLOSED_UNCONFIRMED = 'CLOSED_UNCONFIRMED'


class SubmissionPhase(Enum):
    NOT_SUBMITTED = 'NOT_SUBMITTED'
    SUBMIT_INTENT = 'SUBMIT_INTENT'
    SUBMITTED = 'SUBMITTED'


class LocationSource(Enum):
    BROWSER_LOCATION = 'browser_location'
    MESSAGE_BODY = 'message_body'


@dataclass(frozen=True, slots=True)
class FrozenVideoContext:
    task_id: str
    bot_id: str
    scope: Scope
    session_id: str
    tab_id: int
    document_id: str
    source_message_id: str
    snapshot_sha256: str
    poe_user_message_id: str | None = None


@dataclass(frozen=True, slots=True)
class PageLocationObservation:
    context: FrozenVideoContext
    url: str
    source: LocationSource


@dataclass(frozen=True, slots=True)
class VideoPageReference:
    context: FrozenVideoContext
    page_url: str
    binding_sha256: str


@dataclass(frozen=True, slots=True)
class VideoNotice:
    task_id: str
    scope_key: str
    chat_id: str
    source_message_id: str
    previous_status: VideoStatus | None
    status: VideoStatus
    key: str
    content: str

    @property
    def outbox_id(self):
        return hashlib.sha256(self.key.encode('utf-8')).hexdigest()[:40]

    @property
    def submission_allowed(self):
        return False

    @property
    def completion_verified(self):
        return False


def _require(condition, code):
    if not condition:
        raise BridgeError(code)


def _matches(value, pattern):
    return type(value) is str and pattern.fullmatch(value) is not None


def _context(value):
    _require(type(value) is FrozenVideoContext, 'POE_VIDEO_CONTEXT_REQUIRED')
    _require(_matches(value.task_id, _HEX32) and type(value.bot_id) is str and value.bot_id == OMNI_BOT
             and _matches(value.session_id, _HEX32)
             and type(value.tab_id) is int and 0 < value.tab_id <= MAX_SAFE_INTEGER
             and _matches(value.document_id, _DOCUMENT)
             and _matches(value.source_message_id, _IDENTIFIER)
             and _matches(value.snapshot_sha256, _HEX64)
             and (value.poe_user_message_id is None or _matches(value.poe_user_message_id, _MESSAGE)),
             'POE_VIDEO_CONTEXT_INVALID')
    _require(type(value.scope) is Scope and all(_matches(getattr(value.scope, name), _IDENTIFIER)
             for name in ('app_id', 'tenant_key', 'user_id', 'chat_id')), 'POE_VIDEO_SCOPE_INVALID')
    return value


def context_from_request(request, *, tab_id, document_id, poe_user_message_id=None):
    """Convert checked request data to a detached result-routing context.

    Callers must load the server-frozen request and trusted page identity. This
    conversion verifies their data contract, not authorization or provenance.
    """
    payload = validate_video_request(request)['payload']
    reference = payload['reference']
    return _context(FrozenVideoContext(
        task_id=reference['task_id'], bot_id=payload['bot_id'],
        scope=Scope(reference['app_id'], reference['tenant_key'], reference['user_id'],
                    reference['reply_chat_id']),
        session_id=reference['session_id'], tab_id=tab_id, document_id=document_id,
        source_message_id=reference['source_message_id'], snapshot_sha256=reference['snapshot_sha256'],
        poe_user_message_id=poe_user_message_id))


def _page_url(value):
    _require(_matches(value, _CHAT), 'POE_VIDEO_PAGE_URL_REJECTED')
    return value


def _binding_hash(context, page_url):
    value = {'format': 'poe_video_page_reference_v1', 'task_id': context.task_id,
             'bot_id': context.bot_id, 'scope': context.scope.key(), 'session_id': context.session_id,
             'tab_id': context.tab_id, 'document_id': context.document_id,
             'source_message_id': context.source_message_id, 'snapshot_sha256': context.snapshot_sha256,
             'poe_user_message_id': context.poe_user_message_id, 'page_url': page_url}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def bind_page_reference(context, observation, *, bound_page_url=None):
    """Associate an observed location, never an answer/body URL, with this task.

    Pass an already persisted URL as bound_page_url on subsequent observations;
    a changed URL is rejected. The caller must also check global conversation
    ownership before a first binding. A reference is not completion evidence.
    """
    context = _context(context)
    _require(type(observation) is PageLocationObservation, 'POE_VIDEO_LOCATION_REQUIRED')
    _require(observation.source is LocationSource.BROWSER_LOCATION, 'POE_VIDEO_LOCATION_SOURCE_REJECTED')
    _require(_context(observation.context) == context, 'POE_VIDEO_CONTEXT_MISMATCH')
    url = _page_url(observation.url)
    if bound_page_url is not None:
        _require(_page_url(bound_page_url) == url, 'POE_VIDEO_PAGE_BINDING_CHANGED')
    return VideoPageReference(context, url, _binding_hash(context, url))


def _reference(context, reference):
    _context(context)
    _require(type(reference) is VideoPageReference, 'POE_VIDEO_REFERENCE_REQUIRED')
    _require(_context(reference.context) == context, 'POE_VIDEO_CONTEXT_MISMATCH')
    _page_url(reference.page_url)
    _require(_matches(reference.binding_sha256, _HEX64)
             and reference.binding_sha256 == _binding_hash(context, reference.page_url),
             'POE_VIDEO_REFERENCE_CHANGED')
    return reference


def render_page_reference(context, reference):
    reference = _reference(context, reference)
    return ('本人 Poe 原会话页（仅供核对，视频结果尚未核验）：\n' + reference.page_url
            + '\n请在原已登录 Poe 的 Chrome 中打开。\n' + _LINK_ONLY)


def require_verified_completion(context, reference):
    """Always reject: no observed Omni video-completion profile exists yet."""
    _reference(context, reference)
    raise BridgeError('POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')


def _status_context(context, status, submission_phase, reference):
    _context(context)
    _require(type(status) is VideoStatus, 'POE_VIDEO_STATUS_UNSUPPORTED')
    _require(type(submission_phase) is SubmissionPhase, 'POE_VIDEO_SUBMISSION_PHASE_REQUIRED')
    submitted = submission_phase is SubmissionPhase.SUBMITTED
    _require(submitted == (context.poe_user_message_id is not None), 'POE_VIDEO_MESSAGE_PHASE_MISMATCH')
    unsubmitted = status in (VideoStatus.NOT_SUBMITTED, VideoStatus.COST_UNCONFIRMED)
    _require(unsubmitted == (submission_phase is SubmissionPhase.NOT_SUBMITTED), 'POE_VIDEO_STATUS_PHASE_MISMATCH')
    if status is VideoStatus.SUBMITTED:
        _require(submitted, 'POE_VIDEO_STATUS_PHASE_MISMATCH')
    if reference is not None:
        _reference(context, reference)
        _require(not unsubmitted, 'POE_VIDEO_UNSUBMITTED_LINK_REJECTED')


def render_status(context, status, *, submission_phase, reference=None):
    """Render supported non-success states without asserting a generated video."""
    _status_context(context, status, submission_phase, reference)
    content = {
        VideoStatus.NOT_SUBMITTED: '视频任务尚未提交；当前未开放自动视频生成。',
        VideoStatus.COST_UNCONFIRMED: '视频任务尚未提交：单次总费用上限未确认，自动生成保持不可用。',
        VideoStatus.SUBMITTED: '视频问题已提交，正在等待页面结果；尚未确认视频完成。',
        VideoStatus.NEEDS_REVIEW: '视频任务已暂停，提交或生成结果待核对；不会自动再次生成，已用次数不恢复。',
        VideoStatus.CLOSED_UNCONFIRMED: '视频任务已关闭为未确认；不声称生成成功，不会重试或恢复已用次数。',
    }[status]
    content += '\n任务：' + context.task_id
    if reference is not None:
        return content + '\n' + render_page_reference(context, reference)
    return content + '\n结果回传范围仅为本人 Poe 原会话页链接，不向飞书上传视频文件。'


def notification_for_transition(context, previous_status, status, *, submission_phase, reference=None):
    """Return one proposed notice; persistence/delivery is entirely external.

    Repeated status returns None. A terminal state cannot be reopened. The
    stable per-task/status key must remain unchanged on a delivery failure.
    This function neither checks a database nor certifies a stored transition.
    """
    content = render_status(context, status, submission_phase=submission_phase, reference=reference)
    _require(previous_status is None or type(previous_status) is VideoStatus, 'POE_VIDEO_STATUS_UNSUPPORTED')
    if previous_status is status:
        return None
    allowed = {
        None: {VideoStatus.NOT_SUBMITTED, VideoStatus.COST_UNCONFIRMED, VideoStatus.SUBMITTED, VideoStatus.NEEDS_REVIEW},
        VideoStatus.NOT_SUBMITTED: {VideoStatus.COST_UNCONFIRMED, VideoStatus.SUBMITTED, VideoStatus.NEEDS_REVIEW},
        VideoStatus.COST_UNCONFIRMED: {VideoStatus.SUBMITTED, VideoStatus.NEEDS_REVIEW},
        VideoStatus.SUBMITTED: {VideoStatus.NEEDS_REVIEW},
        VideoStatus.NEEDS_REVIEW: {VideoStatus.CLOSED_UNCONFIRMED},
        VideoStatus.CLOSED_UNCONFIRMED: set(),
    }
    _require(status in allowed[previous_status], 'POE_VIDEO_STATUS_TRANSITION_REJECTED')
    return VideoNotice(context.task_id, context.scope.key(), context.scope.chat_id, context.source_message_id,
                       previous_status, status, 'poe-video-status-v1:' + context.task_id + ':' + status.value, content)
