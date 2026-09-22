"""Explicit isolated-lab prepare/login/probe commands, separate from daily service."""
from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import subprocess
import sys
import time
import winreg

ROOT=Path(__file__).resolve().parents[2]
LAB=ROOT/'.local/headless-lab'
SOURCE=Path(__file__).resolve().parent
HOST='com.feishu_poe.headless_probe'
REGKEY='Software\\Google\\Chrome\\NativeMessagingHosts\\'+HOST
LOGIN_VERSION='1.0.24.2'
LOGIN_REVISION='headless-login-2'


def archive_login_attempt(previous):
    """Preserve a finished read-only failure before an explicitly revised check.

    An unfinished/unknown attempt or the same code version cannot be staged
    again. This never resets an accepted probe or a daily-service task.
    """
    run_id=previous.get('run_id','')
    require(re.fullmatch(r'[0-9a-f]{32}',run_id) is not None
            and (LAB/'login-check-launch.json').is_file() and (LAB/'login-process-result.json').is_file(),
            'HEADLESS_LOGIN_PREVIOUS_ATTEMPT_UNCONFIRMED')
    launch=json.loads((LAB/'login-check-launch.json').read_text(encoding='utf-8'))
    require(launch.get('run_id')==run_id and previous.get('worker_revision')!=LOGIN_REVISION
            and previous.get('manifest_version')!=LOGIN_VERSION,'HEADLESS_LOGIN_CHECK_ALREADY_STARTED')
    names=['login-plan.json','login-check-launch.json','login-process-result.json']
    accepted=(LAB/'login-intent.json').exists()
    if accepted:
        require((LAB/'login-result.json').is_file(),'HEADLESS_LOGIN_PREVIOUS_ATTEMPT_UNCONFIRMED')
        intent=json.loads((LAB/'login-intent.json').read_text(encoding='utf-8'))
        result=json.loads((LAB/'login-result.json').read_text(encoding='utf-8'))
        process=json.loads((LAB/'login-process-result.json').read_text(encoding='utf-8'))
        report=result.get('report',{});context=result.get('browser_context',{})
        require(intent.get('run_id')==run_id and result.get('run_id')==run_id
                and result.get('worker_revision')==previous.get('worker_revision')
                and report.get('ok') is False and report.get('code')=='HEADLESS_LOGIN_TIMED_OUT'
                and report.get('read_only') is True and report.get('poe_send_enabled') is False
                and report.get('file_selection_enabled') is False and report.get('window_closed') is True
                and 'cleanup_code' not in report and result.get('business_queue_connected') is False
                and type(launch.get('pid')) is int and launch['pid']>0
                and context.get('browser_pid')==launch['pid'] and context.get('profile_verified') is True
                and context.get('headless_command_verified') is True
                and process.get('pid')==launch['pid'] and process.get('exit_code')==0
                and process.get('normal_exit') is True and process.get('remaining_owned_processes')==[],
                'HEADLESS_LOGIN_PREVIOUS_ATTEMPT_UNCONFIRMED')
        names+=['login-intent.json','login-result.json']
    else:
        require(not (LAB/'login-result.json').exists(),'HEADLESS_LOGIN_PREVIOUS_ATTEMPT_UNCONFIRMED')
    targets=[LAB/(name[:-5]+'-'+run_id+'.json') for name in names]
    require(not any(target.exists() for target in targets),'HEADLESS_LOGIN_ATTEMPT_ALREADY_ARCHIVED')
    for name,target in zip(names,targets):
        shutil.copyfile(LAB/name,target)
        require((LAB/name).read_bytes()==target.read_bytes(),'HEADLESS_LOGIN_ARCHIVE_UNCONFIRMED')
    return accepted


def require(value,code):
    if not value:raise ValueError(code)


def save(path,value):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    temp=path.with_suffix('.tmp');temp.write_text(json.dumps(value,ensure_ascii=False,indent=2),encoding='utf-8');os.replace(temp,path)


