"""Record one fixed idle-refresh inspection and activate only its confirmed receipt."""
import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import sqlite3
import time
import uuid

from .attachment_refresh import RefreshTransactions, ACTION, PAGE_CODE
from .attachment_refresh_review import inspect
from .attachment_repository import require
from .domain import BridgeError
from .extension_debug import ControlLease, source_hashes, save_json, wait_for_heartbeat
from .extension_dev import DevStore
from .lock import ProcessLock
from . import attachment_refresh_records as records


def validate_full_report(value, sources):
    """Share the unchanged four-step predicate with read-only evidence readers."""
    require(type(value) is dict and value.get('ok') is True and value.get('checks_passed') is True and value.get('full_regression') is True and
            value.get('code') == 'DEBUG_CHECKS_PASSED' and value.get('source_sha256') == sources and
            type(value.get('steps')) is list and all(type(s) is dict for s in value['steps']) and
            [s.get('name') for s in value['steps']] == ['bundles','python','javascript','demo'] and
            all(s.get('state') == 'PASSED' and type(s.get('exit_code')) is int and s['exit_code'] == 0 for s in value['steps']),
            'ATTACHMENT_REFRESH_FULL_CHECK_REQUIRED')


def check_full_report(root, path, sources):
    root = Path(root).resolve()
    path = Path(path).resolve()
    require(path.is_relative_to(root / '.local/extension-debug-runs') and path.name == 'report.json',
            'ATTACHMENT_REFRESH_FULL_CHECK_REQUIRED')
    value = json.loads(path.read_text(encoding='utf-8'))
    validate_full_report(value, sources)
    return str(path)


def locked(root, action):
    with ExitStack() as stack:
        gateway = stack.enter_context(ProcessLock(root / '.local/gateway.lock'))
        executor = stack.enter_context(ProcessLock(root / '.local/browser-executor.lock'))
        return action(RefreshTransactions(root, gateway, executor))


def run_cycle(root, *, task_id, instance_id, review_sha256, check_report, wait=80,
              pause=time.sleep, monotonic=time.monotonic):
    root = Path(root).resolve()
    require(records.matches(records.HEX32, task_id) and records.matches(records.UUID, instance_id) and
            records.matches(records.HEX64, review_sha256) and type(wait) is int and 1 <= wait <= 80,
            'ATTACHMENT_REFRESH_REQUEST_INVALID')
    sources = source_hashes(root)
    verified_check = check_full_report(root, check_report, sources)
    run_dir = root / '.local/extension-debug-runs' / str(uuid.uuid4())
    run_dir.mkdir(parents=True)
    path = run_dir / 'report.json'
    report = dict(ok=False, code='ATTACHMENT_REFRESH_RUNNING', mode='idle-attachment-refresh', source_sha256=sources,
                  full_check_report=verified_check, task_id=task_id, instance_id=instance_id, review_sha256=review_sha256,
                  started_at=time.time(), native_commands=[], binding_active=False, automatic_retry=False,
                  poe_send_enabled=False, file_selection_enabled=False, quota_changed=False,
                  business_e2e_verified=False, report_path=str(path))
    lease = None
    save = lambda: save_json(path, report)
    unchanged = lambda: require(source_hashes(root) == sources, 'DEBUG_SOURCE_CHANGED')
    save()
    try:
        with ProcessLock(root / '.local/extension-dev/debug-cycle.lock'):
            unchanged()
            view = inspect(root, task_id)
            require(view['ok'] and view['review_sha256'] == review_sha256, 'ATTACHMENT_REFRESH_LOCAL_STATE_CHANGED')
            report['local_review'] = view
            store = DevStore(root)
            lease = ControlLease(store, instance_id)
            lease.acquire()
            save()
            report['handshake'] = wait_for_heartbeat(lease, wait, pause, monotonic)
            unchanged()
            report['intent'] = locked(root, lambda tx: tx.prepare(task_id, instance_id, review_sha256))
            save()
            params = report['intent']['params']
            item = {'action': ACTION, 'params': params, 'state': 'INTENT_RECORDED'}
            report['native_commands'].append(item)
            save()
            unchanged()
            item['command_id'] = store.enqueue(instance_id, ACTION, params, ttl=wait)
            save()
            until = monotonic() + wait
            while True:
                item.update(store.result(item['command_id']))
                save()
                unchanged()
                if item['state'] in ('DONE', 'UNKNOWN', 'EXPIRED_NOT_DISPATCHED') or monotonic() >= until:
                    break
                lease.check()
                pause(.25)
            require(item['state'] == 'DONE' and item['result'] == {'ok': True, 'code': PAGE_CODE},
                    'ATTACHMENT_REFRESH_COMMAND_UNCONFIRMED')
            lease.check()
            unchanged()
            report['activation'] = locked(root, lambda tx: tx.activate(task_id, params['refresh_id'], item['command_id']))
            report['binding_active'] = True
            unchanged()
            report.update(ok=True, code='ATTACHMENT_REFRESH_BINDING_ACTIVE')
    except BridgeError as exc:
        report['code'] = exc.code
    except KeyboardInterrupt:
        report['code'] = 'DEBUG_INTERRUPTED'
    except (OSError, TypeError, ValueError, KeyError, sqlite3.Error):
        report['code'] = 'ATTACHMENT_REFRESH_LOCAL_ERROR'
    finally:
        if lease is not None and lease.expires is not None:
            try:
                report['session_closed'] = lease.release([item['command_id'] for item in report['native_commands'] if 'command_id' in item])
                if not report['session_closed']:
                    report.update(ok=False, code='DEBUG_SESSION_CHANGED')
            except (BridgeError, OSError, sqlite3.Error):
                report.update(ok=False, code='DEBUG_SESSION_CLEANUP_FAILED')
        report['finished_at'] = time.time()
        save()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='One recorded single TXT/PDF refresh binding, without sending or uploading.')
    parser.add_argument('--task-id', required=True)
    parser.add_argument('--instance-id', required=True)
    parser.add_argument('--review-sha256', required=True)
    parser.add_argument('--check-report', type=Path, required=True)
    parser.add_argument('--wait', type=int, default=80)
    args = parser.parse_args(argv)
    try:
        report = run_cycle(Path(__file__).resolve().parents[1], **vars(args))
        print(json.dumps({k: report[k] for k in ('ok','code','report_path','binding_active','poe_send_enabled',
                                                'file_selection_enabled','business_e2e_verified','automatic_retry')}))
        return 0 if report['ok'] else 1
    except (BridgeError, OSError, ValueError, TypeError, KeyError) as exc:
        print(json.dumps({'ok':False, 'code':exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_REFRESH_LOCAL_ERROR',
                          'poe_send_enabled':False, 'automatic_retry':False}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
