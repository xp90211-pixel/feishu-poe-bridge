"""Bounded video Native session, behind a guarded project entry.

The fixed server entry supplies VideoNativeTarget and checks source/control
identity for each action. This module cannot create gateway health, initialize video
storage, grant a budget, navigate a browser, or verify video completion.
"""
import math
import threading
import time
import uuid

from .domain import BridgeError
from .lock import ProcessLock
from .poe_video_host import VideoHost
from .poe_video_records import require
from .poe_video_request import CAPABILITY, MAX_SAFE_INTEGER
from .poe_video_service import MODE
from . import poe_video_wire as wire

HEALTH_KEY = 'poe_video_gateway'
HEALTH_FORMAT = 'poe_video_gateway_health_v1'
HEALTH_TTL_SECONDS = 5


class VideoNativeSession:
    def __init__(self, store, owner, target, origin, *, clock=time.time, monotonic=time.monotonic,
                 poll_interval=0.25, authority_validator=None):
        self._target_data = wire.target_data(target)
        require(type(origin) is str and origin == 'chrome-extension://' + target.extension_id + '/',
                'POE_VIDEO_NATIVE_ORIGIN_MISMATCH')
        require(type(poll_interval) in (int, float) and math.isfinite(poll_interval)
                and 0.02 <= poll_interval <= 1, 'POE_VIDEO_NATIVE_INTERVAL_INVALID')
        require(authority_validator is None or callable(authority_validator), 'POE_VIDEO_NATIVE_AUTHORITY_INVALID')
        self._authority = authority_validator
        self.store, self.owner, self.target = store, owner, target
        self._clock, self._mono, self._interval = clock, monotonic, poll_interval
        self._mutex, self._stop = threading.RLock(), threading.Event()
        self._lock = ProcessLock(store._root / '.local/browser-executor.lock')
        self._locked, self._thread, self._host = False, None, None
        self._lease, self._request, self.native_session = None, None, None
        self._claim_attempted = False
        self._seq, self._seen = 1, set()
        self._wall, self._monotonic, self._health_updated = None, None, None
        self._deadline, self._mono_deadline = None, None
        self._state, self._code, self._task_state = 'NEW', 'NOT_CONNECTED', None
        self._cleanup = 'NOT_REQUESTED'
        self._completion_verified = False

    def _time(self):
        wall, mono = self._clock(), self._mono()
        require(all(type(x) in (int, float) and math.isfinite(x) and 0 <= x <= MAX_SAFE_INTEGER
                    for x in (wall, mono)), 'POE_VIDEO_NATIVE_CLOCK_INVALID')
        require((self._wall is None or wall >= self._wall) and (self._monotonic is None or mono >= self._monotonic),
                'POE_VIDEO_NATIVE_CLOCK_REGRESSED')
        self._wall, self._monotonic = wall, mono
        require(self._deadline is None or (wall < self._deadline and mono < self._mono_deadline),
                'POE_VIDEO_NATIVE_EXPIRED')
        return wall, mono

    def _context(self, *, opening=False):
        wall, mono = self._time()
        self._host._lock()
        with self.store.transaction() as c:
            row = c.execute("SELECT CASE WHEN typeof(value)='text' AND length(CAST(value AS BLOB))<=8192 "
                            'THEN value ELSE NULL END FROM runtime_health WHERE key=?', (HEALTH_KEY,)).fetchone()
            require(row is not None and type(row[0]) is str, 'POE_VIDEO_GATEWAY_REQUIRED')
            health = wire.decode(row[0].encode('utf-8'))
            fields = set(self._target_data) | {'format', 'scope', 'mode', 'capability', 'connected', 'state', 'updated_at_ms'}
            wire.shape(health, fields, 'POE_VIDEO_GATEWAY_CHANGED')
            require(all(type(health[k]) is type(v) and health[k] == v for k, v in self._target_data.items())
                    and health['format'] == HEALTH_FORMAT and health['scope'] == self.owner.key()
                    and health['mode'] == MODE and health['capability'] == CAPABILITY
                    and health['connected'] is True and health['state'] == 'RUNNING', 'POE_VIDEO_GATEWAY_CHANGED')
            updated = health['updated_at_ms']
            require(type(updated) is int and 0 <= updated <= int(wall * 1000)
                    and wall - updated / 1000 < HEALTH_TTL_SECONDS
                    and (self._health_updated is None or updated >= self._health_updated), 'POE_VIDEO_GATEWAY_STALE')
            job = self._host.records.require_job(c, self.target.task_id)
            require(job['grant_id'] == self.target.grant_id and job['request']['request_sha256'] == self.target.request_sha256,
                    'POE_VIDEO_NATIVE_TARGET_MISMATCH')
            grant = self._host.records.find(c, 'grant', id=self.target.grant_id)
            require(grant is not None and grant['case_id'] == self.target.case_id, 'POE_VIDEO_NATIVE_TARGET_MISMATCH')
            if opening:
                require(job['phase'] == 'QUEUED' and self._host.records.find(c, 'execution', task_id=self.target.task_id) is None,
                        'POE_VIDEO_NATIVE_RECONNECT_REJECTED')
            else:
                self._host._bound(c, self.target.task_id, self._lease,
                    phases={'CLAIMED', 'PREPARED', 'SUBMIT_INTENT', 'SUBMITTED'}, live=False)
                self._host._grant(c, job, now=wall, cost=False)
            self._health_updated = updated
        return wall, mono

    def _open(self):
        require(self._state == 'NEW', 'POE_VIDEO_NATIVE_RECONNECT_REJECTED')
        self._lock.__enter__(); self._locked = True
        self._host = VideoHost(self.store, self.owner, executor_lock=self._lock, clock=self._clock)
        self._context(opening=True)
        self._claim_attempted = True
        result = self._host.claim(self.target.task_id)
        if result['job'] is None: self._claim_attempted = False
        require(result['job'] is not None, 'POE_VIDEO_NATIVE_TASK_BUSY')
        job = result['job']; self._lease, self._request = job['lease'], job['request']
        wall, mono = self._time()
        self._deadline = job['deadline_ms'] / 1000
        self._mono_deadline = mono + self._deadline - wall
        self.native_session = uuid.uuid4().hex
        self._state, self._code, self._task_state = 'OPEN', 'POE_VIDEO_NATIVE_READY', 'RUNNING'
        self._context()
        self._thread = threading.Thread(target=self._watch, name='poe-video-native-watchdog', daemon=True)
        self._thread.start()
        return {'state': 'CLAIMED', 'request': self._request, 'request_json': wire.frozen_request_json(self._request),
                'generation': job['generation'],
                'target_url': job['target_url'], 'tab_id': self.target.tab_id, 'document_id': self.target.document_id,
                'deadline_ms': job['deadline_ms'], 'video_submission_allowed': False}

    def _finish(self, code, *, failed=True):
        if self._state in ('CLOSED', 'FAILED'): return
        self._stop.set()
        self._state, self._code = ('FAILED' if failed else 'CLOSED'), code
        self._cleanup = 'CONFIRMED'
        try:
            if self._claim_attempted and self._lease is None:
                with self.store.transaction() as c:
                    execution = self._host.records.find(c, 'execution', task_id=self.target.task_id)
                if execution is not None:
                    # Claim committed but its return was lost. Do not invent a
                    # lease or retry; leave it for explicit locked recovery.
                    self._cleanup = 'CLAIM_RESULT_UNCONFIRMED'
            if self._lease is not None:
                with self.store.transaction() as c:
                    job = self._host.records.require_job(c, self.target.task_id)
                    row = c.execute('SELECT state,lease FROM tasks WHERE id=?', (self.target.task_id,)).fetchone()
                    require(row is not None and row['lease'] == self._lease, 'POE_VIDEO_EXECUTION_CHANGED')
                    self._task_state = row['state']
                if self._task_state == 'RUNNING':
                    result = self._host.fail(self.target.task_id, self._lease, code)
                    self._task_state = result['state']
        except Exception:
            # Keep the first cause. A later locked recovery must inspect the
            # original durable stage if this cleanup write could not complete.
            self._cleanup = 'REVIEW_WRITE_FAILED'
        finally:
            if self._locked:
                self._lock.__exit__(None, None, None); self._locked = False

    @property
    def status(self):
        with self._mutex:
            return {'state': self._state, 'code': self._code, 'task_state': self._task_state,
                    'cleanup': self._cleanup, 'active': self._state == 'OPEN',
                    'video_submission_allowed': False, 'automatic_retry': False,
                    'video_completion_verified': self._completion_verified}

    @property
    def closed(self):
        with self._mutex: return self._state in ('CLOSED', 'FAILED')

    def interrupted(self):
        with self._mutex:
            if self._state == 'OPEN':
                try: self._context()
                except Exception as exc:
                    self._finish(exc.code if isinstance(exc, BridgeError) else 'POE_VIDEO_NATIVE_MONITOR_FAILED')
            return self.closed

    def _watch(self):
        try:
            while not self._stop.wait(self._interval):
                if self.interrupted(): return
        except Exception:
            with self._mutex: self._finish('POE_VIDEO_NATIVE_MONITOR_FAILED')

    def respond(self, value):
        with self._mutex:
            try:
                require(not self.closed, 'POE_VIDEO_NATIVE_CLOSED')
                wire.check_frame(value, self.target, seq=self._seq, native_session=self.native_session, seen=self._seen)
                if self._authority is not None: self._authority(opening=self._state=='NEW')
                self._seq += 1; self._seen.add(value['nonce'])
                action = value['action']
                if action == 'hello':
                    result = self._open()
                else:
                    self._context()
                    if action == 'stop':
                        self._finish('POE_VIDEO_NATIVE_STOPPED', failed=False)
                        result = self.status
                    else:
                        observed = wire.observation(action, value['payload']['observation'], self._request, self.target)
                        args = [self.target.task_id, self._lease]
                        if action == 'submitted': args.append(value['payload']['permit'])
                        result = getattr(self._host, {'prepare':'prepare', 'submit_intent':'submit_intent',
                            'submitted':'submitted', 'observe':'observe'}[action])(*args, observed)
                        if result.get('state') == 'COMPLETED':
                            require(action == 'observe' and result.get('code') == 'POE_VIDEO_COMPLETED'
                                    and result.get('video_completion_verified') is True
                                    and result.get('already_committed') is False, 'POE_VIDEO_COMPLETION_ACK_UNCONFIRMED')
                            with self.store.transaction() as c:
                                job = self._host.records.require_job(c, self.target.task_id)
                                record = self._host.records._check_completion(c, job)
                                require(result['outbox_id'] == record['outbox_id'] and result['page_url'] == record['chat_url'],
                                        'POE_VIDEO_COMPLETION_ACK_UNCONFIRMED')
                            self._finish('POE_VIDEO_COMPLETED', failed=False)
                            require(self._task_state == 'SUCCEEDED' and self._cleanup == 'CONFIRMED',
                                    'POE_VIDEO_COMPLETION_ACK_UNCONFIRMED')
                            self._completion_verified = True
                        elif result.get('state') in ('NEEDS_REVIEW', 'CANCELLED'):
                            self._finish(result['code'])
                        else: self._context()
                if self._authority is not None and not self.closed: self._authority(opening=False)
                return {'v': wire.VERSION, 'mode': MODE, 'capability': CAPABILITY, 'ok': self._state != 'FAILED',
                        'nonce': value['nonce'], 'seq': value['seq'], 'native_session': self.native_session,
                        'video_submission_allowed': action == 'submit_intent' and not self.closed,
                        'file_selection_enabled': False, 'automatic_retry': False,
                        'video_completion_verified': self._completion_verified, 'result': result}
            except Exception as exc:
                self._finish(exc.code if isinstance(exc, BridgeError) else 'POE_VIDEO_NATIVE_FAILED')
                raise

    def close(self, code='POE_VIDEO_NATIVE_DISCONNECTED'):
        with self._mutex: self._finish(code, failed=code != 'POE_VIDEO_NATIVE_DISCONNECTED')
        if self._thread is not None and self._thread is not threading.current_thread(): self._thread.join()


