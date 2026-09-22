"""Actual owned-process termination across SQLite completion boundaries."""
from contextlib import closing
import copy
import json
from pathlib import Path
import sys
import time

from bridge.attachment_completion import AUDIT_TYPE as ANSWER_AUDIT
from bridge.attachment_finalization import AUDIT_TYPE as FINAL_AUDIT
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_question_submit import AUDIT_TYPE as SUBMIT_AUDIT
from bridge.attachment_transfer import canonical, sha256
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.poe_text import question_display, text_hash
from test_attachment_question_submit import QuestionSubmitFixture
import test_attachment_upload_intent_process as process_fixture

ROOT = Path(__file__).resolve().parents[1]
ANSWER = '[Poe / GPT-5.4-Nano]\n海星73'


class AttachmentCompletionCrashTests(QuestionSubmitFixture):
    spawn = process_fixture.AttachmentUploadIntentProcessTests.spawn
    read = process_fixture.AttachmentUploadIntentProcessTests.read

    def stop_at_commit(self, fault):
        (self.root / '.local/attachment-completion-crash.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_CRASH\n')
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        proc = self.spawn([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT / 'tests/attachment_completion_crash_process.py'), str(self.root)])
        write_message(proc.stdin, {'job': self.job, 'fault': fault})
        self.assertEqual(self.read(proc), {'checkpoint': 'SUBMITTED'})
        before = {table: copy.deepcopy(self.rows(table)) for table in (
            'poe_text_grants', 'poe_text_sessions', 'poe_text_parameter_checks',
            'attachment_files', 'attachment_drafts', 'attachment_upload_grants')}
        submitted = copy.deepcopy(self.audits(SUBMIT_AUDIT))
        self.assertEqual(len(submitted), 1)
        frozen = next(row['snapshot'] for row in self.rows('tasks') if row['id'] == self.task_id)
        proof = copy.deepcopy(self.proof())
        write_message(proc.stdin, {'action': 'complete'})
        self.assertEqual(self.read(proc), {'checkpoint': fault.upper(), 'transaction_result_present': True})
        self.assertIsNone(proc.poll())
        proc.kill()  # Only the child returned by this test's Popen is terminated.
        self.assertNotEqual(proc.wait(timeout=8), 0)
        self.assertEqual(proc.stderr.read(), b'')
        self.assertIsNone(read_message(proc.stdout))  # No completion receipt escaped.
        with ProcessLock(self.root / '.local/browser-executor.lock'):
            pass
        self.reopen_service()
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('PRAGMA quick_check').fetchone()[0], 'ok')

        committed = fault == 'after_commit'
        self.assert_preserved('SUCCEEDED' if committed else 'RUNNING')
        self.assertEqual(self.audits(SUBMIT_AUDIT), submitted)
        self.assertEqual(self.rows('poe_text_grants'), before['poe_text_grants'])
        self.assertEqual(self.rows('poe_text_parameter_checks'), before['poe_text_parameter_checks'])
        self.assertEqual(next(row['snapshot'] for row in self.rows('tasks') if row['id'] == self.task_id), frozen)
        result_id = sha256(('result:' + self.task_id).encode())[:40]
        results = [row for row in self.rows('outbox') if row['id'] == result_id]
        self.assertEqual(len(results), int(committed))
        self.assertEqual(len(self.audits(ANSWER_AUDIT)), int(committed))
        self.assertEqual(len(self.audits(FINAL_AUDIT)), int(committed))
        if committed:
            self.assertEqual((results[0]['scope'], results[0]['chat_id'], results[0]['content'], results[0]['state']),
                (self.scope.key(), self.scope.chat_id, ANSWER, 'PENDING'))
            self.assertEqual((self.proof()['phase'], self.proof()['answer_hash']),
                ('ATTACHMENT_COMPLETED', text_hash('海星73')))
            completion = json.loads(self.audits(ANSWER_AUDIT)[0]['decision'])
            final = json.loads(self.audits(FINAL_AUDIT)[0]['decision'])
            self.assertEqual(final['completion_id'], completion['completion_id'])
            self.assertEqual(final['completion_sha256'], sha256(canonical(completion)))
            self.assertFalse(final['poe_resubmitted'])
            self.assertFalse(final['quota_restored'])
            session_id = next(row['session_id'] for row in self.rows('poe_text_jobs') if row['task_id'] == self.task_id)
            for prior in before['poe_text_sessions']:
                expected = prior if prior['id'] != session_id else {**prior,
                    'chat_url': 'https://poe.com/chat/synthetic1234',
                    'history': canonical([{'user_message_id': 'message-1001', 'assistant_message_id': 'message-1002',
                        'question_hash': text_hash(question_display(json.loads(frozen)['question'])),
                        'answer_hash': text_hash('海星73')}]).decode()}
                self.assertEqual(next(row for row in self.rows('poe_text_sessions') if row['id'] == prior['id']), expected)
            expected_files = [{**row, 'state': 'COMPLETED', 'file_key': None}
                if row['draft_id'] == self.draft_id else row for row in before['attachment_files']]
            self.assertEqual(self.rows('attachment_files'), expected_files)
            expected_drafts = [{**row, 'state': 'COMPLETED'} if row['id'] == self.draft_id else row
                for row in before['attachment_drafts']]
            self.assertEqual(self.rows('attachment_drafts'), expected_drafts)
            self.assertEqual(self.rows('attachment_upload_grants'), [
                {**row, 'revoked': 1} if row['consumed_task_id'] == self.task_id else row
                for row in before['attachment_upload_grants']])
        else:
            self.assertEqual(self.proof(), proof)
            self.assertEqual(self.proof()['phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT')
            for table in before:
                self.assertEqual(self.rows(table), before[table], table)

        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'], int(not committed))
        recovered = {table: self.rows(table) for table in (
            'tasks', 'poe_execution', 'poe_text_grants', 'poe_text_sessions', 'outbox', 'review_audit')}
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'], 0)
        self.assertEqual({table: self.rows(table) for table in recovered}, recovered)
        self.assert_preserved('SUCCEEDED' if committed else 'NEEDS_REVIEW')
        self.assertEqual(self.audits(SUBMIT_AUDIT), submitted)
        self.assertEqual(self.rows('poe_text_grants'), before['poe_text_grants'])
        if not committed:
            self.assert_review_notice()
        self.assertTrue(self.gateway.poll_once())  # Original queued receipt.
        self.assertTrue(self.gateway.poll_once())  # One answer or one review notice.
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(sum(row['content'] == ANSWER for row in self.transport.items), int(committed))
        self.assertEqual(sum(row['content'].startswith('附件任务已暂停') for row in self.transport.items), int(not committed))
        self.assertTrue(all(row['chat_id'] == self.scope.chat_id for row in self.transport.items))
        self.reopen_service()
        self.store.recover_delivery()
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.transport.items), 2)
        self.assert_preserved('SUCCEEDED' if committed else 'NEEDS_REVIEW')

    def test_kill_before_answer_commit_rolls_back_and_recovers_review_once(self):
        self.stop_at_commit('before_commit')

    def test_kill_after_answer_commit_preserves_result_and_delivers_once(self):
        self.stop_at_commit('after_commit')
