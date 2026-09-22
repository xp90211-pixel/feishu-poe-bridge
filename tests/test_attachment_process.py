"""Actual Windows SDK/gateway crash and fresh-process takeover, synthetic only."""
import hashlib
import importlib.util
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import unittest

from bridge.native_protocol import read_message, write_message
import test_attachment_composition as composition_helpers
import test_attachment_runtime as runtime_helpers
import test_attachment_schema7 as native_helpers

ROOT = Path(__file__).resolve().parents[1]
NOTICE = composition_helpers.NOTICE


@unittest.skipUnless(os.name == 'nt' and importlib.util.find_spec('lark_oapi'), 'Windows and optional SDK required')
class AttachmentProcessTests(runtime_helpers.RuntimeFixture):
    child = native_helpers.Schema7ProcessTests.child
    read = native_helpers.Schema7ProcessTests.read
    native_start = composition_helpers.AttachmentCompositionTests.native_start
    notice_rows = composition_helpers.AttachmentCompositionTests.notice_rows
    single_review = composition_helpers.AttachmentCompositionTests.single_review

    def sdk_child(self, mode='normal'):
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT / 'tests/attachment_sdk_process.py'), str(self.root), mode], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed: stream.close()
        self.addCleanup(cleanup)
        return proc

    def control_read(self, proc, *, timeout=25):
        result = queue.Queue()
        def receive():
            try: result.put(read_message(proc.stdout))
            except Exception as exc: result.put(exc)
        reader = threading.Thread(target=receive, daemon=True); reader.start()
        value = result.get(timeout=timeout); reader.join(1)
        if isinstance(value, Exception): raise value
        return value

    def prepared(self, mode='normal'):
        proc = self.sdk_child(mode)
        # Include interpreter, test helper and optional SDK imports only for
        # this first handshake. Actual connect/ack/stop bounds stay unchanged.
        self.assertEqual(self.control_read(proc, timeout=45), {'stage': 'prepared', 'poe_send_enabled': False})
        self.assertEqual(self.health_value()['gateway'], 'starting')
        self.lock_busy()
        return proc

    def activate(self, proc):
        write_message(proc.stdin, {'action': 'connect'})
        self.assertEqual(self.control_read(proc), {'stage': 'ready', 'state': 'CONNECTED', 'poe_send_enabled': False})
        self.assertEqual(self.health_value()['gateway'], 'running')
        return proc

    def ready_child(self, mode='normal'): return self.activate(self.prepared(mode))

    def submit_sdk(self, proc, *, pending=False):
        write_message(proc.stdin, {'action': 'submit', 'grant': self.grant})
        self.assertEqual(self.control_read(proc), {'stage': 'ack', 'code': 200})
        self.bind_job(self.rows('attachment_upload_jobs')[0]['task_id'])
        if not pending: self.until(lambda: all(row['state'] == 'SENT' for row in self.rows('outbox')))
        self.assert_preserved('QUEUED')

    def stop_sdk(self, proc):
        write_message(proc.stdin, {'action': 'stop'})
        status = self.control_read(proc)
        self.assertEqual((status['stage'], status['state']), ('closed', 'CLOSED'))
        self.assertTrue(status['loop_closed']); self.assertTrue(status['sdk_cleanup_complete'])
        self.assertEqual(status['owned_tasks'], 0)
        proc.wait(timeout=8); self.assertEqual(proc.returncode, 0); self.assertEqual(proc.stderr.read(), b'')
        self.locks_free()

    def pause_replies(self, proc):
        write_message(proc.stdin, {'action': 'pause-replies'})
        self.assertEqual(self.control_read(proc), {'stage': 'replies-paused', 'poe_send_enabled': False})

    def native_stopped(self, native):
        native.wait(timeout=6); self.assertEqual(native.returncode, 2); self.assertEqual(native.stderr.read(), b'')
        self.assertEqual(self.read(native)['code'], 'NATIVE_PREVIEW_IO_STOPPED')

    def duplicate_preserved(self, proc):
        before = next(row['receipt'] for row in self.rows('inbound') if row['message_id'] == 'schema7-submit')
        write_message(proc.stdin, {'action': 'submit', 'grant': self.grant})
        self.assertEqual(self.control_read(proc), {'stage': 'ack', 'code': 200})
        after = next(row['receipt'] for row in self.rows('inbound') if row['message_id'] == 'schema7-submit')
        self.assertEqual(after, before); self.single_review('SENT')

    def test_actual_sdk_process_graceful_close_stops_sibling_native_and_restarts_notice_once(self):
        first = self.ready_child(); self.submit_sdk(first)
        self.pause_replies(first); native = self.native_start()
        self.stop_sdk(first); self.native_stopped(native); self.single_review('PENDING')
        second = self.ready_child(); self.until(lambda: self.notice_rows()[0]['state'] == 'SENT')
        self.duplicate_preserved(second); self.stop_sdk(second); self.single_review('SENT')

    def test_killed_gateway_leaves_native_alive_until_fresh_gateway_withdraws_health_before_sdk_connect(self):
        first = self.ready_child(); self.submit_sdk(first); native = self.native_start()
        run = self.health_value()['run_id']
        first.kill(); first.wait(timeout=6)
        self.assertIsNone(native.poll()); self.assert_preserved('RUNNING')
        second = self.prepared()
        self.native_stopped(native); self.single_review('PENDING')
        self.assertNotEqual(self.health_value()['run_id'], run)
        self.activate(second); self.until(lambda: self.notice_rows()[0]['state'] == 'SENT')
        self.duplicate_preserved(second); self.stop_sdk(second)

    def test_both_processes_killed_leave_running_record_for_fresh_gateway_to_retire_once(self):
        first = self.ready_child(); self.submit_sdk(first); native = self.native_start()
        first.kill(); native.kill(); first.wait(timeout=6); native.wait(timeout=6)
        self.assert_preserved('RUNNING'); self.assertEqual(self.notice_rows(), [])
        second = self.prepared(); self.single_review('PENDING')
        self.activate(second); self.until(lambda: self.notice_rows()[0]['state'] == 'SENT')
        self.duplicate_preserved(second); self.stop_sdk(second)

    def test_killed_gateway_during_receipt_send_keeps_delivery_unknown_and_does_not_replay(self):
        first = self.ready_child('hold-delivery'); self.submit_sdk(first, pending=True)
        receipt = hashlib.sha256(b'app:schema7-submit').hexdigest()[:40]
        self.until(lambda: next(row['state'] for row in self.rows('outbox') if row['id'] == receipt) == 'SENDING')
        native = self.native_start(); first.kill(); first.wait(timeout=6); self.assertIsNone(native.poll())
        second = self.prepared(); self.native_stopped(native)
        self.assertEqual(next(row['state'] for row in self.rows('outbox') if row['id'] == receipt), 'DELIVERY_UNKNOWN')
        self.activate(second); self.until(lambda: self.notice_rows()[0]['state'] == 'SENT')
        self.duplicate_preserved(second)
        write_message(second.stdin, {'action': 'status'}); status = self.control_read(second)
        self.assertNotIn(receipt, status['attempted']); self.assertEqual(len(status['attempted']), 1)
        self.stop_sdk(second)

    def test_killed_sdk_inside_uncommitted_enqueue_rolls_back_before_redelivery_charges_once(self):
        first = self.ready_child('hold-commit')
        write_message(first.stdin, {'action': 'submit', 'grant': self.grant})
        self.assertEqual(self.control_read(first), {'stage': 'uncommitted', 'code': None})
        # Separate connections see only committed state, while the child is
        # held after writing both task and receipt inside the SDK callback.
        self.assertEqual(self.rows('attachment_upload_jobs'), []); self.assertEqual(self.used(), 1)
        self.assertFalse(any(row['message_id'] == 'schema7-submit' for row in self.rows('inbound')))
        first.kill(); first.wait(timeout=6)
        second = self.ready_child(); self.submit_sdk(second)
        self.assertEqual(len(self.rows('attachment_upload_jobs')), 1); self.assert_preserved('QUEUED')
        self.assertEqual(self.notice_rows(), []); self.stop_sdk(second); self.assert_preserved('QUEUED')

    def test_missing_synthetic_marker_refuses_process_without_database_or_configuration_changes(self):
        (self.root / '.local/attachment-schema7-test.marker').unlink()
        before = self.snapshot(); health = self.health_value()
        proc = self.sdk_child(); proc.wait(timeout=6)
        self.assertEqual(proc.returncode, 2); self.assertEqual(proc.stdout.read(), b''); self.assertEqual(proc.stderr.read(), b'')
        self.assertEqual(self.snapshot(), before); self.assertEqual(self.health_value(), health)
        self.assertEqual(self.used(), 1); self.locks_free()
