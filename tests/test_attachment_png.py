import copy
import json
import unittest
from unittest.mock import Mock, patch

from bridge.attachment_formats import TXT, PDF, PNG, validate_file
from bridge.attachment_binding import FrozenAttachmentBatch
from bridge.attachment_transfer import AttachmentTransfer, sha256
from bridge.attachment_completion import answer_ui, _valid_ui
from bridge.attachment_question_submit import thumbnail_files
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.feishu import Gateway
from bridge.feishu_files import parse_file_reference
from png_fixture import png_bytes
from test_attachment_binding import Fixture
from test_attachment_transfer import collect, receive_in_node
from test_owner_text import TextFixture
import test_attachment_drafts as draft_helpers


class PngProfileTests(unittest.TestCase):
    def test_png_requires_its_own_file_profile(self):
        raw=json.dumps({'file_name':'case.png','file_key':'synthetic'})
        for profile in (TXT,PDF):
            with self.assertRaises(BridgeError):parse_file_reference(raw,profile=profile)
            with self.assertRaises(BridgeError):validate_file('case.png',png_bytes(),profile=profile)
        self.assertEqual(parse_file_reference(raw,profile=PNG).name,'case.png')
        with self.assertRaisesRegex(BridgeError,'FILE_PNG_ONLY'):
            parse_file_reference(raw.replace('case.png','case.txt'),profile=PNG)

    def test_frozen_profile_and_mime_cannot_be_relabelled(self):
        manifest=copy.deepcopy(Fixture().manifest);manifest['files']=manifest['files'][:1]
        manifest['files'][0].update(name='case.png',mime='image/png')
        with self.assertRaises(BridgeError):FrozenAttachmentBatch(manifest,confirmed_at_ms=900,expires_at_ms=10000)
        manifest['mode']='attachment_draft_png_v1'
        self.assertEqual(FrozenAttachmentBatch(manifest,confirmed_at_ms=900,expires_at_ms=10000).profile,PNG)
        manifest['files'][0]['mime']='application/pdf'
        with self.assertRaises(BridgeError):FrozenAttachmentBatch(manifest,confirmed_at_ms=900,expires_at_ms=10000)

    def test_png_validation_uses_standard_library_without_pdf_child(self):
        with patch('bridge.attachment_formats.subprocess.run') as run:
            self.assertEqual(validate_file('case.png',png_bytes(),profile=PNG),'image/png')
            run.assert_not_called()

    def test_windows_binary_transfer_freezes_dimensions_and_preserves_original_png(self):
        data=png_bytes();transfer=AttachmentTransfer([('case.png',data)],profile=PNG,
            context_id='a'*64,deadline_ms=31000,clock=lambda:1000)
        frames=collect(transfer);file=frames[0]['manifest']['files'][0]
        self.assertEqual((file['width'],file['height'],file['sha256']),(3,2,sha256(data)))
        self.assertEqual(transfer.offer['format'],'attachment_png_bytes_v1')
        result=receive_in_node(transfer.offer,frames)
        self.assertTrue(result['ok'],result);self.assertEqual(result['files'][0]['sha256'],sha256(data))

    def test_multiple_png_files_are_rejected_before_transfer(self):
        with self.assertRaises(BridgeError):
            AttachmentTransfer([('a.png',png_bytes()),('b.png',png_bytes())],profile=PNG,
                context_id='a'*64,deadline_ms=31000,clock=lambda:1000)

    def test_thumbnail_evidence_cannot_claim_exact_metadata_or_raw_byte_verification(self):
        files=[{'mime':'image/png','size':len(png_bytes())}]
        ui=answer_ui('https://poe.com/chat/synthetic1234','message-1001','message-1002','3',1,thumbnails=1)
        self.assertEqual(_valid_ui(ui,files),ui)
        for changes in ({'thumbnail_files':True},{'thumbnail_files':0},{'rounded_size_files':1},
                        {'exact_metadata_match':True},{'file_bytes_verified':True},{'upload_verified':True}):
            with self.subTest(changes=changes),self.assertRaises(BridgeError):_valid_ui({**ui,**changes},files)
        missing={k:v for k,v in ui.items() if k!='thumbnail_files'}
        with self.assertRaises(BridgeError):_valid_ui(missing,files)
        with self.assertRaises(BridgeError):thumbnail_files(ui,[{'mime':'text/plain'}],'INVALID')

    def test_new_source_evidence_keeps_legacy_png_readable_without_mutating_either(self):
        files=[{'mime':'image/png','size':256}]
        legacy=answer_ui('https://poe.com/chat/synthetic1234','message-1001','message-1002','3',1,thumbnails=1)
        source={'format':'poe_png_source_v1','id':'a'*64}
        current={**legacy,'png_source':source}
        for value in (legacy,current):
            before=copy.deepcopy(value)
            self.assertEqual(_valid_ui(value,files),before)
            self.assertEqual(value,before)
        returned=_valid_ui(current,files)
        returned['png_source']['id']='b'*64
        self.assertEqual(source['id'],'a'*64)
        self.assertNotIn('png_source',legacy)

    def test_source_marker_is_strict_and_cannot_be_attached_to_txt_or_pdf(self):
        legacy=answer_ui('https://poe.com/chat/synthetic1234','message-1001','message-1002','3',1,thumbnails=1)
        for source in (None,True,{}, {'format':'poe_png_source_v2','id':'a'*64},
                       {'format':'poe_png_source_v1','id':'A'*64},
                       {'format':'poe_png_source_v1','id':'a'*63},
                       {'format':'poe_png_source_v1','id':'a'*64,'url':'https://other.invalid/'}):
            with self.subTest(source=source),self.assertRaises(BridgeError):
                _valid_ui({**legacy,'png_source':source},[{'mime':'image/png','size':256}])
        plain=answer_ui('https://poe.com/chat/synthetic1234','message-1001','message-1002','3',1)
        for mime in ('text/plain','application/pdf'):
            with self.subTest(mime=mime),self.assertRaises(BridgeError):
                _valid_ui({**plain,'png_source':{'format':'poe_png_source_v1','id':'a'*64}},[{'mime':mime,'size':256}])


