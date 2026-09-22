from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import hashlib
import json
import sqlite3
import time
from unittest.mock import patch

from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_lifecycle import AttachmentLifecycle
from bridge.attachment_notices import message
from bridge.attachment_transfer import canonical, sha256
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from test_attachment_lifecycle import LifecycleFixture


class NoticeFixture(LifecycleFixture):
    def start_host(self, **kwargs):
        host = AttachmentHostSession(self.repo, **({'poll_interval': 0.05} | kwargs))
        host.__enter__(); self.addCleanup(host.close)
        return host

    def start_transfer(self, host):
        return host.start_transfer(self.task_id, tab_id=self.job['tab_id'], document_id=self.job['document_id'],
            target_url=self.job['target_url'], observed_history_sha256=self.job['history_sha256'])

    def assert_review(self):
        self.assert_terminal('NEEDS_REVIEW')
        self.assertEqual(len(self.notices()), 1)
        row = self.notices()[0]
        self.assertEqual(row['scope'], self.scope.key()); self.assertEqual(row['chat_id'], self.scope.chat_id)
        self.assertEqual(row['content'], message('NEEDS_REVIEW'))
        self.assertEqual(row['id'], hashlib.sha256(('attachment-lifecycle:'+self.task_id+':NEEDS_REVIEW').encode()).hexdigest()[:40])
        self.assertEqual(len([r for r in self.rows('review_audit') if r['object_id'] == self.task_id]), 1)
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass

    @contextmanager
    def deny_write(self, action, table):
        original = self.store.transaction
        @contextmanager
        def denied():
            with original() as c:
                c.set_authorizer(lambda a,b,_c,_d,_e: sqlite3.SQLITE_DENY if (a,b)==(action,table) else sqlite3.SQLITE_OK)
                try: yield c
                finally: c.set_authorizer(None)
        with patch.object(self.store, 'transaction', denied): yield


class AttachmentNoticeTests(NoticeFixture):
    def test_disconnect_notifies_original_route_once_across_host_and_lifecycle_recovery(self):
        host = self.start_host(); self.start_transfer(host)
        self.assertGreater(host.status['buffered_bytes'], 0)
        host.close(); self.assertTrue(host.wait_closed(0)); self.assertEqual(host.status['buffered_bytes'], 0)
        self.assert_review(); before = self.image()
        self.repo.hold(host._claim)
        replacement = self.start_host(); self.assertEqual(replacement.status['recovered_tasks'], 0); replacement.close()
        with self.locked() as locks: self.assertEqual(self.lifecycle.recover(**locks)['recovered'], 0)
        self.assertEqual(self.image(), before)

    def test_idle_upload_revocation_queues_notice_without_another_frame(self):
        host = self.start_host(); self.start_transfer(host)
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        self.assertTrue(host.wait_closed(3)); self.assertEqual(host.status['buffered_bytes'], 0)
        self.assert_review()

    def test_revoked_owner_access_still_notifies_only_the_original_durable_route(self):
        host = self.start_host(); self.start_transfer(host)
        original = self.access.read_bytes()
        try:
            self.access.write_bytes(b'{}')
            self.assertTrue(host.wait_closed(3)); self.assertEqual(host.status['buffered_bytes'], 0)
        finally: self.access.write_bytes(original)
        self.assert_review()

    def test_missing_live_policy_does_not_prevent_stopping_consumed_work(self):
        host = self.start_host(); self.start_transfer(host)
        original = self.path.read_bytes()
        try:
            self.path.unlink()
            self.assertTrue(host.wait_closed(3)); self.assertEqual(host.status['buffered_bytes'], 0)
        finally: self.path.write_bytes(original)
        self.assert_review()

    def test_monotonic_timeout_notifies_with_unchanged_execution_and_budget(self):
        wall, elapsed = int(time.time()*1000), [1000]
        host = self.start_host(clock=lambda: wall, monotonic=lambda: elapsed[0]); self.start_transfer(host)
        execution = self.rows('poe_execution'); elapsed[0] += 31000
        self.assertTrue(host.wait_closed(3)); self.assertEqual(host.status['code'], 'ATTACHMENT_HOST_TRANSFER_EXPIRED')
        self.assertEqual(self.rows('poe_execution'), execution); self.assert_review()

    def test_concurrent_holds_create_one_audit_one_notice_and_keep_first_error(self):
        claim = self.claim_attachment()
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(lambda _: self.repo.hold(claim, 'ATTACHMENT_HOST_DISCONNECTED'), range(4)))
        self.repo.hold(claim, 'ATTACHMENT_TRANSFER_INTERRUPTED')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['error'], 'ATTACHMENT_HOST_DISCONNECTED')
        self.assert_review()

    def test_explicit_recovery_first_then_host_uses_the_same_review_receipt(self):
        claim = self.claim_attachment()
        with self.locked() as locks: self.assertEqual(self.lifecycle.recover(**locks)['recovered'], 1)
        before = self.image(); self.repo.hold(claim)
        host = self.start_host(); self.assertEqual(host.status['recovered_tasks'], 0); host.close()
        self.assertEqual(self.image(), before); self.assert_review()

    def test_unknown_delivery_is_not_resent_after_gateway_and_host_reconstruction(self):
        claim = self.claim_attachment(); self.repo.hold(claim); self.transport.fail = True
        with self.assertLogs('bridge', level='ERROR'): self.assertTrue(self.gateway.poll_once())
        self.assertEqual(self.notices()[0]['state'], 'DELIVERY_UNKNOWN')
        self.reopen_service(); self.store.recover_delivery(); self.repo.hold(claim)
        host = self.start_host(); host.close()
        self.assertFalse(self.gateway.poll_once()); self.assertEqual(len(self.transport.items), 1)
        self.assert_review()

    def test_inflight_notice_becomes_unknown_without_requeue_or_new_notice(self):
        claim = self.claim_attachment(); self.repo.hold(claim)
        delivery = self.store.claim_delivery(); self.assertEqual(delivery['id'], self.notices()[0]['id'])
        self.reopen_service(); self.store.recover_delivery(); self.repo.hold(claim)
        with self.locked() as locks: self.assertEqual(AttachmentLifecycle(self.store).recover(**locks)['recovered'], 0)
        self.assertIsNone(self.store.claim_delivery()); self.assertEqual(self.notices()[0]['state'], 'DELIVERY_UNKNOWN')
        self.assert_review()


