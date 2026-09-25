"""Small disk-backed attachment transport for the ordinary multi-user entry.

The authenticated caller owns authorization, queue leases and upstream upload.
This module accepts every content type without parsing or transforming content.
It checks byte counts, private storage ownership and sequential transport only;
``DONE`` does not mean that Poe accepted a file or answered the question.
"""
from __future__ import annotations

import base64
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import re
import stat
import threading
import uuid
from typing import BinaryIO

from .domain import BridgeError
from .native_protocol import MAX_FRAME

FILE_LIMIT = 30_000_000
FILE_COUNT = 5
BATCH_LIMIT = FILE_LIMIT * FILE_COUNT
# Unnegotiated clients retain the legacy size; the daily Host opts into 64KiB.
# Do not import obsolete content profiles or an in-memory batch implementation.
CHUNK_BYTES = 16 * 1024
MAX_CHUNK_BYTES = 64 * 1024
WIRE_FRAME_LIMIT = 96 * 1024
FORMAT = 'attachment_stream_v1'
_TOKEN = re.compile(r'[0-9a-f]{32}\Z')


def _text(value, limit, code, *, empty=False):
    if (not isinstance(value, str) or (not value and not empty)
            or any(ord(ch) < 32 for ch in value)):
        raise BridgeError(code)
    try:
        if len(value.encode('utf-8')) > limit:
            raise BridgeError(code)
    except UnicodeError:
        raise BridgeError(code) from None
    return value


def _size(value):
    if type(value) is not int or not 0 <= value <= FILE_LIMIT:
        raise BridgeError('ATTACHMENT_SIZE_REJECTED')
    return value


def _token(value):
    if not isinstance(value, str) or not _TOKEN.fullmatch(value):
        raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID')
    return value


def _linked(info):
    return stat.S_ISLNK(info.st_mode) or bool(
        getattr(info, 'st_file_attributes', 0)
        & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400))


@dataclass(frozen=True)
class TransferBinding:
    """Trusted application identity; conversation_id is an internal scope.

    A draft can receive files before a Feishu thread or queue task exists.
    freeze(task_id=...) binds that exact batch to a task without changing its
    user or conversation. Callers must not infer ownership from display names.
    """

    app_id: str
    tenant_key: str
    user_id: str
    chat_id: str
    conversation_id: str
    conversation_kind: str
    batch_id: str
    task_id: str | None = None

    def __post_init__(self):
        for key, value in asdict(self).items():
            if key == 'task_id' and value is None:
                continue
            _text(value, 256, 'ATTACHMENT_BINDING_INVALID')
        if self.conversation_kind not in ('draft', 'topic'):
            raise BridgeError('ATTACHMENT_BINDING_INVALID')


@dataclass(frozen=True)
class StoredAttachment:
    file_id: str
    name: str
    mime: str
    actual_size: int
    declared_size: int | None
    complete: bool = True

    def __post_init__(self):
        _token(self.file_id)
        # Metadata limits keep native frames bounded, not a file-type policy.
        # Even a path-looking display name is never used as a disk path.
        _text(self.name, 1024, 'ATTACHMENT_NAME_INVALID')
        _text(self.mime, 256, 'ATTACHMENT_MIME_INVALID', empty=True)
        _size(self.actual_size)
        if self.declared_size is not None:
            _size(self.declared_size)
            if self.declared_size != self.actual_size:
                raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
        if self.complete is not True:
            raise BridgeError('ATTACHMENT_NOT_READY')


