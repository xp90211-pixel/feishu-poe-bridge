"""One-use SDK source binding and enqueue in one existing schema7 transaction.

No network runner, SDK client or video startup command is registered here.
Both intake and final request cost gates remain unavailable in production.
"""
from dataclasses import dataclass
import json
import re
import time

from .attachment_migration import _held, plan_schema7
from .config import valid_identifier
from .domain import BridgeError, Incoming, Scope
from .feishu import normalize, require_sdk
from .poe_video_intake_records import build_intake_record
from .poe_video_records import canonical, check_record, digest, require
from .poe_video_request import MAX_SAFE_INTEGER, build_video_request
from . import poe_video_service as service

MAX_EVENT_BYTES = 32768


@dataclass(frozen=True, slots=True)
class VideoSource:
    incoming: Incoming
    event_id: str
    created_at_ms: int


def _millis(value):
    if type(value) is str and re.fullmatch('[1-9][0-9]{0,15}',value): value=int(value)
    return value if type(value) is int and 0 < value <= MAX_SAFE_INTEGER else None


def normalize_video_source(payload, owner):
    """Restrict an authenticated SDK payload; this function is not authentication."""
    if type(owner) is not Scope or type(payload) is not dict: return None
    try:
        encoded=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode('utf-8')
        if len(encoded)>MAX_EVENT_BYTES:return None
        incoming=normalize(payload,owner.app_id,owner.tenant_key)
        if incoming is None or incoming.scope!=owner or incoming.kind!='text':return None
        message=payload['event']['message'];event_id=payload['header'].get('event_id')
        if not valid_identifier(event_id):return None
        for name in ('parent_id','root_id','thread_id'):
            value=message.get(name)
            if value is not None and not (type(value) is str and value==''):return None
        if message.get('mentions') is not None and message['mentions']!=[]:return None
        if message.get('lark_agent_context') is not None:return None
        created=_millis(message.get('create_time'))
        if created is None:return None
        updated=message.get('update_time')
        if updated is not None and updated!='' and _millis(updated)!=created:return None
        def unique(pairs):
            result={}
            for key,value in pairs:
                if key in result:raise ValueError()
                result[key]=value
            return result
        content=json.loads(message['content'],object_pairs_hook=unique)
        if type(content) is not dict or set(content)!={'text'}:return None
        if incoming.text.strip().startswith('/'):return None
        return VideoSource(incoming,event_id,created)
    except (ValueError,TypeError,KeyError,UnicodeError,RecursionError):return None


def require_intake_cost_bound(intake, *, now):
    """A hash or declared points value cannot establish a site-enforced cap."""
    raise BridgeError('POE_VIDEO_COST_BOUND_UNAVAILABLE')


