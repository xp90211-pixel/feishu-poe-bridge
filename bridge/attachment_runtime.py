"""Owned-thread preview runtime; supplied adapters only, no SDK/browser startup.

Close first rejects new events and withdraws healthy status. It keeps the
gateway lock until in-flight callbacks, owned workers and the Native executor
have stopped. A blocked adapter makes close return False, never a false success.
"""
import json
import logging
import math
from contextlib import closing
from pathlib import Path
import threading
import time
import uuid

from .attachment_gateway import AttachmentPreviewGateway
from .attachment_repository import EXECUTOR, MODE, require
from .attachment_startup import AttachmentStartupRecovery
from .config import FeishuConfig
from .domain import BridgeError
from .lock import ProcessLock

LOG = logging.getLogger('bridge')


class AttachmentPreviewRuntime:
    def __init__(self, store, catalog, config, transport, *, resource_source,
                 poll_interval=0.25, heartbeat_interval=2, startup_timeout=5, shutdown_timeout=5, acceptance=False,
                 owner_text=False, owner_mixed=False):
        require(type(acceptance) is bool,'ATTACHMENT_RUNTIME_ACCEPTANCE_INVALID')
        require(type(owner_mixed) is bool and not (owner_mixed and (acceptance or owner_text or resource_source is None)),
                'MIXED_RUNTIME_MODE_INVALID')
        require(type(owner_text) is bool and not (owner_text and (acceptance or resource_source is not None)),
                'SCHEMA7_RUNTIME_MODE_INVALID')
        self._acceptance=acceptance
        self._owner_text = owner_text
        self._owner_mixed = owner_mixed
        self._mode, self._executor_name = ('POE_OWNER_TEXT','browser_text') if owner_text else (MODE,EXECUTOR)
        for value, low, high in ((poll_interval,0.02,1), (heartbeat_interval,0.05,5),
                                 (startup_timeout,0.1,15), (shutdown_timeout,0.01,30)):
            require(type(value) in (int,float) and math.isfinite(value) and low <= value <= high,
                    'ATTACHMENT_RUNTIME_TIMING_INVALID')
        self._startup = AttachmentStartupRecovery(store)
        if owner_text:
            from .owner_text_gateway7 import TextStartupRecovery7
            self._startup = TextStartupRecovery7(store)
        if owner_mixed:
            from .owner_mixed import MixedStartupRecovery, MODE as MIXED_MODE, EXECUTOR as MIXED_EXECUTOR
            self._startup = MixedStartupRecovery(store)
            self._mode, self._executor_name = MIXED_MODE, MIXED_EXECUTOR
        self.store, self._catalog, self._config = store, catalog, config
        self._transport, self._source = transport, resource_source
        self._root = Path(store.path).resolve().parent.parent
        self._poll, self._heartbeat = poll_interval, heartbeat_interval
        self._startup_timeout, self._shutdown_timeout = startup_timeout, shutdown_timeout
        self._gateway_lock = ProcessLock(self._root/'.local/gateway.lock')
        self._gateway_owned, self._gateway = False, None
        self._mutex, self._health_mutex, self._event_mutex = threading.RLock(), threading.Lock(), threading.Lock()
        self._stop, self._gate, self._startup_done, self._closed = [threading.Event() for _ in range(4)]
        self._workers, self._manager = [], None
        self._state, self._error = 'NEW', None
        self._stop_reason = None
        self._health_saved, self._review_saved = False, False
        self._bootstrap_run = uuid.uuid4().hex
        self._sdk_stopped, self._defer_activation = None, False

    def _bind_sdk(self, stopped):
        with self._mutex:
            require(self._state == 'NEW' and self._sdk_stopped is None
                    and type(stopped) is threading.Event and not stopped.is_set(),
                    'ATTACHMENT_RUNTIME_SDK_BINDING_INVALID')
            self._sdk_stopped, self._defer_activation = stopped, True

    def activate(self):
        """Publish readiness only after any explicitly bound SDK has connected."""
        with self._mutex:
            require(self._state == 'PREPARED' and not self._stop.is_set(), 'ATTACHMENT_RUNTIME_NOT_PREPARED')
        self._write_health('running')
        require(not self._stop.is_set(), 'ATTACHMENT_RUNTIME_STOPPING')
        with self._mutex: self._state = 'RUNNING'
        self._gate.set()

    @property
    def status(self):
        with self._mutex:
            return {'state':self._state, 'code':self._error or self._stop_reason or ('ATTACHMENT_RUNTIME_READY' if self._state=='RUNNING'
                    else 'ATTACHMENT_RUNTIME_STOPPED' if self._state=='CLOSED' else 'ATTACHMENT_RUNTIME_NOT_READY'),
                    'health_saved':self._health_saved, 'review_saved':self._review_saved,
                    'workers_alive':sum(thread.is_alive() for thread in self._workers),
                    'poe_send_enabled':(self._acceptance or self._owner_text or self._owner_mixed) and self._state=='RUNNING' and not self._stop.is_set()}

    def _record_error(self, code):
        with self._mutex:
            if self._error is None: self._error = code

    def _fail(self, code):
        self._stop.set()
        self._record_error(code)

    def _write_health(self, state):
        with self._health_mutex:
            require(self._gateway_owned and self._gateway_lock.file is not None
                    and not self._gateway_lock.file.closed, 'ATTACHMENT_RUNTIME_GATEWAY_LOCK_REQUIRED')
            if state == 'running':
                require(not self._stop.is_set(), 'ATTACHMENT_RUNTIME_STOPPING')
            with self._mutex: failed = self._error is not None
            worker = 'running' if state == 'running' else 'idle' if state == 'starting' else 'failed' if failed else 'stopped'
            if self._gateway is None:
                value = {'gateway':state, 'worker':worker, 'mode':self._mode, 'executor':self._executor_name,
                         'run_id':self._bootstrap_run, 'heartbeat':time.time(), 'poe_send_enabled':False,
                         'poe_attachment_upload_support':False, 'owner_text_enabled':False}
                if type(self._config) is FeishuConfig: value['app_id'] = self._config.app_id
                self.store.set_health(value)
            else:
                self._gateway.update_health(gateway=state, worker=worker)
                self._gateway.save_health()
            with self._mutex: self._health_saved = True

    def _try_health(self, state):
        try: self._write_health(state)
        except Exception:
            with self._mutex: self._health_saved = False
            self._record_error('ATTACHMENT_RUNTIME_HEALTH_WRITE_FAILED')

    def _executor(self, *, startup=False):
        deadline = time.monotonic()+self._startup_timeout if startup else None
        while True:
            lock = ProcessLock(self._root/'.local/browser-executor.lock')
            try: return lock.__enter__()
            except BridgeError:
                if startup and (self._stop.is_set() or time.monotonic() >= deadline):
                    raise BridgeError('ATTACHMENT_RUNTIME_EXECUTOR_BUSY') from None
                # Do not terminate an external Native process or release the
                # gateway lock while its old executor is still active.
                time.sleep(0.03)
            except OSError:
                if startup: raise BridgeError('ATTACHMENT_RUNTIME_EXECUTOR_UNAVAILABLE') from None
                self._record_error('ATTACHMENT_RUNTIME_CLEANUP_FAILED')
                time.sleep(0.03)

    def _ensure_manager(self):
        if self._manager is None:
            candidate = threading.Thread(target=self._manage, name='attachment-runtime-manager', daemon=True)
            candidate.start()
            self._manager = candidate

    def __enter__(self):
        with self._mutex:
            require(self._state == 'NEW', 'ATTACHMENT_RUNTIME_ALREADY_STARTED')
            self._state = 'STARTING'
        try:
            self._gateway_lock.__enter__(); self._gateway_owned = True
            # Withdraw old running health before acquiring a retiring Native
            # lock or reading current policy. Failed startup cannot reuse it.
            self._write_health('starting')
            executor = self._executor(startup=True)
            try:
                gateway_type=AttachmentPreviewGateway
                if self._owner_mixed:
                    from .owner_mixed import MixedOwnerGateway
                    gateway_type=MixedOwnerGateway
                elif self._acceptance:
                    from .attachment_acceptance_gateway import AttachmentAcceptanceGateway
                    gateway_type=AttachmentAcceptanceGateway
                elif self._owner_text:
                    from .owner_text_gateway7 import OwnerTextGateway7
                    gateway_type=OwnerTextGateway7
                self._gateway = gateway_type(self.store, self._catalog, self._config, self._transport,
                    resource_source=self._source, gateway_lock=self._gateway_lock, executor_lock=executor)
                self.store.recover_delivery()
                if self._gateway.attachment_drafts is not None: self._gateway.attachment_drafts.recover()
            finally: executor.__exit__(None,None,None)
            self._ensure_manager()
            started = []
            for role in (('reply','heartbeat') if self._owner_text else ('reply','files','heartbeat')):
                ready = threading.Event(); started.append(ready)
                thread = threading.Thread(target=self._work, args=(role,ready), name='attachment-runtime-'+role, daemon=True)
                self._workers.append(thread); thread.start()
            deadline = time.monotonic()+self._startup_timeout
            for ready in started:
                require(ready.wait(max(0,deadline-time.monotonic())) and not self._stop.is_set(),
                        'ATTACHMENT_RUNTIME_WORKER_START_FAILED')
            with self._mutex: self._state = 'PREPARED'
            if not self._defer_activation: self.activate()
            return self
        except BaseException as exc:
            self._fail('ATTACHMENT_RUNTIME_START_FAILED')
            self._gate.set(); self._startup_done.set()
            if self._gateway_owned:
                try: self._ensure_manager()
                except Exception:
                    # Manager creation failed before workers were started.
                    self._manage()
                self.wait_closed(self._shutdown_timeout)
            else:
                with self._mutex: self._state = 'FAILED'
                self._closed.set()
            if isinstance(exc, (KeyboardInterrupt,SystemExit)): raise
            raise BridgeError('ATTACHMENT_RUNTIME_START_FAILED') from None
        finally: self._startup_done.set()

    def _work(self, role, ready):
        ready.set(); self._gate.wait()
        interval = self._heartbeat if role == 'heartbeat' else self._poll
        while not self._stop.wait(interval):
            try:
                if role == 'reply': self._gateway.poll_once()
                elif role == 'files': self._gateway.attachment_drafts.poll_once(cancelled=self._stop.is_set)
                else: self._write_health('running')
            except Exception as exc:
                if role == 'heartbeat' and self._stop.is_set(): return
                if (role == 'heartbeat' and type(exc) is BridgeError and (
                        self._owner_mixed and exc.code == 'MIXED_AUTHORIZATION_EXPIRED'
                        or self._owner_text and exc.code == 'POE_TEXT_AUTHORIZATION_EXPIRED')):
                    with self._mutex: self._stop_reason = exc.code
                    self._stop.set()
                    return
                self._fail({'reply':'ATTACHMENT_RUNTIME_REPLY_FAILED', 'files':'ATTACHMENT_RUNTIME_FILE_FAILED',
                            'heartbeat':'ATTACHMENT_RUNTIME_HEARTBEAT_FAILED'}[role])
                return

    def accept(self, payload):
        return self._accept(lambda: payload)

    def _accept(self, decode):
        with self._event_mutex:
            with self._mutex:
                require(self._state == 'RUNNING' and not self._stop.is_set(), 'ATTACHMENT_RUNTIME_NOT_RUNNING')
            try: return self._gateway.accept(decode())
            except Exception:
                self._fail('ATTACHMENT_RUNTIME_EVENT_FAILED')
                raise BridgeError('ATTACHMENT_RUNTIME_EVENT_FAILED') from None

    def build_event_handler(self):
        """Explicit optional SDK dispatcher only; does not start a connection."""
        from .feishu import require_sdk
        lark = require_sdk()
        return (lark.EventDispatcherHandler.builder('', '')
                .register_p2_im_message_receive_v1(self.on_sdk_message).build())

    def on_sdk_message(self, data):
        def decode():
            from .feishu import require_sdk
            return json.loads(require_sdk().JSON.marshal(data))
        try:
            # Decode is inside the event lock so shutdown also drains an
            # accepted SDK callback whose conversion has not returned yet.
            self._accept(decode)
        except Exception:
            LOG.error('BRIDGE_EVENT_FAILURE')
            raise RuntimeError('BRIDGE_EVENT_FAILURE') from None

    def _manage(self):
        self._stop.wait(); self._startup_done.wait(); self._gate.set()
        with self._mutex: self._state = 'STOPPING'
        self._try_health('stopping')
        try:
            executor = self._executor()
            try:
                # Reserve the executor before waiting for slow adapters. If
                # health writes failed, stale running health must not enable
                # a different Native process during an in-flight read/send.
                for thread in self._workers:
                    if thread.ident is not None: thread.join()
                with self._event_mutex: pass  # Drain an already accepted event.
                if self._sdk_stopped is not None: self._sdk_stopped.wait()
                self._startup.retire(gateway_lock=self._gateway_lock, executor_lock=executor)
                self.store.recover_delivery()
                with self._mutex: self._review_saved = True
            except Exception:
                self._record_error('ATTACHMENT_RUNTIME_REVIEW_WRITE_FAILED')
            finally:
                # While an old healthy record remains readable, keep both
                # locks so a fresh Native session cannot claim queued work.
                self._terminal_health()
                executor.__exit__(None,None,None)
        except Exception:
            self._record_error('ATTACHMENT_RUNTIME_CLEANUP_FAILED')
        finally:
            if not self._health_saved: self._try_health('stopped')
            self._gateway_lock.__exit__(None,None,None); self._gateway_owned = False
            with self._mutex: self._state = 'FAILED' if self._error else 'CLOSED'
            self._closed.set()

    def _terminal_health(self):
        while True:
            self._try_health('stopped')
            with self._mutex:
                if self._health_saved: return
            try:
                with closing(self.store.connect()) as c:
                    row = c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
                    value = json.loads(row[0]) if row else {}
                if (value.get('gateway') != 'running' or value.get('worker') != 'running'
                        or value.get('mode') != self._mode or value.get('executor') != self._executor_name): return
                heartbeat = value.get('heartbeat')
                if type(heartbeat) in (int,float) and math.isfinite(heartbeat) and time.time()-heartbeat >= 15:
                    return
            except Exception: pass
            # Unknown/still-fresh health is not evidence that the peer stopped.
            # A failed close stays visibly pending while these locks are held.
            time.sleep(0.05)

    def close(self, timeout=None):
        self._stop.set(); self._gate.set()
        with self._mutex:
            if self._state == 'NEW':
                self._state = 'CLOSED'; self._closed.set()
        closed = self.wait_closed(self._shutdown_timeout if timeout is None else timeout)
        if closed and self._manager is not None and self._manager is not threading.current_thread():
            self._manager.join(timeout=0.5)
        return closed

    def wait_closed(self, timeout=0):
        return self._closed.wait(timeout)

    def __exit__(self, *_):
        if not self.close(): raise BridgeError('ATTACHMENT_RUNTIME_SHUTDOWN_PENDING')
