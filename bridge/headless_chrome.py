"""Pinned Chrome metadata/process checks; never reads cookies or modifies prefs."""
import ctypes
import json
import os
from pathlib import Path
import subprocess

from .daily_store import require

HOST = 'com.feishu_poe.daily_headless'
VERSION = '1.0.26'


def split_commandline(text):
    from ctypes import wintypes
    shell = ctypes.WinDLL('shell32', use_last_error=True)
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    shell.CommandLineToArgvW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(ctypes.c_int)]
    shell.CommandLineToArgvW.restype = ctypes.POINTER(wintypes.LPWSTR)
    kernel.LocalFree.argtypes = [ctypes.c_void_p]
    count = ctypes.c_int()
    args = shell.CommandLineToArgvW(text, ctypes.byref(count))
    require(bool(args), 'DAILY_PROFILE_COMMAND_UNCONFIRMED')
    try:
        return [args[i] for i in range(count.value)]
    finally:
        kernel.LocalFree(args)


def inventory():
    require(os.name == 'nt', 'DAILY_STARTUP_WINDOWS_REQUIRED')
    powershell = Path(os.environ['SystemRoot']) / 'System32/WindowsPowerShell/v1.0/powershell.exe'
    code = ('[Console]::OutputEncoding=[System.Text.UTF8Encoding]::new($false); '
            '@(Get-CimInstance Win32_Process | Select-Object ProcessId,ParentProcessId,Name,'
            '@{Name="CommandLine";Expression={if ($_.Name -eq "chrome.exe") {$_.CommandLine} else {$null}}}) '
            '| ConvertTo-Json -Compress')
    result = subprocess.run([str(powershell), '-NoProfile', '-NonInteractive', '-Command', code],
                            capture_output=True, encoding='utf-8', errors='strict', timeout=15,
                            creationflags=subprocess.CREATE_NO_WINDOW, shell=False)
    require(result.returncode == 0, 'DAILY_PROFILE_PROCESS_CHECK_FAILED')
    rows = json.loads(result.stdout or '[]')
    require(type(rows) is list, 'DAILY_PROFILE_PROCESS_CHECK_FAILED')
    return {row['ProcessId']: row for row in rows}


def owned_processes(config, rows=None, *, prior_pid=None):
    rows = inventory() if rows is None else rows
    owned = {prior_pid} if type(prior_pid) is int and prior_pid > 0 else set()
    for pid, row in rows.items():
        if row.get('Name', '').lower() != 'chrome.exe':
            continue
        raw = row.get('CommandLine')
        require(isinstance(raw, str) and raw, 'DAILY_PROFILE_COMMAND_UNCONFIRMED')
        args = split_commandline(raw)
        dirs = [arg.split('=', 1)[1] for arg in args if arg.startswith('--user-data-dir=')]
        for index, arg in enumerate(args[:-1]):
            if arg == '--user-data-dir':
                dirs.append(args[index + 1])
        if any(Path(item).resolve() == Path(config['user_data_dir']).resolve() for item in dirs):
            owned.add(pid)
    # Native hosts/consoles count as owned descendants too. A root browser's
    # exit alone must not authorize another instance while its children live.
    for _ in range(16):
        more = {pid for pid, row in rows.items() if row['ParentProcessId'] in owned}
        if more <= owned:
            break
        owned |= more
    return owned.intersection(rows)


def process_birth(pid):
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    handle = kernel.OpenProcess(0x1000, False, pid)
    require(bool(handle), 'DAILY_HEADLESS_PROCESS_UNCONFIRMED')
    try:
        created, ended, system, user = (wintypes.FILETIME() for _ in range(4))
        require(kernel.GetProcessTimes(handle, ctypes.byref(created), ctypes.byref(ended),
                                       ctypes.byref(system), ctypes.byref(user)), 'DAILY_HEADLESS_PROCESS_UNCONFIRMED')
        return str((created.dwHighDateTime << 32) | created.dwLowDateTime)
    finally:
        kernel.CloseHandle(handle)


