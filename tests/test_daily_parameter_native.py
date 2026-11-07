"""Wire-level draft proof and exact final job handoff; no live browser."""
import unittest
from bridge.domain import BridgeError
from test_daily_seedance_drafts import SeedanceDraftFixture


class ParameterNativeTests(unittest.TestCase):
    def test_original_page_proof_is_idempotent_and_cannot_change_the_draft_id(self):
        x=SeedanceDraftFixture(self);x.submit_source()
        proof={k:v for k,v in x.proof.items() if k!='lease'}
        self.assertTrue(x.n.call('video_draft_ready',**proof)['recorded'])
        self.assertTrue(x.n.call('video_draft_ready',**proof)['recorded'])
        for change in ({'draft_id':'another-draft'},{'answer_id':'message-103'},{'draft_id':None}):
            with self.assertRaises(BridgeError):x.n.call('video_draft_ready',**{**proof,**change})
        self.assertEqual(x.f.row('SELECT count(*) n FROM daily_seedance_drafts')['n'],1)

    def test_native_final_poll_keeps_original_topic_and_exact_draft(self):
        x=SeedanceDraftFixture(self);x.ready_source();x.enqueue_final();x.f.deliver()
        result=x.n.call('poll',tab_id=18)['job']
        self.assertEqual(result['task_id'],x.final_task_id)
        self.assertEqual(result['seedance_draft']['draft_id'],x.proof['draft_id'])
        self.assertEqual(result['target_url'],'https://poe.com/chat/DraftSource1234')
        self.assertEqual(result['last_question_id'],'message-101')
        self.assertEqual(result['parameters']['draft'],'final')
        self.assertEqual(result['files'],[])