def split_commandline(text):
    from ctypes import wintypes
    shell=ctypes.WinDLL('shell32',use_last_error=True);kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    shell.CommandLineToArgvW.argtypes=[wintypes.LPCWSTR,ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype=ctypes.POINTER(wintypes.LPWSTR);kernel.LocalFree.argtypes=[ctypes.c_void_p]
    count=ctypes.c_int();args=shell.CommandLineToArgvW(text,ctypes.byref(count))
    require(bool(args),'PROFILE_COMMAND_LINE_UNCONFIRMED')
    try:return [args[i] for i in range(count.value)]
    finally:kernel.LocalFree(args)


def profile_processes(profile):
    executable=Path(os.environ['SystemRoot'])/'System32/WindowsPowerShell/v1.0/powershell.exe'
    code="[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); @(Get-CimInstance Win32_Process -Filter \"Name = 'chrome.exe'\" | Select-Object ProcessId,ParentProcessId,CommandLine) | ConvertTo-Json -Compress"
    result=subprocess.run([str(executable),'-NoProfile','-NonInteractive','-Command',code],stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                          encoding='utf-8',errors='strict',timeout=15,creationflags=subprocess.CREATE_NO_WINDOW,shell=False)
    require(result.returncode==0,'PROFILE_PROCESS_CHECK_FAILED')
    rows=json.loads(result.stdout or '[]');rows=rows if isinstance(rows,list) else [rows]
    found=[]
    for row in rows:
        raw=row.get('CommandLine')
        require(isinstance(raw,str) and raw,'PROFILE_PROCESS_COMMAND_UNCONFIRMED')
        args=split_commandline(raw);directory=None
        for i,arg in enumerate(args):
            if arg.startswith('--user-data-dir='):directory=arg.split('=',1)[1]
            elif arg=='--user-data-dir' and i+1<len(args):directory=args[i+1]
        if directory and Path(directory).resolve()==Path(profile).resolve():found.append(int(row['ProcessId']))
    return found


def validate_profile_metadata(config):
    """Check installed metadata, without treating it as proof the worker ran.

    Chromium ExtensionPrefs now derives enabled state from disable_reasons;
    its empty set is normally omitted. ExitTypeService writes exit_type and
    no longer requires the legacy exited_cleanly boolean. Explicit conflicting
    or malformed values are still rejected. Never write Chrome preferences.
    """
    profile=Path(config['profile'])/'Default'
    preferences=profile/'Secure Preferences'
    require(preferences.is_file(),'LOAD_CANDIDATE_EXTENSION_REQUIRED')
    item=json.loads(preferences.read_text(encoding='utf-8')).get('extensions',{}).get('settings',{}).get(config['extension_id'])
    require(type(item) is dict and isinstance(item.get('path'),str) and item['path'],
            'LOAD_CANDIDATE_EXTENSION_REQUIRED')
    require(Path(item['path']).resolve()==Path(config['extension_path']).resolve()
            and type(item.get('location')) is int and item['location']==4,
            'HEADLESS_LAB_EXTENSION_REGISTRATION_CHANGED')
    if 'state' in item:
        require(type(item['state']) is int and item['state']==1,'HEADLESS_LAB_EXTENSION_STATE_UNCONFIRMED')
    if 'disable_reasons' in item:
        require(type(item['disable_reasons']) is list and not item['disable_reasons'],
                'HEADLESS_LAB_EXTENSION_DISABLED_OR_UNCONFIRMED')
    details=json.loads((profile/'Preferences').read_text(encoding='utf-8')).get('profile',{})
    require(details.get('exit_type')=='Normal','HEADLESS_LAB_NORMAL_EXIT_REQUIRED')
    if 'exited_cleanly' in details:
        require(details['exited_cleanly'] is True,'HEADLESS_LAB_NORMAL_EXIT_REQUIRED')
    return {'registered_path_verified':True,'unpacked_location_verified':True,
            'disable_reasons':'empty' if 'disable_reasons' in item else 'absent',
            'legacy_state_present':'state' in item,'exit_type':'Normal',
            'legacy_clean_exit_present':'exited_cleanly' in details}


def prepare():
    require(not (LAB/'config.json').exists(),'HEADLESS_LAB_ALREADY_PREPARED')
    require(not profile_processes(LAB/'user-data'),'HEADLESS_LAB_PROFILE_IN_USE')
    require((LAB/'result.json').is_file(),'HEADLESS_LOCAL_BASELINE_REQUIRED')
    baseline=json.loads((LAB/'result.json').read_text())
    require(len(baseline)==2 and all(r['ok'] and r['exit_code']==0 and not r['remaining_owned_processes'] for r in baseline),'HEADLESS_LOCAL_BASELINE_FAILED')
    extension=LAB/'extension';require(not extension.exists(),'HEADLESS_LAB_EXTENSION_CONFLICT')
    production=json.loads((ROOT/'.local/daily-startup.json').read_text())
    require(Path(production['user_data_dir']).resolve()!=(LAB/'user-data').resolve(),'HEADLESS_LAB_PROFILE_NOT_ISOLATED')
    node=shutil.which('node.exe');require(node,'HEADLESS_LAB_NODE_MISSING')
    # Only a public key is retained to give this private candidate a stable, distinct ID.
    js="const c=require('node:crypto');const {publicKey}=c.generateKeyPairSync('rsa',{modulusLength:2048});const der=publicKey.export({type:'spki',format:'der'});const h=c.createHash('sha256').update(der).digest('hex').slice(0,32);console.log(JSON.stringify({key:der.toString('base64'),id:h.replace(/./g,x=>String.fromCharCode(97+parseInt(x,16)))}));"
    result=subprocess.run([node,'-e',js],capture_output=True,text=True,check=True,creationflags=subprocess.CREATE_NO_WINDOW,shell=False)
    identity=json.loads(result.stdout)
    require(identity['id']!=production['extension_id'],'HEADLESS_LAB_ID_NOT_ISOLATED')
    config={'v':1,'run_id':secrets.token_hex(16),'expires_at':time.time()+86400,'extension_id':identity['id'],'extension_key':identity['key'],
            'chrome_exe':production['chrome_exe'],'profile':str(LAB/'user-data'),'extension_path':str(extension),'production_connected':False}
    shutil.copytree(ROOT/'extension',extension)
    manifest=json.loads((extension/'manifest.json').read_text())
    manifest.update(key=identity['key'],name='Feishu Poe Bridge — 专用配置候选',version_name='1.0.24 无头兼容性探测（未接业务）',
                    description='专用配置的一次本地无头兼容性探测；暂不连接飞书队列，不向Poe发送问题。',
                    permissions=[*manifest['permissions'],'tabs'],
                    background={'service_worker':'headless-worker.mjs','type':'module'},
                    host_permissions=['http://127.0.0.1/*'],action={'default_popup':'headless-popup.html','default_title':'专用配置候选：暂不接任务'})
    save(extension/'manifest.json',manifest)
    for source,target in [('worker.mjs','headless-worker.mjs'),('popup.html','headless-popup.html'),('popup.mjs','headless-popup.mjs')]:
        shutil.copyfile(SOURCE/source,extension/target)
    (extension/'headless-config.mjs').write_text('export const RUN_ID='+json.dumps(config['run_id'])+';\nexport const HOST='+json.dumps(HOST)+';\n',encoding='utf-8')
    launcher=LAB/'run-host.cmd'
    launcher.write_bytes(('@echo off\r\nsetlocal DisableDelayedExpansion\r\ncd /d "%~dp0..\\.."\r\nif errorlevel 1 exit /b 10\r\n'
                          '".venv\\Scripts\\python.exe" -I -u -X utf8 "tools\\headless_lab\\native_host.py" %*\r\nexit /b %errorlevel%\r\n').encode('ascii'))
    host=LAB/'host.json';save(host,{'name':HOST,'description':'Synthetic isolated headless feasibility only','path':str(launcher),'type':'stdio',
                                'allowed_origins':['chrome-extension://'+identity['id']+'/']})
    for view in (winreg.KEY_WOW64_32KEY,winreg.KEY_WOW64_64KEY):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER,REGKEY,0,winreg.KEY_READ|view) as handle:previous=winreg.QueryValueEx(handle,'')[0]
        except FileNotFoundError:previous=None
        require(previous in (None,str(host)),'HEADLESS_LAB_NATIVE_REGISTRATION_CONFLICT')
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER,REGKEY) as handle:winreg.SetValueEx(handle,'',0,winreg.REG_SZ,str(host))
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER,REGKEY) as handle:require(winreg.QueryValueEx(handle,'')[0]==str(host),'HEADLESS_LAB_NATIVE_REGISTRATION_UNCONFIRMED')
    save(LAB/'config.json',config)
    return {'ok':True,'code':'HEADLESS_LAB_PREPARED','extension_id':identity['id'],'profile':config['profile'],'extension_path':str(extension),'production_connected':False}


