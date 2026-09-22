"""Frozen one-use video intake data; no SDK identity or cost authority."""
from .domain import Scope
from .poe_video_records import _hex, _identifier, _text, _time, canonical, digest, require
from .poe_video_request import BOT_ID, CAPABILITY, ENTRY_URL, MAX_QUESTION_CHARS, MAX_SAFE_INTEGER

FORMAT = 'poe_video_intake_v1'
PLAN_FIELDS = {'id', 'scope', 'format', 'bot_id', 'entry_url', 'capability', 'task_id', 'session_id',
    'grant_id', 'case_id', 'case_sha256', 'question', 'budget_points', 'budget_evidence_sha256', 'created', 'expires'}
SOURCE_FIELDS = {'source_message_id', 'source_event_id', 'source_created_at_ms', 'request_sha256'}
FIELDS = PLAN_FIELDS | SOURCE_FIELDS | {'plan_sha256', 'state', 'updated'}
STATES = {'PENDING', 'CONSUMED', 'EXPIRED', 'CANCELLED'}


def check_intake(value, owner):
    require(type(owner) is Scope and type(value) is dict and set(value) == FIELDS, 'POE_VIDEO_INTAKE_INVALID')
    require(value['scope'] == owner.key() and value['format'] == FORMAT and value['bot_id'] == BOT_ID
            and value['entry_url'] == ENTRY_URL and value['capability'] == CAPABILITY, 'POE_VIDEO_INTAKE_INVALID')
    for name in ('id','task_id','session_id','grant_id','case_id'): _hex(value[name],32)
    for name in ('scope','case_sha256','budget_evidence_sha256','plan_sha256'): _hex(value[name],64)
    _text(value['question'],MAX_QUESTION_CHARS)
    require(not value['question'].strip().startswith('/'), 'POE_VIDEO_TEXT_ONLY')
    for name in ('created','expires','updated','budget_points'): _time(value[name])
    require(value['budget_points'] > 0 and value['created'] < value['expires'] <= value['created'] + 900
            and value['updated'] >= value['created'], 'POE_VIDEO_INTAKE_INVALID')
    require(value['plan_sha256'] == digest({k:value[k] for k in PLAN_FIELDS}), 'POE_VIDEO_INTAKE_PLAN_CHANGED')
    require(type(value['state']) is str and value['state'] in STATES, 'POE_VIDEO_INTAKE_INVALID')
    if value['state'] == 'CONSUMED':
        _identifier(value['source_message_id']); _identifier(value['source_event_id']); _hex(value['request_sha256'],64)
        created=value['source_created_at_ms']
        require(type(created) is int and 0 <= created <= MAX_SAFE_INTEGER
                and int(value['created']*1000) <= created <= int(value['updated']*1000)
                and value['updated'] < value['expires'], 'POE_VIDEO_INTAKE_INVALID')
    else:
        require(all(value[k] is None for k in SOURCE_FIELDS), 'POE_VIDEO_INTAKE_INVALID')
        if value['state']=='PENDING':require(canonical(value['updated'])==canonical(value['created']), 'POE_VIDEO_INTAKE_INVALID')
        if value['state']=='EXPIRED':require(value['updated']>=value['expires'], 'POE_VIDEO_INTAKE_INVALID')
    return value


def build_intake_record(owner, values):
    require(type(owner) is Scope, 'POE_VIDEO_OWNER_REQUIRED')
    fixed={'scope':owner.key(),'format':FORMAT,'bot_id':BOT_ID,'entry_url':ENTRY_URL,'capability':CAPABILITY}
    require(type(values) is dict and set(values)==PLAN_FIELDS-set(fixed), 'POE_VIDEO_INTAKE_INVALID')
    plan={**values,**fixed}
    return check_intake({**plan,'plan_sha256':digest(plan),'state':'PENDING','updated':plan['created'],
                         **{k:None for k in SOURCE_FIELDS}},owner)
