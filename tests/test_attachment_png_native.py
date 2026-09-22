"""PNG through actual Python Native pipes and the shipped page bundle."""
import json
from bridge.attachment_acceptance import PNG_FORMAT, FORMAT, PDF_FORMAT, load_case
from bridge.attachment_completion_native import AttachmentPngCompletionProtocol,serve_png_completion,serve_pdf_completion,serve_completion_preview
from bridge.attachment_formats import PNG
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError
from png_fixture import png_bytes
import test_attachment_acceptance_native as native_checks
import test_attachment_completion_browser_process as browser_checks

class PngNativeTests(native_checks.AcceptanceNativeTests):
    attachment_profile=PNG
    attachment_contents=[('case.png',png_bytes())]
    attachment_answer='3'
    case_format=PNG_FORMAT
    completion_protocol=AttachmentPngCompletionProtocol
    serve_protocol=staticmethod(serve_png_completion)

    def test_png_cannot_use_txt_or_pdf_protocol(self):
        before={name:self.rows(name) for name in ['tasks','poe_execution','attachment_upload_jobs','poe_text_grants']}
        for serve in [serve_completion_preview,serve_pdf_completion]:
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH'):serve(self.repo,None)
        self.assertEqual({name:self.rows(name) for name in before},before)

    def test_png_case_cannot_be_relabelled_as_txt_or_pdf(self):
        path=self.root/'.local/attachment-acceptance.json';case=json.loads(path.read_bytes())
        for wrong in [FORMAT,PDF_FORMAT]:
            path.write_bytes(canonical({**case,'format':wrong}))
            with self.assertRaises(BridgeError):load_case(self.root)

    def test_missing_posted_image_stops_without_partial_answer(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'missing_file')

    def test_lost_question_permit_never_clicks_send(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'lost_submit_permit')
