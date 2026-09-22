from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
import sqlite3
import threading
import time
from unittest.mock import patch

from bridge.attachment_completion import (AttachmentCompletionSession, answer_ui, complete_request, AUDIT_TYPE)
from bridge.attachment_question_submit import AUDIT_TYPE as SUBMIT_AUDIT
from bridge.attachment_transfer import canonical, sha256
from bridge.domain import BridgeError
from bridge.poe_text import text_hash, question_display
from test_attachment_question_submit import QuestionSubmitFixture


class CompletionFixture(QuestionSubmitFixture):
    def start_complete(self, *, wait=True):
        with patch('test_attachment_question_submit.AttachmentQuestionSubmitSession', AttachmentCompletionSession):
            host = self.start_question()
        self.submit = host.authorize_question_submit(self.question_request)
        self.ui = answer_ui('https://poe.com/chat/synthetic1234', 'message-1001', 'message-1002', '海星73', 3)
        self.complete = complete_request(host._submit_record, self.job, self.ui, 'e'*32, 500)
        self.original_session = next(r for r in self.rows('poe_text_jobs') if r['task_id'] == self.task_id)['session_id']
        if wait: time.sleep(0.52)
        return host

    def result_rows(self):
        mid = sha256(('result:'+self.task_id).encode())[:40]
        return [row for row in self.rows('outbox') if row['id'] == mid]

    def succeeded(self):
        self.assert_preserved('SUCCEEDED')
        task = next(r for r in self.rows('tasks') if r['id'] == self.task_id)
        snapshot = json.loads(task['snapshot']); results = self.result_rows()
        self.assertEqual(len(results), 1); result = results[0]
        self.assertEqual((result['scope'], result['chat_id'], result['content']),
            (task['scope'], snapshot['reply_chat_id'], '[Poe / GPT-5.4-Nano]\n'+self.complete['ui']['answer']))
        self.assertEqual(task['result'], result['content'])
        proof = self.proof()
        self.assertEqual((proof['phase'], proof['chat_url'], proof['user_message_id'], proof['assistant_message_id'], proof['answer_hash']),
            ('ATTACHMENT_COMPLETED', self.ui['chat_url'], self.ui['user_message_id'], self.ui['assistant_message_id'], text_hash(self.complete['ui']['answer'])))
        session = next(r for r in self.rows('poe_text_sessions') if r['id'] == self.original_session)
        self.assertEqual(session['chat_url'], self.ui['chat_url'])
        self.assertEqual(json.loads(session['history']), [{'user_message_id':self.ui['user_message_id'],
            'assistant_message_id':self.ui['assistant_message_id'], 'question_hash':text_hash(question_display(snapshot['question'])),
            'answer_hash':text_hash(self.complete['ui']['answer'])}])
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)
        self.assertFalse(any(r['content'].startswith('附件任务已暂停') for r in self.rows('outbox')))
        self.assertEqual(self.host.status['buffered_bytes'], 0)

    def no_result(self):
        self.assertEqual(self.result_rows(), []); self.assertEqual(self.audits(AUDIT_TYPE), [])
        self.reviewed()


