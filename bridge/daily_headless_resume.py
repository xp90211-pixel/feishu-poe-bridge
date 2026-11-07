"""Explicit normal-exit resume, consumed once by the live gateway lifecycle."""
from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import sqlite3
import time
import uuid

from .daily_headless import read_health
from .daily_store import DailyMaintenanceStore, encoded, require
from .lock import ProcessLock

KEY = 'daily_headless_resume'
CHECK_FAILURES = frozenset({
    'HEADLESS_LOGIN_CHECK_FAILED', 'HEADLESS_LOGIN_BROWSER_SECURITY_PAGE',
    'HEADLESS_LOGIN_PAGE_READ_FAILED', 'HEADLESS_LOGIN_TAB_READ_FAILED',
    'HEADLESS_LOGIN_WINDOW_CREATE_FAILED', 'HEADLESS_LOGIN_WINDOW_LIST_FAILED',
    'HEADLESS_LOGIN_WAIT_FAILED',
})


def read(c, key):
    row = c.execute('SELECT value FROM runtime_health WHERE key=?', (key,)).fetchone()
    value = json.loads(row[0]) if row else {}
    require(type(value) is dict, 'DAILY_HEADLESS_RESUME_STATE_INVALID')
    return value


def configuration(config):
    return {k: v for k, v in config.items() if k != 'paused'}


def idle(c):
    # A queue/WAITING_FILE may need this browser to make progress. They are not
    # active execution and cannot be an idle prerequisite for explicit resume.
    # Cutover/quiesce keep their separate, stricter empty-queue boundary.
    require(c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1
            and not c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone()
            and not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.state='QUEUED' "
                              "AND (j.phase!='QUEUED' OR j.submission_id IS NOT NULL)").fetchone()
            and not c.execute("SELECT 1 FROM daily_files WHERE state='DOWNLOADING'").fetchone()
            and not c.execute("SELECT 1 FROM outbox WHERE state='SENDING'").fetchone(),
            'DAILY_HEADLESS_RESUME_BUSY')
    checks = [('daily_image_reads', "state NOT IN ('CLOSED','WAIT_RETRY')"),
              ('daily_video_results', "state IN ('RECEIVING','UPLOADING','RECOVERY_RECEIVING','CLEANING')"),
              ('daily_image_deliveries', "state='UPLOADING'")]
    for table, condition in checks:
        if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone():
            require(not c.execute('SELECT 1 FROM ' + table + ' WHERE ' + condition).fetchone(),
                    'DAILY_HEADLESS_RESUME_BUSY')
