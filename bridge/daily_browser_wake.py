"""Wake the pinned Chrome Profile for eligible durable work; never claim or submit."""
from contextlib import closing
import ctypes
import json
import os
from pathlib import Path
import subprocess
import time

from .daily_startup import settings, read_json, write_json, validate_browser
from .daily_status import availability
from .daily_store import require
from .domain import BridgeError
from .lock import ProcessLock


def chrome_running():
    """Conservative process inventory; never attach to or change user windows."""
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    from ctypes import wintypes
    class Entry(ctypes.Structure):
        _fields_ = [('size',wintypes.DWORD),('usage',wintypes.DWORD),('pid',wintypes.DWORD),
                    ('heap',ctypes.c_size_t),('module',wintypes.DWORD),('threads',wintypes.DWORD),
                    ('parent',wintypes.DWORD),('priority',wintypes.LONG),('flags',wintypes.DWORD),
                    ('exe',wintypes.WCHAR*260)]
    kernel=ctypes.WinDLL('kernel32',use_last_error=True)
    kernel.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD]
    kernel.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
    kernel.Process32FirstW.argtypes=kernel.Process32NextW.argtypes=[wintypes.HANDLE,ctypes.POINTER(Entry)]
    kernel.CloseHandle.argtypes=[wintypes.HANDLE]
    handle=kernel.CreateToolhelp32Snapshot(2,0)
    require(handle != ctypes.c_void_p(-1).value, 'DAILY_BROWSER_PROCESS_CHECK_FAILED')
    try:
        entry=Entry();entry.size=ctypes.sizeof(entry)
        ok=kernel.Process32FirstW(handle,ctypes.byref(entry))
        require(ok, 'DAILY_BROWSER_PROCESS_CHECK_FAILED')
        while ok:
            if entry.exe.lower() == 'chrome.exe': return True
            ok=kernel.Process32NextW(handle,ctypes.byref(entry))
        require(ctypes.get_last_error()==18, 'DAILY_BROWSER_PROCESS_CHECK_FAILED')
        return False
    finally:
        kernel.CloseHandle(handle)


def logon_id():
    """Token AuthenticationId stays stable across processes, changes at logon."""
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    from ctypes import wintypes
    advapi = ctypes.WinDLL('advapi32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.GetCurrentProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    advapi.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
    advapi.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p,
                                         wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
    token = wintypes.HANDLE()
    require(advapi.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)), 'DAILY_LOGON_ID_UNAVAILABLE')
    try:
        buffer, length = ctypes.create_string_buffer(128), wintypes.DWORD()
        require(advapi.GetTokenInformation(token, 10, buffer, 128, ctypes.byref(length)) and length.value >= 16,
                'DAILY_LOGON_ID_UNAVAILABLE')
        return buffer.raw[8:16].hex()
    finally:
        kernel.CloseHandle(token)


