"""Strict v5 preview, deliberately absent from native_host.main and Chrome UI."""
import ctypes
from ctypes import wintypes
import json
import math
import os
import re
import struct
import threading
import time

from .attachment_host_session import AttachmentHostSession
from .attachment_transfer import FORMAT, canonical
from .domain import BridgeError

LIMIT = 32768
MODE = 'attachment_repository_preview'
NONCE = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z')


def require(condition, code):
    if not condition: raise BridgeError(code)


def decode(raw, *, limit=LIMIT):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            require(key not in result, 'NATIVE_PREVIEW_DUPLICATE_KEY')
            result[key] = value
        return result
    try:
        require(type(raw) is bytes and 0 < len(raw) <= limit, 'NATIVE_PREVIEW_FRAME_TOO_LARGE')
        obj = json.loads(raw.decode('utf-8'), object_pairs_hook=unique,
                         parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
        require(type(obj) is dict, 'NATIVE_PREVIEW_MESSAGE_INVALID')
        canonical(obj)  # reject unpaired surrogates before any action
        return obj
    except BridgeError: raise
    except (ValueError, TypeError, UnicodeError, RecursionError):
        raise BridgeError('NATIVE_PREVIEW_JSON_INVALID') from None


class AttachmentPreviewProtocol:
    def __init__(self, repository):
        self.repository, self.host = repository, None
        self.closed, self.sequence, self.nonces = False, 0, set()
        self._task_id = None

    def interrupted(self):
        return self.closed or (self.host is not None and self.host.wait_closed(0))

    def respond(self, obj):
        try:
            require(not self.interrupted() and type(obj) is dict, 'NATIVE_PREVIEW_CLOSED')
            action = obj.get('action')
            extras = {'hello': {'capabilities'},
                'start': {'task_id', 'tab_id', 'document_id', 'target_url', 'history_sha256'},
                'frame': {'task_id', 'transfer_id', 'context_id', 'tab_id', 'document_id', 'frame_seq'},
                'status': set(), 'cancel': {'task_id'}}
            require(type(action) is str and action in extras, 'NATIVE_PREVIEW_ACTION_INVALID')
            fields = {'v', 'action', 'seq', 'nonce'} | extras[action] | (set() if action == 'hello' else {'session', 'run_id'})
            require(set(obj) == fields and type(obj['v']) is int and obj['v'] == 5,
                    'NATIVE_PREVIEW_MESSAGE_INVALID')
            require(type(obj['seq']) is int and obj['seq'] == self.sequence + 1 and obj['seq'] <= 64,
                    'NATIVE_PREVIEW_SEQUENCE_INVALID')
            require(type(obj['nonce']) is str and NONCE.fullmatch(obj['nonce']) and obj['nonce'] not in self.nonces,
                    'NATIVE_PREVIEW_NONCE_INVALID')
            require(len(canonical(obj)) <= LIMIT, 'NATIVE_PREVIEW_FRAME_TOO_LARGE')
            if action == 'hello':
                require(self.host is None and self.sequence == 0 and obj['capabilities'] == [FORMAT],
                        'NATIVE_PREVIEW_HELLO_INVALID')
                self.host = AttachmentHostSession(self.repository)
                self.host.__enter__()
                value = {'session': self.host.native_session, 'run_id': self.host.run_id, 'capabilities': [FORMAT]}
            else:
                require(self.host is not None and obj['session'] == self.host.native_session and obj['run_id'] == self.host.run_id,
                        'NATIVE_PREVIEW_SESSION_INVALID')
                if action == 'start':
                    offer = self.host.start_transfer(obj['task_id'], tab_id=obj['tab_id'], document_id=obj['document_id'],
                        target_url=obj['target_url'], observed_history_sha256=obj['history_sha256'])
                    self._task_id = obj['task_id']
                    value = {'offer': offer}
                elif action == 'frame':
                    require(self._task_id is not None and obj['task_id'] == self._task_id, 'NATIVE_PREVIEW_TASK_INVALID')
                    value = {'frame': self.host.request({'transfer_id': obj['transfer_id'], 'context_id': obj['context_id'],
                        'tab_id': obj['tab_id'], 'document_id': obj['document_id'], 'seq': obj['frame_seq']})}
                elif action == 'status':
                    value = {'status': self.host.check()}
                    require(value['status']['state'] == 'OPEN', 'NATIVE_PREVIEW_HOST_STOPPED')
                else:
                    require(self._task_id is not None and obj['task_id'] == self._task_id, 'NATIVE_PREVIEW_TASK_INVALID')
                    self.close()
                    value = {'cancelled': True}
            self.sequence = obj['seq']; self.nonces.add(obj['nonce'])
            return {'v': 5, 'ok': True, 'mode': MODE, 'poe_send_enabled': False,
                    'nonce': obj['nonce'], 'seq': obj['seq'], **value}
        except Exception:
            self.close()
            raise

    def close(self):
        self.closed = True
        if self.host is not None: self.host.close()


class CancellablePipeIO:
    """Windows stdio pipes only; cancel and join each owned I/O worker.

    Uses CancelSynchronousIo on a handle opened by that worker for itself. Never
    enumerates threads or cancels an unrelated process. Borrowed FDs stay open.
    """
    def __init__(self, input_fd, output_fd, *, read_timeout=30, write_timeout=3, frame_limit=LIMIT):
        require(os.name == 'nt', 'NATIVE_PREVIEW_WINDOWS_REQUIRED')
        require(all(type(v) in (int, float) and math.isfinite(v) and 0.05 <= v <= 30 for v in (read_timeout, write_timeout)),
                'NATIVE_PREVIEW_TIMEOUT_INVALID')
        require(type(input_fd) is int and type(output_fd) is int and input_fd != output_fd,
                'NATIVE_PREVIEW_PIPE_REQUIRED')
        require(type(frame_limit) is int and LIMIT <= frame_limit <= 768*1024, 'NATIVE_PREVIEW_FRAME_LIMIT_INVALID')
        self.frame_limit = frame_limit
        import msvcrt
        self.api = ctypes.WinDLL('kernel32', use_last_error=True)
        self.api.GetFileType.argtypes = [wintypes.HANDLE]; self.api.GetFileType.restype = wintypes.DWORD
        self.api.OpenThread.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]; self.api.OpenThread.restype = wintypes.HANDLE
        self.api.CancelSynchronousIo.argtypes = [wintypes.HANDLE]; self.api.CancelSynchronousIo.restype = wintypes.BOOL
        self.api.CloseHandle.argtypes = [wintypes.HANDLE]; self.api.CloseHandle.restype = wintypes.BOOL
        for fd in (input_fd, output_fd):
            require(self.api.GetFileType(msvcrt.get_osfhandle(fd)) == 3, 'NATIVE_PREVIEW_PIPE_REQUIRED')
            msvcrt.setmode(fd, os.O_BINARY)
        self.input_fd, self.output_fd = input_fd, output_fd
        self.read_timeout, self.write_timeout = read_timeout, write_timeout
        self._busy = threading.Lock()

    def _run(self, work, timeout, stopped):
        require(self._busy.acquire(blocking=False), 'NATIVE_PREVIEW_IO_BUSY')
        done, cancel = threading.Event(), threading.Event()
        box = {}
        def worker():
            try:
                box['handle'] = self.api.OpenThread(0x0001, False, threading.get_native_id())  # own THREAD_TERMINATE right
                require(box['handle'], 'NATIVE_PREVIEW_IO_THREAD_FAILED')
                box['value'] = work(cancel)
            except Exception as exc:
                box['error'] = exc.code if isinstance(exc, BridgeError) else 'NATIVE_PREVIEW_PIPE_FAILED'
            finally:
                done.set()
        thread = threading.Thread(target=worker, name='attachment-preview-io', daemon=True)
        deadline = time.monotonic() + timeout
        cause = None
        def cancel_worker():
            cancel.set()
            cancel_deadline = time.monotonic() + 2
            while thread.is_alive() and time.monotonic() < cancel_deadline:
                handle = box.get('handle')
                if handle: self.api.CancelSynchronousIo(handle)
                thread.join(0.02)
            return not thread.is_alive()
        try:
            thread.start()
            while not done.wait(0.02):
                if stopped(): cause = 'NATIVE_PREVIEW_IO_STOPPED'; break
                if time.monotonic() >= deadline: cause = 'NATIVE_PREVIEW_IO_TIMEOUT'; break
            if cause is None:
                if stopped(): cause = 'NATIVE_PREVIEW_IO_STOPPED'
                elif time.monotonic() >= deadline: cause = 'NATIVE_PREVIEW_IO_TIMEOUT'
            if cause is not None:
                # Cancellation can race the next read/write. Recheck until the
                # owned worker exits; API success alone is not completion.
                require(cancel_worker(), 'NATIVE_PREVIEW_IO_CANCEL_FAILED')
                raise BridgeError(cause)
            thread.join()
            if 'error' in box: raise BridgeError(box['error'])
            return box.get('value')
        finally:
            try:
                if thread.is_alive(): require(cancel_worker(), 'NATIVE_PREVIEW_IO_CANCEL_FAILED')
                if box.get('handle'): self.api.CloseHandle(box['handle'])
            finally:
                self._busy.release()

    def read(self, stopped=lambda: False):
        def work(cancel):
            def exact(count, *, eof=False):
                parts, remaining = [], count
                while remaining:
                    require(not cancel.is_set(), 'NATIVE_PREVIEW_IO_STOPPED')
                    data = os.read(self.input_fd, remaining)
                    if not data and eof and not parts: return None
                    require(bool(data), 'NATIVE_PREVIEW_TRUNCATED_FRAME')
                    parts.append(data); remaining -= len(data)
                return b''.join(parts)
            header = exact(4, eof=True)
            if header is None: return None
            size = struct.unpack('=I', header)[0]
            require(0 < size <= self.frame_limit, 'NATIVE_PREVIEW_FRAME_TOO_LARGE')
            return decode(exact(size),limit=self.frame_limit)
        return self._run(work, self.read_timeout, stopped)

    def write(self, obj, stopped=lambda: False):
        try: raw = canonical(obj)
        except (ValueError, TypeError, UnicodeError, RecursionError):
            raise BridgeError('NATIVE_PREVIEW_JSON_INVALID') from None
        require(0 < len(raw) <= self.frame_limit, 'NATIVE_PREVIEW_FRAME_TOO_LARGE')
        frame = struct.pack('=I', len(raw)) + raw
        def work(cancel):
            offset = 0
            while offset < len(frame):
                require(not cancel.is_set(), 'NATIVE_PREVIEW_IO_STOPPED')
                count = os.write(self.output_fd, frame[offset:])
                require(count > 0, 'NATIVE_PREVIEW_PIPE_FAILED')
                offset += count
        self._run(work, self.write_timeout, stopped)


def serve_preview(repository, transport):
    """One owned preview port; errors close it, never retry a frame or job."""
    protocol = AttachmentPreviewProtocol(repository)
    stage = 'read'
    try:
        while not protocol.closed:
            stage = 'read'
            obj = transport.read(protocol.interrupted)
            if obj is None: return 0
            stage = 'respond'
            reply = protocol.respond(obj)
            stage = 'write'
            transport.write(reply, (lambda: False) if protocol.closed else protocol.interrupted)
        return 0
    except Exception as exc:
        protocol.close()
        if stage != 'write':
            code = exc.code if isinstance(exc, BridgeError) else 'NATIVE_PREVIEW_FAILED'
            try:
                transport.write({'v': 5, 'ok': False, 'mode': MODE, 'poe_send_enabled': False, 'code': code})
            except Exception: pass
        return 2
    finally:
        protocol.close()
