"""Actual typed Host calls, synthetic already-submitted completion records."""
import base64
import io
import json
import time
import unittest

import test_daily_native as native_fixture
from test_daily_video_results import promote_synthetic_record
from bridge.daily_native import DailyNativeHost
from bridge.daily_video_results import migrate_video_results
from bridge.domain import BridgeError
from bridge.daily_catalog import DailyCatalog
from bridge.daily_video_results import CAPABILITY, REFERENCE_CAPABILITY
from bridge.attachment_stream import AttachmentSpool
from bridge.daily_files import binding_for
from bridge.daily_store import encoded
from test_daily_catalog import omni_entry


class OrdinaryVideoNativeTests(unittest.TestCase):
    def setUp(self):
        self.n=native_fixture.DailyNativeTests();self.n.setUp();self.addCleanup(self.n.doCleanups)
        self.n.host.close();migrate_video_results(self.n.root)
        self.n.host=DailyNativeHost(self.n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.n.host.close)
        self.n.session=None
        self.n.health(video_capability=CAPABILITY)

    def queue_references(self, reference=False, count=1):
        f=self.n.f;f.service.catalog=DailyCatalog([omni_entry(reference=reference)])
        sid=f.message('animate the reference')['session_id']
        for index in range(count):
            f.message(message_type='file',content=json.dumps({'file_key':'ref_'+str(index),'file_name':str(index)+'.webp'}))
        f.deliver()
        self.assertEqual(f.service.accept_card(f.callback(sid))['toast']['type'],'success');f.deliver()
        topic=f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,));batch=f.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        spool=AttachmentSpool(self.n.root/'.local/daily-files',binding_for(topic,batch))
        with f.store.transaction() as c:
            files=c.execute('SELECT * FROM daily_files WHERE batch_id=? ORDER BY rowid',(batch['id'],)).fetchall()
            for index,file in enumerate(files):
                item=spool.receive(io.BytesIO(b'abc'),name=file['name'],mime='image/webp',declared_size=3)
                c.execute("UPDATE daily_files SET state='READY',local_ref=?,size=3,mime=? WHERE id=?",(item.file_id,item.mime,file['id']))
            c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?',(encoded(spool.reference()),batch['id']))
        f.deliver()
        reply=f.service.accept_card(f.callback(sid,'submit',batch_id=batch['id']))
        self.assertEqual(reply['toast']['type'],'success',reply)
        return topic,f.row('SELECT task_id FROM daily_batches WHERE id=?',(batch['id'],))['task_id']

    def test_reference_files_transfer_before_prepare_then_one_original_topic_video_result(self):
        self.n.health(video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.n.call('hello',video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        topic,tid=self.queue_references(reference=True,count=5)
        job=self.n.call('poll',tab_id=17)['job'];self.assertEqual(job['task_id'],tid)
        bound={'task_id':tid,'tab_id':17,'document_id':'reference-doc'}
        self.n.call('bind',**bound,url=job['target_url'])
        with self.assertRaisesRegex(BridgeError,'TRANSFER_INCOMPLETE'):
            self.n.call('prepared',**bound,parameters=job['parameters'])
        frames=[]
        while True:
            frame=self.n.call('frame',task_id=tid)['frame'];frames.append(frame)
            if frame['kind']=='end':break
        self.assertEqual(len(job['files']),5)
        self.assertEqual(sum(f['kind']=='file_end' for f in frames),5)
        self.n.call('prepared',**bound,parameters=job['parameters'])
        self.n.health(video_capability=CAPABILITY)
        with self.assertRaisesRegex(BridgeError,'REFERENCE_CAPABILITY_NOT_READY'):
            self.n.call('intent',**bound)
        self.assertIsNone(self.n.f.row('SELECT submission_id FROM daily_jobs')['submission_id'])
        self.n.health(video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        permit=self.n.call('intent',**bound)['permit']
        self.n.call('submitted',**bound,permit=permit,chat_url='https://poe.com/chat/Abcdef1234',question_id='message-101')
        transfer=self.n.call('video_begin',**bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=3)['transfer_id']
        self.n.call('video_chunk',**bound,transfer_id=transfer,offset=0,data='YWJj')
        self.n.call('video_end',**bound,transfer_id=transfer,size=3)
        self.n.call('cleaned',**bound,tab_closed=False)
        self.assertEqual(self.n.f.row('SELECT state FROM tasks WHERE id=?',(tid,))['state'],'SUCCEEDED')
        self.assertEqual(self.n.f.row("SELECT session_id,thread_id FROM daily_outbox WHERE msg_type='file'"),
                         {'session_id':topic['id'],'thread_id':topic['thread_id']})

    def test_old_client_cannot_skip_image_and_execute_later_same_topic_text(self):
        self.n.call('hello',video_capability=CAPABILITY)
        topic,tid=self.queue_references()
        self.n.f.message('later text',thread_id=topic['thread_id'],root_id=topic['root_id']);self.n.f.deliver()
        self.assertEqual(self.n.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertIsNone(self.n.call('poll',tab_id=17)['job'])
        self.n.f.service.catalog=self.n.f.catalog;bob=self.n.f.start('bob')
        self.assertEqual(self.n.call('poll',tab_id=17)['job']['session_id'],bob['id'])
        self.assertEqual(self.n.f.row("SELECT COUNT(*) n FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? AND t.state='QUEUED'",(topic['id'],))['n'],2)

    def test_ordinary_card_to_generated_file_uses_negotiated_native_capability(self):
        self.n.call('hello',video_capability=CAPABILITY)
        self.n.f.service.catalog=DailyCatalog([omni_entry()])
        topic=self.n.claim()
        self.assertEqual(self.n.job['parameters'],{'task':'Auto','resolution':'360p','aspect_ratio':'16:9'})
        permit=self.n.submitted()
        transfer=self.n.call('video_begin',**self.n.bound,permit=permit,
            question_id='message-101',answer_id='message-102',declared_size=3)['transfer_id']
        self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=0,data='YWJj')
        self.n.call('video_end',**self.n.bound,transfer_id=transfer,size=3)
        self.n.call('cleaned',**self.n.bound,tab_closed=False)
        self.assertEqual(self.n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],1)
        self.assertEqual(self.n.f.row('SELECT state FROM daily_sessions WHERE id=?',(topic['id'],))['state'],'ACTIVE')

    def test_ordinary_link_is_a_typed_result_and_cannot_then_receive_file_bytes(self):
        from bridge.daily_video_results import LINK_CAPABILITY
        n=self.n;n.call('hello',video_capability=CAPABILITY,link_capability=LINK_CAPABILITY)
        n.f.service.catalog=DailyCatalog([omni_entry()]);n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        fields={**n.bound,'transfer_id':transfer,'url':'https://pfst.cf2.poecdn.net/base/video/synthetic-result','checked_at_ms':int(time.time()*1000)}
        self.assertEqual(n.call('video_link',**fields)['result_type'],'video_link')
        with self.assertRaises(BridgeError):n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        self.assertEqual(n.f.row('SELECT size,file_key,state FROM daily_video_results'),{'size':0,'file_key':None,'state':'LINK_STAGED'})
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='video_link'")['n'],1)
        n.call('cleaned',**n.bound,tab_closed=False)

    def test_explicit_link_review_is_read_only_and_preserves_upload_unknown(self):
        from unittest.mock import Mock
        from bridge.daily_video_links import schedule_link
        from bridge.daily_video_results import LINK_CAPABILITY
        n=self.n;n.call('hello',video_capability=CAPABILITY)
        n.f.service.catalog=DailyCatalog([omni_entry()]);n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj');n.call('video_end',**n.bound,transfer_id=transfer,size=3)
        n.call('cleaned',**n.bound,tab_closed=False)
        n.host.video_results.upload_once(Mock(upload_video=Mock(side_effect=OSError('uncertain'))))
        n.host.close();n.f.deliver();schedule_link(n.f.store,n.job['task_id'],apply=True)
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None;self.addCleanup(n.host.close)
        n.health(video_capability=CAPABILITY)
        hello=n.call('hello',video_capability=CAPABILITY,link_capability=LINK_CAPABILITY)
        self.assertIsNone(hello['dirty']);saved=hello['link_recovery'];transfer=saved['recovery']['transfer_id']
        n.call('video_link_recover',**n.bound,transfer_id=transfer)
        for action,fields in [('poll',{'tab_id':17}),('intent',n.bound),
            ('video_chunk',{**n.bound,'transfer_id':transfer,'offset':0,'data':'YWJj'})]:
            with self.assertRaisesRegex(BridgeError,'LINK_READ_ONLY'):n.call(action,**fields)
        n.call('video_link',**n.bound,transfer_id=transfer,url='https://pfst.cf2.poecdn.net/base/video/synthetic-result',checked_at_ms=int(time.time()*1000))
        n.call('cleaned',**n.bound,tab_closed=False);n.f.deliver()
        self.assertEqual(n.f.row('SELECT state FROM daily_video_results')['state'],'UNKNOWN')
        self.assertEqual(n.f.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE purpose='video_link' AND o.state='SENT'")['n'],1)

    def test_link_review_uses_frozen_metadata_after_normal_input_cleanup(self):
        from unittest.mock import Mock
        from bridge.daily_video_links import schedule_link
        from bridge.daily_video_results import LINK_CAPABILITY
        from bridge.daily_files import DailyFileDownloads
        n=self.n;n.health(video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        n.call('hello',video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        topic,tid=self.queue_references(reference=True);job=n.call('poll',tab_id=17)['job']
        bound={'task_id':tid,'tab_id':17,'document_id':'reference-doc'}
        n.call('bind',**bound,url=job['target_url'])
        while n.call('frame',task_id=tid)['frame']['kind']!='end':pass
        n.call('prepared',**bound,parameters=job['parameters']);permit=n.call('intent',**bound)['permit']
        n.call('submitted',**bound,permit=permit,chat_url='https://poe.com/chat/Abcdef1234',question_id='message-101')
        transfer=n.call('video_begin',**bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        n.call('video_chunk',**bound,transfer_id=transfer,offset=0,data='YWJj');n.call('video_end',**bound,transfer_id=transfer,size=3)
        n.call('cleaned',**bound,tab_closed=False)
        n.host.video_results.upload_once(Mock(upload_video=Mock(side_effect=OSError('uncertain'))))
        n.host.close();n.f.deliver()
        with self.assertRaisesRegex(BridgeError,'INPUT_CLEANUP_REQUIRED'):schedule_link(n.f.store,tid,apply=True)
        DailyFileDownloads(n.f.service,Mock()).cleanup_expired()
        self.assertEqual(n.f.row('SELECT state,spool_ref FROM daily_batches'),{'state':'CLEANED','spool_ref':None})
        schedule_link(n.f.store,tid,apply=True)
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None;self.addCleanup(n.host.close)
        n.health(video_capability=CAPABILITY)
        saved=n.call('hello',video_capability=CAPABILITY,link_capability=LINK_CAPABILITY)['link_recovery']
        self.assertEqual(saved['job']['files'][0]['file_id'],job['files'][0]['file_id'])
        self.assertEqual(saved['job']['files'][0]['actual_size'],3)
        self.assertEqual(saved['job']['files'][0]['declared_size'],3)
        self.assertIsNone(n.f.row('SELECT local_ref FROM daily_files')['local_ref'])
        n.call('video_link_recover',**bound,transfer_id=saved['recovery']['transfer_id'])
        n.call('fail',task_id=tid,code='DAILY_PAGE_FILES_INVALID');n.host.close()
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM review_audit WHERE decision='link-failed'")['n'],1)
        with self.assertRaises(BridgeError):schedule_link(n.f.store,tid,apply=True)
        schedule_link(n.f.store,tid,apply=True,after_input_preflight_failure=True)
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None;self.addCleanup(n.host.close)
        n.health(video_capability=CAPABILITY)
        repaired=n.call('hello',video_capability=CAPABILITY,link_capability=LINK_CAPABILITY)['link_recovery']
        retry_id=repaired['recovery']['transfer_id'];self.assertNotEqual(retry_id,saved['recovery']['transfer_id'])
        n.call('video_link_recover',**bound,transfer_id=retry_id)
        n.call('video_link',**bound,transfer_id=retry_id,url='https://pfst.cf2.poecdn.net/base/video/synthetic-result',checked_at_ms=int(time.time()*1000))
        n.call('cleaned',**bound,tab_closed=False);n.f.deliver();n.host.close()
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM review_audit WHERE decision='link-failed'")['n'],1)
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM review_audit WHERE decision='link-complete'")['n'],1)
        with self.assertRaises(BridgeError):schedule_link(n.f.store,tid,apply=True,after_input_preflight_failure=True)

    def recovery_case(self):
        from bridge.daily_video_recovery import schedule_read
        n=self.n;n.call('hello',video_capability=CAPABILITY)
        n.f.service.catalog=DailyCatalog([omni_entry()]);n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        n.call('fail',task_id=n.job['task_id'],code='DAILY_PAGE_USER_INTERVENTION')
        n.host.close();n.f.deliver();n.host.video_results.cleanup()
        schedule_read(n.f.store,n.job['task_id'],apply=True)
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None
        self.addCleanup(n.host.close);n.health(video_capability=CAPABILITY)

    def test_explicit_recovery_is_negotiated_and_cannot_call_generation_actions(self):
        from bridge.daily_video_recovery import CAPABILITY as RECOVERY
        self.recovery_case();n=self.n
        old=n.call('hello',video_capability=CAPABILITY)
        self.assertNotIn('recovery',old['dirty'])
        n.host.close();n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None
        self.addCleanup(n.host.close)
        hello=n.call('hello',video_capability=CAPABILITY,recovery_capability=RECOVERY)
        transfer=hello['dirty']['recovery']['transfer_id']
        self.assertEqual(hello['dirty']['job']['target_url'],'https://poe.com/Gemini-Omni-1.1-Flash')
        reply=n.call('video_recover',**n.bound,transfer_id=transfer)
        self.assertTrue(reply['read_only'])
        for action,fields in [('prepared',{'parameters':n.job['parameters']}),('intent',{})]:
            with self.assertRaisesRegex(BridgeError,'RECOVERY_READ_ONLY'):n.call(action,**n.bound,**fields)
        with self.assertRaisesRegex(BridgeError,'RECOVERY_READ_ONLY'):n.call('poll',tab_id=17)
        n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        n.call('video_end',**n.bound,transfer_id=transfer,size=3)
        n.call('cleaned',**n.bound,tab_closed=False)
        self.assertEqual(n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],1)

    def test_recovery_disconnect_is_terminal_and_new_hello_does_not_offer_it(self):
        from bridge.daily_video_recovery import CAPABILITY as RECOVERY
        self.recovery_case();n=self.n
        hello=n.call('hello',video_capability=CAPABILITY,recovery_capability=RECOVERY)
        transfer=hello['dirty']['recovery']['transfer_id']
        n.call('video_recover',**n.bound,transfer_id=transfer);n.host.close()
        self.assertEqual(n.f.row('SELECT state FROM daily_video_results')['state'],'RECOVERY_FAILED')
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None
        self.addCleanup(n.host.close)
        hello=n.call('hello',video_capability=CAPABILITY,recovery_capability=RECOVERY)
        self.assertNotIn('recovery',hello['dirty'])
        self.assertEqual(n.f.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')

    def test_drop_between_start_and_receipt_preserves_queue_and_old_client_skips_only_video(self):
        self.n.call('hello') # An old installed client cannot claim video work.
        f=self.n.f;f.service.catalog=DailyCatalog([omni_entry()])
        sid=f.message('ordinary video')['session_id'];f.deliver()
        self.assertEqual(f.service.accept_card(f.callback(sid))['toast']['type'],'success')
        with f.store.transaction() as c:
            c.execute("DELETE FROM runtime_health WHERE key='daily_native'")
        self.n.health(connected=False,video_capability=CAPABILITY)
        f.deliver() # Official topic receipt arrived while Native was offline.
        self.assertEqual(f.row('SELECT state FROM daily_sessions WHERE id=?',(sid,))['state'],'ACTIVE')
        self.assertEqual(f.row('SELECT state FROM tasks')['state'],'QUEUED')
        self.n.health(video_capability=CAPABILITY)
        self.assertIsNone(self.n.call('poll',tab_id=17)['job'])
        f.service.catalog=f.catalog
        bob=f.start('bob','other supported model')
        request=self.n.call('poll',tab_id=17)['job']
        self.assertEqual(request['session_id'],bob['id'])
        self.assertEqual(f.row('SELECT t.state FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=?',(sid,))['state'],'QUEUED')

    def test_stale_native_health_cannot_issue_video_submit_intent(self):
        self.n.call('hello',video_capability=CAPABILITY)
        self.n.f.service.catalog=DailyCatalog([omni_entry()]);self.n.claim();self.n.prepared()
        with self.n.f.store.transaction() as c:
            row=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_native'").fetchone()[0])
            row['heartbeat']=time.time()-20
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'",(json.dumps(row),))
        with self.assertRaisesRegex(BridgeError,'DAILY_VIDEO_CAPABILITY_NOT_READY'):
            self.n.call('intent',**self.n.bound)
        self.assertIsNone(self.n.f.row('SELECT submission_id FROM daily_jobs')['submission_id'])


class DailyVideoNativeTests(unittest.TestCase):
    def setUp(self):
        self.n=native_fixture.DailyNativeTests();self.n.setUp();self.addCleanup(self.n.doCleanups)
        self.n.host.close()
        migrate_video_results(self.n.root)
        self.n.host=DailyNativeHost(self.n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.n.host.close)
        self.n.session=None;self.n.call('hello')
        topic=self.n.claim();self.permit=self.n.submitted()
        promote_synthetic_record(self.n.f,self.n.host.job,topic)

    def begin(self,**extra):
        fields=dict(self.n.bound,permit=self.permit,question_id='message-101',answer_id='message-102',declared_size=3)
        fields.update(extra)
        return self.n.call('video_begin',**fields)

    def test_native_completion_frames_persist_once_and_release_browser(self):
        transfer=self.begin()['transfer_id']
        self.assertEqual(self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=0,data='YWJj')['received_bytes'],3)
        self.assertTrue(self.n.call('video_end',**self.n.bound,transfer_id=transfer,size=3)['complete'])
        with self.assertRaises(BridgeError):self.n.call('video_end',**self.n.bound,transfer_id=transfer,size=3)
        self.n.call('cleaned',**self.n.bound,tab_closed=False)
        self.assertIsNone(self.n.host.dirty())
        self.assertEqual(self.n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],1)

    def test_disconnect_after_generated_never_requeues(self):
        self.begin();self.n.host.close()
        self.assertEqual(self.n.f.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')
        self.assertEqual(self.n.f.row('SELECT answer_id FROM daily_jobs')['answer_id'],'message-102')
        self.n.f.store.recover_execution()
        self.assertIsNone(self.n.f.store.claim())

    def test_candidate_page_capability_cannot_open_the_ordinary_native_generation_gate(self):
        # Isolated fixture only: model a prepared record whose frozen model is
        # Omni. No real task, permission or prior submission is rewritten.
        task_id=self.n.bound['task_id']
        with self.n.f.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET phase='PREPARED',submission_id=NULL WHERE task_id=?",(task_id,))
        with self.assertRaisesRegex(BridgeError,'DAILY_VIDEO_CAPABILITY_NOT_READY'):
            self.n.call('intent',**self.n.bound)
        row=self.n.f.row('SELECT phase,submission_id FROM daily_jobs WHERE task_id=?',(task_id,))
        self.assertEqual(row['phase'],'PREPARED');self.assertIsNone(row['submission_id'])

    def test_generated_download_failure_can_release_verified_page_without_resuming_failed_topic(self):
        transfer=self.begin()['transfer_id']
        task_id=self.n.bound['task_id']
        self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=0,data='YQ==')
        result=self.n.call('fail',task_id=task_id,code='DAILY_VIDEO_DOWNLOAD_FAILED')
        self.assertEqual(result['state'],'NEEDS_REVIEW')
        topic=self.n.f.row('SELECT session_id FROM daily_jobs WHERE task_id=?',(task_id,))['session_id']
        self.assertEqual(self.n.f.row('SELECT state FROM daily_sessions WHERE id=?',(topic,))['state'],'REVIEW')
        self.n.f.start('bob')
        with self.assertRaisesRegex(BridgeError,'CLEANUP_REQUIRED'):self.n.call('poll',tab_id=17)
        with self.assertRaisesRegex(BridgeError,'DOCUMENT_CHANGED'):
            self.n.call('cleaned',**{**self.n.bound,'document_id':'another-document'},tab_closed=False)
        self.assertEqual(self.n.f.row('SELECT clean FROM daily_executor')['clean'],0)
        self.n.call('cleaned',**self.n.bound,tab_closed=False)
        self.n.host.video_results.cleanup()
        output=self.n.f.row('SELECT state,local_ref FROM daily_video_results WHERE task_id=?',(task_id,))
        self.assertEqual(output['state'],'CLEANED');self.assertIsNone(output['local_ref'])
        self.assertFalse(self.n.host.video_results._path(transfer).exists())
        next_job=self.n.call('poll',tab_id=17)['job']
        self.assertIsNotNone(next_job);self.assertNotEqual(next_job['task_id'],task_id)
        self.assertEqual(self.n.f.row('SELECT state FROM tasks WHERE id=?',(task_id,))['state'],'NEEDS_REVIEW')
        self.assertEqual(self.n.f.row('SELECT answer_id FROM daily_jobs WHERE task_id=?',(task_id,))['answer_id'],'message-102')
        self.assertEqual(self.n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE session_id=? AND purpose='execution_error'",(topic,))['n'],1)
        self.assertEqual(self.n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],0)

    def test_protocol_rejects_arbitrary_url_path_and_wrong_document(self):
        for key in ('url','file_key','local_path'):
            with self.assertRaisesRegex(BridgeError,'FRAME_INVALID'):self.begin(**{key:'not-allowed'})
        transfer=self.begin()['transfer_id']
        with self.assertRaisesRegex(BridgeError,'DOCUMENT_CHANGED'):
            self.n.call('video_chunk',**{**self.n.bound,'document_id':'foreign'},transfer_id=transfer,offset=0,data='YWJj')
        self.assertEqual(self.n.f.row('SELECT size FROM daily_video_results')['size'],0)

    def test_large_result_metadata_accepted_but_bad_counters_and_premature_end_rejected(self):
        transfer=self.begin(declared_size=30_000_017)['transfer_id']
        for offset in (True,1.0,-1,2**53):
            with self.assertRaisesRegex(BridgeError,'CHUNK_INVALID'):
                self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=offset,data='YWJj')
        self.assertEqual(self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=0,data='YWJj')['received_bytes'],3)
        with self.assertRaisesRegex(BridgeError,'INCOMPLETE'):
            self.n.call('video_end',**self.n.bound,transfer_id=transfer,size=30_000_017)

    def test_generated_transfer_can_outlive_task_deadline_but_not_ownership_or_connection(self):
        transfer=self.begin()['transfer_id']
        with self.n.f.store.transaction() as c:c.execute('UPDATE tasks SET lease_until=0')
        with self.assertRaisesRegex(BridgeError,'DOCUMENT_CHANGED'):
            self.n.call('video_chunk',**{**self.n.bound,'document_id':'foreign'},transfer_id=transfer,offset=0,data='YQ==')
        self.assertEqual(self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=0,data='YQ==')['received_bytes'],1)
        self.n.health(heartbeat=0)
        with self.assertRaisesRegex(BridgeError,'GATEWAY_STALE'):
            self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=1,data='YmM=')
        self.n.health()
        self.assertEqual(self.n.call('video_chunk',**self.n.bound,transfer_id=transfer,offset=1,data='YmM=')['received_bytes'],3)
        self.assertTrue(self.n.call('video_end',**self.n.bound,transfer_id=transfer,size=3)['complete'])
