from importlib.util import find_spec
import json
import os
from pathlib import Path
import subprocess
import sys
import unittest

from bridge.attachment_acceptance import PDF_FORMAT, PNG_FORMAT
from bridge.attachment_followup import configure
from bridge.attachment_formats import PDF, PNG
from pdf_fixture import pdf_bytes
from png_fixture import png_bytes
from attachment_followup_fixture import FollowupFixture


class AttachmentFollowupProcessTests(FollowupFixture):
    def failure_context(self, task_id, scenario):
        # Read only this fixture's temporary database, before unittest cleanup.
        task=self.store.task(task_id)
        proof=next((r for r in self.rows('poe_execution') if r['task_id']==task_id),None)
        status=self.runtime.status
        return json.dumps({'scenario':scenario,'task_state':task['state'],
            'result_present':task['result'] is not None,'phase':proof['phase'] if proof else None,
            'used_messages':self.used(),'runtime_state':status.get('state'),'runtime_code':status.get('code')})

    def execute(self, scenario='success', index=1):
        receipt=self.send('新的合成追问'+str(index));self.assertTrue(receipt['ok'],receipt)
        task_id=receipt['task_id'];snap=json.loads(self.store.task(task_id)['snapshot'])
        prior=[]
        for turn in snap['attachment_followup']['history'][1:]:
            proof=next(r for r in self.rows('poe_execution') if r['user_message_id']==turn['user_message_id'])
            task=self.store.task(proof['task_id']);before=json.loads(task['snapshot'])
            prior.append({**turn,'question':before['question'],'answer':task['result'].split('\n',1)[1]})
        process=subprocess.run(['node','tests/attachment_followup_process_client.mjs'],cwd=Path(__file__).resolve().parents[1],
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':scenario,
                'link':snap['attachment_followup'],'answer':'后续答案'+str(index),'user_id':'message-'+str(2000+index*2),
                'assistant_id':'message-'+str(2001+index*2),'prior':prior})+'\n',
            text=True,capture_output=True,encoding='utf-8',timeout=30,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        if process.returncode:
            self.fail(f'Node exit={process.returncode}; fixture={self.failure_context(task_id,scenario)}\n'
                      f'stdout={process.stdout}\nstderr={process.stderr}')
        result=json.loads(process.stdout)
        diagnostic=result['native_diagnostic']
        self.assertEqual(diagnostic['exit'],{'code':0,'signal':None},diagnostic)
        self.assertEqual(diagnostic['close'],{'code':0,'signal':None},diagnostic)
        self.assertTrue(all(diagnostic['ends'].values()),diagnostic)
        return task_id,result

    def test_registered_pipe_page_bundle_and_gateway_complete_two_followups(self):
        configure(self.root,self.origin_id)
        for index in (1,2):
            task_id,result=self.execute(index=index)
            self.assertEqual(result['status']['completed'],1,result)
            self.assertEqual(self.store.task(task_id)['state'],'SUCCEEDED')
            self.assertEqual((result['clicks'],result['file_events']),(1,0));self.assertTrue(result['targets_pinned'])
            self.assertEqual(result['requests'].count('submit_intent'),1)
            self.assertEqual(result['requests'].count('complete'),1)
        self.until(lambda:sum(r['content'].startswith('[Poe /') for r in self.transport.items)==3)
        self.assertTrue(all(r['chat_id']=='chat-alice' for r in self.transport.items))
        self.assertEqual(self.used(),4);self.assertEqual(len(self.rows('attachment_upload_jobs')),1)

    def test_pipe_missing_file_blocks_and_preserves_original_success(self):
        configure(self.root,self.origin_id);task_id,result=self.execute('missing_card')
        self.assertEqual((result['clicks'],result['file_events']),(0,0))
        self.assertEqual(self.store.task(task_id)['state'],'NEEDS_REVIEW')
        self.assertEqual(self.store.task(self.origin_id)['state'],'SUCCEEDED')
        self.assertNotIn('submit_intent',result['requests']);self.assertEqual(self.used(),3)

    def test_collapsed_thinking_answers_and_history_cross_native_pipe_without_expansion(self):
        configure(self.root,self.origin_id)
        for index in (1,2):
            task_id,result=self.execute('collapsed_thinking',index=index)
            self.assertEqual(result['status']['completed'],1,result)
            self.assertEqual(self.store.task(task_id)['state'],'SUCCEEDED')
            self.assertEqual(self.store.task(task_id)['result'],'[Poe / GPT-5.4-Nano]\n后续答案'+str(index))
            self.assertEqual((result['clicks'],result['file_events'],result['thinking_clicks']),(1,0,0))
            self.assertEqual(result['requests'].count('submit_intent'),1)
            self.assertEqual(result['requests'].count('complete'),1)
        self.until(lambda:sum(r['content'].startswith('[Poe /') for r in self.transport.items)==3)
        self.assertTrue(all(r['chat_id']=='chat-alice' for r in self.transport.items))
        self.assertEqual(self.used(),4);self.assertEqual(len(self.rows('attachment_upload_jobs')),1)

    def test_unrecognized_thinking_body_preserves_review_and_never_sends_again(self):
        configure(self.root,self.origin_id);task_id,result=self.execute('expanded_thinking')
        self.assertEqual(result['status']['code'],'POE_ATTACHMENT_FOLLOWUP_LAYOUT_UNRECOGNIZED',result)
        self.assertEqual(self.store.task(task_id)['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.store.task(task_id)['result'])
        self.assertEqual((result['clicks'],result['file_events'],result['thinking_clicks']),(1,0,0))
        self.assertEqual(result['requests'].count('submit_intent'),1);self.assertNotIn('complete',result['requests'])
        proof=next(r for r in self.rows('poe_execution') if r['task_id']==task_id)
        self.assertEqual(proof['phase'],'SUBMIT_INTENT');self.assertEqual(self.used(),3)
        self.assertFalse(self.send('do not retry')['ok']);self.assertEqual(self.used(),3)

    def test_disconnect_after_click_is_unknown_and_not_resubmitted(self):
        configure(self.root,self.origin_id);task_id,result=self.execute('disconnect_after_click')
        self.assertEqual(result['clicks'],1,result);self.assertEqual(result['file_events'],0)
        self.assertTrue(result['native_diagnostic']['injection_reached'],result)
        self.assertEqual(self.store.task(task_id)['state'],'NEEDS_REVIEW')
        self.assertEqual(result['requests'].count('submit_intent'),1);self.assertNotIn('complete',result['requests'])
        self.assertFalse(self.send('do not retry')['ok']);self.assertEqual(self.used(),3)

    def test_lost_intent_ack_is_held_even_without_a_dom_click(self):
        configure(self.root,self.origin_id);task_id,result=self.execute('lost_intent_ack')
        self.assertEqual(result['clicks'],0,result);self.assertEqual(self.store.task(task_id)['state'],'NEEDS_REVIEW')
        self.assertTrue(result['native_diagnostic']['injection_reached'],result)
        proof=next(r for r in self.rows('poe_execution') if r['task_id']==task_id)
        self.assertEqual(proof['phase'],'SUBMIT_INTENT');self.assertEqual(self.used(),3)


@unittest.skipUnless(find_spec('pypdf'),'optional PDF parser required')
class AttachmentFollowupPdfProcessTests(AttachmentFollowupProcessTests):
    attachment_profile=PDF
    attachment_contents=[('followup.pdf',pdf_bytes())]
    case_format=PDF_FORMAT


class AttachmentFollowupPngProcessTests(AttachmentFollowupProcessTests):
    attachment_profile=PNG
    attachment_contents=[('followup.png',png_bytes())]
    case_format=PNG_FORMAT