def completed_baseline(config):
    require((LAB/'native-result.json').is_file() and (LAB/'extension-process-result.json').is_file(),
            'HEADLESS_LAB_COMPLETED_BASELINE_REQUIRED')
    native=json.loads((LAB/'native-result.json').read_text(encoding='utf-8'))
    observed=json.loads((LAB/'extension-process-result.json').read_text(encoding='utf-8'))
    require(native.get('ok') is True and native.get('run_id')==config['run_id']
            and native.get('code')=='HEADLESS_NATIVE_PROBE_COMPLETE'
            and observed.get('normal_exit') is True and observed.get('remaining_owned_processes')==[],
            'HEADLESS_LAB_COMPLETED_BASELINE_REQUIRED')


def stage_login_check():
    """Install candidate source while closed; require a real reload before launch."""
    config=json.loads((LAB/'config.json').read_text(encoding='utf-8'))
    sys.path.insert(0,str(ROOT))
    from bridge.lock import ProcessLock
    with ProcessLock(LAB/'launcher.lock'):
        require(not profile_processes(config['profile']),'HEADLESS_LAB_PROFILE_IN_USE')
        validate_profile_metadata(config);completed_baseline(config)
        old=LAB/'login-plan.json'
        extension=Path(config['extension_path'])
        manifest=json.loads((extension/'manifest.json').read_text(encoding='utf-8'))
        require(manifest.get('key')==config['extension_key']
                and manifest.get('background')=={'service_worker':'headless-worker.mjs','type':'module'},
                'HEADLESS_LOGIN_CANDIDATE_CHANGED')
        retired=archive_login_attempt(json.loads(old.read_text(encoding='utf-8'))) if old.exists() else False
        require(old.exists() or not (LAB/'login-intent.json').exists(),'HEADLESS_LOGIN_CHECK_ALREADY_STARTED')
        for source,target in [('login-worker.mjs','headless-worker.mjs'),('login-check.mjs','login-check.mjs'),('login-page.mjs','login-page.mjs')]:
            shutil.copyfile(SOURCE/source,extension/target)
        plan={'run_id':secrets.token_hex(16),'expires_at':time.time()+86400,'mode':'read_only_login_check',
              'worker_revision':LOGIN_REVISION,'manifest_version':LOGIN_VERSION,
              'poe_send_enabled':False,'business_queue_connected':False}
        (extension/'headless-login-config.mjs').write_text('export const RUN_ID='+json.dumps(plan['run_id'])+';\nexport const HOST='+json.dumps(HOST)+';\n',encoding='utf-8')
        launcher=LAB/'run-host.cmd'
        if not (LAB/'run-probe-host.cmd').exists():shutil.copyfile(launcher,LAB/'run-probe-host.cmd')
        launcher.write_bytes(('@echo off\r\nsetlocal DisableDelayedExpansion\r\ncd /d "%~dp0..\\.."\r\nif errorlevel 1 exit /b 10\r\n'
                              '".venv\\Scripts\\python.exe" -I -u -X utf8 "tools\\headless_lab\\login_host.py" %*\r\nexit /b %errorlevel%\r\n').encode('ascii'))
        manifest.update(version=LOGIN_VERSION,version_name=LOGIN_VERSION+' 专用配置登录核对（未接业务）')
        save(extension/'manifest.json',manifest);save(LAB/'login-plan.json',plan)
        if retired:
            # The exact original bytes remain in their immutable run-ID records.
            (LAB/'login-intent.json').unlink();(LAB/'login-result.json').unlink()
    return {'ok':True,'code':'HEADLESS_LOGIN_RELOAD_REQUIRED','candidate_version':LOGIN_VERSION,
            'extension_id':config['extension_id'],'poe_send_enabled':False}


