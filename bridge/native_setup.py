"""Prepare inspectable Native Messaging files; registry writes stay in PowerShell."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from .domain import BridgeError

HOST = 'com.feishu_poe.bridge'
# ASCII source avoids cmd.exe decoding a Chinese project path as another code page.
# %~dp0 is supplied by cmd.exe at runtime; delayed expansion is disabled first.
LAUNCHER = ('@echo off\r\nsetlocal DisableDelayedExpansion\r\nset PYTHONUTF8=1\r\n'
            'cd /d "%~dp0..\\..\\.."\r\nif errorlevel 1 exit /b 10\r\n'
            '".venv\\Scripts\\python.exe" -u -m bridge.native_host %*\r\n'
            'exit /b %errorlevel%\r\n')


def describe(root: Path, extension_id: str, browser: str) -> dict:
    if not re.fullmatch('[a-p]{32}', extension_id) or browser not in ('Chrome', 'Edge'):
        raise BridgeError('INVALID_NATIVE_REGISTRATION')
    root = root.resolve()
    directory = (root / '.local/native-host' / browser).resolve()
    if not directory.is_relative_to(root):
        raise BridgeError('NATIVE_PATH_OUTSIDE_PROJECT')
    vendor = 'Google\\Chrome' if browser == 'Chrome' else 'Microsoft\\Edge'
    return {'registry_key': 'HKCU:\\Software\\' + vendor + '\\NativeMessagingHosts\\' + HOST,
            'manifest_path': str(directory / 'host.json'),
            'manifest': {'name': HOST, 'description': 'Read-only local bridge diagnostic host',
                         'path': str(directory / 'run-host.cmd'), 'type': 'stdio',
                         'allowed_origins': ['chrome-extension://' + extension_id + '/']}}


def prepare(root: Path, extension_id: str, browser: str) -> dict:
    result = describe(root, extension_id, browser)
    if not (root / '.venv/Scripts/python.exe').is_file():
        raise BridgeError('PROJECT_PYTHON_MISSING')
    files = {Path(result['manifest_path']): json.dumps(result['manifest'], ensure_ascii=False, indent=2).encode('utf-8'),
             Path(result['manifest']['path']): LAUNCHER.encode('ascii')}
    for path, data in files.items():
        if path.exists() and path.read_bytes() != data:
            raise BridgeError('NATIVE_FILES_CONFLICT')
    for path, data in files.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return result


def main():
    parser = argparse.ArgumentParser(description='Prepare local diagnostic host; never changes the registry')
    parser.add_argument('--extension-id', required=True)
    parser.add_argument('--browser', choices=['Chrome', 'Edge'], default='Chrome')
    parser.add_argument('--describe', action='store_true')
    args = parser.parse_args()
    root = Path(__file__).resolve().parent.parent
    function = describe if args.describe else prepare
    print(json.dumps(function(root, args.extension_id, args.browser), ensure_ascii=True))


if __name__ == '__main__':
    try:
        main()
    except BridgeError as exc:
        print(exc.code, file=sys.stderr)
        raise SystemExit(2)
