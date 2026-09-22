"""One frozen first-sample SDK intake and fixed Native start, never a retry.

The default cost and original-page verifiers deny before credentials or writes.
The standalone command has no caller-supplied events, scripts or proof flags.
"""
import argparse
from contextlib import ExitStack, closing
from dataclasses import asdict
import getpass
import json
import os
from pathlib import Path
import sys
import time

from .attachment_sdk_session import AttachmentSdkSession
from .attachment_store import AttachmentStore7
from .config import load_config
from .domain import BridgeError
from .extension_debug import ControlLease, select_instance, wait_for_heartbeat
from .extension_dev import ACTIONS, DevStore
from .lock import ProcessLock
from .poe_video_first_sample import FirstSamplePurpose, original_sample
from .poe_video_intake import VideoIntakeService, require_intake_cost_bound
from .poe_video_preflight import video_preflight
from .poe_video_records import require
from .poe_video_reply_command import _OriginalAccessTransport, _access, _close_process_sdk, _open_transport
from .poe_video_request import BOT_ID
from .poe_video_runtime import VideoGatewayRuntime
from .poe_video_sample_preflight import _original_idle, read_case, validate_case
from .poe_video_service import _now
from .poe_video_storage import VideoRecords, initialize_video_storage
from . import poe_video_sample_gate as gate


def _attempt_path(root, intake_id):
    return root/'.local'/('video-first-sample-start-'+intake_id+'.json')


