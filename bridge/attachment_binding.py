"""Host-side attachment transfer guard, not connected to the live Native entry.

The authority provider is trusted application code, never a browser payload.
It must read durable grants/task state and validate the owner in one transaction.
This module checks those assertions and their frozen binding; it cannot issue,
consume or persist a grant. Local SEALED confirmation alone is not authority.
"""
import copy
import re
import threading
import time
import unicodedata

from .attachment_transfer import AttachmentTransfer, TRANSFER_TTL_MS, canonical, sha256
from .domain import BridgeError
from .attachment_formats import TXT, PDF, manifest_profile, profile_info, validate_file
from .feishu_files import BATCH_LIMIT, FILE_COUNT, FILE_LIMIT, check_name, validate_text_file
from .poe_parameters import values_valid, version_valid
from .poe_test import BOT, CHAT, DOCUMENT, ENTRY
from .poe_text import QUESTION_LIMIT, text_valid

MAX_INT = 2**53 - 1
MANIFEST_FIELDS = {'mode', 'draft_id', 'scope', 'session_id', 'bot_id', 'version',
                   'parameter_version', 'parameters', 'question', 'files',
                   'conversion', 'poe_upload_enabled'}
FILE_FIELDS = {'id', 'name', 'size', 'sha256', 'mime', 'source_message_id'}
BINDING_FIELDS = {'mode', 'scope', 'text_grant_id', 'text_policy_sha256', 'upload_grant_id',
                  'sealed_manifest_sha256', 'task_id', 'lease', 'run_id', 'native_session',
                  'tab_id', 'document_id', 'target_url', 'history_sha256',
                  'policy_expires_ms', 'upload_expires_ms', 'lease_expires_ms'}
AUTHORITY_FIELDS = {'binding', 'gateway_ready', 'heartbeat_ms', 'owner_authorized',
                    'upload_authorized', 'grant_consumed', 'batch_state', 'task_state',
                    'execution_phase', 'cancelled'}
REQUEST_FIELDS = {'transfer_id', 'context_id', 'tab_id', 'document_id', 'seq'}


def _require(condition, code):
    if not condition:
        raise BridgeError(code)


def _hex(value, length):
    return type(value) is str and re.fullmatch('[0-9a-f]{' + str(length) + '}', value) is not None


def _integer(value, minimum=1, maximum=MAX_INT):
    return type(value) is int and minimum <= value <= maximum


class FrozenAttachmentBatch:
    """Validated copy of the existing local-only manifest, without file bytes."""

    def __init__(self, manifest, *, confirmed_at_ms, expires_at_ms):
        code = 'TRANSFER_SEALED_BATCH_INVALID'
        _require(type(manifest) is dict and set(manifest) == MANIFEST_FIELDS, code)
        self.profile = manifest_profile(manifest['mode'])
        _require(manifest['conversion'] == 'none' and manifest['poe_upload_enabled'] is False
                 and manifest['bot_id'] == BOT, code)
        _require(_hex(manifest['draft_id'], 32) and _hex(manifest['session_id'], 32)
                 and _hex(manifest['scope'], 64), code)
        _require(version_valid(manifest['version']) and version_valid(manifest['parameter_version'])
                 and values_valid(manifest['parameters']) and text_valid(manifest['question'], QUESTION_LIMIT), code)
        _require(_integer(confirmed_at_ms) and _integer(expires_at_ms)
                 and confirmed_at_ms < expires_at_ms <= confirmed_at_ms + 1_800_000, code)
        files = manifest['files']
        _require(type(files) is list and 1 <= len(files) <= FILE_COUNT, code)
        _require(self.profile == TXT or len(files) == 1, code)
        names, ids, sources, total = set(), set(), set(), 0
        for item in files:
            _require(type(item) is dict and set(item) == FILE_FIELDS, code)
            check_name(item['name'], profile=self.profile)
            name = unicodedata.normalize('NFKC', item['name']).casefold()
            _require(_hex(item['id'], 32) and _hex(item['sha256'], 64)
                     and item['mime'] == profile_info(self.profile)[0] and _integer(item['size'], maximum=FILE_LIMIT), code)
            source = item['source_message_id']
            _require(type(source) is str and re.fullmatch('[A-Za-z0-9_-]{1,256}', source), code)
            _require(name not in names and item['id'] not in ids and source not in sources, code)
            names.add(name); ids.add(item['id']); sources.add(source)
            total += item['size']
        _require(total <= BATCH_LIMIT, code)
        self._manifest_bytes = canonical(manifest)
        self._manifest = copy.deepcopy(manifest)
        self._confirmed_at_ms, self._expires_at_ms = confirmed_at_ms, expires_at_ms

    @property
    def manifest(self):
        return copy.deepcopy(self._manifest)

    @property
    def manifest_sha256(self):
        return sha256(self._manifest_bytes)

    @property
    def confirmed_at_ms(self):
        return self._confirmed_at_ms

    @property
    def expires_at_ms(self):
        return self._expires_at_ms


