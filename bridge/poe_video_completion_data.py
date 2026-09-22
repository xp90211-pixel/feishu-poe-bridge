"""Immutable completion receipt data, not a verified page profile or authority."""
import hashlib
import re

from .poe_video_records import _hex, _text, _time, require, execution_context
from .poe_video_result import LocationSource, PageLocationObservation, bind_page_reference, render_page_reference


def completion_content(context, reference):
    return ('[Poe 视频 / Gemini-Omni-1.1-Flash]\n视频已核对完成。\n任务：' + context.task_id
            + '\n' + render_page_reference(context, reference))


def check_evidence(value):
    require(type(value) is dict and set(value) == {'profile_id', 'evidence_sha256'},
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    _text(value['profile_id'], 64)
    require(all(ch.isascii() and (ch.isalnum() or ch in '_-.') for ch in value['profile_id']),
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    _hex(value['evidence_sha256'], 64)
    # This only checks the server verifier's returned data shape. The caller
    # must run that verifier; neither a profile name nor its hash unlocks it.
    return dict(value)


def check_completion_record(value, owner):
    for key in ('task_id', 'grant_id', 'session_id'): _hex(value[key], 32)
    for key in ('request_sha256', 'previous_snapshot_sha256'): _hex(value[key], 64)
    check_evidence(value['evidence'])
    require(type(value['observed_at_ms']) is int, 'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    _time(value['observed_at_ms']); _time(value['completed_at'])
    require(0 <= value['completed_at'] - value['observed_at_ms']/1000 <= 5,
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    require(value['previous_phase'] in ('SUBMITTED', 'NEEDS_REVIEW') and value['operator'] == owner.key(),
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    _text(value['reason'], 1000); _text(value['content'], 6000)
    require(value['key'] == 'poe-video-completed-v1:'+value['task_id'], 'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    require(value['outbox_id'] == hashlib.sha256(value['key'].encode()).hexdigest()[:40],
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    # The original context binding and exact content are checked against the
    # job/execution before insertion and whenever a completed job is read.
    require(type(value['tab_id']) is int and 0 < value['tab_id'] <= 9007199254740991)
    require(type(value['document_id']) is str and re.fullmatch('[A-Za-z0-9-]{1,80}', value['document_id']))
    require(type(value['user_message_id']) is str and re.fullmatch('message-[1-9][0-9]{0,23}', value['user_message_id']))
    require(type(value['chat_url']) is str and re.fullmatch(r'https://poe\.com/chat/[A-Za-z0-9]{8,64}', value['chat_url']))


def check_completion_binding(value, job, execution):
    require(execution is not None and execution['phase'] == 'SUBMITTED', 'POE_VIDEO_COMPLETION_POSTED_REQUIRED')
    require(all(value[key] == job[key] for key in ('task_id', 'scope', 'grant_id', 'session_id'))
            and value['request_sha256'] == job['request']['request_sha256'], 'POE_VIDEO_COMPLETION_BINDING_CHANGED')
    require(all(value[key] == execution[key] for key in ('task_id', 'scope', 'request_sha256',
                'tab_id', 'document_id', 'chat_url', 'user_message_id')), 'POE_VIDEO_COMPLETION_BINDING_CHANGED')
    require(execution['submitted_at'] <= value['observed_at_ms']/1000 <= value['completed_at'],
            'POE_VIDEO_COMPLETION_EVIDENCE_INVALID')
    context = execution_context(job, execution)
    reference = bind_page_reference(context, PageLocationObservation(context, execution['chat_url'],
        LocationSource.BROWSER_LOCATION), bound_page_url=execution['chat_url'])
    require(value['content'] == completion_content(context, reference), 'POE_VIDEO_COMPLETION_CONTENT_CHANGED')
