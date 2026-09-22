from contextlib import closing
import json
import time

from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.attachment_acceptance import FORMAT
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7, TextStartupRecovery7
from bridge.owner_text_entry7 import owner_text_status7
from bridge.poe_test import BOT, ENTRY, fingerprint
from bridge.poe_text import OwnerTextService
from test_attachment_completion import CompletionFixture
from test_attachment_schema7 import Schema7Fixture
from test_m1 import event


class CompletedAttachmentSwitchTests(CompletionFixture):
    def test_completed_attachment_to_text_new_topic_then_back_to_acceptance_preserves_evidence(self):
        host = self.start_complete(); host.complete_answer(self.complete); host.close()
        before = {table:self.rows(table) for table in ('attachment_upload_jobs','attachment_upload_grants','poe_execution')}
        old_session = self.original_session; used = self.used()
        store = OwnerTextGatewayStore7(self.store.path)
        config = FeishuConfig('app','synthetic','tenant',self.allowed)
        runtime = AttachmentPreviewRuntime(store,self.catalog,config,self.transport,
            resource_source=None,owner_text=True,poll_interval=.02,heartbeat_interval=.05)
        self.addCleanup(runtime.close,5)
        with runtime:
            result = runtime.accept(event('attachment followup is not enabled',message_id='switch-reject'))
            self.assertFalse(result['ok']); self.assertEqual(result['code'],'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')
            self.assertEqual(self.used(),used)
            self.assertTrue(runtime.accept(event('/new',message_id='switch-new'))['ok'])
            result = runtime.accept(event('new text topic',message_id='switch-text'))
            self.assertTrue(result['ok']); self.assertEqual(self.used(),used+1)
            task = self.store.task(result['task_id'])
            self.assertNotEqual(json.loads(task['snapshot'])['session_id'],old_session)
            runtime.accept(event('/cancel '+result['task_id'],message_id='switch-cancel'))
        self.assertEqual(before,{table:self.rows(table) for table in before})
        self.assertEqual(self.used(),used+1)
        case = {'format':FORMAT,'case_id':'c'*32,'scope':self.policy['scope'],
            'grant_id':self.policy['grant_id'],'policy_sha256':fingerprint(self.policy),
            'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),'expires_at':time.time()+300,
            'max_questions':1,'purpose':'synthetic mode-switch admission only','question':'synthetic next question',
            'files':[{'name':'next.txt','size':1,'sha256':'0'*64,'mime':'text/plain'}],
            'synthetic':True,'stop_on_unknown':True}
        (self.root/'.local/attachment-acceptance.json').write_text(json.dumps(case),encoding='utf-8')
        back = AttachmentPreviewRuntime(self.store,self.catalog,config,self.transport,
            resource_source=self.source,acceptance=True,poll_interval=.02,heartbeat_interval=.05)
        self.addCleanup(back.close,5)
        with back:
            result = back.accept(event('ordinary text remains disabled here',message_id='back-reject'))
            self.assertEqual(result['code'],'ATTACHMENT_PREVIEW_TEXT_DISABLED')
            with closing(self.store.connect()) as c:
                health = json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
            self.assertTrue(health['attachment_acceptance_enabled']); self.assertFalse(health['owner_text_enabled'])
        self.assertEqual(self.used(),used+1); self.assertEqual(before,{table:self.rows(table) for table in before})


class MixedSwitchTests(Schema7Fixture):
    def test_pending_attachment_is_rejected_without_partial_text_retirement_or_refund(self):
        self.enqueue()
        # Deliberate mixed/corrupt running set: validation must precede every write.
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='RUNNING',lease='synthetic',lease_until=? WHERE id=?",
                (time.time()-1,self.task_id))
        before = {table:self.rows(table) for table in ('tasks','attachment_upload_jobs','outbox','poe_text_grants')}
        result = owner_text_status7(self.root)
        self.assertFalse(result['ok']); self.assertEqual(result['code'],'SCHEMA7_TEXT_ATTACHMENTS_PENDING')
        with self.locked() as locks:
            with self.assertRaisesRegex(BridgeError,'TASK_TYPE_REQUIRED'):
                TextStartupRecovery7(OwnerTextGatewayStore7(self.store.path)).retire(**locks)
        self.assertEqual(before,{table:self.rows(table) for table in before})