def instance(c, config, launch):
    browser = read_health(c)
    require(launch.get('binding_id') == config['binding_id'] and launch.get('mode') == 'headless'
            and launch.get('state') == 'STARTED' and type(launch.get('pid')) is int and launch['pid'] > 0
            and isinstance(launch.get('process_birth'), str) and launch['process_birth']
            and isinstance(launch.get('launch_id'), str) and launch['launch_id']
            and all(browser.get(k) == v for k, v in {
                'binding_id': config['binding_id'], 'launch_id': launch['launch_id'], 'browser_pid': launch['pid']}.items()),
            'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
    require(read(c, 'daily_browser_preference').get('enabled') is not False, 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
    return browser


def stopped(c, config, launch):
    idle(c)
    browser, stop = instance(c, config, launch), read(c, 'daily_headless_stop')
    require(browser.get('state') == 'STOP_REQUESTED' and browser.get('shutdown_safe') is True
            and all(stop.get(k) == browser[k] for k in ('binding_id', 'launch_id', 'browser_pid')),
            'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
    require(read(c, 'daily_native').get('state') == 'CLOSED', 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
    return {'configuration': configuration(config), 'launch': launch, 'headless': browser, 'stop': stop}


def closed(c, config, launch, *, check_failure=False):
    """Explicit maintenance only: no fabricated shutdown receipt or task recovery."""
    idle(c)
    browser = instance(c, config, launch)
    native = read(c, 'daily_native')
    if check_failure:
        # Explicit operator recovery after actual normal exit, not an automatic
        # exception to a certificate/login check. The replacement must obtain
        # a new UI proof before claiming anything. Keep the old failure in the
        # bound intent/audit; never label it READY or repair task history here.
        require(browser.get('state') == 'REVIEW_REQUIRED' and browser.get('code') in CHECK_FAILURES,
                'DAILY_HEADLESS_CHECK_RECOVERY_UNSUPPORTED')
        require(native.get('state') == 'CLOSED', 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
    else:
        disconnected = (browser.get('state') == 'DISCONNECTED'
                        and browser.get('code') == 'DAILY_HEADLESS_NATIVE_DISCONNECTED')
        require(browser.get('state') == 'READY' or disconnected, 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        if disconnected:
            # Explicit stopped-service maintenance, after the current executor
            # was safely released. Preserve the old dirty-disconnect report;
            # never turn it into an automatic restart or a shutdown receipt.
            require(native.get('state') == 'CLOSED', 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
    require(native.get('state') == 'CLOSED' or
            (native.get('state') == 'CONNECTED' and type(native.get('heartbeat')) in (int, float)
             and time.time() - native['heartbeat'] > 30), 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
    maintenance = read(c, 'daily_extension_maintenance')
    require(not maintenance or maintenance.get('state') in ('COMPLETE', 'CANCELLED'),
            'DAILY_HEADLESS_MAINTENANCE_UNRESOLVED')
    return {'configuration': configuration(config), 'launch': launch, 'headless': browser,
            'native': native, 'maintenance': maintenance}


def reviewed_check(c, config, launch):
    return closed(c, config, launch, check_failure=True)


def unconnected_start(c, config, launch):
    """Only a recorded launch that never acquired a Native/browser binding.

    The operator must first stop the service and normally close that exact
    profile. This preserves the original failed start, not a fabricated exit
    receipt or a timeout-based automatic restart.
    """
    idle(c)
    browser, native = read_health(c), read(c, 'daily_native')
    require(launch.get('binding_id') == config['binding_id'] and launch.get('mode') == 'headless'
            and launch.get('state') == 'STARTED' and type(launch.get('pid')) is int and launch['pid'] > 0
            and isinstance(launch.get('process_birth'), str) and launch['process_birth']
            and isinstance(launch.get('launch_id'), str) and launch['launch_id']
            and browser.get('binding_id') == config['binding_id']
            and browser.get('launch_id') == launch['launch_id']
            and browser.get('state') == 'STARTING' and browser.get('browser_pid') is None
            and browser.get('code') == 'DAILY_POE_LOGIN_NOT_READY',
            'DAILY_HEADLESS_START_RECOVERY_UNSUPPORTED')
    require(native.get('state') == 'CLOSED', 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
    require(read(c, 'daily_browser_preference').get('enabled') is not False, 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
    maintenance = read(c, 'daily_extension_maintenance')
    require(not maintenance or maintenance.get('state') in ('COMPLETE','CANCELLED'),
            'DAILY_HEADLESS_MAINTENANCE_UNRESOLVED')
    return {'configuration':configuration(config),'launch':launch,'headless':browser,
            'native':native,'maintenance':maintenance}


def record(c, value, decision):
    c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (KEY, encoded(value)))
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
              (KEY, value['request_id'], encoded(value), decision, time.time()))


def cancel(root):
    """Called while the startup config lock is held; Stop/Disable win permanently."""
    path = Path(root) / '.local/state.sqlite3'
    if not path.is_file():
        return
    store = DailyMaintenanceStore(path)
    with store.transaction() as c:
        value = read(c, KEY)
        if value.get('state') == 'PREPARED':
            record(c, {**value, 'state': 'CANCELLED'}, 'cancelled-by-stop-or-disable')


def request(root, *, recover_closed=False, recover_check=False, recover_start=False):
    """Validate the actual stopped instance and save intent; never launch Chrome."""
    from .daily_startup import settings, read_json
    from .headless_chrome import owned_processes, validate_metadata
    root = Path(root).resolve()
    store = DailyMaintenanceStore(root / '.local/state.sqlite3')
    require(sum((bool(recover_closed),bool(recover_check),bool(recover_start))) <= 1, 'DAILY_HEADLESS_RECOVERY_MODE_INVALID')
    check = unconnected_start if recover_start else reviewed_check if recover_check else closed if recover_closed else stopped
    recovery = recover_closed or recover_check or recover_start
    with ExitStack() as locks:
        if recovery:
            for name in ('gateway.lock', 'browser-executor.lock'):
                locks.enter_context(ProcessLock(root / '.local' / name))
        for name in ('daily-headless-lifecycle.lock', 'daily-startup-config.lock'):
            locks.enter_context(ProcessLock(root / '.local' / name))
        config = settings(root)
        require(config and config.get('mode') == 'headless' and config['enabled'], 'DAILY_HEADLESS_NOT_ACTIVE')
        launch = read_json(root / '.local/daily-headless-launch.json')
        with closing(store.connect()) as c:
            if recovery:
                require(config['paused'] and read(c, 'daily_gateway').get('state') == 'CLOSED',
                        'DAILY_HEADLESS_RECOVERY_REQUIRES_STOP')
            before = check(c, config, launch)
        require(not owned_processes(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
        validate_metadata(root, config)
        require(not owned_processes(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
        backup = None
        if recovery:
            with closing(store.connect()) as c:
                if read(c, KEY).get('state') != 'PREPARED':
                    backup = root / '.local/backups' / ('before-closed-resume-' + uuid.uuid4().hex + '.sqlite3')
                    backup.parent.mkdir(parents=True, exist_ok=True)
                    with closing(sqlite3.connect(backup)) as target:
                        c.backup(target)
                        require(target.execute('PRAGMA quick_check').fetchall() == [('ok',)],
                                'DAILY_HEADLESS_RECOVERY_BACKUP_FAILED')
        with store.transaction() as c:
            require(check(c, config, launch) == before, 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
            previous = read(c, KEY)
            if previous.get('state') == 'PREPARED':
                require(previous.get('context') == before, 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
                return {'ok': True, 'code': 'DAILY_HEADLESS_RESUME_REQUESTED', 'request_id': previous['request_id']}
            require(previous.get('state') != 'CONSUMED' or previous.get('context', {}).get('launch') != launch,
                    'DAILY_HEADLESS_RESUME_ALREADY_CONSUMED')
            value = {'state': 'PREPARED', 'request_id': uuid.uuid4().hex, 'context': before, 'requested_at': time.time()}
            if recovery:
                value['recovery'] = ('closed-unconnected-start' if recover_start else
                                     'closed-login-check-instance' if recover_check else
                                     'closed-disconnected-instance' if before['headless']['state'] == 'DISCONNECTED' else
                                     'closed-ready-instance')
                value['backup'] = str(backup)
            record(c, value, 'explicit-normal-exit-resume')
        return {'ok': True, 'code': 'DAILY_HEADLESS_RESUME_REQUESTED', 'request_id': value['request_id']}


def resume(runner, config, launch):
    """Already under the lifecycle lock. Start in the gateway, never in the CLI."""
    from .daily_startup import settings
    from .daily_status import availability
    with ProcessLock(runner.root / '.local/daily-startup-config.lock'):
        current = settings(runner.root)
        if not current or not current['enabled'] or current['paused']:
            return 'DAILY_HEADLESS_PAUSED'
        require(current == config, 'DAILY_HEADLESS_BINDING_CHANGED')
        with closing(runner.store.connect()) as c:
            value = read(c, KEY)
            if value.get('state') != 'PREPARED':
                return 'DAILY_HEADLESS_PAUSED'
            kind = value.get('recovery')
            require(kind in (None, 'closed-ready-instance', 'closed-disconnected-instance',
                             'closed-login-check-instance', 'closed-unconnected-start'),
                    'DAILY_HEADLESS_RECOVERY_MODE_INVALID')
            check = (unconnected_start if kind == 'closed-unconnected-start' else
                     reviewed_check if kind == 'closed-login-check-instance' else closed if kind else stopped)
            require(check(c, config, launch) == value.get('context'), 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        require(not runner.owned(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
        runner.validate(runner.root, config)
        require(not runner.owned(config, prior_pid=launch['pid']), 'DAILY_HEADLESS_PROFILE_BUSY')
        if runner.process is not None and runner.process.pid == launch['pid']:
            require(runner.process.poll() == 0, 'DAILY_HEADLESS_EXIT_UNCONFIRMED')
        with runner.store.transaction() as c:
            require(read(c, KEY) == value and check(c, config, launch) == value['context'],
                    'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
            audit = c.execute('SELECT previous_state FROM review_audit WHERE object_type=? AND object_id=? AND decision=?',
                              (KEY, value['request_id'], 'explicit-normal-exit-resume')).fetchall()
            require(len(audit) == 1 and json.loads(audit[0][0]) == value, 'DAILY_HEADLESS_RESUME_AUDIT_REQUIRED')
            gateway = read(c, 'daily_gateway')
            require(availability(c, now=runner.clock())['feishu_connected'] and gateway.get('process_id') == os.getpid(),
                    'DAILY_HEADLESS_RESUME_GATEWAY_OWNER_REQUIRED')
            record(c, {**value, 'state': 'CONSUMED', 'gateway_run': gateway['run_id'], 'owner_pid': os.getpid()},
                   'consumed-before-gateway-launch')
        # Consumption commits before launch intent. A crash in either gap keeps
        # the stopped/unknown state and cannot create a second start attempt.
        return runner._start(config, 'headless', launch)
