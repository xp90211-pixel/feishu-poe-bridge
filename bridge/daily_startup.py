"""Current-user login launcher. No business messages or browser automation here."""
from contextlib import closing
import ctypes
import io
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys
import time
import uuid

from .daily_config import load_daily_config
from .daily_store import DailyMaintenanceStore, require
from .daily_status import availability, request_stop
from .domain import BridgeError
from .lock import ProcessLock

RUN_KEY = r'Software\Microsoft\Windows\CurrentVersion\Run'
RUN_NAME = 'FeishuPoeBridgeDaily'
CONFIG = 'daily-startup.json'
RETRYABLE_WORKER_CODES = {'ATTACHMENT_SDK_START_FAILED', 'ATTACHMENT_SDK_RUNTIME_FAILED'}
MAX_WORKER_RESTARTS = 5
MAX_SUPERVISOR_RESTARTS = 3
ACTIVE_LAUNCH_CODES = {'DAILY_LISTENER_ONLINE', 'DAILY_LISTENER_CONNECTING', 'DAILY_LISTENER_STARTING',
    'DAILY_LISTENER_RECONNECT_WAIT', 'DAILY_GATEWAY_OWNED_WAITING', 'DAILY_STOP_WAITING_FOR_IDLE',
    'DAILY_SUPERVISOR_RECONNECT_WAIT', 'DAILY_DATABASE_BUSY_WAITING', 'DAILY_WORKER_OWNED_WAITING'}


def read_json(path, limit=16384):
    try:
        with Path(path).open('rb') as stream:
            data = stream.read(limit + 1)
        require(len(data) <= limit, 'DAILY_STARTUP_FILE_INVALID')
        result = json.loads(data.decode('utf-8-sig'))
        require(type(result) is dict, 'DAILY_STARTUP_FILE_INVALID')
        return result
    except FileNotFoundError:
        return {}
    except (ValueError, UnicodeError):
        raise BridgeError('DAILY_STARTUP_FILE_INVALID') from None


def _read_startup_observation(path):
    """Retry only snapshot reads, never the scheduler actions preceding them."""
    for attempt in range(3):
        try:
            return read_json(path)
        except PermissionError:
            if attempt == 2:
                raise BridgeError('DAILY_STARTUP_OBSERVATION_UNAVAILABLE') from None
            time.sleep(.1)


def write_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + uuid.uuid4().hex + '.tmp')
    try:
        with temp.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def settings(root):
    value = read_json(Path(root) / '.local' / CONFIG)
    if not value:
        return None
    fields = {'v', 'root', 'enabled', 'paused', 'chrome_exe', 'user_data_dir', 'profile', 'extension_id'}
    dedicated = value.get('v') == 2 and type(value.get('v')) is int
    require(set(value) == fields | ({'mode', 'binding_id', 'session_floor'} if dedicated else set())
            and type(value.get('v')) is int and value['v'] in (1, 2)
            and type(value['enabled']) is bool and type(value['paused']) is bool
            and value['root'] == str(Path(root).resolve()), 'DAILY_STARTUP_CONFIG_INVALID')
    require(all(isinstance(value[k], str) and value[k] and '\x00' not in value[k]
                for k in ('chrome_exe', 'user_data_dir', 'profile', 'extension_id')),
            'DAILY_STARTUP_CONFIG_INVALID')
    if dedicated:
        require(value['mode'] == 'headless' and value['profile'] == 'Default'
                and isinstance(value['binding_id'], str) and re.fullmatch(r'[0-9a-f]{32}', value['binding_id'])
                and type(value['session_floor']) in (int, float) and 0 < value['session_floor'] < 1e12
                and Path(value['user_data_dir']).resolve() == Path(root).resolve() / '.local/headless-lab/user-data',
                'DAILY_STARTUP_CONFIG_INVALID')
    return value


def pause(root, paused=True):
    with ProcessLock(Path(root) / '.local/daily-startup-config.lock'):
        config = settings(root)
        if config:
            config['paused'] = paused
            write_json(Path(root) / '.local' / CONFIG, config)
            if paused and config.get('mode') == 'headless':
                from .daily_headless_resume import cancel
                cancel(root)


