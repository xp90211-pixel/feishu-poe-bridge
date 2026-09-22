import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_completion import AUDIT_TYPE
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_transfer import sha256
from bridge.native_protocol import read_message, write_message
from test_attachment_question_submit import QuestionSubmitFixture

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('node'), 'Node required')
class AttachmentCompletionProcessTests(QuestionSubmitFixture):
    def run_scenario(self, scenario):
        (self.root / '.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        child = subprocess.run(['node','tests/attachment_completion_process_client.mjs'],cwd=ROOT,
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':scenario})+'\n',
            text=True,encoding='utf-8',capture_output=True,timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(child.returncode,0,child.stderr[:5000]);self.assertEqual(child.stderr,'')
        result=json.loads(child.stdout);committed=scenario in ('success','lost_answer_ack')
        self.assertEqual(result['counts'],{'intent':1,'selection_permit':1,'selection_result':1,'question_submit':1,'answer_complete':int(committed)},result)
        self.assertEqual((result['files'],result['bytes'],result['assignments'],result['clicks']),(3,39814,1,1))
        self.assertEqual(result['events'],['input','change']);self.assertTrue(result['submit_attempted'])
        self.assertEqual((result['buffered_bytes'],result['prepared_files'],result['native_exit']),(0,0,0))
        self.assertFalse(result['real_poe_used']);self.assertFalse(result['upload_verified'])
        self.assertEqual(result['state'],'RECORDED' if scenario=='success' else 'NEEDS_REVIEW')
        self.assertEqual(result['code'],{'success':'ATTACHMENT_ANSWER_RECORDED','lost_answer_ack':'ATTACHMENT_PAGE_FAILED',
            'changed_answer':'POE_ATTACHMENT_ANSWER_CHANGED','missing_file':'POE_ATTACHMENT_POSTED_COUNT_MISMATCH',
            'changed_document':'ATTACHMENT_ANSWER_DOCUMENT_CHANGED','click_throws':'ATTACHMENT_PAGE_FAILED'}[scenario])
        self.assertEqual(result['answer_observed'],scenario=='success')
        self.assertEqual(result['completion_intent'],'RECORDED' if scenario=='success' else 'UNKNOWN' if committed else 'NOT_REQUESTED')
        self.assertEqual(len(self.audits(AUDIT_TYPE)),int(committed))
        mid=sha256(('result:'+self.task_id).encode())[:40]
        outbox=[r for r in self.rows('outbox') if r['id']==mid]
        if committed:
            self.assert_preserved('SUCCEEDED');self.assertEqual(self.proof()['phase'],'ATTACHMENT_COMPLETED')
            self.assertEqual(len(outbox),1);self.assertEqual((outbox[0]['chat_id'],outbox[0]['content'],outbox[0]['state']),
                (self.scope.chat_id,'[Poe / GPT-5.4-Nano]\n海星73','PENDING'))
            self.assertTrue(self.gateway.poll_once());self.assertTrue(self.gateway.poll_once());self.assertFalse(self.gateway.poll_once())
            self.assertEqual(sum(item['content']=='[Poe / GPT-5.4-Nano]\n海星73' for item in self.transport.items),1)
            self.assertFalse(any(r['content'].startswith('附件任务已暂停') for r in self.rows('outbox')))
        else:self.assertEqual(outbox,[]);self.reviewed()
        with AttachmentHostSession(self.repo) as host:self.assertEqual(host.status['recovered_tasks'],0)
        self.assertEqual(len(self.audits(AUDIT_TYPE)),int(committed))

    def test_real_native_pipeline_reaches_stable_answer_unique_outbox_and_original_route(self):self.run_scenario('success')
    def test_lost_completion_ack_keeps_one_answer_and_delivers_once_after_native_exit(self):self.run_scenario('lost_answer_ack')
    def test_changed_completed_answer_is_not_written_or_resubmitted(self):self.run_scenario('changed_answer')
    def test_partial_posted_batch_never_becomes_a_success(self):self.run_scenario('missing_file')
    def test_changed_original_document_never_becomes_a_success(self):self.run_scenario('changed_document')
    def test_uncertain_click_cannot_start_answer_collector_or_repeat_submission(self):self.run_scenario('click_throws')

    def test_registered_default_host_rejects_v9_without_claiming_the_task(self):
        from bridge.attachment_completion_native import AttachmentCompletionProtocol
        stream=io.BytesIO();write_message(stream,{'v':9,'action':'hello','seq':1,
            'nonce':'12345678-1234-1234-1234-123456789abc','capabilities':AttachmentCompletionProtocol.capabilities})
        child=subprocess.run([sys.executable,'-X','utf8','-c',
            'import sys; from bridge.native_host import main; raise SystemExit(main(sys.argv[1]))',str(self.root)],
            cwd=ROOT,input=stream.getvalue(),capture_output=True,timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(child.returncode,2);self.assertEqual(child.stderr,b'')
        response=io.BytesIO(child.stdout);self.assertEqual(read_message(response),{'v':1,'ok':False,'code':'INVALID_NATIVE_MESSAGE'})
        self.assertIsNone(read_message(response));self.assert_preserved('QUEUED')
