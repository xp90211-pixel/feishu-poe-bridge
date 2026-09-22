"""One original, unverified video observation; never completion or cost proof.

The purpose is server-recorded with the intake, before consumption. It does
not enter a Native frame or change the request's cost/lease limits. A sample
only preserves the existing typed observation, not a verified DOM fixture.
"""
from dataclasses import dataclass
import re

from .poe_video_records import _hex, _text, _time, canonical, check_record, digest, require
from .poe_video_request import MAX_QUESTION_CHARS, MAX_SAFE_INTEGER

PLAN_FORMAT = 'poe_video_first_sample_plan_v1'
SAMPLE_FORMAT = 'poe_video_unverified_sample_v1'
PLAN_FIELDS = {'task_id', 'scope', 'intake_id', 'case_id', 'case_sha256', 'intake_plan_sha256',
    'source_sha256', 'source_version', 'budget_points', 'budget_evidence_sha256', 'created', 'expires',
    'registered_at', 'format', 'max_submissions', 'max_samples', 'completion_profile_verified', 'sample_plan_sha256'}
SAMPLE_FIELDS = {'task_id', 'scope', 'sample_plan_sha256', 'request_sha256', 'tab_id', 'document_id',
    'chat_url', 'user_message_id', 'observation', 'recorded_at', 'format', 'verified', 'sample_sha256'}
OBSERVATION_FIELDS = {'question', 'video_count', 'completion_marker_visible', 'blocked', 'observed_at_ms'}
_INTAKE_KEYS = ('task_id', 'scope', 'case_id', 'case_sha256', 'budget_points', 'budget_evidence_sha256', 'created', 'expires')


@dataclass(frozen=True, slots=True)
class FirstSamplePurpose:
    intake_id: str
    task_id: str
    plan_sha256: str
    source_sha256: str
    source_version: str


def check_first_record(kind, value):
    """Strict stored shapes only. Do not query the ledger from a decoder."""
    _hex(value['task_id'], 32)
    _hex(value['sample_plan_sha256'], 64)
    if kind == 'first_sample_plan':
        for key in ('intake_id', 'case_id'): _hex(value[key], 32)
        for key in ('case_sha256', 'intake_plan_sha256', 'source_sha256', 'budget_evidence_sha256'): _hex(value[key], 64)
        require(value['format'] == PLAN_FORMAT and value['completion_profile_verified'] is False)
        require(type(value['max_submissions']) is int and value['max_submissions'] == 1
                and type(value['max_samples']) is int and value['max_samples'] == 1)
        require(type(value['source_version']) is str and re.fullmatch(r'\d{1,3}(?:\.\d{1,3}){2}', value['source_version']))
        for key in ('created', 'expires', 'registered_at', 'budget_points'): _time(value[key])
        require(value['budget_points'] > 0 and value['created'] <= value['registered_at'] < value['expires']
                <= value['created'] + 900)
        require(value['sample_plan_sha256'] == digest({k:v for k,v in value.items() if k != 'sample_plan_sha256'}))
    else:
        require(kind == 'first_sample' and value['format'] == SAMPLE_FORMAT and value['verified'] is False)
        _hex(value['request_sha256'], 64); _hex(value['sample_sha256'], 64); _time(value['recorded_at'])
        require(type(value['tab_id']) is int and 0 < value['tab_id'] <= MAX_SAFE_INTEGER)
        for key, pattern in (('document_id', r'[A-Za-z0-9-]{1,80}'),
                             ('user_message_id', r'message-[1-9][0-9]{0,23}'),
                             ('chat_url', r'https://poe\.com/chat/[A-Za-z0-9]{8,64}')):
            require(type(value[key]) is str and re.fullmatch(pattern, value[key]))
        observation = value['observation']
        require(type(observation) is dict and set(observation) == OBSERVATION_FIELDS)
        _text(observation['question'], MAX_QUESTION_CHARS)
        require(type(observation['video_count']) is int and observation['video_count'] == 1
                and type(observation['completion_marker_visible']) is bool and observation['blocked'] is False)
        require(type(observation['observed_at_ms']) is int)
        _time(observation['observed_at_ms'])
        require(0 <= value['recorded_at'] - observation['observed_at_ms']/1000 <= 5)
        require(value['sample_sha256'] == digest({k:v for k,v in value.items() if k != 'sample_sha256'}))


