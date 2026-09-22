"""Local original-task inspection; no generation, completion mutation or send."""
import argparse
from contextlib import closing
import json
from pathlib import Path
import sqlite3

from .attachment_migration import _held
from .attachment_store import AttachmentStore7
from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_completion import _snapshot
from .poe_video_host import VideoHost
from .poe_video_records import _hex, digest, require
from .poe_video_result_delivery import CompletedVideoReply
from .poe_video_start import owner_store
from .poe_video_storage import VideoRecords


class _ReadOnlyContext:
    """Only the Host's read helper, never its initializing or mutating methods."""
    _job = VideoHost._job

    def __init__(self,store,owner,gateway_lock,executor_lock):
        self.store,self.owner=store,owner
        self.records=VideoRecords(store,owner)
        self.gateway_lock,self.executor_lock=gateway_lock,executor_lock

    def _lock(self):
        _held(self.gateway_lock,self.store._root/'.local/gateway.lock')
        _held(self.executor_lock,self.store._root/'.local/browser-executor.lock')


def inspect(root,*,intake_id,plan_sha256,task_id,mode='completion',include_snapshot=False):
    result={'ok':False,'format':'poe_video_original_local_review_v1','read_only':True,
            'poe_send_enabled':False,'receipt_send_enabled':False,'file_selection_enabled':False,
            'completion_written':False,'quota_changed':False,'task_reopened':False,
            'browser_verified':False,'automatic_retry':False}
    try:
        _hex(intake_id,32);_hex(plan_sha256,64);_hex(task_id,32)
        require(mode in ('completion','delivery') and type(include_snapshot) is bool,'POE_VIDEO_REVIEW_MODE_INVALID')
        root=Path(root).absolute()
        # Do not turn inspection of a missing project into a new installation.
        AttachmentStore7._path_signature(root/'.local/state.sqlite3')
        with ProcessLock(root/'.local/gateway.lock') as gateway, \
             ProcessLock(root/'.local/browser-executor.lock') as executor:
            store,owner=owner_store(root)
            if mode=='delivery':
                view=CompletedVideoReply(store,owner,intake_id=intake_id,plan_sha256=plan_sha256,task_id=task_id,
                    gateway_lock=gateway,executor_lock=executor).inspect()
                result.update(code='POE_VIDEO_ORIGINAL_RESULT_READ',state=view['state'],page_url=view['page_url'],
                    snapshot_sha256=view['snapshot_sha256'],local_delivery_eligible=view['delivery_allowed'],
                    delivery_confirmed=view['delivery_confirmed'])
                original=view['snapshot']
            else:
                reader=_ReadOnlyContext(store,owner,gateway,executor)
                with closing(store._open('ro')) as c:
                    c.execute('PRAGMA query_only=ON');c.execute('BEGIN');reader._lock()
                    intake=reader.records.require_intake(c,intake_id)
                    require(intake['state']=='CONSUMED' and intake['task_id']==task_id and intake['plan_sha256']==plan_sha256,
                            'POE_VIDEO_RESULT_TARGET_CHANGED')
                    original=_snapshot(reader,c,task_id)
                    require(original['job']['phase']=='NEEDS_REVIEW','POE_VIDEO_REVIEW_REQUIRED')
                    reader._lock()
                result.update(code='POE_VIDEO_ORIGINAL_SUBMISSION_READ',state='NEEDS_REVIEW',
                    snapshot_sha256=digest(original),intake_sha256=digest(intake),
                    page_url=original['execution']['chat_url'],tab_id=original['execution']['tab_id'],
                    original_document_id=original['execution']['document_id'],
                    original_user_message_id=original['execution']['user_message_id'],
                    used_messages=original['grant']['used'],expires_at=original['grant']['expires'])
            # The supplied Windows path may be an 8.3 alias. The store already
            # verified and resolved its identity; retain exact lock equality.
            _held(gateway,store._root/'.local/gateway.lock');_held(executor,store._root/'.local/browser-executor.lock')
            if include_snapshot:result['snapshot']=original
            result.update(ok=True,mode=mode,task_id=task_id,intake_id=intake_id,plan_sha256=plan_sha256)
    except BridgeError as error:
        result['code']=error.code
    except (OSError,ValueError,TypeError,KeyError,IndexError,RecursionError,sqlite3.Error):
        result['code']='POE_VIDEO_LOCAL_REVIEW_UNAVAILABLE'
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='Read one original video task only; never generate, complete or send.')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--intake-id',required=True)
    parser.add_argument('--plan-sha256',required=True)
    parser.add_argument('--task-id',required=True)
    parser.add_argument('--mode',choices=('completion','delivery'),default='completion')
    parser.add_argument('--include-snapshot',action='store_true')
    args=parser.parse_args(argv)
    result=inspect(args.root,intake_id=args.intake_id,plan_sha256=args.plan_sha256,task_id=args.task_id,
                   mode=args.mode,include_snapshot=args.include_snapshot)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0 if result['ok'] else 1


if __name__=='__main__':raise SystemExit(main())