class PngDraftTests(TextFixture):
    start=draft_helpers.DraftTests.start
    add=draft_helpers.DraftTests.add
    rows=draft_helpers.DraftTests.rows
    token=draft_helpers.DraftTests.token
    def setUp(self):
        super().setUp();self.source=draft_helpers.MemorySource()
        self.gateway=Gateway(self.store,self.catalog,FeishuConfig('app','synthetic','tenant',self.allowed),Mock(),
            executor='browser_text',poe_policy=self.policy,parameters_enabled=True,attachment_drafts=True,
            resource_source=self.source,file_profile=PNG)
        self.service=self.gateway.service;self.drafts=self.gateway.attachment_drafts

    def test_png_file_download_seal_and_original_bytes_without_question_spend(self):
        self.start();data=png_bytes();self.assertTrue(self.add(data,name='case.png')['ok']);self.drafts.poll_once()
        row=self.rows('attachment_files')[0]
        self.assertEqual((row['state'],row['mime'],row['sha256']),('READY','image/png',sha256(data)))
        self.send('/files question 图片中有几个蓝色圆形？')
        self.assertTrue(self.send('/files confirm '+self.token())['ok'])
        manifest=json.loads(self.rows('attachment_drafts')[0]['manifest'])
        self.assertEqual(manifest['mode'],'attachment_draft_png_v1')
        self.assertEqual(self.drafts._path(row['id']).read_bytes(),data)
        self.assertEqual(self.used(),0);self.assertEqual(self.rows('tasks'),[])

    def test_corrupt_png_blocks_whole_batch_without_a_plain_question_fallback(self):
        self.start();self.assertTrue(self.add(png_bytes()[:-2],name='bad.png')['ok']);self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_drafts')[0]['state'],'BLOCKED')
        self.assertEqual(self.rows('attachment_files')[0]['state'],'FAILED')
        self.assertEqual(self.rows('tasks'),[]);self.assertEqual(self.used(),0)
