"""Explicit stage/cutover/rollback. Never starts a browser or sends a question."""
from contextlib import ExitStack, closing
import importlib.util
import json
from pathlib import Path
import shutil
import sqlite3
import time
import uuid

from .daily_startup import read_json, write_json, settings
from .daily_store import DailyStore, require
from .daily_headless import read_health, save_health
from .headless_chrome import HOST, VERSION, owned_processes, validate_metadata
from .lock import ProcessLock


def paths(root):
    root=Path(root).resolve()
    return root, root/'.local/headless-lab', root/'.local/headless-lab/daily-plan.json'


def idle(c):
    if c.execute("SELECT 1 FROM meta WHERE key='daily_image_browser_schema' AND value='1'").fetchone():
        require(not c.execute("SELECT 1 FROM daily_image_reads WHERE state NOT IN ('CLOSED','WAIT_RETRY')").fetchone(),'DAILY_HEADLESS_CUTOVER_BUSY')
    require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0]==1
            and c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.state IN ('QUEUED','RUNNING')").fetchone() is None
            and c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone() is None
            and c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state IN ('PENDING','SENDING','WAITING_FILE')").fetchone() is None,
            'DAILY_HEADLESS_CUTOVER_BUSY')
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_video_results'").fetchone():
        require(c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','UPLOADING','RECOVERY_RECEIVING','CLEANING')").fetchone() is None,
                'DAILY_HEADLESS_CUTOVER_BUSY')


def stage(root):
    root,lab,plan_path=paths(root)
    require(not plan_path.exists(),'DAILY_HEADLESS_CANDIDATE_ALREADY_STAGED')
    original=settings(root)
    require(original and original['v']==1,'DAILY_HEADLESS_ORIGINAL_BINDING_REQUIRED')
    config=read_json(lab/'config.json')
    require(Path(config.get('profile','')).resolve()==lab/'user-data'
            and Path(config.get('extension_path','')).resolve()==lab/'extension'
            and config.get('chrome_exe')==original['chrome_exe'],'DAILY_HEADLESS_LAB_BINDING_CHANGED')
    desired={**original,'v':2,'mode':'headless','enabled':True,'paused':False,
             'extension_id':config['extension_id'],'user_data_dir':str(lab/'user-data'),'profile':'Default',
             'binding_id':uuid.uuid4().hex,'session_floor':1}
    require(not owned_processes(desired),'DAILY_HEADLESS_PROFILE_BUSY')
    result=read_json(lab/'login-result.json')
    require(result.get('report',{}).get('ok') is True and result.get('report',{}).get('window_closed') is True
            and result.get('report',{}).get('signed_in_ui_verified') is True
            and result.get('business_queue_connected') is False,'DAILY_HEADLESS_LOGIN_BASELINE_REQUIRED')
    # The previous candidate's explicit normal-exit/install checks are retained;
    # no Profile or Cookie data is copied with this extension-only backup.
    from tools.headless_lab.control import validate_profile_metadata
    validate_profile_metadata(config)
    previous=read_json(lab/'extension/manifest.json')
    require(previous.get('version')=='1.0.24.2' and isinstance(previous.get('key'),str),
            'DAILY_HEADLESS_STAGE_VERSION_CHANGED')
    backup=lab/('extension-before-daily-'+uuid.uuid4().hex)
    shutil.copytree(lab/'extension',backup)
    plan={'v':1,'state':'STAGING','version':VERSION,'config':desired,'extension_backup':str(backup),
          'at':time.time(),'production_changed':False}
    write_json(plan_path,plan)
    names=['daily-client.mjs','daily-controller.mjs','daily-window.mjs','daily-idle-home.mjs','daily-page.mjs','daily-result-check.mjs','daily-image.mjs','daily-image-client.mjs','daily-wait-close.mjs',
           'daily-login-page.mjs','daily-login-check.mjs','daily-headless-windows.mjs','daily-headless-worker.mjs','daily-extension-maintenance.mjs',
           'daily-headless-popup.html','daily-headless-popup.mjs','daily-video.mjs','daily-transfer.mjs','daily-seedance-draft.mjs']
    for name in names:shutil.copyfile(root/'extension'/name,lab/'extension'/name)
    spec=importlib.util.spec_from_file_location('headless_daily_build',root/'scripts/build-attachment-page.py')
    builder=importlib.util.module_from_spec(spec);spec.loader.exec_module(builder)
    bundle=builder.build(['daily-transfer.mjs','daily-files.mjs','daily-video.mjs','daily-image.mjs','daily-seedance-draft.mjs','daily-page.mjs','daily-content.mjs'],
                         'return modules["daily-content.mjs"].installDailyContent();')
    (lab/'extension/daily-page-bundle.js').write_text(bundle,encoding='utf-8',newline='\n')
    manifest={**previous,'version':VERSION,'version_name':VERSION+' 专用无头日常候选',
              'description':'专用Chrome登录环境下运行单消费者；领取任务前核对登录，失效时暂停并供人工登录。',
              'background':{'service_worker':'daily-headless-worker.mjs','type':'module'},
              'action':{'default_popup':'daily-headless-popup.html','default_title':'专用Chrome日常候选'}}
    manifest.pop('host_permissions',None) # Retire only the synthetic loopback host grant.
    write_json(lab/'extension/manifest.json',manifest)
    native=root/'.local/daily-headless-native'
    native.mkdir(exist_ok=True)
    wrapper=('@echo off\r\nsetlocal DisableDelayedExpansion\r\ncd /d "%~dp0..\\.."\r\n'
             'if errorlevel 1 exit /b 10\r\n".venv\\Scripts\\python.exe" -X utf8 -u -m bridge.daily_headless_native %*\r\n')
    (native/'run-host.cmd').write_bytes(wrapper.encode('ascii'))
    write_json(native/'host.json',{'name':HOST,'description':'Dedicated Chrome daily Native host',
               'path':str(native/'run-host.cmd'),'type':'stdio','allowed_origins':['chrome-extension://'+config['extension_id']+'/']})
    import winreg
    key='Software\\Google\\Chrome\\NativeMessagingHosts\\'+HOST
    from .daily_startup import _registry_value
    old=_registry_value(key,'')
    require(old is None or Path(old).resolve()==native/'host.json','DAILY_HEADLESS_NATIVE_CONFLICT')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,key) as handle:
        winreg.SetValueEx(handle,'',0,winreg.REG_SZ,str(native/'host.json'))
    plan.update(state='PREPARED',at=time.time())
    write_json(plan_path,plan)
    return {'ok':True,'code':'DAILY_HEADLESS_CANDIDATE_PREPARED','version':VERSION,'production_changed':False}


