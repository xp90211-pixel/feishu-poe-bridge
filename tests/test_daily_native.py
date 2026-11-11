from contextlib import closing
import io
import json
from pathlib import Path
import tempfile
import time
import unittest
from unittest.mock import patch

import test_daily_service as fixtures
from bridge.attachment_stream import AttachmentSpool
from bridge.daily_execution import DailyExecution
from bridge.daily_files import binding_for
from bridge.daily_native import DailyNativeHost
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore, encoded, migrate
from bridge.daily_status import request_stop
from bridge.domain import BridgeError
from bridge.store import Store


class DailyNativeTests(unittest.TestCase):
    def test_transfer_offer_preserves_legacy_until_immediate_authenticated_negotiation(self):
        self.assertEqual(self.host.chunk_bytes,16384)
        self.assertEqual(self.call('transfer_configure',chunk_bytes=65536)['chunk_bytes'],65536)
        with self.assertRaisesRegex(BridgeError,'NEGOTIATION_INVALID'):
            self.call('transfer_configure',chunk_bytes=65536)
        self.host.close()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.assertEqual(self.call('hello')['transfer_capability'],'daily-transfer-64k-v1')
        self.assertEqual(self.host.chunk_bytes,16384)
        self.call('ping')
        with self.assertRaisesRegex(BridgeError,'NEGOTIATION_INVALID'):
            self.call('transfer_configure',chunk_bytes=65536)

    def test_transfer_negotiation_rejects_invalid_sizes_or_foreign_session_without_change(self):
        for size in (True,16384,65537,131072,'65536'):
            with self.assertRaisesRegex(BridgeError,'SIZE_UNSUPPORTED'):
                self.call('transfer_configure',chunk_bytes=size)
        with self.assertRaisesRegex(BridgeError,'NEGOTIATION_INVALID'):
            self.host.respond({'v':15,'seq':2,'session':'foreign','action':'transfer_configure','chunk_bytes':65536})
        self.assertEqual(self.host.chunk_bytes,16384)

    def setUp(self):
        self.f=fixtures.DailyServiceTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root=Path(self.f.tmp.name)
        self.f.path=self.root/'.local/state.sqlite3'
        Store(self.f.path);migrate(self.f.path)
        self.f.store=DailyStore(self.f.path)
        self.f.service=DailyService(self.f.store,self.f.catalog,app_id='app',tenant_key='tenant')
        (self.root/'.local/daily-service.json').write_text(json.dumps(
            {'app_id':'app','tenant_key':'tenant','extension_id':'a'*32,'enabled':True}))
        self.health()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close)
        self.session=None
        self.call('hello')

    def health(self,**updates):
        value={'mode':'daily','state':'RUNNING','run_id':'b'*32,'connected':True,'poe_send_enabled':True,
               'app_id':'app','tenant_key':'tenant','extension_id':'a'*32,'heartbeat':time.time(),**updates}
        with self.f.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",(json.dumps(value),))

    def call(self,action,**fields):
        result=self.host.respond({'v':15,'seq':self.host.seq+1,'session':self.session,'action':action,**fields})
        if action=='hello':self.session=result['session']
        return result

    def claim(self,user='alice'):
        topic=self.f.start(user)
        request=self.call('poll',tab_id=17)['job']
        self.job=request
        self.bound={'task_id':request['task_id'],'tab_id':17,'document_id':'actual-Chrome-document-1'}
        self.call('bind',**self.bound,url=request['target_url'])
        return topic

    def prepared(self):
        self.call('prepared',**self.bound,parameters=self.job['parameters'])

    def reconnect_prebind(self):
        self.host.close()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        return self.call('hello',prebind_capability='daily-prebind-cleanup-v1')

    def release_prebind(self, job, **changes):
        fields={'task_id':job['task_id'],'tab_id':17,'document_id':'verified-empty-document',
                'url':job['target_url'],'proof':{'code':'DAILY_PREBIND_EMPTY_VERIFIED','empty':True,'read_only':True}}
        return self.call('prebind_release',**{**fields,**changes})

    def test_prebind_failure_releases_only_verified_empty_page_and_allows_another_topic(self):
        self.assertTrue(self.reconnect_prebind()['prebind_recovery_available'])
        self.f.start();job=self.call('poll',tab_id=17)['job']
        failed=self.call('fail',task_id=job['task_id'],code='DAILY_PAGE_JOB_INVALID')
        self.assertTrue(failed['prebind_recovery'])
        self.assertTrue(self.release_prebind(job)['released'])
        self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],1)
        self.assertEqual(self.f.row('SELECT state FROM tasks WHERE id=?',(job['task_id'],))['state'],'FAILED')
        self.assertEqual(self.f.row('SELECT error_code FROM daily_jobs WHERE task_id=?',(job['task_id'],))['error_code'],'DAILY_PAGE_JOB_INVALID')
        self.f.start('bob')
        second=self.call('poll',tab_id=17)['job']
        self.assertNotEqual(second['task_id'],job['task_id'])

    def test_recovered_unbound_claim_is_failed_once_never_requeued_for_automatic_submission(self):
        self.reconnect_prebind();self.f.start();job=self.call('poll',tab_id=17)['job']
        # Model a process exit before close() can write its failure result.
        self.host.job=None
        hello=self.reconnect_prebind()
        self.assertTrue(hello['dirty']['prebind_recovery'])
        self.assertEqual(hello['dirty']['task_state'],'QUEUED')
        self.assertTrue(self.release_prebind(job,url='https://poe.com/')['released'])
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'FAILED')
        self.assertEqual(self.f.row('SELECT error_code FROM daily_jobs')['error_code'],'DAILY_PREBIND_INTERRUPTED')
        self.assertIsNone(self.call('poll',tab_id=17)['job'])
        self.assertIsNone(self.reconnect_prebind()['dirty'])
        self.assertIsNone(self.call('poll',tab_id=17)['job'])
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'],1)

    def test_bind_committed_ack_lost_and_intent_can_never_use_prebind_release(self):
        for submitted in (False,True):
            with self.subTest(submitted=submitted):
                self.reconnect_prebind();self.claim('alice' if not submitted else 'bob')
                if submitted:
                    self.prepared();self.call('intent',**self.bound)
                result=self.call('fail',task_id=self.job['task_id'],code='DAILY_NATIVE_INTERRUPTED')
                self.assertFalse(result['prebind_recovery'])
                with self.assertRaisesRegex(BridgeError,'DAILY_PREBIND_STATE_CHANGED'):
                    self.release_prebind(self.job)
                self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],0)
                if not submitted:
                    self.call('cleaned',**self.bound,tab_closed=False)

    def test_prebind_rejects_wrong_tab_url_proof_and_ordinary_cleanup_without_mutation(self):
        self.reconnect_prebind();self.f.start();job=self.call('poll',tab_id=17)['job']
        self.call('fail',task_id=job['task_id'],code='DAILY_TARGET_NOT_READY')
        for changes,code in (({'tab_id':18},'DAILY_PREBIND_TAB_CHANGED'),
                             ({'url':'https://poe.com/Grok-4.7'},'DAILY_PREBIND_URL_CHANGED'),
                             ({'proof':{'code':'DAILY_PREBIND_EMPTY_VERIFIED','empty':1,'read_only':True}},'DAILY_PREBIND_PROOF_INVALID'),
                             ({'document_id':''},'DAILY_PREBIND_PROOF_INVALID')):
            with self.assertRaisesRegex(BridgeError,code):self.release_prebind(job,**changes)
        with self.assertRaisesRegex(BridgeError,'DAILY_PREBIND_RECOVERY_REQUIRED'):
            self.call('cleaned',task_id=job['task_id'],tab_id=17,document_id=None,tab_closed=True)
        self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],0)
        self.assertIsNone(self.f.row("SELECT value FROM runtime_health WHERE key LIKE 'daily_prebind_release:%'"))

    def test_prebind_release_commit_with_lost_ack_is_not_repeated_on_new_native(self):
        self.reconnect_prebind();self.f.start();job=self.call('poll',tab_id=17)['job']
        self.call('fail',task_id=job['task_id'],code='DAILY_CLIENT_FAILED')
        self.release_prebind(job)  # Commit succeeds; assume its reply was lost.
        hello=self.reconnect_prebind()
        self.assertIsNone(hello['dirty']);self.assertIsNone(self.call('poll',tab_id=17)['job'])
        with self.assertRaisesRegex(BridgeError,'DAILY_PREBIND_STATE_CHANGED'):self.release_prebind(job)
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'],1)

    def test_old_native_capability_cannot_release_an_unbound_page(self):
        self.f.start();job=self.call('poll',tab_id=17)['job']
        self.call('fail',task_id=job['task_id'],code='DAILY_CLIENT_FAILED')
        with self.assertRaisesRegex(BridgeError,'DAILY_PREBIND_CAPABILITY_UNSUPPORTED'):self.release_prebind(job)
        self.assertNotIn('prebind_recovery',self.host.dirty())

    def submitted(self,url='https://poe.com/chat/Abcdef1234'):
        self.prepared()
        permit=self.call('intent',**self.bound)['permit']
        self.call('submitted',**self.bound,permit=permit,chat_url=url,question_id='message-101')
        return permit

    def test_manual_stop_preference_survives_close_and_only_new_hello_resumes(self):
        def preference():
            return json.loads(self.f.row("SELECT value FROM runtime_health WHERE key='daily_browser_preference'")['value'])
        self.assertTrue(preference()['enabled'])
        self.call('stop');self.host.close()
        self.assertFalse(preference()['enabled'])
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.call('hello')
        self.assertTrue(preference()['enabled'])
        self.host.close()
        self.assertTrue(preference()['enabled'])

    def test_intent_precedes_browser_click_and_disconnect_never_requeues(self):
        topic=self.claim()
        self.prepared()
        self.assertIsNotNone(self.call('intent',**self.bound)['permit'])
        self.assertEqual(self.f.row('SELECT phase FROM daily_jobs')['phase'],'INTENT')
        self.host.close()
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')
        self.assertEqual(self.f.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],0)
        self.assertEqual(self.host.dirty()['task_state'],'NEEDS_REVIEW')

    def test_verified_model_parameters_roundtrip_and_mismatch_blocks_intent(self):
        self.f.use_current_catalog()
        from bridge.daily_model_support import CAPABILITY
        self.host.close(); self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close); self.session=None; self.call('hello',models_capability=CAPABILITY)
        for mid, key in [('Claude-Opus-5.5','show_reasoning'), ('Gemini-4-Carbon','thinking_level'), ('Muse-Wonder-1.0','reasoning_effort')]:
            sid=self.f.message('synthetic parameter check')['session_id']; self.f.deliver()
            self.f.select_model(sid,mid)
            self.assertEqual(self.f.service.accept_card(self.f.callback(sid))['toast']['type'],'success')
            self.f.deliver()
            job=self.call('poll',tab_id=17)['job']
            self.assertEqual(job['model']['id'],mid)
            self.assertIn(key,job['parameters'])
            bound={'task_id':job['task_id'],'tab_id':17,'document_id':'verified-model-document'}
            self.call('bind',**bound,url=job['target_url'])
            wrong={**job['parameters'],key:True if key=='show_reasoning' else 'high'}
            with self.assertRaisesRegex(BridgeError,'DAILY_PARAMETERS_MISMATCH'):
                self.call('prepared',**bound,parameters=wrong)
            self.assertEqual(self.f.row('SELECT phase FROM daily_jobs WHERE task_id=?',(job['task_id'],))['phase'],'PREPARING')
            with self.assertRaisesRegex(BridgeError,'DAILY_EXECUTION_STATE_CHANGED'):
                self.call('intent',**bound)
            self.call('prepared',**bound,parameters=job['parameters'])
            self.assertEqual(json.loads(self.f.row('SELECT parameters_readback FROM daily_jobs WHERE task_id=?',(job['task_id'],))['parameters_readback']),job['parameters'])
            self.call('fail',task_id=job['task_id'],code='SYNTHETIC_CHECK_END')
            self.call('cleaned',**bound,tab_closed=False)

    def test_new_model_queue_waits_for_actual_new_native_capability(self):
        from bridge.daily_model_support import CAPABILITY
        self.f.use_current_catalog()
        sid=self.f.message('new-model synthetic probe')['session_id'];self.f.deliver()
        self.f.select_model(sid,'Grok-4.7')
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid))['toast']['type'],'success')
        self.f.deliver()
        self.assertIsNone(self.call('poll',tab_id=17)['job'])
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'QUEUED')
        self.host.close()
        self.assertFalse(self.host.image_results.enabled)
        self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.assertEqual(self.call('hello',models_capability=CAPABILITY)['models_capability'],CAPABILITY)
        job=self.call('poll',tab_id=17)['job']
        self.assertEqual(job['model']['id'],'Grok-4.7')

    def test_text_models_execute_without_image_migration_but_require_live_handshake(self):
        from bridge.daily_model_support import CAPABILITY,require_ready
        self.f.use_current_catalog();self.host.close();self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None;self.call('hello',models_capability=CAPABILITY)
        self.assertFalse(self.host.image_results.enabled)
        for i,mid in enumerate(('Grok-4.7','GPT-6-Astra','Claude-Opus-5.5',
                               'Gemini-4-Carbon','Muse-Wonder-1.0')):
            user='user-'+str(i);sid=self.f.message('only synthetic text',user=user)['session_id'];self.f.deliver()
            callback=self.f.callback(sid,'model',operator=user);callback['event']['action']['option']=mid
            self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'success')
            self.assertEqual(self.f.service.accept_card(self.f.callback(sid,operator=user))['toast']['type'],'success')
            self.f.deliver();self.job=self.call('poll',tab_id=17)['job']
            self.assertEqual(self.job['model']['id'],mid)
            self.bound={'task_id':self.job['task_id'],'tab_id':17,'document_id':'text-document-'+str(i)}
            self.call('bind',**self.bound,url=self.job['target_url']);self.prepared()
            self.health(models_capability=None)
            with self.assertRaisesRegex(BridgeError,'MODEL_CAPABILITY_NOT_READY'):self.call('intent',**self.bound)
            self.health(models_capability=CAPABILITY)
            permit=self.call('intent',**self.bound)['permit']
            self.call('submitted',**self.bound,permit=permit,chat_url='https://poe.com/chat/Abcdef123'+str(i),question_id='message-101')
            self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='synthetic result')
            self.call('cleaned',**self.bound,tab_closed=False);self.f.deliver()
        with self.f.store.connect() as c:
            native=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_native'").fetchone()[0])
            self.assertEqual(native['models_capability'],CAPABILITY)
            with self.assertRaisesRegex(BridgeError,'IMAGE_MIGRATION_REQUIRED'):
                require_ready(c,{'id':'GPT-Image-2.5-Sunburst','profile':'sunburst-image-v1'},live=True)
        self.assertIsNone(self.f.row("SELECT 1 FROM meta WHERE key LIKE 'daily_image%_schema'"))

    def test_previous_worker_can_connect_for_maintenance_but_cannot_claim_new_models(self):
        from bridge.daily_model_support import CAPABILITY,PREVIOUS_CAPABILITY,require_ready
        self.f.use_current_catalog();self.host.close();self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.assertIsNone(self.call('hello',models_capability=PREVIOUS_CAPABILITY)['models_capability'])
        for i,mid in enumerate(('Gemini-4-Carbon','Muse-Wonder-1.0','Claude-Opus-5.5')):
            user='new-'+str(i);sid=self.f.message('new model waiting for worker',user=user)['session_id'];self.f.deliver()
            choose=self.f.callback(sid,'model',operator=user);choose['event']['action']['option']=mid
            self.assertEqual(self.f.service.accept_card(choose)['toast']['type'],'success')
            self.assertEqual(self.f.service.accept_card(self.f.callback(sid,operator=user))['toast']['type'],'success');self.f.deliver()
            self.assertIsNone(self.call('poll',tab_id=17)['job'])
            with self.f.store.connect() as c,self.assertRaisesRegex(BridgeError,'MODEL_CAPABILITY_NOT_READY'):
                require_ready(c,self.f.catalog.get(mid),live=True)
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM tasks WHERE state='QUEUED'")['n'],3)
        self.f.start('nano-user')
        self.assertEqual(self.call('poll',tab_id=17)['job']['model']['id'],'GPT-5.4-Nano')

    def test_unmigrated_legacy_image_queue_cannot_block_new_text_model(self):
        from bridge.daily_model_support import CAPABILITY
        self.f.use_current_catalog()
        sid=self.f.message('legacy synthetic image')['session_id'];self.f.deliver();self.f.select_model(sid,'Grok-4.7')
        self.f.service.accept_card(self.f.callback(sid));self.f.deliver()
        old=self.f.row('SELECT id,snapshot FROM tasks');snap=json.loads(old['snapshot'])
        snap['model'].update(id='GPT-Image-2.5-Sunburst',profile='sunburst-image-v1')
        # A retained old queued snapshot is not new intake authorization.
        with self.f.store.transaction() as c:c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snap),old['id']))
        from bridge.daily_browser_wake import DailyBrowserWake
        from bridge.daily_config import DailyConfig
        wake=DailyBrowserWake(self.f.store,self.f.catalog,DailyConfig('app','tenant','a'*32))
        with self.f.store.connect() as c:self.assertFalse(wake.demand(c))
        self.f.message('/new',thread_id='omt_'+sid);self.f.deliver()
        second=self.f.message('new text model')['session_id'];self.f.deliver();self.f.select_model(second,'GPT-6-Astra')
        self.f.service.accept_card(self.f.callback(second));self.f.deliver()
        with self.f.store.connect() as c:self.assertTrue(wake.demand(c))
        self.host.close();self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None;self.call('hello',models_capability=CAPABILITY)
        job=self.call('poll',tab_id=17)['job']
        self.assertEqual(job['model']['id'],'GPT-6-Astra')
        self.assertEqual(self.f.store.task(old['id'])['state'],'QUEUED')

    def test_sunburst26_requires_new_worker_and_claims_its_frozen_complexity(self):
        from bridge.daily_catalog import DailyCatalog
        from bridge.daily_image_results import migrate_image_results
        from bridge.daily_model_support import CAPABILITY,PREVIOUS_CAPABILITY,IMAGE_MODEL
        self.host.close();migrate_image_results(self.root)
        entries=json.loads(Path('config/models.example.json').read_text())
        image=dict(next(m for m in entries if m['id']==IMAGE_MODEL),enabled=True)
        self.f.catalog=DailyCatalog([image]);self.f.service.catalog=self.f.catalog
        topic=self.f.start(text='one synthetic image')
        original=self.f.row('SELECT * FROM tasks')
        self.health(models_capability=CAPABILITY)
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.call('hello',models_capability=PREVIOUS_CAPABILITY)
        self.assertIsNone(self.call('poll',tab_id=17)['job'])
        self.assertEqual(self.f.row('SELECT * FROM tasks'),original)
        with self.f.store.connect() as c:
            self.assertIsNone(self.f.store.next_eligible(c,allow_images=False))
        self.host.close()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close);self.session=None
        self.call('hello',models_capability=CAPABILITY)
        job=self.call('poll',tab_id=17)['job']
        self.assertEqual(job['model']['id'],IMAGE_MODEL)
        self.assertEqual(job['parameters'],{'aspect_ratio':'1024x1024','quality':'low','complexity':'low'})
        self.assertEqual(job['session_id'],topic['id'])

    def test_dirty_reconnect_reports_exact_terminal_state_without_repeating_failure_receipt(self):
        self.claim()
        self.call('fail',task_id=self.job['task_id'],code='DAILY_READY_TIMEOUT')
        self.host.close()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close)
        self.session=None
        dirty=self.call('hello')['dirty']
        self.assertEqual(dirty['task_state'],'FAILED')
        self.assertFalse(dirty['requeued_before_intent'])
        self.assertEqual(dirty['task_id'],self.job['task_id'])
        self.assertEqual(dirty['document_id'],self.bound['document_id'])
        self.assertEqual(dirty['job'],self.job)
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'],1)
        self.call('cleaned',**self.bound,tab_closed=False)
        self.assertEqual(self.f.store.task(self.job['task_id'])['state'],'FAILED')

    def test_recovered_prepared_task_is_explicitly_unsubmitted_and_cleans_before_normal_claim(self):
        self.claim();self.prepared()
        # Simulate abrupt Native death, without its graceful fail() callback.
        with patch.object(self.host.execution,'fail'):
            self.host.close()
        self.host=DailyNativeHost(self.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.host.close)
        self.session=None
        dirty=self.call('hello')['dirty']
        self.assertEqual(dirty['task_state'],'QUEUED')
        self.assertTrue(dirty['requeued_before_intent'])
        self.assertEqual(dirty['document_id'],self.bound['document_id'])
        self.assertIsNone(self.f.row('SELECT submission_id FROM daily_jobs')['submission_id'])
        with self.assertRaisesRegex(BridgeError,'CLEANUP_REQUIRED'):
            self.call('poll',tab_id=17)
        self.call('cleaned',**self.bound,tab_closed=False)
        self.assertEqual(self.call('poll',tab_id=17)['job']['task_id'],self.job['task_id'])
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'],0)
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM outbox WHERE content LIKE '%网页执行端已接单%'")['n'],1)

    def test_claim_progress_updates_only_original_topic_before_answer(self):
        topic=self.claim()
        progress=self.f.row("SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.purpose "
                            "FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                            "WHERE o.content LIKE '%网页执行端已接单%'")
        self.assertIsNotNone(progress)
        self.assertEqual(progress['state'],'PENDING')
        self.assertEqual(progress['scope'],topic['scope'])
        self.assertEqual(progress['chat_id'],topic['chat_id'])
        self.assertEqual(progress['session_id'],topic['id'])
        self.assertEqual(progress['reply_to'],topic['root_id'])
        self.assertEqual(progress['thread_id'],topic['thread_id'])
        self.assertEqual(progress['reply_in_thread'],1)
        self.f.deliver()
        card=self.f.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC',(topic['id'],))
        update=self.f.row("SELECT o.content,d.reply_to FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                          "WHERE d.purpose=? ORDER BY o.rowid DESC LIMIT 1",('update_card:'+card['id'],))
        self.assertEqual(update['reply_to'],card['message_id'])
        self.assertIn('正在处理问题。',update['content'])
        self.assertNotIn('取消这条排队问题',update['content'])
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='answer'")['n'],0)
        self.assertIsNone(self.f.row('SELECT submission_id FROM daily_jobs')['submission_id'])

    def test_progress_delivery_unknown_does_not_reclaim_or_resend_answer(self):
        self.claim()
        progress=self.f.store.claim_delivery()
        self.assertIsNotNone(progress)
        self.assertIn('网页执行端已接单',progress['content'])
        self.f.store.delivery_failed(progress,'FEISHU_DELIVERY_UNCERTAIN')
        self.assertIsNone(self.f.store.claim())
        permit=self.submitted()
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='唯一答案')
        self.f.deliver()
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(progress['id'],))['state'],'UNKNOWN')
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='answer'")['n'],1)
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertIsNone(self.f.store.claim())

    def test_progress_persistence_failure_rolls_back_claim(self):
        self.f.start()
        with patch.object(self.f.store,'emit_daily',side_effect=RuntimeError('progress persistence failed')):
            with self.assertRaisesRegex(RuntimeError,'progress persistence failed'):
                self.f.store.claim()
        task=self.f.row('SELECT state,lease,lease_until FROM tasks')
        self.assertEqual(task,{'state':'QUEUED','lease':None,'lease_until':None})
        self.assertEqual(self.f.row('SELECT phase FROM daily_jobs')['phase'],'QUEUED')
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM outbox WHERE content LIKE '%网页执行端已接单%'")['n'],0)

    def test_idle_stop_preserves_queue_and_rejects_further_claims(self):
        self.f.start()
        self.assertEqual(request_stop(self.f.store)['code'],'DAILY_SERVICE_STOP_REQUESTED')
        with self.assertRaisesRegex(BridgeError,'DAILY_GATEWAY_STOP_REQUESTED'):
            self.call('poll',tab_id=17)
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'QUEUED')

    def test_stop_does_not_interrupt_an_active_question(self):
        self.claim()
        with self.assertRaisesRegex(BridgeError,'DAILY_SERVICE_BUSY'):request_stop(self.f.store)
        self.assertIsNone(self.f.row("SELECT value FROM runtime_health WHERE key='daily_stop'"))
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'RUNNING')

    def test_stop_between_health_and_claim_is_checked_under_claim_transaction(self):
        self.f.start()
        health=self.host.health
        def race(**kwargs):
            result=health(**kwargs);request_stop(self.f.store);return result
        with patch.object(self.host,'health',side_effect=race):
            with self.assertRaisesRegex(BridgeError,'DAILY_GATEWAY_STOP_REQUESTED'):
                self.call('poll',tab_id=17)
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'QUEUED')

    def test_answer_commits_once_and_dirty_page_blocks_next_user(self):
        self.claim()
        self.f.start('bob')
        permit=self.submitted()
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='正确答案')
        self.assertEqual(self.f.row('SELECT state FROM tasks WHERE id=?',(self.job['task_id'],))['state'],'SUCCEEDED')
        self.assertEqual(self.f.row("SELECT COUNT(*) AS n FROM daily_outbox WHERE purpose='answer'")['n'],1)
        with self.assertRaisesRegex(BridgeError,'CLEANUP_REQUIRED'):
            self.call('poll',tab_id=17)
        self.call('cleaned',**self.bound,tab_closed=False)
        self.assertIsNotNone(self.call('poll',tab_id=17)['job'])

    def test_answer_receipt_updates_original_card_and_removes_queue_controls(self):
        topic=self.claim()
        permit=self.submitted()
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='正确答案')
        self.f.deliver()
        card=self.f.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC',(topic['id'],))
        patch=self.f.row("SELECT o.content,d.reply_to FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                        "WHERE d.purpose=? ORDER BY o.rowid DESC LIMIT 1",('update_card:'+card['id'],))
        self.assertEqual(patch['reply_to'],card['message_id'])
        self.assertIn('上一题的全部回复已送达',patch['content'])
        self.assertNotIn('取消这条排队问题',patch['content'])
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='answer'")['n'],1)

    def test_unknown_notice_updates_paused_card_without_requeue(self):
        topic=self.claim();self.prepared();self.call('intent',**self.bound)
        self.call('fail',task_id=self.job['task_id'],code='DAILY_PAGE_QUESTION_CHANGED')
        self.f.deliver()
        card=self.f.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC',(topic['id'],))
        patch=self.f.row("SELECT o.content FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                        "WHERE d.purpose=? ORDER BY o.rowid DESC LIMIT 1",('update_card:'+card['id'],))
        self.assertIn('开始独立新话题',patch['content'])
        self.assertIn('DAILY_PAGE_QUESTION_CHANGED',patch['content'])
        self.assertNotIn('取消这条排队问题',patch['content'])
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')

    def test_reconnecting_sdk_allows_submitted_answer_but_blocks_new_intent(self):
        self.claim()
        self.prepared()
        self.health(connected=False,poe_send_enabled=False)
        self.assertIsNone(self.call('intent',**self.bound)['permit'])
        self.assertFalse(self.host.interrupted())
        self.health()
        permit=self.call('intent',**self.bound)['permit']
        self.call('submitted',**self.bound,permit=permit,chat_url='https://poe.com/chat/Abcdef1234',question_id='message-101')
        self.health(connected=False,poe_send_enabled=False)
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='已保存')
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')

    def test_wrong_readback_or_document_cannot_get_permit(self):
        self.claim()
        with self.assertRaisesRegex(BridgeError,'PARAMETERS_MISMATCH'):
            self.call('prepared',**self.bound,parameters={'verbosity':'high'})
        self.prepared()
        with self.assertRaisesRegex(BridgeError,'DOCUMENT_CHANGED'):
            self.call('intent',**{**self.bound,'document_id':'different-doc'})
        self.assertEqual(self.f.row('SELECT phase FROM daily_jobs')['phase'],'PREPARED')

    def test_two_topics_cannot_bind_one_poe_conversation(self):
        self.claim()
        other=self.f.start('bob')
        with self.f.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?',('https://poe.com/chat/Abcdef1234',other['id']))
        self.prepared()
        permit=self.call('intent',**self.bound)['permit']
        with self.assertRaisesRegex(BridgeError,'CONVERSATION_ALREADY_BOUND'):
            self.call('submitted',**self.bound,permit=permit,chat_url='https://poe.com/chat/Abcdef1234',question_id='message-101')

    def test_legacy_conversation_not_adopted(self):
        self.claim()
        with self.f.store.transaction() as c:
            c.execute('INSERT INTO poe_text_sessions(id,scope,chat_url,created) VALUES(?,?,?,?)',
                      ('old','oldscope','https://poe.com/chat/Abcdef1234',1))
        self.prepared()
        permit=self.call('intent',**self.bound)['permit']
        with self.assertRaisesRegex(BridgeError,'LEGACY_CONVERSATION'):
            self.call('submitted',**self.bound,permit=permit,chat_url='https://poe.com/chat/Abcdef1234',question_id='message-101')

    def test_file_stream_begin_end_then_prepare_and_cleanup(self):
        self.exercise_file_stream()

    def test_negotiated_file_stream_uses_64k_in_the_normal_native_path(self):
        self.call('transfer_configure',chunk_bytes=65536)
        self.exercise_file_stream(size=70000,chunk_bytes=65536)

    def exercise_file_stream(self, size=0, chunk_bytes=16384):
        first=self.f.message(message_type='file',content=json.dumps({'file_key':'file_a','file_name':'same.weird','file_size':size}))
        self.f.message('read the files')
        self.f.deliver()
        self.f.service.accept_card(self.f.callback(first['session_id']))
        self.f.deliver()
        topic=self.f.row('SELECT * FROM daily_sessions')
        batch=self.f.row('SELECT * FROM daily_batches')
        spool=AttachmentSpool(self.root/'.local/daily-files',binding_for(topic,batch))
        item=spool.receive(io.BytesIO(b'x'*size),name='same.weird',mime='application/x-unknown',declared_size=size)
        with self.f.store.transaction() as c:
            c.execute("UPDATE daily_files SET state='READY',local_ref=?,size=?,mime=?",(item.file_id,size,item.mime))
            c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?',(encoded(spool.reference()),batch['id']))
            self.f.store.queue(c,topic,dict(c.execute('SELECT * FROM daily_batches').fetchone()))
        job=self.call('poll',tab_id=17)['job']
        self.assertEqual(job['files'][0]['actual_size'],size)
        bound={'task_id':job['task_id'],'document_id':'real-doc-id','tab_id':17}
        reply=self.call('bind',**bound,url=job['target_url'])
        self.assertEqual(reply['binding']['task_id'],job['task_id'])
        with self.assertRaisesRegex(BridgeError,'TRANSFER_INCOMPLETE'):
            self.call('prepared',**bound,parameters=job['parameters'])
        kinds=[];received=0;largest=0
        while True:
            frame=self.call('frame',task_id=job['task_id'])['frame']
            kinds.append(frame['kind'])
            if frame['kind']=='begin':self.assertEqual(frame['chunk_bytes'],chunk_bytes)
            if frame['kind']=='chunk':received+=frame['size'];largest=max(largest,frame['size'])
            if frame['kind']=='end':break
        self.assertEqual(kinds,['begin']+['chunk']*((size+chunk_bytes-1)//chunk_bytes)+['file_end','end'])
        self.assertEqual(received,size)
        self.assertEqual(largest,min(size,chunk_bytes))
        self.call('prepared',**bound,parameters=job['parameters'])
        self.call('fail',task_id=job['task_id'],code='POE_UPLOAD_REJECTED')
        self.call('cleaned',**bound,tab_closed=False)
        self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],1)

    def test_unknown_delivery_does_not_rerun_poe(self):
        self.claim()
        self.f.deliver()
        permit=self.submitted()
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='answer')
        item=self.f.store.claim_delivery()
        self.assertEqual(item['purpose'],'answer')
        self.f.store.delivery_failed(item,'FEISHU_DELIVERY_UNCERTAIN')
        self.assertEqual(self.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(item['id'],))['state'],'UNKNOWN')

    def test_long_unicode_answer_keeps_part_order_without_cut_characters(self):
        self.claim()
        permit=self.submitted()
        answer='甲乙🌱'*7000
        with patch('bridge.daily_store.time.time',return_value=100):
            self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer=answer)
        with closing(self.f.store.connect()) as c:
            rows=c.execute("SELECT o.content FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE d.purpose='answer' ORDER BY o.rowid").fetchall()
        pieces=[json.loads(row[0])['text'].split('\n',1)[1] for row in rows]
        self.assertEqual(''.join(pieces),answer)
        self.assertTrue(all(len(x.encode())<=12000 for x in pieces))

    def test_cleanup_failure_keeps_answer_success_and_records_original_error(self):
        self.claim();permit=self.submitted()
        self.call('complete',**self.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='answer')
        self.call('fail',task_id=self.job['task_id'],code='DAILY_CLEANUP_TIMEOUT')
        self.assertEqual(self.f.store.task(self.job['task_id'])['state'],'SUCCEEDED')
        self.assertEqual(self.f.row('SELECT phase,error_code FROM daily_jobs'),{'phase':'DONE','error_code':'DAILY_CLEANUP_TIMEOUT'})
        self.assertEqual(self.host.dirty()['task_state'],'SUCCEEDED')
        self.assertEqual(self.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='answer'")['n'],1)
        self.assertEqual(self.f.row('SELECT clean FROM daily_executor')['clean'],0)

    def test_stale_health_stops_native_without_claim(self):
        self.health(heartbeat=time.time()-20)
        self.assertTrue(self.host.interrupted())
        with self.assertRaisesRegex(BridgeError,'GATEWAY_STALE'):self.call('poll',tab_id=17)

    def test_origin_and_frame_sequence_cannot_be_substituted(self):
        with self.assertRaisesRegex(BridgeError,'ORIGIN_REJECTED'):
            DailyNativeHost(self.root,'chrome-extension://'+'c'*32+'/')
        with self.assertRaisesRegex(BridgeError,'FRAME_INVALID'):
            self.host.respond({'v':15,'action':'ping','session':self.session,'seq':self.host.seq})

    def test_live_status_requires_fresh_native_from_current_gateway(self):
        from bridge.daily_status import availability
        def read(now=None):
            with closing(self.f.store.connect()) as c:return availability(c,now=now)
        self.assertEqual(read()['extension_state'],'CONNECTED')
        self.assertEqual(read()['poe_page_state'],'CHECKED_PER_TASK_ONLY')
        self.assertFalse(read(time.time()+9)['feishu_connected'])
        self.health(run_id='c'*32)
        self.assertEqual(read()['extension_state'],'OFFLINE_OR_UNKNOWN')
        self.health()
        self.host.close()
        self.assertEqual(read()['extension_state'],'OFFLINE_OR_UNKNOWN')

    def test_native_health_is_throttled_but_close_is_immediate(self):
        first=self.f.row("SELECT value FROM runtime_health WHERE key='daily_native'")['value']
        self.call('ping')
        self.assertEqual(first,self.f.row("SELECT value FROM runtime_health WHERE key='daily_native'")['value'])
        self.host.close()
        final=json.loads(self.f.row("SELECT value FROM runtime_health WHERE key='daily_native'")['value'])
        self.assertEqual(final['state'],'CLOSED')
        self.assertNotIn('question',final)
