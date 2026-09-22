"""In-process persistence and protocol checks; no browser or Native subprocess."""
import copy
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid
from unittest.mock import patch

from bridge.attachment_completion_native import AttachmentCompletionHost, AttachmentCompletionProtocol
from bridge.attachment_failure_diagnostics import (BROWSER_AUDIT, CLOSE_AUDIT, CAPABILITY,
    FAILURE_PHASES, read_failure_diagnostics)
from bridge.attachment_transfer import canonical, sha256
from bridge.domain import BridgeError
from test_attachment_question_submit import QuestionSubmitFixture

ROOT = Path(__file__).resolve().parents[1]


class FailureFixture(QuestionSubmitFixture):
    def start_failure(self, *, submit=False):
        with patch('test_attachment_file_selection.AttachmentFileSelectionSession', AttachmentCompletionHost):
            host = self.start_selection()
        host.failure_diagnostics_enabled = True
        self.authorize()
        if submit:
            from bridge.attachment_question_submit import submit_request
            host.record_file_selection(self.result_request)
            snapshot = json.loads(next(row for row in self.rows('tasks') if row['id'] == self.task_id)['snapshot'])
            request = submit_request(host._intent_record, host._selection_record, self.job, snapshot, 'f'*32)
            host.authorize_question_submit(request)
        self.failure = {'format': CAPABILITY, 'code': 'ATTACHMENT_PAGE_FAILED' if submit else 'POE_FILE_SELECTION_UI_UNVERIFIED',
            'phase': 'SUBMITTING' if submit else 'SELECTING', 'native_requests': 4 if submit else 2,
            'submit_attempted': False, 'completion_intent': 'NOT_REQUESTED',
            **{k: self.offer[k] for k in ('transfer_id', 'context_id', 'manifest_sha256', 'deadline_ms')},
            **{k: self.job[k] for k in ('tab_id', 'document_id')}}
        return host

    def diagnostic(self):
        return read_failure_diagnostics(self.store.path, self.task_id)


