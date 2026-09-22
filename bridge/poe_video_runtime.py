"""Dedicated video gateway lifecycle, with an explicit SDK cleanup barrier.

No constructor starts threads, opens sockets or writes business data. Native
readiness requires a one-time, server-supplied target after SDK source binding.
There is no CLI entry, automatic reconnect, grant creation or page adapter here.
"""
from contextlib import closing
import json
import math
import threading
import time
import uuid

from .attachment_migration import _held
from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_gateway import VideoGateway
from .poe_video_intake import VideoIntakeReceiver
from .poe_video_native import HEALTH_FORMAT, HEALTH_KEY, HEALTH_TTL_SECONDS
from .poe_video_records import require
from .poe_video_request import CAPABILITY
from .poe_video_service import MODE, _now
from .poe_video_wire import matches, target_data


class VideoGatewayRuntime:
    def __init__(self, store, owner, config, transport, *, intake_id, plan_sha256,
                 clock=time.time, monotonic=time.monotonic, poll_interval=.25,
                 heartbeat_interval=1, startup_timeout=5, shutdown_timeout=5):
        require(matches(intake_id, '[0-9a-f]{32}') and matches(plan_sha256, '[0-9a-f]{64}')
                and callable(clock) and callable(monotonic), 'POE_VIDEO_RUNTIME_CONFIGURATION_INVALID')
        for value, low, high in ((poll_interval,.01,1),(heartbeat_interval,.01,2),
                                 (startup_timeout,.05,30),(shutdown_timeout,.05,30)):
            require(type(value) in (int,float) and math.isfinite(value) and low <= value <= high,
                    'POE_VIDEO_RUNTIME_TIMING_INVALID')
        self.store, self.owner, self.config, self.transport = store, owner, config, transport
        self.intake_id, self.plan_sha256 = intake_id, plan_sha256
        self.clock, self.monotonic = clock, monotonic
        self._poll, self._heartbeat = poll_interval, heartbeat_interval
        self._startup_timeout, self._shutdown_timeout = startup_timeout, shutdown_timeout
        self.run_id = uuid.uuid4().hex
        self._gateway_lock = ProcessLock(store._root / '.local/gateway.lock')
        self._gateway_owned, self._gateway = False, None
        self._mutex, self._health_mutex, self._event_mutex = threading.RLock(), threading.RLock(), threading.Lock()
        self._stop, self._gate, self._startup_done, self._closed = [threading.Event() for _ in range(4)]
        self._state, self._error, self._connected = 'NEW', None, False
        self._workers, self._manager, self._sdk_stopped = [], None, None
        self._target, self._bind_attempted = None, False
        self._health_saved, self._review_saved = False, False
        self._last_wall, self._last_mono, self._mono_deadline = None, None, None

    @property
    def status(self):
        with self._mutex:
            return {'state':self._state, 'code':self._error or ('POE_VIDEO_GATEWAY_ACTIVE' if self._state=='RUNNING'
                    else 'POE_VIDEO_GATEWAY_CLOSED' if self._state=='CLOSED' else 'POE_VIDEO_GATEWAY_NOT_READY'),
                    'sdk_connected':self._connected, 'target_bound':self._target is not None,
                    'workers_alive':sum(t.is_alive() for t in self._workers),
                    'health_saved':self._health_saved, 'review_saved':self._review_saved,
                    'poe_send_enabled':False, 'video_submission_allowed':False, 'automatic_resume':False}

    def _record(self, code):
        with self._mutex:
            if self._error is None: self._error = code

    def _fail(self, code):
        self._record(code); self._stop.set(); self._gate.set()

    def _bind_sdk(self, stopped):
        with self._mutex:
            require(self._state=='NEW' and self._sdk_stopped is None and type(stopped) is threading.Event
                    and not stopped.is_set(), 'POE_VIDEO_RUNTIME_SDK_BINDING_INVALID')
            self._sdk_stopped = stopped

    def _time(self, *, live):
        wall, mono = _now(self.clock), _now(self.monotonic)
        require((self._last_wall is None or wall >= self._last_wall)
                and (self._last_mono is None or mono >= self._last_mono), 'POE_VIDEO_RUNTIME_CLOCK_REGRESSED')
        if live:
            require(self._mono_deadline is None or mono < self._mono_deadline, 'POE_VIDEO_GATEWAY_EXPIRED')
        self._last_wall, self._last_mono = wall, mono
        return wall, mono

    def _terminal_delivery(self):
        completed = self._gateway.completion_delivery()
        return completed if completed is not None else self._gateway.first_sample_delivery()

    def _write_health(self, state):
        with self._health_mutex:
            _held(self._gateway_lock, self.store._root / '.local/gateway.lock')
            live = state == 'RUNNING'
            completion = None
            if live:
                require(not self._stop.is_set(), 'POE_VIDEO_RUNTIME_STOPPING')
                completion = self._terminal_delivery()
                if completion is None:
                    try:
                        self._gateway.check_live()
                        if self._target is not None: self._gateway.check_target(self._target)
                    except BridgeError:
                        # Native commits in another process, without this
                        # heartbeat mutex. Recheck that exact terminal receipt
                        # before treating a raced live check as an interruption.
                        completion = self._terminal_delivery()
                        if completion is None: raise
                if completion is not None:
                    # Only drain already committed replies. Withdraw Native
                    # readiness even while the SDK send is still pending.
                    state = 'REVIEWING' if completion.get('state') == 'NEEDS_REVIEW' else 'COMPLETING'
                    live = False
            # A terminal write must still withdraw readiness after a regressed
            # clock; the monotonicity failure is retained as the first cause.
            wall = self._time(live=True)[0] if live else _now(self.clock)
            data = target_data(self._target) if self._target is not None else {'run_id':self.run_id}
            value = {**data,'format':HEALTH_FORMAT,'scope':self.owner.key(),'mode':MODE,'capability':CAPABILITY,
                     'connected':live and self._connected and self._target is not None,
                     'state':state,'updated_at_ms':int(wall*1000)}
            with self.store.transaction() as c:
                _held(self._gateway_lock, self.store._root / '.local/gateway.lock')
                if live: require(not self._stop.is_set(), 'POE_VIDEO_RUNTIME_STOPPING')
                c.execute('INSERT OR REPLACE INTO runtime_health(key,value) VALUES(?,?)',
                          (HEALTH_KEY,json.dumps(value,separators=(',',':'))))
            with self._mutex: self._health_saved = True
            return completion

    def _try_health(self, state):
        try: self._write_health(state)
        except Exception:
            with self._mutex: self._health_saved = False
            self._record('POE_VIDEO_RUNTIME_HEALTH_WRITE_FAILED')

    def _executor(self, *, startup=False):
        deadline = time.monotonic()+self._startup_timeout
        while True:
            candidate = ProcessLock(self.store._root / '.local/browser-executor.lock')
            try: return candidate.__enter__()
            except (BridgeError,OSError):
                if startup and (self._stop.is_set() or time.monotonic() >= deadline):
                    raise BridgeError('POE_VIDEO_RUNTIME_EXECUTOR_BUSY') from None
                # Never terminate another executor or release this gateway lock
                # while that process may still be writing submission evidence.
                time.sleep(.03)

    def _ensure_manager(self):
        if self._manager is None:
            thread = threading.Thread(target=self._manage,name='video-runtime-manager',daemon=True)
            thread.start(); self._manager = thread

    def __enter__(self):
        with self._mutex:
            require(self._state=='NEW' and self._sdk_stopped is not None, 'POE_VIDEO_RUNTIME_SDK_REQUIRED')
            self._state = 'STARTING'
        try:
            # Create the cleanup owner before acquiring any external resource.
            # A thread-start failure cannot strand locks behind the SDK barrier.
            self._ensure_manager()
            self._gateway_lock.__enter__(); self._gateway_owned = True
            self._write_health('STARTING')
            executor = self._executor(startup=True)
            try:
                self._gateway = VideoGateway(self.store,self.owner,self.config,self.transport,
                    intake_id=self.intake_id,plan_sha256=self.plan_sha256,gateway_lock=self._gateway_lock,
                    executor_lock=executor,clock=self.clock)
                with self._health_mutex:
                    plan = self._gateway.check_live(); wall,mono = self._time(live=True)
                    self._mono_deadline = mono+plan['expires']-wall
            finally: executor.__exit__(None,None,None)
            for role in ('reply','heartbeat'):
                thread = threading.Thread(target=self._work,args=(role,),name='video-runtime-'+role,daemon=True)
                self._workers.append(thread); thread.start()
            with self._mutex: self._state = 'PREPARED'
            return self
        except BaseException as exc:
            self._fail(exc.code if type(exc) is BridgeError else 'POE_VIDEO_RUNTIME_START_FAILED')
            self._startup_done.set()
            if not self._gateway_owned:
                with self._mutex: self._state = 'FAILED'
                self._closed.set()
            if isinstance(exc,(KeyboardInterrupt,SystemExit)): raise
            raise BridgeError('POE_VIDEO_RUNTIME_START_FAILED') from None
        finally: self._startup_done.set()

    def activate(self):
        with self._health_mutex, self._mutex:
            require(self._state=='PREPARED' and not self._stop.is_set(), 'POE_VIDEO_RUNTIME_NOT_PREPARED')
            self._write_health('RUNNING'); self._state = 'RUNNING'; self._gate.set()

    def sdk_connection(self, connection):
        require(connection in ('connected','reconnecting'), 'POE_VIDEO_SDK_CONNECTION_INVALID')
        with self._health_mutex:
            if self._stop.is_set(): return
            require(self._state=='RUNNING', 'POE_VIDEO_RUNTIME_NOT_RUNNING')
            self._connected = connection == 'connected'
            if not self._connected:
                self._fail('POE_VIDEO_SDK_DISCONNECTED')
                self._try_health('STOPPING')
                return
            self._write_health('RUNNING')

    def bind_native_target(self, target):
        """Trusted local controller hook only; unavailable through SDK events."""
        with self._event_mutex, self._health_mutex:
            self._bind_target_locked(target)
        return {'bound':True,'video_submission_allowed':False,'automatic_resume':False}

    def _bind_target_locked(self, target):
        # Caller owns the callback and heartbeat mutexes. Release the executor
        # lock before registering a command, so a prompt Native launch can claim.
        require(self._state=='RUNNING' and self._connected and not self._stop.is_set(), 'POE_VIDEO_RUNTIME_NOT_RUNNING')
        require(not self._bind_attempted and self._target is None, 'POE_VIDEO_GATEWAY_TARGET_ALREADY_BOUND')
        data = target_data(target)
        require(data['run_id']==self.run_id, 'POE_VIDEO_GATEWAY_TARGET_MISMATCH')
        with ProcessLock(self.store._root / '.local/browser-executor.lock'):
            self._gateway.check_target(target,opening=True)
            self._bind_attempted = True; self._target = target
            try: self._write_health('RUNNING')
            except Exception:
                self._fail('POE_VIDEO_GATEWAY_TARGET_PUBLICATION_FAILED')
                raise

    def start_native(self, *, browser_instance, extension_id, tab_id, document_id, source_sha256, ttl=90):
        """One trusted local start after SDK intake; not an SDK or popup action.

        This method does not discover a page, create an authorization, or claim
        full preflight success. Its caller supplies the observed original page
        and frozen source. The command id is generated here once, never by input.
        """
        from .poe_video_control import enqueue_video_command
        from .poe_video_start import source_state
        from .poe_video_request import ENTRY_URL
        from .poe_video_wire import VideoNativeTarget
        with self._event_mutex, self._health_mutex:
            require(self._state=='RUNNING' and self._connected and not self._stop.is_set(), 'POE_VIDEO_RUNTIME_NOT_RUNNING')
            require(not self._bind_attempted and self._target is None, 'POE_VIDEO_GATEWAY_TARGET_ALREADY_BOUND')
            require(type(ttl) is int and 1 <= ttl <= 120, 'POE_VIDEO_START_TTL_INVALID')
            checksum,_=source_state(self.store._root)
            require(type(source_sha256) is str and source_sha256==checksum, 'POE_VIDEO_START_SOURCE_CHANGED')
            with self.store.transaction() as c:
                plan=self._gateway.plan(c)
                require(plan['state']=='CONSUMED', 'POE_VIDEO_START_INTAKE_REQUIRED')
                target=VideoNativeTarget(plan['task_id'],plan['request_sha256'],plan['grant_id'],plan['case_id'],
                    self.run_id,str(uuid.uuid4()),browser_instance,extension_id,checksum,tab_id,document_id)
                target_data(target)
            self._bind_target_locked(target)
            params={'url':ENTRY_URL,'intake_id':self.intake_id,'plan_sha256':self.plan_sha256,'target':target_data(target)}
            try:
                command_id=enqueue_video_command(self.store._root,browser_instance,params,ttl=ttl,clock=self.clock)
                require(command_id==target.command_id, 'POE_VIDEO_NATIVE_START_UNCONFIRMED')
            except BaseException as error:
                code=error.code if type(error) is BridgeError else 'POE_VIDEO_NATIVE_START_UNCONFIRMED'
                self._fail(code)
                self._try_health('STOPPING')
                # A command may already have committed or been dispatched.
                # Keep its id and all business evidence, and never enqueue again.
                raise
        return {'command_registered':True,'command_id':command_id,'video_submission_allowed':False,
                'automatic_retry':False,'video_completion_verified':False}

    def _accept(self, callback):
        with self._event_mutex:
            require(self._state=='RUNNING' and self._connected and not self._stop.is_set(), 'POE_VIDEO_RUNTIME_NOT_RUNNING')
            try:
                with self._health_mutex: self._time(live=True)
                return callback()
            except Exception:
                self._fail('POE_VIDEO_RUNTIME_EVENT_FAILED')
                raise BridgeError('POE_VIDEO_RUNTIME_EVENT_FAILED') from None

    def accept(self, payload):
        return self._accept(lambda:self._gateway.accept(payload))

    def on_sdk_message(self, data):
        return self._accept(lambda:VideoIntakeReceiver(self._gateway.intakes,self.intake_id).on_sdk_message(data))

    def build_event_handler(self):
        from .feishu import build_event_dispatcher
        return build_event_dispatcher(self.on_sdk_message)

    def _work(self, role):
        self._gate.wait()
        interval = self._heartbeat if role=='heartbeat' else self._poll
        while not self._stop.wait(interval):
            try:
                if role=='heartbeat':
                    completed = self._write_health('RUNNING')
                    if completed is not None and completed['delivered']:
                        self._stop.set(); self._gate.set()
                elif self._connected: self._gateway.poll_once(cancelled=self._stop.is_set)
            except Exception as exc:
                if self._stop.is_set(): return
                self._fail(exc.code if type(exc) is BridgeError else 'POE_VIDEO_RUNTIME_WORKER_FAILED')
                return

    def _terminal_health(self):
        while True:
            self._try_health('STOPPED')
            if self._health_saved: return
            try:
                with closing(self.store.connect()) as c:
                    row = c.execute('SELECT value FROM runtime_health WHERE key=?',(HEALTH_KEY,)).fetchone()
                    value = json.loads(row[0]) if row else {}
                if value.get('state')!='RUNNING' or value.get('connected') is not True: return
                updated = value.get('updated_at_ms')
                if type(updated) is int and _now(self.clock)-updated/1000 >= HEALTH_TTL_SECONDS: return
            except Exception: pass
            time.sleep(.05)

    def _manage(self):
        self._stop.wait(); self._startup_done.wait(); self._gate.set()
        if not self._gateway_owned: return
        with self._mutex: self._state = 'STOPPING'; self._connected = False
        self._try_health('STOPPING')
        executor = self._executor()
        try:
            for thread in self._workers:
                if thread.ident is not None: thread.join()
            with self._event_mutex: pass
            self._sdk_stopped.wait()
            if self._gateway is not None:
                try:
                    self._gateway.retire(executor)
                    with self._mutex: self._review_saved = True
                except Exception: self._record('POE_VIDEO_RUNTIME_REVIEW_WRITE_FAILED')
        finally:
            self._terminal_health()
            executor.__exit__(None,None,None)
            self._gateway_lock.__exit__(None,None,None); self._gateway_owned = False
            with self._mutex: self._state = 'FAILED' if self._error else 'CLOSED'
            self._closed.set()

    def close(self, timeout=None):
        self._stop.set(); self._gate.set()
        with self._mutex:
            if self._state=='NEW': self._state='CLOSED'; self._closed.set()
        done = self._closed.wait(self._shutdown_timeout if timeout is None else timeout)
        if done and self._manager is not None and self._manager is not threading.current_thread(): self._manager.join(.5)
        return done

    def wait_closed(self, timeout=0): return self._closed.wait(timeout)

    def __exit__(self,*_):
        if not self.close(): raise BridgeError('POE_VIDEO_RUNTIME_SHUTDOWN_PENDING')
