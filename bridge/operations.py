"""Read-only, content-free diagnostics and explicit local reconciliation."""
from __future__ import annotations

from importlib.metadata import PackageNotFoundError, version
import json
from pathlib import Path
import sqlite3
import sys

from .config import configuration_report, SDK_VERSION
from .domain import BridgeError
from .lock import ProcessLock
from .store import Store
from .diagnostics import database_diagnostics, runtime_diagnostics
from .extension_diagnostics import extension_control_report
from .project_diagnostics import project_report


def database_report(path: Path) -> dict:
    return database_diagnostics(path)


def doctor(root: Path, environ=None, *, resource_query=None) -> dict:
    try:
        installed = version('lark-oapi')
    except PackageNotFoundError:
        installed = None
    state=database_report(root / '.local/state.sqlite3')
    observation=runtime_diagnostics(root,state,resource_query=resource_query)
    extension=extension_control_report(root)
    return {'python': sys.version.split()[0], 'feishu_sdk': installed,
            'sdk_matches_lock': installed == SDK_VERSION,
            'configuration': configuration_report(root, environ),
            'state':state,'observation':observation,'extension_control':extension,
            'project':project_report(root,state,observation,extension),
            'poe_executor':state.get('gateway',{}).get('executor'),
            'native_host':observation['resources']['native_executor']['state'],
            'live_feishu_verified':None,'live_poe_verified':None}


def review_list(root: Path) -> dict:
    path = root / '.local/state.sqlite3'
    if not path.is_file():
        return {'tasks': [], 'deliveries': []}
    c = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
    c.row_factory = sqlite3.Row
    try:
        return {'tasks': [dict(r) for r in c.execute("SELECT id,state,created FROM tasks WHERE state IN ('RUNNING','NEEDS_REVIEW') ORDER BY created LIMIT 100")],
                'deliveries': [dict(r) for r in c.execute("SELECT id,state,created FROM outbox WHERE state IN ('SENDING','DELIVERY_UNKNOWN') ORDER BY created LIMIT 100")]}
    except sqlite3.Error:
        raise BridgeError('STATE_DIAGNOSTIC_FAILED') from None
    finally:
        c.close()


def reconcile(root: Path, kind=None, object_id=None, decision=None) -> dict:
    if not (root / '.local/state.sqlite3').is_file():
        raise BridgeError('STATE_FILE_MISSING')
    with ProcessLock(root / '.local/gateway.lock'):
        store = Store(root / '.local/state.sqlite3')
        if kind is None:
            store.recover_execution()
            store.recover_delivery()
            return {'ok': True, 'action': 'orphaned-work-held-for-review', 'resubmitted': False}
        return store.resolve_review(kind, object_id, decision)
