from contextlib import contextmanager
import json
import sqlite3
import time
from unittest.mock import patch

from bridge.attachment_file_selection import (AttachmentFileSelectionSession, selection_request,
    result_request, AUDIT_INTENT, AUDIT_RESULT, INTENT_PHASE, OBSERVED_PHASE)
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_page_native import AttachmentPageProtocol
from bridge.attachment_selection_native import AttachmentSelectionProtocol
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError
from bridge.domain import Incoming
from bridge.attachment_commands import AttachmentCommandRouter
from bridge.poe_text import OwnerTextService
from test_attachment_upload_intent import IntentFixture


class SelectionFixture(IntentFixture):
    def start_selection(self, **kwargs):
        # Reuse the original byte transfer fixture, but opt into the new session.
        with patch('test_attachment_upload_intent.AttachmentUploadIntentSession', AttachmentFileSelectionSession):
            host = self.start(**kwargs)
        self.intent_receipt = host.record_upload_intent(self.request)
        self.selection_request = selection_request(host._intent_record, self.job, 'a' * 32)
        return host

    def authorize(self):
        self.permit = self.host.authorize_file_selection(self.selection_request)
        self.result_request = result_request(self.permit, self.job)
        return self.permit

    def audits(self, kind):
        return [r for r in self.rows('review_audit') if r['object_type'] == kind]