class AttachmentCompletionTests(CompletionFixture):
    def test_complete_commits_answer_history_and_exact_original_outbox_once(self):
        host = self.start_complete(); request = copy.deepcopy(self.complete)
        receipt = host.complete_answer(self.complete)
        self.assertEqual(request, self.complete); self.succeeded()
        self.assertEqual(receipt['submit_id'], self.submit['submit_id'])
        self.assertTrue(receipt['answer_recorded']); self.assertTrue(receipt['outbox_recorded'])
        self.assertFalse(receipt['poe_send_enabled']); self.assertFalse(receipt['upload_verified'])
        self.assertEqual(host.status['state'], 'CLOSED')
        self.assertEqual(self.result_rows()[0]['state'], 'PENDING')
        host.close(); self.succeeded()

    def test_parameter_readback_is_persisted_before_permit_even_if_answer_is_missing(self):
        host = self.start_complete(wait=False)
        row = next(r for r in self.rows('poe_text_parameter_checks') if r['task_id'] == self.task_id)
        self.assertEqual(row['before_submit_at'], host._submit_record['created_ms']/1000)
        self.assertEqual(json.loads(row['observed']), self.question_request['preparation']['parameters'])
        host.close(); self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_too_early_stability_claim_is_rejected_without_an_answer(self):
        host = self.start_complete(wait=False)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_OBSERVATION_TOO_EARLY'):
            host.complete_answer(self.complete)
        self.no_result()

    def test_changed_saved_parameter_readback_blocks_completion(self):
        host = self.start_complete()
        with host._mutex, self.store.transaction() as c:
            c.execute('UPDATE poe_text_parameter_checks SET config_version=config_version+1 WHERE task_id=?', (self.task_id,))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_PARAMETER_CHANGED'):
            host.complete_answer(self.complete)
        self.no_result()

    def test_duplicate_completion_cannot_replay_or_overwrite_success(self):
        host = self.start_complete(); host.complete_answer(self.complete)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_ALREADY_CLOSED'):
            host.complete_answer(self.complete)
        self.succeeded()

    def test_concurrent_completion_has_one_atomic_result(self):
        host = self.start_complete(); barrier = threading.Barrier(2)
        def call(_):
            barrier.wait()
            try: return host.complete_answer(copy.deepcopy(self.complete))
            except BridgeError as exc: return {'code': exc.code}
        with ThreadPoolExecutor(max_workers=2) as pool: results = list(pool.map(call, range(2)))
        self.assertEqual(sum(r.get('answer_recorded') is True for r in results), 1); self.succeeded()

    def test_lost_commit_ack_preserves_success_and_outbox_without_review_or_new_poe_work(self):
        host = self.start_complete(); original = self.store.transaction; once = [True]
        @contextmanager
        def lost():
            with original() as c: yield c
            if once[0]: once[0] = False; raise sqlite3.OperationalError('synthetic lost commit ack')
        with host._mutex, patch.object(self.store, 'transaction', lost):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_FAILED'):
                host.complete_answer(self.complete)
        self.succeeded()

    def test_outbox_conflict_is_not_overwritten_or_ignored(self):
        host = self.start_complete(); mid = sha256(('result:'+self.task_id).encode())[:40]
        with host._mutex, self.store.transaction() as c:
            c.execute('INSERT INTO outbox(id,scope,chat_id,content,created) VALUES(?,?,?,?,?)',
                (mid, 'synthetic-other-scope', 'synthetic-other-chat', 'preexisting', time.time()))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_RESULT_CONFLICT'):
            host.complete_answer(self.complete)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()
        self.assertEqual(self.result_rows()[0]['content'], 'preexisting')

    def test_failed_delivery_and_restart_preserve_answer_without_another_poe_task(self):
        host = self.start_complete(); host.complete_answer(self.complete)
        self.assertTrue(self.gateway.poll_once())  # queued acknowledgement
        self.transport.fail = True
        with self.assertLogs('bridge', level='ERROR'): self.assertTrue(self.gateway.poll_once())
        self.assertEqual(self.result_rows()[0]['state'], 'DELIVERY_UNKNOWN')
        sent = len(self.transport.items); self.reopen_service(); self.store.recover_delivery()
        self.assertFalse(self.gateway.poll_once()); self.assertEqual(len(self.transport.items), sent)
        self.succeeded()

    def test_active_attachment_refuses_new_command_and_completes_in_its_original_session(self):
        host = self.start_complete(); self.assertFalse(self.send('/new')['ok'])
        host.complete_answer(self.complete); self.succeeded()
        current = next(r for r in self.rows('poe_text_current') if r['scope'] == self.scope.key())
        self.assertEqual(current['session_id'], self.original_session)

    def test_changed_current_topic_pointer_does_not_redirect_the_frozen_answer(self):
        host = self.start_complete()
        # Synthetic persistence change exercises routing isolation independently
        # of /new, which is intentionally refused while this batch is active.
        with host._mutex, self.store.transaction() as c:
            c.execute('INSERT INTO poe_text_sessions(id,scope,created) VALUES(?,?,?)', ('d'*32,self.scope.key(),time.time()))
            c.execute('UPDATE poe_text_current SET session_id=? WHERE scope=?', ('d'*32,self.scope.key()))
        host.complete_answer(self.complete); self.succeeded()
        current = next(r for r in self.rows('poe_text_current') if r['scope'] == self.scope.key())
        self.assertNotEqual(current['session_id'], self.original_session)

    def test_another_session_chat_url_cannot_be_rebound_to_this_attachment(self):
        host = self.start_complete()
        old = next(r for r in self.rows('poe_text_sessions') if r['id'] != self.original_session and r['chat_url'])
        self.complete['ui']['chat_url'] = old['chat_url']
        self.complete['first_observation_sha256'] = sha256(canonical(self.complete['ui']))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_CHAT_ALREADY_BOUND'):
            host.complete_answer(self.complete)
        self.no_result()

    def test_another_task_message_id_cannot_be_claimed_by_this_attachment(self):
        host = self.start_complete()
        old = next(r for r in self.rows('poe_execution') if r['task_id'] != self.task_id and r['user_message_id'])
        self.complete['ui']['user_message_id'] = old['user_message_id']
        self.complete['first_observation_sha256'] = sha256(canonical(self.complete['ui']))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_CHAT_ALREADY_BOUND'):
            host.complete_answer(self.complete)
        self.no_result()

    def test_revocation_after_submit_stops_completion_without_restoring_used_budget(self):
        host = self.start_complete()
        with host._mutex, self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaises(BridgeError): host.complete_answer(self.complete)
        self.no_result()

    def test_original_deadline_is_not_renewed_for_completion(self):
        host = self.start_complete()
        with host._mutex, patch.object(host, '_clock', return_value=self.offer['deadline_ms']):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
                host.complete_answer(self.complete)
        self.no_result()

    def test_wrong_model_answer_is_recorded_verbatim_without_synthetic_correction(self):
        host = self.start_complete(); self.complete['ui']['answer'] = '山雀28，海星73'
        self.complete['first_observation_sha256'] = sha256(canonical(self.complete['ui']))
        host.complete_answer(self.complete); self.succeeded()

    def test_maximum_unicode_answer_stays_within_native_message_budget(self):
        host = self.start_complete(); self.complete['ui']['answer'] = '🐋'*4000
        self.complete['first_observation_sha256'] = sha256(canonical(self.complete['ui']))
        self.assertLess(len(canonical(self.complete)), 32768-2000)
        host.complete_answer(self.complete); self.succeeded()

    def test_completion_without_submit_is_refused(self):
        with patch('test_attachment_question_submit.AttachmentQuestionSubmitSession', AttachmentCompletionSession):
            host = self.start_question()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_SUBMIT_REQUIRED'):
            host.complete_answer({})
        self.no_result()

    def test_preexisting_parameter_row_rejects_submit_without_overwriting_it(self):
        with patch('test_attachment_question_submit.AttachmentQuestionSubmitSession', AttachmentCompletionSession):
            host = self.start_question()
        with host._mutex,self.store.transaction() as c:
            c.execute('INSERT INTO poe_text_parameter_checks VALUES(?,?,?,?,?,?,?,?)',
                (self.task_id,99,'a'*64,'{}','prior-document',10,time.time()-1,None))
        before=next(r for r in self.rows('poe_text_parameter_checks') if r['task_id']==self.task_id)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_COMPLETION_PARAMETER_CONFLICT'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(next(r for r in self.rows('poe_text_parameter_checks') if r['task_id']==self.task_id),before)
        self.assertEqual(self.audits(SUBMIT_AUDIT),[]);self.no_result()

    def test_failed_parameter_insert_rolls_back_submit_intent_before_any_permit(self):
        with patch('test_attachment_question_submit.AttachmentQuestionSubmitSession', AttachmentCompletionSession):
            host = self.start_question()
        original=self.store.transaction;once=[True]
        @contextmanager
        def injected():
            with original() as c:
                if once[0]:
                    once[0]=False
                    c.execute("CREATE TEMP TRIGGER parameter_fail BEFORE INSERT ON poe_text_parameter_checks BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with host._mutex,patch.object(self.store,'transaction',injected):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_QUESTION_SUBMIT_FAILED'):
                host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(SUBMIT_AUDIT),[])
        self.assertFalse(any(r['task_id']==self.task_id for r in self.rows('poe_text_parameter_checks')));self.no_result()

    def test_v8_preview_does_not_accept_the_completion_action(self):
        from bridge.attachment_question_native import AttachmentQuestionProtocol
        protocol = AttachmentQuestionProtocol(self.repo)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PAGE_NATIVE_ACTION_INVALID'):
            protocol.respond({'v':8, 'action':'answer_complete'})
        self.assertIsNone(protocol.host); self.assert_preserved('QUEUED')