def revise(root):
    """Explicit update of the rolled-back, never-connected 1.0.25 candidate.

    This does not retry the previous launch. Preserve it and its plan before
    preparing corrected startup code, with a new context requiring real reload.
    """
    root,lab,plan_path=paths(root)
    plan=read_json(plan_path)
    require(plan.get('state')=='ROLLED_BACK' and plan.get('version')=='1.0.25'
            and VERSION=='1.0.26','DAILY_HEADLESS_REVISION_NOT_PERMITTED')
    config=plan['config']
    require(not owned_processes(config),'DAILY_HEADLESS_PROFILE_BUSY')
    validate_metadata(root,config,version='1.0.25')
    current=settings(root)
    require(current and current['v']==1,'DAILY_HEADLESS_ORIGINAL_BINDING_REQUIRED')
    launch_path=root/'.local/daily-headless-launch.json'
    launch=read_json(launch_path)
    store=DailyStore(root/'.local/state.sqlite3')
    with ProcessLock(root/'.local/daily-headless-lifecycle.lock'):
        with store.transaction() as c:
            state=read_health(c)
            require(launch.get('state')=='STARTED' and launch.get('mode')=='headless'
                    and launch.get('binding_id')==config['binding_id'] and state.get('state')=='STARTING'
                    and state.get('binding_id')==config['binding_id']
                    and state.get('launch_id')==launch.get('launch_id')
                    and state.get('browser_pid') is None,'DAILY_HEADLESS_REVISION_NOT_PERMITTED')
        backup=lab/('extension-before-1.0.26-'+uuid.uuid4().hex)
        shutil.copytree(lab/'extension',backup)
        write_json(backup/'daily-plan.json',plan)
        write_json(backup/'daily-headless-launch.json',launch)
        write_json(plan_path,{**plan,'state':'REVISING','revision_backup':str(backup)})
        # Only source assets are replaced, never browser Profile or login data.
        for name in ('daily-headless-worker.mjs','daily-client.mjs','daily-page.mjs','daily-extension-maintenance.mjs'):
            shutil.copyfile(root/'extension'/name,lab/'extension'/name)
        manifest=read_json(lab/'extension/manifest.json')
        manifest.update(version=VERSION,version_name=VERSION+' 专用无头日常候选')
        write_json(lab/'extension/manifest.json',manifest)
        require(not owned_processes(config),'DAILY_HEADLESS_PROFILE_BUSY')
        # The old start is archived, with confirmed Normal/zero-process exit;
        # it is never changed into a successful Native/login run.
        launch_path.unlink()
        desired={**config,'binding_id':uuid.uuid4().hex,'session_floor':1}
        write_json(plan_path,{'v':1,'state':'PREPARED','version':VERSION,'config':desired,
            'extension_backup':str(backup),'revision_backup':str(backup),'at':time.time(),
            'production_changed':False,'previous_attempt':'NO_NATIVE_NORMAL_EXIT_ROLLED_BACK'})
    return {'ok':True,'code':'DAILY_HEADLESS_REVISION_PREPARED','version':VERSION,
            'reload_required':True,'production_changed':False}