class AttachmentFileSelectionTests(SelectionFixture):
    def test_committed_permit_and_result_bind_three_original_files_without_upload_or_send_claim(self):
        host = self.start_selection()
        self.assertFalse(self.intent_receipt['file_selection_enabled'])
        permit = self.authorize()
        self.assertTrue(permit['file_selection_enabled']); self.assertFalse(permit['poe_send_enabled'])
        self.assertFalse(permit['upload_verified']); self.assertEqual(permit['deadline_ms'], self.offer['deadline_ms'])
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], INTENT_PHASE)
        with self.store.transaction() as c: self.repo._bound(c, host._claim)
        self.assertEqual(host.check()['state'], 'OPEN')
        reply = host.record_file_selection(self.result_request)
        self.assertTrue(reply['file_cards_observed']); self.assertFalse(reply['file_selection_enabled'])
        self.assertFalse(reply['upload_verified']); self.assertFalse(reply['poe_send_enabled'])
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], OBSERVED_PHASE)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_FILE_CARDS_OBSERVED')
        self.assertEqual(self.proof()['permit'], self.intent_receipt['intent_id'])
        self.assertEqual(host.check()['state'], 'OPEN')
        self.assert_preserved('RUNNING'); host.close(); self.reviewed()
        self.assertEqual(len(self.audits(AUDIT_INTENT)), 1); self.assertEqual(len(self.audits(AUDIT_RESULT)), 1)

    def test_request_without_committed_intent_is_refused(self):
        host = self.start_selection()
        host._intent_record = None
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_NOT_READY'):
            host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(self.audits(AUDIT_INTENT), [])

    def test_result_without_distinct_selection_permit_is_refused(self):
        host = self.start_selection()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_PERMIT_REQUIRED'):
            host.record_file_selection({})
        self.reviewed()

    def test_duplicate_permission_never_reissues_or_renews(self):
        host = self.start_selection(); permit = self.authorize()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_ALREADY_AUTHORIZED'):
            host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_INTENT)), 1)
        self.assertEqual(json.loads(self.audits(AUDIT_INTENT)[0]['decision'])['permit'], permit)

    def test_duplicate_result_is_not_a_second_permit_or_success(self):
        host = self.start_selection(); self.authorize(); host.record_file_selection(self.result_request)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_RESULT_ALREADY_RECORDED'):
            host.record_file_selection(self.result_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_RESULT)), 1)

    def test_selection_input_aliases_cannot_change_persisted_grant(self):
        host = self.start_selection(); permit = self.authorize()
        permit['selection_id'] = 'e' * 32; self.selection_request['tab_id'] += 1
        self.assertEqual(host.check()['state'], 'OPEN')
        self.assertNotEqual(json.loads(self.audits(AUDIT_INTENT)[0]['decision'])['permit']['selection_id'], permit['selection_id'])

    def test_permit_for_changed_document_is_refused(self):
        host = self.start_selection(); self.selection_request['document_id'] = 'replacement'
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_REQUEST_INVALID'):
            host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(self.audits(AUDIT_INTENT), [])

    def test_result_cannot_claim_upload_completion_or_permission_to_send(self):
        host = self.start_selection(); self.authorize(); self.result_request['result']['upload_verified'] = True
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_RESULT_UNVERIFIED'):
            host.record_file_selection(self.result_request)
        self.reviewed(); self.assertEqual(self.audits(AUDIT_RESULT), [])

    def test_partial_ui_success_cannot_be_recorded_as_verified_cards(self):
        host = self.start_selection(); self.authorize(); self.result_request['result']['input_bytes_verified'] = False
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_RESULT_UNVERIFIED'):
            host.record_file_selection(self.result_request)
        self.reviewed()

    def test_boolean_substitution_for_event_count_is_rejected(self):
        host = self.start_selection(); self.authorize(); self.result_request['result']['events_dispatched'] = True
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_RESULT_UNVERIFIED'):
            host.record_file_selection(self.result_request)
        self.reviewed()

    def test_unknown_or_extra_result_data_is_not_persisted(self):
        host = self.start_selection(); self.authorize(); self.result_request['result']['page_text'] = 'do not persist'
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_RESULT_UNVERIFIED'):
            host.record_file_selection(self.result_request)
        self.reviewed(); self.assertNotIn('do not persist', canonical(self.rows('review_audit')).decode())

    def test_last_authority_read_expiry_prevents_returning_a_permit(self):
        mono = [1000]; host = self.start_selection(monotonic=lambda: mono[0])
        original = self.repo.check_claim
        def slow(claim):
            original(claim); mono[0] += 31000
        with host._mutex, patch.object(self.repo, 'check_claim', slow):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
                host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_INTENT)), 1)

    def test_sql_failure_before_commit_rolls_back_selection_pair(self):
        host = self.start_selection(); original = self.store.transaction; once = [True]
        @contextmanager
        def failing():
            with original() as c:
                if once[0]:
                    once[0] = False
                    c.execute("CREATE TEMP TRIGGER selection_fail BEFORE UPDATE ON poe_execution "
                        "WHEN NEW.phase='ATTACHMENT_FILE_SELECTION_INTENT' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with host._mutex, patch.object(self.store, 'transaction', failing):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_FAILED'):
                host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(self.audits(AUDIT_INTENT), [])
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_UPLOAD_INTENT')

    def test_lost_commit_ack_retains_permit_and_requires_review(self):
        host = self.start_selection(); original = self.store.transaction; once = [True]
        @contextmanager
        def lost():
            with original() as c: yield c
            if once[0]: once[0] = False; raise sqlite3.OperationalError('lost acknowledgement')
        with host._mutex, patch.object(self.store, 'transaction', lost):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_FAILED'):
                host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_INTENT)), 1)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_FILE_SELECTION_INTENT')
        with AttachmentHostSession(self.repo) as replacement: self.assertEqual(replacement.status['recovered_tasks'], 0)

    def test_lost_result_ack_keeps_observation_but_never_claims_submission(self):
        host = self.start_selection(); self.authorize(); original = self.store.transaction; once = [True]
        @contextmanager
        def lost():
            with original() as c: yield c
            if once[0]: once[0] = False; raise sqlite3.OperationalError('lost acknowledgement')
        with host._mutex, patch.object(self.store, 'transaction', lost):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SELECTION_FAILED'):
                host.record_file_selection(self.result_request)
        self.reviewed(); self.assertEqual(len(self.audits(AUDIT_RESULT)), 1)
        self.assertIsNone(self.proof()['user_message_id']); self.assertIsNone(self.proof()['answer_hash'])

    def test_tampered_permit_is_detected_by_idle_watchdog(self):
        host = self.start_selection(); self.authorize()
        with host._mutex, self.store.transaction() as c:
            record = json.loads(self.audits(AUDIT_INTENT)[0]['decision'])
            record['permit']['deadline_ms'] += 1
            c.execute('UPDATE review_audit SET decision=? WHERE object_type=?', (canonical(record).decode(), AUDIT_INTENT))
        self.assertEqual(host.check()['state'], 'FAILED'); self.reviewed()

    def test_old_v6_protocol_cannot_request_selection(self):
        protocol = AttachmentPageProtocol(self.repo)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PAGE_NATIVE_ACTION_INVALID'):
            protocol.respond({'v': 6, 'action': 'selection_permit'})
        self.assertIsNone(protocol.host); self.assert_preserved('QUEUED')

    def test_v7_rejects_old_capabilities_before_opening_host(self):
        protocol = AttachmentSelectionProtocol(self.repo)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PAGE_NATIVE_HELLO_INVALID'):
            protocol.respond({'v': 7, 'action': 'hello', 'seq': 1,
                'nonce': '12345678-1234-1234-1234-123456789abc',
                'capabilities': ['attachment_bytes_v1', 'attachment_upload_intent_v1']})
        self.assertIsNone(protocol.host); self.assert_preserved('QUEUED')

    def test_status_and_cancel_keep_both_new_phases_and_original_task(self):
        host = self.start_selection(); self.authorize()
        owner = OwnerTextService(self.store, self.catalog, self.allowed, self.policy,
            parameters_enabled=True, attachment_drafts=self.drafts)
        router = AttachmentCommandRouter(self.repo, owner)
        for stage in (INTENT_PHASE, OBSERVED_PHASE):
            for index, text in enumerate(('/status', '/files task '+self.task_id, '/files')):
                reply = router.handle(Incoming(self.scope, stage+'-status-'+str(index), text))
                self.assertTrue(reply['ok'], reply); self.assertIn(stage, reply['text'])
            reply = router.handle(Incoming(self.scope, stage+'-cancel', '/cancel '+self.task_id))
            self.assertFalse(reply['ok']); self.assert_preserved('RUNNING')
            if stage == INTENT_PHASE: host.record_file_selection(self.result_request)
        self.assertEqual(host.check()['state'], 'OPEN')

    def test_revoked_upload_grant_prevents_selection_even_with_old_intent_receipt(self):
        host = self.start_selection()
        with host._mutex, self.store.transaction() as c:
            c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_UPLOAD_GRANT_INVALID'):
            host.authorize_file_selection(self.selection_request)
        self.reviewed(); self.assertEqual(self.audits(AUDIT_INTENT), [])