def _registry_value(key, name, *, machine=False):
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE if machine else winreg.HKEY_CURRENT_USER, key) as handle:
            return winreg.QueryValueEx(handle, name)[0]
    except FileNotFoundError:
        return None


def registered_chrome():
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    key = r'Software\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe'
    value = _registry_value(key, '') or _registry_value(key, '', machine=True)
    require(isinstance(value, str), 'DAILY_CHROME_INSTALLATION_MISSING')
    path = Path(value).resolve(strict=True)
    require(path.is_file() and path.name.lower() == 'chrome.exe', 'DAILY_CHROME_INSTALLATION_INVALID')
    return path


def validate_browser(root, config):
    """Only inspect extension registration metadata; never read cookies or credentials."""
    root = Path(root).resolve()
    daily = load_daily_config(root)
    require(config['extension_id'] == daily.extension_id, 'DAILY_STARTUP_EXTENSION_CHANGED')
    if config.get('mode') == 'headless':
        from .headless_chrome import validate_metadata
        validate_metadata(root, config)
        return
    require(Path(config['chrome_exe']).resolve(strict=True) == registered_chrome(),
            'DAILY_CHROME_INSTALLATION_CHANGED')
    base = Path(config['user_data_dir']).resolve(strict=True)
    require(base == (Path(os.environ['LOCALAPPDATA']) / 'Google/Chrome/User Data').resolve(strict=True),
            'DAILY_CHROME_PROFILE_CHANGED')
    name = config['profile']
    require(re.fullmatch(r'Default|Profile [0-9]+', name) is not None, 'DAILY_CHROME_PROFILE_INVALID')
    profile = (base / name).resolve(strict=True)
    require(profile.parent == base and profile.is_dir(), 'DAILY_CHROME_PROFILE_INVALID')
    state = read_json(base / 'Local State', 8 * 1024 * 1024)
    require(name in state.get('profile', {}).get('info_cache', {}), 'DAILY_CHROME_PROFILE_MISSING')
    found = False
    for filename in ('Secure Preferences', 'Preferences'):
        data = read_json(profile / filename, 32 * 1024 * 1024)
        extension = data.get('extensions', {}).get('settings', {}).get(daily.extension_id, {})
        if extension.get('path'):
            require(Path(extension['path']).resolve() == root / 'extension', 'DAILY_CHROME_EXTENSION_PATH_CHANGED')
            found = True
    require(found, 'DAILY_CHROME_EXTENSION_MISSING')
    from .native_setup import HOST
    manifest_path = _registry_value('Software\\Google\\Chrome\\NativeMessagingHosts\\' + HOST, '')
    expected = root / '.local/native-host/Chrome/host.json'
    require(isinstance(manifest_path, str) and Path(manifest_path).resolve() == expected,
            'DAILY_NATIVE_REGISTRATION_CHANGED')
    manifest = read_json(expected)
    require(manifest.get('name') == HOST and manifest.get('type') == 'stdio'
            and manifest.get('allowed_origins') == ['chrome-extension://' + daily.extension_id + '/']
            and Path(manifest.get('path', '')).resolve() == expected.parent / 'run-host.cmd',
            'DAILY_NATIVE_REGISTRATION_CHANGED')


def login_command(root):
    root = Path(root).resolve()
    python = root / '.venv/Scripts/pythonw.exe'
    entry = root / 'scripts/daily-login.py'
    require(python.is_file() and entry.is_file(), 'DAILY_LOGIN_RUNTIME_MISSING')
    return [str(python), '-X', 'utf8', str(entry)]


