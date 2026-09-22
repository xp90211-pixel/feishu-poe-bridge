from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
import sqlite3
import threading
from unittest.mock import patch

from bridge.attachment_question_submit import (AttachmentQuestionSubmitSession,
    submit_request, AUDIT_TYPE, PHASE, EXECUTION_PHASE)
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_selection_native import AttachmentSelectionProtocol
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError
from test_attachment_file_selection import SelectionFixture


class QuestionSubmitFixture(SelectionFixture):
    fresh_attachment_topic = True

    def start_question(self, *, observed=True, **kwargs):
        with patch('test_attachment_file_selection.AttachmentFileSelectionSession', AttachmentQuestionSubmitSession):
            host = self.start_selection(**kwargs)
        self.authorize()
        if observed: host.record_file_selection(self.result_request)
        snapshot = json.loads(next(r for r in self.rows('tasks') if r['id'] == self.task_id)['snapshot'])
        self.question_request = submit_request(host._intent_record, host._selection_record,
            self.job, snapshot, 'f' * 32)
        return host


class AttachmentQuestionSubmitTests(QuestionSubmitFixture):
    def test_one_committed_submit_permit_binds_original_question_and_all_selected_files(self):
        host = self.start_question(); before = copy.deepcopy(self.question_request)
        permit = host.authorize_question_submit(self.question_request)
        self.assertEqual(before, self.question_request)
        self.assertEqual((permit['poe_send_enabled'], permit['max_clicks']), (True, 1))
        self.assertFalse(permit['upload_verified']); self.assertFalse(permit['file_selection_enabled'])
        self.assertEqual(permit['deadline_ms'], self.offer['deadline_ms'])
        self.assertNotIn(permit['submit_id'], (permit['intent_id'], permit['selection_id']))
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], PHASE)
        self.assertEqual(self.proof()['phase'], EXECUTION_PHASE)
        self.assertIsNone(self.proof()['user_message_id']); self.assertIsNone(self.proof()['answer_hash'])
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)
        self.assertEqual(json.loads(self.audits(AUDIT_TYPE)[0]['decision'])['permit'], permit)
        self.assertEqual(host.check()['state'], 'OPEN'); self.assert_preserved('RUNNING')
        host.close(); self.reviewed()

    def test_selection_without_persisted_whole_batch_observation_cannot_authorize_send(self):
        host = self.start_question(observed=False)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_SELECTION_REQUIRED'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_duplicate_request_never_reissues_renews_or_restores_budget(self):
        host = self.start_question(); original = host.authorize_question_submit(self.question_request)
        self.question_request['request_id'] = 'e' * 32
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_ALREADY_AUTHORIZED'):
            host.authorize_question_submit(self.question_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)
        self.assertEqual(json.loads(self.audits(AUDIT_TYPE)[0]['decision'])['permit'], original)

    def test_reusing_an_earlier_request_id_is_refused(self):
        host = self.start_question(); self.question_request['request_id'] = host._selection_record['request']['request_id']
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_REQUEST_REUSED'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_concurrent_requests_commit_at_most_one_permit_then_hold(self):
        host = self.start_question(); barrier = threading.Barrier(2)
        def call():
            barrier.wait()
            try: return host.authorize_question_submit(copy.deepcopy(self.question_request))
            except BridgeError as exc: return {'code': exc.code}
        with ThreadPoolExecutor(max_workers=2) as pool: results = list(pool.map(lambda _: call(), range(2)))
        self.assertEqual(sum(r.get('poe_send_enabled') is True for r in results), 1)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1); self.reviewed()

    def test_sql_failure_rolls_back_submit_intent_and_preserves_previous_phase(self):
        host = self.start_question(); original = self.store.transaction; once = [True]
        @contextmanager
        def failed():
            with original() as c:
                if once[0]:
                    once[0] = False
                    c.execute("CREATE TEMP TRIGGER question_fail BEFORE UPDATE ON poe_execution "
                        "WHEN NEW.phase='ATTACHMENT_QUESTION_SUBMIT_INTENT' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with host._mutex, patch.object(self.store, 'transaction', failed):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_SUBMIT_FAILED'):
                host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), [])
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_FILE_CARDS_OBSERVED'); self.reviewed()

    def test_lost_commit_ack_keeps_intent_without_reissuing_a_click(self):
        host = self.start_question(); original = self.store.transaction; once = [True]
        @contextmanager
        def lost():
            with original() as c: yield c
            if once[0]: once[0] = False; raise sqlite3.OperationalError('synthetic lost acknowledgement')
        with host._mutex, patch.object(self.store, 'transaction', lost):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_SUBMIT_FAILED'):
                host.authorize_question_submit(self.question_request)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)
        self.assertEqual(self.proof()['phase'], EXECUTION_PHASE); self.reviewed()
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'], 0)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)

    def test_expiry_after_commit_returns_no_permit_and_keeps_review(self):
        mono = [1000]; host = self.start_question(monotonic=lambda: mono[0]); original = self.repo.check_claim
        def slow(claim): original(claim); mono[0] += 31000
        with host._mutex, patch.object(self.repo, 'check_claim', slow):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
                host.authorize_question_submit(self.question_request)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1); self.reviewed()

    def test_changed_submit_journal_is_detected_while_idle(self):
        host = self.start_question(); host.authorize_question_submit(self.question_request)
        with host._mutex, self.store.transaction() as c:
            record = json.loads(self.audits(AUDIT_TYPE)[0]['decision']); record['permit']['max_clicks'] = 2
            c.execute('UPDATE review_audit SET decision=? WHERE object_type=?', (canonical(record).decode(), AUDIT_TYPE))
        self.assertEqual(host.check()['state'], 'FAILED'); self.reviewed()

    def test_returned_permit_mutation_cannot_alter_durable_or_in_memory_authority(self):
        host = self.start_question(); permit = host.authorize_question_submit(self.question_request)
        permit['max_clicks'] = 100; self.question_request['question_sha256'] = '0' * 64
        self.assertEqual(host.check()['state'], 'OPEN')
        self.assertEqual(json.loads(self.audits(AUDIT_TYPE)[0]['decision'])['permit']['max_clicks'], 1)

    def test_downgrading_phase_cannot_hide_a_committed_submit_intent(self):
        host = self.start_question(); host.authorize_question_submit(self.question_request)
        with host._mutex, self.store.transaction() as c:
            c.execute("UPDATE attachment_upload_jobs SET phase='FILE_CARDS_OBSERVED'")
            c.execute("UPDATE poe_execution SET phase='ATTACHMENT_FILE_CARDS_OBSERVED' WHERE task_id=?", (self.task_id,))
        self.assertEqual(host.check()['state'], 'FAILED'); self.reviewed()
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1)

    def test_revoked_grant_prevents_the_new_submit_phase(self):
        host = self.start_question()
        with host._mutex, self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_UPLOAD_GRANT_INVALID'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_v7_selection_protocol_does_not_gain_question_send_capability(self):
        protocol = AttachmentSelectionProtocol(self.repo)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PAGE_NATIVE_ACTION_INVALID'):
            protocol.respond({'v': 7, 'action': 'question_submit'})
        self.assertIsNone(protocol.host); self.assert_preserved('QUEUED')