def _fresh(plan, *, clock):
    now = _now(clock)
    value, path, identity, raw_sha = read_case(plan['root'], plan['path'])
    owner, intake, purpose = validate_case(value, plan['root'], now=now)
    require(identity == plan['identity'] and raw_sha == plan['raw_sha'] and owner == plan['owner'],
            'POE_VIDEO_SAMPLE_CASE_CHANGED')
    require_intake_cost_bound(intake, now=now)
    require(gate.regression(plan['root'], plan['regression_run'], purpose['source_sha256'], purpose['source_version'])
            == plan['regression'], 'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
    page = gate.check_page(gate.original_page(plan['root'], value, now=now), value, now=now)
    require(page.boot_id == plan['page'].boot_id and page.extension_id == plan['page'].extension_id,
            'POE_VIDEO_FIRST_SAMPLE_PAGE_CHANGED')
    return page


def _admit(root, spec_path, regression_run, *, clock):
    root = Path(root).absolute().resolve(strict=True)
    value, path, identity, raw_sha = read_case(root, spec_path)
    now = _now(clock); owner, intake, purpose = validate_case(value, root, now=now)
    require(not os.path.lexists(_attempt_path(root,intake['id'])), 'POE_VIDEO_SAMPLE_START_ALREADY_ATTEMPTED')
    _original_idle(root, owner, intake)
    require_intake_cost_bound(intake, now=now)
    regression = gate.regression(root, regression_run, purpose['source_sha256'], purpose['source_version'])
    control = video_preflight(root, instance=value['browser_instance'], clock=clock, bot_id=BOT_ID, actions=ACTIONS)
    require(control['control_ready'], control['code'])
    page = gate.check_page(gate.original_page(root, value, now=_now(clock)), value, now=_now(clock))
    require(page.boot_id == control['instance']['boot_id'], 'POE_VIDEO_FIRST_SAMPLE_PAGE_CHANGED')
    plan = dict(root=root, case=value, path=path, identity=identity, raw_sha=raw_sha, owner=owner,
                intake=intake, purpose=purpose, page=page, regression=regression, regression_run=regression_run)
    _fresh(plan, clock=clock)
    return plan


def _record_attempt(plan, store, *, now):
    store._check_path()
    value = dict(format='poe_video_first_sample_start_v1', intake_id=plan['intake']['id'],
        task_id=plan['intake']['task_id'], case_sha256=plan['intake']['case_sha256'],
        source_sha256=plan['purpose']['source_sha256'], scope=plan['owner'].key(),
        regression_run=plan['regression_run'], regression_report_sha256=plan['regression'][1],
        page=asdict(plan['page']), created_at=now, maximum_starts=1, maximum_submissions=1,
        completion_profile_verified=False, automatic_retry=False, state='START_INTENT')
    path = _attempt_path(plan['root'],plan['intake']['id'])
    with path.open('x',encoding='utf-8',newline='\n') as output:
        json.dump(value,output,ensure_ascii=False,allow_nan=False);output.write('\n');output.flush();os.fsync(output.fileno())
    AttachmentStore7._path_signature(path);store._check_path()


def _control_identity(lease, plan):
    lease.check(); observed = select_instance(lease.store,lease.instance); page = plan['page']
    require(observed['boot_id'] == page.boot_id and observed['extension_id'] == page.extension_id
            and observed['manifest_version'] == observed['background_version'] == plan['purpose']['source_version']
            and observed['control_version'] == 6 and observed['poe_permission'] is True,
            'POE_VIDEO_FIRST_SAMPLE_PAGE_CHANGED')


def _finish_sdk(session):
    # Keep ownership while the SDK/worker cleanup barrier is outstanding. This
    # is idempotent cleanup, not reconnection or another business attempt.
    while True:
        try:
            if session.close(1): return
        except KeyboardInterrupt: pass


def _sample_result(store, plan):
    with ProcessLock(store._root/'.local/gateway.lock'), ProcessLock(store._root/'.local/browser-executor.lock'):
        records = VideoRecords(store,plan['owner'])
        with closing(store._open('ro')) as c:
            c.execute('PRAGMA query_only=ON');c.execute('BEGIN')
            intake = records.require_intake(c,plan['intake']['id'])
            require(intake['task_id'] == plan['intake']['task_id'] and intake['plan_sha256'] == plan['intake']['plan_sha256'],
                    'POE_VIDEO_SAMPLE_CASE_CHANGED')
            if intake['state'] != 'CONSUMED': return dict(state=intake['state'],sample_recorded=False,used_messages=0)
            job = records.require_job(c,intake['task_id']); execution = records.find(c,'execution',task_id=job['task_id'])
            purpose, sample = original_sample(records,c,job['task_id'],job,execution)
            grant = records.find(c,'grant',id=job['grant_id'])
            result = dict(state=job['phase'],sample_recorded=sample is not None,used_messages=grant['used'])
            if sample is not None:
                notices = [n for n in records.all(c,'notice') if n['task_id']==job['task_id']]
                sent = all(c.execute('SELECT state FROM outbox WHERE id=?',(n['outbox_id'],)).fetchone()[0]=='SENT' for n in notices)
                result.update(sample_sha256=sample['sample_sha256'],original_status_sent=sent)
            return result


def run(root, *, spec_path, regression_run, prompt_secret=False, clock=time.time, monotonic=time.monotonic):
    result = dict(ok=False,mode='poe_video_first_sample_start',poe_send_enabled=False,file_selection_enabled=False,
        automatic_retry=False,video_completion_verified=False,start_intent_attempted=False,start_intent_recorded=False,
        registration_attempted=False,intake_registered=False,
        native_start_attempted=False,command_registered=False,sdk_cleanup_confirmed=True,control_cleanup_confirmed=True)
    secret = None; plan = None; runtime = None; session = None; lease = None
    try:
        require(type(prompt_secret) is bool,'POE_VIDEO_SAMPLE_OPTION_INVALID')
        plan = _admit(root,spec_path,regression_run,clock=clock); root=plan['root']
        result.update(task_id=plan['intake']['task_id'],intake_id=plan['intake']['id'],plan_sha256=plan['intake']['plan_sha256'])
        with ExitStack() as resources:
            try:
                with ProcessLock(root/'.local/gateway.lock') as gateway, ProcessLock(root/'.local/browser-executor.lock') as executor:
                    repeated = _admit(root,plan['path'],regression_run,clock=clock)
                    require(repeated['raw_sha']==plan['raw_sha'] and repeated['regression']==plan['regression']
                            and repeated['page'].boot_id==plan['page'].boot_id
                            and repeated['page'].extension_id==plan['page'].extension_id,
                            'POE_VIDEO_SAMPLE_EVIDENCE_CHANGED')
                    store = AttachmentStore7(root/'.local/state.sqlite3'); owner=plan['owner']; access=_access(root,owner)
                    secret=os.environ.get('FEISHU_APP_SECRET','')
                    if not secret.strip() and prompt_secret:
                        require(sys.stdin.isatty(),'POE_VIDEO_SAMPLE_LOCAL_TERMINAL_REQUIRED')
                        secret=getpass.getpass('Feishu App Secret (local hidden input): ')
                    config=load_config(root,{'FEISHU_APP_ID':owner.app_id,'FEISHU_APP_SECRET':secret})
                    require(config.tenant_key==owner.tenant_key and _access(root,owner)==access,'POE_VIDEO_SAMPLE_ACCESS_CHANGED')
                    transport=resources.enter_context(_open_transport(config))
                    _fresh(plan,clock=clock);result.update(start_intent_attempted=True,start_intent_recorded=None)
                    _record_attempt(plan,store,now=_now(clock));result['start_intent_recorded']=True
                    lease=ControlLease(DevStore(root,clock=clock),plan['case']['browser_instance'])
                    result['control_cleanup_confirmed']=False;lease.acquire()
                    wait_for_heartbeat(lease,15,time.sleep,monotonic);_control_identity(lease,plan)
                    _fresh(plan,clock=clock);require(_access(root,owner)==access,'POE_VIDEO_SAMPLE_ACCESS_CHANGED')
                    initialize_video_storage(store,owner,gateway_lock=gateway,executor_lock=executor)
                    intake=VideoIntakeService(store,owner,gateway_lock=gateway,clock=clock)
                    purpose=FirstSamplePurpose(plan['intake']['id'],plan['intake']['task_id'],plan['intake']['plan_sha256'],
                        plan['purpose']['source_sha256'],plan['purpose']['source_version'])
                    result.update(registration_attempted=True,intake_registered=None)
                    intake.register(plan['case']['intake'],executor_lock=executor,first_sample=purpose)
                    result['intake_registered']=True
                runtime=VideoGatewayRuntime(store,owner,config,_OriginalAccessTransport(transport,root,owner,access),
                    intake_id=plan['intake']['id'],plan_sha256=plan['intake']['plan_sha256'],clock=clock,monotonic=monotonic)
                session=AttachmentSdkSession(runtime);result['sdk_cleanup_confirmed']=False
                session.__enter__()
                deadline=monotonic()+max(0,plan['intake']['expires']-_now(clock))
                while not session.wait_closed(.1):
                    require(_access(root,owner)==access,'POE_VIDEO_SAMPLE_ACCESS_CHANGED')
                    if not result['native_start_attempted']:
                        require(monotonic()<deadline and _now(clock)<plan['intake']['expires'],'POE_VIDEO_SAMPLE_EXPIRED')
                        with store.transaction() as c: current=runtime._gateway.plan(c)
                        if current['state']=='CONSUMED':
                            _fresh(plan,clock=clock);_control_identity(lease,plan)
                            result.update(native_start_attempted=True,command_registered=None)
                            started=runtime.start_native(browser_instance=plan['case']['browser_instance'],extension_id=plan['page'].extension_id,
                                tab_id=plan['case']['tab_id'],document_id=plan['case']['document_id'],source_sha256=plan['purpose']['source_sha256'])
                            result.update(command_registered=True,command_id=started['command_id'])
                    # Once started, the runtime owns the generation deadline.
                    # Its terminal state may still drain an already recorded
                    # notice after expiry; do not interrupt that delivery here.
                result['code']=runtime.status['code']
            finally:
                if session is not None:
                    _finish_sdk(session);result['sdk_cleanup_confirmed']=True
                if lease is not None and lease.expires is not None:
                    target=runtime._target if runtime is not None else None
                    if target is not None:result.setdefault('command_id',target.command_id)
                    result['control_cleanup_confirmed']=lease.release([target.command_id] if target is not None else [])
        if result['intake_registered']:
            result.update(_sample_result(store,plan))
            if result.get('sample_recorded') and result.get('original_status_sent') and result['state']=='NEEDS_REVIEW':
                result.update(ok=True,code='POE_VIDEO_FIRST_SAMPLE_RECORDED')
        require(result['control_cleanup_confirmed'],'POE_VIDEO_SAMPLE_CONTROL_CLEANUP_UNCONFIRMED')
    except BridgeError as error:result.update(ok=False,code=error.code)
    except KeyboardInterrupt:result.update(ok=False,code='POE_VIDEO_SAMPLE_INTERRUPTED')
    except Exception:result.update(ok=False,code='POE_VIDEO_SAMPLE_START_UNAVAILABLE')
    finally:secret=None
    return result


def main(argv=None):
    parser=argparse.ArgumentParser(description='One frozen first-video sample. Missing cost/page evidence denies before setup.')
    parser.add_argument('--root',type=Path,required=True)
    parser.add_argument('--spec',type=Path,required=True)
    parser.add_argument('--regression-run',required=True)
    parser.add_argument('--prompt-secret',action='store_true')
    args=parser.parse_args(argv)
    result=run(args.root,spec_path=args.spec,regression_run=args.regression_run,prompt_secret=args.prompt_secret)
    print(json.dumps(result,ensure_ascii=False,allow_nan=False))
    return 0 if result['ok'] else 1


if __name__=='__main__':
    try: exit_code=main()
    finally:
        try:_close_process_sdk()
        except Exception:
            print('POE_VIDEO_SAMPLE_SDK_CLEANUP_PENDING',file=sys.stderr)
            raise SystemExit(2) from None
    raise SystemExit(exit_code)
