import copy
from importlib.util import find_spec
import json
import io
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from bridge.attachment_formats import TXT, PDF, validate_file
from bridge.attachment_binding import FrozenAttachmentBatch
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_transfer import AttachmentTransfer, sha256
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.feishu import Gateway
from bridge.feishu_files import parse_file_reference
from bridge.pdf_validator import inspect_pdf
from pdf_fixture import pdf_bytes
from test_attachment_binding import Fixture
import test_attachment_drafts as draft_helpers
from test_attachment_transfer import collect, receive_in_node
from test_owner_text import TextFixture


class PdfProfileTests(unittest.TestCase):
    def test_default_reference_and_transfer_do_not_admit_pdf(self):
        raw=json.dumps({'file_name':'case.pdf','file_key':'synthetic'})
        with self.assertRaisesRegex(BridgeError,'FILE_TXT_ONLY'):parse_file_reference(raw)
        self.assertEqual(parse_file_reference(raw,profile=PDF).name,'case.pdf')
        with self.assertRaisesRegex(BridgeError,'FILE_PDF_ONLY'):
            parse_file_reference(raw.replace('case.pdf','case.txt'),profile=PDF)
        with self.assertRaisesRegex(BridgeError,'FILE_TXT_ONLY'):
            AttachmentTransfer([('case.pdf',pdf_bytes())],context_id='a'*64,deadline_ms=31000,clock=lambda:1000)

    def test_mime_and_profile_are_both_frozen(self):
        f=Fixture(); m=copy.deepcopy(f.manifest); m['files']=m['files'][:1]
        m['files'][0].update(name='case.pdf',mime='application/pdf')
        with self.assertRaises(BridgeError):FrozenAttachmentBatch(m,confirmed_at_ms=900,expires_at_ms=10000)
        m['mode']='attachment_draft_pdf_v1'
        batch=FrozenAttachmentBatch(m,confirmed_at_ms=900,expires_at_ms=10000)
        self.assertEqual(batch.profile,PDF)
        m['files'][0]['mime']='text/plain'
        with self.assertRaises(BridgeError):FrozenAttachmentBatch(m,confirmed_at_ms=900,expires_at_ms=10000)

    def test_bad_header_size_and_name_rejected_before_optional_parser(self):
        with patch('bridge.attachment_formats.subprocess.run') as run:
            for name,data in [('a.txt',pdf_bytes()),('a.pdf',b'%PDF-1.4\ntruncated'),('a.pdf',b'x'*65537)]:
                with self.subTest(name=name,size=len(data)),self.assertRaises(BridgeError):
                    validate_file(name,data,profile=PDF)
            run.assert_not_called()

    def test_parser_failure_and_timeout_do_not_fall_through_to_text(self):
        for result in [Mock(returncode=2,stdout=b'{"code":"FILE_PDF_PARSER_REQUIRED"}'),
                       Mock(returncode=0,stdout=b'{"code":"FILE_PDF_VALID"}'),
                       Mock(returncode=0,stdout=b'invalid')]:
            with patch('bridge.attachment_formats.subprocess.run',return_value=result),self.assertRaises(BridgeError):
                validate_file('case.pdf',pdf_bytes(),profile=PDF)
        with patch('bridge.attachment_formats.subprocess.run',side_effect=subprocess.TimeoutExpired('fixed',5)):
            with self.assertRaisesRegex(BridgeError,'FILE_PDF_VALIDATION_TIMEOUT'):
                validate_file('case.pdf',pdf_bytes(),profile=PDF)

    def test_child_receives_original_bytes_without_gateway_credentials(self):
        data=pdf_bytes()
        report={'code':'FILE_PDF_VALID','pages':1,'parser_version':'6.18.0','sha256':sha256(data)}
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':'synthetic-secret','UNRELATED_TOKEN':'synthetic'}), \
                patch('bridge.attachment_formats.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(report).encode())) as run:
            self.assertEqual(validate_file('case.pdf',data,profile=PDF),'application/pdf')
        self.assertEqual(run.call_args.kwargs['input'],data)
        self.assertNotIn('FEISHU_APP_SECRET',run.call_args.kwargs['env'])
        self.assertNotIn('UNRELATED_TOKEN',run.call_args.kwargs['env'])

    def test_txt_does_not_import_or_start_optional_parser(self):
        with patch('bridge.attachment_formats.subprocess.run') as run:
            self.assertEqual(validate_file('case.txt',b'plain text\n'),'text/plain')
            run.assert_not_called()