def validate_login_stage(config):
    require((LAB/'login-plan.json').is_file(),'HEADLESS_LOGIN_STAGE_REQUIRED')
    plan=json.loads((LAB/'login-plan.json').read_text(encoding='utf-8'))
    require(plan.get('worker_revision')==LOGIN_REVISION and plan.get('manifest_version')==LOGIN_VERSION
            and time.time()<plan.get('expires_at',0),'HEADLESS_LOGIN_STAGE_UNCONFIRMED')
    require(not (LAB/'login-intent.json').exists(),'HEADLESS_LOGIN_CHECK_ALREADY_STARTED')
    launch=LAB/'login-check-launch.json'
    if launch.exists():
        previous=json.loads(launch.read_text(encoding='utf-8'))
        require(previous.get('run_id')!=plan['run_id'],'HEADLESS_LOGIN_CHECK_ALREADY_STARTED')
    manifest=json.loads((Path(config['extension_path'])/'manifest.json').read_text(encoding='utf-8'))
    prefs=json.loads((Path(config['profile'])/'Default/Secure Preferences').read_text(encoding='utf-8'))
    item=prefs.get('extensions',{}).get('settings',{}).get(config['extension_id'],{})
    require(manifest.get('version')==LOGIN_VERSION
            and item.get('service_worker_registration_info',{}).get('version')==LOGIN_VERSION,
            'HEADLESS_LOGIN_RELOAD_REQUIRED')
    return plan


