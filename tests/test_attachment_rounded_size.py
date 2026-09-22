import copy
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from bridge.attachment_completion import AttachmentCompletionSession, answer_ui, complete_request
from bridge.attachment_question_submit import question_ui, rounded_size_files, AUDIT_TYPE
from bridge.attachment_transfer import canonical, sha256
from bridge.domain import BridgeError
from test_attachment_question_submit import QuestionSubmitFixture

ROOT = Path(__file__).resolve().parents[1]


class RoundedSizeTests(QuestionSubmitFixture):
    attachment_contents = [('boundary.txt', b'x' * 65536)]

    def start_rounded(self, *, completion=False):
        if completion:
            with patch('test_attachment_question_submit.AttachmentQuestionSubmitSession', AttachmentCompletionSession):
                host = self.start_question()
        else:
            host = self.start_question()
        self.question_request['ui'] = question_ui(1, 1)
        return host

    def test_rounded_permit_and_record_revalidation_keep_byte_evidence_and_one_consumed_grant(self):
        host = self.start_rounded(); before = copy.deepcopy(self.question_request)
        permit = host.authorize_question_submit(self.question_request)
        self.assertEqual(before, self.question_request)
        self.assertEqual(host.check()['state'], 'OPEN')
        record = json.loads(self.audits(AUDIT_TYPE)[0]['decision'])
        self.assertEqual(record['request']['ui'], question_ui(1, 1))
        self.assertFalse(record['request']['ui']['exact_metadata_match'])
        self.assertEqual(permit['request_sha256'], sha256(canonical(before)))
        self.assertEqual(permit['max_clicks'], 1)
        self.assert_preserved('RUNNING')
        with self.assertRaises(BridgeError): host.authorize_question_submit(before)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1); self.reviewed()

    def test_modified_selection_byte_proof_cannot_authorize_a_rounded_submit(self):
        host = self.start_rounded()
        with self.store.transaction() as c:
            row = c.execute("SELECT id,decision FROM review_audit WHERE object_id=? AND object_type='attachment_file_selection_result'", (self.task_id,)).fetchone()
            value = json.loads(row['decision']); value['request']['result']['input_bytes_verified'] = False
            c.execute('UPDATE review_audit SET decision=? WHERE id=?', (canonical(value).decode(), row['id']))
        with self.assertRaises(BridgeError): host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_changing_committed_rounded_count_is_detected_without_reissuing(self):
        host = self.start_rounded(); host.authorize_question_submit(self.question_request)
        with self.store.transaction() as c:
            row = c.execute('SELECT id,decision FROM review_audit WHERE object_id=? AND object_type=?', (self.task_id, AUDIT_TYPE)).fetchone()
            value = json.loads(row['decision']); value['request']['ui']['rounded_size_files'] = 2
            c.execute('UPDATE review_audit SET decision=? WHERE id=?', (canonical(value).decode(), row['id']))
        self.assertNotEqual(host.check()['state'], 'OPEN')
        self.assertEqual(len(self.audits(AUDIT_TYPE)), 1); self.reviewed()

    def test_rounded_answer_commits_original_reply_without_promoting_metadata(self):
        host = self.start_rounded(completion=True); host.authorize_question_submit(self.question_request)
        ui = answer_ui('https://poe.com/chat/syntheticround64', 'message-1001', 'message-1002', '竹影96', 1, 1)
        request = complete_request(host._submit_record, self.job, ui, 'e' * 32, 500)
        time.sleep(0.52); receipt = host.complete_answer(request)
        self.assertTrue(receipt['answer_recorded']); self.assert_preserved('SUCCEEDED')
        record = json.loads(self.audits('attachment_answer_complete')[0]['decision'])
        self.assertEqual(record['request']['ui'], ui)
        result = next(r for r in self.rows('outbox') if r['id'] == sha256(('result:' + self.task_id).encode())[:40])
        self.assertEqual((result['chat_id'], result['content']), (self.scope.chat_id, '[Poe / GPT-5.4-Nano]\n竹影96'))

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_windows_native_pipe_and_actual_page_bundle_complete_rounded_64k_once(self):
        (self.root/'.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        self.store.set_health({**self.preview_health, 'heartbeat':time.time()})
        result = subprocess.run(['node','tests/attachment_completion_browser_process_client.mjs'],cwd=ROOT,
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':'rounded64'})+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(result.returncode,0,result.stderr); self.assertEqual(result.stderr,'')
        value=json.loads(result.stdout)
        self.assertEqual((value['state'],value['code']),('RECORDED','ATTACHMENT_PAGE_CLIENT_RECORDED'),value)
        self.assertEqual((value['files'],value['bytes'],value['assignments'],value['clicks']),(1,65536,1,1))
        self.assertEqual(value['counts'],dict.fromkeys(['intent','selection_permit','selection_result','question_submit','answer_complete'],1))
        self.assertEqual((value['prepared_files'],value['buffered_bytes'],value['native_exit']),(0,0,0))
        self.assertTrue(value['original_document_targets']); self.assertFalse(value['real_poe_used']); self.assertFalse(value['real_feishu_used'])
        for kind in (AUDIT_TYPE,'attachment_answer_complete'):
            ui=json.loads(self.audits(kind)[0]['decision'])['request']['ui']
            self.assertFalse(ui['exact_metadata_match']); self.assertEqual(ui['rounded_size_files'],1)
            self.assertFalse(ui['file_bytes_verified']); self.assertFalse(ui['upload_verified'])
        selected=json.loads(self.audits('attachment_file_selection_result')[0]['decision'])['request']['result']
        self.assertTrue(selected['input_bytes_verified']); self.assert_preserved('SUCCEEDED')


def bad_ui_test(mutate, *, answer=False):
    def test(self):
        host=self.start_rounded(completion=answer)
        if answer:
            host.authorize_question_submit(self.question_request)
            ui=answer_ui('https://poe.com/chat/syntheticround64','message-1001','message-1002','竹影96',1,1)
            mutate(ui); request=complete_request(host._submit_record,self.job,ui,'e'*32,500)
            with self.assertRaises(BridgeError): host.complete_answer(request)
            self.assertEqual(self.audits('attachment_answer_complete'),[])
        else:
            mutate(self.question_request['ui'])
            with self.assertRaises(BridgeError): host.authorize_question_submit(self.question_request)
            self.assertEqual(self.audits(AUDIT_TYPE),[])
        self.reviewed()
    return test


for name, mutate in {
    'count_zero':lambda ui:ui.update(rounded_size_files=0),
    'count_boolean':lambda ui:ui.update(rounded_size_files=True),
    'count_text':lambda ui:ui.update(rounded_size_files='1'),
    'count_too_large':lambda ui:ui.update(rounded_size_files=2),
    'count_missing':lambda ui:ui.pop('rounded_size_files'),
    'promoted_exactness':lambda ui:ui.update(exact_metadata_match=True),
    'unproven_server_bytes':lambda ui:ui.update(file_bytes_verified=True),
    'extra_fields':lambda ui:ui.update(other=True),
}.items():
    for answer in (False,True):
        setattr(RoundedSizeTests,'test_reject_'+('answer_' if answer else 'submit_')+name,bad_ui_test(mutate,answer=answer))


class NonBoundarySizeTests(QuestionSubmitFixture):
    def test_rounded_label_cannot_authorize_a_manifest_without_observed_boundary_files(self):
        host=self.start_question(); self.question_request['ui']=question_ui(3,1)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_QUESTION_REQUEST_INVALID'):
            host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE),[]); self.reviewed()