def install(root, *, profile='Default'):
    root = Path(root).resolve()
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    import winreg
    with ProcessLock(root / '.local/daily-startup-config.lock'):
        daily = load_daily_config(root)
        config = {'v': 1, 'root': str(root), 'enabled': True, 'paused': False,
                  'chrome_exe': str(registered_chrome()),
                  'user_data_dir': str(Path(os.environ['LOCALAPPDATA']) / 'Google/Chrome/User Data'),
                  'profile': profile, 'extension_id': daily.extension_id}
        validate_browser(root, config)
        from .daily_credentials import read_secret
        require(bool(read_secret(root)), 'FEISHU_APP_SECRET_MISSING')
        command = subprocess.list2cmdline(login_command(root))
        require(len(command) <= 260, 'DAILY_LOGIN_COMMAND_TOO_LONG')
        previous = _registry_value(RUN_KEY, RUN_NAME)
        require(previous in (None, command), 'DAILY_LOGIN_ENTRY_CONFLICT')
        existing = settings(root)
        if existing:
            require(all(existing[k] == config[k] for k in ('chrome_exe', 'user_data_dir', 'profile', 'extension_id')),
                    'DAILY_STARTUP_BINDING_CHANGED')
        from .daily_logon_task import invoke, change
        task = invoke(root)
        require(not task['present'] or task.get('owned', task['matches']), 'DAILY_LOGON_TASK_CONFLICT')
        # An interrupted install is disabled, never a partially enabled launcher.
        write_json(root / '.local' / CONFIG, {**config, 'enabled': False})
        change(root, 'Install')
        # Retire only the exact legacy Run command, after task registration verified.
        if previous is not None:
            require(_registry_value(RUN_KEY, RUN_NAME) == command, 'DAILY_LOGIN_ENTRY_CONFLICT')
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.DeleteValue(handle, RUN_NAME)
        write_json(root / '.local' / CONFIG, config)
    return status(root)


def disable(root):
    root = Path(root).resolve()
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    import winreg
    with ProcessLock(root / '.local/daily-startup-config.lock'):
        config = settings(root)
        command = subprocess.list2cmdline(login_command(root))
        previous = _registry_value(RUN_KEY, RUN_NAME)
        require(previous in (None, command), 'DAILY_LOGIN_ENTRY_CONFLICT')
        from .daily_logon_task import invoke, change
        task = invoke(root)
        require(not task['present'] or task.get('owned', task['matches']), 'DAILY_LOGON_TASK_CONFLICT')
        if config:
            write_json(root / '.local' / CONFIG, {**config, 'enabled': False, 'paused': True})
            if config.get('mode') == 'headless':
                from .daily_headless_resume import cancel
                cancel(root)
        if task['present']: change(root, 'Disable')
        if previous is not None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as handle:
                winreg.DeleteValue(handle, RUN_NAME)
    return status(root)


def status(root):
    config = settings(root)
    registered, legacy, task = False, False, {}
    if os.name == 'nt':
        legacy = _registry_value(RUN_KEY, RUN_NAME) == subprocess.list2cmdline(login_command(root))
        from .daily_logon_task import invoke
        task = invoke(root)
        registered = task['present'] and task['matches'] and task['enabled']
    launch = _read_startup_observation(Path(root) / '.local/daily-launcher-state.json')
    wake = read_json(Path(root) / '.local/daily-browser-wake.json')
    return {'configured': config is not None, 'enabled': bool(config and config['enabled']),
            'paused': bool(config and config['paused']), 'login_entry_matches': registered,
            'login_trigger': 'CURRENT_USER_SCHEDULED_LOGON', 'windows_logon_verified': False,
            'legacy_run_present': legacy,
            'scheduled_task': {key:task.get(key) for key in ('present','matches','legacy_matches','enabled','state','last_task_result','last_run_time')},
            'bootstrap': _read_startup_observation(Path(root) / '.local/daily-login-entry.json'),
            'launcher_heartbeat_fresh': type(launch.get('at')) in (int, float) and 0 <= time.time()-launch['at'] < 15,
            'launcher_code': launch.get('code', 'NOT_STARTED'),
            'browser_code': wake.get('code', 'NOT_REQUESTED'),
            'browser_observed_at': wake.get('at'),
            'profile': config['profile'] if config else None}


