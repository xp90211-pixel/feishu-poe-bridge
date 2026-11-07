"""Idle, instance-bound self-reload over the existing typed Native channel.

This never connects to DevTools, launches Chrome, changes profiles, copies code,
or sends a question. Browser normal-exit/resume remain separate lifecycle steps.
"""
from contextlib import closing
import json
from pathlib import Path
import re
import time
import uuid

from .daily_store import DailyMaintenanceStore, encoded, require
from .lock import ProcessLock

CAPABILITY = 'daily-extension-maintenance-v1'
KEY = 'daily_extension_maintenance'
BUILD = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}')
TOKEN = re.compile(r'[0-9a-f]{32}')
STATES = {'HELD', 'ARMED', 'RELOAD_REQUESTED', 'NOT_CALLED', 'VERIFIED', 'COMPLETE', 'CANCELLED'}
TERMINAL = {'COMPLETE', 'CANCELLED'}


def read(c, key=KEY):
    row = c.execute('SELECT value FROM runtime_health WHERE key=?', (key,)).fetchone()
    value = json.loads(row[0]) if row else {}
    require(type(value) is dict, 'DAILY_MAINTENANCE_STATE_INVALID')
    if key == KEY and value:
        require(value.get('state') in STATES and matches(TOKEN, value.get('request_id')),
                'DAILY_MAINTENANCE_STATE_INVALID')
    return value


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_worker(value):
    require(type(value) is dict and set(value) == {'capability', 'worker_id', 'build', 'reloaded_request_id'}
            and value['capability'] == CAPABILITY and matches(TOKEN, value['worker_id'])
            and matches(BUILD, value['build'])
            and (value['reloaded_request_id'] is None or matches(TOKEN, value['reloaded_request_id'])),
            'DAILY_MAINTENANCE_WORKER_INVALID')
    return value


def blocked(c):
    value = read(c)
    return bool(value and value['state'] not in TERMINAL)


def admit(c):
    require(not blocked(c), 'DAILY_EXTENSION_MAINTENANCE')


def idle(c):
    # New input remains durable during maintenance. Unclaimed QUEUED jobs are
    # distinct from submitted/unknown jobs and must not be lost or cancelled.
    require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1
            and not c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone()
            and not c.execute("SELECT 1 FROM tasks t LEFT JOIN daily_jobs j ON j.task_id=t.id WHERE t.state='QUEUED' "
                              "AND (j.task_id IS NULL OR j.phase!='QUEUED' OR j.submission_id IS NOT NULL)").fetchone()
            and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
            and not c.execute("SELECT 1 FROM outbox WHERE state='SENDING'").fetchone(),
            'DAILY_MAINTENANCE_BUSY')
    for table, condition in [('daily_image_reads', "state NOT IN ('CLOSED','WAIT_RETRY')"),
                             ('daily_video_results', "state IN ('RECEIVING','UPLOADING','RECOVERY_RECEIVING','CLEANING')")]:
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            require(not c.execute('SELECT 1 FROM ' + table + ' WHERE ' + condition).fetchone(),
                    'DAILY_MAINTENANCE_BUSY')
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_image_deliveries'").fetchone():
        require(not c.execute("SELECT 1 FROM daily_image_deliveries WHERE state='UPLOADING'").fetchone(),
                'DAILY_MAINTENANCE_BUSY')


def record(c, value, decision, now):
    c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (KEY, encoded(value)))
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              (KEY, value['request_id'], encoded(value), decision, now))


def bound(value, config, context, run_id):
    require(value['binding_id'] == config['binding_id'] and value['extension_id'] == config['extension_id']
            and value['configuration'] == config and value['gateway_run_id'] == run_id
            and value['launch_id'] == context['launch_id'] and value['browser_pid'] == context['browser_pid'],
            'DAILY_MAINTENANCE_INSTANCE_CHANGED')


def same_configuration(value, config):
    # Stop/Disable are independent controls, never rewritten by cancellation.
    stable = lambda item: {k: v for k, v in item.items() if k not in ('enabled', 'paused')}
    require(config and stable(value['configuration']) == stable(config), 'DAILY_MAINTENANCE_INSTANCE_CHANGED')