class AttachmentSpool:
    """One private question batch under a service-owned local root.

    receive() and freeze() serialize per batch. Failed downloads remove only
    their own partial file. A frozen/active batch cannot be silently cleaned;
    the caller must cancel it explicitly, or finish/fail the active stream.
    No database, network, credentials or user-named paths are accessed here.
    """

    def __init__(self, root, binding: TransferBinding):
        self._initialize(root, binding)
        self._storage_id = uuid.uuid4().hex
        self._directory = self._root / self._storage_id
        self._directory.mkdir(mode=0o700)
        self._files: list[StoredAttachment] = []
        self.state = 'OPEN'

    def _initialize(self, root, binding):
        if not isinstance(binding, TransferBinding):
            raise BridgeError('ATTACHMENT_BINDING_INVALID')
        root = Path(root).absolute()
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = root.lstat()
        if _linked(info) or not stat.S_ISDIR(info.st_mode):
            raise BridgeError('ATTACHMENT_STORAGE_INVALID')
        self._root = root.resolve(strict=True)
        self._binding = binding
        self._lock = threading.RLock()

    @property
    def binding(self):
        return self._binding

    @property
    def files(self):
        with self._lock:
            return tuple(self._files)

    @property
    def total_bytes(self):
        with self._lock:
            return sum(item.actual_size for item in self._files)

    def _check_directory(self):
        try:
            for directory in (self._root, self._directory):
                info = directory.lstat()
                if _linked(info) or not stat.S_ISDIR(info.st_mode):
                    raise BridgeError('ATTACHMENT_STORAGE_INVALID')
            if self._directory.resolve(strict=True).parent != self._root:
                raise BridgeError('ATTACHMENT_STORAGE_INVALID')
        except OSError:
            raise BridgeError('ATTACHMENT_STORAGE_INVALID') from None

    def _path(self, file_id):
        self._check_directory()
        return self._directory / (_token(file_id) + '.bin')

    def file_path(self, file_id):
        """A trusted caller may persist a reference, not arbitrary path input."""
        with self._lock:
            if not any(item.file_id == file_id for item in self._files):
                raise BridgeError('ATTACHMENT_FILE_NOT_OWNED')
            return self._path(file_id)

    def _open_file(self, item):
        path = self._path(item.file_id)
        descriptor = None
        try:
            before = path.lstat()
            if _linked(before) or not stat.S_ISREG(before.st_mode):
                raise BridgeError('ATTACHMENT_STORAGE_INVALID')
            flags = os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0)
            descriptor = os.open(path, flags)
            actual = os.fstat(descriptor)
            if (not stat.S_ISREG(actual.st_mode) or _linked(actual)
                    or not os.path.samestat(before, actual)):
                raise BridgeError('ATTACHMENT_STORAGE_INVALID')
            if actual.st_size != item.actual_size:
                raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
            reader = os.fdopen(descriptor, 'rb', buffering=0)
            descriptor = None
            return reader
        except OSError:
            raise BridgeError('ATTACHMENT_READ_FAILED') from None
        finally:
            if descriptor is not None:
                os.close(descriptor)

    def receive(self, source: BinaryIO, *, name, mime='', declared_size=None, file_id=None):
        """Stream a download to disk; return only a fully closed, sized file.

        A mismatched declared length, read error, or sixth file does not remove
        other ready files. A zero-length attachment is permitted by the bridge.
        The service may persist a random file_id before reading and pass it
        here. It must come from trusted storage, never a user filename;
        exclusive creation still prevents overwriting an earlier file.
        """
        with self._lock:
            if self.state != 'OPEN':
                raise BridgeError('ATTACHMENT_BATCH_FROZEN')
            if len(self._files) >= FILE_COUNT:
                raise BridgeError('ATTACHMENT_COUNT_REJECTED')
            _text(name, 1024, 'ATTACHMENT_NAME_INVALID')
            _text(mime, 256, 'ATTACHMENT_MIME_INVALID', empty=True)
            if declared_size is not None:
                _size(declared_size)
            file_id = uuid.uuid4().hex if file_id is None else _token(file_id)
            if any(item.file_id == file_id for item in self._files):
                raise BridgeError('ATTACHMENT_FILE_ALREADY_REGISTERED')
            path = self._path(file_id)
            size = 0
            created = False
            try:
                with path.open('xb', buffering=0) as writer:
                    created = True
                    while True:
                        limit = min(CHUNK_BYTES, FILE_LIMIT - size + 1)
                        part = source.read(limit)
                        if not isinstance(part, bytes) or len(part) > limit:
                            raise BridgeError('ATTACHMENT_READ_INVALID')
                        if not part:
                            break
                        size += len(part)
                        if size > FILE_LIMIT:
                            raise BridgeError('ATTACHMENT_SIZE_REJECTED')
                        if declared_size is not None and size > declared_size:
                            raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
                        # An unbuffered FileIO write may be short. Complete only
                        # this bounded chunk before asking the source for more.
                        view = memoryview(part)
                        while view:
                            written = writer.write(view)
                            if not written:
                                raise BridgeError('ATTACHMENT_WRITE_FAILED')
                            view = view[written:]
                    if declared_size is not None and size != declared_size:
                        raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
                    os.fsync(writer.fileno())
                item = StoredAttachment(file_id, name, mime, size, declared_size)
                self._files.append(item)
                return item
            except Exception as exc:
                # This unique path was created by this call; never recurse or
                # delete another batch when a single download is unsuccessful.
                try:
                    if created:
                        path.unlink(missing_ok=True)
                except OSError:
                    raise BridgeError('ATTACHMENT_PARTIAL_CLEANUP_FAILED') from None
                if isinstance(exc, BridgeError):
                    raise
                raise BridgeError('ATTACHMENT_RECEIVE_FAILED') from None

    def remove(self, file_id):
        with self._lock:
            if self.state != 'OPEN':
                raise BridgeError('ATTACHMENT_BATCH_FROZEN')
            item = next((item for item in self._files if item.file_id == file_id), None)
            if item is None:
                raise BridgeError('ATTACHMENT_FILE_NOT_OWNED')
            self._path(file_id).unlink()
            self._files.remove(item)

    def freeze(self, *, task_id=None):
        with self._lock:
            if self.state != 'OPEN':
                raise BridgeError('ATTACHMENT_BATCH_FROZEN')
            if not 1 <= len(self._files) <= FILE_COUNT:
                raise BridgeError('ATTACHMENT_BATCH_EMPTY')
            if task_id is not None:
                if self._binding.task_id not in (None, task_id):
                    raise BridgeError('ATTACHMENT_BINDING_MISMATCH')
                binding = replace(self._binding, task_id=task_id)
            else:
                binding = self._binding
            if binding.task_id is None:
                raise BridgeError('ATTACHMENT_TASK_REQUIRED')
            for item in self._files:
                with self._open_file(item):
                    pass
            self._binding = binding
            self.state = 'FROZEN'
            return self.files

    def reference(self):
        """Completed-file metadata for the caller's existing draft/task store.

        There is no local manifest file or additional persistence framework.
        Neither an OS path nor file contents are encoded in this reference.
        OPEN references explicitly retain their editable state, including an
        empty draft. The original FROZEN reference shape remains unchanged.
        """
        with self._lock:
            if self.state not in ('OPEN', 'FROZEN'):
                raise BridgeError('ATTACHMENT_REFERENCE_UNAVAILABLE')
            reference = {'storage_id': self._storage_id, 'binding': asdict(self._binding),
                         'files': [asdict(item) for item in self._files]}
            if self.state == 'OPEN':
                reference['state'] = 'OPEN'
            return reference

    @classmethod
    def restore(cls, root, reference, *, binding, submission_state):
        """Reopen trusted draft/queued metadata after checking the database.

        Only known-not-submitted work is eligible. This cannot resume an old
        transfer, confirm an unknown submission or infer a different owner.
        The caller must use its persisted reference, never a client-supplied
        state override. A legacy reference without state is always FROZEN.
        """
        if submission_state != 'NOT_SUBMITTED':
            raise BridgeError('ATTACHMENT_SUBMISSION_NOT_SAFE')
        try:
            fields = {'storage_id', 'binding', 'files'}
            if (not isinstance(reference, dict)
                    or set(reference) not in (fields, fields | {'state'})):
                raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID')
            state = reference.get('state', 'FROZEN')
            if state not in ('OPEN', 'FROZEN'):
                raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID')
            stored_binding = TransferBinding(**reference['binding'])
            if stored_binding != binding or (state == 'FROZEN' and stored_binding.task_id is None):
                raise BridgeError('ATTACHMENT_BINDING_MISMATCH')
            entries = reference['files']
            minimum = 0 if state == 'OPEN' else 1
            if not isinstance(entries, list) or not minimum <= len(entries) <= FILE_COUNT:
                raise BridgeError('ATTACHMENT_COUNT_REJECTED')
            if any(not isinstance(entry, dict) or set(entry) != set(StoredAttachment.__dataclass_fields__)
                   for entry in entries):
                raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID')
            files = [StoredAttachment(**entry) for entry in entries]
            if len({item.file_id for item in files}) != len(files):
                raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID')
            self = cls.__new__(cls)
            self._initialize(root, stored_binding)
            self._storage_id = _token(reference['storage_id'])
            self._directory = self._root / self._storage_id
            self._files = files
            self.state = state
            self._check_directory()
            for item in files:
                with self._open_file(item):
                    pass
            return self
        except (TypeError, KeyError, AttributeError):
            raise BridgeError('ATTACHMENT_STORAGE_REFERENCE_INVALID') from None

    def cancel(self):
        with self._lock:
            if self.state == 'SENDING':
                raise BridgeError('ATTACHMENT_TRANSFER_ACTIVE')
            if self.state not in ('DONE', 'FAILED', 'CANCELLED', 'CLOSED'):
                self.state = 'CANCELLED'

    def cleanup(self):
        """Delete only registered files once the batch is no longer in use."""
        with self._lock:
            if self.state == 'CLOSED':
                return
            if self.state not in ('DONE', 'FAILED', 'CANCELLED'):
                raise BridgeError('ATTACHMENT_BATCH_IN_USE')
            self._check_directory()
            try:
                for item in self._files:
                    self._path(item.file_id).unlink(missing_ok=True)
                self._directory.rmdir()  # Never delete unregistered contents.
            except OSError:
                raise BridgeError('ATTACHMENT_CLEANUP_FAILED') from None
            self._files.clear()
            self.state = 'CLOSED'