class AttachmentFailureDiagnosticsTests(FailureFixture):
    def test_first_browser_cause_and_later_close_are_independent_and_immutable(self):
        host = self.start_failure(); original = copy.deepcopy(self.failure); proof = self.proof()
        used = self.rows('poe_text_grants')
        receipt = host.record_browser_failure(self.failure)
        self.assertEqual(self.failure, original)
        self.assertEqual(receipt['request_sha256'], sha256(canonical(original)))
        self.assertTrue(receipt['recorded']); self.assertFalse(receipt['poe_send_enabled'])
        host.close(); before = self.rows('review_audit')
        self.failure['code'] = 'POE_FILE_SELECTION_BYTES_CHANGED'
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BROWSER_FAILURE_CLOSED'):
            host.record_browser_failure(self.failure)
        host.close(); self.assertEqual(self.rows('review_audit'), before)
        self.assertEqual(self.proof(), proof); self.assertEqual(self.rows('poe_text_grants'), used)
        self.reviewed()
        view = self.diagnostic()
        self.assertEqual(view['specific_browser_code'], original['code'])
        self.assertEqual(view['browser_failure']['request'], original)
        self.assertEqual(view['native_close']['code'], 'ATTACHMENT_HOST_DISCONNECTED')
        self.assertTrue(view['native_close']['browser_failure_recorded'])
        self.assertEqual(len(self.audits(BROWSER_AUDIT)), 1); self.assertEqual(len(self.audits(CLOSE_AUDIT)), 1)

    def test_page_false_submit_claim_never_erases_a_persisted_submit_intent(self):
        host = self.start_failure(submit=True); proof = self.proof()
        submit = self.audits('attachment_question_submit_intent')
        host.record_browser_failure(self.failure); host.close(); self.reviewed()
        self.assertEqual(self.proof(), proof)
        self.assertEqual(self.audits('attachment_question_submit_intent'), submit)
        view = self.diagnostic()
        self.assertEqual(view['browser_failure']['execution_phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT')
        self.assertEqual(view['specific_browser_cause'], 'NOT_OBTAINED')

    def test_payload_binding_types_fixed_vocabulary_and_stage_are_enforced(self):
        host = self.start_failure(); proof = self.proof()
        for key, value in [('code', 'POE_ARBITRARY_TEXT'), ('code', 'POE_FILE_SELECTION_CARDS_OBSERVED'),
                ('code', '<script>run()</script>'), ('document_id', 'wrong-document'), ('tab_id', True),
                ('tab_id', 13), ('transfer_id', '0'*32), ('context_id', '0'*64), ('manifest_sha256', '0'*64),
                ('deadline_ms', self.offer['deadline_ms']+1), ('phase', 'OBSERVING'), ('native_requests', 1),
                ('native_requests', True), ('submit_attempted', True), ('completion_intent', 'RECORDED'),
                ('message', 'private page content')]:
            with self.subTest(key=key, value=value):
                with self.assertRaises(BridgeError): host.record_browser_failure({**self.failure, key: value})
                self.assertEqual(self.audits(BROWSER_AUDIT), []); self.assertEqual(self.proof(), proof)
                self.assert_preserved('RUNNING')
        host.close(); self.reviewed()

    def test_expired_report_does_not_create_evidence_or_renew_deadline(self):
        host = self.start_failure(); host._deadline = int(time.time()*1000)-1
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
            host.record_browser_failure(self.failure)
        host.close(); self.reviewed()
        self.assertEqual(self.audits(BROWSER_AUDIT), [])
        self.assertEqual(self.diagnostic()['specific_browser_cause'], 'NOT_OBTAINED')

    def test_failed_diagnostic_insert_rolls_back_without_a_success_receipt(self):
        host = self.start_failure(); proof = self.proof()
        transaction = self.store.transaction
        @contextmanager
        def fail_insert():
            with transaction() as c:
                c.execute("CREATE TRIGGER fail_diagnostic BEFORE INSERT ON review_audit "
                          "WHEN NEW.object_type='attachment_browser_failure' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                try: yield c
                finally: c.execute('DROP TRIGGER fail_diagnostic')
        with patch.object(self.store, 'transaction', fail_insert):
            with self.assertRaises(sqlite3.IntegrityError): host.record_browser_failure(self.failure)
        self.assertEqual(self.audits(BROWSER_AUDIT), []); self.assertEqual(self.proof(), proof)
        host.close(); self.reviewed(); self.assertEqual(self.diagnostic()['browser_evidence'], 'NOT_OBTAINED')

    def test_no_browser_report_means_no_inferred_browser_cause(self):
        host = self.start_failure(); host.close(); self.reviewed()
        view = self.diagnostic()
        self.assertEqual(view['browser_evidence'], 'NOT_OBTAINED'); self.assertIsNone(view['browser_failure'])
        self.assertIsNone(view['specific_browser_code']); self.assertFalse(view['native_close']['browser_failure_recorded'])

    def test_read_only_view_preserves_all_tables_and_rejects_damaged_evidence(self):
        host = self.start_failure(); host.record_browser_failure(self.failure); host.close()
        tables = ['tasks','poe_execution','review_audit','poe_text_grants','attachment_upload_grants','outbox']
        before = {name: self.rows(name) for name in tables}
        self.diagnostic(); self.assertEqual({name: self.rows(name) for name in tables}, before)
        with self.store.transaction() as c:
            c.execute("UPDATE review_audit SET decision='{}' WHERE object_type=?", (BROWSER_AUDIT,))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_DIAGNOSTIC_RECORD_INVALID'): self.diagnostic()

    def test_python_and_packaged_js_use_the_same_fixed_code_phase_contract(self):
        source = (ROOT/'extension/attachment-failure-contract.mjs').read_text(encoding='utf-8')
        groups = json.loads(re.search(r'export const FAILURE_GROUPS=(\{.*?\});', source, re.S)[1])
        expected = {code: frozenset(group['phases']) for group in groups.values() for code in group['codes']}
        self.assertEqual(FAILURE_PHASES, expected)
        self.assertTrue(all(len(code) <= 64 for code in expected))

    def test_legacy_hello_remains_unchanged_and_new_action_requires_negotiation(self):
        protocol = AttachmentCompletionProtocol(self.repo)
        self.addCleanup(protocol.close)
        def request(action, **fields):
            base = {'v':9,'action':action,'seq':protocol.sequence+1,'nonce':str(uuid.uuid4()),**fields}
            if action != 'hello': base.update(session=protocol.host.native_session, run_id=protocol.host.run_id)
            return protocol.respond(base)
        hello = request('hello', capabilities=protocol.capabilities)
        self.assertEqual(hello['capabilities'], protocol.capabilities)
        self.assertFalse(protocol.host.failure_diagnostics_enabled)
        request('candidate'); request('start', **self.job)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BROWSER_FAILURE_NOT_NEGOTIATED'):
            request('browser_failure', task_id=self.task_id, request={})
        self.assertEqual(self.audits(BROWSER_AUDIT), []); self.assertEqual(self.audits(CLOSE_AUDIT), [])