def invalid_request(change):
    def test(self):
        host = self.start_complete(); change(self.complete)
        with self.assertRaises(BridgeError): host.complete_answer(self.complete)
        self.no_result()
    return test

for name, change in {
    'foreign_document': lambda r:r.update(document_id='different-document'),
    'foreign_tab': lambda r:r.update(tab_id=13),
    'foreign_context': lambda r:r.update(context_id='0'*64),
    'wrong_manifest': lambda r:r.update(manifest_sha256='0'*64),
    'wrong_question': lambda r:r.update(question_sha256='0'*64),
    'wrong_preparation': lambda r:r.update(preparation_sha256='0'*64),
    'renewed_deadline': lambda r:r.update(deadline_ms=r['deadline_ms']+100),
    'short_observation': lambda r:r.update(observation_interval_ms=499),
    'long_observation': lambda r:r.update(observation_interval_ms=5001),
    'changed_second_answer': lambda r:r['ui'].update(answer='changed'),
    'incomplete': lambda r:r['ui'].update(complete=False),
    'missing_file': lambda r:r['ui'].update(posted_files=2),
    'unverified_files': lambda r:r['ui'].update(exact_metadata_match=False),
    'caller_reply_target': lambda r:r.update(reply_chat_id='elsewhere'),
    'invalid_id': lambda r:r['ui'].update(user_message_id='temporary'),
    'equal_ids': lambda r:r['ui'].update(assistant_message_id=r['ui']['user_message_id']),
    'foreign_model_page': lambda r:r['ui'].update(chat_url='https://poe.com/another-bot'),
    'oversized_answer': lambda r:r['ui'].update(answer='x'*4001),
}.items():
    setattr(AttachmentCompletionTests, 'test_reject_'+name, invalid_request(change))


