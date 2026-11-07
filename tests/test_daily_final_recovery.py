"""Exact Seedance final-result recovery on synthetic normal-entry tasks only."""
import json
import time
from types import SimpleNamespace
import unittest

from bridge.daily_execution import DailyExecution
from bridge.daily_model_support import CAPABILITY as MODELS
from bridge.daily_video_results import (CAPABILITY, REFERENCE_CAPABILITY,
    DailyVideoResults, _permission_retry_context, retry_permission_rejected_upload)
from bridge.daily_video_links import (_context as link_context, schedule_link,
    pending_link, link_job, begin_link, complete_link)
from bridge.daily_video_recovery import context as read_context, schedule_read, begin_read
from bridge.domain import BridgeError
from test_daily_seedance_drafts import SeedanceDraftFixture


class FinalRecoveryTests(unittest.TestCase):
    def setUp(self):
        x=self.x=SeedanceDraftFixture(self)
        x.ready_source();x.enqueue_final();x.f.deliver()
        x.n.health(models_capability=MODELS,video_capability=CAPABILITY,
                   reference_capability=REFERENCE_CAPABILITY)
        request=x.n.call('poll',tab_id=17)['job']
        self.tid=x.final_task_id;self.assertEqual(request['task_id'],self.tid)
        self.bound={'task_id':self.tid,'document_id':'final-document','tab_id':17}
        x.n.call('bind',**self.bound,url=request['target_url'])
        x.n.call('prepared',**self.bound,parameters=request['parameters'])
        self.permit=x.n.call('intent',**self.bound)['permit']
        x.n.call('submitted',**self.bound,permit=self.permit,
                 chat_url=x.topic()['poe_url'],question_id='message-103')
        self.transfer=x.n.call('video_begin',**self.bound,permit=self.permit,
            question_id='message-103',answer_id='message-104',declared_size=None)['transfer_id']
        self.results=DailyVideoResults(x.f.store)
        self.store=x.f.store

    def reject_changed_source(self,context):
        for sql,args in (
            ('UPDATE daily_seedance_drafts SET draft_id=? WHERE source_task_id=?',
             ('foreign_draft',self.x.source_task_id)),
            ('UPDATE daily_seedance_drafts SET final_task_id=? WHERE source_task_id=?',
             (self.x.source_task_id,self.x.source_task_id)),
            ('UPDATE daily_sessions SET poe_url=? WHERE id=?',
             ('https://poe.com/chat/ForeignTopic123',self.x.sid))):
            with self.store.connect() as c:
                c.execute('BEGIN');c.execute(sql,args)
                with self.assertRaises(BridgeError):context(self.store,c,self.tid)
                c.rollback()
        self.assertEqual(self.x.topic()['parameters'],json.dumps(self.x.values,ensure_ascii=False,
                         separators=(',',':'),sort_keys=True))

    def ready_upload(self):
        self.x.n.call('video_chunk',**self.bound,transfer_id=self.transfer,offset=0,data='YWJj')
        self.x.n.call('video_end',**self.bound,transfer_id=self.transfer,size=3)
        self.x.n.call('cleaned',**self.bound,tab_closed=False)
        self.x.f.deliver()

    def close_native(self):
        self.x.n.host.close()
        self.x.f.deliver()

    def test_final_generated_interruption_can_read_original_only_and_keep_source_binding(self):
        self.x.n.call('video_chunk',**self.bound,transfer_id=self.transfer,offset=0,data='YQ==')
        job=self.x.job(self.tid)
        DailyExecution(self.store).fail(self.tid,job['lease'],'DAILY_PAGE_USER_INTERVENTION')
        self.close_native();self.results.cleanup()
        self.reject_changed_source(read_context)
        self.assertTrue(schedule_read(self.store,self.tid)['ok'])
        schedule_read(self.store,self.tid,apply=True)
        recovered,transfer=begin_read(self.results,self.tid,'final-document',17)
        self.assertEqual(json.loads(recovered['snapshot'])['seedance_draft']['source_task_id'],self.x.source_task_id)
        self.assertEqual(self.x.job(self.tid)['state'],'NEEDS_REVIEW')
        self.results.append(self.tid,job['lease'],'final-document',17,transfer,0,'YWJj')
        self.results.finish(self.tid,job['lease'],'final-document',17,transfer,3)
        self.assertEqual(self.x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(self.x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'],self.tid)

    def test_final_permission_rejected_upload_keeps_original_file_and_fixed_topic_configuration(self):
        self.ready_upload()
        def reject(source,name):raise BridgeError('FEISHU_FILE_UPLOAD_FAILED_99991672')
        self.results.upload_once(SimpleNamespace(upload_video=reject));self.close_native()
        self.reject_changed_source(_permission_retry_context)
        before=json.loads(self.x.job(self.tid)['snapshot'])
        self.assertTrue(retry_permission_rejected_upload(self.store,self.tid)['ok'])
        retry_permission_rejected_upload(self.store,self.tid,apply=True)
        sent=[]
        def upload(source,name):sent.append((name,source.read()));return 'file_final_original'
        self.results.upload_once(SimpleNamespace(upload_video=upload));self.x.f.deliver()
        self.assertEqual(sent,[('Poe-'+self.tid[:12]+'.mp4',b'abc')])
        self.assertEqual(json.loads(self.x.job(self.tid)['snapshot']),before)
        self.assertEqual(self.x.job(self.tid)['state'],'SUCCEEDED')
        self.assertEqual(self.x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)

    def test_final_unknown_upload_can_offer_verified_link_without_losing_exact_draft_proof(self):
        self.ready_upload()
        def unknown(source,name):raise TimeoutError('synthetic unknown upload')
        self.results.upload_once(SimpleNamespace(upload_video=unknown));self.close_native()
        self.reject_changed_source(link_context)
        schedule_link(self.store,self.tid,apply=True)
        with self.store.connect() as c:saved=pending_link(self.store,c)
        prepared=link_job(saved)
        self.assertEqual(prepared['seedance_draft'],json.loads(self.x.job(self.tid)['snapshot'])['seedance_draft'])
        self.assertEqual(prepared['seedance_context'],json.loads(self.x.job(self.tid)['snapshot'])['seedance_context'])
        self.assertEqual((prepared['last_question_id'],prepared['last_answer_id']),('message-101','message-102'))
        self.assertEqual(prepared['parameters']['draft'],'final')
        self.assertEqual(prepared['parameters']['resolution'],'1080p')
        begin_link(self.store,self.tid,'final-document',17,saved['transfer_id'])
        mid=complete_link(self.store,self.tid,'final-document',17,saved['transfer_id'],
            'https://pfst.cf2.poecdn.net/base/video/original_final',int(time.time()*1000))
        self.x.f.deliver()
        self.assertEqual(self.x.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'SENT')
        self.assertEqual(self.x.topic()['state'],'REVIEW')
        self.assertEqual(self.x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)


if __name__=='__main__':unittest.main()
