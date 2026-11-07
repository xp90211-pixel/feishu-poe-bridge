"""Project CLI entry for the standalone same-enterprise daily service."""
import argparse
from contextlib import closing
import getpass
import json
from pathlib import Path
import time

from .daily_catalog import DailyCatalog
from .daily_config import DailyConfig, load_daily_config
from .daily_runtime import DailyGatewayRuntime
from .daily_store import DailyStore, DailyMaintenanceStore, migrate_live, require
from .domain import BridgeError
from .feishu import require_sdk
from .feishu_files import FeishuResourceSource
from .feishu_threads import ThreadTransport
from .attachment_sdk_session import AttachmentSdkSession
from .daily_credentials import read_secret,save_secret
from .daily_status import availability, request_stop
from .daily_service import DailyService
from .daily_review import review_status, close_task_without_retry, confirm_delivery


def run_daily(root,secret,*,worker_id=None):
    config=load_daily_config(root,secret=secret)
    require(isinstance(secret,str) and secret.strip(),'FEISHU_APP_SECRET_MISSING')
    store=DailyStore(Path(root)/'.local/state.sqlite3')
    sdk=require_sdk()
    client=(sdk.Client.builder().app_id(config.app_id).app_secret(secret).timeout(30)
            .log_level(sdk.LogLevel.ERROR).build())
    runtime=DailyGatewayRuntime(store,DailyCatalog.load(root),config,ThreadTransport(client),
                               resource_source=FeishuResourceSource(client,generic=True))
    runtime.launcher_worker_id=worker_id
    def factory(lark,handler):
        return lark.ws.Client(config.app_id,secret,event_handler=handler,log_level=lark.LogLevel.ERROR)
    session=AttachmentSdkSession(runtime,client_factory=factory,startup_timeout=30,shutdown_timeout=5)
    from .daily_startup import settings
    startup=settings(root)
    require(not startup or not startup['paused'],'DAILY_AUTOSTART_PAUSED')
    try:
        with session:
            print('DAILY_SERVICE_READY',flush=True)
            try:
                while not session.wait_closed(.5):pass
            except KeyboardInterrupt:
                session.close()
                while not session.wait_closed(.5):pass
    finally:
        print(json.dumps(session.status,ensure_ascii=False),flush=True)
    return session.status