class GuardedAttachmentTransfer:
    """One transfer, with trusted authority refreshed before every emitted frame.

    Callbacks may access only the already-authorized batch. ``read_file`` takes
    an opaque file ID, never a caller-selected path. The future repository adapter
    must enforce safe cache paths and durable one-use grant/task transitions.
    Every failure is terminal; constructing another object is not a retry permit.
    """

    def __init__(self, batch, *, load_authority, read_file, clock=None, monotonic=None):
        _require(type(batch) is FrozenAttachmentBatch, 'TRANSFER_SEALED_BATCH_INVALID')
        _require(callable(load_authority) and callable(read_file), 'TRANSFER_PROVIDER_REQUIRED')
        self._batch = FrozenAttachmentBatch(batch.manifest, confirmed_at_ms=batch.confirmed_at_ms,
                                           expires_at_ms=batch.expires_at_ms)
        self._load_authority = load_authority
        self._clock = clock or (lambda: int(time.time() * 1000))
        self._monotonic = monotonic or (lambda: int(time.monotonic() * 1000))
        self._lock = threading.RLock()
        self._busy, self._transfer, self._binding = False, None, None
        self._last_now = self._last_monotonic = None
        self._monotonic_deadline = None
        self._seq, self._state = 0, 'OPENING'
        now = self._time()
        _require(self._batch.confirmed_at_ms <= now < self._batch.expires_at_ms, 'TRANSFER_BATCH_EXPIRED')
        self._refresh()
        now = self._last_now
        deadline = min(now + TRANSFER_TTL_MS, self._batch.expires_at_ms,
                       *(self._binding[k] for k in ('policy_expires_ms', 'upload_expires_ms', 'lease_expires_ms')))
        self._monotonic_deadline = self._last_monotonic + deadline - now
        self._deadline_ms = deadline
        files = []
        try:
            for item in self._batch.manifest['files']:
                self._refresh()
                try:
                    data = read_file(item['id'])
                except Exception:
                    raise BridgeError('TRANSFER_SOURCE_UNAVAILABLE') from None
                validate_file(item['name'], data, profile=self._batch.profile)
                _require(len(data) == item['size'] and sha256(data) == item['sha256'], 'TRANSFER_SOURCE_CHANGED')
                files.append((item['name'], data))
            self._refresh()
            context_id = sha256(canonical({'format': 'attachment_host_binding_v1',
                'binding': self._binding, 'batch_confirmed_at_ms': self._batch.confirmed_at_ms,
                'batch_expires_at_ms': self._batch.expires_at_ms}))
            self._transfer = AttachmentTransfer(files, context_id=context_id,
                                                 deadline_ms=deadline, clock=self._time, profile=self._batch.profile)
            self._state = 'READY'
        except Exception:
            self._close('FAILED')
            raise
        finally:
            files.clear()

    def _time(self):
        now, elapsed = self._clock(), self._monotonic()
        _require(_integer(now) and _integer(elapsed, minimum=0), 'TRANSFER_CLOCK_INVALID')
        _require((self._last_now is None or now >= self._last_now)
                 and (self._last_monotonic is None or elapsed >= self._last_monotonic), 'TRANSFER_CLOCK_CHANGED')
        self._last_now, self._last_monotonic = now, elapsed
        _require(self._monotonic_deadline is None or elapsed < self._monotonic_deadline, 'TRANSFER_EXPIRED')
        return now

    def _refresh(self):
        self._time()
        try:
            current = self._load_authority()
        except Exception:
            raise BridgeError('TRANSFER_AUTHORITY_UNAVAILABLE') from None
        # A slow provider must not validate an old heartbeat against the time
        # before its I/O. The sender also checks the deadline immediately before
        # constructing a byte frame.
        now = self._time()
        code = 'TRANSFER_AUTHORITY_REJECTED'
        _require(type(current) is dict and set(current) == AUTHORITY_FIELDS, code)
        _require(all(current[k] is True for k in ('gateway_ready', 'owner_authorized', 'upload_authorized', 'grant_consumed'))
                 and current['cancelled'] is False and current['batch_state'] == 'SEALED'
                 and current['task_state'] == 'RUNNING' and current['execution_phase'] == 'ATTACHMENT_TRANSFER', code)
        _require(_integer(current['heartbeat_ms']) and 0 <= now - current['heartbeat_ms'] < 15_000, 'TRANSFER_GATEWAY_STALE')
        binding = current['binding']
        _require(type(binding) is dict and set(binding) == BINDING_FIELDS, code)
        _require(binding['mode'] == 'poe_attachment_upload_v1', code)
        _require(all(_hex(binding[k], 32) for k in
                     ('text_grant_id', 'upload_grant_id', 'task_id', 'lease', 'run_id', 'native_session')), code)
        _require(all(_hex(binding[k], 64) for k in
                     ('scope', 'text_policy_sha256', 'sealed_manifest_sha256', 'history_sha256')), code)
        _require(binding['text_grant_id'] != binding['upload_grant_id'], code)
        _require(_integer(binding['tab_id'], maximum=2147483647)
                 and type(binding['document_id']) is str and DOCUMENT.fullmatch(binding['document_id'])
                 and type(binding['target_url']) is str
                 and (binding['target_url'] == ENTRY or CHAT.fullmatch(binding['target_url'])), code)
        _require(binding['scope'] == self._batch.manifest['scope']
                 and binding['sealed_manifest_sha256'] == self._batch.manifest_sha256, 'TRANSFER_BATCH_BINDING_CHANGED')
        for key in ('policy_expires_ms', 'upload_expires_ms', 'lease_expires_ms'):
            _require(_integer(binding[key]) and now < binding[key], 'TRANSFER_AUTHORIZATION_EXPIRED')
        _require(now < self._batch.expires_at_ms, 'TRANSFER_BATCH_EXPIRED')
        if self._binding is None:
            self._binding = copy.deepcopy(binding)
        else:
            _require(canonical(binding) == canonical(self._binding), 'TRANSFER_BINDING_CHANGED')
        _require(self._state in ('OPENING', 'READY', 'SENDING'), 'TRANSFER_CLOSED')

    @property
    def offer(self):
        with self._lock:
            _require(self._state in ('READY', 'SENDING') and self._transfer is not None, 'TRANSFER_CLOSED')
            return self._transfer.offer

    @property
    def state(self):
        return self._state

    @property
    def buffered_bytes(self):
        return self._transfer.buffered_bytes if self._transfer else 0

    def _close(self, state):
        if self._transfer:
            self._transfer.cancel()
        self._state = state

    def cancel(self):
        with self._lock:
            if self._state not in ('DONE', 'FAILED', 'CANCELLED'):
                self._close('CANCELLED')

    def check_active(self):
        """Host watchdog check; no frame or byte is emitted."""
        with self._lock:
            try:
                _require(not self._busy and self._state in ('READY', 'SENDING'), 'TRANSFER_CLOSED')
                self._refresh()
            except Exception:
                self._close('FAILED')
                raise

    def request(self, request):
        with self._lock:
            try:
                _require(not self._busy and self._state in ('READY', 'SENDING'), 'TRANSFER_CLOSED')
                self._busy = True
                _require(type(request) is dict and set(request) == REQUEST_FIELDS, 'TRANSFER_REQUEST_INVALID')
                offer = self._transfer.offer
                _require(_integer(request['seq'], minimum=0) and request['seq'] == self._seq, 'TRANSFER_REQUEST_OUT_OF_ORDER')
                _require(request['transfer_id'] == offer['transfer_id'] and request['context_id'] == offer['context_id']
                         and type(request['tab_id']) is int and request['tab_id'] == self._binding['tab_id']
                         and type(request['document_id']) is str and request['document_id'] == self._binding['document_id'],
                         'TRANSFER_REQUEST_BINDING_CHANGED')
                self._refresh()
                frame = self._transfer.next_frame()
                _require(self._state in ('READY', 'SENDING'), 'TRANSFER_CLOSED')
                self._seq += 1
                self._state = 'DONE' if frame['kind'] == 'end' else 'SENDING'
                return frame
            except Exception:
                self._close('FAILED')
                raise
            finally:
                self._busy = False
