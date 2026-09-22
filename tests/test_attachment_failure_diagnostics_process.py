"""New diagnostic path only; no changes to the Native-exit investigation fixtures."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from importlib.util import find_spec

from bridge.attachment_acceptance import FORMAT
from bridge.attachment_failure_diagnostics import read_failure_diagnostics
from bridge.attachment_transfer import sha256
import test_attachment_acceptance_native as native_checks
from test_attachment_question_submit import QuestionSubmitFixture

ROOT = Path(__file__).resolve().parents[1]


class FailureProcessFixture(QuestionSubmitFixture):
    budget = 2
    case_format = FORMAT
    attachment_contents = [('synthetic.txt', b'SYNTHETIC42\n')]
    enqueue = native_checks.AcceptanceNativeTests.enqueue

    def scenario(self, name):
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        process = subprocess.run(['node', 'tests/attachment_failure_diagnostics_process_client.mjs'], cwd=ROOT,
            input=json.dumps({'root': str(self.root), 'python': sys.executable, 'scenario': name,
                'file_profile': getattr(self, 'attachment_profile', 'txt_v1')})+'\n',
            text=True, encoding='utf-8', capture_output=True, timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(process.stderr, '')
        result = json.loads(process.stdout)
        self.assertFalse(result['real_poe_used']); self.assertFalse(result['real_feishu_used'])
        return result

    def diagnostic(self):
        return read_failure_diagnostics(self.store.path, self.task_id)

    def assert_no_answer(self):
        self.assertEqual(self.audits('attachment_answer_complete'), [])
        self.assertFalse(any(row['id'] == sha256(('result:'+self.task_id).encode())[:40] for row in self.rows('outbox')))


@unittest.skipUnless(shutil.which('node'), 'Node required')
class AttachmentFailureDiagnosticsProcessTests(FailureProcessFixture):
    def check_interruption(self, after_submit):
        result = self.scenario('interrupted_after_submit' if after_submit else 'interrupted_before_submit')
        self.reviewed(); self.assert_no_answer()
        self.assertEqual(len(self.audits('attachment_browser_failure')), 1, result)
        view = self.diagnostic()
        self.assertEqual(view['specific_browser_code'], 'ATTACHMENT_COMPLETION_USER_INTERACTION')
        self.assertEqual(result['status']['browser_failure_receipt'], 'RECORDED')
        self.assertEqual(len(result['reports']), 1)
        self.assertEqual((result['assignments'], result['clicks']), (1, int(after_submit)))
        self.assertEqual(view['browser_failure']['request']['submit_attempted'], after_submit)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT' if after_submit else 'ATTACHMENT_FILE_CARDS_OBSERVED')
        self.assertEqual(len(self.audits('attachment_question_submit_intent')), int(after_submit))
        self.assertTrue(view['native_close']['browser_failure_recorded'])

    def test_user_interruption_before_submit_preserves_first_cause(self):
        self.check_interruption(False)

    def test_user_interruption_after_submit_preserves_intent_and_first_cause(self):
        self.check_interruption(True)

    def test_known_selection_error_reaches_native_before_disconnect(self):
        result = self.scenario('selection')
        self.assertEqual(result['first_failure']['code'], 'POE_FILE_SELECTION_UI_UNVERIFIED')
        self.assertEqual(result['status']['code'], 'POE_FILE_SELECTION_UI_UNVERIFIED')
        self.assertEqual((result['assignments'], result['clicks']), (1, 0))
        self.reviewed()
        records = self.audits('attachment_browser_failure')
        self.assertEqual(len(records), 1, {'browser': result, 'job': self.rows('attachment_upload_jobs')})
        view = self.diagnostic()
        self.assertEqual(view['browser_failure']['job_phase'], 'FILE_SELECTION_INTENT')
        self.assertEqual(view['browser_failure']['execution_phase'], 'ATTACHMENT_FILE_SELECTION_INTENT')
        self.assertEqual(view['specific_browser_code'], result['first_failure']['code'])
        self.assertEqual(result['status']['browser_failure_receipt'], 'RECORDED')
        self.assertTrue(view['native_close']['browser_failure_recorded']); self.assert_no_answer()

    def test_committed_failure_with_lost_ack_keeps_first_cause_and_one_report(self):
        result = self.scenario('lost_failure_ack'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['status']['browser_failure_receipt'], 'UNKNOWN')
        self.assertEqual(len(result['reports']), 1)
        self.assertEqual(self.diagnostic()['specific_browser_code'], 'POE_FILE_SELECTION_UI_UNVERIFIED')

    def test_dropped_report_is_unknown_and_local_view_does_not_guess_page_cause(self):
        result = self.scenario('dropped_failure'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['status']['browser_failure_receipt'], 'UNKNOWN')
        self.assertEqual(len(result['reports']), 1)
        view = self.diagnostic()
        self.assertEqual(view['browser_evidence'], 'NOT_OBTAINED')
        self.assertIsNone(view['specific_browser_code']); self.assertFalse(view['native_close']['browser_failure_recorded'])

    def test_ordinary_exception_with_forged_code_stays_generic(self):
        result = self.scenario('ordinary'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['status']['code'], 'ATTACHMENT_PAGE_FAILED')
        view = self.diagnostic()
        self.assertEqual(view['browser_failure']['request']['code'], 'ATTACHMENT_PAGE_FAILED')
        self.assertEqual(view['specific_browser_cause'], 'NOT_OBTAINED')
        self.assertNotIn('private webpage text', json.dumps(self.rows('review_audit')))

    def test_post_submit_failure_keeps_submit_evidence_and_no_answer(self):
        result = self.scenario('missing_file'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['clicks'], 1)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT')
        self.assertEqual(len(self.audits('attachment_question_submit_intent')), 1)
        view = self.diagnostic()
        self.assertEqual(view['specific_browser_code'], 'POE_ATTACHMENT_POSTED_COUNT_MISMATCH')
        self.assertTrue(view['browser_failure']['request']['submit_attempted'])

    def test_lost_submit_permission_has_no_inferred_browser_cause_or_retry(self):
        result = self.scenario('lost_submit_ack'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['clicks'], 0)
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_QUESTION_SUBMIT_INTENT')
        self.assertEqual(self.diagnostic()['browser_evidence'], 'NOT_OBTAINED')

    def test_queued_duplicate_diagnostic_cannot_overwrite_first_record(self):
        result = self.scenario('duplicate_failure'); self.reviewed(); self.assert_no_answer()
        self.assertEqual(len(result['reports']), 2)
        self.assertEqual(len(self.audits('attachment_browser_failure')), 1)
        self.assertEqual(self.diagnostic()['specific_browser_code'], 'POE_FILE_SELECTION_UI_UNVERIFIED')

    def check_success(self, scenario):
        result = self.scenario(scenario); self.assert_preserved('SUCCEEDED')
        self.assertEqual((result['assignments'], result['clicks']), (1, 1))
        self.assertEqual(len(self.audits('attachment_answer_complete')), 1)
        self.assertEqual(self.audits('attachment_browser_failure'), [])
        self.assertEqual(self.audits('attachment_native_close'), [])
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_COMPLETED')
        return result

    def test_success_does_not_gain_failure_diagnostics(self): self.check_success('success')
    def test_lost_answer_ack_cannot_turn_success_into_failure(self): self.check_success('lost_answer_ack')
    def test_late_diagnostic_after_answer_commit_cannot_change_success(self): self.check_success('late_after_success')
    def test_legacy_wire_capability_sequence_still_completes(self):
        result = self.check_success('legacy_success')
        self.assertNotIn('attachment_browser_failure_v1', result['hello_capabilities'])


def invalid_case(scenario, code):
    def check(self):
        result = self.scenario(scenario); self.reviewed(); self.assert_no_answer()
        self.assertEqual(result['last_native_reply']['code'], code)
        self.assertEqual(self.audits('attachment_browser_failure'), [])
        self.assertEqual(result['status']['code'], 'POE_FILE_SELECTION_UI_UNVERIFIED')
        self.assertEqual((result['assignments'], result['clicks']), (1, 0))
        self.assertEqual(self.proof()['phase'], 'ATTACHMENT_FILE_SELECTION_INTENT')
    return check


for _scenario, _code in {
    'wrong_task': 'ATTACHMENT_PAGE_NATIVE_TASK_CHANGED',
    'wrong_document': 'ATTACHMENT_BROWSER_FAILURE_BINDING_CHANGED',
    'wrong_context': 'ATTACHMENT_BROWSER_FAILURE_BINDING_CHANGED',
    'wrong_transfer': 'ATTACHMENT_BROWSER_FAILURE_BINDING_CHANGED',
    'wrong_stage': 'ATTACHMENT_BROWSER_FAILURE_INVALID',
    'wrong_session': 'ATTACHMENT_PAGE_NATIVE_SESSION_INVALID',
    'unknown_code': 'ATTACHMENT_BROWSER_FAILURE_INVALID',
    'extra_payload': 'ATTACHMENT_BROWSER_FAILURE_INVALID',
    'unnegotiated': 'ATTACHMENT_BROWSER_FAILURE_NOT_NEGOTIATED',
}.items():
    setattr(AttachmentFailureDiagnosticsProcessTests, 'test_native_rejects_'+_scenario, invalid_case(_scenario, _code))


@unittest.skipUnless(shutil.which('node') and find_spec('pypdf'), 'Node and optional PDF parser required')
class AttachmentPdfFailureDiagnosticsProcessTests(FailureProcessFixture):
    from bridge.attachment_acceptance import PDF_FORMAT as case_format
    from pdf_fixture import pdf_bytes
    attachment_profile = 'pdf_single_v1'
    attachment_contents = [('synthetic.pdf', pdf_bytes())]
    test_pdf_selection_failure_uses_negotiated_v11 = AttachmentFailureDiagnosticsProcessTests.test_known_selection_error_reaches_native_before_disconnect


@unittest.skipUnless(shutil.which('node'), 'Node required')
class AttachmentPngFailureDiagnosticsProcessTests(FailureProcessFixture):
    from bridge.attachment_acceptance import PNG_FORMAT as case_format
    from png_fixture import png_bytes
    attachment_profile = 'png_single_v1'
    attachment_contents = [('synthetic.png', png_bytes())]
    test_png_post_submit_failure_uses_negotiated_v12 = AttachmentFailureDiagnosticsProcessTests.test_post_submit_failure_keeps_submit_evidence_and_no_answer
