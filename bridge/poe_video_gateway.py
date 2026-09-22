"""One planned video intake and its typed owner outbox; no socket or browser I/O.

Startup requires an existing, unused intake and idle schema7. It never resumes
an old job, creates a grant, or initializes the video namespace implicitly.
"""
import hashlib
import re
import time

from .attachment_migration import _held, plan_schema7
from .config import FeishuConfig
from .domain import BridgeError
from .poe_video_host import VideoHost
from . import poe_video_intake as intake_module
from .poe_video_intake import VideoIntakeService
from .poe_video_records import require
from . import poe_video_service as service_module
from .poe_video_wire import target_data


def stopped_notice(task_id, *, queued=False):
    if queued:
        return ('poe-video-queue-stopped-v1:' + task_id,
                '视频排队任务已停止，未领取执行许可。\n任务：' + task_id + '\n已用次数保留。')
    return ('poe-video-stopped-v1:' + task_id,
            '视频执行已停止，桥接器未发放提交许可。\n任务：' + task_id + '\n已用次数保留，请核对原网页。')


class VideoGateway:
    def __init__(self, store, owner, config, transport, *, intake_id, plan_sha256,
                 gateway_lock, executor_lock, clock=time.time):
        expected = {k: getattr(owner, k) for k in ('app_id', 'tenant_key', 'user_id')}
        require(type(config) is FeishuConfig and config.app_id == owner.app_id
                and config.tenant_key == owner.tenant_key and config.allowed == [expected]
                and callable(getattr(transport, 'send', None)), 'POE_VIDEO_GATEWAY_CONFIGURATION_INVALID')
        self.store, self.owner, self.transport = store, owner, transport
        self.intake_id, self.plan_sha256, self.clock = intake_id, plan_sha256, clock
        self.intakes = VideoIntakeService(store, owner, gateway_lock=gateway_lock, clock=clock)
        self.service, self.records = self.intakes.service, self.intakes.records
        self.service._lock(); _held(executor_lock, store._root / '.local/browser-executor.lock')
        with store.transaction() as c:
            plan = self.plan(c)
            require(plan['state'] == 'PENDING' and plan_schema7(c)['ready'], 'POE_VIDEO_GATEWAY_IDLE_INTAKE_REQUIRED')
            now = self.intakes._live(plan)
            intake_module.require_intake_cost_bound(plan, now=now)
            self.service._lock(); _held(executor_lock, store._root / '.local/browser-executor.lock')

    def plan(self, c):
        plan = self.records.require_intake(c, self.intake_id)
        require(plan['plan_sha256'] == self.plan_sha256, 'POE_VIDEO_GATEWAY_PLAN_CHANGED')
        return plan

    def check_live(self):
        self.service._lock()
        with self.store.transaction() as c:
            plan = self.plan(c); now = service_module._now(self.clock)
            require(plan['created'] <= now < plan['expires'] and now >= plan['updated'], 'POE_VIDEO_GATEWAY_EXPIRED')
            require(plan['state'] in ('PENDING', 'CONSUMED'), 'POE_VIDEO_GATEWAY_INTAKE_CLOSED')
            intake_module.require_intake_cost_bound(plan, now=now)
            if plan['state'] == 'CONSUMED':
                job = self.records.require_job(c, plan['task_id'])
                require(job['phase'] in ('QUEUED', 'PREPARED', 'SUBMIT_INTENT', 'SUBMITTED'), 'POE_VIDEO_GATEWAY_JOB_STOPPED')
                grant = self.records.find(c, 'grant', id=plan['grant_id'])
                service_module.require_current_grant(grant, job['request'], now=now, unused=False)
            self.service._lock()
        return plan

    def check_target(self, target, *, opening=False):
        data = target_data(target); self.check_live()
        with self.store.transaction() as c:
            plan = self.plan(c)
            require(plan['state'] == 'CONSUMED' and all(data[k] == plan[k]
                    for k in ('task_id', 'request_sha256', 'grant_id', 'case_id')), 'POE_VIDEO_GATEWAY_TARGET_MISMATCH')
            job = self.records.require_job(c, plan['task_id'])
            if opening:
                require(job['phase'] == 'QUEUED' and self.records.find(c, 'execution', task_id=plan['task_id']) is None,
                        'POE_VIDEO_GATEWAY_ALREADY_CLAIMED')
        return data

    def accept(self, payload):
        return self.intakes.accept_payload(payload, intake_id=self.intake_id)

    def _outbox(self, c):
        """Validate every pending route before claiming any original-chat send."""
        plan = self.plan(c); allowed = {}
        if plan['state'] == 'CONSUMED':
            task_id = plan['task_id']; job = self.records.require_job(c, task_id)
            key = 'poe-video-queued-v1:' + task_id
            allowed[hashlib.sha256(key.encode()).hexdigest()[:40]] = self.service._queued_text(task_id)
            execution = self.records.find(c, 'execution', task_id=task_id)
            if job['phase'] == 'CANCELLED':
                if execution is not None:
                    require(execution['phase'] in ('CLAIMED', 'PREPARED'), 'POE_VIDEO_GATEWAY_STOP_PHASE_CHANGED')
                key, content = stopped_notice(task_id, queued=execution is None)
                allowed[hashlib.sha256(key.encode()).hexdigest()[:40]] = content
            for notice in self.records.all(c, 'notice'):
                if notice['task_id'] == task_id:
                    self.records._outbox(c, notice)
                    allowed[notice['outbox_id']] = notice['content']
            if job['phase'] == 'COMPLETED':
                completed = self.records._check_completion(c, job)
                allowed[completed['outbox_id']] = completed['content']
        rows = c.execute("SELECT * FROM outbox WHERE state IN ('PENDING','SENDING','DELIVERY_UNKNOWN') ORDER BY created,id").fetchall()
        for row in rows:
            require(row['scope'] == self.owner.key() and row['chat_id'] == self.owner.chat_id
                    and row['id'] in allowed and row['content'] == allowed[row['id']], 'POE_VIDEO_GATEWAY_OUTBOX_CHANGED')
        return rows

    def completion_delivery(self):
        """Read only committed completion and its original reply drain state.

        This does not renew an expired grant or admit another Native session.
        SENDING may belong to our active reply worker; UNKNOWN never retries.
        """
        self.service._lock()
        result = None
        with self.store.transaction() as c:
            plan = self.plan(c)
            if plan['state'] == 'CONSUMED':
                job = self.records.require_job(c, plan['task_id'])
                if job['phase'] == 'COMPLETED':
                    completed = self.records._check_completion(c, job)
                    pending = self._outbox(c)
                    require(not any(row['state'] == 'DELIVERY_UNKNOWN' for row in pending),
                            'POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
                    result = {'outbox_id': completed['outbox_id'], 'delivered': not pending}
            self.service._lock()
        return result

    def first_sample_delivery(self):
        """Drain only the original recorded sample's review notice, never a job.

        Capturing an unverified sample deliberately ends live observation. It
        must not require a new cost/lease check to deliver its existing status.
        Other failures and unknown submissions do not enter this path.
        """
        from .poe_video_first_sample import original_sample
        self.service._lock()
        result = None
        with self.store.transaction() as c:
            intake = self.plan(c)
            if intake['state'] == 'CONSUMED':
                job = self.records.require_job(c, intake['task_id'])
                if job['phase'] == 'NEEDS_REVIEW' and job['first_error'] == 'POE_VIDEO_FIRST_SAMPLE_RECORDED':
                    execution = self.records.find(c, 'execution', task_id=job['task_id'])
                    purpose, sample = original_sample(self.records, c, job['task_id'], job, execution)
                    require(purpose is not None and sample is not None and job['notice_status'] == 'NEEDS_REVIEW',
                            'POE_VIDEO_FIRST_SAMPLE_BINDING_CHANGED')
                    notice = self.records.find(c, 'notice', task_id=job['task_id'], status='NEEDS_REVIEW')
                    require(notice is not None, 'POE_VIDEO_NOTICE_RECORD_REQUIRED')
                    pending = self._outbox(c)
                    require(not any(row['state'] == 'DELIVERY_UNKNOWN' for row in pending),
                            'POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
                    result = {'state':'NEEDS_REVIEW', 'outbox_id':notice['outbox_id'],
                              'sample_sha256':sample['sample_sha256'], 'delivered':not pending}
            self.service._lock()
        return result

    def poll_once(self, *, cancelled=lambda: False):
        self.service._lock()
        with self.store.transaction() as c:
            rows = self._outbox(c)
            require(not any(row['state'] in ('SENDING', 'DELIVERY_UNKNOWN') for row in rows), 'POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
            if cancelled() or not rows: return False
            item = dict(rows[0])
            c.execute("UPDATE outbox SET state='SENDING' WHERE id=? AND state='PENDING'", (item['id'],))
            self.service._lock()
        # The intent is durable before I/O. A concurrent stop waits for this
        # worker, then preserves any ambiguous delivery instead of resending.
        try:
            outcome = self.transport.send(item)
            require(type(outcome) is tuple and len(outcome) == 2 and type(outcome[0]) is bool,
                    'POE_VIDEO_TRANSPORT_RESULT_INVALID')
            ok, raw_code = outcome
            code = raw_code if type(raw_code) is str and re.fullmatch('[A-Z0-9_]{0,64}', raw_code) else 'TRANSPORT_RESULT_INVALID'
        except Exception:
            ok, code = False, 'TRANSPORT_ERROR'
        with self.store.transaction() as c:
            self._outbox(c)
            row = c.execute('SELECT * FROM outbox WHERE id=?', (item['id'],)).fetchone()
            require(row is not None and row['state'] == 'SENDING', 'POE_VIDEO_DELIVERY_CHANGED')
            c.execute('UPDATE outbox SET state=?,error_code=? WHERE id=?',
                      ('SENT' if ok else 'DELIVERY_UNKNOWN', code, item['id']))
            self.service._lock()
        if not ok: raise BridgeError('POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
        return True

    def retire(self, executor_lock):
        """Close only this exact intake/job, after its workers and SDK drain."""
        self.service._lock(); _held(executor_lock, self.store._root / '.local/browser-executor.lock')
        host = VideoHost(self.store, self.owner, executor_lock=executor_lock, clock=self.clock)
        with self.store.transaction() as c:
            plan = self.plan(c); self._outbox(c)
            now = service_module._now(self.clock)
            require(now >= plan['updated'], 'POE_VIDEO_CLOCK_REGRESSED')
            if plan['state'] == 'PENDING':
                self.records.update(c, 'intake', plan, state='EXPIRED' if now >= plan['expires'] else 'CANCELLED', updated=now)
            elif plan['state'] == 'CONSUMED':
                job = self.records.require_job(c, plan['task_id'])
                task = c.execute('SELECT * FROM tasks WHERE id=?', (plan['task_id'],)).fetchone()
                if task['state'] == 'QUEUED':
                    require(job['phase'] == 'QUEUED' and task['lease'] is None
                            and self.records.find(c, 'execution', task_id=plan['task_id']) is None, 'POE_VIDEO_EXECUTION_CHANGED')
                    c.execute("UPDATE tasks SET state='CANCELLED',finished=? WHERE id=?", (now, plan['task_id']))
                    self.records.update(c, 'job', job, phase='CANCELLED', first_error=job['first_error'] or 'POE_VIDEO_GATEWAY_STOPPED', updated=now)
                    key, content = stopped_notice(plan['task_id'], queued=True)
                    self.store.emit(c, key, self.owner.key(), self.owner.chat_id, content)
                elif task['state'] == 'RUNNING':
                    # Reuse the exact Host stage rules in this same transaction.
                    bound = host._bound(c, plan['task_id'], task['lease'],
                        phases={'CLAIMED', 'PREPARED', 'SUBMIT_INTENT', 'SUBMITTED'}, live=False)
                    host._stop(c, bound[0], bound[3], 'POE_VIDEO_GATEWAY_STOPPED', now)
            self._outbox(c)
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN',error_code='POE_VIDEO_PROCESS_STOPPED' WHERE state='SENDING'")
            self.service._lock(); _held(executor_lock, self.store._root / '.local/browser-executor.lock')
        return {'retired': True, 'video_submission_allowed': False, 'usage_restored': False, 'automatic_resume': False}
