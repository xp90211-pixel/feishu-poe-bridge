"""One original completion reply using the fixed Feishu transport, never video."""
import argparse
import asyncio
from contextlib import contextmanager
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path
import sys

from .attachment_store import AttachmentStore7
from .config import load_config
from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_records import _hex,require
from .poe_video_result_delivery import CompletedVideoReply
from .poe_video_start import owner_store


def _access(root,owner):
    path=root/'.local/access.json';identity=AttachmentStore7._path_signature(path)
    with path.open('rb') as source:raw=source.read(65537)
    require(len(raw)<=65536,'POE_VIDEO_REPLY_ACCESS_INVALID')
    expected=[{key:getattr(owner,key) for key in ('app_id','tenant_key','user_id')}]
    require(json.loads(raw.decode('utf-8-sig'))==expected and AttachmentStore7._path_signature(path)==identity,
            'POE_VIDEO_REPLY_ACCESS_CHANGED')
    return identity,hashlib.sha256(raw).hexdigest()


@contextmanager
def _open_transport(config):
    from .feishu import FeishuTransport,require_sdk
    logger=None;previous=None
    try:
        sdk=require_sdk()
        from lark_oapi.core.log import logger
        previous=logger.disabled;logger.disabled=True
        client=(sdk.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
                .timeout(10).log_level(sdk.LogLevel.ERROR).build())
        yield FeishuTransport(client)
    finally:
        if logger is not None:logger.disabled=previous


def _close_process_sdk():
    """Final cleanup only for this standalone CLI process, never a library call.

    SDK import may reuse the caller's loop. Importing or using the REST helper
    therefore does not itself transfer ownership or close that loop.
    """
    module=sys.modules.get('lark_oapi.ws.client')
    loop=getattr(module,'loop',None)
    if loop is not None and not loop.is_closed():
        require(not loop.is_running() and not asyncio.all_tasks(loop),'POE_VIDEO_REPLY_SDK_CLEANUP_PENDING')
        loop.close();asyncio.set_event_loop(None)


class _OriginalAccessTransport:
    def __init__(self,transport,root,owner,identity):
        self.transport,self.root,self.owner,self.identity=transport,root,owner,identity

    def send(self,item):
        if _access(self.root,self.owner)!=self.identity:return False,'ACCESS_CHANGED'
        outcome=self.transport.send(item)
        if _access(self.root,self.owner)!=self.identity:return False,'ACCESS_CHANGED'
        return outcome


def send_reply(root,*,intake_id,plan_sha256,task_id,expected_snapshot_sha256,prompt_secret=False):
    result={'ok':False,'mode':'poe_video_original_reply','poe_send_enabled':False,
            'file_selection_enabled':False,'automatic_retry':False,'usage_restored':False,
            'task_reopened':False,'attempted':None}
    secret=None
    try:
        _hex(intake_id,32);_hex(plan_sha256,64);_hex(task_id,32);_hex(expected_snapshot_sha256,64)
        require(type(prompt_secret) is bool,'POE_VIDEO_REPLY_OPTION_INVALID')
        root=Path(root).absolute();AttachmentStore7._path_signature(root/'.local/state.sqlite3')
        with ProcessLock(root/'.local/gateway.lock') as gateway, \
             ProcessLock(root/'.local/browser-executor.lock') as executor:
            store,owner=owner_store(root);root=store._root
            service=CompletedVideoReply(store,owner,intake_id=intake_id,plan_sha256=plan_sha256,task_id=task_id,
                                        gateway_lock=gateway,executor_lock=executor)
            review=service.inspect()
            require(hmac.compare_digest(review['snapshot_sha256'],expected_snapshot_sha256),'POE_VIDEO_RESULT_REVIEW_STALE')
            if review['state']=='SENT':
                return {**result,'ok':True,'code':'POE_VIDEO_ORIGINAL_REPLY_ALREADY_SENT','state':'SENT',
                        'task_id':task_id,'outbox_id':review['outbox_id'],'attempted':False,'already_confirmed':True}
            require(review['state']=='PENDING','POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
            access=_access(root,owner)
            secret=os.environ.get('FEISHU_APP_SECRET','')
            if not secret.strip() and prompt_secret:
                require(sys.stdin.isatty(),'POE_VIDEO_REPLY_LOCAL_TERMINAL_REQUIRED')
                secret=getpass.getpass('Feishu App Secret (local hidden input): ')
            config=load_config(root,{'FEISHU_APP_ID':owner.app_id,'FEISHU_APP_SECRET':secret})
            expected=[{key:getattr(owner,key) for key in ('app_id','tenant_key','user_id')}]
            require(config.app_id==owner.app_id and config.tenant_key==owner.tenant_key and config.allowed==expected
                    and _access(root,owner)==access,'POE_VIDEO_REPLY_ACCESS_CHANGED')
            with _open_transport(config) as transport:
                require(_access(root,owner)==access,'POE_VIDEO_REPLY_ACCESS_CHANGED')
                delivered=service.send_once(expected_snapshot_sha256,config,
                    _OriginalAccessTransport(transport,root,owner,access))
            result.update(delivered,ok=True,code='POE_VIDEO_ORIGINAL_REPLY_SENT')
    except BridgeError as error:result['code']=error.code
    except KeyboardInterrupt:result['code']='POE_VIDEO_ORIGINAL_REPLY_INTERRUPTED'
    except Exception:
        # SDK/transport exceptions may contain credentials; retain a fixed code.
        result['code']='POE_VIDEO_ORIGINAL_REPLY_UNAVAILABLE'
    finally:secret=None
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='Deliver one immutable original video completion reply. Never generate a video.')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--intake-id',required=True)
    parser.add_argument('--plan-sha256',required=True)
    parser.add_argument('--task-id',required=True)
    parser.add_argument('--expected-snapshot-sha256',required=True)
    parser.add_argument('--prompt-secret',action='store_true')
    args=parser.parse_args(argv)
    result=send_reply(args.root,intake_id=args.intake_id,plan_sha256=args.plan_sha256,task_id=args.task_id,
                      expected_snapshot_sha256=args.expected_snapshot_sha256,prompt_secret=args.prompt_secret)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0 if result['ok'] else 1


if __name__=='__main__':
    try:exit_code=main()
    finally:
        try:_close_process_sdk()
        except Exception:
            print('POE_VIDEO_REPLY_SDK_CLEANUP_PENDING',file=sys.stderr)
            raise SystemExit(2) from None
    raise SystemExit(exit_code)