def check_plan_binding(plan, intake):
    require(intake is not None and plan['intake_id'] == intake['id']
            and plan['intake_plan_sha256'] == intake['plan_sha256']
            and all(canonical(plan[k]) == canonical(intake[k]) for k in _INTAKE_KEYS),
            'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')


def check_source(plan, root):
    from .poe_video_start import source_state
    source, version = source_state(root)
    require(source == plan['source_sha256'] and version == plan['source_version'],
            'POE_VIDEO_FIRST_SAMPLE_SOURCE_CHANGED')


def freeze_first_sample(intake, purpose, owner, root, *, now):
    """Freeze local intent, without certifying a cost cap or granting a send."""
    require(type(purpose) is FirstSamplePurpose, 'POE_VIDEO_FIRST_SAMPLE_PURPOSE_REQUIRED')
    require(purpose.intake_id == intake['id'] and purpose.task_id == intake['task_id']
            and purpose.plan_sha256 == intake['plan_sha256'], 'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')
    value = {k:intake[k] for k in _INTAKE_KEYS}
    value.update(intake_id=intake['id'], intake_plan_sha256=intake['plan_sha256'],
        source_sha256=purpose.source_sha256, source_version=purpose.source_version, registered_at=now,
        format=PLAN_FORMAT, max_submissions=1, max_samples=1, completion_profile_verified=False)
    value['sample_plan_sha256'] = digest(value)
    value = check_record('first_sample_plan', value, owner)
    check_source(value, root)
    return value


def require_first_sample_plan(records, c, task_id, *, live_source=False):
    plan = records.find(c, 'first_sample_plan', task_id=task_id)
    if plan is None:
        require(records.find(c, 'first_sample', task_id=task_id) is None, 'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')
        return None
    check_plan_binding(plan, records.require_intake(c, plan['intake_id']))
    if live_source: check_source(plan, records.store._root)
    return plan


def check_sample_binding(value, plan, job, execution):
    require(plan is not None and value['sample_plan_sha256'] == plan['sample_plan_sha256']
            and value['task_id'] == plan['task_id'] == job['task_id'], 'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')
    require(execution is not None and execution['phase'] == 'SUBMITTED'
            and all(value[k] == execution[k] for k in ('task_id', 'scope', 'request_sha256', 'tab_id',
                                                     'document_id', 'chat_url', 'user_message_id')),
            'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')
    require(value['request_sha256'] == job['request']['request_sha256'] and value['scope'] == job['scope']
            and value['observation']['question'] == job['request']['payload']['question']
            and execution['submitted_at'] <= value['observation']['observed_at_ms']/1000 <= value['recorded_at']
            <= execution['updated'] and value['recorded_at'] < execution['observe_until']
            and execution['observation_count'] >= 1, 'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')


def original_sample(records, c, task_id, job, execution):
    """Read original evidence even after a profile change or the old expiry."""
    plan = require_first_sample_plan(records, c, task_id)
    sample = records.find(c, 'first_sample', task_id=task_id)
    if sample is not None: check_sample_binding(sample, plan, job, execution)
    return plan, sample


def record_first_sample(records, c, plan, job, execution, observation, *, now):
    value = {k:execution[k] for k in ('task_id', 'scope', 'request_sha256', 'tab_id',
                                    'document_id', 'chat_url', 'user_message_id')}
    value.update(sample_plan_sha256=plan['sample_plan_sha256'], format=SAMPLE_FORMAT, verified=False,
        recorded_at=now, observation={k:getattr(observation, k) for k in OBSERVATION_FIELDS})
    value['sample_sha256'] = digest(value)
    return records.insert(c, 'first_sample', value)
