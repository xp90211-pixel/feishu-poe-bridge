"""Enrollment boundary and lifecycle tests. No external sockets or real secrets."""
import asyncio
import copy
from concurrent.futures import ThreadPoolExecutor
import importlib.util
import io
import json
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bridge.config import load_access
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.pairing import Challenge, run, save_access, start_worker, stop_worker, worker
from test_m1 import event

TOKEN = '0123456789abcdef' * 2
IDENTITY = {'app_id': 'app', 'tenant_key': 'tenant', 'user_id': 'alice'}


class PairingBoundaryTests(unittest.TestCase):
    def test_only_matching_authenticated_scope_and_text_can_pair(self):
        source = event('/pair ' + TOKEN)
        invalid = [None, [], {}, event('ordinary question'), event('/pair wrong-code'),
                   event('/pair ' + TOKEN + '\n'), event('/pair ' + '中' * 32)]
        for section, key, value in [('header', 'app_id', 'another-app'),
                                    ('sender', 'tenant_key', 'different-tenant'),
                                    ('sender', 'sender_type', 'bot'),
                                    ('message', 'chat_type', 'group'),
                                    ('message', 'message_type', 'file')]:
            item = copy.deepcopy(source)
            target = item['header'] if section == 'header' else item['event'][section]
            target[key] = value
            invalid.append(item)
        item = copy.deepcopy(source)
        item['schema'] = '1.0'
        invalid.append(item)
        challenge = Challenge('app', TOKEN)
        for payload in invalid:
            with self.subTest(payload=payload):
                self.assertIsNone(challenge.consume(payload))
        self.assertEqual(challenge.consume(source), IDENTITY)
        self.assertIsNone(challenge.consume(event('/pair ' + TOKEN, 'bob')))

    def test_expired_or_previous_session_code_cannot_enroll(self):
        now = [0]
        challenge = Challenge('app', TOKEN, clock=lambda: now[0])
        now[0] = 600
        self.assertIsNone(challenge.consume(event('/pair ' + TOKEN)))
        fresh = Challenge('app')
        self.assertIsNone(fresh.consume(event('/pair ' + TOKEN)))

    def test_concurrent_candidate_events_are_consumed_only_once(self):
        challenge = Challenge('app', TOKEN)
        barrier = threading.Barrier(8)
        def consume(index):
            barrier.wait()
            return challenge.consume(event('/pair ' + TOKEN, 'user-' + str(index)))
        with ThreadPoolExecutor(max_workers=8) as executor:
            accepted = [entry for entry in executor.map(consume, range(8)) if entry]
        self.assertEqual(len(accepted), 1)

    def test_approval_and_exclusive_create_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for decision in ('', 'yes', 'bind', 'BIND '):
                with self.assertRaisesRegex(BridgeError, '^PAIRING_NOT_APPROVED$'):
                    save_access(root, IDENTITY, 'app', decision)
            self.assertFalse((root / '.local/access.json').exists())
            save_access(root, IDENTITY, 'app', 'BIND')
            self.assertEqual(load_access(root / '.local/access.json', 'app'), [IDENTITY])
            with self.assertRaisesRegex(BridgeError, '^ACCESS_ALREADY_CONFIGURED$'):
                save_access(root, {**IDENTITY, 'user_id': 'bob'}, 'app', 'BIND')
            self.assertEqual(load_access(root / '.local/access.json', 'app'), [IDENTITY])

    def test_invalid_candidate_cannot_create_access(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for candidate in (None, {}, {**IDENTITY, 'user_id': '*'}, {**IDENTITY, 'app_id': 'other'},
                              {**IDENTITY, 'extra': 'not-allowed'}):
                with self.assertRaisesRegex(BridgeError, '^PAIRING_IDENTITY_INVALID$'):
                    save_access(root, candidate, 'app', 'BIND')
            self.assertFalse((root / '.local/access.json').exists())


class CapturedInput(io.StringIO):
    def close(self):
        if not self.closed:
            self.saved = self.getvalue()
        super().close()


class FakeProcess:
    def __init__(self, records=()):
        self.stdin = CapturedInput()
        self.stdout = io.StringIO(''.join(json.dumps(row) + '\n' for row in records))
        self.returncode, self.terminated = None, False

    def poll(self):
        return self.returncode

    def terminate(self):
        self.terminated, self.returncode = True, 0

    kill = terminate

    def wait(self, timeout=None):
        return self.returncode


class PairingRuntimeTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.output = []
        self.process = FakeProcess([{'state': 'connected'}, {'state': 'candidate', 'identity': IDENTITY}])

    def invoke(self, answer='BIND', ttl=600):
        with patch('bridge.pairing.start_worker', return_value=self.process):
            run(self.root, 'app', secret_fn=lambda prompt: 'local-secret-never-log',
                input_fn=answer if callable(answer) else lambda prompt: answer,
                output=self.output.append, ttl=ttl)

    def test_confirmation_creates_one_user_and_never_persists_secret_or_command(self):
        self.invoke()
        self.assertTrue(self.process.terminated)
        self.assertEqual(load_access(self.root / '.local/access.json', 'app'), [IDENTITY])
        status = json.loads((self.root / '.local/pairing-status.json').read_text())
        self.assertEqual(status['state'], 'paired')
        self.assertFalse(status['connected'])
        self.assertFalse((self.root / '.local/state.sqlite3').exists())
        for path in (self.root / '.local').iterdir():
            data = path.read_bytes()
            self.assertNotIn(b'local-secret-never-log', data)
            self.assertNotIn(b'/pair ', data)
        self.assertNotIn('local-secret-never-log', '\n'.join(self.output))

    def test_rejected_identity_and_late_confirmation_do_not_create_access(self):
        with self.assertRaisesRegex(BridgeError, '^PAIRING_NOT_APPROVED$'):
            self.invoke('cancel')
        self.assertFalse((self.root / '.local/access.json').exists())
        self.process = FakeProcess([{'state': 'candidate', 'identity': IDENTITY}])
        def late(prompt):
            time.sleep(0.1)
            return 'BIND'
        with self.assertRaisesRegex(BridgeError, '^PAIRING_EXPIRED$'):
            self.invoke(late, ttl=0.08)
        self.assertFalse((self.root / '.local/access.json').exists())

    def test_existing_access_prevents_secret_prompt_and_child_start(self):
        save_access(self.root, IDENTITY, 'app', 'BIND')
        secret = Mock(side_effect=AssertionError('MUST_NOT_REQUEST_SECRET'))
        with patch('bridge.pairing.start_worker') as start:
            with self.assertRaisesRegex(BridgeError, '^ACCESS_ALREADY_CONFIGURED$'):
                run(self.root, 'app', secret_fn=secret)
            start.assert_not_called()
            secret.assert_not_called()

    def test_active_gateway_prevents_pairing_connection(self):
        with ProcessLock(self.root / '.local/gateway.lock'):
            with patch('bridge.pairing.start_worker') as start:
                with self.assertRaisesRegex(BridgeError, '^GATEWAY_ALREADY_RUNNING$'):
                    self.invoke()
                start.assert_not_called()

    def test_unknown_child_record_does_not_leak_its_payload(self):
        self.process = FakeProcess([{'state': 'unexpected', 'secret': 'private-upstream-payload'}])
        with self.assertRaisesRegex(BridgeError, '^PAIRING_CONNECTION_FAILED$'):
            self.invoke()
        self.assertNotIn('private-upstream-payload', '\n'.join(self.output))
        self.assertTrue(self.process.terminated)
        self.assertFalse((self.root / '.local/access.json').exists())

    def test_parent_deadline_stops_child_even_if_no_sdk_status_arrives(self):
        stopped = threading.Event()
        class BlockedOutput(io.StringIO):
            def readline(self, size=-1):
                stopped.wait(3)
                return ''
        self.process.stdout = BlockedOutput()
        original = self.process.terminate
        def terminate():
            original()
            stopped.set()
        self.process.terminate = terminate
        start = time.monotonic()
        with self.assertRaisesRegex(BridgeError, '^PAIRING_EXPIRED$'):
            self.invoke(ttl=0.1)
        self.assertLess(time.monotonic() - start, 2)
        self.assertTrue(self.process.terminated)
        self.assertFalse((self.root / '.local/access.json').exists())

    def test_secret_uses_child_stdin_and_is_absent_from_argv(self):
        with patch('bridge.pairing.subprocess.Popen', return_value=self.process) as popen:
            child = start_worker(self.root, 'app', 'test-private-secret', TOKEN)
        args, kwargs = popen.call_args
        self.assertNotIn('test-private-secret', repr(args) + repr(kwargs))
        self.assertEqual(json.loads(self.process.stdin.saved)['secret'], 'test-private-secret')
        stop_worker(child)

    def test_noninteractive_cli_refuses_to_prompt_or_connect(self):
        from bridge.pairing import main
        with patch('sys.argv', ['pairing', '--app-id', 'app']), patch('sys.stdin.isatty', return_value=False):
            with patch('bridge.pairing.run') as live:
                with self.assertRaisesRegex(BridgeError, '^PAIRING_REQUIRES_LOCAL_INTERACTIVE_TERMINAL$'):
                    main()
                live.assert_not_called()

    def test_real_windows_child_pipes_and_shutdown_without_network(self):
        real_popen = subprocess.Popen
        synthetic_child = (
            "import json,sys,time\n"
            "config=json.loads(sys.stdin.readline())\n"
            "assert config['secret']=='local-secret-never-log'\n"
            "print(json.dumps({'state':'connected'}),flush=True)\n"
            "print(json.dumps({'state':'candidate','identity':{'app_id':'app','tenant_key':'tenant','user_id':'alice'}}),flush=True)\n"
            "time.sleep(30)\n"
        )
        spawned = []
        def fake_sdk_child(args, **kwargs):
            child = real_popen([sys.executable, '-X', 'utf8', '-c', synthetic_child], **kwargs)
            spawned.append(child)
            return child
        with patch('bridge.pairing.subprocess.Popen', side_effect=fake_sdk_child):
            run(self.root, 'app', secret_fn=lambda prompt: 'local-secret-never-log',
                input_fn=lambda prompt: 'BIND', output=self.output.append)
        self.assertEqual(len(spawned), 1)
        self.assertIsNotNone(spawned[0].poll())
        self.assertTrue(spawned[0].stdout.closed)
        self.assertEqual(load_access(self.root / '.local/access.json', 'app'), [IDENTITY])


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional SDK unavailable')
class PairingSDKTests(unittest.TestCase):
    def setUp(self):
        original_connect = socket.socket.connect
        def deny_external(sock, address):
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original_connect(sock, address)
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        guard = patch('socket.socket.connect', new=deny_external)
        guard.start()
        self.addCleanup(guard.stop)
        from bridge.feishu import require_sdk
        self.lark = require_sdk()
        from lark_oapi.ws import client as runtime
        self.runtime = runtime
        self.loop = asyncio.new_event_loop()
        loop_patch = patch.object(runtime, 'loop', self.loop)
        loop_patch.start()
        self.addCleanup(loop_patch.stop)
        self.addCleanup(self.close_loop)
        self.output = io.StringIO()
        self.input = Mock(buffer=io.BytesIO((json.dumps({'secret': 'fake-private-secret', 'token': TOKEN}) + '\n').encode()))

    def close_loop(self):
        self.loop.close()
        asyncio.set_event_loop(None)

    @classmethod
    def tearDownClass(cls):
        from lark_oapi.ws import client as runtime
        if not runtime.loop.is_running():
            runtime.loop.close()
        asyncio.set_event_loop(None)

    def frame(self, payload):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame = Frame()
        frame.SeqID, frame.LogID, frame.service, frame.method = 0, 0, 1, FrameType.DATA.value
        for key, value in {'message_id': payload['header']['event_id'], 'trace_id': 'fake',
                           'sum': '1', 'seq': '0', 'type': 'event'}.items():
            header = frame.headers.add()
            header.key, header.value = key, value
        frame.payload = json.dumps(payload).encode()
        return frame

    def test_real_sdk_frames_only_export_one_matching_identity(self):
        def start(ws):
            self.assertFalse(ws._auto_reconnect)
            ws._conn = object()
            ws._write_message = AsyncMock()
            ws._disconnect = AsyncMock()
            async def dispatch():
                await asyncio.sleep(0.15)
                for payload in [event('ordinary-private-question'), event('/pair ' + TOKEN),
                                event('/pair ' + TOKEN, 'bob', 'second')]:
                    await ws._handle_data_frame(self.frame(payload))
                await asyncio.sleep(0.2)
            self.loop.run_until_complete(dispatch())
        with patch('sys.stdin', self.input), patch('sys.stdout', self.output), patch.object(self.lark.ws.Client, 'start', start):
            worker('app')
        records = [json.loads(line) for line in self.output.getvalue().splitlines()]
        self.assertEqual(records, [{'state': 'connected'}, {'state': 'candidate', 'identity': IDENTITY}])
        self.assertNotIn('ordinary-private-question', self.output.getvalue())
        self.assertNotIn('fake-private-secret', self.output.getvalue())

    def test_sdk_start_failure_is_sanitized_and_drained(self):
        with patch('sys.stdin', self.input), patch('sys.stdout', self.output):
            with patch.object(self.lark.ws.Client, 'start', side_effect=RuntimeError('wss://private/?secret=fake-private-secret')):
                with self.assertRaisesRegex(BridgeError, '^PAIRING_CONNECTION_FAILED$'):
                    worker('app')
        self.assertNotIn('fake-private-secret', self.output.getvalue())
        self.assertEqual(asyncio.all_tasks(self.loop), set())


if __name__ == '__main__':
    unittest.main()