def cutover(root, *, rollback=False):
    root,lab,plan_path=paths(root)
    plan=read_json(plan_path)
    require(plan.get('state') in (('ACTIVE','ACTIVATION_INTENT') if rollback else ('PREPARED',)),
            'DAILY_HEADLESS_CUTOVER_STATE_INVALID')
    config=plan['config']
    require(not owned_processes(config),'DAILY_HEADLESS_PROFILE_BUSY')
    validate_metadata(root,config)
    with ExitStack() as locks:
        for name in ('daily-startup-config.lock','gateway.lock','browser-executor.lock','daily-browser-wake.lock','daily-headless-lifecycle.lock'):
            locks.enter_context(ProcessLock(root/'.local'/name))
        store=DailyStore(root/'.local/state.sqlite3')
        with closing(store.connect()) as c:
            idle(c)
            backup=root/'.local/backups'/('headless-'+('rollback-' if rollback else 'activate-')+uuid.uuid4().hex)
            backup.mkdir(parents=True)
            with closing(sqlite3.connect(backup/'state.sqlite3')) as target:c.backup(target)
        current=settings(root)
        service=read_json(root/'.local/daily-service.json')
        write_json(backup/'daily-startup.json',current)
        write_json(backup/'daily-service.json',service)
        write_json(backup/'daily-plan.json',plan)
        if rollback:
            previous=Path(plan['activation_backup'])
            require(previous.parent==root/'.local/backups','DAILY_HEADLESS_BACKUP_CHANGED')
            desired=read_json(previous/'daily-startup.json')
            replacement=read_json(previous/'daily-service.json')
            require(current.get('binding_id')==config['binding_id'] or plan['state']=='ACTIVATION_INTENT'
                    and current=={**desired,'enabled':False,'paused':True},'DAILY_HEADLESS_BINDING_CHANGED')
            require(all(service.get(key)==replacement.get(key) for key in ('app_id','tenant_key','enabled'))
                    and service.get('extension_id') in (replacement['extension_id'],config['extension_id']),
                    'DAILY_HEADLESS_SERVICE_CHANGED')
            binding='original'
        else:
            require(current and current['v']==1 and current['extension_id']==service.get('extension_id'),
                    'DAILY_HEADLESS_ORIGINAL_BINDING_REQUIRED')
            desired={**config,'session_floor':time.time()}
            replacement={**service,'extension_id':desired['extension_id']}
            binding=desired['binding_id']
        # Every mutating step has its original files/database in this backup.
        # The startup latch is disabled until the complete binding is written.
        if not rollback:plan.update(config=desired,activation_backup=str(backup))
        plan.update(state='ROLLBACK_INTENT' if rollback else 'ACTIVATION_INTENT',last_backup=str(backup))
        write_json(plan_path,plan)
        write_json(root/'.local/daily-startup.json',{**current,'enabled':False,'paused':True})
        with store.transaction() as c:
            idle(c)
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_browser_binding',?)",
                      (json.dumps({'v':1,'binding_id':binding}),))
        write_json(root/'.local/daily-service.json',replacement)
        write_json(root/'.local/daily-startup.json',desired)
        if not rollback:
            plan.update(config=desired,activation_backup=str(backup))
        plan.update(state='ROLLED_BACK' if rollback else 'ACTIVE',production_changed=True,at=time.time())
        write_json(plan_path,plan)
    return {'ok':True,'code':'DAILY_HEADLESS_ROLLED_BACK' if rollback else 'DAILY_HEADLESS_ACTIVATED',
            'gateway_start_required':True,'history_preserved':True}


def quiesce(root):
    root,_,_=paths(root)
    config=settings(root)
    require(config and config.get('mode')=='headless','DAILY_HEADLESS_NOT_ACTIVE')
    store=DailyStore(root/'.local/state.sqlite3')
    with store.transaction() as c:
        idle(c)
        state=read_health(c)
        require(state.get('binding_id')==config['binding_id'] and state.get('state')=='READY'
                and type(state.get('browser_pid')) is int and isinstance(state.get('launch_id'),str),
                'DAILY_HEADLESS_NOT_READY')
        value={k:state[k] for k in ('binding_id','browser_pid','launch_id')}
        c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_headless_stop',?)",(json.dumps(value),))
        save_health(c,{**state,'state':'STOPPING','at':time.time()})
    return {'ok':True,'code':'DAILY_HEADLESS_STOP_REQUESTED','normal_exit_pending':True}


def main():
    import argparse
    parser=argparse.ArgumentParser()
    parser.add_argument('mode',choices=['stage','revise','activate','quiesce','resume','recover-closed','recover-check','recover-start','rollback'])
    args=parser.parse_args()
    root=Path(__file__).resolve().parent.parent
    try:
        if args.mode in ('resume', 'recover-closed', 'recover-check', 'recover-start'):
            from .daily_headless_resume import request
            value = request(root, recover_closed=args.mode == 'recover-closed', recover_check=args.mode == 'recover-check',
                            recover_start=args.mode == 'recover-start')
        else:
            value=stage(root) if args.mode=='stage' else revise(root) if args.mode=='revise' else quiesce(root) if args.mode=='quiesce' else cutover(root,rollback=args.mode=='rollback')
        print(json.dumps(value,ensure_ascii=True))
        return 0
    except Exception as error:
        from .domain import BridgeError
        print(json.dumps({'ok':False,'code':error.code if isinstance(error,BridgeError) else 'DAILY_HEADLESS_SETUP_FAILED'}))
        return 2


if __name__=='__main__':
    raise SystemExit(main())