def validate_metadata(root, config, *, normal=True, version=VERSION):
    from .daily_startup import read_json, registered_chrome, _registry_value
    root = Path(root).resolve()
    base, extension = root / '.local/headless-lab/user-data', root / '.local/headless-lab/extension'
    require(Path(config['user_data_dir']).resolve() == base and config['profile'] == 'Default',
            'DAILY_HEADLESS_PROFILE_CHANGED')
    require(Path(config['chrome_exe']).resolve(strict=True) == registered_chrome(), 'DAILY_CHROME_INSTALLATION_CHANGED')
    prefs = read_json(base / 'Default/Secure Preferences', 32 * 1024 * 1024)
    item = prefs.get('extensions', {}).get('settings', {}).get(config['extension_id'], {})
    require(isinstance(item.get('path'), str) and Path(item['path']).resolve() == extension
            and type(item.get('location')) is int and item['location'] == 4,
            'DAILY_HEADLESS_EXTENSION_CHANGED')
    require('state' not in item or type(item['state']) is int and item['state'] == 1,
            'DAILY_HEADLESS_EXTENSION_DISABLED')
    require('disable_reasons' not in item or type(item['disable_reasons']) is list and not item['disable_reasons'],
            'DAILY_HEADLESS_EXTENSION_DISABLED')
    manifest = read_json(extension / 'manifest.json')
    require(manifest.get('version') == version
            and manifest.get('background') == {'service_worker': 'daily-headless-worker.mjs', 'type': 'module'}
            and item.get('service_worker_registration_info', {}).get('version') == version,
            'DAILY_HEADLESS_RELOAD_REQUIRED')
    permissions = item.get('active_permissions', {}).get('explicit_host', [])
    require('https://poe.com/*' in permissions, 'DAILY_POE_PERMISSION_REQUIRED')
    if normal:
        details = read_json(base / 'Default/Preferences', 32 * 1024 * 1024).get('profile', {})
        require(details.get('exit_type') == 'Normal' and details.get('exited_cleanly', True) is True,
                'DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
    target = root / '.local/daily-headless-native/host.json'
    value = _registry_value('Software\\Google\\Chrome\\NativeMessagingHosts\\' + HOST, '')
    require(isinstance(value, str) and Path(value).resolve() == target, 'DAILY_HEADLESS_NATIVE_CHANGED')
    native = read_json(target)
    require(native.get('name') == HOST and native.get('type') == 'stdio'
            and native.get('allowed_origins') == ['chrome-extension://' + config['extension_id'] + '/']
            and Path(native.get('path', '')).resolve() == target.parent / 'run-host.cmd',
            'DAILY_HEADLESS_NATIVE_CHANGED')


def verify_native_browser(config, launch, *, rows=None, pid=None, birth=process_birth):
    require(config.get('mode') == 'headless' and config['enabled'] and not config['paused'],
            'DAILY_HEADLESS_DISABLED')
    require(launch.get('binding_id') == config['binding_id'] and launch.get('mode') == 'headless'
            and launch.get('state') == 'STARTED' and isinstance(launch.get('launch_id'), str),
            'DAILY_HEADLESS_LAUNCH_UNCONFIRMED')
    rows = inventory() if rows is None else rows
    pid = os.getpid() if pid is None else pid
    for _ in range(8):
        require(pid in rows, 'DAILY_HEADLESS_ANCESTOR_UNKNOWN')
        row = rows[pid]
        if row.get('Name', '').lower() == 'chrome.exe':
            break
        pid = row['ParentProcessId']
    else:
        require(False, 'DAILY_HEADLESS_ANCESTOR_UNKNOWN')
    require(pid == launch.get('pid'), 'DAILY_HEADLESS_INSTANCE_CHANGED')
    require(launch.get('process_birth') == birth(pid), 'DAILY_HEADLESS_INSTANCE_CHANGED')
    raw = row.get('CommandLine')
    require(isinstance(raw, str) and raw, 'DAILY_PROFILE_COMMAND_UNCONFIRMED')
    args = split_commandline(raw)
    require(Path(args[0]).resolve() == Path(config['chrome_exe']).resolve()
            and '--headless' in args and '--profile-directory=Default' in args
            and not any(arg.startswith('--type=') for arg in args), 'DAILY_HEADLESS_MODE_CHANGED')
    dirs = [arg.split('=', 1)[1] for arg in args if arg.startswith('--user-data-dir=')]
    require(len(dirs) == 1 and Path(dirs[0]).resolve() == Path(config['user_data_dir']).resolve(),
            'DAILY_HEADLESS_PROFILE_CHANGED')
    return {'browser_pid': pid, 'launch_id': launch['launch_id']}


def launch_chrome(config, mode):
    require(mode in ('headless', 'manual'), 'DAILY_HEADLESS_MODE_INVALID')
    require(not owned_processes(config), 'DAILY_HEADLESS_PROFILE_BUSY')
    args = [config['chrome_exe'], '--user-data-dir=' + config['user_data_dir'], '--profile-directory=Default',
            '--no-first-run', '--no-default-browser-check']
    args += ['--headless', 'about:blank'] if mode == 'headless' else ['--new-window', 'https://poe.com/GPT-5.4-Nano']
    return subprocess.Popen(args, shell=False, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW)