def rollback_test(table, action, condition):
    def test(self):
        host = self.start_complete(); original = self.store.transaction; once = [True]
        @contextmanager
        def injected():
            with original() as c:
                if once[0]:
                    once[0] = False
                    c.execute(f"CREATE TEMP TRIGGER completion_fail BEFORE {action} ON {table} WHEN {condition} "
                        "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with host._mutex, patch.object(self.store, 'transaction', injected):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COMPLETION_FAILED'):
                host.complete_answer(self.complete)
        self.no_result()
        session = next(r for r in self.rows('poe_text_sessions') if r['id'] == self.original_session)
        self.assertIsNone(session['chat_url']); self.assertEqual(session['history'], '[]')
        self.assertIsNone(self.proof()['answer_hash'])
    return test

for table, action, condition in (
    ('review_audit','INSERT',"NEW.object_type='attachment_answer_complete'"),
    ('tasks','UPDATE',"NEW.state='SUCCEEDED'"),
    ('attachment_upload_jobs','UPDATE',"NEW.phase='SUCCEEDED'"),
    ('poe_execution','UPDATE',"NEW.phase='ATTACHMENT_COMPLETED'"),
    ('poe_text_sessions','UPDATE',"NEW.chat_url IS NOT NULL"),
    ('outbox','INSERT',"NEW.content LIKE '[Poe / %'"),
):
    setattr(AttachmentCompletionTests, 'test_atomic_rollback_at_'+table, rollback_test(table, action, condition))
