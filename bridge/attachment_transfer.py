"""Bounded attachment byte codec, deliberately not wired into the live Host.

Callers must authorize a frozen batch before construction and supply its trusted
context digest. An offer is an integrity commitment, not upload authorization.
This module reads no paths, database, credentials or network endpoints.
"""
import base64
import copy
import hashlib
import json
import re
import time
import unicodedata
import uuid

from .domain import BridgeError
from .attachment_formats import TXT, PDF, PNG, profile_info, validate_file
from .feishu_files import BATCH_LIMIT, FILE_COUNT, FILE_LIMIT, check_name, validate_text_file

CHUNK_BYTES = 16 * 1024
WIRE_FRAME_LIMIT = 32 * 1024
TRANSFER_TTL_MS = 30_000
FORMAT = 'attachment_bytes_v1'


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                      separators=(',', ':')).encode('utf-8')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class AttachmentTransfer:
    """One in-memory batch; sequential frames only, no resume or live I/O."""

    def __init__(self, files, *, context_id, deadline_ms, clock=None, profile=TXT):
        self._format = profile_info(profile)[3]
        self.clock = clock or (lambda: int(time.time() * 1000))
        self.state, self._seq, self._file_index, self._offset = 'NEW', 0, 0, 0
        self._data = []
        if not isinstance(context_id, str) or not re.fullmatch('[0-9a-f]{64}', context_id):
            raise BridgeError('TRANSFER_CONTEXT_INVALID')
        now = self.clock()
        if type(deadline_ms) is not int or not now < deadline_ms <= now + TRANSFER_TTL_MS:
            raise BridgeError('TRANSFER_DEADLINE_INVALID')
        if type(files) not in (list, tuple) or not 1 <= len(files) <= FILE_COUNT:
            raise BridgeError('TRANSFER_BATCH_INVALID')
        if profile != TXT and len(files) != 1:
            raise BridgeError('TRANSFER_BATCH_INVALID')
        descriptions, names, total = [], set(), 0
        for item in files:
            if type(item) not in (tuple, list) or len(item) != 2:
                raise BridgeError('TRANSFER_BATCH_INVALID')
            name, data = item
            check_name(name, profile=profile)
            key = unicodedata.normalize('NFKC', name).lower()
            if key in names:
                raise BridgeError('TRANSFER_DUPLICATE_NAME')
            names.add(key)
            mime = validate_file(name, data, profile=profile)
            total += len(data)
            if total > BATCH_LIMIT:
                raise BridgeError('TRANSFER_BATCH_TOO_LARGE')
            self._data.append(data)  # immutable original bytes, never converted
            dimensions = {}
            if profile == PNG:
                from .png_validator import inspect_png
                png = inspect_png(data)
                dimensions = {k: png[k] for k in ('width','height')}
            descriptions.append({'id': uuid.uuid4().hex, 'name': name, 'size': len(data),
                                 'sha256': sha256(data), 'mime': mime, **dimensions})
        self._manifest = {'files': descriptions, 'total_bytes': total, 'chunk_bytes': CHUNK_BYTES}
        self._offer = {'format': self._format, 'transfer_id': uuid.uuid4().hex,
                       'context_id': context_id, 'deadline_ms': deadline_ms,
                       'manifest_sha256': sha256(canonical(self._manifest))}

    @property
    def offer(self):
        return copy.deepcopy(self._offer)

    @property
    def buffered_bytes(self):
        return sum(map(len, self._data))

    def _frame(self, kind, **fields):
        frame = {'format': self._format, 'transfer_id': self._offer['transfer_id'],
                 'context_id': self._offer['context_id'], 'seq': self._seq, 'kind': kind, **fields}
        if len(canonical(frame)) > WIRE_FRAME_LIMIT:
            self._data.clear()
            self.state = 'FAILED'
            raise BridgeError('TRANSFER_FRAME_TOO_LARGE')
        self._seq += 1
        return frame

    def next_frame(self):
        if self.state == 'DONE':
            return None
        if self.state not in ('NEW', 'SENDING'):
            raise BridgeError('TRANSFER_CLOSED')
        if self.clock() >= self._offer['deadline_ms']:
            self._data.clear()
            self.state = 'EXPIRED'
            raise BridgeError('TRANSFER_EXPIRED')
        if self.state == 'NEW':
            self.state = 'SENDING'
            return self._frame('begin', deadline_ms=self._offer['deadline_ms'],
                               manifest=copy.deepcopy(self._manifest))
        if self._file_index < len(self._data):
            data = self._data[self._file_index]
            part = data[self._offset:self._offset + CHUNK_BYTES]
            frame = self._frame('chunk', file_id=self._manifest['files'][self._file_index]['id'],
                                offset=self._offset, size=len(part), sha256=sha256(part),
                                data=base64.b64encode(part).decode('ascii'))
            self._offset += len(part)
            if self._offset == len(data):
                self._file_index += 1
                self._offset = 0
            return frame
        frame = self._frame('end', manifest_sha256=self._offer['manifest_sha256'])
        self._data.clear()
        self.state = 'DONE'
        return frame

    def cancel(self):
        if self.state in ('DONE', 'CANCELLED', 'FAILED', 'EXPIRED'):
            return None
        self._data.clear()
        self.state = 'CANCELLED'
        return self._frame('abort', code='TRANSFER_CANCELLED')
