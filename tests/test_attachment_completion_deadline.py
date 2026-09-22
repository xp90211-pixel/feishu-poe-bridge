"""Completion transaction deadline boundaries in isolated synthetic databases.

Only the Host's injected wall/monotonic clocks advance. These tests do not
change the system clock or claim a real-service natural-expiry acceptance.
"""
from contextlib import contextmanager
import copy
import sqlite3
from unittest.mock import patch

from bridge.attachment_completion import AUDIT_TYPE as ANSWER_AUDIT
from bridge.attachment_finalization import AUDIT_TYPE as FINAL_AUDIT, finalize_batch
from bridge.attachment_question_submit import AUDIT_TYPE as SUBMIT_AUDIT
from bridge.domain import BridgeError
from test_attachment_completion import CompletionFixture


class AttachmentCompletionDeadlineTests(CompletionFixture):
    def assert_committed_and_delivered_once(self, grants):
        self.succeeded()
        self.assertEqual(self.rows('poe_text_grants'), grants)
        self.assertEqual(len(self.audits(FINAL_AUDIT)), 1)
        self.assertEqual(len(self.audits(ANSWER_AUDIT)), 1)
        self.assertEqual(self.result_rows()[0]['state'], 'PENDING')
        self.assertTrue(self.gateway.poll_once())  # Original queued receipt.
        self.assertTrue(self.gateway.poll_once())  # Original answer only.
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(self.result_rows()[0]['state'], 'SENT')
        self.assertEqual(sum(row['content'] == '[Poe / GPT-5.4-Nano]\n海星73'
                             for row in self.transport.items), 1)
        self.succeeded()

    def test_deadline_during_finalization_rolls_back_answer_and_keeps_submit_intent(self):
        host = self.start_complete()
        submitted = copy.deepcopy(self.audits(SUBMIT_AUDIT))
        grants = copy.deepcopy(self.rows('poe_text_grants'))
        sessions = copy.deepcopy(self.rows('poe_text_sessions'))
        with host._mutex:
            clock = [host._clock(), host._monotonic()]

            def expires_inside_transaction(connection, before, completion):
                result = finalize_batch(connection, before, completion)
                self.assertTrue(connection.in_transaction)
                clock[:] = [self.offer['deadline_ms'], host._mono_deadline]
                return result

            with patch.object(host, '_clock', lambda: clock[0]), \
                    patch.object(host, '_monotonic', lambda: clock[1]), \
                    patch('bridge.attachment_finalization.finalize_batch', expires_inside_transaction):
                with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
                    host.complete_answer(self.complete)

        self.no_result()
        self.assertEqual(self.audits(FINAL_AUDIT), [])
        self.assertEqual(self.audits(SUBMIT_AUDIT), submitted)
        self.assertEqual(self.rows('poe_text_grants'), grants)
        self.assertEqual(self.rows('poe_text_sessions'), sessions)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT')
        self.assertIsNone(self.proof()['answer_hash'])
        self.assertEqual(next(row['state'] for row in self.rows('attachment_drafts')
                              if row['id'] == self.draft_id), 'SEALED')
        files = [row for row in self.rows('attachment_files') if row['draft_id'] == self.draft_id]
        self.assertTrue(all(row['state'] == 'READY' and self.drafts._path(row['id']).is_file()
                            for row in files))

    @contextmanager
    def deadline_after_committed_transaction(self, host, *, lose_ack=False):
        original = self.store.transaction
        once = [True]
        clock = [host._clock(), host._monotonic()]

        @contextmanager
        def commit_then_expire():
            with original() as connection:
                yield connection
            if once[0]:
                once[0] = False
                # Store.transaction has committed and closed its connection.
                # A separate connection must already see the durable result.
                with original() as persisted:
                    self.assertEqual(persisted.execute('SELECT state FROM tasks WHERE id=?',
                                                       (self.task_id,)).fetchone()[0], 'SUCCEEDED')
                clock[:] = [self.offer['deadline_ms'], host._mono_deadline]
                if lose_ack:
                    raise sqlite3.OperationalError('synthetic commit acknowledgement lost at deadline')

        with patch.object(host, '_clock', lambda: clock[0]), \
                patch.object(host, '_monotonic', lambda: clock[1]), \
                patch.object(self.store, 'transaction', commit_then_expire):
            yield
        self.assertFalse(once[0])

    def test_deadline_after_commit_keeps_success_and_delivers_original_answer_once(self):
        host = self.start_complete()
        grants = copy.deepcopy(self.rows('poe_text_grants'))
        with host._mutex, self.deadline_after_committed_transaction(host):
            receipt = host.complete_answer(self.complete)
        self.assertTrue(receipt['answer_recorded'])
        self.assertTrue(receipt['outbox_recorded'])
        self.assertFalse(receipt['poe_send_enabled'])
        self.assertEqual(host.status['state'], 'CLOSED')
        self.assert_committed_and_delivered_once(grants)

    def test_deadline_with_lost_commit_ack_preserves_one_success_and_no_pause_notice(self):
        host = self.start_complete()
        grants = copy.deepcopy(self.rows('poe_text_grants'))
        with host._mutex, self.deadline_after_committed_transaction(host, lose_ack=True):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_FAILED'):
                host.complete_answer(self.complete)
        self.assert_committed_and_delivered_once(grants)
