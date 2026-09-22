"""Marker-gated synthetic SDK/gateway process; no real service or browser entry."""
from contextlib import ExitStack, contextmanager
import asyncio
import json
from pathlib import Path
import re
import socket
import sys
import threading
import time
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.attachment_gateway import AttachmentPreviewGateway
from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.attachment_store import AttachmentStore7
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Catalog
from bridge.feishu import require_sdk
from bridge.native_protocol import read_message, write_message
from test_attachment_drafts import MemorySource
from test_attachment_sdk_session import SyntheticSocket
from test_feishu_sdk import SDKIntegrationTests
from test_m1 import event
from attachment_reply_gate import ReplyPollGate


class SyntheticTransport:
    def __init__(self, hold):
        self.hold = hold
        self.entered, self.release = threading.Event(), threading.Event()
        self.attempted = []

    def send(self, item):
        self.attempted.append(item['id'])
        self.entered.set()
        if self.hold: self.release.wait()
        return True, 'FEISHU_0'


@contextmanager
def process_network_guards():
    # This standalone test process deliberately retains its network guards
    # through error cleanup and process exit, including slow SDK shutdown.
    guards = ExitStack()
    yield guards


def main():
    if len(sys.argv) != 3 or sys.argv[2] not in ('normal', 'hold-delivery', 'hold-commit'): return 2
    root, mode = Path(sys.argv[1]).resolve(), sys.argv[2]
    marker = root / '.local/attachment-schema7-test.marker'
    if root == ROOT or not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n': return 2
    session = None
    transport = SyntheticTransport(mode == 'hold-delivery')
    reply_gate = ReplyPollGate()
    commit_entered, commit_release = threading.Event(), threading.Event()
    sockets = []
    original_connect = socket.socket.connect

    def offline_connect(sock, address):
        # The Windows asyncio loop creates an internal loopback socketpair.
        if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
            return original_connect(sock, address)
        raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')

    async def websocket(*_, **__):
        connection = SyntheticSocket(); sockets.append(connection); return connection

    def factory(lark, handler):
        from lark_oapi.ws.const import DEVICE_ID, SERVICE_ID
        client = lark.ws.Client('app', 'synthetic', event_handler=handler, log_level=lark.LogLevel.ERROR)
        client._get_conn_url = lambda: 'wss://synthetic.invalid/socket?' + DEVICE_ID + '=synthetic&' + SERVICE_ID + '=1'
        client._reconnect_nonce = 0; client._reconnect_interval = .02; client._reconnect_count = 1
        # This one startup handshake is read by the SDK thread before the
        # main control reader starts. It exposes the PREPARED boundary.
        guards.enter_context(patch('lark_oapi.ws.client.websockets.connect', side_effect=websocket))
        write_message(sys.stdout.buffer, {'stage': 'prepared', 'poe_send_enabled': False})
        if read_message(sys.stdin.buffer) != {'action': 'connect'}: raise BridgeError('SYNTHETIC_CONNECT_REQUIRED')
        return client

    try:
        with process_network_guards() as guards:
            guards.enter_context(patch('socket.socket.connect', offline_connect))
            guards.enter_context(patch('requests.sessions.Session.request', side_effect=AssertionError('OFFLINE_TEST_HTTP_FORBIDDEN')))
            guards.enter_context(patch.object(AttachmentPreviewGateway, 'poll_once',
                                             reply_gate.wrap(AttachmentPreviewGateway.poll_once)))
            # Cold-import the optional SDK before this crash/recovery test starts
            # its bounded connection handshake. The parent has a separate 45s
            # interpreter/import bound. Its 20s connect and all production
            # timeouts remain unchanged. Own and close the import-only loop.
            import_loop = asyncio.new_event_loop()
            asyncio.set_event_loop(import_loop)
            try: require_sdk()
            finally:
                import_loop.close()
                asyncio.set_event_loop(None)
            store = AttachmentStore7(root / '.local/state.sqlite3')
            emit = store.emit
            def hold_emit(c, key, scope, chat_id, content):
                emit(c, key, scope, chat_id, content)
                if mode == 'hold-commit' and key == 'app:schema7-submit':
                    commit_entered.set(); commit_release.wait()
            store.emit = hold_emit
            catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
            config = FeishuConfig('app', 'synthetic', 'tenant', [{'app_id': 'app', 'tenant_key': 'tenant', 'user_id': 'alice'}])
            runtime = AttachmentPreviewRuntime(store, catalog, config, transport, resource_source=MemorySource(),
                poll_interval=.02, heartbeat_interval=.05, startup_timeout=5, shutdown_timeout=5)
            session = AttachmentSdkSession(runtime, client_factory=factory, startup_timeout=20, shutdown_timeout=5)
            session.__enter__()
            write_message(sys.stdout.buffer, {'stage': 'ready', 'state': session.status['state'], 'poe_send_enabled': False})
            while True:
                request = read_message(sys.stdin.buffer)
                if request is None or request == {'action': 'stop'}: break
                if request == {'action': 'status'}:
                    reply = {'stage': 'status', 'state': session.status['state'], 'acks': len(sockets[-1].acks),
                        'commit_entered': commit_entered.is_set(), 'delivery_entered': transport.entered.is_set(),
                        'attempted': list(transport.attempted), 'poe_send_enabled': False}
                elif request == {'action': 'pause-replies'}:
                    reply_gate.pause()
                    reply = {'stage': 'replies-paused', 'poe_send_enabled': False}
                elif (type(request) is dict and set(request) == {'action', 'grant'}
                      and request['action'] == 'submit' and type(request['grant']) is str
                      and re.fullmatch('[0-9a-f]{32}', request['grant'])):
                    previous = len(sockets[-1].acks)
                    raw = SDKIntegrationTests.frame(None, event('/files send ' + request['grant'], 'alice', 'schema7-submit'))
                    session._loop.call_soon_threadsafe(sockets[-1].inbox.put_nowait, raw.SerializeToString())
                    deadline = time.monotonic() + 4
                    while len(sockets[-1].acks) == previous and not commit_entered.is_set():
                        if time.monotonic() >= deadline: raise BridgeError('SYNTHETIC_ACK_TIMEOUT')
                        time.sleep(.01)
                    reply = {'stage': 'uncommitted' if commit_entered.is_set() else 'ack',
                             'code': None if commit_entered.is_set() else sockets[-1].acks[-1]['code']}
                else: raise BridgeError('SYNTHETIC_COMMAND_REQUIRED')
                write_message(sys.stdout.buffer, reply)
            transport.release.set(); commit_release.set()
            if not session.close(8): raise BridgeError('SYNTHETIC_CLOSE_PENDING')
            write_message(sys.stdout.buffer, {'stage': 'closed', **session.status})
        return 0
    except Exception:
        # Never echo input, paths, SDK exceptions or configuration.
        transport.release.set(); commit_release.set()
        if session is not None: session.close(8)
        write_message(sys.stdout.buffer, {'stage': 'failed', 'code': 'SYNTHETIC_PROCESS_FAILED'})
        return 2


if __name__ == '__main__': raise SystemExit(main())