def launch(mode):
    config=json.loads((LAB/'config.json').read_text(encoding='utf-8'))
    require(not profile_processes(config['profile']),'HEADLESS_LAB_PROFILE_IN_USE')
    require(mode in ('setup','probe','login','check-login'),'HEADLESS_LAB_MODE_INVALID')
    if mode=='probe':
        require(not (LAB/'native-intent.json').exists(),'HEADLESS_LAB_PROBE_ALREADY_STARTED')
        validate_profile_metadata(config)
    if mode in ('login','check-login'):
        validate_profile_metadata(config)
        completed_baseline(config)
    if mode=='check-login':
        require((LAB/'login-launch.json').is_file(),'HEADLESS_MANUAL_LOGIN_REQUIRED')
        previous=json.loads((LAB/'login-launch.json').read_text(encoding='utf-8'))
        require(previous.get('mode')=='login' and previous.get('state')=='START_REQUESTED',
                'HEADLESS_MANUAL_LOGIN_REQUIRED')
        validate_login_stage(config)
    # A named lock protects simultaneous calls to this fixed isolated launcher.
    sys.path.insert(0,str(ROOT))
    from bridge.lock import ProcessLock
    with ProcessLock(LAB/'launcher.lock'):
        require(not profile_processes(config['profile']),'HEADLESS_LAB_PROFILE_IN_USE')
        if mode=='probe':
            require(not (LAB/'native-intent.json').exists(),'HEADLESS_LAB_PROBE_ALREADY_STARTED')
            metadata=validate_profile_metadata(config)
            save(LAB/'profile-preflight.json',{'at':time.time(),'run_id':config['run_id'],**metadata})
        if mode in ('login','check-login'):validate_profile_metadata(config)
        if mode=='check-login':
            plan=validate_login_stage(config)
        saved=LAB/({'setup':'setup-launch.json','login':'login-launch.json','check-login':'login-check-launch.json'}.get(mode,'launch.json'))
        args=[config['chrome_exe'],'--user-data-dir='+config['profile'],'--profile-directory=Default','--no-first-run','--no-default-browser-check']
        headless=mode in ('probe','check-login')
        args+=['--headless','about:blank'] if headless else ['--new-window','https://poe.com/GPT-5.4-Nano' if mode=='login' else 'chrome://extensions/']
        identity={'run_id':plan['run_id']} if mode=='check-login' else {}
        save(saved,{'at':time.time(),'mode':mode,'state':'INTENT_RECORDED',**identity})
        process=subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                 cwd=str(LAB),shell=False,creationflags=subprocess.CREATE_NO_WINDOW)
        save(saved,{'at':time.time(),'mode':mode,'state':'START_REQUESTED','pid':process.pid,**identity})
        if headless:
            from tools.headless_lab.observation import observe
            observed=observe(process)
            save(LAB/('login-process-result.json' if mode=='check-login' else 'extension-process-result.json'),observed)
            return {'ok':observed['normal_exit'] and not observed['remaining_owned_processes'],
                    'code':'HEADLESS_LAB_OBSERVED','mode':mode,'pid':process.pid,
                    'normal_exit':observed['normal_exit'],'samples':len(observed['samples']),
                    'visible_windows_max':max((s['visible_count'] for s in observed['samples']),default=None)}
        return {'ok':True,'code':'HEADLESS_LAB_STARTED','mode':mode,'pid':process.pid}


if __name__=='__main__':
    try:
        require(sys.argv[1:] in (['prepare'],['setup'],['probe'],['login'],['stage-login-check'],['check-login']),'HEADLESS_LAB_ARGUMENTS_INVALID')
        result=prepare() if sys.argv[1]=='prepare' else stage_login_check() if sys.argv[1]=='stage-login-check' else launch(sys.argv[1])
        save(LAB/'control-result.json',result)
        if sys.stdout:print(json.dumps(result,ensure_ascii=False))
    except Exception as error:
        code=str(error) if isinstance(error,ValueError) else 'HEADLESS_LAB_CONTROL_FAILED'
        save(LAB/'control-result.json',{'ok':False,'code':code})
        if sys.stdout:print(json.dumps({'ok':False,'code':code}))
        raise SystemExit(2)
