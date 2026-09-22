"""One-page PDF limit through real Native pipes and the shipped page bundle."""
from importlib.util import find_spec
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_acceptance import PDF_FORMAT
from bridge.attachment_formats import PDF
from bridge.attachment_question_submit import rounded_size_files, question_ui
from bridge.attachment_transfer import sha256
from bridge.domain import BridgeError
from pdf_fixture import pdf_bytes_sized
from test_attachment_question_submit import QuestionSubmitFixture
import test_attachment_acceptance_native as native_checks

ROOT=Path(__file__).resolve().parents[1]


class PdfBoundaryCounterTests(unittest.TestCase):
    def test_pdf_rounded_counter_requires_an_observed_exact_size_and_pdf_mime(self):
        for size in (1805,1929,1933,65536):
            self.assertEqual(rounded_size_files(question_ui(1,1),[{'mime':'application/pdf','size':size}],'INVALID'),1)
        for size in (1804,1806,1928,1930,1932,1934,65000,65535):
            with self.assertRaisesRegex(BridgeError,'INVALID'):
                rounded_size_files(question_ui(1,1),[{'mime':'application/pdf','size':size}],'INVALID')
        with self.assertRaisesRegex(BridgeError,'INVALID'):
            rounded_size_files(question_ui(1,1),[{'mime':'image/png','size':65536}],'INVALID')
        for mime in ('text/plain','image/png'):
            with self.assertRaisesRegex(BridgeError,'INVALID'):
                rounded_size_files(question_ui(1,1),[{'mime':mime,'size':1805}],'INVALID')


@unittest.skipUnless(find_spec('pypdf') and shutil.which('node'),'PDF parser and Node required')
class PdfBoundaryNativeTests(QuestionSubmitFixture):
    registered_acceptance=True
    case_format=PDF_FORMAT
    attachment_profile=PDF
    attachment_contents=[('boundary.pdf',pdf_bytes_sized())]
    scenario_prefix='rounded_pdf64'
    budget=2
    enqueue=native_checks.AcceptanceNativeTests.enqueue

    def run_boundary(self,scenario):
        (self.root/'.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        result=subprocess.run(['node','tests/attachment_completion_browser_process_client.mjs'],cwd=ROOT,
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':scenario,
                'acceptance':True,'file_profile':PDF,'answer':'CEDAR84','expected_task_id':self.task_id})+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=45,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(result.returncode,0,result.stderr);self.assertEqual(result.stderr,'')
        value=json.loads(result.stdout)
        size=len(self.attachment_contents[0][1])
        self.assertEqual(value['bytes'],size)
        self.assertEqual(value['chunk_sizes'],[min(16384,size-offset) for offset in range(0,size,16384)])
        self.assertEqual(value['assignments'],1)
        self.assertEqual((value['prepared_files'],value['buffered_bytes'],value['native_exit']),(0,0,0))
        self.assertTrue(value['original_document_targets'])
        self.assertFalse(value['real_poe_used']);self.assertFalse(value['real_feishu_used'])
        self.assertFalse(value['upload_verified'])
        return value

    def test_pdf_completes_once_with_original_byte_proof_and_one_reply(self):
        value=self.run_boundary(self.scenario_prefix)
        self.assertEqual((value['state'],value['code']),('RECORDED','ATTACHMENT_PAGE_CLIENT_RECORDED'))
        self.assertEqual(value['clicks'],1)
        self.assertEqual(value['counts'],dict.fromkeys(['intent','selection_permit','selection_result','question_submit','answer_complete'],1))
        selected=json.loads(self.audits('attachment_file_selection_result')[0]['decision'])['request']['result']
        self.assertTrue(selected['input_bytes_verified'])
        for kind in ('attachment_question_submit_intent','attachment_answer_complete'):
            ui=json.loads(self.audits(kind)[0]['decision'])['request']['ui']
            self.assertEqual(ui['rounded_size_files'],1);self.assertFalse(ui['exact_metadata_match'])
            self.assertFalse(ui['file_bytes_verified']);self.assertFalse(ui['upload_verified'])
        replies=[r for r in self.rows('outbox') if r['id']==sha256(('result:'+self.task_id).encode())[:40]]
        self.assertEqual(len(replies),1)
        self.assertEqual((replies[0]['chat_id'],replies[0]['content']),(self.scope.chat_id,'[Poe / GPT-5.4-Nano]\nCEDAR84'))
        self.assert_preserved('SUCCEEDED')

    def test_same_length_corrupt_pdf_file_stops_before_question_and_retains_consumption(self):
        value=self.run_boundary(self.scenario_prefix+'_corrupt')
        # The local selector's fixed cause survives the page flow and cleanup.
        self.assertEqual((value['state'],value['code']),('FAILED','POE_FILE_SELECTION_BYTES_CHANGED'))
        self.assertEqual(value['clicks'],0)
        self.assertEqual(value['events'],[])
        self.assertEqual(value['counts'],{'intent':1,'selection_permit':1,'selection_result':0,'question_submit':0,'answer_complete':0})
        self.assertEqual(self.audits('attachment_question_submit_intent'),[])
        self.assertEqual(self.audits('attachment_answer_complete'),[])
        self.assertEqual([r for r in self.rows('outbox') if r['id']==sha256(('result:'+self.task_id).encode())[:40]],[])
        self.reviewed()


class Pdf1933NativeTests(PdfBoundaryNativeTests):
    attachment_contents=[('boundary.pdf',pdf_bytes_sized(1933))]
    scenario_prefix='rounded_pdf1933'


class Pdf1805NativeTests(PdfBoundaryNativeTests):
    attachment_contents=[('boundary.pdf',pdf_bytes_sized(1805))]
    scenario_prefix='rounded_pdf1805'