class AttachmentStream:
    """A single sequential sender; at most one file and one chunk are open.

    Send each frame using native_protocol.write_message, then discard it.
    Do not collect the entire iterator in a list. The receiver must compare the
    begin binding against its active task and check sequence, offsets, sizes
    and end markers before attempting the upstream question.
    """

    def __init__(self, spool: AttachmentSpool, *, binding: TransferBinding, chunk_bytes=CHUNK_BYTES):
        if type(chunk_bytes) is not int or chunk_bytes not in (CHUNK_BYTES, MAX_CHUNK_BYTES):
            raise BridgeError('ATTACHMENT_CHUNK_LIMIT_INVALID')
        self.chunk_bytes = chunk_bytes
        if not isinstance(spool, AttachmentSpool):
            raise BridgeError('ATTACHMENT_STORAGE_INVALID')
        with spool._lock:
            if binding != spool.binding:
                raise BridgeError('ATTACHMENT_BINDING_MISMATCH')
            if spool.state != 'FROZEN':
                raise BridgeError('ATTACHMENT_NOT_READY')
            self._spool = spool
            self._files = spool.files
            self._task_id = binding.task_id
            self.transfer_id = uuid.uuid4().hex
            self._seq = self._index = self._offset = self.transferred_bytes = 0
            self._reader = None
            self._lock = threading.RLock()
            self.state = 'NEW'
            spool.state = 'SENDING'

    def _frame(self, kind, **fields):
        frame = {'format': FORMAT, 'transfer_id': self.transfer_id,
                 'task_id': self._task_id, 'seq': self._seq, 'kind': kind, **fields}
        raw = json.dumps(frame, ensure_ascii=False, allow_nan=False).encode('utf-8')
        if len(raw) > min(WIRE_FRAME_LIMIT, MAX_FRAME):
            raise BridgeError('ATTACHMENT_FRAME_TOO_LARGE')
        self._seq += 1
        return frame

    def _close_reader(self):
        if self._reader is not None:
            self._reader.close()
            self._reader = None

    def next_frame(self, *, limit=None):
        """Read the next current offset, limited to one bounded file chunk."""
        with self._lock:
            if self.state == 'DONE':
                return None
            if self.state not in ('NEW', 'SENDING'):
                raise BridgeError('ATTACHMENT_TRANSFER_CLOSED')
            limit = self.chunk_bytes if limit is None else limit
            if type(limit) is not int or not 1 <= limit <= self.chunk_bytes:
                raise BridgeError('ATTACHMENT_CHUNK_LIMIT_INVALID')
            try:
                if self.state == 'NEW':
                    frame = self._frame('begin', binding=asdict(self._spool.binding),
                                        files=[asdict(item) for item in self._files],
                                        total_bytes=self._spool.total_bytes, chunk_bytes=self.chunk_bytes)
                    self.state = 'SENDING'
                    return frame
                if self._index == len(self._files):
                    frame = self._frame('end', file_count=len(self._files),
                                        total_bytes=self.transferred_bytes, complete=True)
                    self.state = self._spool.state = 'DONE'
                    return frame
                item = self._files[self._index]
                if self._reader is None:
                    self._reader = self._spool._open_file(item)
                remaining = item.actual_size - self._offset
                if remaining:
                    part = self._reader.read(min(limit, remaining))
                    if not part or len(part) > min(limit, remaining):
                        raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
                    frame = self._frame('chunk', file_id=item.file_id, offset=self._offset,
                                        size=len(part), data=base64.b64encode(part).decode('ascii'))
                    self._offset += len(part)
                    self.transferred_bytes += len(part)
                    return frame
                if self._reader.read(1) or os.fstat(self._reader.fileno()).st_size != item.actual_size:
                    raise BridgeError('ATTACHMENT_SIZE_MISMATCH')
                self._close_reader()
                frame = self._frame('file_end', file_id=item.file_id,
                                    size=self._offset, complete=True)
                self._index += 1
                self._offset = 0
                return frame
            except Exception as exc:
                self._close_reader()
                self.state = self._spool.state = 'FAILED'
                if isinstance(exc, BridgeError):
                    raise
                raise BridgeError('ATTACHMENT_READ_FAILED') from None

    def cancel(self):
        with self._lock:
            if self.state in ('DONE', 'FAILED', 'CANCELLED'):
                return None
            self._close_reader()
            self.state = self._spool.state = 'CANCELLED'
            return self._frame('abort', code='ATTACHMENT_TRANSFER_CANCELLED',
                               total_bytes=self.transferred_bytes)
