"""One original completion reply after gateway close, without generation.

This local service has no CLI, Native action, SDK socket or grant entry. Its
caller owns both existing process locks and supplies the owner transport.
Construction is inert; inspection opens only a read-only database connection.
"""
from contextlib import closing
from copy import deepcopy
import hashlib
import hmac
import re

from .attachment_migration import _held
from .config import FeishuConfig
from .domain import BridgeError
from .poe_video_records import _hex, digest, require
from .poe_video_service import VideoService
from .poe_video_storage import VideoRecords


class CompletedVideoReply:
    def __init__(self, store, owner, *, intake_id, plan_sha256, task_id, gateway_lock, executor_lock):
        _hex(intake_id,32); _hex(plan_sha256,64); _hex(task_id,32)
        self.store, self.owner = store, owner
        self.records = VideoRecords(store,owner)
        self.intake_id, self.plan_sha256, self.task_id = intake_id, plan_sha256, task_id
        self.gateway_lock, self.executor_lock = gateway_lock, executor_lock

    def _locks(self):
        _held(self.gateway_lock,self.store._root/'.local/gateway.lock')
        _held(self.executor_lock,self.store._root/'.local/browser-executor.lock')

    def _view(self,c):
        self._locks()
        plan = self.records.require_intake(c,self.intake_id)
        require(plan['state']=='CONSUMED' and plan['task_id']==self.task_id and plan['plan_sha256']==self.plan_sha256,
                'POE_VIDEO_RESULT_TARGET_CHANGED')
        job = self.records.require_job(c,self.task_id)
        require(job['phase']=='COMPLETED','POE_VIDEO_COMPLETED_RESULT_REQUIRED')
        completion = self.records._check_completion(c,job)
        task = dict(c.execute('SELECT * FROM tasks WHERE id=?',(self.task_id,)).fetchone())
        grant = self.records.find(c,'grant',id=job['grant_id'])
        execution = self.records.find(c,'execution',task_id=self.task_id)
        reply = dict(c.execute('SELECT * FROM outbox WHERE id=?',(completion['outbox_id'],)).fetchone())
        queued_id = hashlib.sha256(('poe-video-queued-v1:'+self.task_id).encode()).hexdigest()[:40]
        queued = {'outbox_id':queued_id,'scope':self.owner.key(),'chat_id':self.owner.chat_id,
                  'content':VideoService._queued_text(self.task_id)}
        self.records._outbox(c,queued)
        notices = [value for value in self.records.all(c,'notice') if value['task_id']==self.task_id]
        history = []
        for value in [queued,*notices]:
            self.records._outbox(c,value)
            row = dict(c.execute('SELECT * FROM outbox WHERE id=?',(value['outbox_id'],)).fetchone())
            require(row['state']=='SENT','POE_VIDEO_PREVIOUS_DELIVERY_REVIEW_REQUIRED')
            history.append(row)
        require(c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW') LIMIT 1").fetchone() is None,
                'POE_VIDEO_RESULT_DELIVERY_BUSY')
        require(c.execute("SELECT 1 FROM outbox WHERE id<>? AND state IN ('PENDING','SENDING','DELIVERY_UNKNOWN') LIMIT 1",
                          (reply['id'],)).fetchone() is None,'POE_VIDEO_RESULT_DELIVERY_BUSY')
        self._locks()
        return {'format':'poe_video_completion_reply_snapshot_v1','intake':plan,'job':job,'task':task,
                'grant':grant,'execution':execution,'completion':completion,'notices':notices,
                'history':history,'reply':reply}

    @staticmethod
    def _summary(view):
        reply=view['reply']
        return {'task_id':view['job']['task_id'],'outbox_id':reply['id'],'state':reply['state'],
                'page_url':view['completion']['chat_url'],'completion_record_verified':True,
                'delivery_allowed':reply['state']=='PENDING','delivery_confirmed':reply['state']=='SENT',
                'generation_allowed':False,'automatic_retry':False,'usage_restored':False}

    def inspect(self):
        self._locks()
        with closing(self.store._open('ro')) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            view=self._view(c)
        return {**self._summary(view),'snapshot':view,'snapshot_sha256':digest(view),'read_only':True}

    def _transport(self,config,transport):
        expected={key:getattr(self.owner,key) for key in ('app_id','tenant_key','user_id')}
        require(type(config) is FeishuConfig and config.app_id==self.owner.app_id
                and config.tenant_key==self.owner.tenant_key and config.allowed==[expected]
                and callable(getattr(transport,'send',None)), 'POE_VIDEO_RESULT_TRANSPORT_REQUIRED')

    def send_once(self,expected_snapshot_sha256,config,transport):
        """One durable original outbox intent; no replay of an unknown send.

        A lost transaction return leaves SENDING or SENT for inspection. No
        exception handler turns either state back into another PENDING attempt.
        """
        _hex(expected_snapshot_sha256,64);self._locks();self._transport(config,transport)
        with self.store.transaction() as c:
            before=self._view(c)
            require(hmac.compare_digest(digest(before),expected_snapshot_sha256),'POE_VIDEO_RESULT_REVIEW_STALE')
            if before['reply']['state']=='SENT':
                return {**self._summary(before),'attempted':False,'already_confirmed':True}
            require(before['reply']['state']=='PENDING','POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
            self._transport(config,transport)
            changed=c.execute("UPDATE outbox SET state='SENDING' WHERE id=? AND state='PENDING'",
                              (before['reply']['id'],)).rowcount
            require(changed==1,'POE_VIDEO_RESULT_REVIEW_STALE');self._locks()
        expected=deepcopy(before);expected['reply']['state']='SENDING'
        self._locks();self._transport(config,transport)
        try:
            outcome=transport.send(deepcopy(before['reply']))
            require(type(outcome) is tuple and len(outcome)==2 and type(outcome[0]) is bool
                    and type(outcome[1]) is str and re.fullmatch('[A-Z0-9_]{0,64}',outcome[1]) is not None,
                    'POE_VIDEO_TRANSPORT_RESULT_INVALID')
            ok,code=outcome
        except Exception as error:
            ok=False
            code='TRANSPORT_RESULT_INVALID' if type(error) is BridgeError and error.code=='POE_VIDEO_TRANSPORT_RESULT_INVALID' else 'TRANSPORT_ERROR'
        self._locks();self._transport(config,transport)
        with self.store.transaction() as c:
            current=self._view(c)
            require(hmac.compare_digest(digest(current),digest(expected)),'POE_VIDEO_RESULT_REVIEW_STALE')
            changed=c.execute("UPDATE outbox SET state=?,error_code=? WHERE id=? AND state='SENDING'",
                ('SENT' if ok else 'DELIVERY_UNKNOWN',code,before['reply']['id'])).rowcount
            require(changed==1,'POE_VIDEO_RESULT_REVIEW_STALE')
            final=self._view(c);self._locks()
        if not ok:raise BridgeError('POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
        return {**self._summary(final),'attempted':True,'already_confirmed':False}
