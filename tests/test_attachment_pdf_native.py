"""Optional PDF: real Python Native pipes and shipped browser bundle, synthetic DOM."""
from importlib.util import find_spec
import json
import unittest

from bridge.attachment_acceptance import PDF_FORMAT, FORMAT, load_case
from bridge.attachment_completion_native import AttachmentPdfCompletionProtocol, serve_pdf_completion, serve_completion_preview
from bridge.attachment_formats import PDF
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError
from pdf_fixture import pdf_bytes
import test_attachment_acceptance_native as native_checks
import test_attachment_completion_browser_process as browser_checks


@unittest.skipUnless(find_spec('pypdf'),'optional PDF parser not installed')
class PdfNativeTests(native_checks.AcceptanceNativeTests):
    attachment_profile=PDF
    attachment_contents=[('case.pdf',pdf_bytes())]
    attachment_answer='CEDAR84'
    case_format=PDF_FORMAT
    completion_protocol=AttachmentPdfCompletionProtocol
    serve_protocol=staticmethod(serve_pdf_completion)

    def test_pdf_case_cannot_start_over_legacy_txt_protocol(self):
        before={name:self.rows(name) for name in ['tasks','poe_execution','attachment_upload_jobs','poe_text_grants']}
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH'):
            serve_completion_preview(self.repo,None)
        self.assertEqual({name:self.rows(name) for name in before},before)

    def test_pdf_file_cannot_be_relabelled_as_legacy_acceptance_case(self):
        path=self.root/'.local/attachment-acceptance.json'
        case=json.loads(path.read_bytes());case['format']=FORMAT;path.write_bytes(canonical(case))
        with self.assertRaises(BridgeError):load_case(self.root)

    def test_missing_posted_pdf_is_reviewed_without_partial_answer_or_retry(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'missing_file')

    def test_pdf_lost_submit_permission_is_reviewed_without_any_click(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'lost_submit_permit')