def audited(c, value, decision):
    rows = c.execute('SELECT previous_state FROM review_audit WHERE object_type=? AND object_id=? AND decision=?',
                     (KEY, value['request_id'], decision)).fetchall()
    require(len(rows) == 1, 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    return json.loads(rows[0][0])


def uncalled_audit(c, value):
    confirmed = audited(c, value, 'original-worker-confirmed-not-called')
    intent = audited(c, value, 'reload-intent')
    require(confirmed.get('state') == 'NOT_CALLED' and intent.get('state') == 'RELOAD_REQUESTED'
            and confirmed.get('not_called_worker_id') == confirmed.get('previous_worker_id')
            and all(intent[k] == confirmed.get(k) for k in intent if k != 'state'),
            'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    return confirmed


def cancel(c, config, value, request_id, now):
    require(value.get('request_id') == request_id, 'DAILY_MAINTENANCE_REQUEST_CHANGED')
    if value['state'] == 'CANCELLED':
        return value
    require(value['state'] in ('HELD', 'ARMED', 'NOT_CALLED'), 'DAILY_MAINTENANCE_CANCEL_NOT_PERMITTED')
    same_configuration(value, config)
    idle(c)
    first = audited(c, value, 'hold-before-deployment')
    require(first.get('state') == 'HELD' and all(first.get(k) == value.get(k) for k in first
            if k not in ('state', 'expected_build')), 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    if value['state'] == 'NOT_CALLED':
        require(uncalled_audit(c, value) == value,
                'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    else:
        require(not c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=? AND decision=?',
                              (KEY, request_id, 'reload-intent')).fetchone(), 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    if value['state'] == 'ARMED':
        require(audited(c, value, 'arm-reload-after-deployment') == value, 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    result = {**value, 'state': 'CANCELLED', 'cancelled_from': value['state'], 'cancelled_at': now}
    record(c, result, 'cancel-before-reload', now)
    return result


def terminal_receipt(c, config, request_id):
    require(matches(TOKEN, request_id), 'DAILY_MAINTENANCE_REQUEST_CHANGED')
    rows = c.execute('SELECT previous_state FROM review_audit WHERE object_type=? AND object_id=? '
                     'AND decision IN (?,?,?,?)', (KEY, request_id, 'cancel-before-reload',
                     'release-after-live-verification', 'recover-verified-live-worker', 'release-after-verified-normal-exit')).fetchall()
    require(len(rows) == 1, 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    value = json.loads(rows[0][0])
    require(value.get('state') in TERMINAL and value.get('request_id') == request_id,
            'DAILY_MAINTENANCE_STATE_INVALID')
    if value['state'] == 'CANCELLED':
        if value.get('cancelled_from') == 'NOT_CALLED':
            confirmed = uncalled_audit(c, value)
            require(confirmed.get('state') == 'NOT_CALLED'
                    and all(confirmed[k] == value.get(k) for k in confirmed if k != 'state'),
                    'DAILY_MAINTENANCE_AUDIT_REQUIRED')
        else:
            require(value.get('cancelled_from') in ('HELD', 'ARMED')
                    and not c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=? AND decision=?',
                                      (KEY, request_id, 'reload-intent')).fetchone(), 'DAILY_MAINTENANCE_CANCEL_NOT_PERMITTED')
    else:
        verified = audited(c, value, 'new-worker-update-observed')
        require(verified.get('state') == 'VERIFIED' and all(verified[k] == value.get(k) for k in verified if k != 'state'),
                'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    same_configuration(value, config)
    return {'request_id': request_id, 'state': value['state'], 'expected_build': value['expected_build'],
            **({'not_called': True} if value.get('cancelled_from') == 'NOT_CALLED' else {})}


def offer(c, gate, run_id, worker):
    value = read(c)
    if not value or value['state'] == 'COMPLETE':
        return None
    if value['state'] == 'CANCELLED' and worker is None:
        return None
    require(gate is not None and worker is not None, 'DAILY_MAINTENANCE_CAPABILITY_REQUIRED')
    same_configuration(value, gate.config)
    same = (value['configuration'] == gate.config and value['gateway_run_id'] == run_id
            and value['launch_id'] == gate.context['launch_id'] and value['browser_pid'] == gate.context['browser_pid'])
    expected_worker = value.get('verified_worker_id') if value['state'] == 'VERIFIED' else value['previous_worker_id']
    recovery = not same or worker['worker_id'] != expected_worker
    if value['state'] == 'RELOAD_REQUESTED':
        recovery = not same or worker['worker_id'] == value['previous_worker_id'] or worker['reloaded_request_id'] != value['request_id']
    result = {key: value[key] for key in ('request_id', 'state', 'expected_build', 'previous_worker_id',
                                        'binding_id', 'extension_id', 'launch_id', 'browser_pid')}
    return {**result, 'gateway_run_id': run_id, 'context_matches': same, 'recovery_required': recovery,
            **({'not_called': True} if value.get('cancelled_from') == 'NOT_CALLED' else {})}


def no_pause(c, gate, root, value, run_id):
    from .daily_startup import settings, read_json
    from .daily_headless import stop_requested
    from .daily_status import stop_requested as gateway_stop
    launch = read_json(Path(root) / '.local/daily-headless-launch.json')
    require(settings(root) == gate.config and gate.config['enabled'] and not gate.config['paused']
            and launch.get('state') == 'STARTED' and launch.get('mode') == 'headless'
            and launch.get('binding_id') == value['binding_id'] and launch.get('launch_id') == value['launch_id']
            and launch.get('pid') == value['browser_pid'] and launch.get('process_birth') == value['process_birth'],
            'DAILY_MAINTENANCE_INSTANCE_CHANGED')
    require(not stop_requested(c, gate.config, gate.context) and not gateway_stop(c, run_id)
            and read(c, 'daily_browser_preference').get('enabled') is not False
            and read(c, 'daily_headless').get('state') in ('READY', 'CHECKING'),
            'DAILY_MAINTENANCE_PAUSED')


def check(c, gate, run_id, worker, request_id, now, *, root):
    value = read(c)
    offer(c, gate, run_id, worker)
    bound(value, gate.config, gate.context, run_id)
    require(value.get('request_id') == request_id and value.get('state') == 'ARMED'
            and worker['worker_id'] == value['previous_worker_id'], 'DAILY_MAINTENANCE_RELOAD_UNCERTAIN')
    no_pause(c, gate, root, value, run_id)
    idle(c)
    return {'cleanup_permitted': True, 'request_id': request_id}


def begin(c, gate, run_id, worker, request_id, now, *, root):
    check(c, gate, run_id, worker, request_id, now, root=root)
    value = read(c)
    record(c, {**value, 'state': 'RELOAD_REQUESTED', 'requested_at': now}, 'reload-intent', now)
    return {'reload_permitted': True, 'request_id': request_id}


def not_called(c, gate, run_id, worker, request_id, now, *, root):
    value = read(c)
    require(value.get('request_id') == request_id and value.get('state') in ('RELOAD_REQUESTED', 'NOT_CALLED')
            and worker['worker_id'] == value['previous_worker_id'] and worker['reloaded_request_id'] != request_id,
            'DAILY_MAINTENANCE_NOT_CALLED_UNCONFIRMED')
    bound(value, gate.config, gate.context, run_id)
    no_pause(c, gate, root, value, run_id)
    idle(c)
    if value['state'] == 'RELOAD_REQUESTED':
        require(audited(c, value, 'reload-intent') == value, 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
        record(c, {**value, 'state': 'NOT_CALLED', 'not_called_worker_id': worker['worker_id'],
                   'not_called_at': now}, 'original-worker-confirmed-not-called', now)
    else:
        require(uncalled_audit(c, value) == value,
                'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    return {'not_called': True, 'request_id': request_id}


def observe(c, gate, run_id, worker, request_id, now, *, root):
    value = read(c)
    offer(c, gate, run_id, worker)
    bound(value, gate.config, gate.context, run_id)
    require(value.get('request_id') == request_id and value.get('state') in ('RELOAD_REQUESTED', 'VERIFIED')
            and worker['worker_id'] != value['previous_worker_id']
            and worker['build'] == value['expected_build'] and worker['reloaded_request_id'] == request_id,
            'DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED')
    no_pause(c, gate, root, value, run_id)
    idle(c)
    if value['state'] == 'VERIFIED':
        require(value['verified_worker_id'] == worker['worker_id'], 'DAILY_MAINTENANCE_WORKER_CHANGED')
    else:
        record(c, {**value, 'state': 'VERIFIED', 'verified_worker_id': worker['worker_id'], 'verified_at': now},
               'new-worker-update-observed', now)
    return {'reload_verified': True, 'request_id': request_id}


def live(c, config, launch, now):
    gateway, native, browser = (read(c, key) for key in ('daily_gateway', 'daily_native', 'daily_headless'))
    require(gateway.get('state') == 'RUNNING' and gateway.get('mode') == 'daily'
            and gateway.get('connected') is True and gateway.get('poe_send_enabled') is True
            and gateway.get('extension_id') == config['extension_id']
            and matches(TOKEN, gateway.get('run_id'))
            and native.get('state') == 'CONNECTED' and native.get('gateway_run_id') == gateway['run_id']
            and all(type(item.get('heartbeat')) in (int, float) and 0 <= now-item['heartbeat'] < 8
                    for item in (gateway, native)), 'DAILY_MAINTENANCE_CONNECTION_NOT_READY')
    worker = validate_worker(native.get('maintenance'))
    require(browser.get('state') == 'READY' and browser.get('binding_id') == config['binding_id']
            and browser.get('launch_id') == launch.get('launch_id')
            and browser.get('browser_pid') == launch.get('pid'), 'DAILY_MAINTENANCE_BROWSER_NOT_READY')
    from .daily_status import stop_requested as gateway_stop
    require(not gateway_stop(c, gateway['run_id']), 'DAILY_GATEWAY_STOP_REQUESTED')
    require(read(c, 'daily_browser_preference').get('enabled') is not False, 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
    from .daily_headless import stop_requested
    require(not stop_requested(c, config, browser), 'DAILY_HEADLESS_STOP_REQUESTED')
    return gateway, worker, browser


def accept_loaded_build_for_abort(c, config, launch, value, request_id, expected_build, now):
    """Accept a proven update's actual build only to drain a failed deployment.

    The original requested build and reload intent remain in the audit. This
    grants no second reload and cannot release the browser for daily claims.
    Completion must verify a fresh live worker and request normal shutdown.
    """
    require(value.get('request_id') == request_id and value.get('state') == 'RELOAD_REQUESTED'
            and not value.get('failed_deployment_build'), 'DAILY_MAINTENANCE_ABORT_NOT_PERMITTED')
    gateway, native = (read(c, key) for key in ('daily_gateway', 'daily_native'))
    worker = validate_worker(native.get('maintenance'))
    bound(value, config, {'launch_id': launch['launch_id'], 'browser_pid': launch['pid']}, gateway.get('run_id'))
    require(gateway.get('state') == 'RUNNING' and gateway.get('connected') is True
            and native.get('state') in ('CONNECTED', 'CLOSED')
            and native.get('gateway_run_id') == gateway.get('run_id')
            and type(gateway.get('heartbeat')) in (int, float) and 0 <= now-gateway['heartbeat'] < 8
            # A mismatched worker disconnects immediately, then reconnects on
            # its one-minute alarm. No stale/browser-restart inference allowed.
            and type(native.get('heartbeat')) in (int, float) and 0 <= now-native['heartbeat'] < 90
            and worker['worker_id'] != value['previous_worker_id']
            and worker['reloaded_request_id'] == request_id
            and worker['build'] == expected_build != value['expected_build'],
            'DAILY_MAINTENANCE_WRONG_BUILD_UNCONFIRMED')
    require(audited(c, value, 'reload-intent') == value, 'DAILY_MAINTENANCE_AUDIT_REQUIRED')
    idle(c)
    aborted = {**value, 'failed_deployment_build': value['expected_build'],
               'expected_build': expected_build, 'abort_worker': worker, 'abort_at': now}
    record(c, aborted, 'accept-observed-build-for-abort', now)
    return aborted


def verify_process(root, config, launch):
    from .headless_chrome import inventory, owned_processes, split_commandline, validate_metadata, verify_native_browser
    validate_metadata(root, config, normal=False)
    rows = inventory()
    verify_native_browser(config, launch, rows=rows, pid=launch.get('pid'))
    owned = owned_processes(config, rows, prior_pid=launch.get('pid'))
    roots = [pid for pid in owned if rows[pid].get('Name', '').lower() == 'chrome.exe'
             and not any(arg.startswith('--type=') for arg in split_commandline(rows[pid]['CommandLine']))]
    require(roots == [launch['pid']], 'DAILY_HEADLESS_PROFILE_BUSY')


def summary(value):
    return {'ok': True, 'code': 'DAILY_MAINTENANCE_' + (value.get('state') or 'NONE'),
            'live_rechecked': False,
            'request_id': value.get('request_id'), 'state': value.get('state'),
            'expected_build': value.get('expected_build'),
            **({'deployment_aborted': True, 'failed_deployment_build': value['failed_deployment_build']}
               if value.get('failed_deployment_build') else {}),
            'reload_verified': value.get('state') in ('VERIFIED', 'COMPLETE'),
            'normal_exit_verified': False, 'normal_exit_requested': value.get('quiesce_requested', False),
            'maintenance_hold': bool(value and value['state'] not in TERMINAL),
            'phase': {'HELD': 'DEPLOYMENT_HELD', 'ARMED': 'WAITING_FOR_WORKER',
                      'RELOAD_REQUESTED': 'UNCERTAIN', 'NOT_CALLED': 'NOT_CALLED',
                      'VERIFIED': 'VERIFIED_HELD', 'COMPLETE': 'COMPLETE', 'CANCELLED': 'CANCELLED'}.get(value.get('state')),
            'recovery_action': {'HELD': 'cancel', 'ARMED': 'cancel', 'VERIFIED': 'recover-live-original-browser',
                                'NOT_CALLED': 'cancel-confirmed-not-called',
                                'RELOAD_REQUESTED': 'original-context-attestation-only'}.get(value.get('state'))}


def complete_aborted_exit(root, store, config, request_id, now):
    """Close a verified failed deployment after actual normal browser exit.

    No login success is inferred. The original login failure remains available
    to the separate, explicit startup recovery flow.
    """
    from .headless_chrome import owned_processes, validate_metadata
    from .lock import ProcessLock
    require(config and config.get('mode') == 'headless', 'DAILY_HEADLESS_NOT_ACTIVE')
    require(not owned_processes(config), 'DAILY_HEADLESS_PROFILE_BUSY')
    validate_metadata(root, config)
    with ProcessLock(root / '.local/gateway.lock'), store.transaction() as c:
        idle(c)
        value = read(c)
        require(value.get('request_id') == request_id and value.get('failed_deployment_build')
                and value.get('state') == 'VERIFIED', 'DAILY_MAINTENANCE_ABORT_NOT_PERMITTED')
        same_configuration(value, config)
        require(audited(c, value, 'new-worker-update-observed') == value,
                'DAILY_MAINTENANCE_AUDIT_REQUIRED')
        native = read(c, 'daily_native')
        require(native.get('state') == 'CLOSED' and native.get('gateway_run_id') == value['gateway_run_id']
                and validate_worker(native.get('maintenance'))['build'] == value['expected_build'],
                'DAILY_MAINTENANCE_CONNECTION_NOT_CLOSED')
        require(read(c, 'daily_gateway').get('state') in ('CLOSED', 'FAILED'),
                'DAILY_MAINTENANCE_GATEWAY_NOT_CLOSED')
        value = {**value, 'state': 'COMPLETE', 'completed_at': now, 'quiesce_requested': True,
                 'completion_mode': 'complete-aborted-exit', 'aborted_normal_exit_verified': True}
        record(c, value, 'release-after-verified-normal-exit', now)
    return {**summary(value), 'normal_exit_verified': True, 'live_rechecked': False}


def command(root, mode, *, request_id=None, expected_build=None, quiesce=False, clock=time.time):
    from .daily_startup import read_json, settings
    root = Path(root).resolve()
    store = DailyMaintenanceStore(root / '.local/state.sqlite3')
    require(type(quiesce) is bool and (mode in ('complete', 'recover') or not quiesce), 'DAILY_MAINTENANCE_MODE_INVALID')
    if mode == 'status':
        with closing(store.connect()) as c:
            return {**summary(read(c)), 'live_rechecked': False}
    require(mode in ('prepare', 'reload', 'complete', 'cancel', 'recover', 'abort-build', 'complete-aborted-exit'), 'DAILY_MAINTENANCE_MODE_INVALID')
    with ProcessLock(root / '.local/daily-headless-lifecycle.lock'), ProcessLock(root / '.local/daily-startup-config.lock'):
        if mode == 'complete-aborted-exit':
            return complete_aborted_exit(root, store, settings(root), request_id, clock())
        if mode == 'cancel':
            with store.transaction() as c:
                return summary(cancel(c, settings(root), read(c), request_id, clock()))
        if mode in ('complete', 'recover'):
            with closing(store.connect()) as c:
                completed = read(c)
            if completed.get('state') == 'COMPLETE' and completed.get('request_id') == request_id:
                require(completed.get('quiesce_requested') is quiesce, 'DAILY_MAINTENANCE_REQUEST_CHANGED')
                require(completed.get('completion_mode', 'complete') == mode
                        and (mode != 'recover' or expected_build == completed['expected_build']),
                        'DAILY_MAINTENANCE_REQUEST_CHANGED')
                # A lost CLI receipt returns the recorded result. No live
                # flags are changed even if Stop/Disable or exit happened.
                return summary(completed)
        config = settings(root)
        require(config and config.get('mode') == 'headless' and config['enabled'] and not config['paused'],
                'DAILY_HEADLESS_NOT_ACTIVE')
        launch = read_json(root / '.local/daily-headless-launch.json')
        verify_process(root, config, launch)
        with store.transaction() as c:
            idle(c)
            if mode == 'abort-build':
                value = accept_loaded_build_for_abort(c, config, launch, read(c), request_id, expected_build, clock())
                return {**summary(value), 'deployment_aborted': True, 'shutdown_required': True}
            gateway, worker, browser = live(c, config, launch, clock())
            value = read(c)
            if mode in ('complete', 'recover') and value.get('failed_deployment_build'):
                require(quiesce, 'DAILY_MAINTENANCE_ABORT_REQUIRES_SHUTDOWN')
            if mode == 'prepare' and (not value or value['state'] in TERMINAL):
                value = {'state': 'HELD', 'request_id': uuid.uuid4().hex, 'configuration': config,
                         'binding_id': config['binding_id'], 'extension_id': config['extension_id'],
                         'gateway_run_id': gateway['run_id'], 'launch_id': launch['launch_id'],
                         'browser_pid': launch['pid'], 'process_birth': launch['process_birth'],
                         'previous_worker_id': worker['worker_id'], 'expected_build': None, 'at': clock()}
                record(c, value, 'hold-before-deployment', clock())
            else:
                require(value and (mode == 'prepare' or value['request_id'] == request_id),
                        'DAILY_MAINTENANCE_REQUEST_CHANGED')
                if mode == 'recover':
                    require(value['state'] == 'VERIFIED', 'DAILY_MAINTENANCE_RECOVERY_NOT_PERMITTED')
                    same_configuration(value, config)
                    require(launch['launch_id'] == value['launch_id'] and launch['pid'] == value['browser_pid'],
                            'DAILY_MAINTENANCE_ORIGINAL_BROWSER_REQUIRED')
                    require(audited(c, value, 'new-worker-update-observed') == value,
                            'DAILY_MAINTENANCE_AUDIT_REQUIRED')
                    require(expected_build == value['expected_build'] == worker['build']
                            and worker['reloaded_request_id'] in (None, value['request_id']),
                            'DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED')
                else:
                    bound(value, config, browser, gateway['run_id'])
                require(value['process_birth'] == launch['process_birth'], 'DAILY_MAINTENANCE_INSTANCE_CHANGED')
                if mode == 'prepare':
                    require(value['state'] == 'HELD', 'DAILY_MAINTENANCE_ALREADY_STARTED')
                elif mode == 'reload':
                    require(matches(BUILD, expected_build), 'DAILY_MAINTENANCE_BUILD_INVALID')
                    require(value['state'] == 'HELD' and worker['worker_id'] == value['previous_worker_id'],
                            'DAILY_MAINTENANCE_ALREADY_STARTED')
                    value = {**value, 'state': 'ARMED', 'expected_build': expected_build}
                    record(c, value, 'arm-reload-after-deployment', clock())
                else:
                    require(mode == 'recover' or value['state'] == 'VERIFIED' and worker['worker_id'] == value['verified_worker_id']
                            and worker['build'] == value['expected_build']
                            and worker['reloaded_request_id'] == value['request_id'],
                            'DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED')
                    value = {**value, 'state': 'COMPLETE', 'completed_at': clock(), 'quiesce_requested': quiesce,
                             'completion_mode': mode}
                    if mode == 'recover':
                        value['recovery_evidence'] = {'gateway_run_id': gateway['run_id'], 'worker': worker,
                                                      'launch_id': launch['launch_id'], 'at': clock()}
                    if quiesce:
                        from .daily_headless import save_health
                        stop = {k: browser[k] for k in ('binding_id', 'browser_pid', 'launch_id')}
                        c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_headless_stop',?)", (encoded(stop),))
                        save_health(c, {**browser, 'state': 'STOPPING', 'at': clock()})
                    record(c, value, 'recover-verified-live-worker' if mode == 'recover' else 'release-after-live-verification', clock())
        return {**summary(value), 'live_rechecked': True}


def finish(root, *, request_id, expected_build, wait_seconds=60, quiesce=False,
           clock=time.time, monotonic=time.monotonic, pause=time.sleep):
    """Arm once after deployment, observe the same request, then release it live.

    Re-entry only observes ARMED/RELOAD_REQUESTED; it never issues another
    permit. Stop/login/changed-instance failures retain the maintenance hold.
    """
    from .domain import BridgeError
    require(matches(TOKEN, request_id) and matches(BUILD, expected_build), 'DAILY_MAINTENANCE_REQUEST_CHANGED')
    require(type(wait_seconds) in (int, float) and 0 <= wait_seconds <= 300,
            'DAILY_MAINTENANCE_WAIT_INVALID')
    root = Path(root).resolve()
    with ProcessLock(root / '.local/daily-extension-maintenance-finish.lock'):
        deadline = monotonic() + wait_seconds
        while True:
            current = command(root, 'status', clock=clock)
            require(current['request_id'] == request_id
                    and current['expected_build'] in ((None, expected_build) if current['state'] == 'HELD'
                                                      else (expected_build,)), 'DAILY_MAINTENANCE_REQUEST_CHANGED')
            state = current['state']
            if state == 'HELD':
                current = command(root, 'reload', request_id=request_id, expected_build=expected_build, clock=clock)
            elif state == 'VERIFIED':
                try:
                    result = command(root, 'complete', request_id=request_id, quiesce=quiesce, clock=clock)
                    return result
                except BridgeError as error:
                    if error.code == 'DAILY_MAINTENANCE_RELOAD_NOT_VERIFIED':
                        # The original browser may have a later worker. The
                        # existing audited recovery verifies it independently.
                        result = command(root, 'recover', request_id=request_id, expected_build=expected_build,
                                         quiesce=quiesce, clock=clock)
                        return result
                    if error.code not in ('DAILY_MAINTENANCE_CONNECTION_NOT_READY', 'DAILY_MAINTENANCE_BROWSER_NOT_READY'):
                        raise
            elif state == 'COMPLETE':
                # Historical completion is not a new live verification.
                require(current['normal_exit_requested'] is quiesce, 'DAILY_MAINTENANCE_REQUEST_CHANGED')
                return current
            elif state in ('CANCELLED', 'NOT_CALLED'):
                return {**current, 'ok': False}
            if monotonic() >= deadline:
                return {**current, 'ok': False, 'code': 'DAILY_MAINTENANCE_WAIT_TIMEOUT', 'live_rechecked': False}
            pause(min(1, max(0, deadline-monotonic())))


def main():
    import argparse
    from .domain import BridgeError
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('mode', choices=['status', 'prepare', 'reload', 'finish', 'complete', 'cancel', 'recover', 'abort-build', 'complete-aborted-exit'])
    parser.add_argument('--request-id')
    parser.add_argument('--expect-build')
    parser.add_argument('--quiesce', action='store_true', help='finish/complete/recover: request the existing normal shutdown')
    parser.add_argument('--wait-seconds', type=float, default=60, help='finish only: bounded observation, no repeated reload')
    args = parser.parse_args()
    try:
        root = Path(__file__).resolve().parent.parent
        if args.mode == 'finish':
            result = finish(root, request_id=args.request_id, expected_build=args.expect_build,
                            quiesce=args.quiesce, wait_seconds=args.wait_seconds)
        else:
            result = command(root, args.mode, request_id=args.request_id,
                             expected_build=args.expect_build, quiesce=args.quiesce)
        print(json.dumps(result))
        return 0 if result['ok'] else 2
    except Exception as error:
        print(json.dumps({'ok': False, 'code': error.code if isinstance(error, BridgeError)
                          else 'DAILY_MAINTENANCE_FAILED'}))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
