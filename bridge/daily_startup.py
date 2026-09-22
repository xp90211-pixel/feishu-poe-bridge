"""Current-user login launcher. No business messages or browser automation here."""
from contextlib import closing
import ctypes
import io
import json
import os
from pathlib import Path
import re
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
        require(not task['present'] or task['matches'], 'DAILY_LOGON_TASK_CONFLICT')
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
        require(not task['present'] or task['matches'], 'DAILY_LOGON_TASK_CONFLICT')
        if config:
            write_json(root / '.local' / CONFIG, {**config, 'enabled': False, 'paused': True})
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
    launch = read_json(Path(root) / '.local/daily-launcher-state.json')
    wake = read_json(Path(root) / '.local/daily-browser-wake.json')
    return {'configured': config is not None, 'enabled': bool(config and config['enabled']),
            'paused': bool(config and config['paused']), 'login_entry_matches': registered,
            'login_trigger': 'CURRENT_USER_SCHEDULED_LOGON', 'windows_logon_verified': False,
            'legacy_run_present': legacy,
            'scheduled_task': {key:task.get(key) for key in ('present','matches','enabled','state','last_task_result','last_run_time')},
            'bootstrap': read_json(Path(root) / '.local/daily-login-entry.json'),
            'launcher_heartbeat_fresh': type(launch.get('at')) in (int, float) and 0 <= time.time()-launch['at'] < 15,
            'launcher_code': launch.get('code', 'NOT_STARTED'),
            'browser_code': wake.get('code', 'NOT_REQUESTED'),
            'browser_observed_at': wake.get('at'),
            'profile': config['profile'] if config else None}


def log_code(root, code):
    code = code if isinstance(code, str) and re.fullmatch(r'[A-Z][A-Z0-9_]{0,95}', code) else 'DAILY_BACKGROUND_OUTPUT_SUPPRESSED'
    path = Path(root) / '.local/daily-startup.log'
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.stat().st_size > 1024 * 1024:
        os.replace(path, path.with_suffix('.previous.log'))
    with path.open('a', encoding='utf-8') as stream:
        stream.write(json.dumps({'at': time.time(), 'code': code}) + '\n')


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


def start_background(root):
    pause(root, False)
    # The child acquires a durable OS lock before it can start an SDK session.
    spawn(root, ('--manual',))
    deadline = time.monotonic() + 45
    store = DailyMaintenanceStore(Path(root) / '.local/state.sqlite3')
    while time.monotonic() < deadline:
        with closing(store.connect()) as c:
            health = availability(c)
        if health['feishu_connected']:
            return {'ok': True, 'code': 'DAILY_SERVICE_BACKGROUND_READY', **health}
        time.sleep(.5)
    return {'ok': False, 'code': 'DAILY_SERVICE_START_PENDING', 'startup': status(root)}


def worker(root, result_path):
    code, retry = 'DAILY_SERVICE_CLOSED', False
    try:
        from .daily_entry import run_daily
        from .daily_credentials import read_secret
        final = run_daily(root, read_secret(root))
        if final and final.get('state') == 'FAILED':
            code = final.get('code', 'DAILY_BACKGROUND_FAILED')
    except BridgeError as error:
        code = error.code
        retry = code == 'ATTACHMENT_SDK_START_FAILED'
    except Exception:
        code = 'DAILY_BACKGROUND_FAILED'
    write_json(result_path, {'code': code, 'retry': retry})
    log_code(root, code)
    return code


def supervise(root, *, manual=False, wait=time.sleep, popen=spawn):
    root = Path(root).resolve()
    store = DailyMaintenanceStore(root / '.local/state.sqlite3')
    child, attempt, next_try = None, 0, 0
    result = root / '.local/daily-launcher-worker.json'
    with ProcessLock(root / '.local/daily-launcher.lock'):
        while True:
            config = settings(root)
            permitted = (manual or bool(config and config['enabled'])) and not (config and config['paused'])
            if not permitted:
                # Stop is graceful and idle-only. Disabling never kills an active task.
                if child and child.poll() is None:
                    try:
                        request_stop(store)
                    except BridgeError:
                        pass
                    code = 'DAILY_STOP_WAITING_FOR_IDLE'
                else:
                    write_json(root / '.local/daily-launcher-state.json', {'at': time.time(), 'code': 'DAILY_AUTOSTART_PAUSED'})
                    return 'DAILY_AUTOSTART_PAUSED'
            else:
                with closing(store.connect()) as c:
                    health = availability(c)
                if child is not None and child.poll() is not None:
                    outcome = read_json(result)
                    if outcome.get('retry') is not True:
                        write_json(root / '.local/daily-launcher-state.json', {'at': time.time(), 'code': outcome.get('code', 'DAILY_LAUNCHER_WORKER_UNKNOWN')})
                        return outcome.get('code', 'DAILY_LAUNCHER_WORKER_UNKNOWN')
                    child = None
                    attempt += 1
                    next_try = time.monotonic() + min(300, 15 * 2 ** min(attempt, 5))
                if health['gateway_heartbeat_fresh'] and health['gateway_state'] in ('STARTING', 'PREPARED', 'RUNNING', 'STOPPING'):
                    code = 'DAILY_LISTENER_ONLINE' if health['feishu_connected'] else 'DAILY_LISTENER_CONNECTING'
                elif child is None and time.monotonic() >= next_try:
                    # This launcher cannot erase another live gateway's state.
                    try:
                        with ProcessLock(root / '.local/gateway.lock'):
                            pass
                    except BridgeError:
                        code = 'DAILY_GATEWAY_OWNED_WAITING'
                    else:
                        write_json(result, {})
                        child = popen(root, ('--worker',))
                        code = 'DAILY_LISTENER_STARTING'
                else:
                    code = 'DAILY_LISTENER_STARTING' if child else 'DAILY_LISTENER_RECONNECT_WAIT'
            write_json(root / '.local/daily-launcher-state.json', {'at': time.time(), 'code': code})
            wait(2)


def login_main(root, argv=None):
    argv = sys.argv[1:] if argv is None else argv
    require(argv in ([], ['--manual'], ['--worker'], ['--scheduled']), 'DAILY_LOGIN_ARGUMENTS_INVALID')
    sys.stdin = open(os.devnull, 'r')
    sys.stdout = sys.stderr = CodeStream(root)
    try:
        if argv == ['--worker']:
            final = worker(root, Path(root) / '.local/daily-launcher-worker.json')
        else:
            final = supervise(root, manual=argv == ['--manual'])
    except BridgeError as error:
        log_code(root, error.code)
        return 2
    except Exception:
        log_code(root, 'DAILY_LOGIN_FAILED')
        return 2
    return 0 if final in ('DAILY_SERVICE_CLOSED', 'DAILY_AUTOSTART_PAUSED') else 2