def launch_chrome(config):
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    require(not chrome_running(), 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
    info = subprocess.STARTUPINFO()
    info.dwFlags = subprocess.STARTF_USESHOWWINDOW
    info.wShowWindow = 7  # SW_SHOWMINNOACTIVE; the extension owns the execution window.
    return subprocess.Popen([config['chrome_exe'], '--user-data-dir=' + config['user_data_dir'],
                             '--profile-directory=' + config['profile'], '--new-window', 'about:blank'],
                            shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, startupinfo=info)


class DailyBrowserWake:
    def __init__(self, store, catalog, config, *, video_enabled=False, clock=time.time,
                 identity=logon_id, launch=launch_chrome, validate=validate_browser):
        self.store, self.catalog, self.config = store, catalog, config
        self.root = Path(store.path).resolve().parent.parent
        self.path = self.root / '.local/daily-browser-wake.json'
        self.clock, self.identity, self.launch, self.validate = clock, identity, launch, validate
        self.video_enabled = video_enabled
        self.last_code = None
        self.process = None
        self.running = chrome_running
        self.headless = None

    def demand(self, c):
        if c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] != 1:
            return False
        from .daily_image_browser import BrowserImageReads
        from .daily_image_results import DailyImageResults
        results=DailyImageResults(self.store)
        images=BrowserImageReads(results)
        if images.enabled and (images.active(c) or images.pending(c)):
            return True
        row = self.store.next_eligible(c, allow_video=self.video_enabled,
                                      allow_video_references=self.video_enabled,allow_images=results.enabled)
        if row is None:
            return False
        snap = json.loads(row['snapshot'])
        topic = self.store.topic(c, snap['session_id'], row['scope'])
        require(topic['app_id'] == self.config.app_id and topic['tenant_key'] == self.config.tenant_key,
                'DAILY_WAKE_SCOPE_MISMATCH')
        self.catalog.get(snap['model']['id'])
        job = c.execute('SELECT phase,submission_id FROM daily_jobs WHERE task_id=?', (row['id'],)).fetchone()
        return job['phase'] == 'QUEUED' and job['submission_id'] is None

    def _record(self, saved, code, **extra):
        value = {**saved, **extra, 'code': code, 'at': self.clock()}
        # Idle polls do not continually rewrite files or reset the launch latch.
        if code != saved.get('code') or any(saved.get(k) != v for k, v in extra.items()):
            write_json(self.path, value)
        self.last_code = code
        return code

    def tick(self):
        try:
            config = settings(self.root)
            if not config or not config['enabled'] or config['paused']:
                return 'DAILY_BROWSER_WAKE_DISABLED'
            if config.get('mode') == 'headless':
                if self.headless is None:
                    from .daily_headless_lifecycle import HeadlessLifecycle
                    self.headless = HeadlessLifecycle(self.root,self.store,clock=self.clock)
                return self.headless.tick(config)
            with ProcessLock(self.root / '.local/daily-browser-wake.lock'):
                saved = read_json(self.path)
                with closing(self.store.connect()) as c:
                    preference = c.execute("SELECT value FROM runtime_health WHERE key='daily_browser_preference'").fetchone()
                    if preference and json.loads(preference[0]).get('enabled') is False:
                        return self._record(saved, 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
                    health = availability(c, now=self.clock())
                    if health['extension_state'] == 'CONNECTED':
                        return self._record(saved, 'DAILY_BROWSER_CONNECTED', attempted=False)
                    if not health['feishu_connected'] or not self.demand(c):
                        return self._record(saved, 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
                identity = self.identity()
                if saved.get('logon_id') == identity and saved.get('attempted'):
                    if self.process is not None and self.process.poll() is not None:
                        return self._record(saved, 'DAILY_BROWSER_EXITED_BEFORE_CONNECT', exit_code=self.process.returncode)
                    return self._record(saved, 'DAILY_BROWSER_START_UNCONFIRMED')
                if self.running():
                    return self._record(saved, 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
                self.validate(self.root, config)
                if self.running():
                    return self._record(saved, 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
                # Persist before creating a process. An unknown result is never
                # converted into a retry on the next heartbeat or gateway restart.
                self._record(saved, 'DAILY_BROWSER_START_REQUESTED', logon_id=identity, attempted=True)
                self.process = self.launch(config)
                require(type(self.process.pid) is int and self.process.pid > 0, 'DAILY_BROWSER_PROCESS_UNCONFIRMED')
                self._record(read_json(self.path), 'DAILY_BROWSER_START_REQUESTED', process_id=self.process.pid,
                             launch_mode='MINIMIZED_BLANK_WINDOW', chrome_processes_absent_before=True)
                return 'DAILY_BROWSER_START_REQUESTED'
        except Exception as error:
            # A browser problem must not stop Feishu intake or its outbox workers.
            self.last_code = error.code if isinstance(error, BridgeError) else 'DAILY_BROWSER_WAKE_UNAVAILABLE'
            if self.last_code == 'GATEWAY_ALREADY_RUNNING':
                return 'DAILY_BROWSER_WAKE_BUSY'
            try:
                self._record(read_json(self.path), self.last_code)
            except Exception:
                pass
            return self.last_code


def recover_browser(root, task_id, *, apply=False):
    """Explicit one-shot browser recovery; the original queued task is never replayed."""
    import sqlite3
    import uuid
    from .daily_catalog import DailyCatalog
    from .daily_config import load_daily_config
    from .daily_store import DailyStore
    root=Path(root).resolve()
    require(isinstance(task_id,str) and task_id, 'DAILY_BROWSER_RECOVERY_TASK_REQUIRED')
    config=settings(root)
    require(config and config['enabled'] and not config['paused'], 'DAILY_BROWSER_WAKE_DISABLED')
    store=DailyStore(root/'.local/state.sqlite3')
    with ProcessLock(root/'.local/daily-browser-wake.lock'):
        path=root/'.local/daily-browser-wake.json';saved=read_json(path)
        require(saved.get('attempted') is True and saved.get('logon_id')==logon_id(), 'DAILY_BROWSER_RECOVERY_NOT_ELIGIBLE')
        require('explicit_recovery' not in saved, 'DAILY_BROWSER_RECOVERY_ALREADY_USED')
        require(not chrome_running(), 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
        with closing(store.connect()) as c:
            health=availability(c)
            require(health['feishu_connected'] and health['extension_state']!='CONNECTED', 'DAILY_BROWSER_RECOVERY_CONNECTION_CHANGED')
            preference=c.execute("SELECT value FROM runtime_health WHERE key='daily_browser_preference'").fetchone()
            require(preference and json.loads(preference[0]).get('enabled') is True, 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
            require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0]==1, 'DAILY_BROWSER_RECOVERY_EXECUTOR_DIRTY')
            task=store.next_eligible(c)
            require(task and task['id']==task_id and task['state']=='QUEUED', 'DAILY_BROWSER_RECOVERY_TASK_CHANGED')
            job=c.execute('SELECT * FROM daily_jobs WHERE task_id=?',(task_id,)).fetchone()
            require(job['phase']=='QUEUED' and all(job[k] is None for k in ('document_id','tab_id','submission_id','question_id','answer_id')),
                    'DAILY_BROWSER_RECOVERY_ALREADY_BOUND')
            snap=json.loads(task['snapshot']);daily=load_daily_config(root)
            require(snap['app_id']==daily.app_id and snap['tenant_key']==daily.tenant_key, 'DAILY_WAKE_SCOPE_MISMATCH')
            DailyCatalog.load(root).get(snap['model']['id'])
            validate_browser(root,config)
            require(not chrome_running(), 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
            if not apply:return {'ok':True,'code':'DAILY_BROWSER_RECOVERY_READY','task_id':task_id,'will_resubmit':False}
            backup=root/'.local/backups'/('browser-start-recovery-'+uuid.uuid4().hex+'.sqlite3')
            backup.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(backup)) as target:c.backup(target)
        require(not chrome_running(), 'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
        saved['explicit_recovery']={'at':time.time(),'task_id':task_id,'state':'INTENT_RECORDED',
                                    'previous_launch':{key:value for key,value in saved.items()},'backup':str(backup)}
        write_json(path,saved)
        try:
            process=launch_chrome(config)
            require(type(process.pid) is int and process.pid>0, 'DAILY_BROWSER_PROCESS_UNCONFIRMED')
        except Exception:
            saved['explicit_recovery'].update(state='START_UNCONFIRMED')
            write_json(path,saved)
            raise BridgeError('DAILY_BROWSER_RECOVERY_START_UNCONFIRMED') from None
        saved['explicit_recovery'].update(state='START_REQUESTED',process_id=process.pid)
        write_json(path,saved)
        return {'ok':True,'code':'DAILY_BROWSER_RECOVERY_STARTED','task_id':task_id,'process_id':process.pid,'will_resubmit':False}