def log_code(root, code, *, error=None):
    code = code if isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}', code) else 'DAILY_BACKGROUND_OUTPUT_SUPPRESSED'
    path = Path(root) / '.local/daily-startup.log'
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 1024 * 1024:
        os.replace(path, path.with_suffix('.previous.log'))
    record = {'at': time.time(), 'code': code}
    if error is not None:
        # Trace locations are enough to diagnose background failures. Never
        # persist exception messages, source lines, frame locals or SDK data.
        record['exception_type'] = type(error).__name__
        if isinstance(error, sqlite3.Error):
            value = getattr(error, 'sqlite_errorcode', None)
            if type(value) is int:
                record['sqlite_errorcode'] = value
        frames, tb = [], error.__traceback__
        while tb is not None:
            frame = tb.tb_frame.f_code
            frames.append({'file': Path(frame.co_filename).name,
                           'function': frame.co_name, 'line': tb.tb_lineno})
            tb = tb.tb_next
        record['frames'] = frames[-20:]
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps(record) + '\n')


class CodeStream(io.TextIOBase):
    """pythonw has no standard streams. Persist fixed codes, never SDK payloads."""
    def __init__(self, root):
        self.root, self.buffered = root, ''

    def write(self, text):
        self.buffered += str(text)
        while '\n' in self.buffered:
            line, self.buffered = self.buffered.split('\n', 1)
            if line.strip():
                log_code(self.root, 'DAILY_SERVICE_READY' if line.strip() == 'DAILY_SERVICE_READY'
                         else 'DAILY_BACKGROUND_OUTPUT_SUPPRESSED')
        if len(self.buffered) > 8192:
            self.buffered = ''
            log_code(self.root, 'DAILY_BACKGROUND_OUTPUT_SUPPRESSED')
        return len(text)

    def flush(self):
        pass


def spawn(root, extra=()):
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    return subprocess.Popen(login_command(root) + list(extra), cwd=str(Path(root).resolve()),
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                            close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)


def gateway_identity(connection):
    row = connection.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()
    try:
        value = json.loads(row[0]) if row else {}
        return {key: value.get(key) for key in ('run_id', 'process_id', 'launcher_worker_id')} if type(value) is dict else {}
    except (TypeError, ValueError):
        return {}


def known_worker(previous):
    if previous.get('contract') not in (2, 3): return None
    saved = previous.get('observed_worker') or {
        'run_id': previous.get('gateway_run_id'), 'process_id': previous.get('gateway_pid'),
        'launcher_worker_id': previous.get('worker_id')}
    if (type(saved) is dict and set(saved) == {'run_id','process_id','launcher_worker_id'}
            and type(saved['process_id']) is int and saved['process_id'] > 0
            and all(isinstance(saved[key], str) and re.fullmatch(r'[0-9a-f]{32}', saved[key])
                    for key in ('run_id','launcher_worker_id'))):
        return dict(saved)
    return None


def manual_start_record(root):
    """Reset only a stopped launcher; never alter a live owner's recovery state."""
    try:
        with ProcessLock(root / '.local/daily-launcher.lock'):
            previous = read_json(root / '.local/daily-launcher-state.json')
            request = uuid.uuid4().hex
            write_json(root / '.local/daily-launcher-state.json', {
                'at': time.time(), 'code': 'DAILY_MANUAL_START_REQUESTED', 'request_id': request,
                'contract': 3, 'observed_worker': known_worker(previous)})
            return previous, request
    except BridgeError as error:
        if error.code != 'GATEWAY_ALREADY_RUNNING': raise
        return None