class ExistingConversationQuestionTests(QuestionSubmitFixture):
    fresh_attachment_topic = False

    def test_existing_history_cannot_use_first_turn_submit_inspection(self):
        host = self.start_question()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_FIRST_TURN_REQUIRED'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()


def invalid_request_test(change):
    def check(self):
        host = self.start_question(); change(self.question_request)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_QUESTION_REQUEST_INVALID'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()
    return check


for name, mutate in {
    'changed_question': lambda r: r.update(question_sha256='0' * 64),
    'changed_document': lambda r: r.update(document_id='replacement'),
    'extended_deadline': lambda r: r.update(deadline_ms=r['deadline_ms'] + 1),
    'partial_batch': lambda r: r['ui'].update(visible_files=1),
    'old_empty_question_receipt': lambda r: r['ui'].update(code='POE_ATTACHMENT_UI_MATCH'),
    'false_upload_claim': lambda r: r['ui'].update(upload_verified=True),
    'numeric_boolean': lambda r: r['ui'].update(question_matched=1),
    'rounded_metadata': lambda r: r['ui'].update(exact_metadata_match=False),
    'extra_page_text': lambda r: r['ui'].update(page_text='not persisted'),
    'missing_preparation': lambda r: r.pop('preparation'),
    'old_unprepared_format': lambda r: r.update(format='attachment_question_submit_request_v1'),
    'changed_parameter_value': lambda r: r['preparation']['parameters'].update(verbosity='high'),
    'changed_parameter_version': lambda r: r['preparation'].update(parameter_version=r['preparation']['parameter_version'] + 1),
    'parameter_numeric_boolean': lambda r: r['preparation']['parameters'].update(web_search=0),
    'panel_not_closed': lambda r: r['preparation'].update(panel_closed=False),
    'preparation_task_changed': lambda r: r['preparation'].update(task_id='e' * 32),
    'preparation_selection_changed': lambda r: r['preparation'].update(selection_id='e' * 32),
    'preparation_deadline_renewed': lambda r: r['preparation'].update(deadline_ms=r['deadline_ms'] + 1),
    'preparation_upload_claim': lambda r: r['preparation'].update(upload_verified=True),
}.items():
    setattr(AttachmentQuestionSubmitTests, 'test_reject_' + name, invalid_request_test(mutate))