class VideoIntakeService:
    def __init__(self, store, owner, *, gateway_lock, clock=time.time):
        self.service=service.VideoService(store,owner,gateway_lock=gateway_lock,clock=clock)
        self.store,self.owner,self.records=store,owner,self.service.records
        self.clock=clock

    def _live(self, intake):
        now=service._now(self.clock)
        require(intake['state']=='PENDING', 'POE_VIDEO_INTAKE_ALREADY_CONSUMED')
        require(intake['created']<=now<intake['expires'], 'POE_VIDEO_INTAKE_EXPIRED')
        return now

    def register(self, values, *, executor_lock, first_sample=None):
        """Freeze one pending intake while idle; normal cost gate denies this."""
        self.service._lock()
        _held(executor_lock,self.store._root/'.local/browser-executor.lock')
        intake=check_record('intake',build_intake_record(self.owner,values),self.owner)
        with self.store.transaction() as c:
            now=self._live(intake);require_intake_cost_bound(intake,now=now)
            from .poe_video_first_sample import freeze_first_sample, require_first_sample_plan
            sample_plan = (freeze_first_sample(intake,first_sample,self.owner,self.store._root,now=now)
                           if first_sample is not None else None)
            require(plan_schema7(c)['ready'], 'POE_VIDEO_INTAKE_REQUIRES_IDLE')
            self.records.insert(c,'intake',intake)
            if sample_plan is not None: self.records.insert(c,'first_sample_plan',sample_plan)
            final=self._live(intake);require(final>=now,'POE_VIDEO_CLOCK_REGRESSED')
            require_intake_cost_bound(intake,now=final)
            self.records.require_intake(c,intake['id'])
            require_first_sample_plan(self.records,c,intake['task_id'],live_source=True)
            self.service._lock();_held(executor_lock,self.store._root/'.local/browser-executor.lock')
        return {'registered':True,'intake_id':intake['id'],'plan_sha256':intake['plan_sha256'],
                'source_bound':False,'grant_created':False,'video_submission_allowed':False}

    def accept_payload(self, payload, *, intake_id):
        """SDK adapters supply the fixed intake ID; there is no raw HTTP entry."""
        self.service._lock()
        source=normalize_video_source(payload,self.owner)
        if source is None:return {'accepted':False,'code':'POE_VIDEO_SOURCE_REJECTED','video_submission_allowed':False}
        incoming=source.incoming
        with self.store.transaction() as c:
            intake=self.records.require_intake(c,intake_id)
            require(incoming.text==intake['question'], 'POE_VIDEO_INTAKE_QUESTION_MISMATCH')
            snapshot=service.video_snapshot(self.owner,incoming.message_id,intake['session_id'],incoming.text)
            reference={'app_id':self.owner.app_id,'tenant_key':self.owner.tenant_key,'user_id':self.owner.user_id,
                'reply_chat_id':self.owner.chat_id,'scope':self.owner.key(),'source_message_id':incoming.message_id,
                'task_id':intake['task_id'],'session_id':intake['session_id'],'snapshot_sha256':digest(snapshot)}
            request=build_video_request(reference,incoming.text,declared_budget_points=intake['budget_points'])
            if intake['state']=='CONSUMED':
                require(intake['source_message_id']==incoming.message_id
                        and intake['source_created_at_ms']==source.created_at_ms
                        and intake['request_sha256']==request['request_sha256'], 'POE_VIDEO_INTAKE_ALREADY_CONSUMED')
                # The original event ID stays recorded; a different SDK delivery
                # header does not create a second task for the same message.
                result=self.service._enqueue_transaction(c,incoming,request,grant_id=intake['grant_id'])
                require(result['duplicate'] is True,'POE_VIDEO_INTAKE_BINDING_CHANGED')
                return result
            now=self._live(intake)
            from .poe_video_first_sample import require_first_sample_plan
            require_first_sample_plan(self.records,c,intake['task_id'],live_source=True)
            require(int(intake['created']*1000)<=source.created_at_ms<=int(now*1000), 'POE_VIDEO_INTAKE_SOURCE_TIME_MISMATCH')
            require_intake_cost_bound(intake,now=now)
            grant={key:intake[key] for key in ('scope','case_id','budget_points','budget_evidence_sha256','created','expires')}
            grant.update(id=intake['grant_id'],request_sha256=request['request_sha256'],max_messages=1,
                         used=0,consumed_task_id=None,revoked=False)
            self.records.insert(c,'grant',grant)
            result=self.service._enqueue_transaction(c,incoming,request,grant_id=intake['grant_id'])
            require(result['duplicate'] is False,'POE_VIDEO_INTAKE_BINDING_CHANGED')
            final=self._live(intake);require(final>=now,'POE_VIDEO_CLOCK_REGRESSED')
            require_intake_cost_bound(intake,now=final)
            self.records.update(c,'intake',intake,state='CONSUMED',updated=final,
                source_message_id=incoming.message_id,source_event_id=source.event_id,
                source_created_at_ms=source.created_at_ms,request_sha256=request['request_sha256'])
            self.records.require_intake(c,intake_id);self.service._lock()
            require_first_sample_plan(self.records,c,intake['task_id'],live_source=True)
            return result

    def close_pending(self, intake_id, *, plan_sha256):
        """Close only an unconsumed local intake; do not cancel a submitted job."""
        self.service._lock()
        with self.store.transaction() as c:
            intake=self.records.require_intake(c,intake_id)
            require(intake['state']=='PENDING' and intake['plan_sha256']==plan_sha256, 'POE_VIDEO_INTAKE_CLOSURE_MISMATCH')
            now=service._now(self.clock);require(now>=intake['updated'],'POE_VIDEO_CLOCK_REGRESSED')
            state='EXPIRED' if now>=intake['expires'] else 'CANCELLED'
            self.records.update(c,'intake',intake,state=state,updated=now)
            self.records.require_intake(c,intake_id);self.service._lock()
        return {'state':state,'grant_created':False,'usage_restored':False,'video_submission_allowed':False}


class VideoIntakeReceiver:
    """Typed official SDK callback only; constructing it never opens a socket."""
    def __init__(self, intake_service, intake_id):
        require(type(intake_service) is VideoIntakeService and type(intake_id) is str
                and re.fullmatch('[0-9a-f]{32}',intake_id), 'POE_VIDEO_SDK_CONFIGURATION_INVALID')
        self.service,self.intake_id=intake_service,intake_id

    def on_sdk_message(self, data):
        lark=require_sdk()
        from lark_oapi.api.im.v1 import P2ImMessageReceiveV1
        require(type(data) is P2ImMessageReceiveV1, 'POE_VIDEO_SDK_EVENT_TYPE_REQUIRED')
        try:
            raw=lark.JSON.marshal(data)
            require(type(raw) is str and len(raw.encode('utf-8'))<=MAX_EVENT_BYTES, 'POE_VIDEO_SDK_EVENT_INVALID')
            payload=json.loads(raw)
        except (ValueError,TypeError,UnicodeError,RecursionError):
            raise BridgeError('POE_VIDEO_SDK_EVENT_INVALID') from None
        return self.service.accept_payload(payload,intake_id=self.intake_id)
