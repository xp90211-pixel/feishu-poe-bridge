"""Synthetic ordinary-entry coverage; no browser or external generation."""
import json
import time
import unittest
from unittest.mock import patch

import test_daily_native as fixtures
from test_daily_catalog import omni_entry
import test_daily_video_native as video_fixtures
from bridge.daily_catalog import DailyCatalog
from bridge.daily_model_support import CAPABILITY as MODELS, PREVIOUS_CAPABILITY
from bridge.daily_native import DailyNativeHost
from bridge.daily_video_results import (CAPABILITY, REFERENCE_CAPABILITY, LINK_CAPABILITY,
    migrate_video_results, require_video_inputs)
from bridge.domain import BridgeError


class Omni12Tests(unittest.TestCase):
    def setUp(self):
        self.n=fixtures.DailyNativeTests();self.n.setUp();self.addCleanup(self.n.doCleanups)
        self.n.host.close();migrate_video_results(self.n.root)
        self.n.host=DailyNativeHost(self.n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.n.host.close);self.n.session=None
        self.n.health(models_capability=MODELS,video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.n.call('hello',models_capability=MODELS,video_capability=CAPABILITY,
                    reference_capability=REFERENCE_CAPABILITY,link_capability=LINK_CAPABILITY)
        self.n.f.service.catalog=DailyCatalog([omni_entry(version='1.2')])

    def test_menu_labels_do_not_change_model_ids_or_frozen_configuration(self):
        f=self.n.f;f.use_current_catalog()
        f.service.catalog=DailyCatalog([dict(m,enabled=True) if m['id'] in
            ('Gemini-Omni-1.2-Flash','GPT-Image-2.6-Sunburst') else m for m in f.catalog.entries.values()])
        sid=f.message('video prompt')['session_id'];f.deliver()
        reply=f.select_model(sid,'Gemini-Omni-1.2-Flash')
        selector=next(a for e in reply['card']['data']['elements'] if e['tag']=='action'
                      for a in e['actions'] if a['tag']=='select_static')
        labels={o['value']:o['text']['content'] for o in selector['options']}
        self.assertEqual(labels['Gemini-Omni-1.2-Flash'],'Gemini-Omni-1.2-Flash（视频模型）')
        self.assertEqual(labels['GPT-Image-2.6-Sunburst'],'GPT-Image-2.6-Sunburst（图片模型）')
        self.assertNotIn('Gemini-Omni-1.1-Flash',labels);self.assertNotIn('Claude-Sonnet-5.5',labels)
        self.assertEqual(f.service.accept_card(f.callback(sid))['toast']['type'],'success');f.deliver()
        snapshot=json.loads(f.row('SELECT snapshot FROM tasks')['snapshot'])
        self.assertEqual(snapshot['model']['id'],'Gemini-Omni-1.2-Flash')
        self.assertEqual(snapshot['model']['url'],'https://poe.com/Gemini-Omni-1.2-Flash')
        self.assertEqual(snapshot['parameters'],{'task':'Auto','resolution':'360p','aspect_ratio':'16:9'})

    def test_retired_frozen_topics_keep_queue_parameters_and_poe_binding(self):
        f=self.n.f;f.use_current_catalog();entries=f.catalog.entries
        for i,mid in enumerate(('Gemini-Omni-1.1-Flash','Claude-Sonnet-5.5')):
            f.service.catalog=DailyCatalog([dict(entries[mid],enabled=True)])
            topic=f.start('historical-'+str(i));original=f.row('SELECT * FROM tasks ORDER BY rowid DESC LIMIT 1')
            url='https://poe.com/chat/Historical'+str(i)
            with f.store.transaction() as c:c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?',(url,topic['id']))
            f.use_current_catalog()
            f.message('continue original context',user='historical-'+str(i),thread_id=topic['thread_id'])
            self.assertEqual(f.row('SELECT * FROM tasks WHERE id=?',(original['id'],)),original)
            previous=json.loads(original['snapshot']);followup=json.loads(f.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot'])
            self.assertEqual(followup['model'],previous['model']);self.assertEqual(followup['parameters'],previous['parameters'])
            self.assertEqual(f.row('SELECT poe_url FROM daily_sessions WHERE id=?',(topic['id'],))['poe_url'],url)

    def test_previous_worker_cannot_claim_12_and_video_gates_cannot_be_skipped(self):
        n=self.n;topic=n.f.start()
        n.host.close();n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(n.host.close);n.session=None
        n.call('hello',models_capability=PREVIOUS_CAPABILITY,video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.assertIsNone(n.call('poll',tab_id=17)['job'])
        with n.f.store.connect() as c:
            for kwargs in ({'allow_video':False},{'allow_video_references':False},{'allow_new_models':False}):
                self.assertIsNone(n.f.store.next_eligible(c,**kwargs))
        n.host.close();n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(n.host.close);n.session=None
        n.call('hello',models_capability=MODELS,video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.assertEqual(n.call('poll',tab_id=17)['job']['session_id'],topic['id'])

    def test_new_model_generates_one_typed_link_to_the_original_topic(self):
        n=self.n;topic=n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        result=n.call('video_link',**n.bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/synthetic-result',checked_at_ms=int(time.time()*1000))
        self.assertEqual(result['result_type'],'video_link')
        with self.assertRaises(BridgeError):n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        n.call('cleaned',**n.bound,tab_closed=False);n.f.deliver()
        row=n.f.row("SELECT d.session_id,d.thread_id,o.state FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.purpose='video_link'")
        self.assertEqual(row,{'session_id':topic['id'],'thread_id':topic['thread_id'],'state':'SENT'})
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='video_link'")['n'],1)
        self.assertEqual(n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')

    def test_five_reference_files_are_confirmed_before_new_model_submission(self):
        n=self.n;helper=video_fixtures.OrdinaryVideoNativeTests();helper.n=n
        with patch('test_daily_video_native.omni_entry',side_effect=lambda reference:omni_entry(reference=reference,version='1.2')):
            topic,tid=helper.queue_references(reference=True,count=5)
        job=n.call('poll',tab_id=17)['job'];bound={'task_id':tid,'tab_id':17,'document_id':'omni12-reference-doc'}
        self.assertEqual(job['model']['id'],'Gemini-Omni-1.2-Flash');self.assertEqual(len(job['files']),5)
        n.call('bind',**bound,url=job['target_url'])
        with self.assertRaisesRegex(BridgeError,'TRANSFER_INCOMPLETE'):n.call('prepared',**bound,parameters=job['parameters'])
        frames=[]
        while True:
            frame=n.call('frame',task_id=tid)['frame'];frames.append(frame)
            if frame['kind']=='end':break
        self.assertEqual(sum(f['kind']=='file_end' for f in frames),5)
        n.call('prepared',**bound,parameters=job['parameters']);permit=n.call('intent',**bound)['permit']
        n.call('submitted',**bound,permit=permit,chat_url='https://poe.com/chat/Omni12refs',question_id='message-101')
        transfer=n.call('video_begin',**bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=3)['transfer_id']
        n.call('video_chunk',**bound,transfer_id=transfer,offset=0,data='YWJj');n.call('video_end',**bound,transfer_id=transfer,size=3)
        n.call('cleaned',**bound,tab_closed=False)
        self.assertEqual(n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(n.f.row("SELECT thread_id FROM daily_outbox WHERE msg_type='file'")['thread_id'],topic['thread_id'])

    def test_recovery_keeps_new_model_target_and_forbids_regeneration(self):
        from bridge.daily_video_recovery import schedule_read, CAPABILITY as RECOVERY
        n=self.n;n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        n.call('fail',task_id=n.job['task_id'],code='DAILY_PAGE_USER_INTERVENTION')
        n.host.close();n.f.deliver();n.host.video_results.cleanup();schedule_read(n.f.store,n.job['task_id'],apply=True)
        n.host=DailyNativeHost(n.root,'chrome-extension://'+'a'*32+'/');n.session=None;self.addCleanup(n.host.close)
        saved=n.call('hello',models_capability=MODELS,video_capability=CAPABILITY,recovery_capability=RECOVERY)['dirty']
        self.assertEqual(saved['job']['model']['id'],'Gemini-Omni-1.2-Flash')
        self.assertEqual(saved['job']['target_url'],'https://poe.com/Gemini-Omni-1.2-Flash')
        n.call('video_recover',**n.bound,transfer_id=saved['recovery']['transfer_id'])
        with self.assertRaisesRegex(BridgeError,'RECOVERY_READ_ONLY'):n.call('intent',**n.bound)

    def test_model_profiles_cannot_be_swapped_or_downgraded(self):
        model=omni_entry(version='1.2');values=DailyCatalog([model]).defaults(model['id'])
        for profile in ('omni-video-v1','omni-video-v2','candidate'):
            with self.assertRaisesRegex(BridgeError,'PROFILE_UNSUPPORTED'):
                require_video_inputs({**model,'profile':profile},values,[])
        with self.assertRaisesRegex(BridgeError,'PROFILE_UNSUPPORTED'):
            require_video_inputs({**omni_entry(),'profile':'omni-12-video-v1'},values,[])
