"""Two text pages keep the single-file byte, budget and original-topic contract."""
import copy
from importlib.util import find_spec
import io
import json
import unittest
from unittest.mock import Mock, patch

from bridge.attachment_formats import PDF, PDF_VERSION, validate_file
from bridge.attachment_binding import FrozenAttachmentBatch
from bridge.attachment_transfer import sha256
from bridge.domain import BridgeError
from bridge.pdf_validator import inspect_pdf
from pdf_fixture import pdf_bytes, pdf_pages
import test_attachment_binding as binding_checks
import test_attachment_pdf as pdf_checks


def text_stream(text):
    return b'BT /F1 12 Tf 25 100 Td (' + text + b') Tj ET\n'


PAGES = (text_stream(b'CEDAR84'), text_stream(b'BROOK27'))


class PdfPageReportTests(unittest.TestCase):
    def test_only_integer_one_or_two_pages_and_exact_byte_proof_are_accepted(self):
        data = pdf_bytes()
        report = dict(code='FILE_PDF_VALID', pages=1, parser_version=PDF_VERSION, sha256=sha256(data))
        for pages in (1, 2):
            with self.subTest(pages=pages), patch('bridge.attachment_formats.subprocess.run',
                    return_value=Mock(returncode=0, stdout=json.dumps({**report, 'pages':pages}).encode())):
                self.assertEqual(validate_file('case.pdf', data, profile=PDF), 'application/pdf')
        invalid = [{**report, 'pages':value} for value in (True, False, 1.0, 2.0, 0, 3, '2', None, [], {})]
        invalid += [{k:v for k,v in report.items() if k != 'pages'}, {**report, 'unexpected':True},
                    {**report, 'sha256':'0'*64}, {**report, 'parser_version':'0.0.0'}]
        for value in invalid:
            with self.subTest(report=value), patch('bridge.attachment_formats.subprocess.run',
                    return_value=Mock(returncode=0, stdout=json.dumps(value).encode())):
                with self.assertRaisesRegex(BridgeError, 'FILE_PDF_INVALID'):
                    validate_file('case.pdf', data, profile=PDF)


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class TwoPagePdfParserTests(unittest.TestCase):
    def test_actual_two_pages_have_distinct_text_and_original_byte_hash(self):
        from pypdf import PdfReader
        for compressed in (False, True):
            data = pdf_pages(PAGES, compressed=compressed)
            with self.subTest(compressed=compressed):
                self.assertEqual(inspect_pdf(data), dict(code='FILE_PDF_VALID', pages=2,
                    parser_version=PDF_VERSION, sha256=sha256(data)))
                reader = PdfReader(io.BytesIO(data), strict=True)
                try:
                    self.assertEqual([p.extract_text().strip() for p in reader.pages], ['CEDAR84', 'BROOK27'])
                finally:
                    reader.close()
                self.assertEqual(validate_file('case.pdf', data, profile=PDF), 'application/pdf')
        self.assertEqual(inspect_pdf(pdf_bytes())['pages'], 1)

    def test_each_page_requires_text_and_third_page_is_rejected(self):
        for contents in ((PAGES[0], b''), (PAGES[0], text_stream(b'   ')),
                         (b'', PAGES[1]), (*PAGES, text_stream(b'THIRD'))):
            with self.subTest(contents=contents):
                self.assertEqual(inspect_pdf(pdf_pages(contents))['code'], 'FILE_PDF_SHAPE_REJECTED')

    def test_second_page_geometry_and_dangerous_objects_are_checked(self):
        for box in (b'0 0 0 200', b'0 0 2001 200', b'0 0 300 2001', b'0 0 -3 200'):
            with self.subTest(box=box):
                self.assertEqual(inspect_pdf(pdf_pages(PAGES, boxes=[b'0 0 300 200', box]))['code'],
                                 'FILE_PDF_SHAPE_REJECTED')
        for extra in (b'/Annots []', b'/AA << >>', b'/XObject << >>', b'/OpenAction << >>'):
            with self.subTest(extra=extra):
                self.assertEqual(inspect_pdf(pdf_pages(PAGES, page_extras=[b'', extra]))['code'],
                                 'FILE_PDF_SHAPE_REJECTED')

    def test_extracted_text_budget_is_shared_by_both_pages(self):
        first = text_stream(b'A'*16000)
        for second_length, expected in ((16000, 'FILE_PDF_VALID'), (16001, 'FILE_PDF_SHAPE_REJECTED')):
            second = text_stream(b'B'*second_length)
            with self.subTest(second_length=second_length):
                self.assertEqual(inspect_pdf(pdf_bytes(content=second, compressed=True))['code'], 'FILE_PDF_VALID')
                self.assertEqual(inspect_pdf(pdf_pages([first, second], compressed=True))['code'], expected)

    def test_decoded_stream_budget_is_shared_by_both_pages(self):
        def padded(stream, size):
            return stream + b'%' + b'P'*(size - len(stream) - 2) + b'\n'
        for extra, expected in ((0, 'FILE_PDF_VALID'), (1, 'FILE_PDF_SHAPE_REJECTED')):
            contents = [padded(PAGES[0], 524288), padded(PAGES[1], 524288 + extra)]
            with self.subTest(extra=extra):
                self.assertEqual(inspect_pdf(pdf_pages(contents, compressed=True))['code'], expected)

    def test_two_pages_do_not_increase_file_size_or_tolerate_damage(self):
        data = pdf_pages(PAGES, size=65536)
        self.assertEqual(len(data), 65536)
        self.assertEqual(inspect_pdf(data)['pages'], 2)
        with self.assertRaisesRegex(BridgeError, 'FILE_SIZE_REJECTED'):
            validate_file('case.pdf', data+b'\n', profile=PDF)
        for malformed in (data[:-8], data+b'payload'):
            self.assertNotEqual(inspect_pdf(malformed)['code'], 'FILE_PDF_VALID')


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class TwoPagePdfDraftTests(pdf_checks.PdfDraftTests):
    # Keep inherited single-page intake and malformed-file checks as compatibility evidence.
    def test_two_pages_seal_original_bytes_with_the_existing_manifest_schema(self):
        self.start(); data = pdf_pages(PAGES)
        self.assertTrue(self.add(data, name='two-pages.pdf')['ok'])
        self.drafts.poll_once()
        row = self.rows('attachment_files')[0]
        self.assertEqual((row['state'], row['size'], row['sha256']), ('READY', len(data), sha256(data)))
        self.send('/files question 只回复两页各自的代号。')
        self.assertTrue(self.send('/files confirm '+self.token())['ok'])
        manifest = json.loads(self.rows('attachment_drafts')[0]['manifest'])
        frozen = FrozenAttachmentBatch(manifest, confirmed_at_ms=1000, expires_at_ms=2000)
        self.assertEqual(frozen.profile, PDF)
        self.assertEqual(manifest['files'][0]['sha256'], sha256(data))
        self.assertEqual(self.drafts._path(row['id']).read_bytes(), data)
        self.assertEqual(self.used(), 0); self.assertEqual(self.rows('tasks'), [])

    def test_blank_second_page_is_blocked_before_seal_or_question_spend(self):
        self.start(); self.assertTrue(self.add(pdf_pages([PAGES[0], b'']), name='blank.pdf')['ok'])
        self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_drafts')[0]['state'], 'BLOCKED')
        self.assertEqual(self.rows('attachment_files')[0]['error'], 'FILE_PDF_SHAPE_REJECTED')
        self.assertEqual(self.used(), 0); self.assertEqual(self.rows('tasks'), [])

@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class TwoPagePdfBindingTests(unittest.TestCase):
    def test_changing_only_the_second_page_invalidates_the_frozen_byte_binding(self):
        f = binding_checks.Fixture()
        data = pdf_pages(PAGES)
        manifest = copy.deepcopy(f.manifest)
        manifest['mode'] = 'attachment_draft_pdf_v1'
        manifest['files'] = [dict(manifest['files'][0], name='two-pages.pdf', size=len(data),
                                  sha256=sha256(data), mime='application/pdf')]
        f.batch = FrozenAttachmentBatch(manifest, confirmed_at_ms=900, expires_at_ms=101000)
        f.binding['sealed_manifest_sha256'] = f.batch.manifest_sha256
        changed = pdf_pages([PAGES[0], text_stream(b'BROOK28')])
        self.assertEqual(len(changed), len(data))
        self.assertEqual(inspect_pdf(changed)['pages'], 2)
        f.data = {manifest['files'][0]['id']:changed}
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_SOURCE_CHANGED'):
            f.open()
