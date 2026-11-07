"""Explicit dedicated-profile lifecycle; no personal Chrome process control."""
from contextlib import closing
from pathlib import Path
import time
import uuid

from .daily_startup import settings, read_json, write_json
from .daily_store import require
from .daily_status import availability
from .lock import ProcessLock
from .daily_headless import read_health, save_health
from .headless_chrome import owned_processes, validate_metadata, launch_chrome, process_birth


class HeadlessLifecycle:
    def __init__(self, root, store, *, clock=time.time, owned=owned_processes,
                 validate=validate_metadata, launch=launch_chrome, birth=process_birth, identity=None):
        self.root, self.store, self.clock = Path(root), store, clock
        self.owned, self.validate, self.launch = owned, validate, launch
        self.birth = birth
        if identity is None:
            from .daily_browser_wake import logon_id
            identity=logon_id
        self.identity=identity
        self.path = self.root / '.local/daily-headless-launch.json'
        self.process = None
        self.last_scan = None

    def _start(self, config, mode, prior):
        require(not self.owned(config,prior_pid=prior.get('pid')), 'DAILY_HEADLESS_PROFILE_BUSY')
        self.validate(self.root, config)
        require(not self.owned(config,prior_pid=prior.get('pid')), 'DAILY_HEADLESS_PROFILE_BUSY')
        attempt = {'binding_id': config['binding_id'], 'launch_id': uuid.uuid4().hex,
                   'mode': mode, 'state': 'INTENT_RECORDED', 'at': self.clock(), 'pid': None,
                   'logon_id': self.identity(),
                   'previous': {k: prior.get(k) for k in ('launch_id', 'mode', 'state', 'pid', 'at')}}
        # Persist before launching. A failed/unknown start is never retried just
        # because no process is currently visible or the gateway restarted.
        write_json(self.path, attempt)
        with self.store.transaction() as c:
            save_health(c, {'binding_id': config['binding_id'], 'launch_id': attempt['launch_id'],
                           'state': 'MANUAL_LOGIN' if mode == 'manual' else 'STARTING',
                           'code': 'DAILY_POE_LOGIN_NOT_READY', 'shutdown_safe': False, 'at': self.clock()})
        self.process = self.launch(config, mode)
        require(type(self.process.pid) is int and self.process.pid > 0, 'DAILY_HEADLESS_START_UNCONFIRMED')
        attempt.update(state='STARTED', pid=self.process.pid, process_birth=self.birth(self.process.pid))
        write_json(self.path, attempt)
        return 'DAILY_HEADLESS_MANUAL_LOGIN_OPEN' if mode == 'manual' else 'DAILY_HEADLESS_START_REQUESTED'

    def tick(self, config):
        # Process inventory is bounded and only needed at lifecycle transitions.
        # Connected idle Native polls do not repeatedly open login pages.
        with ProcessLock(self.root / '.local/daily-headless-lifecycle.lock'):
            launch = read_json(self.path)
            if launch:
                require(launch.get('binding_id') == config['binding_id'], 'DAILY_HEADLESS_BINDING_CHANGED')
            with closing(self.store.connect()) as c:
                health, browser = availability(c, now=self.clock()), read_health(c)
                preference = c.execute("SELECT value FROM runtime_health WHERE key='daily_browser_preference'").fetchone()
                import json
                if preference and json.loads(preference[0]).get('enabled') is False:
                    return 'DAILY_BROWSER_PAUSED_IN_EXTENSION'
                clean = c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1
                running = c.execute("SELECT 1 FROM tasks WHERE state='RUNNING'").fetchone() is not None
            if not health['feishu_connected']:
                return 'DAILY_HEADLESS_GATEWAY_NOT_READY'
            from .daily_headless_resume import read, KEY, resume
            with closing(self.store.connect()) as c:
                permit = read(c, KEY)
            if (permit.get('recovery') in ('closed-ready-instance', 'closed-disconnected-instance',
                                         'closed-login-check-instance', 'closed-unconnected-start')
                    and permit.get('context', {}).get('launch') == launch):
                return resume(self, config, launch)
            if browser.get('binding_id') == config['binding_id'] and browser.get('state') == 'REVIEW_REQUIRED':
                return 'DAILY_HEADLESS_REVIEW_REQUIRED'
            if browser.get('binding_id') == config['binding_id'] and browser.get('state') == 'STOP_REQUESTED':
                from .daily_headless_resume import resume
                return resume(self, config, launch)
            if health['extension_state'] == 'CONNECTED' and browser.get('state') != 'EXIT_REQUESTED':
                return 'DAILY_HEADLESS_CONNECTED'
            if self.last_scan is not None and 0 <= self.clock() - self.last_scan < 5:
                return 'DAILY_HEADLESS_WAITING'
            self.last_scan = self.clock()
            pids = self.owned(config,prior_pid=launch.get('pid'))
            if pids:
                # A headful instance, unconfirmed launch or extra root is never
                # closed or adopted. Only the exact recorded start may continue.
                require(launch.get('state') == 'STARTED' and launch.get('pid') in pids,
                        'DAILY_HEADLESS_PROFILE_BUSY')
                require(launch.get('process_birth') == self.birth(launch['pid']), 'DAILY_HEADLESS_INSTANCE_CHANGED')
                return 'DAILY_HEADLESS_MANUAL_LOGIN_OPEN' if launch['mode'] == 'manual' else 'DAILY_HEADLESS_WAITING'
            require(clean and not running, 'DAILY_EXECUTOR_CLEANUP_REQUIRED')
            if not launch:
                return self._start(config, 'headless', {})
            require(launch.get('state') == 'STARTED', 'DAILY_HEADLESS_START_UNCONFIRMED')
            if self.process is not None and self.process.pid == launch['pid']:
                require(self.process.poll() == 0, 'DAILY_HEADLESS_EXIT_UNCONFIRMED')
            # Metadata and zero profile/descendant processes must BOTH agree.
            # A missing PID or time elapsed alone is not a normal exit.
            self.validate(self.root, config)
            if launch.get('mode') == 'manual':
                return self._start(config, 'headless', launch)
            bound=(browser.get('binding_id')==config['binding_id']
                   and browser.get('launch_id')==launch.get('launch_id')
                   and browser.get('browser_pid')==launch.get('pid'))
            if bound and browser.get('state') == 'DISCONNECTED':
                from .daily_headless_recovery import consume_restart
                if consume_restart(self.store, config, launch, browser):
                    return self._start(config, 'headless', launch)
            if (bound and browser.get('state')=='DISCONNECTED' and browser.get('clean_disconnect') is True
                    and launch.get('logon_id') and launch['logon_id']!=self.identity()):
                # A new Windows login may restart a previously connected,
                # cleanly released instance only after Normal profile exit.
                # This does not retire an unknown launch or interrupted task.
                return self._start(config,'headless',launch)
            require(browser.get('binding_id') == config['binding_id']
                    and browser.get('launch_id') == launch.get('launch_id')
                    and browser.get('browser_pid') == launch.get('pid')
                    and browser.get('state') == 'EXIT_REQUESTED' and browser.get('shutdown_safe') is True,
                    'DAILY_HEADLESS_EXIT_UNCONFIRMED')
            return self._start(config, 'manual', launch)


def native_gate(root, *, clock=time.time):
    config = settings(root)
    if not config or config.get('mode') != 'headless':
        return None
    from .daily_headless import HeadlessGate
    from .headless_chrome import verify_native_browser
    launch = read_json(Path(root) / '.local/daily-headless-launch.json')
    context = verify_native_browser(config, launch)
    return HeadlessGate(config, context, clock=clock)
