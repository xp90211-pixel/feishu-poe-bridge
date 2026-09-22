"""Temporary synthetic v14 sessions; no browser, SDK or real budget claims."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, replace
import hashlib
import json
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_host import VideoHost
from bridge.poe_video_native import HEALTH_FORMAT, HEALTH_KEY, VideoNativeSession, serve_video
from bridge.poe_video_records import canonical
from bridge.poe_video_request import CAPABILITY, ENTRY_URL
from bridge.poe_video_service import GENERATION, MODE
from bridge import poe_video_wire as wire
import test_poe_video_service as service_fixture


class VideoNativeTests(unittest.TestCase):
    rows = service_fixture.VideoServiceTests.rows
    values = service_fixture.VideoServiceTests.values
    initialize = service_fixture.VideoServiceTests.initialize
    request_for = service_fixture.VideoServiceTests.request_for
    state = service_fixture.VideoServiceTests.state
    synthetic_cost = service_fixture.VideoServiceTests.synthetic_cost
    enqueue = service_fixture.VideoServiceTests.enqueue

    def setUp(self):
        service_fixture.VideoServiceTests.setUp(self)
        self.mono = 10
        self.target = wire.VideoNativeTarget(self.task_id, self.request['request_sha256'], self.grant_id,
            self.grant['case_id'], '4'*32, str(uuid.uuid4()), str(uuid.uuid4()), 'a'*32, 'b'*64, 17, 'synthetic-document')
        self.health = {**asdict(self.target), 'format': HEALTH_FORMAT, 'scope': self.owner.key(), 'mode': MODE,
            'capability': CAPABILITY, 'connected': True, 'state': 'RUNNING', 'updated_at_ms': 150000}
        self.update_health()
        self.session = self.new_session()
        with self.synthetic_cost(): self.enqueue()

    def new_session(self, target=None, **kwargs):
        target = target or self.target
        session = VideoNativeSession(self.store, self.owner, target, 'chrome-extension://' + target.extension_id + '/',
            clock=lambda: self.now, monotonic=lambda: self.mono, **kwargs)
        self.addCleanup(session.close)
        return session

    def test_hello_includes_the_exact_hashed_request_bytes_without_new_authority(self):
        with self.synthetic_cost():reply=self.session.respond(self.frame('hello'))
        result=reply['result']
        self.assertEqual(hashlib.sha256(result['request_json'].encode('utf-8')).hexdigest(),self.target.request_sha256)
        self.assertEqual(json.loads(result['request_json']),{'format':result['request']['format'],'payload':result['request']['payload']})
        self.assertFalse(reply['video_submission_allowed']);self.assertFalse(result['video_submission_allowed'])

    def update_health(self, **changes):
        self.health.update(updated_at_ms=int(self.now*1000), **changes)
        with self.store.transaction() as c:
            c.execute('INSERT OR REPLACE INTO runtime_health(key,value) VALUES(?,?)', (HEALTH_KEY, canonical(self.health)))

    def advance(self, wall, mono):
        # Fake time and its fresh synthetic heartbeat are one test operation.
        # The real watchdog must still reject a genuinely stale heartbeat.
        with self.session._mutex:
            self.now, self.mono = wall, mono
            self.update_health()

    def frame(self, action, payload=None, **changes):
        return {'v':14, 'mode':MODE, 'capability':CAPABILITY, 'action':action, 'nonce':str(uuid.uuid4()),
            'seq':self.session._seq, 'native_session':self.session.native_session, 'run_id':self.target.run_id,
            'command_id':self.target.command_id, 'browser_instance':self.target.browser_instance,
            'task_id':self.task_id, 'request_sha256':self.request['request_sha256'], 'payload':payload or {}, **changes}

    def observation(self, action):
        value = dict(tab_id=17, document_id='synthetic-document', blocked=False, observed_at_ms=int(self.now*1000))
        if action in ('prepare', 'submit_intent'):
            value.update(url=ENTRY_URL, generation=dict(GENERATION), attachment_count=0, message_count=0)
            value.update({'empty_draft':True} if action=='prepare' else {'question':self.message.text})
        else:
            value.update(location_url='https://poe.com/chat/SyntheticOmni01', location_source='browser_location',
                         poe_user_message_id='message-501', question=self.message.text)
            if action=='observe': value.update(video_count=0, completion_marker_visible=False)
        return value

    def send(self, action, **changes):
        payload = {} if action in ('hello','stop') else {'observation':self.observation(action)}
        if action=='submitted': payload['permit']=self.permit
        payload.update(changes)
        result = self.session.respond(self.frame(action, payload))
        if action=='submit_intent': self.permit=result['result']['permit']
        return result

    def to_stage(self, stage):
        with self.synthetic_cost():
            for index, action in enumerate(('hello','prepare','submit_intent','submitted')):
                self.advance(150+index,10+index)
                result=self.send(action)
                if stage==action:return result

    def free_executor(self):
        with ProcessLock(self.root / '.local/browser-executor.lock'): pass

    def test_default_cost_gate_prevents_native_claim_and_releases_lock(self):
        before=self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.send('hello')
        self.assertEqual(self.state(),before); self.free_executor()
        self.assertEqual(self.session.status['cleanup'],'CONFIRMED')

    def test_origin_and_target_cannot_be_supplied_as_untyped_flags(self):
        before=self.state()
        for target,origin,code in [(asdict(self.target),'chrome-extension://'+'a'*32+'/', 'TARGET_REQUIRED'),
            (self.target, 'https://poe.com/', 'ORIGIN_MISMATCH'),
            (replace(self.target,tab_id=True),'chrome-extension://'+'a'*32+'/', 'TARGET_INVALID')]:
            with self.subTest(code=code),self.assertRaisesRegex(BridgeError,code):
                VideoNativeSession(self.store,self.owner,target,origin)
        self.assertEqual(self.state(),before)

    def test_missing_health_or_stale_disconnected_gateway_cannot_claim(self):
        for changes in ({'updated_at_ms':140000},{'connected':False},{'run_id':'9'*32},{'source_sha256':'c'*64}):
            with self.subTest(changes=changes):
                self.session=self.new_session()
                health={**self.health,**changes}
                with self.store.transaction() as c:
                    c.execute('UPDATE runtime_health SET value=? WHERE key=?',(canonical(health),HEALTH_KEY))
                with self.synthetic_cost(),self.assertRaises(BridgeError): self.send('hello')
                self.assertEqual(self.values('execution'),[]);self.free_executor()

    def test_native_frames_cannot_select_other_mode_or_arbitrary_action(self):
        for changes in ({'v':4},{'v':True},{'mode':'poe_owner_text'},{'action':'evaluate'},
                        {'payload':{'script':'alert(1)'}},{'command_id':str(uuid.uuid4())},{'seq':True}):
            with self.subTest(changes=changes):
                self.session=self.new_session()
                frame=self.frame('hello');frame.update(changes)
                with self.assertRaises(BridgeError):self.session.respond(frame)
                self.assertEqual(self.values('execution'),[])

    def test_one_native_session_claims_fixed_task_and_preserves_text_grants(self):
        text_before=self.rows('poe_text_grants')
        result=self.to_stage('hello')
        self.assertEqual(result['seq'],1);self.assertEqual(result['result']['tab_id'],17)
        self.assertFalse(result['video_submission_allowed']);self.assertEqual(len(result['native_session']),32)
        self.assertEqual(self.rows('poe_text_grants'),text_before)
        with self.assertRaises(BridgeError): self.new_session().respond(self.frame('hello',seq=1,native_session=None))

    def test_duplicate_nonce_or_sequence_closes_original_before_submission(self):
        first=self.frame('hello')
        with self.synthetic_cost():self.session.respond(first)
        with self.assertRaisesRegex(BridgeError,'SEQUENCE_MISMATCH'):self.session.respond(first)
        self.assertEqual(self.values('job')[0]['phase'],'CANCELLED');self.free_executor()

    def test_reused_nonce_on_next_sequence_is_not_a_new_permission(self):
        first=self.frame('hello')
        with self.synthetic_cost():self.session.respond(first)
        payload={'observation':self.observation('prepare')}
        with self.assertRaisesRegex(BridgeError,'NONCE_REUSED'):
            self.session.respond(self.frame('prepare',payload,nonce=first['nonce']))
        self.assertIsNone(self.values('execution')[0]['permit_sha256'])

    def test_other_session_or_document_is_rejected_without_permit(self):
        self.to_stage('hello');obs=self.observation('prepare');obs['document_id']='changed'
        with self.assertRaisesRegex(BridgeError,'DOCUMENT_CHANGED'):
            self.session.respond(self.frame('prepare',{'observation':obs}))
        self.assertEqual(self.values('job')[0]['phase'],'CANCELLED')

    def test_intent_is_saved_before_only_permit_reply_and_is_not_reissued(self):
        result=self.to_stage('submit_intent')
        execution=self.values('execution')[0]
        self.assertEqual(execution['permit_sha256'],hashlib.sha256(self.permit.encode()).hexdigest())
        self.assertTrue(result['video_submission_allowed'])
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'EXECUTION_CHANGED'):self.send('submit_intent')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_submitted_status_is_durable_before_video_observation(self):
        result=self.to_stage('submitted')
        self.assertEqual(result['result']['state'],'SUBMITTED');self.assertFalse(result['video_submission_allowed'])
        self.assertEqual(self.values('execution')[0]['user_message_id'],'message-501')
        notices=self.values('notice');self.assertEqual(sum(x['status']=='SUBMITTED' for x in notices),1)
        self.advance(158,18)
        result=self.send('observe');self.assertEqual(result['result']['remaining_observations'],179)
        self.assertEqual(result['result']['deadline_ms'],200000)

    def test_visible_video_still_requires_real_completion_profile(self):
        self.to_stage('submitted');self.advance(158,18)
        obs={**self.observation('observe'),'video_count':1,'completion_marker_visible':True}
        result=self.send('observe',observation=obs)
        self.assertEqual(result['result']['state'],'NEEDS_REVIEW')
        self.assertEqual(result['result']['code'],'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
        self.assertFalse(result['video_submission_allowed']);self.assertTrue(self.session.closed)
        self.assertFalse(any(x['state']=='SUCCEEDED' for x in self.rows('tasks')));self.free_executor()

    def test_output_body_links_are_not_promoted_to_browser_location(self):
        self.to_stage('submit_intent');obs=self.observation('submitted');obs['location_source']='message_body'
        with self.assertRaisesRegex(BridgeError,'LOCATION_SOURCE_REJECTED'):self.send('submitted',observation=obs)
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertIsNone(self.values('execution')[0]['chat_url'])

    def test_stop_before_permit_cancels_locally_and_keeps_used_slot(self):
        self.to_stage('prepare');result=self.send('stop')
        self.assertEqual(result['result']['task_state'],'CANCELLED');self.assertEqual(self.values('grant')[0]['used'],1)
        self.free_executor()

    def test_stop_after_permit_keeps_intent_and_requires_review(self):
        self.to_stage('submit_intent');result=self.send('stop')
        self.assertEqual(result['result']['task_state'],'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT');self.free_executor()

    def test_wall_expiry_closes_without_waiting_for_new_frame(self):
        self.to_stage('submit_intent');self.advance(200,60)
        self.assertTrue(self.session.interrupted())
        self.assertEqual(self.session.status['code'],'POE_VIDEO_NATIVE_EXPIRED')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW');self.free_executor()

    def test_monotonic_expiry_cannot_be_extended_by_slow_wall_clock(self):
        self.to_stage('prepare');self.advance(153,60)
        self.assertTrue(self.session.interrupted());self.assertEqual(self.values('job')[0]['phase'],'CANCELLED')
        self.assertEqual(self.session.status['code'],'POE_VIDEO_NATIVE_EXPIRED')

    def test_clock_regression_preserves_original_stage_if_cleanup_cannot_write(self):
        self.to_stage('submit_intent');self.now=140
        self.assertTrue(self.session.interrupted())
        self.assertEqual(self.session.status['cleanup'],'REVIEW_WRITE_FAILED')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT')
        self.assertEqual(self.rows('tasks')[0]['state'],'RUNNING');self.free_executor()

    def test_gateway_run_change_or_disconnect_stops_without_reconnect(self):
        self.to_stage('submitted');self.update_health(run_id='9'*32)
        self.assertTrue(self.session.interrupted());self.assertEqual(self.session.status['code'],'POE_VIDEO_GATEWAY_CHANGED')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.update_health(run_id=self.target.run_id);old=self.session;self.session=self.new_session()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'RECONNECT_REJECTED'):self.send('hello')
        self.assertEqual(self.values('grant')[0]['used'],1);self.assertTrue(old.closed)

    def test_watchdog_detects_stale_health_and_joins_owned_thread(self):
        self.session.close();self.session=self.new_session(poll_interval=0.02)
        self.to_stage('prepare');self.now=157;self.mono=17
        self.assertTrue(self.session._stop.wait(3));self.session.close()
        self.assertFalse(self.session._thread.is_alive());self.assertEqual(self.session.status['code'],'POE_VIDEO_GATEWAY_STALE')
        self.free_executor()

    def test_exact_five_seconds_without_heartbeat_is_stale_before_observation(self):
        self.to_stage('submitted')
        with self.session._mutex:
            self.now=158;self.mono=18
            self.assertTrue(self.session.interrupted())
        self.assertEqual(self.session.status['code'],'POE_VIDEO_GATEWAY_STALE')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMITTED')

    def test_duplicate_json_keys_nonfinite_surrogates_and_oversize_fail_closed(self):
        for raw in (b'{"a":1,"a":2}',b'{"a":NaN}',b'{"a":"\\ud800"}',b' '*32769,b'[]'):
            with self.subTest(raw=raw[:30]),self.assertRaises(BridgeError):wire.decode(raw)
        self.assertEqual(self.values('execution'),[])

    def test_lost_claim_return_never_marks_cleanup_confirmed_or_reclaims(self):
        original=VideoHost.claim
        def lost(host, task_id):
            original(host,task_id)
            raise BridgeError('SYNTHETIC_CLAIM_RETURN_LOST')
        with self.synthetic_cost(),patch.object(VideoHost,'claim',lost),self.assertRaisesRegex(BridgeError,'CLAIM_RETURN_LOST'):
            self.send('hello')
        self.assertEqual(self.session.status['cleanup'],'CLAIM_RESULT_UNCONFIRMED')
        self.assertEqual(self.rows('tasks')[0]['state'],'RUNNING');self.free_executor()

    def test_cleanup_failure_keeps_first_cause_and_durable_intent(self):
        self.to_stage('submit_intent')
        with patch.object(self.session._host,'fail',side_effect=OSError('synthetic SQLite unavailable')):
            self.session.close('POE_VIDEO_NATIVE_PIPE_LOST')
        self.assertEqual(self.session.status['code'],'POE_VIDEO_NATIVE_PIPE_LOST')
        self.assertEqual(self.session.status['cleanup'],'REVIEW_WRITE_FAILED')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT');self.free_executor()

    def protocol_transport(self, *, fail_write=None, error_on_read=None):
        outer=self
        class Transport:
            writes=[]
            step=0
            def read(self,stopped):
                self.step+=1
                if self.step==error_on_read:raise BridgeError('SYNTHETIC_PIPE_READ_FAILED')
                if self.step>4:return None
                outer.advance(149+self.step,9+self.step)
                action=('hello','prepare','submit_intent','submitted')[self.step-1]
                payload={} if action=='hello' else {'observation':outer.observation(action)}
                if action=='submitted':payload['permit']=outer.permit
                return outer.frame(action,payload)
            def write(self,value,stopped=lambda:False):
                self.writes.append(deepcopy(value))
                if len(self.writes)==fail_write:raise BridgeError('SYNTHETIC_PARTIAL_WRITE')
                if value.get('result',{}).get('permit'):outer.permit=value['result']['permit']
        return Transport()

    def test_partial_permit_write_does_not_append_error_or_retry(self):
        transport=self.protocol_transport(fail_write=3)
        with self.synthetic_cost():self.assertEqual(serve_video(self.session,transport),2)
        self.assertEqual(len(transport.writes),3);self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW');self.free_executor()

    def test_submitted_reply_write_loss_preserves_original_posted_notice(self):
        transport=self.protocol_transport(fail_write=4)
        with self.synthetic_cost():self.assertEqual(serve_video(self.session,transport),2)
        self.assertEqual(len(transport.writes),4);self.assertEqual(self.values('execution')[0]['phase'],'SUBMITTED')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(sum(x['status']=='SUBMITTED' for x in self.values('notice')),1)

    def test_read_failure_after_permit_emits_only_diagnostic_and_keeps_intent(self):
        transport=self.protocol_transport(error_on_read=4)
        with self.synthetic_cost():self.assertEqual(serve_video(self.session,transport),2)
        self.assertEqual(len(transport.writes),4);self.assertFalse(transport.writes[-1]['ok'])
        self.assertNotIn('permit',transport.writes[-1]);self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')

    def test_clean_eof_is_transport_completion_not_video_success(self):
        transport=self.protocol_transport()
        with self.synthetic_cost():self.assertEqual(serve_video(self.session,transport),0)
        self.assertEqual(len(transport.writes),4);self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertFalse(self.session.status['video_completion_verified']);self.free_executor()

    def test_protocol_rejects_cross_session_before_any_page_action(self):
        self.to_stage('hello')
        with self.assertRaisesRegex(BridgeError,'SESSION_MISMATCH'):
            self.session.respond(self.frame('prepare',{'observation':self.observation('prepare')},native_session='9'*32))
        self.assertIsNone(self.values('execution')[0]['permit_sha256'])


if __name__=='__main__':unittest.main()
