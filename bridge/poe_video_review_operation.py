"""Complete only an original reviewed task, with an independently gated read.

There is no implemented original-page reader yet. This fixed operation cannot
accept browser observations from CLI arguments or open a generation session.
"""
import argparse
from contextlib import closing
from dataclasses import dataclass
import hmac
import json
from pathlib import Path
import time
import uuid

from .attachment_store import AttachmentStore7
from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_completion import _sent_notices, _snapshot, complete_video
from .poe_video_observations import VideoProgress
from .poe_video_records import _hex, _text, digest, execution_context, require
from .poe_video_result import FrozenVideoContext
from .poe_video_review_command import _ReadOnlyContext
from .poe_video_sample_gate import regression
from .poe_video_service import _now
from .poe_video_start import owner_store, source_state


@dataclass(frozen=True, slots=True)
class OriginalReviewRequest:
    review_id: str
    intake_id: str
    plan_sha256: str
    snapshot_sha256: str
    source_sha256: str
    context: FrozenVideoContext
    page_url: str
    question: str
    started_at_ms: int
    deadline_ms: int


@dataclass(frozen=True, slots=True)
class OriginalReviewReading:
    review_id: str
    source_sha256: str
    observation: VideoProgress


def read_original_page(root, request):
    """Reserved single read only. No Native/browser entry is implemented here."""
    require(False, 'POE_VIDEO_ORIGINAL_PAGE_REVIEW_UNAVAILABLE')


class _ReviewHost(_ReadOnlyContext):
    def __init__(self, store, owner, gateway, executor, clock):
        super().__init__(store,owner,gateway,executor)
        self.clock=clock


def _original(host, intake_id, plan_sha256, task_id, expected):
    host._lock()
    with closing(host.store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
        intake=host.records.require_intake(c,intake_id)
        require(intake['state']=='CONSUMED' and intake['task_id']==task_id and intake['plan_sha256']==plan_sha256,
                'POE_VIDEO_RESULT_TARGET_CHANGED')
        original=_snapshot(host,c,task_id)
        if original['job']['phase']=='COMPLETED':
            done=host.records._check_completion(c,original['job'])
            require(done['previous_phase']=='NEEDS_REVIEW' and hmac.compare_digest(done['previous_snapshot_sha256'],expected),
                    'POE_VIDEO_REVIEW_STALE')
            return original,None,done
        require(original['job']['phase']=='NEEDS_REVIEW' and original['task']['state']=='NEEDS_REVIEW'
                and original['job']['notice_status']=='NEEDS_REVIEW', 'POE_VIDEO_REVIEW_REQUIRED')
        require(hmac.compare_digest(digest(original),expected),'POE_VIDEO_REVIEW_STALE')
        notices=_sent_notices(host,c,task_id);host._lock()
        return original,notices,None


def run(root, *, intake_id, plan_sha256, task_id, expected_snapshot_sha256, regression_run, reason,
        clock=time.time, monotonic=time.monotonic):
    result=dict(ok=False,mode='poe_video_original_review_operation',poe_send_enabled=False,receipt_sent=False,
        file_selection_enabled=False,task_reopened=False,quota_changed=False,automatic_retry=False,
        page_observation_attempted=False,completion_attempted=False,completion_written=False,already_committed=False)
    try:
        _hex(intake_id,32);_hex(plan_sha256,64);_hex(task_id,32);_hex(expected_snapshot_sha256,64);_text(reason,1000)
        root=Path(root).absolute();AttachmentStore7._path_signature(root/'.local/state.sqlite3')
        with ProcessLock(root/'.local/gateway.lock') as gateway, ProcessLock(root/'.local/browser-executor.lock') as executor:
            store,owner=owner_store(root);root=store._root
            host=_ReviewHost(store,owner,gateway,executor,clock)
            original,notices,done=_original(host,intake_id,plan_sha256,task_id,expected_snapshot_sha256)
            result.update(task_id=task_id,intake_id=intake_id,plan_sha256=plan_sha256)
            if done is not None:
                return {**result,'ok':True,'code':'POE_VIDEO_ORIGINAL_COMPLETION_ALREADY_RECORDED','state':'COMPLETED',
                        'already_committed':True,'outbox_id':done['outbox_id'],'page_url':done['chat_url']}
            source,version=source_state(root);checked=regression(root,regression_run,source,version)
            start=_now(clock);started_mono=_now(monotonic)
            context=execution_context(original['job'],original['execution'])
            request=OriginalReviewRequest(uuid.uuid4().hex,intake_id,plan_sha256,expected_snapshot_sha256,
                source,context,original['execution']['chat_url'],original['job']['request']['payload']['question'],
                int(start*1000),int(start*1000)+30000)
            result['page_observation_attempted']=True
            reading=read_original_page(root,request)
            now,mono=_now(clock),_now(monotonic)
            require(start<=now and started_mono<=mono<started_mono+30 and int(now*1000)<=request.deadline_ms,
                    'POE_VIDEO_ORIGINAL_REVIEW_READ_EXPIRED')
            require(type(reading) is OriginalReviewReading and reading.review_id==request.review_id
                    and reading.source_sha256==source and type(reading.observation) is VideoProgress
                    and type(reading.observation.observed_at_ms) is int
                    and reading.observation.observed_at_ms>=request.started_at_ms,
                    'POE_VIDEO_ORIGINAL_REVIEW_RESPONSE_INVALID')
            require(regression(root,regression_run,source,version)==checked,'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
            current,latest_notices,completed=_original(host,intake_id,plan_sha256,task_id,expected_snapshot_sha256)
            require(completed is None and latest_notices==notices,'POE_VIDEO_PRIOR_NOTICE_CHANGED')
            now,mono=_now(clock),_now(monotonic)
            require(start<=now and started_mono<=mono<started_mono+30 and int(now*1000)<=request.deadline_ms,
                    'POE_VIDEO_ORIGINAL_REVIEW_READ_EXPIRED')
            result.update(completion_attempted=True,completion_written=None)
            completed=complete_video(host,task_id,current['execution']['lease_token'],reading.observation,
                review=dict(operator=owner.key(),reason=reason,snapshot_sha256=expected_snapshot_sha256,
                            prior_notices_sha256=notices,review_source_sha256=source))
            result.update(completed,ok=True,completion_written=True)
    except BridgeError as error:result.update(ok=False,code=error.code)
    except KeyboardInterrupt:result.update(ok=False,code='POE_VIDEO_ORIGINAL_REVIEW_INTERRUPTED')
    except Exception:result.update(ok=False,code='POE_VIDEO_ORIGINAL_REVIEW_UNAVAILABLE')
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='Reconcile one original submitted video; never generate, reconnect or deliver a receipt.')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--intake-id',required=True)
    parser.add_argument('--plan-sha256',required=True)
    parser.add_argument('--task-id',required=True)
    parser.add_argument('--expected-snapshot-sha256',required=True)
    parser.add_argument('--regression-run',required=True)
    parser.add_argument('--reason',required=True)
    args=parser.parse_args(argv)
    result=run(args.root,intake_id=args.intake_id,plan_sha256=args.plan_sha256,task_id=args.task_id,
        expected_snapshot_sha256=args.expected_snapshot_sha256,regression_run=args.regression_run,reason=args.reason)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0 if result['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
