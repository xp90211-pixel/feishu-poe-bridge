import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_completion import AUDIT_TYPE
from bridge.attachment_finalization import AUDIT_TYPE as FINALIZATION_AUDIT
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_transfer import sha256
from test_attachment_question_submit import QuestionSubmitFixture

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('node'),'Node required')
class AttachmentCompletionBrowserProcessTests(QuestionSubmitFixture):
    def scenario(self,name):
        (self.root/'.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        process=subprocess.run(['node','tests/attachment_completion_browser_process_client.mjs'],cwd=ROOT,
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':name,
                'acceptance':getattr(self,'registered_acceptance',False),
                'file_profile':getattr(self,'attachment_profile','txt_v1'),
                'expected_task_id':self.task_id if getattr(self,'expected_task_binding',False) else None,
                'answer':getattr(self,'attachment_answer','海星73')})+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(process.returncode,0,process.stderr[:5000]);self.assertEqual(process.stderr,'')
        value=json.loads(process.stdout);committed=name in ('success','slow_answer','lost_answer_ack','collapsed_thinking')
        self.assertEqual(value['counts'],{'intent':1,'selection_permit':1,'selection_result':1,
            'question_submit':1,'answer_complete':int(committed)},value)
        self.assertEqual((value['files'],value['bytes'],value['assignments']),
            (len(self.contents),sum(len(data) for _,data in self.contents),1))
        self.assertEqual(value['clicks'],0 if name=='lost_submit_permit' else 1)
        self.assertEqual(value['events'],['input','change'])
        self.assertEqual((value['buffered_bytes'],value['prepared_files'],value['native_exit']),(0,0,0))
        self.assertTrue(value['original_document_targets']);self.assertFalse(value['real_poe_used']);self.assertFalse(value['real_feishu_used'])
        self.assertFalse(value['upload_verified'])
        expected={'success':'ATTACHMENT_PAGE_CLIENT_RECORDED','slow_answer':'ATTACHMENT_PAGE_CLIENT_RECORDED',
            'collapsed_thinking':'ATTACHMENT_PAGE_CLIENT_RECORDED','expanded_thinking':'POE_ATTACHMENT_ANSWER_LAYOUT_UNRECOGNIZED',
            'lost_answer_ack':'ATTACHMENT_PAGE_CLIENT_DISCONNECTED','lost_submit_permit':'ATTACHMENT_PAGE_CLIENT_DISCONNECTED',
            'missing_file':'POE_ATTACHMENT_POSTED_COUNT_MISMATCH','changed_document':'ATTACHMENT_COMPLETION_ROUTE_TARGET_MISMATCH',
            'click_throws':'ATTACHMENT_PAGE_FAILED'}[name]
        self.assertEqual(value['code'],expected,value)
        self.assertEqual(value['state'],'RECORDED' if name in ('success','slow_answer','collapsed_thinking') else 'FAILED')
        self.assertEqual(value['page_cleanup'],'UNCONFIRMED' if name=='changed_document' else 'CONFIRMED')
        self.assertEqual(len(self.audits(AUDIT_TYPE)),int(committed))
        rows=[r for r in self.rows('outbox') if r['id']==sha256(('result:'+self.task_id).encode())[:40]]
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        files=[row for row in self.rows('attachment_files') if row['draft_id']==self.draft_id]
        grant=next(row for row in self.rows('attachment_upload_grants') if row['consumed_task_id']==self.task_id)
        self.assertEqual(len(files),len(self.contents))
        self.assertEqual(len(self.audits(FINALIZATION_AUDIT)),int(committed))
        if committed:
            self.assert_preserved('SUCCEEDED');self.assertEqual(self.proof()['phase'],'ATTACHMENT_COMPLETED')
            self.assertEqual(draft['state'],'COMPLETED');self.assertIsNotNone(draft['manifest'])
            self.assertTrue(all(row['state']=='COMPLETED' and row['file_key'] is None for row in files))
            self.assertEqual(grant['revoked'],1)
            self.drafts.sweep()
            self.assertTrue(all(not self.drafts._path(row['id']).exists() for row in files))
            self.assertEqual(len(rows),1)
            expected_reply='[Poe / GPT-5.4-Nano]\n'+getattr(self,'attachment_answer','海星73')
            self.assertEqual((rows[0]['chat_id'],rows[0]['content'],rows[0]['state']),
                (self.scope.chat_id,expected_reply,'PENDING'))
            self.assertTrue(self.gateway.poll_once());self.assertTrue(self.gateway.poll_once());self.assertFalse(self.gateway.poll_once())
            self.assertEqual(sum(item['content']==expected_reply for item in self.transport.items),1)
        else:
            self.assertEqual(rows,[]);self.reviewed()
            # Review revokes the send permission while retaining the original
            # batch and bytes; it must not restore a reusable upload grant.
            self.assertEqual(draft['state'],'SEALED');self.assertEqual(grant['revoked'],1)
            self.drafts.sweep()
            self.assertTrue(all(row['state']=='READY' and self.drafts._path(row['id']).is_file() for row in files))
        with AttachmentHostSession(self.repo) as host:self.assertEqual(host.status['recovered_tasks'],0)
        self.assertEqual(len(self.audits(AUDIT_TYPE)),int(committed))
        self.assertEqual(len(self.audits(FINALIZATION_AUDIT)),int(committed))

    def test_native_pipe_background_router_and_actual_bundle_complete_original_answer_once(self):self.scenario('success')
    def test_slow_model_answer_outlives_short_page_rpc_without_new_deadline(self):self.scenario('slow_answer')
    def test_final_native_eof_after_lost_answer_ack_preserves_one_durable_reply(self):self.scenario('lost_answer_ack')
    def test_lost_submit_permit_leaves_zero_clicks_and_never_reissues_permission(self):self.scenario('lost_submit_permit')
    def test_missing_posted_file_is_never_turned_into_partial_success(self):self.scenario('missing_file')
    def test_changed_document_is_not_replaced_for_completion_or_cleanup(self):self.scenario('changed_document')
    def test_uncertain_click_never_enters_answer_collection_or_replays(self):self.scenario('click_throws')
    def test_collapsed_thinking_yields_only_final_answer_and_one_original_reply(self):self.scenario('collapsed_thinking')
    def test_expanded_thinking_stops_without_answer_outbox_or_retry(self):self.scenario('expanded_thinking')