class ThreeFileRoundedSizeTests(QuestionSubmitFixture):
    attachment_contents = [('batch-a.txt', b'a' * 65536),
                           ('batch-b.txt', b'b' * 32768),
                           ('batch-c.txt', b'c' * 32768)]

    @unittest.skipUnless(shutil.which('node'), 'Node required')
    def test_windows_actual_page_bundle_completes_three_rounded_files_in_eight_chunks_once(self):
        (self.root / '.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        result = subprocess.run(['node', 'tests/attachment_completion_browser_process_client.mjs'], cwd=ROOT,
            input=json.dumps({'root': str(self.root), 'python': sys.executable, 'scenario': 'rounded_batch'}) + '\n',
            capture_output=True, text=True, encoding='utf-8', timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(result.returncode, 0, result.stderr); self.assertEqual(result.stderr, '')
        value = json.loads(result.stdout)
        self.assertEqual((value['state'], value['code']), ('RECORDED', 'ATTACHMENT_PAGE_CLIENT_RECORDED'), value)
        self.assertEqual((value['files'], value['bytes'], value['assignments'], value['clicks']), (3, 131072, 1, 1))
        self.assertEqual(value['chunk_sizes'], [16384] * 8)
        self.assertEqual(value['counts'], dict.fromkeys(['intent', 'selection_permit', 'selection_result', 'question_submit', 'answer_complete'], 1))
        self.assertEqual((value['prepared_files'], value['buffered_bytes'], value['native_exit']), (0, 0, 0))
        self.assertTrue(value['original_document_targets'])
        self.assertFalse(value['real_poe_used']); self.assertFalse(value['real_feishu_used'])
        for kind in (AUDIT_TYPE, 'attachment_answer_complete'):
            ui = json.loads(self.audits(kind)[0]['decision'])['request']['ui']
            self.assertFalse(ui['exact_metadata_match']); self.assertEqual(ui['rounded_size_files'], 3)
            self.assertFalse(ui['file_bytes_verified']); self.assertFalse(ui['upload_verified'])
        selected = json.loads(self.audits('attachment_file_selection_result')[0]['decision'])['request']['result']
        self.assertTrue(selected['input_bytes_verified']); self.assert_preserved('SUCCEEDED')

    def test_one_unverified_file_proof_still_prevents_the_whole_batch_submit(self):
        host = self.start_question(); self.question_request['ui'] = question_ui(3, 3)
        with self.store.transaction() as c:
            row = c.execute("SELECT id,decision FROM review_audit WHERE object_id=? AND object_type='attachment_file_selection_result'", (self.task_id,)).fetchone()
            value = json.loads(row['decision']); value['request']['result']['input_bytes_verified'] = False
            c.execute('UPDATE review_audit SET decision=? WHERE id=?', (canonical(value).decode(), row['id']))
        with self.assertRaises(BridgeError): host.authorize_question_submit(self.question_request)
        self.assertEqual(self.audits(AUDIT_TYPE), []); self.reviewed()

    def test_neighboring_sizes_do_not_increase_the_allowable_rounded_count(self):
        for size in (32767, 32769):
            files = [{'mime': 'text/plain', 'size': size}, {'mime': 'text/plain', 'size': 65536}]
            self.assertEqual(rounded_size_files(question_ui(2, 1), files, 'INVALID'), 1)
            with self.assertRaisesRegex(BridgeError, 'INVALID'):
                rounded_size_files(question_ui(2, 2), files, 'INVALID')
