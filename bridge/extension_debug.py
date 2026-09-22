"""Repeatable local checks and the existing, opt-in Native reload workflow."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
import time
import uuid

from .domain import BridgeError
from .debug_preflight import WORKLOADS, automation_capability, automation_preflight, require_automatic_start
from .extension_dev import ATTACHMENT_ACTIONS, DevStore, UUID, VERSION, matches, require, validate_params
from .lock import ProcessLock

ATTACHMENT_MODES = {action.removesuffix('-attachment'): action for action in ATTACHMENT_ACTIONS}
# A progressing full Python suite exhausted 60 minutes at 2224/2286 tests.
# Keep a fixed local-test budget; business and Native deadlines are separate.
FULL_PYTHON_TIMEOUT_SECONDS = 5400


def save_json(path, value):
    temporary = path.with_suffix('.tmp')
    with temporary.open('w', encoding='utf-8', newline='\n') as output:
        json.dump(value, output, ensure_ascii=False, indent=2)
        output.flush()
        os.fsync(output.fileno())
    temporary.replace(path)


def source_hashes(root):
    paths = [root / name for name in ('package.json', 'package-lock.json', 'pyproject.toml')]
    for directory in ('bridge', 'extension', 'scripts', 'tests', 'config'):
        paths.extend(path for path in (root / directory).rglob('*')
                     if path.is_file() and path.suffix in ('.py', '.js', '.mjs', '.json', '.html', '.css', '.ps1'))
    return {path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in sorted(paths) if path.is_file()}


def check_commands(root, full=False):
    node = shutil.which('node')
    require(node is not None, 'DEBUG_NODE_REQUIRED')
    python_tests = (['discover', '-s', 'tests', '-v'] if full else
                    ['tests.test_extension_dev', 'tests.test_extension_debug', 'tests.test_debug_preflight', '-v'])
    js_tests = ['tests/test_extension.mjs', 'tests/test_extension_dev.mjs', 'tests/test_attachment_start_target.mjs',
                'tests/test_attachment_acceptance_client.mjs', 'tests/test_extension_attach_support.mjs',
                'tests/test_multi_model_text.mjs']
    if full:
        script = json.loads((root / 'package.json').read_text(encoding='utf-8'))['scripts']['test']
        tokens = script.split()
        require(tokens[:2] == ['node', '--test'] and len(tokens) > 2 and
                all(re.fullmatch(r'tests/test_[a-z0-9_]+\.mjs', item) for item in tokens[2:]),
                'DEBUG_TEST_COMMAND_UNRECOGNIZED')
        js_tests = tokens[2:] + ['tests/test_extension_attach_support.mjs']
    commands = [
        ('bundles', [sys.executable, '-X', 'utf8', 'scripts/build-attachment-page.py', '--check']),
        ('python', [sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning', '-m', 'unittest', *python_tests]),
        ('javascript', [node, '--test', *js_tests]),
        ('demo', [sys.executable, '-X', 'utf8', '-m', 'bridge', 'demo']),
    ]
    if not full:
        commands.insert(2, ('multi_text', [sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning', '-m',
            'unittest', 'discover', '-s', 'tests', '-p', 'test_multi_model*.py', '-v']))
        commands.insert(2, ('attachment_start', [sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning', '-m',
            'unittest', 'discover', '-s', 'tests', '-p', 'test_attachment_start_target.py', '-v']))
    return commands


def run_process(argv, root, log_path, timeout):
    with log_path.open('wb') as output:
        completed = subprocess.run(argv, cwd=root, stdin=subprocess.DEVNULL, stdout=output,
                                   stderr=subprocess.STDOUT, timeout=timeout, shell=False,
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
    return completed.returncode


class ControlLease:
    """Do not take over an existing developer session or unresolved command."""
    def __init__(self, store, instance):
        self.store, self.instance, self.expires = store, instance, None
        self.opened_at = None

    def acquire(self):
        require(matches(UUID, self.instance), 'DEBUG_INSTANCE_REQUIRED')
        now = self.store.clock()
        with self.store.db() as connection:
            client = connection.execute('SELECT * FROM clients WHERE id=?', (self.instance,)).fetchone()
            require(client is not None and now - client['seen'] <= 90, 'DEV_INSTANCE_NOT_RECENT')
            report = json.loads(client['report'])
            require(not report['business_busy'] and report['owner_state'] == 'stopped', 'DEBUG_BUSINESS_BUSY')
            session = connection.execute('SELECT expires FROM sessions WHERE client_id=?', (self.instance,)).fetchone()
            require(session is None or session['expires'] <= now, 'DEBUG_SESSION_IN_USE')
            pending = connection.execute("SELECT id FROM commands WHERE client_id=? AND state<>'DONE'",
                                         (self.instance,)).fetchone()
            require(pending is None, 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
            self.opened_at = self.store.clock()
            self.expires = self.opened_at + 600
            connection.execute('INSERT OR REPLACE INTO sessions VALUES(?,?)', (self.instance, self.expires))

    def check(self):
        with self.store.db() as connection:
            row = connection.execute('SELECT expires FROM sessions WHERE client_id=?', (self.instance,)).fetchone()
            require(row is not None and row['expires'] == self.expires and self.expires > self.store.clock(),
                    'DEBUG_SESSION_CHANGED')

    def release(self, command_ids):
        with self.store.db() as connection:
            changed = connection.execute('UPDATE sessions SET expires=? WHERE client_id=? AND expires=?',
                                         (self.store.clock(), self.instance, self.expires)).rowcount
            if changed:
                for command_id in command_ids:
                    connection.execute("UPDATE commands SET state='DONE',result=? WHERE id=? AND state='QUEUED'",
                                       (json.dumps({'ok': False, 'code': 'DEV_SESSION_ENDED'}), command_id))
            return changed == 1


def select_instance(store, instance):
    rows = [row for row in store.status() if row['instance_id'] == instance]
    require(len(rows) == 1 and rows[0]['age_seconds'] <= 90, 'DEV_INSTANCE_NOT_RECENT')
    return rows[0]


def wait_for_heartbeat(lease, timeout, pause, monotonic):
    """An idle MV3 worker may have exited since its last alarm heartbeat."""
    until = monotonic() + timeout
    while True:
        lease.check()
        with lease.store.db() as connection:
            row = connection.execute('SELECT seen,boot_id,report FROM clients WHERE id=?',
                                     (lease.instance,)).fetchone()
            if row is not None and row['seen'] > lease.opened_at:
                report = json.loads(row['report'])
                require(not report['business_busy'] and report['owner_state'] == 'stopped', 'DEBUG_BUSINESS_BUSY')
                return {'session_opened_at': lease.opened_at, 'heartbeat_at': row['seen'], 'boot_id': row['boot_id']}
        require(monotonic() < until, 'DEBUG_NATIVE_HEARTBEAT_TIMEOUT')
        pause(.25)


def run_cycle(root, *, mode='check', instance=None, tab_id=None, url=None, full=False, wait=90, workload=None,
              task_id=None, case_id=None, case_sha256=None, bot_id=None,
              runner=run_process, store=None, pause=time.sleep, monotonic=time.monotonic):
    root = Path(root).resolve()
    require(mode in ('check', 'probe', 'reload', 'connect-text', *ATTACHMENT_MODES) and type(wait) is int and 1 <= wait <= 120,
            'DEBUG_INVALID_ARGUMENT')
    capability = automation_capability(workload) if workload is not None else None
    if capability is not None and mode == 'connect-text':
        require(workload == 'text', 'DEBUG_WORKLOAD_MISMATCH')
        require_automatic_start(workload)
    require(mode == 'check' or matches(UUID, instance), 'DEBUG_INSTANCE_REQUIRED')
    attachment_target = dict(tab_id=tab_id, url=url, task_id=task_id, case_id=case_id, case_sha256=case_sha256)
    require(bot_id is None or mode == 'connect-text', 'DEBUG_UNEXPECTED_TARGET')
    text_target = {'tab_id':tab_id, 'url':url, **({'bot_id':bot_id} if bot_id is not None else {})}
    if mode in ATTACHMENT_MODES:
        require(workload == mode.removeprefix('connect-'), 'DEBUG_WORKLOAD_MISMATCH')
        validate_params(ATTACHMENT_MODES[mode], attachment_target)
    elif mode == 'connect-text':
        validate_params('connect-owner-text', text_target)
    else:
        require(tab_id is None and url is None, 'DEBUG_UNEXPECTED_TARGET')
    require(mode in ATTACHMENT_MODES or all(value is None for value in (task_id, case_id, case_sha256)),
            'DEBUG_UNEXPECTED_TARGET')
    run_dir = root / '.local/extension-debug-runs' / str(uuid.uuid4())
    run_dir.mkdir(parents=True)
    report_path = run_dir / 'report.json'
    report = dict(ok=False, code='DEBUG_RUNNING', mode=mode, full_regression=full,
                  started_at=time.time(), steps=[], native_commands=[], checks_passed=False,
                  reload_verified=False, connection_verified=False, business_e2e_verified=False, automatic_retry=False,
                  report_path=str(report_path), attachment_start_acknowledged=False)
    if capability is not None:
        report['automation_capability'] = capability

    def save():
        save_json(report_path, report)

    save()
    lease = None
    try:
        with ProcessLock(root / '.local/extension-dev/debug-cycle.lock'):
            report['source_sha256'] = source_hashes(root)
            version = json.loads((root / 'extension/manifest.json').read_text(encoding='utf-8'))['version']
            require(matches(VERSION, version), 'DEBUG_INVALID_VERSION')
            report['expected_version'] = version
            save()
            for name, argv in check_commands(root, full):
                timeout_seconds = FULL_PYTHON_TIMEOUT_SECONDS if full and name == 'python' else (3600 if full else 300)
                step = dict(name=name, argv=argv, state='RUNNING', log=str(run_dir / (name + '.log')),
                            timeout_seconds=timeout_seconds)
                report['steps'].append(step)
                save()
                print(json.dumps({'step': name, 'state': 'RUNNING', 'log': step['log']}, ensure_ascii=False), flush=True)
                started = monotonic()
                try:
                    step['exit_code'] = runner(argv, root, Path(step['log']), timeout_seconds)
                    step['state'] = 'PASSED' if step['exit_code'] == 0 else 'FAILED'
                except subprocess.TimeoutExpired:
                    step['state'] = 'TIMED_OUT'
                    raise BridgeError('DEBUG_CHECK_TIMEOUT') from None
                except OSError:
                    step['state'] = 'ERROR'
                    raise
                finally:
                    step['seconds'] = round(monotonic() - started, 3)
                    save()
                require(step['state'] == 'PASSED', 'DEBUG_CHECK_FAILED')
            require(source_hashes(root) == report['source_sha256'], 'DEBUG_SOURCE_CHANGED')
            report['checks_passed'] = True
            store = store or DevStore(root)
            report['instances'] = store.status()
            if mode == 'check':
                report.update(ok=True, code='DEBUG_CHECKS_PASSED')
            else:
                if mode in ATTACHMENT_MODES:
                    from .attachment_start_target import inspect_attachment_start_target
                    report['start_target'] = inspect_attachment_start_target(root, attachment_target, ATTACHMENT_ACTIONS[ATTACHMENT_MODES[mode]])
                    save()
                lease = ControlLease(store, instance)
                lease.acquire()
                report['instance_observed'] = select_instance(store, instance)
                report['session_expires_at'] = lease.expires
                report['handshake'] = {'state': 'WAITING_FOR_NEW_HEARTBEAT'}
                save()
                report['handshake'] = {'state': 'READY', **wait_for_heartbeat(lease, wait, pause, monotonic)}
                report['instance_before'] = select_instance(store, instance)
                save()
                actions = [('probe', {}, 'DEV_PROBE_OK')]
                if mode == 'reload':
                    actions.append(('reload', {'expected_version': version}, 'DEV_RELOAD_VERIFIED'))
                elif mode == 'connect-text':
                    actions.append(('connect-owner-text', text_target, 'POE_TEXT_READY'))
                elif mode in ATTACHMENT_MODES:
                    actions.append((ATTACHMENT_MODES[mode], attachment_target, 'ATTACHMENT_ACCEPTANCE_RUNNING'))
                for action, params, expected_code in actions:
                    require(source_hashes(root) == report['source_sha256'], 'DEBUG_SOURCE_CHANGED')
                    lease.check()
                    item = dict(action=action, params=params, state='INTENT_RECORDED')
                    report['native_commands'].append(item)
                    save()
                    item['command_id'] = store.enqueue(instance, action, params, ttl=wait)
                    save()
                    until = monotonic() + wait
                    while True:
                        item.update(store.result(item['command_id']))
                        save()
                        if item['state'] in ('DONE', 'UNKNOWN', 'EXPIRED_NOT_DISPATCHED') or monotonic() >= until:
                            break
                        lease.check()
                        pause(.25)
                    require(item['state'] == 'DONE', 'DEBUG_COMMAND_UNCONFIRMED')
                    require(item['result'] == {'ok': True, 'code': expected_code}, 'DEBUG_COMMAND_FAILED')
                report['instance_after'] = select_instance(store, instance)
                if mode == 'reload':
                    after = report['instance_after']
                    require(after['boot_id'] != report['instance_before']['boot_id'] and
                            after['manifest_version'] == after['background_version'] == version,
                            'DEBUG_RELOAD_NOT_VERIFIED')
                    report['reload_verified'] = True
                elif mode == 'connect-text':
                    report['connection_verified'] = True
                elif mode in ATTACHMENT_MODES:
                    report['attachment_start_acknowledged'] = True
                require(source_hashes(root) == report['source_sha256'], 'DEBUG_SOURCE_CHANGED')
                report.update(ok=True, code={'reload': 'DEBUG_RELOAD_PASSED', 'probe': 'DEBUG_PROBE_PASSED',
                                             'connect-text': 'DEBUG_TEXT_CONNECTED',
                                             **{key:'DEBUG_'+key.removeprefix('connect-').upper()+'_START_ACKNOWLEDGED' for key in ATTACHMENT_MODES}}[mode])
    except BridgeError as error:
        report.update(ok=False, code=error.code)
    except KeyboardInterrupt:
        report.update(ok=False, code='DEBUG_INTERRUPTED')
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        report.update(ok=False, code='DEBUG_LOCAL_ERROR', error_type=type(error).__name__)
    finally:
        if lease is not None and lease.expires is not None:
            try:
                report['session_closed'] = lease.release([item['command_id'] for item in report['native_commands']
                                                          if 'command_id' in item])
                if not report['session_closed']:
                    report.update(ok=False, code='DEBUG_SESSION_CHANGED')
            except (BridgeError, OSError, sqlite3.Error):
                report.update(ok=False, code='DEBUG_SESSION_CLEANUP_FAILED')
        report['finished_at'] = time.time()
        save()
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description='Run local checks and existing Native debug commands')
    parser.add_argument('--mode', choices=('check', 'preflight', 'probe', 'reload', 'connect-text', *ATTACHMENT_MODES), default='check')
    parser.add_argument('--workload', choices=WORKLOADS,
                        help='text means plain text; txt/pdf/png mean attachments; video reports read-only control and cost/completion blockers. Required for preflight.')
    parser.add_argument('--instance', help='Required for Native operations; use the current status instance_id')
    parser.add_argument('--tab-id', type=int, help='Exact current Poe tab ID, for a text or attachment connection')
    parser.add_argument('--url', help='Exact current approved Poe URL, for connect-text only')
    parser.add_argument('--bot-id', help='Exact entry ID for preflight (Omni only for video) or candidate connect-text')
    parser.add_argument('--task-id')
    parser.add_argument('--case-id')
    parser.add_argument('--case-sha256')
    parser.add_argument('--full', action='store_true', help='Run the full Python and JavaScript regression suites')
    parser.add_argument('--wait', type=int, default=90)
    args = parser.parse_args(argv)
    try:
        if args.mode == 'preflight':
            require(not args.full and all(value is None for value in
                    (args.tab_id, args.url, args.task_id, args.case_id, args.case_sha256)), 'DEBUG_UNEXPECTED_TARGET')
            report = automation_preflight(Path(__file__).resolve().parents[1],
                                          workload=args.workload, instance=args.instance,
                                          **({'bot_id':args.bot_id} if args.bot_id is not None else {}))
            print(json.dumps(report, ensure_ascii=False))
            return 0 if report['ok'] else 3
        report = run_cycle(Path(__file__).resolve().parents[1], mode=args.mode, instance=args.instance,
                           tab_id=args.tab_id, url=args.url, full=args.full, wait=args.wait, workload=args.workload,
                           task_id=args.task_id, case_id=args.case_id, case_sha256=args.case_sha256, bot_id=args.bot_id)
        print(json.dumps({key: report[key] for key in ('ok', 'code', 'report_path', 'checks_passed',
                                                     'reload_verified', 'connection_verified', 'business_e2e_verified',
                                                     'attachment_start_acknowledged')}
                         | ({'automation_capability': report['automation_capability']}
                            if 'automation_capability' in report else {}), ensure_ascii=False))
        return 0 if report['ok'] else 3
    except BridgeError as error:
        print(json.dumps({'ok': False, 'code': error.code}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
