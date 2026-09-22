import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_host_session import AttachmentHostSession
from test_attachment_upload_intent import IntentFixture

ROOT=Path(__file__).resolve().parents[1]

@unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
class AttachmentPageProcessTests(IntentFixture):
    def run_scenario(self,scenario):
        (self.root/'.local/attachment-page-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_PAGE_ROOT\n')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        history=json.loads(next(row['history'] for row in self.rows('poe_text_sessions') if row['chat_url']==self.job['target_url']))
        self.assertEqual(len(history),1)
        payload={'root':str(self.root),'python':sys.executable,'scenario':scenario,'history':history,
            'target_url':self.job['target_url'],'rows':[
                {'id':history[0]['user_message_id'],'role':'user','text':'synthetic migration question'},
                {'id':history[0]['assistant_message_id'],'role':'assistant','text':'synthetic migration answer'}]}
        result=subprocess.run(['node','tests/attachment_page_process_client.mjs'],cwd=ROOT,
            input=json.dumps(payload,ensure_ascii=False)+'\n',text=True,encoding='utf-8',capture_output=True,
            timeout=35,creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(result.returncode,0,result.stderr[:4000]);self.assertEqual(result.stderr,'')
        outcome=json.loads(result.stdout);self.assertEqual(outcome['native_exit'],0)
        self.assertEqual(outcome['disconnects'],1);self.assertEqual(outcome['timers'],0)
        self.assertTrue(outcome['dom_unchanged']);self.assertFalse(outcome['uploaded'])
        success=scenario=='success';has_journal=scenario in ('success','lost_intent_receipt')
        self.assertEqual(outcome['state'],'RECORDED' if success else 'FAILED')
        self.assertEqual(outcome['intents'],int(has_journal));self.reviewed(journal=has_journal)
        self.assertEqual(outcome['cleanup'],'UNCONFIRMED' if scenario=='foreign_document' else 'CONFIRMED')
        with AttachmentHostSession(self.repo) as replacement:self.assertEqual(replacement.status['recovered_tasks'],0)
        self.assert_review_notice()

    def test_real_v6_native_router_bundled_document_files_and_intent_round_trip(self):self.run_scenario('success')
    def test_real_v6_committed_receipt_loss_cancels_document_without_repeating_intent(self):self.run_scenario('lost_intent_receipt')
    def test_real_v6_foreign_document_response_stops_before_any_file_frames(self):self.run_scenario('foreign_document')
    def test_real_v6_pipe_disconnect_mid_chunk_clears_original_document_buffers(self):self.run_scenario('disconnect_chunk')
