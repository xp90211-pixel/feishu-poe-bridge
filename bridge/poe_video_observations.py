"""Typed observations for a future trusted video adapter; no DOM selectors here.

These values are observations, never authorization. The Native transport and
actual browser profile still need independent implementation and validation.
"""
from dataclasses import dataclass

from .poe_video_records import canonical, require
from .poe_video_request import ENTRY_URL, MAX_SAFE_INTEGER
from .poe_video_result import (FrozenVideoContext, LocationSource, PageLocationObservation,
                              context_from_request)


@dataclass(frozen=True, slots=True)
class VideoPreparation:
    context: FrozenVideoContext
    url: str
    generation: dict
    empty_draft: bool
    attachment_count: int
    message_count: int
    blocked: bool
    observed_at_ms: int


@dataclass(frozen=True, slots=True)
class VideoDraft:
    context: FrozenVideoContext
    url: str
    generation: dict
    question: str
    attachment_count: int
    message_count: int
    blocked: bool
    observed_at_ms: int


@dataclass(frozen=True, slots=True)
class VideoPosted:
    context: FrozenVideoContext
    location: PageLocationObservation
    question: str
    blocked: bool
    observed_at_ms: int


@dataclass(frozen=True, slots=True)
class VideoProgress:
    context: FrozenVideoContext
    location: PageLocationObservation
    question: str
    video_count: int
    completion_marker_visible: bool
    blocked: bool
    observed_at_ms: int


def check_observation(value, expected_type, request, execution, snapshot, *, now, after):
    require(type(value) is expected_type, 'POE_VIDEO_OBSERVATION_TYPE_REQUIRED')
    require(type(value.context) is FrozenVideoContext, 'POE_VIDEO_CONTEXT_REQUIRED')
    context = context_from_request(request, tab_id=value.context.tab_id, document_id=value.context.document_id,
                                   poe_user_message_id=value.context.poe_user_message_id)
    require(value.context == context, 'POE_VIDEO_CONTEXT_MISMATCH')
    if execution['tab_id'] is not None:
        require(value.context.tab_id == execution['tab_id'] and value.context.document_id == execution['document_id'],
                'POE_VIDEO_DOCUMENT_CHANGED')
    require(type(value.observed_at_ms) is int and 0 <= value.observed_at_ms <= MAX_SAFE_INTEGER
            and int(after * 1000) <= value.observed_at_ms <= int(now * 1000)
            and 0 <= now - value.observed_at_ms / 1000 <= 5, 'POE_VIDEO_OBSERVATION_STALE')
    require(value.blocked is False, 'POE_VIDEO_PAGE_BLOCKED')
    if expected_type in (VideoPreparation, VideoDraft):
        require(value.context.poe_user_message_id is None and type(value.url) is str and value.url == ENTRY_URL,
                'POE_VIDEO_BLANK_PAGE_REQUIRED')
        require(type(value.generation) is dict and canonical(value.generation) == canonical(snapshot['generation']),
                'POE_VIDEO_PARAMETERS_MISMATCH')
        require(type(value.attachment_count) is int and value.attachment_count == 0
                and type(value.message_count) is int and value.message_count == 0, 'POE_VIDEO_BLANK_PAGE_REQUIRED')
        if expected_type is VideoPreparation:
            require(value.empty_draft is True, 'POE_VIDEO_DRAFT_NOT_EMPTY')
    if expected_type is not VideoPreparation:
        require(type(value.question) is str and value.question == request['payload']['question'], 'POE_VIDEO_QUESTION_CHANGED')
    if expected_type in (VideoPosted, VideoProgress):
        require(value.context.poe_user_message_id is not None and type(value.location) is PageLocationObservation
                and value.location.source is LocationSource.BROWSER_LOCATION and value.location.context == context,
                'POE_VIDEO_LOCATION_SOURCE_REJECTED')
    if expected_type is VideoProgress:
        require(value.context.poe_user_message_id == execution['user_message_id'], 'POE_VIDEO_QUESTION_CHANGED')
        require(type(value.video_count) is int and 0 <= value.video_count <= 1
                and type(value.completion_marker_visible) is bool, 'POE_VIDEO_COMPLETION_OBSERVATION_INVALID')
    return context
