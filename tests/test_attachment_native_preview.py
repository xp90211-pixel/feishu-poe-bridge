import copy
import io
import json
import os
from pathlib import Path
import queue
import struct
import subprocess
import sys
import threading
import time
import unittest
import uuid

from bridge.attachment_native_preview import AttachmentPreviewProtocol, CancellablePipeIO, LIMIT, decode
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.poe_test import ENTRY
from bridge.poe_text import history_hash
from test_attachment_repository import RepositoryFixture

ROOT = Path(__file__).resolve().parents[1]


def message(action, seq, **fields):
    return {'v': 5, 'action': action, 'seq': seq, 'nonce': str(uuid.uuid4()), **fields}


def hello(): return message('hello', 1, capabilities=['attachment_bytes_v1'])


def bound(reply): return {'session': reply['session'], 'run_id': reply['run_id']}


class ProtocolTests(RepositoryFixture):
    def protocol(self):
        protocol = AttachmentPreviewProtocol(self.repo)
        self.addCleanup(protocol.close)
        return protocol

    def start(self, protocol):
        task_id = self.enqueue()['task_id']
        connection = bound(protocol.respond(hello()))
        request = message('start', 2, **connection, task_id=task_id, tab_id=12, document_id='synthetic-document',
                          target_url=ENTRY, history_sha256=history_hash([]))
        offer = protocol.respond(request)['offer']
        return connection, task_id, offer

    def frame(self, connection, task_id, offer, seq, frame_seq):
        return message('frame', seq, **connection, task_id=task_id, transfer_id=offer['transfer_id'], context_id=offer['context_id'],
                       tab_id=12, document_id='synthetic-document', frame_seq=frame_seq)

    def test_hello_is_strict_and_does_not_enable_poe_send(self):
        for change in ({'v': True}, {'v': 4}, {'seq': True}, {'seq': 2}, {'capabilities': []}, {'path': 'private'}, {'nonce': 'bad'}):
            with self.subTest(change=change):
                protocol = self.protocol()
                with self.assertRaises(BridgeError): protocol.respond({**hello(), **change})
                self.assertTrue(protocol.closed)
                self.assertIsNone(protocol.host)
        protocol = self.protocol(); response = protocol.respond(hello())
        self.assertFalse(response['poe_send_enabled'])
        self.assertEqual(response['mode'], 'attachment_repository_preview')
        self.assertEqual(self.used(), 0)

    def test_duplicate_nonce_sequence_version_and_foreign_session_close_port(self):
        for change in ({'seq': 1}, {'seq': 3}, {'v': 4}, {'session': '0' * 32}, {'run_id': '0' * 32}, {'extra': True}):
            with self.subTest(change=change):
                protocol = self.protocol(); greeting = protocol.respond(hello())
                with self.assertRaises(BridgeError): protocol.respond({**message('status', 2, **bound(greeting)), **change})
                self.assertTrue(protocol.closed)
                with ProcessLock(self.root / '.local/browser-executor.lock'): pass
        protocol = self.protocol(); request = hello(); greeting = protocol.respond(request)
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_NONCE_INVALID'):
            protocol.respond(message('status', 2, **bound(greeting), nonce=request['nonce']))

    def test_start_frame_and_cancel_preserve_one_task_and_original_budget_charge(self):
        protocol = self.protocol(); connection, task_id, offer = self.start(protocol)
        for seq, kind in enumerate(('begin', 'chunk', 'end')):
            reply = protocol.respond(self.frame(connection, task_id, offer, seq + 3, seq))
            self.assertEqual(reply['frame']['kind'], kind)
            self.assertFalse(reply['poe_send_enabled'])
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        response = protocol.respond(message('cancel', 6, **connection, task_id=task_id))
        self.assertTrue(response['cancelled']); self.assertTrue(protocol.closed)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_frame_replay_does_not_release_more_bytes(self):
        protocol = self.protocol(); connection, task_id, offer = self.start(protocol)
        request = self.frame(connection, task_id, offer, 3, 0)
        protocol.respond(request)
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_SEQUENCE_INVALID'): protocol.respond(request)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(protocol.host.status['buffered_bytes'], 0)
        self.assertEqual(self.used(), 1)

    def test_document_change_in_frame_is_rejected_by_bound_transfer(self):
        protocol = self.protocol(); connection, task_id, offer = self.start(protocol)
        request = self.frame(connection, task_id, offer, 3, 0)
        request['document_id'] = 'different-document'
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_REQUEST_BINDING_CHANGED'): protocol.respond(request)
        self.assertEqual(protocol.host.status['buffered_bytes'], 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')

    def test_foreign_task_cannot_redirect_a_transfer(self):
        protocol = self.protocol(); connection, task_id, offer = self.start(protocol)
        request = self.frame(connection, '0' * 32, offer, 3, 0)
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_TASK_INVALID'): protocol.respond(request)
        self.assertEqual(self.rows('tasks')[0]['id'], task_id)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')

    def test_status_cap_prevents_unbounded_nonce_storage(self):
        protocol = self.protocol(); connection = bound(protocol.respond(hello()))
        for seq in range(2, 65): protocol.respond(message('status', seq, **connection))
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_SEQUENCE_INVALID'):
            protocol.respond(message('status', 65, **connection))
        self.assertEqual(len(protocol.nonces), 64)


class JsonTests(unittest.TestCase):
    def test_duplicate_keys_nonobjects_bad_utf8_constants_and_depth_rejected(self):
        for raw in (b'{"v":5,"v":5}', b'{"nested":{"a":1,"a":2}}', b'[]', b'null', b'\xff',
                    b'{"x":NaN}', b'{"x":"\\ud800"}', b'[' * 1500 + b']' * 1500, b' ' * (LIMIT + 1)):
            with self.subTest(raw=raw[:30]), self.assertRaises(BridgeError): decode(raw)


@unittest.skipUnless(os.name == 'nt', 'Windows cancellable pipes not verified on this platform')
class PipeTests(unittest.TestCase):
    def setUp(self):
        self.input, self.input_writer = os.pipe(); self.output_reader, self.output = os.pipe()
        self.fds = [self.input, self.input_writer, self.output_reader, self.output]
        self.addCleanup(self.close_pipes)
        self.transport = CancellablePipeIO(self.input, self.output, read_timeout=0.15, write_timeout=0.15)

    def close_pipes(self):
        for fd in self.fds:
            try: os.close(fd)
            except OSError: pass

    def assert_no_worker(self):
        self.assertFalse([t for t in threading.enumerate() if t.name == 'attachment-preview-io'])

    def test_idle_input_timeout_cancels_and_joins_owned_worker(self):
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_IO_TIMEOUT'): self.transport.read()
        self.assert_no_worker()

    def test_partial_header_and_body_timeout_do_not_leave_a_reader(self):
        for partial in (b'\x05', struct.pack('=I', 10) + b'{}'):
            os.write(self.input_writer, partial)
            with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_IO_TIMEOUT'): self.transport.read()
            self.assert_no_worker()

    def test_monitor_stop_cancels_input_even_without_eof(self):
        stop = threading.Event(); timer = threading.Timer(0.04, stop.set); timer.start()
        self.addCleanup(timer.join)
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_IO_STOPPED'): self.transport.read(stop.is_set)
        self.assert_no_worker()

    def test_stop_callback_exception_also_cancels_owned_io(self):
        def broken(): raise RuntimeError('synthetic callback failure')
        with self.assertRaises(RuntimeError): self.transport.read(broken)
        self.assert_no_worker()

    def test_oversize_header_rejected_before_reading_or_allocating_body(self):
        os.write(self.input_writer, struct.pack('=I', LIMIT + 1))
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_FRAME_TOO_LARGE'): self.transport.read()
        self.assert_no_worker()

    def test_full_frame_and_eof_use_binary_original_bytes(self):
        raw = json.dumps({'text': '中文\r\n🙂'}, ensure_ascii=False).encode()
        os.write(self.input_writer, struct.pack('=I', len(raw)) + raw)
        self.assertEqual(self.transport.read(), {'text': '中文\r\n🙂'})
        os.close(self.input_writer); self.fds.remove(self.input_writer)
        self.assertIsNone(self.transport.read())
        self.assert_no_worker()

    def test_opt_in_daily_frame_limit_accepts_large_unicode_answer(self):
        raw=json.dumps({'answer':'测🙂'*20000},ensure_ascii=False).encode()
        frame=struct.pack('=I',len(raw))+raw
        transport=CancellablePipeIO(self.input,self.output,read_timeout=3,write_timeout=3,frame_limit=768*1024)
        writer=threading.Thread(target=lambda:os.write(self.input_writer,frame))
        writer.start()
        try:self.assertEqual(transport.read(),{'answer':'测🙂'*20000})
        finally:writer.join(3)
        self.assertFalse(writer.is_alive());self.assert_no_worker()
        with self.assertRaisesRegex(BridgeError,'FRAME_TOO_LARGE'):decode(raw)

    def test_blocked_output_timeout_cancels_writer_without_a_reader(self):
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_IO_TIMEOUT'):
            self.transport.write({'data': 'x' * 20000})
        self.assert_no_worker()

    def test_broken_output_pipe_fails_and_does_not_retry(self):
        os.close(self.output_reader); self.fds.remove(self.output_reader)
        with self.assertRaisesRegex(BridgeError, 'NATIVE_PREVIEW_PIPE_FAILED'): self.transport.write({'ok': True})
        self.assert_no_worker()


@unittest.skipUnless(os.name == 'nt', 'Windows Native preview process not verified on this platform')
class DriverProcessTests(RepositoryFixture):
    def child(self):
        (self.root / '.local/attachment-test-root.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_TEST_ROOT\n')
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT / 'tests/attachment_native_process.py'), str(self.root)], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed: stream.close()
        self.addCleanup(cleanup)
        return proc

    def read(self, proc):
        result = queue.Queue()
        def run():
            try: result.put(read_message(proc.stdout))
            except Exception as exc: result.put(exc)
        thread = threading.Thread(target=run, daemon=True); thread.start()
        value = result.get(timeout=8); thread.join(timeout=1)
        if isinstance(value, Exception): raise value
        return value

    def start(self, proc, task_id):
        write_message(proc.stdin, hello()); connection = bound(self.read(proc))
        write_message(proc.stdin, message('start', 2, **connection, task_id=task_id, tab_id=12,
            document_id='synthetic-document', target_url=ENTRY, history_sha256=history_hash([])))
        return connection, self.read(proc)['offer']

    def test_real_driver_completes_frames_then_eof_holds_without_poe_send(self):
        task_id = self.enqueue()['task_id']; proc = self.child(); connection, offer = self.start(proc, task_id)
        for frame_seq, kind in enumerate(('begin', 'chunk', 'end')):
            write_message(proc.stdin, message('frame', frame_seq + 3, **connection, task_id=task_id,
                transfer_id=offer['transfer_id'], context_id=offer['context_id'], tab_id=12,
                document_id='synthetic-document', frame_seq=frame_seq))
            response = self.read(proc)
            self.assertEqual(response['frame']['kind'], kind)
            self.assertFalse(response['poe_send_enabled'])
        proc.stdin.close(); proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 0); self.assertFalse(proc.stderr.read())
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_real_driver_partial_input_times_out_and_exits_with_stdin_still_open(self):
        task_id = self.enqueue()['task_id']; proc = self.child(); self.start(proc, task_id)
        proc.stdin.write(b'\x08'); proc.stdin.flush()
        proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 2); self.assertFalse(proc.stderr.read())
        self.assertEqual(self.read(proc)['code'], 'NATIVE_PREVIEW_IO_TIMEOUT')
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        with ProcessLock(self.root / '.local/browser-executor.lock'): pass

    def test_real_driver_watchdog_stop_interrupts_blocked_input(self):
        task_id = self.enqueue()['task_id']; proc = self.child(); self.start(proc, task_id)
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 2); self.assertFalse(proc.stderr.read())
        self.assertEqual(self.read(proc)['code'], 'NATIVE_PREVIEW_IO_STOPPED')
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_real_driver_output_disconnect_exits_and_never_replays_task(self):
        task_id = self.enqueue()['task_id']; proc = self.child(); connection, offer = self.start(proc, task_id)
        proc.stdout.close()
        write_message(proc.stdin, message('frame', 3, **connection, task_id=task_id, transfer_id=offer['transfer_id'],
            context_id=offer['context_id'], tab_id=12, document_id='synthetic-document', frame_seq=0))
        proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 2); self.assertFalse(proc.stderr.read())
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)


if __name__ == '__main__': unittest.main()