def serve_video(session, transport):
    """Owned session, bounded transport. Never retry or append to a partial write."""
    require(type(session) is VideoNativeSession, 'POE_VIDEO_NATIVE_SESSION_REQUIRED')
    stage = 'read'
    try:
        while not session.closed:
            stage = 'read'
            value = transport.read(session.interrupted)
            if value is None: return 0
            stage = 'respond'
            response = session.respond(value)
            stage = 'write'
            transport.write(response, (lambda: False) if session.closed else session.interrupted)
        return 0
    except Exception as exc:
        code = exc.code if isinstance(exc, BridgeError) else 'POE_VIDEO_NATIVE_FAILED'
        session.close(code)
        if stage != 'write':
            try:
                transport.write({'v': wire.VERSION, 'mode': MODE, 'ok': False, 'code': session.status['code'],
                    'video_submission_allowed': False, 'file_selection_enabled': False, 'automatic_retry': False})
            except Exception: pass
        return 2
    finally:
        session.close()


def serve_video_pipe(session, input_fd, output_fd):
    """Reuse the existing 32 KiB Windows framing and owned I/O cancellation."""
    from .attachment_native_preview import CancellablePipeIO
    try:
        transport = CancellablePipeIO(input_fd, output_fd, read_timeout=25, write_timeout=3)
        return serve_video(session, transport)
    finally:
        session.close()
