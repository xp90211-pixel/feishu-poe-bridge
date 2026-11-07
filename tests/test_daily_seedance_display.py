"""Synthetic delivery text keeps the exact observed draft ID in its own topic."""
from contextlib import closing
import json
import time
import unittest
import uuid

from bridge import daily_answer_wait as waiting
from bridge.daily_seedance_display import draft_id_notice, video_link_text
from bridge.daily_video_links import link_text
from bridge.domain import BridgeError
from test_daily_parameters import form_values
from test_daily_seedance_drafts import SeedanceDraftFixture


URL='https://pfst.cf2.poecdn.net/base/video/synthetic_draft'


class SeedanceDisplayTests(unittest.TestCase):
    def setUp(self):self.x=SeedanceDraftFixture(self)

    def answer(self,task_id):
        mid=uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:answer:'+task_id+':0').hex
        return json.loads(self.x.f.row('SELECT content FROM outbox WHERE id=?',(mid,))['content'])['text']

    def test_source_link_and_final_link_show_their_exact_draft_identity(self):
        x=self.x;x.ready_source()
        text=self.answer(x.source_task_id)
        self.assertIn('Draft ID: draft_synthetic_123',text);self.assertEqual(text.count(URL),1)
        x.enqueue_final();x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job']
        bound={'task_id':x.final_task_id,'tab_id':17,'document_id':'final-document'}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('submitted',**bound,permit=permit,chat_url=x.topic()['poe_url'],question_id='message-201')
        transfer=x.n.call('video_begin',**bound,permit=permit,question_id='message-201',
                         answer_id='message-202',declared_size=None)['transfer_id']
        x.n.call('video_link',**bound,transfer_id=transfer,url=URL,checked_at_ms=int(time.time()*1000))
        self.assertIn('本次完成的 Draft ID: draft_synthetic_123',self.answer(x.final_task_id))
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM daily_seedance_drafts')['n'],1)

    def test_persistent_reader_stages_draft_id_with_original_question_and_answer(self):
        x=self.x;x.n.host.wait_capability=waiting.CAPABILITY
        x.n.host.close_capability=waiting.CLOSE_CAPABILITY
        x.sid=x.f.message('synthetic draft')['session_id'];x.f.deliver()
        x.f.service.accept_card(x.f.callback(x.sid,form=form_values(x.model,x.values)));x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job'];task=request['task_id']
        bound={'task_id':task,'tab_id':17,'document_id':'draft-document'}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('wait_open',**bound,permit=permit)
        binding={'url':'https://poe.com/chat/DraftSource1234','question_id':'message-101','answer_id':'message-102'}
        x.n.call('wait_update',task_id=task,state='GENERATING',binding=binding)
        reader={'tab_id':19,'window_id':20,'document_id':'draft-reader'}
        x.n.call('wait_reader',task_id=task,event='create',reader=None)
        x.n.call('wait_reader',task_id=task,event='created',reader={**reader,'document_id':None})
        x.n.call('wait_reader',task_id=task,event='bind',reader=reader)
        x.n.call('wait_draft_ready',task_id=task,reader=reader,binding=binding,draft_id='exact-reader-id')
        x.n.call('wait_complete',task_id=task,reader=reader,proof={'binding':binding,'url':URL,
            'checked_at_ms':int(time.time()*1000),'video':{'mime':'video/mp4','width':640,'height':480,'duration':4}})
        self.assertIn('Draft ID: exact-reader-id',self.answer(task))
        self.assertEqual(x.job(task)['answer_id'],'message-102')
        with self.assertRaises(BridgeError):
            x.n.call('wait_complete',task_id=task,reader=reader,proof={})

    def test_unverified_or_other_scope_ids_are_not_displayed(self):
        x=self.x;job=x.submit_source()
        with closing(x.f.store.connect()) as c:
            with self.assertRaises(BridgeError):draft_id_notice(c,job,x.topic(),answer_id='message-102')
        x.record()
        with closing(x.f.store.connect()) as c:
            self.assertIn(x.proof['draft_id'],draft_id_notice(c,job,x.topic(),answer_id='message-102'))
            for topic,answer in (({**x.topic(),'scope':'other'},'message-102'),(x.topic(),'message-999')):
                with self.assertRaises(BridgeError):draft_id_notice(c,job,topic,answer_id=answer)
            ordinary={**job,'snapshot':json.dumps({'model':{'profile':'omni-12-video-v2'}})}
            self.assertEqual(video_link_text(c,ordinary,x.topic(),URL),link_text(URL))

    def test_original_file_preparation_notice_also_keeps_draft_id(self):
        x=self.x;x.submit_source();x.record()
        transfer=x.n.call('video_begin',**x.n.bound,permit=x.permit,
            question_id='message-101',answer_id='message-102',declared_size=3)['transfer_id']
        x.n.call('video_chunk',**x.n.bound,transfer_id=transfer,offset=0,data='YWJj')
        x.n.call('video_end',**x.n.bound,transfer_id=transfer,size=3)
        mid=uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:video-ready:'+x.source_task_id).hex
        text=json.loads(x.f.row('SELECT content FROM outbox WHERE id=?',(mid,))['content'])['text']
        self.assertIn('Draft ID: draft_synthetic_123',text)
        self.assertIn('正在准备文件回传',text)


if __name__=='__main__':unittest.main()
