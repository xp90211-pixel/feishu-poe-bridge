"""First-sample frames and original gateway replies in disposable fixtures."""
from contextlib import contextmanager
from dataclasses import asdict
import threading
import unittest
from unittest.mock import patch
import uuid

from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.poe_video_native import HEALTH_FORMAT, HEALTH_KEY, serve_video
from bridge.poe_video_records import canonical
from bridge.poe_video_request import CAPABILITY
from bridge.poe_video_runtime import VideoGatewayRuntime
from bridge.poe_video_service import MODE
from bridge.poe_video_wire import VideoNativeTarget
import test_poe_video_first_sample as sample_fixture
import test_poe_video_gateway as gateway_fixture
import test_poe_video_native as native_fixture
import test_poe_video_completion_native as completion_fixture


class FirstSampleNativeTests(unittest.TestCase):
    rows = sample_fixture.FirstVideoSampleTests.rows
    values = sample_fixture.FirstVideoSampleTests.values
    initialize = sample_fixture.FirstVideoSampleTests.initialize
    event = sample_fixture.FirstVideoSampleTests.event
    accept = sample_fixture.FirstVideoSampleTests.accept
    state = sample_fixture.FirstVideoSampleTests.state
    synthetic_cost = sample_fixture.FirstVideoSampleTests.synthetic_cost
    register_sample = sample_fixture.FirstVideoSampleTests.register_sample
    pending_sample = sample_fixture.FirstVideoSampleTests.pending_sample
    gateway = gateway_fixture.VideoGatewayTests.gateway
    retire = gateway_fixture.VideoGatewayTests.retire
    new_session = native_fixture.VideoNativeTests.new_session
    update_health = native_fixture.VideoNativeTests.update_health
    advance = native_fixture.VideoNativeTests.advance
    frame = native_fixture.VideoNativeTests.frame
    observation = native_fixture.VideoNativeTests.observation
    send = native_fixture.VideoNativeTests.send
    to_stage = native_fixture.VideoNativeTests.to_stage
    free_executor = native_fixture.VideoNativeTests.free_executor
    completion_profile = completion_fixture.VideoNativeCompletionTests.completion_profile

    def setUp(self):
        sample_fixture.FirstVideoSampleTests.setUp(self)
        self.pending_sample(); self.plan_sha = self.values('intake')[0]['plan_sha256']
        self.config = FeishuConfig(self.owner.app_id, 'synthetic-secret', self.owner.tenant_key,
            [{k:getattr(self.owner,k) for k in ('app_id','tenant_key','user_id')}])
        self.sent = []
        class Transport:
            def send(_, item): self.sent.append(dict(item)); return True, ''
        self.transport = Transport()
        with self.synthetic_cost():
            self.gateway_obj = self.gateway(); self.gateway_obj.accept(self.event())
        self.request = self.values('job')[0]['request']; self.mono = 10
        self.target = VideoNativeTarget(self.task_id, self.request['request_sha256'], self.grant_id,
            self.plan['case_id'], '4'*32, str(uuid.uuid4()), str(uuid.uuid4()), 'a'*32,
            self.purpose.source_sha256, 17, 'synthetic-document')
        self.health = {**asdict(self.target), 'format':HEALTH_FORMAT, 'scope':self.owner.key(), 'mode':MODE,
                       'capability':CAPABILITY, 'connected':True, 'state':'RUNNING', 'updated_at_ms':150000}
        self.update_health(); self.session = self.new_session()

    def ready(self):
        self.to_stage('submitted'); self.advance(158,18)
        return {**self.observation('observe'), 'video_count':1, 'completion_marker_visible':False}

    def sampled(self, completion=False):
        observation = self.ready(); observation['completion_marker_visible'] = completion
        reply = self.send('observe', observation=observation); self.session.close()
        return reply

    def runtime_reader(self):
        # Exercise the real heartbeat decision with the same gateway and locks,
        # without starting a manager, worker, SDK socket or native process.
        runtime = VideoGatewayRuntime(self.store,self.owner,self.config,self.transport,
            intake_id=self.plan['id'],plan_sha256=self.plan_sha,clock=lambda:self.now,monotonic=lambda:self.mono)
        runtime._gateway_lock = self.gateway_lock
        runtime._gateway = self.gateway_obj; runtime._target = self.target; runtime._connected = True
        return runtime

    def health_row(self):
        with self.store.transaction() as c:
            return c.execute('SELECT value FROM runtime_health WHERE key=?', (HEALTH_KEY,)).fetchone()[0]

    def drain(self):
        for _ in range(5):
            if not self.gateway_obj.poll_once(): return
        self.fail('Unexpected number of original status messages')

    def test_a_runtime_drains_original_sample_status_before_closure(self):
        self.sampled(); runtime = self.runtime_reader()
        terminal = runtime._write_health('RUNNING')
        self.assertFalse(terminal['delivered'])
        self.assertEqual(terminal['state'], 'NEEDS_REVIEW')
        self.assertIn('"state":"REVIEWING"', self.health_row())
        self.assertIn('"connected":false', self.health_row())
        self.assertFalse(runtime._stop.is_set())
        self.drain(); terminal = runtime._write_health('RUNNING')
        self.assertTrue(terminal['delivered'])
        self.assertEqual(self.values('job')[0]['phase'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('completion'), [])

    def test_delivered_sample_notice_stops_the_existing_heartbeat_worker(self):
        self.sampled(); self.drain(); runtime = self.runtime_reader()
        runtime._heartbeat = .001; runtime._gate.set()
        worker = threading.Thread(target=runtime._work, args=('heartbeat',))
        self.addCleanup(lambda:(runtime._stop.set(), worker.join(2)))
        worker.start(); worker.join(2)
        self.assertFalse(worker.is_alive()); self.assertTrue(runtime._stop.is_set())
        self.assertIn('"state":"REVIEWING"', self.health_row())
        self.assertIn('"connected":false', self.health_row())
        self.assertEqual(self.values('job')[0]['phase'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('completion'), [])
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_sample_committed_during_live_check_is_rechecked_before_failure(self):
        observation = self.ready(); runtime = self.runtime_reader()
        def raced():
            self.send('observe', observation=observation)
            raise BridgeError('POE_VIDEO_GATEWAY_JOB_STOPPED')
        with patch.object(self.gateway_obj, 'check_live', side_effect=raced) as live:
            terminal = runtime._write_health('RUNNING')
        self.session.close(); live.assert_called_once()
        self.assertEqual(terminal['state'], 'NEEDS_REVIEW'); self.assertFalse(terminal['delivered'])
        self.assertIn('"state":"REVIEWING"', self.health_row())
        self.assertFalse(runtime._stop.is_set())
        self.assertEqual(len(self.values('first_sample')), 1)
        self.assertEqual(self.values('job')[0]['first_error'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_one_native_terminal_frame_preserves_sample_and_releases_executor(self):
        reply = self.sampled()
        self.assertFalse(reply['ok']); self.assertFalse(reply['video_completion_verified'])
        self.assertFalse(reply['video_submission_allowed']); self.assertFalse(reply['automatic_retry'])
        self.assertEqual(reply['result']['code'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(reply['result']['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.session.status['cleanup'], 'CONFIRMED')
        self.assertEqual(self.session.status['task_state'], 'NEEDS_REVIEW')
        self.assertFalse(self.session._thread.is_alive()); self.free_executor()
        self.assertEqual(len(self.values('first_sample')), 1); self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_completion_marker_cannot_auto_complete_first_sample_over_native(self):
        with self.completion_profile() as profile: reply = self.sampled(completion=True)
        profile.assert_not_called(); self.assertFalse(reply['video_completion_verified'])
        self.assertEqual(self.values('completion'), [])

    def test_native_protocol_cannot_select_sample_mode_with_browser_flags(self):
        before = self.state()
        with self.assertRaises(BridgeError): self.session.respond(self.frame('hello', {'first_sample':True}))
        self.assertEqual(self.state(), before); self.free_executor()

    def test_serve_writes_review_response_once_even_after_native_closes(self):
        observation = self.ready(); frame = self.frame('observe', {'observation':observation}); written = []
        class Transport:
            def read(_, interrupted): return frame
            def write(_, value, interrupted):
                assert not interrupted(); written.append(value)
        self.assertEqual(serve_video(self.session, Transport()), 0)
        self.assertEqual(len(written), 1); self.assertFalse(written[0]['ok'])
        self.assertEqual(written[0]['result']['code'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(len(self.values('first_sample')), 1); self.free_executor()

    def test_terminal_pipe_failure_does_not_remove_sample_or_write_again(self):
        observation = self.ready(); frame = self.frame('observe', {'observation':observation}); written = []
        class Transport:
            def read(_, interrupted): return frame
            def write(_, value, interrupted): written.append(value); raise OSError('synthetic broken pipe')
        self.assertEqual(serve_video(self.session, Transport()), 2)
        self.assertEqual(len(written), 1); self.assertEqual(len(self.values('first_sample')), 1)
        self.assertEqual(self.values('job')[0]['first_error'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(self.values('grant')[0]['used'], 1); self.free_executor()

    def test_lost_sample_commit_return_never_regenerates_or_changes_first_reason(self):
        observation = self.ready(); transaction = self.store.transaction; lost = False
        @contextmanager
        def lose_once():
            nonlocal lost
            with transaction() as c:
                yield c
                sample_exists = c.execute("SELECT 1 FROM meta WHERE key GLOB 'poe.video.v1:first_sample:*'").fetchone() is not None
            if sample_exists and not lost:
                lost = True; raise RuntimeError('synthetic sample return lost')
        with patch.object(self.store, 'transaction', lose_once), self.assertRaises(RuntimeError):
            self.send('observe', observation=observation)
        self.assertEqual(len(self.values('first_sample')), 1)
        self.assertEqual(self.values('job')[0]['first_error'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(self.values('grant')[0]['used'], 1); self.free_executor()

    def test_duplicate_frame_and_new_native_session_cannot_claim_sampled_task(self):
        self.sampled(); before = self.state()
        with self.assertRaises(BridgeError): self.send('observe')
        self.session = self.new_session()
        with self.assertRaises(BridgeError): self.send('hello')
        self.assertEqual(self.state(), before); self.free_executor()

    def test_original_pause_status_is_delivered_once_without_success_content(self):
        self.sampled(); self.drain()
        notice = next(n for n in self.values('notice') if n['status']=='NEEDS_REVIEW')
        replies = [item for item in self.sent if item['id']==notice['outbox_id']]
        self.assertEqual(len(replies), 1); self.assertEqual(replies[0]['chat_id'], self.owner.chat_id)
        self.assertEqual(replies[0]['content'], notice['content'])
        self.assertNotIn('视频已核对完成', replies[0]['content'])
        before = self.state(); self.assertFalse(self.gateway_obj.poll_once()); self.assertEqual(self.state(), before)

    def test_expired_original_generation_does_not_block_pending_sample_notice(self):
        self.sampled(); grant = self.values('grant')[0]; self.now = 250
        runtime = self.runtime_reader(); terminal = runtime._write_health('RUNNING')
        self.assertFalse(terminal['delivered']); self.drain()
        self.assertTrue(runtime._write_health('RUNNING')['delivered'])
        self.assertEqual(self.values('grant'), [grant]); self.assertEqual(len(self.rows('tasks')), 1)

    def test_unknown_status_send_is_preserved_and_never_retried(self):
        self.sampled(); notice = next(n for n in self.values('notice') if n['status']=='NEEDS_REVIEW')
        def send(item):
            self.sent.append(dict(item))
            return (False,'SYNTHETIC_UNKNOWN') if item['id']==notice['outbox_id'] else (True,'')
        self.transport.send = send
        with self.assertRaisesRegex(BridgeError, 'DELIVERY_REVIEW_REQUIRED'): self.drain()
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'DELIVERY_REVIEW_REQUIRED'): self.runtime_reader()._write_health('RUNNING')
        with self.assertRaisesRegex(BridgeError, 'DELIVERY_REVIEW_REQUIRED'): self.gateway_obj.poll_once()
        self.assertEqual(self.state(), before)
        self.assertEqual(len([item for item in self.sent if item['id']==notice['outbox_id']]), 1)

    def test_gateway_retirement_keeps_original_sample_state_and_deadline(self):
        self.sampled(); self.drain(); before = self.state()
        result = self.retire(self.gateway_obj)
        self.assertTrue(result['retired']); self.assertFalse(result['automatic_resume'])
        self.assertEqual(self.state(), before); self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_unrelated_unknown_submit_is_not_treated_as_sample_delivery(self):
        self.to_stage('submit_intent'); self.session.close('SYNTHETIC_SUBMIT_UNKNOWN')
        self.assertEqual(self.values('first_sample'), [])
        with self.assertRaises(BridgeError): self.runtime_reader()._write_health('RUNNING')
        self.assertEqual(self.values('job')[0]['phase'], 'NEEDS_REVIEW')

    def test_tampered_sample_binding_cannot_turn_health_into_review_delivery(self):
        self.sampled()
        with self.store.transaction() as c:
            c.execute("UPDATE meta SET value='{}' WHERE key GLOB 'poe.video.v1:first_sample:*'")
        with self.assertRaises(BridgeError): self.runtime_reader()._write_health('RUNNING')
        self.assertEqual(self.sent, [])


if __name__ == '__main__': unittest.main()