class AttachmentNoticeFailureTests(NoticeFixture):
    def test_five_sql_failure_stages_roll_back_state_revocation_audit_and_notice(self):
        claim = self.claim_attachment(); before = self.image()
        targets = [(sqlite3.SQLITE_UPDATE, table) for table in ('tasks', 'attachment_upload_jobs', 'attachment_upload_grants')]
        targets += [(sqlite3.SQLITE_INSERT, table) for table in ('review_audit', 'outbox')]
        for action, table in targets:
            with self.subTest(table=table), self.deny_write(action, table):
                with self.assertRaises(sqlite3.DatabaseError): self.repo.hold(claim)
            self.assertEqual(self.image(), before)
        self.repo.hold(claim); self.assert_review()

    def test_failed_host_notice_write_releases_memory_and_lock_then_new_session_recovers_once(self):
        host = self.start_host(poll_interval=1); self.start_transfer(host); before = self.image()
        with self.deny_write(sqlite3.SQLITE_INSERT, 'outbox'): host.close()
        self.assertTrue(host.wait_closed(0)); self.assertEqual(host.status['code'], 'ATTACHMENT_REVIEW_WRITE_FAILED')
        self.assertEqual(host.status['buffered_bytes'], 0); self.assertEqual(self.image(), before)
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass
        replacement = self.start_host(); self.assertEqual(replacement.status['recovered_tasks'], 1); replacement.close()
        self.assert_review()
        with self.locked() as locks: self.assertEqual(self.lifecycle.recover(**locks)['recovered'], 0)

    def test_missing_review_receipt_blocks_repeat_recovery_and_close_without_repair(self):
        claim = self.claim_attachment(); self.repo.hold(claim)
        with self.store.transaction() as c: c.execute('DELETE FROM outbox WHERE id=?', (self.notices()[0]['id'],))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.repo.hold(claim)
        with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.start_host()
        with self.locked() as locks:
            with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.lifecycle.recover(**locks)
            with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'):
                self.lifecycle.close_review(self.task_id, confirmed=True, **locks)
        self.assertEqual(self.image(), before); self.assert_preserved('NEEDS_REVIEW')

    def test_existing_notice_cannot_be_overwritten_or_accepted_as_a_new_transition(self):
        claim = self.claim_attachment(); key = 'attachment-lifecycle:'+self.task_id+':NEEDS_REVIEW'
        for content in ('conflicting synthetic notice', message('NEEDS_REVIEW')):
            with self.subTest(content=content):
                with self.store.transaction() as c: self.store.emit(c, key, self.scope.key(), self.scope.chat_id, content)
                before = self.image()
                with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.repo.hold(claim)
                self.assertEqual(self.image(), before)
                with self.store.transaction() as c: c.execute('DELETE FROM outbox WHERE id=?', (self.notices()[0]['id'],))
        self.repo.hold(claim); self.assert_review()

    def test_changed_frozen_route_cannot_notify_a_different_chat_even_with_rehashed_snapshot(self):
        claim = self.claim_attachment()
        with self.store.transaction() as c:
            snapshot = json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?', (self.task_id,)).fetchone()[0])
            snapshot['reply_chat_id'] = 'different-synthetic-chat'; serialized = canonical(snapshot)
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (serialized.decode(), self.task_id))
            c.execute('UPDATE attachment_upload_jobs SET snapshot_sha256=? WHERE task_id=?', (sha256(serialized), self.task_id))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'OWNER_CHANGED'): self.repo.hold(claim)
        self.assertEqual(self.image(), before); self.assertEqual(self.notices(), [])

    def test_changed_audit_or_delivery_state_is_reported_without_recreating_a_notice(self):
        claim = self.claim_attachment(); self.repo.hold(claim)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='CORRUPTED' WHERE id=?", (self.notices()[0]['id'],))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.repo.hold(claim)
        self.assertEqual(self.image(), before)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='PENDING' WHERE id=?", (self.notices()[0]['id'],))
            c.execute("UPDATE review_audit SET decision='CHANGED' WHERE object_id=?", (self.task_id,))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'AUDIT_CHANGED'): self.repo.hold(claim)
        self.assertEqual(self.image(), before)

    def test_lifecycle_audit_cannot_falsely_report_a_refund_or_resubmission(self):
        claim = self.claim_attachment()
        with self.locked() as locks: self.lifecycle.recover(**locks)
        with self.store.transaction() as c:
            row = c.execute("SELECT id,decision FROM review_audit WHERE object_id=?", (self.task_id,)).fetchone()
            detail = json.loads(row['decision']); detail['quota_restored'] = True
            c.execute('UPDATE review_audit SET decision=? WHERE id=?', (canonical(detail).decode(), row['id']))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'AUDIT_CHANGED'): self.repo.hold(claim)
        self.assertEqual(self.image(), before); self.assert_preserved('NEEDS_REVIEW')
