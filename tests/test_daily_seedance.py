"""Synthetic ordinary-entry coverage; no browser or external generation."""
import json
from pathlib import Path
import time
import unittest

import test_daily_native as fixtures
from bridge.daily_catalog import DailyCatalog
from bridge.daily_model_support import CAPABILITY as MODELS, PREVIOUS_CAPABILITY
from bridge.daily_native import DailyNativeHost
from bridge.daily_video_results import (CAPABILITY, REFERENCE_CAPABILITY, LINK_CAPABILITY,
    migrate_video_results, require_video_inputs)
from bridge.domain import BridgeError


def seedance_entry(profile='seedance-25-el-video-v1'):
    models=json.loads((Path(__file__).resolve().parents[1]/'config/models.example.json').read_text(encoding='utf-8'))
    model=dict(next(m for m in models if m['id']=='Seedance-2.5-EL'),enabled=True)
    if profile=='seedance-25-el-video-v1':
        # Preserve the historical five-field contract independently of which
        # profile the current new-topic example advertises.
        model['profile']=profile
        model['parameters']={key:value for key,value in model['parameters'].items()
                             if key in ('task','resolution','aspect_ratio','duration','generate_audio')}
        model['parameters']['aspect_ratio']['options'].remove('auto')
    return model


class SeedanceTests(unittest.TestCase):
    def setUp(self):
        self.n=fixtures.DailyNativeTests();self.n.setUp();self.addCleanup(self.n.doCleanups)
        self.n.host.close();migrate_video_results(self.n.root)
        self.n.host=DailyNativeHost(self.n.root,'chrome-extension://'+'a'*32+'/')
        self.addCleanup(self.n.host.close);self.n.session=None
        self.n.health(models_capability=MODELS,video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.n.call('hello',models_capability=MODELS,video_capability=CAPABILITY,
                    reference_capability=REFERENCE_CAPABILITY,link_capability=LINK_CAPABILITY)
        self.n.f.service.catalog=DailyCatalog([seedance_entry()])

    def test_card_freezes_raw_model_identity_duration_and_audio(self):
        f=self.n.f;sid=f.message('synthetic video')['session_id'];f.deliver()
        result=f.service.accept_card(f.callback(sid,'status'))
        elements=result['card']['data']['elements']
        selector=next(a for e in elements if e['tag']=='action' for a in e['actions'] if a['tag']=='select_static')
        self.assertEqual(selector['options'][0],{'text':{'tag':'plain_text','content':'Seedance-2.5-EL（非官方视频模型）'},'value':'Seedance-2.5-EL'})
        values={'task':'Auto','resolution':'1080p','aspect_ratio':'21:9','duration':'30','generate_audio':True}
        callback=f.callback(sid,form={k:json.dumps(v) for k,v in values.items()})
        self.assertEqual(f.service.accept_card(callback)['toast']['type'],'success');f.deliver()
        snapshot=json.loads(f.row('SELECT snapshot FROM tasks')['snapshot'])
        self.assertEqual(snapshot['parameters'],values)
        self.assertEqual(snapshot['model']['url'],'https://poe.com/Seedance-2.5-EL')
        self.assertEqual(snapshot['model']['profile'],'seedance-25-el-video-v1')
        again=f.service.accept_card(f.callback(sid))
        self.assertIn('FROZEN',again['toast']['content'])
        self.assertEqual(json.loads(f.row('SELECT snapshot FROM tasks')['snapshot']),snapshot)

    def test_modes_validate_file_count_without_type_or_size_downgrade(self):
        model=seedance_entry();values=DailyCatalog([model]).defaults(model['id'])
        files=[{'name':'reference.bin','mime':'application/custom','actual_size':30000000}]*5
        for mode,count in [('Auto',0),('Auto',5),('Text-to-Video',0),('First Frame',1),('First + Last Frame',2),('Multimodal Reference',5)]:
            require_video_inputs(model,{**values,'task':mode},files[:count])
        for mode,count in [('Text-to-Video',1),('First Frame',0),('First Frame',2),('First + Last Frame',1),('Multimodal Reference',0)]:
            with self.assertRaises(BridgeError):require_video_inputs(model,{**values,'task':mode},files[:count])
        for profile in ('candidate','omni-12-video-v1'):
            with self.assertRaisesRegex(BridgeError,'PROFILE_UNSUPPORTED'):
                require_video_inputs({**model,'profile':profile},values,[])

    def test_invalid_mode_count_preserves_draft_configuration_and_question(self):
        f=self.n.f;sid=f.message('keep this question')['session_id'];f.deliver()
        values={**f.service.catalog.defaults('Seedance-2.5-EL'),'task':'First + Last Frame','duration':'7'}
        callback=f.callback(sid,form={k:json.dumps(v) for k,v in values.items()})
        result=f.service.accept_card(callback)
        self.assertEqual(result['toast']['type'],'error')
        self.assertEqual(f.row('SELECT state FROM daily_sessions')['state'],'DRAFT')
        self.assertEqual(json.loads(f.row('SELECT parameters FROM daily_sessions')['parameters']),values)
        self.assertEqual(f.row('SELECT question FROM daily_batches')['question'],'keep this question')
        self.assertEqual(f.row('SELECT COUNT(*) n FROM tasks')['n'],0)

    def test_old_worker_cannot_claim_seedance_and_new_worker_can(self):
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

    def test_video_link_is_unique_and_bound_to_original_requester_topic(self):
        n=self.n;topic=n.claim();permit=n.submitted()
        transfer=n.call('video_begin',**n.bound,permit=permit,question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        result=n.call('video_link',**n.bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/seedance-synthetic',checked_at_ms=int(time.time()*1000))
        self.assertEqual(result['result_type'],'video_link')
        with self.assertRaises(BridgeError):n.call('video_chunk',**n.bound,transfer_id=transfer,offset=0,data='YWJj')
        n.call('cleaned',**n.bound,tab_closed=False);n.f.deliver()
        row=n.f.row("SELECT d.session_id,d.thread_id,o.state FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.purpose='video_link'")
        self.assertEqual(row,{'session_id':topic['id'],'thread_id':topic['thread_id'],'state':'SENT'})
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='video_link'")['n'],1)
        self.assertEqual(n.f.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