def start_background(root):
    from .daily_logon_task import change, invoke
    root = Path(root).resolve()
    # Check ownership, upgrade and permissions before changing the durable pause.
    # There is deliberately no Popen fallback: the scheduler owns this lifetime.
    with ProcessLock(root / '.local/daily-startup-config.lock'):
        config = settings(root)
        require(config is not None, 'DAILY_STARTUP_NOT_CONFIGURED')
        require(config['enabled'], 'DAILY_AUTOSTART_DISABLED')
        task = change(root, 'Upgrade')
        require(task['enabled'], 'DAILY_LOGON_TASK_DISABLED')
        reset = manual_start_record(root)
        write_json(root / '.local' / CONFIG, {**config, 'paused': False})
        try:
            if task.get('state') != 4: change(root, 'Run')
        except Exception:
            write_json(root / '.local' / CONFIG, config)
            if reset:
                try:
                    with ProcessLock(root / '.local/daily-launcher.lock'):
                        if read_json(root / '.local/daily-launcher-state.json').get('request_id') == reset[1]:
                            write_json(root / '.local/daily-launcher-state.json', reset[0])
                except BridgeError as error:
                    if error.code != 'GATEWAY_ALREADY_RUNNING': raise
            raise
    deadline = time.monotonic() + 45
    store = DailyMaintenanceStore(Path(root) / '.local/state.sqlite3')
    while time.monotonic() < deadline:
        with closing(store.connect()) as c:
            health = availability(c)
            identity = gateway_identity(c)
        launch = _read_startup_observation(root / '.local/daily-launcher-state.json')
        entry = _read_startup_observation(root / '.local/daily-login-entry.json')
        scheduled = (launch.get('contract') == 3 and entry.get('mode') == 'scheduled'
                     and type(launch.get('pid')) is int and launch['pid'] == entry.get('pid')
                     and type(launch.get('at')) in (int, float) and 0 <= time.time()-launch['at'] < 8
                     and launch.get('code') == 'DAILY_LISTENER_ONLINE'
                     and type(launch.get('worker_pid')) is int and type(launch.get('gateway_pid')) is int
                     and isinstance(launch.get('worker_id'), str) and isinstance(launch.get('gateway_run_id'), str)
                     and launch['worker_id'] == identity.get('launcher_worker_id')
                     and launch['gateway_run_id'] == identity.get('run_id')
                     and launch['gateway_pid'] == identity.get('process_id'))
        if health['feishu_connected'] and scheduled:
            task = invoke(root)
            if task['matches'] and task['enabled'] and task['state'] == 4:
                return {'ok': True, 'code': 'DAILY_SERVICE_BACKGROUND_READY', 'startup_owner': 'WINDOWS_TASK_SCHEDULER', **health}
        time.sleep(.5)
    return {'ok': False, 'code': 'DAILY_SERVICE_START_PENDING', 'startup': status(root)}


def worker(root, result_path, *, worker_id=None):
    code, retry = 'DAILY_SERVICE_CLOSED', False
    failure = None
    try:
        from .daily_entry import run_daily
        from .daily_credentials import read_secret
        # Cover cold SDK imports as well as the gateway lifetime. A supervisor
        # can exit before the gateway has acquired its own lock/identity.
        with ProcessLock(Path(root) / '.local/daily-worker.lock'):
            final = run_daily(root, read_secret(root), worker_id=worker_id)
        if final and final.get('state') == 'FAILED':
            code = final.get('code', 'DAILY_BACKGROUND_FAILED')
    except BridgeError as error:
        code = error.code
    except Exception as error:
        code = 'DAILY_BACKGROUND_FAILED'
        failure = error
    retry = code in RETRYABLE_WORKER_CODES
    write_json(result_path, {'code': code, 'retry': retry, **({'worker_id': worker_id} if worker_id else {})})
    log_code(root, code, error=failure)
    return code


