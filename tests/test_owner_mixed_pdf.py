"""Frozen single PDF uses the mixed FIFO, quota and existing Native PDF protocol."""
from importlib.util import find_spec
import json
import unittest

from bridge.attachment_acceptance import PDF_FORMAT
from bridge.attachment_completion_native import AttachmentPdfCompletionProtocol, serve_pdf_completion
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_formats import TXT, PDF, PNG
from bridge.domain import BridgeError
from bridge.owner_mixed import MODE, EXECUTOR, MixedAttachmentRepository
from bridge.owner_mixed_entry import mixed_status
from pdf_fixture import pdf_bytes
import test_owner_mixed as mixed_checks
import test_attachment_start_target as target_checks
import test_attachment_pdf_native as pdf_checks


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class MixedPdfGatewayTests(mixed_checks.MixedGatewayTests):
    attachment_profile = PDF
    attachment_contents = [('mixed.pdf', pdf_bytes())]
    attachment_answer = 'CEDAR84'
    case_format = PDF_FORMAT

    def test_status_help_and_settings_report_the_frozen_pdf_profile(self):
        before = self.snapshot()
        status = mixed_status(self.root)
        self.assertTrue(status['ok'], status)
        self.assertEqual(status['attachment_file_profile'], PDF)
        self.assertEqual(self.snapshot(), before)
        runtime = self.ready()
        self.assertEqual(runtime._gateway.attachment_drafts.profile, PDF)
        self.assertIn('单份PDF', self.command(runtime, '/help')['text'])
        settings = json.loads(self.command(runtime, '/settings')['text'])
        self.assertEqual(settings['attachment_file_profile'], PDF)
        self.assertEqual(self.health_value()['attachment_file_profile'], PDF)

    def test_frozen_pdf_case_cannot_use_txt_or_png_repository(self):
        before = self.snapshot()
        for profile in (TXT, PNG):
            with self.subTest(profile=profile):
                drafts = AttachmentDrafts(self.store, self.policy, self.source, profile=profile)
                with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH'):
                    MixedAttachmentRepository(self.store, drafts)
                self.assertEqual(self.snapshot(), before)


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class MixedPdfNativeTests(mixed_checks.MixedRegisteredNativeTests):
    attachment_profile = PDF
    attachment_contents = [('mixed-native.pdf', pdf_bytes())]
    attachment_answer = 'CEDAR84'
    case_format = PDF_FORMAT
    completion_protocol = AttachmentPdfCompletionProtocol
    serve_protocol = staticmethod(serve_pdf_completion)

    test_pdf_case_cannot_start_over_legacy_txt_protocol = pdf_checks.PdfNativeTests.test_pdf_case_cannot_start_over_legacy_txt_protocol
    test_missing_posted_pdf_is_reviewed_without_partial_answer_or_retry = pdf_checks.PdfNativeTests.test_missing_posted_pdf_is_reviewed_without_partial_answer_or_retry


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class MixedPdfStartTargetTests(target_checks.PdfStartTargetTests):
    def enqueue(self):
        result = super().enqueue()
        self.preview_health = {**self.preview_health, 'mode':MODE, 'executor':EXECUTOR,
            'schema7_owner_mixed':True, 'owner_text_enabled':True, 'poe_send_enabled':True,
            'attachment_acceptance_enabled':True, 'poe_attachment_upload_support':True}
        self.store.set_health(self.preview_health)
        self.repo = MixedAttachmentRepository(self.store, self.drafts)
        return result

    def test_mixed_flag_alone_does_not_grant_start_permission(self):
        self.store.set_health({**self.preview_health, 'owner_text_enabled':False})
        before = self.state()
        with self.assertRaises(BridgeError):
            self.inspect()
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
