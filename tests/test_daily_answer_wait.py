import json
import time
import unittest
from contextlib import closing
from unittest.mock import patch

from bridge import daily_answer_wait as waiting
from bridge.daily_native import DailyNativeHost
from bridge.daily_status import request_stop
from bridge.domain import BridgeError
import test_daily_native as native_fixture


class AnswerWaitTests(unittest.TestCase):
    def setUp(self):
        self.f=native_fixture.DailyNativeTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.now=time.time();self.host=self.f.host
        self.host.clock=lambda:self.now;self.host.execution.clock=lambda:self.now
        self.host.wait_capability=waiting.CAPABILITY
        self.host.close_capability=waiting.CLOSE_CAPABILITY
        self.topic=self.f.claim();self.f.prepared()
        self.permit=self.f.call('intent',**self.f.bound)['permit']
        self.task=self.f.job['task_id']
        if self._testMethodName.startswith('test_video_'):
            # Only the isolated offline fixture: no browser or generation.
            import test_daily_video_results as video_fixture
            from bridge.daily_video_results import SCHEMA, DailyVideoResults, CAPABILITY
            with self.f.f.store.transaction() as c:c.executescript(SCHEMA)
            video_fixture.promote_synthetic_record(self.f.f,{'id':self.task},self.topic)
            if self._testMethodName.startswith('test_video_mov_'):
                with self.f.f.store.transaction() as c:
                    snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.task,)).fetchone()[0])
                    snap['model']={'id':'Seedance-2.5-EL','url':'https://poe.com/Seedance-2.5-EL',
                                   'profile':'seedance-25-el-video-v2','parameters':{}}
                    snap['parameters']={'task':'Auto','format':'mov'}
                    c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snap),self.task))
                    c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                              (json.dumps(snap['model']),json.dumps(snap['parameters']),self.topic['id']))
            self.host.job['snapshot']=json.loads(self.f.f.store.task(self.task)['snapshot'])
            self.host.video_results=DailyVideoResults(self.f.f.store,clock=lambda:self.now)
            self.host.video_capability=CAPABILITY
        if self._testMethodName.startswith('test_image_'):
            from pathlib import Path
            from bridge.daily_catalog import DailyCatalog
            from bridge.daily_image_results import SCHEMA, DailyImageResults
            from bridge.daily_model_support import IMAGE_MODEL, CAPABILITY
            model=next(m for m in json.loads(Path('config/models.example.json').read_text()) if m['id']==IMAGE_MODEL)
            model['enabled']=True
            with self.f.f.store.transaction() as c:
                c.executescript(SCHEMA)
                snap=json.loads(self.f.f.store.task(self.task)['snapshot'])
                snap.update(model=model,parameters=DailyCatalog([model]).defaults(IMAGE_MODEL),image_delivery='link')
                c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snap),self.task))
                c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                    (json.dumps(model),json.dumps(snap['parameters']),self.topic['id']))
            self.host.job['snapshot']=snap
            self.host.image_results=DailyImageResults(self.f.f.store,clock=lambda:self.now)
            self.host.models_capability=CAPABILITY
        self.call('wait_open',**self.f.bound,permit=self.permit)
        self.binding={'url':'https://poe.com/chat/Abcdef1234','question_id':'message-101','answer_id':'message-102'}
        self.call('wait_update',task_id=self.task,state='GENERATING',binding=self.binding)

    def call(self,action,**fields):
        self.f.health(heartbeat=self.now)
        return self.f.call(action,**fields)

    def saved(self):
        return json.loads(self.f.f.row('SELECT value FROM runtime_health WHERE key=?',(waiting.PREFIX+self.task,))['value'])

    def close_pages(self):
        for role,document in [('reader',self.saved()['reader']),('original',{
                'tab_id':17,'window_id':18,'document_id':self.f.bound['document_id']})]:
            for stage in ('PREPARED','REQUESTED','CLOSED'):
                self.call('wait_close',task_id=self.task,role=role,stage=stage,document=document,binding=self.binding)

    def receipts_sent(self):
        with self.f.f.store.transaction() as c:
            for i,mid in enumerate(self.saved()['outbox_ids']):
                c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mid,))
                c.execute('UPDATE daily_outbox SET platform_message_id=? WHERE id=?',('platform-'+str(i),mid))

    def reconnect(self):
        self.host.close();self.f.f.store.recover_execution();self.now+=3601
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close);self.f.host=self.host;self.f.session=None
        return self.call('hello',wait_capability=waiting.CAPABILITY,close_capability=waiting.CLOSE_CAPABILITY)

    def test_text_delivery_and_each_close_boundary_survive_reconnect_without_new_answer(self):
        reader=self.reader()
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'answer':'only saved answer'})
        saved=self.saved()
        self.assertEqual(self.reconnect()['dirty']['result_wait']['outbox_ids'],saved['outbox_ids'])
        self.assertEqual(self.call('wait_delivery',task_id=self.task)['delivery_state'],'PENDING')
        self.receipts_sent()
        original={'tab_id':17,'window_id':18,'document_id':self.f.bound['document_id']}
        for role,document in [('reader',reader),('original',original)]:
            for stage in ('PREPARED','REQUESTED','CLOSED'):
                self.call('wait_close',task_id=self.task,role=role,stage=stage,document=document,binding=self.binding)
                resumed=self.reconnect()['dirty']['result_wait']
                self.assertEqual(resumed['closing'][role]['phase'],stage)
                for key in ('original','proof','outbox_ids','binding'):self.assertEqual(resumed[key],saved[key])
                if stage=='REQUESTED':
                    ack=self.call('wait_close',task_id=self.task,role=role,stage=stage,document=document,binding=self.binding)
                    self.assertEqual(ack['closing'][role]['request_count'],2)
        self.call('wait_release',task_id=self.task)
        self.assertIsNone(self.reconnect()['dirty'])
        self.assertEqual(self.f.f.row("SELECT count(*) n FROM daily_outbox WHERE purpose='answer'")['n'],1)
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],1)

    def test_close_refuses_pending_unknown_wrong_document_binding_and_out_of_order_steps(self):
        reader=self.reader()
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'answer':'only saved answer'})
        fields={'task_id':self.task,'role':'reader','stage':'PREPARED','document':reader,'binding':self.binding}
        with self.assertRaisesRegex(BridgeError,'DELIVERY_UNCONFIRMED'):self.call('wait_close',**fields)
        self.receipts_sent()
        for change in ({'stage':'CLOSED'},{'stage':'REQUESTED'}, {'document':{**reader,'window_id':888}},
                {'binding':{**self.binding,'answer_id':'message-999'}},
                {'role':'original','document':{'tab_id':17,'window_id':18,'document_id':self.f.bound['document_id']}},
                {'task_id':'a'*32}):
            with self.assertRaises(BridgeError):self.call('wait_close',**(fields|change))
        with self.assertRaisesRegex(BridgeError,'CLOSE_UNCONFIRMED'):self.call('wait_release',task_id=self.task)
        self.host.close_capability=None
        for action,args in [('wait_close',fields),('wait_release',{'task_id':self.task})]:
            with self.assertRaisesRegex(BridgeError,'CLOSE_CAPABILITY_UNSUPPORTED'):self.call(action,**args)
        self.host.close_capability=waiting.CLOSE_CAPABILITY
        mid=self.saved()['outbox_ids'][0]
        with self.f.f.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(mid,))
        with self.assertRaisesRegex(BridgeError,'DELIVERY_UNCONFIRMED'):self.call('wait_close',**fields)
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],0)

    def test_sent_without_platform_receipt_cannot_resume_close_or_release(self):
        reader=self.reader()
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'answer':'only saved answer'})
        mid=self.saved()['outbox_ids'][0]
        with self.f.f.store.transaction() as c:c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mid,))
        with self.f.f.store.connect() as c:self.assertFalse(waiting.resumable(c,self.task))
        with self.assertRaisesRegex(BridgeError,'DELIVERY_UNCONFIRMED'):self.call('wait_delivery',task_id=self.task)

    def test_video_file_delivery_reconnect_never_restarts_transfer_and_releases_after_receipt(self):
        reader=self.reader();proof={'binding':self.binding,'video':{'mime':'video/mp4','width':640,'height':360,'duration':3.0}}
        transfer=self.call('wait_video_begin',task_id=self.task,reader=reader,proof=proof)['transfer_id']
        self.call('wait_video_chunk',task_id=self.task,reader=reader,transfer_id=transfer,offset=0,data='YWJj')
        self.call('wait_video_end',task_id=self.task,reader=reader,transfer_id=transfer,size=3)
        before=self.saved();resumed=self.reconnect()['dirty']['result_wait']
        self.assertEqual(resumed['outbox_ids'],before['outbox_ids'])
        self.assertEqual(resumed['state'],'DELIVERING')
        with self.assertRaises(BridgeError):self.call('wait_video_begin',task_id=self.task,reader=reader,proof=proof)
        self.receipts_sent();self.close_pages();self.call('wait_release',task_id=self.task)
        self.assertEqual(self.f.f.row("SELECT count(*) n FROM daily_outbox WHERE purpose='answer'")['n'],1)

    def test_video_mov_reader_link_accepts_unavailable_decoder_metadata_only_with_frozen_type(self):
        reader=self.reader();media={'mime':'video/quicktime','width':None,'height':None,'duration':None}
        proof={'binding':self.binding,'video':media,
               'url':'https://pfst.cf2.poecdn.net/base/video/synthetic-mov?pmaid=123',
               'checked_at_ms':int(self.now*1000)}
        for invalid in ({**media,'mime':'video/mp4'}, {**media,'width':640},
                        {**media,'duration':0}, {**media,'width':True,'height':True,'duration':1}):
            with self.assertRaisesRegex(BridgeError,'RESULT_UNVERIFIED'):
                self.call('wait_complete',task_id=self.task,reader=reader,proof={**proof,'video':invalid})
        self.call('wait_complete',task_id=self.task,reader=reader,proof=proof)
        self.assertEqual(self.saved()['proof'],proof)
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'SUCCEEDED')
        self.assertEqual(self.f.f.row("SELECT count(*) n FROM daily_outbox WHERE purpose='video_link'")['n'],1)
        with self.assertRaises(BridgeError):self.call('wait_complete',task_id=self.task,reader=reader,proof=proof)

    def test_video_mov_reader_download_retains_original_binding(self):
        reader=self.reader();proof={'binding':self.binding,
            'video':{'mime':'video/quicktime','width':None,'height':None,'duration':None}}
        transfer=self.call('wait_video_begin',task_id=self.task,reader=reader,proof=proof)['transfer_id']
        self.call('wait_video_chunk',task_id=self.task,reader=reader,transfer_id=transfer,offset=0,data='YWJj')
        self.call('wait_video_end',task_id=self.task,reader=reader,transfer_id=transfer,size=3)
        self.assertEqual(self.saved()['state'],'DELIVERING')
        self.assertEqual(self.saved()['binding'],self.binding)

    def test_7200_seconds_heartbeats_renew_lease_and_finish_once(self):
        for _ in range(120):
            self.now+=60;self.call('ping')
        row=self.f.f.row('SELECT state,lease_until FROM tasks WHERE id=?',(self.task,))
        self.assertEqual(row['state'],'RUNNING');self.assertGreater(row['lease_until'],self.now)
        self.call('complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',answer='finished after two hours')
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'SUCCEEDED')
        with self.assertRaises(BridgeError):
            self.call('complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',answer='duplicate')
        self.assertEqual(self.f.f.row("SELECT count(*) AS n FROM daily_outbox WHERE purpose='answer'")['n'],1)

    def test_frequent_renewals_validate_but_do_not_rewrite_snapshot_or_take_idle_write_locks(self):
        store=self.f.f.store; statements=[]; connect=store.connect; before=self.saved()
        def traced():
            c=connect();c.set_trace_callback(statements.append);return c
        with patch.object(store,'connect',traced):
            for tick in range(101):
                value=waiting.renew(store,self.task,self.host.job['lease'],self.now+tick/2)
                self.assertEqual(value['original'],before['original'])
        writes=[sql for sql in statements if sql.startswith(('UPDATE','INSERT','REPLACE'))]
        self.assertEqual(len(writes),1)
        self.assertTrue(writes[0].startswith('UPDATE tasks SET lease_until='))
        self.assertEqual(statements.count('BEGIN IMMEDIATE'),1)
        self.assertEqual(self.saved(),before)
        self.assertGreater(self.f.f.store.task(self.task)['lease_until'],self.now+100)

    def test_throttled_renewal_still_rejects_changed_owner_pause_and_expiry(self):
        store=self.f.f.store;lease=self.host.job['lease']
        with self.assertRaisesRegex(BridgeError,'DAILY_WAIT_OWNERSHIP_CHANGED'):
            waiting.renew(store,self.task,'other-owner',self.now+1)
        with self.assertRaisesRegex(BridgeError,'DAILY_LEASE_EXPIRED'):
            waiting.renew(store,self.task,lease,self.now+91)
        with store.transaction() as c:
            value=waiting.read(c,self.task);value['state']='CANCELLED';waiting.save(c,self.task,value)
        with self.assertRaisesRegex(BridgeError,'DAILY_WAIT_PAUSED'):
            waiting.renew(store,self.task,lease,self.now+1)

    def test_image_native_completion_after_7200_seconds_is_not_text_or_video(self):
        from test_daily_image_results import image_item
        for _ in range(120):self.now+=60;self.call('ping')
        result=self.call('images_complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',
                         images=[image_item(1),image_item(2)])
        self.assertEqual(result['result_type'],'images')
        self.assertEqual(self.f.f.row('SELECT count(*) n FROM daily_image_results')['n'],2)
        self.assertEqual(self.f.f.row("SELECT count(*) n FROM daily_outbox WHERE purpose IN ('answer','video_link')")['n'],0)
        with self.assertRaises(BridgeError):
            self.call('images_complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',images=[image_item()])

    def test_image_reader_completion_keeps_both_bindings_and_waits_for_all_receipts(self):
        from test_daily_image_results import image_item
        reader=self.reader()
        for _ in range(40):self.now+=60;self.call('ping')
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'images':[image_item(1),image_item(2)]})
        mids=self.saved()['outbox_ids'];self.assertEqual(len(mids),2)
        self.assertEqual(self.call('wait_delivery',task_id=self.task)['delivery_state'],'PENDING')
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mids[0],))
            c.execute("UPDATE daily_outbox SET platform_message_id='image-1' WHERE id=?",(mids[0],))
        with self.assertRaises(BridgeError):self.call('wait_release',task_id=self.task)
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mids[1],))
            c.execute("UPDATE daily_outbox SET platform_message_id='image-2' WHERE id=?",(mids[1],))
        self.close_pages();self.call('wait_release',task_id=self.task)
        self.assertEqual(self.saved()['original']['document_id'],self.f.bound['document_id'])
        self.assertEqual(self.saved()['reader_phase'],'CLOSED')

    def test_image_reader_requires_actual_new_worker_capability(self):
        from test_daily_image_results import image_item
        reader=self.reader()
        self.host.models_capability=None
        with self.assertRaisesRegex(BridgeError,'DAILY_MODEL_CAPABILITY_NOT_READY'):
            self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'images':[image_item()]})
        self.assertEqual(self.f.f.row('SELECT count(*) n FROM daily_image_results')['n'],0)

    def test_image_delivery_reconnect_keeps_committed_result_and_both_pages_after_3600_seconds(self):
        from test_daily_image_results import image_item
        reader=self.reader()
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'images':[image_item()]})
        saved=self.saved();lease=self.host.job['lease'];self.host.close()
        self.f.f.store.recover_execution();self.now+=3601
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close);self.f.host=self.host;self.f.session=None
        hello=self.call('hello',wait_capability=waiting.CAPABILITY,close_capability=waiting.CLOSE_CAPABILITY)
        self.assertEqual(hello['dirty']['task_state'],'SUCCEEDED')
        resumed=hello['dirty']['result_wait'];self.assertEqual(resumed['state'],'DELIVERING')
        for key in ('reader','binding','proof','outbox_ids','original'):self.assertEqual(resumed[key],saved[key])
        self.assertNotEqual(self.host.job['lease'],lease)
        for action,fields in [('intent',self.f.bound),('poll',{'tab_id':17}),('wait_complete',{'task_id':self.task,'reader':reader,
                'proof':{'binding':self.binding,'images':[image_item()]}})]:
            with self.assertRaises(BridgeError):self.call(action,**fields)
        self.assertEqual(self.call('wait_delivery',task_id=self.task)['delivery_state'],'PENDING')
        mid=saved['outbox_ids'][0]
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mid,))
            c.execute("UPDATE daily_outbox SET platform_message_id='image-once' WHERE id=?",(mid,))
        self.close_pages();self.call('wait_release',task_id=self.task)
        self.assertEqual(self.saved()['reader_phase'],'CLOSED')
        self.assertEqual(self.f.f.row('SELECT count(*) n FROM daily_image_results')['n'],1)

    def test_disconnect_and_store_recovery_preserve_confirmed_request(self):
        lease=self.host.job['lease'];self.host.close();self.f.f.store.recover_execution()
        self.assertEqual(self.saved()['state'],'PAUSED_CONNECTION')
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'RUNNING')
        self.now+=3600
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close);self.f.host=self.host;self.f.session=None
        hello=self.call('hello',wait_capability=waiting.CAPABILITY)
        self.assertEqual(hello['dirty']['result_wait']['binding'],self.binding)
        self.assertNotEqual(self.host.job['lease'],lease)
        with self.assertRaises(BridgeError):self.call('intent',**self.f.bound)
        with self.assertRaises(BridgeError):self.call('poll',tab_id=17)
        self.call('complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',answer='original only')

    def test_service_stop_pauses_wait_instead_of_asserting_not_submitted(self):
        self.f.health(heartbeat=time.time())
        self.assertEqual(request_stop(self.f.f.store)['code'],'DAILY_SERVICE_STOP_REQUESTED')
        self.host.close()
        self.assertEqual(self.saved()['state'],'PAUSED_SERVICE')
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'RUNNING')

    def test_cancel_keeps_submitted_identity_and_blocks_completion(self):
        with self.f.f.store.transaction() as c:
            waiting.cancel(c,self.task,self.topic['scope'],self.now)
        self.assertEqual(self.saved()['state'],'CANCELLED')
        self.assertEqual(self.f.f.row('SELECT question_id FROM daily_jobs WHERE task_id=?',(self.task,))['question_id'],'message-101')
        with self.assertRaises(BridgeError):
            self.call('complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',answer='not delivered')

    def test_single_reader_refresh_and_text_receipt_before_resource_release(self):
        reader={'tab_id':19,'window_id':20,'document_id':'reader-one'}
        self.call('wait_reader',task_id=self.task,event='create',reader=None)
        with self.assertRaises(BridgeError):self.call('wait_reader',task_id=self.task,event='create',reader=None)
        self.call('wait_reader',task_id=self.task,event='bind',reader=reader)
        for _ in range(40):self.now+=60;self.call('ping')
        self.call('wait_reader',task_id=self.task,event='refresh',reader=reader)
        reader={**reader,'document_id':'reader-two'}
        self.call('wait_reader',task_id=self.task,event='refreshed',reader=reader)
        self.assertEqual(self.saved()['previous_reader_document'],'reader-one')
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'answer':'original result'})
        with self.assertRaises(BridgeError):self.call('wait_release',task_id=self.task)
        mid=self.saved()['outbox_ids'][0]
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(mid,))
            c.execute("UPDATE daily_outbox SET platform_message_id='platform-message' WHERE id=?",(mid,))
        self.close_pages();self.call('wait_release',task_id=self.task)
        self.assertFalse(self.saved()['page_cleanup_verified'])
        self.assertEqual(self.saved()['original']['document_id'],self.f.bound['document_id'])
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],1)

    def test_network_wait_is_persistent_but_login_and_upstream_failure_are_terminal(self):
        self.call('wait_update',task_id=self.task,state='NETWORK',binding=self.binding)
        self.assertEqual(self.saved()['state'],'NETWORK')
        self.call('fail',task_id=self.task,code='DAILY_PAGE_SUBMISSION_FAILED')
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'NEEDS_REVIEW')
        self.f.f.store.recover_execution()
        with self.f.f.store.connect() as c:self.assertFalse(waiting.resumable(c,self.task))

    def test_reader_creation_unknown_never_creates_second_or_resumes_sending(self):
        self.call('wait_reader',task_id=self.task,event='create',reader=None)
        self.host.close()
        self.assertEqual(self.f.f.row('SELECT state FROM tasks WHERE id=?',(self.task,))['state'],'NEEDS_REVIEW')

    def test_mutated_question_model_file_or_document_cannot_resume(self):
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET document_id='another-document' WHERE task_id=?",(self.task,))
        with self.assertRaises(BridgeError):self.call('ping')
        # Restore only this synthetic fixture so its cleanup can close normally.
        with self.f.f.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET document_id=? WHERE task_id=?',(self.f.bound['document_id'],self.task))

    def test_binding_cannot_change_question_or_answer_after_checkpoint(self):
        for binding in ({**self.binding,'question_id':'message-333'},{**self.binding,'answer_id':'message-444'}):
            with self.assertRaises(BridgeError):self.call('wait_update',task_id=self.task,state='GENERATING',binding=binding)

    def reader(self):
        reader={'tab_id':19,'window_id':20,'document_id':'reader-one'}
        self.call('wait_reader',task_id=self.task,event='create',reader=None)
        self.call('wait_reader',task_id=self.task,event='created',reader={**reader,'document_id':None})
        self.call('wait_reader',task_id=self.task,event='bind',reader=reader)
        return reader

    def test_loading_reader_survives_disconnect_without_authorizing_another_window(self):
        reader={'tab_id':19,'window_id':20,'document_id':None}
        self.call('wait_reader',task_id=self.task,event='create',reader=None)
        self.call('wait_reader',task_id=self.task,event='created',reader=reader)
        self.host.close();self.f.f.store.recover_execution();self.now+=3600
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close);self.f.host=self.host;self.f.session=None
        hello=self.call('hello',wait_capability=waiting.CAPABILITY)
        self.assertEqual(hello['dirty']['result_wait']['reader_phase'],'LOADING')
        with self.assertRaises(BridgeError):self.call('wait_reader',task_id=self.task,event='create',reader=None)
        self.call('wait_reader',task_id=self.task,event='bind',reader={**reader,'document_id':'loaded-reader'})
        self.assertEqual(self.saved()['reader']['tab_id'],19)
        self.assertEqual(self.saved()['original']['tab_id'],17)

    def test_command_cancel_reports_possible_submission_and_cannot_cancel_another_user(self):
        denied=self.f.f.message('/cancel '+self.task,user='bob')
        self.assertFalse(denied['ok']);self.assertNotEqual(self.saved()['state'],'CANCELLED')
        reply=self.f.f.message('/cancel '+self.task,thread_id=self.topic['thread_id'])
        self.assertEqual(reply['code'],'DAILY_RESULT_CANCELLED')
        self.assertEqual(self.saved()['state'],'CANCELLED')
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],0)

    def test_card_cancel_uses_authenticated_owner_and_preserves_request_identity(self):
        denied=self.f.f.service.accept_card(self.f.f.callback(self.topic['id'],'cancel_task',operator='bob',task_id=self.task))
        self.assertEqual(denied['toast']['type'],'error')
        reply=self.f.f.service.accept_card(self.f.f.callback(self.topic['id'],'cancel_task',task_id=self.task))
        self.assertEqual(reply['toast']['type'],'success');self.assertEqual(self.saved()['state'],'CANCELLED')
        self.assertEqual(self.f.f.row('SELECT question_id FROM daily_jobs WHERE task_id=?',(self.task,))['question_id'],'message-101')

    def test_historical_unknown_without_new_wait_record_is_never_adopted(self):
        with self.f.f.store.transaction() as c:c.execute('DELETE FROM runtime_health WHERE key=?',(waiting.PREFIX+self.task,))
        self.host.close();self.f.f.store.recover_execution()
        self.assertEqual(self.f.f.store.task(self.task)['state'],'NEEDS_REVIEW')
        with self.f.f.store.connect() as c:self.assertFalse(waiting.resumable(c,self.task))

    def test_unknown_receipt_never_releases_or_stages_a_second_answer(self):
        reader=self.reader();proof={'binding':self.binding,'answer':'original only'}
        self.call('wait_complete',task_id=self.task,reader=reader,proof=proof)
        mid=self.saved()['outbox_ids'][0]
        with self.f.f.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(mid,))
        for action in ('wait_delivery','wait_release'):
            with self.assertRaises(BridgeError):self.call(action,task_id=self.task)
        with self.assertRaises(BridgeError):self.call('wait_complete',task_id=self.task,reader=reader,proof=proof)
        self.assertEqual(self.f.f.row("SELECT count(*) AS n FROM daily_outbox WHERE purpose='answer'")['n'],1)
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],0)

    def test_reconnect_cannot_use_legacy_cleanup_to_erase_the_unclosed_reader(self):
        reader=self.reader()
        self.call('wait_complete',task_id=self.task,reader=reader,proof={'binding':self.binding,'answer':'original only'})
        self.host.close()
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close);self.f.host=self.host;self.f.session=None
        self.call('hello',wait_capability=waiting.CAPABILITY)
        with self.assertRaisesRegex(BridgeError,'DAILY_WAIT_READ_ONLY'):
            self.call('cleaned',**self.f.bound,tab_closed=False)
        self.assertEqual(self.f.f.row('SELECT clean FROM daily_executor')['clean'],0)
        self.assertEqual(self.saved()['reader_phase'],'BOUND')

    def test_video_reader_file_fallback_keeps_original_document_and_one_durable_reply(self):
        reader=self.reader();proof={'binding':self.binding,'video':{'mime':'video/mp4','width':640,'height':360,'duration':3.0}}
        transfer=self.call('wait_video_begin',task_id=self.task,reader=reader,proof=proof)['transfer_id']
        with self.assertRaises(BridgeError):self.call('wait_video_begin',task_id=self.task,reader=reader,proof=proof)
        self.call('wait_video_chunk',task_id=self.task,reader=reader,transfer_id=transfer,offset=0,data='YWJj')
        with self.assertRaises(BridgeError):
            self.call('wait_video_chunk',task_id=self.task,reader={**reader,'document_id':'foreign'},transfer_id=transfer,offset=3,data='ZA==')
        self.call('wait_video_end',task_id=self.task,reader=reader,transfer_id=transfer,size=3)
        self.assertEqual(self.call('wait_delivery',task_id=self.task)['delivery_state'],'PENDING')
        mid=self.saved()['outbox_ids'][0]
        self.assertEqual(self.f.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'WAITING_FILE')
        job=self.f.f.row('SELECT document_id,tab_id,answer_id FROM daily_jobs WHERE task_id=?',(self.task,))
        self.assertEqual(job,{'document_id':self.f.bound['document_id'],'tab_id':17,'answer_id':'message-102'})
        self.assertEqual(self.f.f.row("SELECT count(*) AS n FROM daily_outbox WHERE purpose='answer'")['n'],1)
