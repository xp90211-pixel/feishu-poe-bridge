"""Local configuration validation. Diagnostics return presence, never values."""
from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re

from .domain import BridgeError

IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
SDK_VERSION = "1.7.3"


def valid_identifier(value):
    return isinstance(value, str) and IDENTIFIER.fullmatch(value) is not None


def load_access(path: Path, app_id: str) -> list[dict]:
    try:
        with path.open('rb') as stream:
            raw = stream.read(65537)
        if len(raw) > 65536:
            raise BridgeError('ACCESS_FILE_TOO_LARGE')
        entries = json.loads(raw.decode('utf-8-sig'))
    except FileNotFoundError:
        raise BridgeError('ACCESS_FILE_MISSING') from None
    except (OSError, ValueError, UnicodeError):
        raise BridgeError('ACCESS_FILE_INVALID') from None
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise BridgeError('ACCESS_LIST_INVALID')
    seen, tenants = set(), set()
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {'app_id', 'tenant_key', 'user_id'}
                or not all(valid_identifier(value) for value in entry.values())):
            raise BridgeError('ACCESS_ENTRY_INVALID')
        if entry['app_id'] != app_id:
            raise BridgeError('ACCESS_APP_MISMATCH')
        key = (entry['app_id'], entry['tenant_key'], entry['user_id'])
        if key in seen:
            raise BridgeError('ACCESS_ENTRY_DUPLICATE')
        seen.add(key)
        tenants.add(entry['tenant_key'])
    if len(tenants) != 1:
        raise BridgeError('MULTIPLE_TENANTS_DISABLED')
    return entries


@dataclass(frozen=True)
class FeishuConfig:
    app_id: str = field(repr=False)
    app_secret: str = field(repr=False)
    tenant_key: str = field(repr=False)
    allowed: list[dict] = field(repr=False)


def load_config(root: Path, environ=None) -> FeishuConfig:
    env = os.environ if environ is None else environ
    app_id, secret = env.get('FEISHU_APP_ID', ''), env.get('FEISHU_APP_SECRET', '')
    if not valid_identifier(app_id):
        raise BridgeError('FEISHU_APP_ID_MISSING_OR_INVALID')
    if not isinstance(secret, str) or not secret.strip():
        raise BridgeError('FEISHU_APP_SECRET_MISSING')
    allowed = load_access(root / '.local' / 'access.json', app_id)
    return FeishuConfig(app_id, secret, allowed[0]['tenant_key'], allowed)


def configuration_report(root: Path, environ=None) -> dict:
    env = os.environ if environ is None else environ
    present = {key: bool(env.get(key, '').strip()) for key in ('FEISHU_APP_ID', 'FEISHU_APP_SECRET')}
    report = {'environment_present': present, 'access_file_present': (root / '.local/access.json').is_file()}
    try:
        config = load_config(root, env)
    except BridgeError as exc:
        report.update(valid=False, code=exc.code)
    else:
        report.update(valid=True, code='READY_FOR_LOCAL_MOCK_TEST', allowed_users=len(config.allowed), tenants=1)
    return report