def supervise(root, *, manual=False, wait=time.sleep, popen=spawn):
    root = Path(root).resolve()
    store = DailyMaintenanceStore(root / '.local/state.sqlite3')
    child, attempt, next_try, worker_id, healthy_since = None, 0, 0, None, None
    identity, owned = {}, False
    observed_worker = None
    supervisor_attempt, supervisor_retry_at = 0, 0
    result = root / '.local/daily-launcher-worker.json'
    database_waiting = False
    def observe():
        nonlocal database_waiting
        try:
            with closing(store.connect()) as c:
                value = availability(c), gateway_identity(c)
        except sqlite3.OperationalError as error:
            number = getattr(error, 'sqlite_errorcode', None)
            if type(number) is not int or number & 255 not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            # Keep the same child and launcher lock. Retrying an observation
            # does not authorize starting a second worker or replaying work.
            if not database_waiting:
                log_code(root, 'DAILY_DATABASE_BUSY_WAITING', error=error)
            database_waiting = True
            return None
        database_waiting = False
        return value
    def record(code):
        pid = getattr(child, 'pid', None)
        write_json(root / '.local/daily-launcher-state.json', {
            'at': time.time(), 'code': code, 'contract': 3, 'pid': os.getpid(),
            'worker_pid': pid if type(pid) is int else None, 'worker_id': worker_id,
            'gateway_pid': identity.get('process_id') if owned else None,
            'gateway_run_id': identity.get('run_id') if owned else None,
            'observed_worker': observed_worker,
            'restart_attempt': attempt, 'supervisor_restart_attempt': supervisor_attempt,
            'supervisor_retry_at': supervisor_retry_at})
    with ProcessLock(root / '.local/daily-launcher.lock'):
        previous = read_json(root / '.local/daily-launcher-state.json')
        observed_worker = known_worker(previous)
        config = settings(root)
        count = previous.get('supervisor_restart_attempt', 0)
        require(type(count) is int and 0 <= count <= MAX_SUPERVISOR_RESTARTS,
                'DAILY_LAUNCHER_STATE_INVALID')
        supervisor_attempt = count
        if config and config['enabled'] and not config['paused'] and previous:
            old_code = previous.get('code')
            if old_code in ACTIVE_LAUNCH_CODES:
                supervisor_attempt = min(MAX_SUPERVISOR_RESTARTS, count + 1)
                if count == MAX_SUPERVISOR_RESTARTS:
                    record('DAILY_SUPERVISOR_RESTART_EXHAUSTED')
                    return 'DAILY_SUPERVISOR_RESTART_EXHAUSTED'
                stamp = previous.get('at')
                require(type(stamp) in (int, float), 'DAILY_LAUNCHER_STATE_INVALID')
                supervisor_retry_at = max(time.time(), stamp + min(300, 30 * 2 ** count))
                log_code(root, 'DAILY_SUPERVISOR_EXIT_RECOVERY')
            elif old_code != 'DAILY_MANUAL_START_REQUESTED':
                # Periodic task activation is only a liveness check. A normal
                # stop, nonretryable error or exhausted budget remains stopped
                # until explicit Background clears this launcher-only record.
                return old_code or 'DAILY_LAUNCHER_STATE_INVALID'
        while True:
            owned = False
            config = settings(root)
            permitted = bool(config and config['enabled'] and not config['paused'])
            if not permitted:
                # Stop is graceful and idle-only. Disabling never kills an active task.
                running_child = child is not None and child.poll() is None
                retained = False
                if running_child or observed_worker:
                    observed = observe()
                    if observed is None:
                        record('DAILY_DATABASE_BUSY_WAITING')
                        wait(2)
                        continue
                    health, identity = observed
                    if running_child and identity.get('launcher_worker_id') == worker_id:
                        observed_worker = known_worker({'contract': 3, 'observed_worker': identity})
                    retained = (observed_worker is not None and identity == observed_worker
                        and health['gateway_state'] in ('STARTING','PREPARED','RUNNING','STOPPING','STALE'))
                    if retained and not running_child and not health['gateway_heartbeat_fresh']:
                        try:
                            with ProcessLock(root / '.local/gateway.lock'): pass
                        except BridgeError as error:
                            if error.code != 'GATEWAY_ALREADY_RUNNING': raise
                        else:
                            retained = False
                if running_child or retained:
                    if retained:
                        try:
                            request_stop(store, expected_run_id=observed_worker['run_id'])
                        except BridgeError:
                            pass
                    code = 'DAILY_STOP_WAITING_FOR_IDLE'
                else:
                    record('DAILY_AUTOSTART_PAUSED')
                    return 'DAILY_AUTOSTART_PAUSED'
            else:
                if time.time() < supervisor_retry_at:
                    record('DAILY_SUPERVISOR_RECONNECT_WAIT')
                    wait(2)
                    continue
                observed = observe()
                if observed is None:
                    record('DAILY_DATABASE_BUSY_WAITING')
                    wait(2)
                    continue
                health, identity = observed
                if child is not None and child.poll() is not None:
                    try:
                        outcome = read_json(result)
                    except BridgeError:
                        outcome = {}
                    known = (outcome.get('worker_id') == worker_id and isinstance(outcome.get('code'), str)
                             and re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}', outcome['code']))
                    code = outcome['code'] if known else 'DAILY_LAUNCHER_WORKER_EXITED'
                    unexpected = not known or code == 'DAILY_SERVICE_CLOSED' and child.poll() != 0
                    if not unexpected and code not in RETRYABLE_WORKER_CODES:
                        record(code)
                        return code
                    log_code(root, 'DAILY_LAUNCHER_WORKER_EXITED' if unexpected else code)
                    child = None
                    healthy_since = None
                    attempt += 1
                    if attempt > MAX_WORKER_RESTARTS:
                        record('DAILY_WORKER_RESTART_EXHAUSTED')
                        return 'DAILY_WORKER_RESTART_EXHAUSTED'
                    next_try = time.monotonic() + min(300, 15 * 2 ** min(attempt, 5))
                if health['gateway_heartbeat_fresh'] and health['gateway_state'] in ('STARTING', 'PREPARED', 'RUNNING', 'STOPPING'):
                    owned = (child is not None and child.poll() is None
                             and identity.get('launcher_worker_id') == worker_id
                             and type(identity.get('process_id')) is int)
                    if owned: observed_worker = dict(identity)
                    code = ('DAILY_LISTENER_ONLINE' if health['feishu_connected'] else 'DAILY_LISTENER_CONNECTING') if owned else 'DAILY_GATEWAY_OWNED_WAITING'
                    if health['feishu_connected'] and owned:
                        if healthy_since is None: healthy_since = time.monotonic()
                        if time.monotonic() - healthy_since >= 60:
                            attempt = 0
                            supervisor_attempt = 0
                    else:
                        healthy_since = None
                elif child is None and time.monotonic() >= next_try:
                    try:
                        with ProcessLock(root / '.local/daily-worker.lock'):
                            pass
                    except BridgeError as error:
                        if error.code != 'GATEWAY_ALREADY_RUNNING': raise
                        record('DAILY_WORKER_OWNED_WAITING')
                        wait(2)
                        continue
                    # This launcher cannot erase another live gateway's state.
                    try:
                        with ProcessLock(root / '.local/gateway.lock'):
                            pass
                    except BridgeError:
                        code = 'DAILY_GATEWAY_OWNED_WAITING'
                    else:
                        write_json(result, {})
                        worker_id = uuid.uuid4().hex
                        child = popen(root, ('--worker', worker_id))
                        code = 'DAILY_LISTENER_STARTING'
                else:
                    code = 'DAILY_LISTENER_STARTING' if child else 'DAILY_LISTENER_RECONNECT_WAIT'
            record(code)
            wait(2)


def login_main(root, argv=None):
    argv = sys.argv[1:] if argv is None else argv
    identified_worker = len(argv) == 2 and argv[0] == '--worker' and re.fullmatch(r'[0-9a-f]{32}', argv[1])
    require(argv in ([], ['--manual'], ['--worker'], ['--scheduled']) or identified_worker, 'DAILY_LOGIN_ARGUMENTS_INVALID')
    sys.stdin = open(os.devnull, 'r')
    sys.stdout = sys.stderr = CodeStream(root)
    try:
        if argv == ['--manual']:
            return 0 if start_background(root)['ok'] else 2
        if argv == ['--worker'] or identified_worker:
            final = worker(root, Path(root) / '.local/daily-launcher-worker.json', worker_id=argv[1] if identified_worker else None)
        else:
            # Deliberate terminal results are recorded, not scheduler crashes.
            supervise(root)
            return 0
    except BridgeError as error:
        log_code(root, error.code)
        return 0 if error.code == 'GATEWAY_ALREADY_RUNNING' else 2
    except Exception as error:
        log_code(root, 'DAILY_LOGIN_FAILED', error=error)
        return 2
    return 0 if final in ('DAILY_SERVICE_CLOSED', 'DAILY_AUTOSTART_PAUSED') else 2