def main(argv=None):
    parser=argparse.ArgumentParser(description='Daily private-topic service; original Chrome and Feishu app')
    sub=parser.add_subparsers(dest='action',required=True)
    setup=sub.add_parser('configure')
    setup.add_argument('--app-id',required=True)
    setup.add_argument('--tenant-key',required=True)
    setup.add_argument('--extension-id',required=True)
    sub.add_parser('initialize',help='Create an empty local database only when none exists; no service or network')
    sub.add_parser('migrate')
    sub.add_parser('migrate-video',help='Idle-only video output migration with a verified backup')
    sub.add_parser('migrate-images',help='Idle-only generated-image output migration with a verified backup')
    sub.add_parser('migrate-image-browser',help='Idle-only original image browser transport migration with backup')
    sub.add_parser('migrate-seedance-drafts',help='Idle-only exact Seedance draft binding migration with backup')
    run=sub.add_parser('run')
    run.add_argument('--non-interactive',action='store_true',help='Require an existing local credential')
    stop=sub.add_parser('stop',help='Gracefully stop the current idle daily service')
    stop.add_argument('--wait',type=int,default=15)
    stop.add_argument('--review-task-id',help='Keep one verified generated-video review document untouched while stopping')
    stop.add_argument('--lost-document-task-id',help='Stop for an audited lost dedicated video document; preserve its review state')
    sub.add_parser('status')
    sub.add_parser('background',help='Detached current-user listener; safe to invoke repeatedly')
    autostart=sub.add_parser('autostart',help='Current-user Windows login and on-demand Chrome')
    autostart.add_argument('operation',choices=['install','status','disable','recover-browser'])
    autostart.add_argument('--profile',default='Default')
    autostart.add_argument('--task-id')
    autostart.add_argument('--apply',action='store_true')
    sub.add_parser('save-secret',help='One-time current-Windows-user encrypted credential storage')
    review=sub.add_parser('review',help='Inspect unknown work; never resend a question')
    review_actions=review.add_subparsers(dest='review_action',required=True)
    review_actions.add_parser('status')
    close=review_actions.add_parser('close-without-retry')
    close.add_argument('--task-id',required=True)
    confirm=review_actions.add_parser('confirm-delivery')
    confirm.add_argument('--outbox-id',required=True)
    confirm.add_argument('--message-id',required=True)
    retry=review_actions.add_parser('retry-video-upload',help='Check one permission-rejected original video; never regenerate')
    retry.add_argument('--task-id',required=True)
    retry.add_argument('--apply',action='store_true',help='After granting im:resource, back up and schedule this file once')
    reread=review_actions.add_parser('recover-video-read',help='Reread one already generated, interrupted original result; never regenerate')
    reread.add_argument('--task-id',required=True)
    reread.add_argument('--apply',action='store_true',help='Back up and schedule one fresh original-result read from offset zero')
    link=review_actions.add_parser('recover-video-link',help='Read one original link after upload-only failure; preserve the old unknown')
    link.add_argument('--task-id',required=True)
    link.add_argument('--apply',action='store_true',help='Back up and schedule one HEAD check and original-thread link delivery')
    link.add_argument('--after-input-preflight-failure',action='store_true',help='One explicit re-preparation after the recorded pre-HEAD metadata error; preserve the old failure')
    lost=review_actions.add_parser('release-lost-video-document',help='Release an absent dedicated document after audited original-link delivery; never resend')
    lost.add_argument('--task-id',required=True)
    lost.add_argument('--apply',action='store_true',help='Back up, preserve the failed task, and permit one dedicated browser restart')
    image=review_actions.add_parser('read-image-original',help='Schedule an audited browser read after a known pre-send image source denial')
    image.add_argument('--task-id',required=True)
    image.add_argument('--position',type=int,required=True)
    image.add_argument('--source-url',required=True)
    image.add_argument('--question-id',required=True)
    image.add_argument('--answer-id',required=True)
    image.add_argument('--apply',action='store_true',help='Back up and schedule once; do not rewrite the old failed link')
    image_reader=review_actions.add_parser('recover-image-reader',help='One audited successor after a known unread failure and confirmed page close')
    image_reader.add_argument('--outbox-id',required=True)
    image_reader.add_argument('--apply',action='store_true',help='Require the current image worker, back up and create one new read; preserve every failed row')
    image_close=review_actions.add_parser('resume-image-close',help='Audit a verified unsent link after its exact reader was observed closed')
    image_close.add_argument('--outbox-id',required=True)
    image_close.add_argument('--observation',type=Path,required=True)
    image_close.add_argument('--apply',action='store_true',help='Release the same stored link; no new read, delivery, or generation')
    args=parser.parse_args(argv)
    root=Path(__file__).resolve().parents[1]
    try:
        if args.action=='configure':
            config=DailyConfig(args.app_id,args.tenant_key,args.extension_id)
            path=root/'.local/daily-service.json'
            require(not path.exists(),'DAILY_SERVICE_ALREADY_CONFIGURED')
            path.parent.mkdir(exist_ok=True)
            with path.open('x',encoding='utf-8') as f:
                json.dump({'app_id':config.app_id,'tenant_key':config.tenant_key,
                           'extension_id':config.extension_id,'enabled':True},f,indent=2)
            print('DAILY_SERVICE_CONFIGURED')
        elif args.action=='initialize':
            load_daily_config(root)
            from .lock import ProcessLock
            from .store import Store
            with ProcessLock(root/'.local/gateway.lock'), ProcessLock(root/'.local/browser-executor.lock'):
                path=root/'.local/state.sqlite3'
                require(not path.exists(),'DAILY_DATABASE_ALREADY_EXISTS')
                Store(path)
            print('DAILY_EMPTY_DATABASE_INITIALIZED')
        elif args.action=='migrate':
            load_daily_config(root)
            backup=migrate_live(root)
            print('DAILY_MIGRATED_WITH_BACKUP' if backup else 'DAILY_ALREADY_MIGRATED')
        elif args.action=='migrate-video':
            load_daily_config(root)
            from .daily_video_results import migrate_video_results
            backup=migrate_video_results(root)
            print('DAILY_VIDEO_MIGRATED_WITH_BACKUP' if backup else 'DAILY_VIDEO_ALREADY_MIGRATED')
        elif args.action=='migrate-image-browser':
            load_daily_config(root)
            from .daily_image_browser import migrate_browser_images
            backup=migrate_browser_images(root)
            print('DAILY_IMAGE_BROWSER_MIGRATED_WITH_BACKUP' if backup else 'DAILY_IMAGE_BROWSER_ALREADY_MIGRATED')
        elif args.action=='migrate-seedance-drafts':
            load_daily_config(root)
            from .daily_seedance_drafts import migrate_seedance_drafts
            backup=migrate_seedance_drafts(root)
            print('DAILY_SEEDANCE_DRAFTS_MIGRATED_WITH_BACKUP' if backup else 'DAILY_SEEDANCE_DRAFTS_ALREADY_MIGRATED')
        elif args.action=='migrate-images':
            load_daily_config(root)
            from .daily_image_results import migrate_image_results
            backup=migrate_image_results(root)
            print('DAILY_IMAGE_MIGRATED_WITH_BACKUP' if backup else 'DAILY_IMAGE_ALREADY_MIGRATED')
        elif args.action=='run':
            load_daily_config(root)
            DailyStore(root/'.local/state.sqlite3')
            from .daily_startup import pause
            pause(root,False)
            run_daily(root,read_secret(root,interactive=not args.non_interactive))
        elif args.action=='background':
            from .daily_startup import start_background
            result=start_background(root)
            print(json.dumps(result,ensure_ascii=False))
            if not result['ok']:return 2
        elif args.action=='autostart':
            from . import daily_startup
            if args.operation=='recover-browser':
                from .daily_browser_wake import recover_browser
                result=recover_browser(root,args.task_id,apply=args.apply)
            else:
                result=(daily_startup.install(root,profile=args.profile) if args.operation=='install'
                        else getattr(daily_startup,args.operation)(root))
            print(json.dumps(result,ensure_ascii=False))
        elif args.action=='stop':
            from .daily_startup import pause
            pause(root)
            require(0<=args.wait<=30,'DAILY_STOP_WAIT_INVALID')
            store=(DailyStore if args.review_task_id or args.lost_document_task_id else DailyMaintenanceStore)(root/'.local/state.sqlite3')
            try:
                result=request_stop(store,review_task_id=args.review_task_id,lost_document_task_id=args.lost_document_task_id)
            except BridgeError as error:
                if error.code!='DAILY_GATEWAY_NOT_READY':raise
                from .lock import ProcessLock
                with ProcessLock(root/'.local/gateway.lock'):
                    result={'ok':True,'code':'DAILY_SERVICE_NOT_RUNNING'}
            deadline=time.monotonic()+args.wait
            while result['code']=='DAILY_SERVICE_STOP_REQUESTED' and time.monotonic()<deadline:
                with closing(store.connect()) as c:
                    row=c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()
                value=json.loads(row[0]) if row else {}
                if value.get('run_id')!=result['run_id']:
                    result={'ok':False,'code':'DAILY_SERVICE_RUN_CHANGED'};break
                if value.get('state')=='CLOSED':
                    result={'ok':True,'code':'DAILY_SERVICE_CLOSED'};break
                time.sleep(.2)
            print(json.dumps(result,ensure_ascii=False))
            if result['code']=='DAILY_SERVICE_STOP_REQUESTED' or result.get('ok') is False:return 2
        elif args.action=='save-secret':
            save_secret(root,getpass.getpass('Feishu App Secret (stored using current-user DPAPI): '))
            print('DAILY_CREDENTIALS_SAVED')
        elif args.action=='review':
            store=DailyStore(root/'.local/state.sqlite3')
            if args.review_action=='status':result=review_status(store)
            elif args.review_action=='close-without-retry':result=close_task_without_retry(store,args.task_id)
            elif args.review_action=='retry-video-upload':
                from .daily_video_results import retry_permission_rejected_upload
                result=retry_permission_rejected_upload(store,args.task_id,apply=args.apply)
            elif args.review_action=='recover-video-read':
                from .daily_video_recovery import schedule_read
                result=schedule_read(store,args.task_id,apply=args.apply)
            elif args.review_action=='recover-video-link':
                from .daily_video_links import schedule_link
                result=schedule_link(store,args.task_id,apply=args.apply,after_input_preflight_failure=args.after_input_preflight_failure)
            elif args.review_action=='release-lost-video-document':
                from .daily_headless_recovery import release
                result=release(store,args.task_id,apply=args.apply)
            elif args.review_action=='read-image-original':
                from .daily_image_review import schedule_original
                result=schedule_original(store,args.task_id,args.position,source_url=args.source_url,
                    question_id=args.question_id,answer_id=args.answer_id,apply=args.apply)
            elif args.review_action=='recover-image-reader':
                from .daily_image_review import recover_closed_reader
                result=recover_closed_reader(store,args.outbox_id,apply=args.apply)
            elif args.review_action=='resume-image-close':
                from .daily_image_review import resume_removed_link
                from .daily_startup import read_json
                result=resume_removed_link(store,args.outbox_id,read_json(args.observation),apply=args.apply)
            else:
                config=load_daily_config(root,secret=read_secret(root))
                sdk=require_sdk()
                client=(sdk.Client.builder().app_id(config.app_id).app_secret(config.app_secret)
                        .timeout(30).log_level(sdk.LogLevel.ERROR).build())
                from lark_oapi.api.im.v1 import GetMessageRequest
                service=DailyService(store,DailyCatalog.load(root),app_id=config.app_id,tenant_key=config.tenant_key)
                result=confirm_delivery(store,args.outbox_id,args.message_id,
                    fetch_message=lambda mid:client.im.v1.message.get(GetMessageRequest.builder().message_id(mid).build()),
                    receipt_handler=service.delivered_receipt)
            print(json.dumps(result,ensure_ascii=False))
            if result.get('ok') is False:return 2
        else:
            store=DailyMaintenanceStore(root/'.local/state.sqlite3')
            with closing(store.connect()) as c:
                counts=dict(c.execute('SELECT t.state,COUNT(*) FROM tasks t JOIN daily_jobs j ON t.id=j.task_id GROUP BY t.state'))
                pending=c.execute("SELECT COUNT(*) FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state!='SENT'").fetchone()[0]
                executor=dict(c.execute('SELECT clean,code FROM daily_executor WHERE id=1').fetchone())
                health=availability(c)
            from .daily_startup import status as startup_status
            try:startup=startup_status(root)
            except (BridgeError,OSError) as error:
                startup={'code':error.code if isinstance(error,BridgeError) else 'DAILY_STARTUP_STATUS_UNAVAILABLE'}
            print(json.dumps({'startup':startup,'tasks':counts,'pending_or_unknown_replies':pending,'executor':executor,
                              **health},ensure_ascii=False))
        return 0
    except BridgeError as error:
        print(error.code);return 2


if __name__=='__main__':raise SystemExit(main())
