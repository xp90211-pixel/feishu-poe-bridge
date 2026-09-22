"""Process-locked attachment preview lifecycle; no live protocol or browser I/O."""
import math
import threading
import time
import uuid

from .attachment_repository import require
from .domain import BridgeError
from .lock import ProcessLock


class AttachmentHostSession:
    def __init__(self, repository, *, poll_interval=0.25, clock=None, monotonic=None):
        require(type(poll_interval) in (int, float) and math.isfinite(poll_interval)
                and 0.02 <= poll_interval <= 1, 'ATTACHMENT_MONITOR_INTERVAL_INVALID')
        self.repository = repository
        self._interval = poll_interval
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._monotonic = monotonic or (lambda: int(time.monotonic() * 1000))
        self._mutex, self._stop = threading.RLock(), threading.Event()
        self._closed_event = threading.Event()
        self._process_lock = ProcessLock(repository.root / '.local/browser-executor.lock')
        self._thread, self._claim, self._transfer = None, None, None
        self._deadline, self._mono_deadline = None, None
        self._last_clock, self._last_mono = None, None
        self._state, self._code, self._recovered = 'NEW', 'NOT_CONNECTED', 0
        self.run_id, self.native_session = None, None

    def __enter__(self):
        with self._mutex:
            require(self._state == 'NEW', 'ATTACHMENT_HOST_CLOSED')
            try:
                self._process_lock.__enter__()
                with self.repository.store.transaction() as c:
                    health, _, _, _ = self.repository._context(c)
                    self.run_id = health['run_id']
                self.native_session = uuid.uuid4().hex
                self._recovered = self.repository.recover_native_session(run_id=self.run_id,
                    native_session=self.native_session, executor_lock=self._process_lock)
                self._time()
                self._state, self._code = 'OPEN', 'ATTACHMENT_HOST_READY'
                self._thread = threading.Thread(target=self._watch, name='attachment-preview-watchdog', daemon=True)
                self._thread.start()
                return self
            except Exception:
                self._finish_locked('ATTACHMENT_HOST_START_FAILED')
                raise

    def _time(self):
        wall, mono = self._clock(), self._monotonic()
        require(type(wall) is int and type(mono) is int and wall > 0 and mono >= 0, 'ATTACHMENT_HOST_CLOCK_INVALID')
        require((self._last_clock is None or wall >= self._last_clock)
                and (self._last_mono is None or mono >= self._last_mono), 'ATTACHMENT_HOST_CLOCK_CHANGED')
        self._last_clock, self._last_mono = wall, mono
        require(self._deadline is None or (wall < self._deadline and mono < self._mono_deadline),
                'ATTACHMENT_HOST_TRANSFER_EXPIRED')
        return wall, mono

    @property
    def status(self):
        with self._mutex:
            return {'state': self._state, 'code': self._code, 'recovered_tasks': self._recovered,
                    'active': self._state == 'OPEN' and self._claim is not None,
                    'buffered_bytes': self._transfer.buffered_bytes if self._transfer else 0}

    def start_transfer(self, task_id, *, tab_id, document_id, target_url, observed_history_sha256):
        with self._mutex:
            try:
                require(self._state == 'OPEN' and self._claim is None, 'ATTACHMENT_HOST_BUSY_OR_CLOSED')
                self._time()
                self._claim = self.repository.claim(task_id, run_id=self.run_id, native_session=self.native_session,
                    tab_id=tab_id, document_id=document_id, target_url=target_url, observed_history_sha256=observed_history_sha256)
                self._transfer = self.repository.begin_transfer(self._claim)
                offer = self._transfer.offer
                wall, mono = self._time()
                require(offer['deadline_ms'] > wall, 'ATTACHMENT_HOST_TRANSFER_EXPIRED')
                self._deadline = offer['deadline_ms']
                self._mono_deadline = mono + self._deadline - wall
                return offer
            except Exception as exc:
                self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_HOST_START_FAILED')
                raise

    def request(self, request):
        with self._mutex:
            try:
                require(self._state == 'OPEN' and self._transfer is not None, 'ATTACHMENT_HOST_CLOSED')
                self._time()
                return self._transfer.request(request)
            except Exception as exc:
                self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_HOST_REQUEST_FAILED')
                raise

    def check(self):
        """Watchdog and deterministic checks share one serialized path."""
        with self._mutex:
            if self._state == 'OPEN':
                try:
                    self._time()
                    self.repository.check_host(self.run_id)
                    if self._transfer is not None:
                        self._transfer.check_active()
                except Exception as exc:
                    self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_HOST_MONITOR_FAILED')
            return self.status

    def _watch(self):
        try:
            while not self._stop.wait(self._interval):
                self.check()
        except Exception:
            with self._mutex:
                self._finish_locked('ATTACHMENT_HOST_MONITOR_FAILED')

    def _finish_locked(self, code):
        if self._state in ('CLOSED', 'FAILED'):
            return
        self._stop.set()
        self._state = 'CLOSED' if code == 'ATTACHMENT_HOST_DISCONNECTED' else 'FAILED'
        self._code = code
        try:
            if self._transfer is not None:
                self._transfer.cancel(code)
            elif self._claim is not None:
                self.repository.hold(self._claim, code)
        except Exception:
            # Memory has already been cleared by cancel, but SQLite might be
            # unavailable. A new locked session must recover the durable job.
            self._state, self._code = 'FAILED', 'ATTACHMENT_REVIEW_WRITE_FAILED'
        finally:
            try:
                self._process_lock.__exit__(None, None, None)
            finally:
                self._closed_event.set()

    def wait_closed(self, timeout=0):
        """Return only after cleanup/review attempt and lock release complete."""
        return self._closed_event.wait(timeout)

    def close(self):
        with self._mutex:
            self._finish_locked('ATTACHMENT_HOST_DISCONNECTED')
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join()

    def __exit__(self, *_):
        self.close()
