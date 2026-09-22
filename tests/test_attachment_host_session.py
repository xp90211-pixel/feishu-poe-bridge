import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
import time
import uuid
from unittest.mock import patch

from bridge.attachment_host_session import AttachmentHostSession
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.poe_test import ENTRY
from bridge.poe_text import history_hash
from test_attachment_repository import RepositoryFixture

ROOT = Path(__file__).resolve().parents[1]


class HostSessionTests(RepositoryFixture):
    def start_host(self, **kwargs):
        host = AttachmentHostSession(self.repo, **({'poll_interval': 0.05} | kwargs))
        host.__enter__(); self.addCleanup(host.close)
        return host

    def start_task(self, host, task_id=None):
        task_id = task_id or self.enqueue()['task_id']
        offer = host.start_transfer(task_id, tab_id=12, document_id='synthetic-document', target_url=ENTRY,
                                    observed_history_sha256=history_hash([]))
        return offer

    @staticmethod
    def request_for(offer, seq):
        return {'transfer_id': offer['transfer_id'], 'context_id': offer['context_id'], 'tab_id': 12,
                'document_id': 'synthetic-document', 'seq': seq}

    def assert_unlocked(self):
        with ProcessLock(self.root / '.local/browser-executor.lock'): pass

    def test_existing_executor_lock_excludes_second_session_and_releases_on_close(self):
        host = self.start_host()
        with self.assertRaises(BridgeError): self.start_host()
        host.close(); host.close()
        self.assertFalse(host._thread.is_alive())
        self.assert_unlocked()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_CLOSED'): host.__enter__()

    def test_failed_start_releases_lock_without_starting_watchdog(self):
        self.store.set_health(self.health)
        host = AttachmentHostSession(self.repo)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PREVIEW_GATEWAY_REQUIRED'): host.__enter__()
        self.assertEqual(host.status['state'], 'FAILED')
        self.assertIsNone(host._thread)
        self.assert_unlocked()

    def test_disconnect_clears_sender_holds_original_task_and_keeps_budget(self):
        host = self.start_host(); offer = self.start_task(host)
        host.request(self.request_for(offer, 0))
        self.assertGreater(host.status['buffered_bytes'], 0)
        host.close()
        self.assertEqual(host.status['state'], 'CLOSED')
        self.assertEqual(host.status['buffered_bytes'], 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('review_audit')), 1)
        self.assert_unlocked()
        with self.assertRaises(BridgeError): host.request(self.request_for(offer, 1))

    def test_idle_revocation_is_detected_without_another_browser_request(self):
        host = self.start_host(); self.start_task(host)
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        self.assertTrue(host.wait_closed(3), 'watchdog did not notice idle revocation')
        self.assertEqual(host.status['state'], 'FAILED')
        self.assertEqual(host.status['buffered_bytes'], 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assert_unlocked()

    def test_idle_monotonic_deadline_expires_while_wall_clock_does_not_advance(self):
        wall, elapsed = int(time.time() * 1000), [1000]
        host = self.start_host(clock=lambda: wall, monotonic=lambda: elapsed[0])
        self.start_task(host)
        elapsed[0] += 31000
        self.assertTrue(host.wait_closed(3))
        self.assertEqual(host.status['code'], 'ATTACHMENT_HOST_TRANSFER_EXPIRED')
        self.assertEqual(host.status['buffered_bytes'], 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_clock_rollback_stops_before_another_frame_can_be_returned(self):
        wall = [int(time.time() * 1000)]
        host = self.start_host(clock=lambda: wall[0]); offer = self.start_task(host)
        wall[0] -= 1
        with self.assertRaises(BridgeError): host.request(self.request_for(offer, 0))
        self.assertEqual(host.status['code'], 'ATTACHMENT_HOST_CLOCK_CHANGED')
        self.assertEqual(host.status['buffered_bytes'], 0)

    def test_completed_bytes_remain_subject_to_deadline_and_are_not_a_poe_success(self):
        elapsed = [1000]
        host = self.start_host(monotonic=lambda: elapsed[0]); offer = self.start_task(host)
        for seq, kind in enumerate(('begin', 'chunk', 'end')):
            self.assertEqual(host.request(self.request_for(offer, seq))['kind'], kind)
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'BYTES_TRANSFERRED')
        self.assertEqual(host.status['state'], 'OPEN')
        elapsed[0] += 31000
        self.assertTrue(host.wait_closed(3))
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_gateway_run_change_is_detected_even_with_no_active_transfer(self):
        host = self.start_host()
        self.store.set_health({**self.preview_health, 'run_id': uuid.uuid4().hex})
        self.assertTrue(host.wait_closed(3))
        self.assertEqual(host.status['code'], 'ATTACHMENT_GATEWAY_CHANGED')
        self.assert_unlocked()

    def test_monitor_storage_failure_clears_memory_and_next_session_recovers(self):
        host = self.start_host(poll_interval=1); self.start_task(host)
        with (patch.object(self.repo, 'check_host', side_effect=sqlite3.OperationalError('synthetic unavailable')),
              patch.object(self.repo, 'hold', side_effect=sqlite3.OperationalError('synthetic unavailable'))):
            status = host.check()
        self.assertEqual(status['code'], 'ATTACHMENT_REVIEW_WRITE_FAILED')
        self.assertEqual(status['buffered_bytes'], 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        host.close(); replacement = self.start_host()
        self.assertEqual(replacement.status['recovered_tasks'], 1)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_native_recovery_requires_a_held_project_executor_lock(self):
        self.claim_upload(self.enqueue()['task_id'])
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_EXECUTOR_LOCK_REQUIRED'):
            self.repo.recover_native_session(run_id=self.preview_health['run_id'], native_session='9' * 32,
                executor_lock=ProcessLock(self.root / '.local/browser-executor.lock'))
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        host = self.start_host()
        self.assertEqual(host.status['recovered_tasks'], 1)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')

    def test_wait_closed_requires_review_attempt_and_lock_release_to_finish(self):
        host = self.start_host(poll_interval=1); self.start_task(host)
        began, release = threading.Event(), threading.Event()
        original = self.repo.hold
        def delayed(*args, **kwargs):
            began.set()
            if not release.wait(3): raise RuntimeError('synthetic cleanup gate expired')
            return original(*args, **kwargs)
        with patch.object(self.repo, 'hold', side_effect=delayed):
            worker = threading.Thread(target=host.close); worker.start()
            try:
                self.assertTrue(began.wait(2))
                self.assertFalse(host.wait_closed(0))
                self.assertEqual(host._transfer.buffered_bytes, 0)
            finally:
                release.set(); worker.join(timeout=5)
        self.assertFalse(worker.is_alive())
        self.assertTrue(host.wait_closed(0))
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assert_unlocked()

    def test_status_has_no_identity_question_paths_or_task_identifiers(self):
        host = self.start_host(); self.start_task(host)
        self.assertEqual(set(host.status), {'state', 'code', 'recovered_tasks', 'active', 'buffered_bytes'})

    def child(self):
        (self.root / '.local/attachment-test-root.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_TEST_ROOT\n')
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
                                 str(ROOT / 'tests/attachment_host_process.py'), str(self.root)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=ROOT,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if stream and not stream.closed: stream.close()
        self.addCleanup(cleanup)
        return proc

    def child_read(self, proc):
        result = queue.Queue()
        def read():
            try: result.put(read_message(proc.stdout))
            except Exception as exc: result.put(exc)
        worker = threading.Thread(target=read, daemon=True); worker.start()
        self.addCleanup(lambda: worker.join(timeout=2))
        item = result.get(timeout=8)
        if isinstance(item, Exception): raise item
        return item

    def test_real_python_pipe_eof_closes_and_holds_task(self):
        task_id = self.enqueue()['task_id']; proc = self.child()
        self.assertEqual(self.child_read(proc)['state'], 'OPEN')
        write_message(proc.stdin, {'action': 'start', 'task_id': task_id})
        self.assertTrue(self.child_read(proc)['ok'])
        with self.assertRaises(BridgeError): self.start_host()
        proc.stdin.close(); proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 0)
        self.assertFalse(proc.stderr.read())
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)
        self.assert_unlocked()

    def test_real_killed_host_releases_os_lock_and_same_run_restart_holds_once(self):
        task_id = self.enqueue()['task_id']; proc = self.child()
        self.assertEqual(self.child_read(proc)['state'], 'OPEN')
        write_message(proc.stdin, {'action': 'start', 'task_id': task_id})
        self.assertTrue(self.child_read(proc)['ok'])
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        proc.kill(); proc.wait(timeout=8)
        self.assertFalse(proc.stderr.read())
        host = self.start_host()
        self.assertEqual(host.run_id, self.preview_health['run_id'])
        self.assertEqual(host.status['recovered_tasks'], 1)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(len(self.rows('review_audit')), 1)
        self.assertEqual(self.used(), 1)
        host.close(); final = self.start_host()
        self.assertEqual(final.status['recovered_tasks'], 0)
