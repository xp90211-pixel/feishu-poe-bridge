"""Two bounded Native frames for a read-only page observation, never activation."""
from contextlib import ExitStack
from pathlib import Path
import re
import time
import uuid

from .attachment_refresh import RefreshTransactions
from . import attachment_refresh_records as records
from .attachment_repository import require
from .attachment_transfer import canonical
from .domain import BridgeError
from .lock import ProcessLock

MODE = 'attachment_idle_refresh_inspection'
CAPABILITY = 'attachment_idle_refresh_inspection_v1'
BASE = ('v', 'ok', 'mode', 'nonce', 'seq', 'poe_send_enabled', 'file_selection_enabled')


def envelope(obj, seq):
    require(type(obj) is dict and type(obj.get('v')) is int and obj['v'] == 13 and
            type(obj.get('seq')) is int and obj['seq'] == seq and
            records.matches(records.UUID, obj.get('nonce')) and len(canonical(obj)) <= 65536,
            'ATTACHMENT_REFRESH_NATIVE_INVALID')


def reply(obj, **value):
    return {'v': 13, 'ok': True, 'mode': MODE, 'nonce': obj['nonce'], 'seq': obj['seq'],
            'poe_send_enabled': False, 'file_selection_enabled': False, **value}


def serve(root, transport, origin):
    """Keep both idle locks through observation; release before the final reply.

    A lost final reply leaves OBSERVED unusable. The control ACK and a separate
    explicit activation transaction are required for any new question.
    """
    obj = None
    writing = False
    try:
        match = re.fullmatch(r'chrome-extension://([a-p]{32})/', origin or '')
        require(match is not None, 'ATTACHMENT_REFRESH_NATIVE_ORIGIN_REQUIRED')
        obj = transport.read()
        envelope(obj, 1)
        require(records.exact(obj, ('v', 'action', 'seq', 'nonce', 'capabilities', 'refresh_id', 'origin_task_id', 'command_id')) and
                obj['action'] == 'hello' and obj['capabilities'] == [CAPABILITY] and
                records.matches(records.HEX32, obj['refresh_id']) and records.matches(records.HEX32, obj['origin_task_id']) and
                records.matches(records.UUID, obj['command_id']), 'ATTACHMENT_REFRESH_NATIVE_HELLO_INVALID')
        first = obj
        root = Path(root)
        # The typed store is verified before constructing locks/directories.
        from .owner_text_gateway7 import OwnerTextGatewayStore7
        OwnerTextGatewayStore7(root / '.local/state.sqlite3')
        with ExitStack() as stack:
            gateway = stack.enter_context(ProcessLock(root / '.local/gateway.lock'))
            executor = stack.enter_context(ProcessLock(root / '.local/browser-executor.lock'))
            tx = RefreshTransactions(root, gateway, executor)
            job = tx.page_job(first['origin_task_id'], first['refresh_id'], first['command_id'], match[1])
            session = uuid.uuid4().hex
            stopped = lambda: int(time.time() * 1000) >= job['expires_ms']
            writing = True
            transport.write(reply(first, session=session, job=job), stopped)
            writing = False
            obj = None
            obj = transport.read(stopped)
            if obj is None:
                # The client closed while inspecting; there is no pending request
                # to answer. Preserve INTENT and exit without an unsolicited frame.
                return 2
            envelope(obj, 2)
            require(records.exact(obj, ('v', 'action', 'seq', 'nonce', 'session', 'observation')) and
                    obj['action'] == 'observe' and obj['session'] == session and obj['nonce'] != first['nonce'],
                    'ATTACHMENT_REFRESH_NATIVE_OBSERVATION_INVALID')
            value = tx.observe(first['origin_task_id'], first['refresh_id'], first['command_id'], obj['observation'])
            final = reply(obj, code=value['code'])
        writing = True
        transport.write(final)
        writing = False
        return 0
    except Exception as exc:
        # A partial framed write cannot be repaired by appending another frame.
        if writing or obj is None:
            return 2
        code = exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_REFRESH_NATIVE_FAILED'
        nonce = obj.get('nonce') if type(obj) is dict else None
        seq = obj.get('seq') if type(obj) is dict else None
        error = {'v': 13, 'ok': False, 'mode': MODE, 'code': code,
                 'nonce': nonce if records.matches(records.UUID, nonce) else '',
                 'seq': seq if type(seq) is int and seq in (1, 2) else 0,
                 'poe_send_enabled': False, 'file_selection_enabled': False}
        try:
            transport.write(error)
        except Exception:
            pass
        return 2


def serve_native(root, first, input_fd, output_fd, origin):
    from .attachment_acceptance_entry import InitialFrameTransport
    from .attachment_native_preview import CancellablePipeIO
    require(len(canonical(first)) <= 65536, 'ATTACHMENT_REFRESH_NATIVE_INVALID')
    transport = InitialFrameTransport(first, CancellablePipeIO(input_fd, output_fd, read_timeout=25, write_timeout=3))
    return serve(root, transport, origin)