@unittest.skipUnless(find_spec('pypdf'),'optional PDF parser not installed')
class PdfParserTests(unittest.TestCase):
    def test_valid_binary_pdf_keeps_original_sha_and_selectable_text(self):
        for compressed in (False,True):
            data=pdf_bytes(compressed=compressed)
            self.assertEqual(inspect_pdf(data)['sha256'],sha256(data))
            self.assertEqual(validate_file('case.pdf',data,profile=PDF),'application/pdf')

    def test_actions_forms_annotations_embedded_files_and_empty_text_rejected(self):
        cases=[pdf_bytes(catalog_extra=key) for key in (b'/OpenAction << /S /JavaScript /JS (void 0) >>',
            b'/AcroForm << >>',b'/Names << /EmbeddedFiles << >> >>',b'/Prev 1')]
        cases += [pdf_bytes(page_extra=b'/Annots []'),pdf_bytes(page_extra=b'/XObject << >>'),pdf_bytes(content=b'')]
        for data in cases:
            with self.subTest(hash=sha256(data)):
                self.assertNotEqual(inspect_pdf(data)['code'],'FILE_PDF_VALID')

    def test_truncation_trailing_payload_and_expansion_are_rejected(self):
        cases=[pdf_bytes()[:-8],pdf_bytes()+b'payload',pdf_bytes(content=b'A'*(1024*1024+1),compressed=True)]
        for data in cases:
            self.assertNotEqual(inspect_pdf(data)['code'],'FILE_PDF_VALID')

    def test_encrypted_and_three_pages_are_not_admitted(self):
        from pypdf import PdfReader, PdfWriter
        for encrypted in (False,True):
            writer=PdfWriter();reader=PdfReader(io.BytesIO(pdf_bytes()),strict=True)
            writer.add_page(reader.pages[0])
            if encrypted:writer.encrypt('synthetic-test-only')
            else:
                writer.add_page(reader.pages[0]);writer.add_page(reader.pages[0])
            output=io.BytesIO();writer.write(output)
            result=inspect_pdf(output.getvalue())
            self.assertEqual(result['code'],'FILE_PDF_ENCRYPTED' if encrypted else 'FILE_PDF_SHAPE_REJECTED')
            reader.close();writer.close()

    def test_missing_or_changed_parser_is_explicit(self):
        from importlib.metadata import PackageNotFoundError
        with patch('bridge.pdf_validator.version',side_effect=PackageNotFoundError):
            self.assertEqual(inspect_pdf(pdf_bytes())['code'],'FILE_PDF_PARSER_REQUIRED')
        with patch('bridge.pdf_validator.version',return_value='0.0.0'):
            self.assertEqual(inspect_pdf(pdf_bytes())['code'],'FILE_PDF_PARSER_VERSION')

    def test_windows_binary_transfer_reassembles_original_pdf(self):
        data=pdf_bytes(); transfer=AttachmentTransfer([('case.pdf',data)],profile=PDF,
            context_id='a'*64,deadline_ms=31000,clock=lambda:1000)
        self.assertEqual(transfer.offer['format'],'attachment_pdf_bytes_v1')
        result=receive_in_node(transfer.offer,collect(transfer))
        self.assertTrue(result['ok'],result)
        self.assertEqual(result['files'][0]['sha256'],sha256(data))


@unittest.skipUnless(find_spec('pypdf'),'optional PDF parser not installed')
class PdfDraftTests(TextFixture):
    start=draft_helpers.DraftTests.start
    add=draft_helpers.DraftTests.add
    rows=draft_helpers.DraftTests.rows
    token=draft_helpers.DraftTests.token
    def setUp(self):
        super().setUp(); self.source=draft_helpers.MemorySource()
        self.gateway=Gateway(self.store,self.catalog,FeishuConfig('app','synthetic','tenant',self.allowed),Mock(),
            executor='browser_text',poe_policy=self.policy,parameters_enabled=True,attachment_drafts=True,
            resource_source=self.source,file_profile=PDF)
        self.service=self.gateway.service; self.drafts=self.gateway.attachment_drafts

    def test_pdf_download_seal_and_original_bytes_without_question_spend(self):
        self.start(); data=pdf_bytes(); added=self.add(data,name='case.pdf')
        self.assertTrue(added['ok'],added); self.drafts.poll_once()
        row=self.rows('attachment_files')[0]
        self.assertEqual((row['state'],row['mime'],row['sha256']),('READY','application/pdf',sha256(data)))
        self.send('/files question 只回复 PDF 中代号。')
        self.assertTrue(self.send('/files confirm '+self.token())['ok'])
        manifest=json.loads(self.rows('attachment_drafts')[0]['manifest'])
        self.assertEqual(manifest['mode'],'attachment_draft_pdf_v1')
        self.assertEqual(self.drafts._path(row['id']).read_bytes(),data)
        self.assertEqual(self.used(),0);self.assertEqual(self.rows('tasks'),[])

    def test_invalid_pdf_blocks_batch_and_never_becomes_plain_question(self):
        self.start(); self.assertTrue(self.add(b'%PDF-1.4\nnot a PDF\n%%EOF',name='bad.pdf')['ok'])
        self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_drafts')[0]['state'],'BLOCKED')
        self.assertEqual(self.rows('attachment_files')[0]['state'],'FAILED')
        self.assertEqual(self.rows('tasks'),[]);self.assertEqual(self.used(),0)
