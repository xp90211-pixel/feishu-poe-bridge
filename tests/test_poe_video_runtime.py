"""Gateway/worker/barrier races with synthetic data and no live connection."""
from contextlib import closing
from dataclasses import replace
import json
import threading
import time
import unittest
import uuid
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_native import HEALTH_KEY, VideoNativeSession
from bridge.poe_video_runtime import VideoGatewayRuntime
from bridge.poe_video_service import MODE, GENERATION
from bridge.poe_video_request import CAPABILITY, ENTRY_URL
from bridge.poe_video_wire import VideoNativeTarget
import test_poe_video_gateway as helpers


class VideoRuntimeTests(unittest.TestCase):
    rows = helpers.VideoGatewayTests.rows
    values = helpers.VideoGatewayTests.values
    initialize = helpers.VideoGatewayTests.initialize
    event = helpers.VideoGatewayTests.event
    register = helpers.VideoGatewayTests.register
    pending = helpers.VideoGatewayTests.pending
    synthetic_cost = helpers.VideoGatewayTests.synthetic_cost
    state = helpers.VideoGatewayTests.state

    def setUp(self):
        helpers.VideoGatewayTests.setUp(self)
        self.gateway_lock.__exit__(None,None,None);self.mono=20

    def make_runtime(self, *, bind=True, **changes):
        options=dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,clock=lambda:self.now,
                     monotonic=lambda:self.mono,poll_interval=.02,heartbeat_interval=.04,
                     startup_timeout=.1,shutdown_timeout=.1)
        options.update(changes)
        runtime=VideoGatewayRuntime(self.store,self.owner,self.config,self.transport,**options)
        barrier=threading.Event()
        if bind:runtime._bind_sdk(barrier)
        def cleanup():
            runtime.close(0);barrier.set()
            self.assertTrue(runtime.wait_closed(5))
            runtime.close(.1)
        self.addCleanup(cleanup)
        return runtime,barrier

    def started(self):
        runtime,barrier=self.make_runtime();runtime.__enter__();runtime.activate();runtime.sdk_connection('connected')
        return runtime,barrier

    def stop(self,runtime,barrier):
        runtime.close(0);barrier.set();self.assertTrue(runtime.wait_closed(5));runtime.close(.1)

    def health(self):
        with closing(self.store.connect()) as c:
            row=c.execute('SELECT value FROM runtime_health WHERE key=?',(HEALTH_KEY,)).fetchone()
            return json.loads(row[0]) if row else None

    def wait_for(self,predicate):
        end=time.monotonic()+5
        while time.monotonic()<end:
            if predicate():return
            time.sleep(.01)
        self.fail('SYNTHETIC_RUNTIME_CONDITION_NOT_REACHED')

    def free_locks(self):
        with ProcessLock(self.root/'.local/gateway.lock'),ProcessLock(self.root/'.local/browser-executor.lock'):pass

    def bind_target(self,runtime):
        runtime.accept(self.event());plan=self.values('intake')[0]
        target=VideoNativeTarget(self.task_id,plan['request_sha256'],self.grant_id,self.plan['case_id'],runtime.run_id,
                                str(uuid.uuid4()),str(uuid.uuid4()),'a'*32,'b'*64,17,'synthetic-document')
        runtime.bind_native_target(target)
        return target

    def test_constructor_and_unbound_start_cannot_write_or_start(self):
        before=self.state();runtime,barrier=self.make_runtime(bind=False)
        self.assertEqual(self.state(),before);self.assertIsNone(self.health())
        with self.assertRaisesRegex(BridgeError,'SDK_REQUIRED'):runtime.__enter__()
        self.assertEqual(self.state(),before);self.free_locks()

    def test_default_cost_failure_has_no_grant_or_pending_plan_consumption(self):
        before=self.state();runtime,barrier=self.make_runtime()
        with self.assertRaisesRegex(BridgeError,'START_FAILED'):runtime.__enter__()
        self.stop(runtime,barrier)
        self.assertEqual(runtime.status['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertEqual(self.state(),before);self.assertFalse(self.health()['connected']);self.free_locks()

    def test_sdk_connected_without_target_is_not_native_readiness(self):
        with self.synthetic_cost():
            runtime,barrier=self.started()
            self.assertTrue(runtime.status['sdk_connected']);self.assertFalse(self.health()['connected'])
            self.assertFalse(runtime.status['poe_send_enabled']);self.assertEqual(self.values('grant'),[])
            self.stop(runtime,barrier)
            self.assertEqual(self.values('intake')[0]['state'],'CANCELLED');self.free_locks()

    def test_prepared_runtime_does_not_accept_before_sdk_connected(self):
        with self.synthetic_cost():
            runtime,barrier=self.make_runtime();runtime.__enter__()
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'NOT_RUNNING'):runtime.accept(self.event())
            self.assertEqual(self.state(),before);self.stop(runtime,barrier)

    def test_one_target_binds_consumed_request_and_second_bind_is_refused(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();target=self.bind_target(runtime)
            health=self.health()
            self.assertTrue(health['connected']);self.assertEqual(health['request_sha256'],target.request_sha256)
            with self.assertRaisesRegex(BridgeError,'ALREADY_BOUND'):runtime.bind_native_target(target)
            self.assertEqual(self.values('grant')[0]['used'],1);self.stop(runtime,barrier)

    def test_target_with_wrong_run_or_source_cannot_publish_readiness(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();runtime.accept(self.event());plan=self.values('intake')[0]
            target=VideoNativeTarget(self.task_id,plan['request_sha256'],self.grant_id,self.plan['case_id'],'e'*32,
                                    str(uuid.uuid4()),str(uuid.uuid4()),'a'*32,'b'*64,17,'synthetic-document')
            with self.assertRaisesRegex(BridgeError,'TARGET_MISMATCH'):runtime.bind_native_target(target)
            with self.assertRaisesRegex(BridgeError,'TARGET_MISMATCH'):
                runtime.bind_native_target(replace(target,run_id=runtime.run_id,request_sha256='f'*64))
            self.assertFalse(self.health()['connected']);self.stop(runtime,barrier)

    def test_disconnect_stops_and_reconnect_cannot_restore_health(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime)
            runtime.sdk_connection('reconnecting');runtime.sdk_connection('connected')
            self.assertFalse(self.health()['connected']);self.assertTrue(runtime._stop.is_set())
            self.stop(runtime,barrier)
            self.assertEqual(runtime.status['code'],'POE_VIDEO_SDK_DISCONNECTED')
            self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED');self.assertEqual(self.values('grant')[0]['used'],1)

    def test_sdk_drain_barrier_retains_gateway_and_executor_locks(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();self.assertFalse(runtime.close(.02))
            self.wait_for(lambda:runtime.status['state']=='STOPPING')
            with self.assertRaises(BridgeError):ProcessLock(self.root/'.local/gateway.lock').__enter__()
            self.assertFalse(runtime.wait_closed(.03));self.stop(runtime,barrier);self.free_locks()
            self.assertTrue(runtime.status['review_saved']);self.assertEqual(runtime.status['workers_alive'],0)

    def test_deadline_uses_monotonic_time_without_expanding_wall_expiry(self):
        with self.synthetic_cost():
            runtime,barrier=self.started()
            with runtime._health_mutex:self.mono=71
            self.wait_for(runtime._stop.is_set);self.stop(runtime,barrier)
            self.assertEqual(runtime.status['code'],'POE_VIDEO_GATEWAY_EXPIRED')
            self.assertEqual(self.now,150);self.assertEqual(self.values('grant'),[])

    def test_regressed_clock_withdraws_readiness_and_preserves_first_cause(self):
        with self.synthetic_cost():
            runtime,barrier=self.started()
            with runtime._health_mutex:self.mono=19
            self.wait_for(runtime._stop.is_set);self.stop(runtime,barrier)
            self.assertEqual(runtime.status['code'],'POE_VIDEO_RUNTIME_CLOCK_REGRESSED')
            self.assertFalse(self.health()['connected']);self.free_locks()

    def test_slow_transport_is_drained_before_locks_are_released(self):
        entered,release=threading.Event(),threading.Event();self.addCleanup(release.set)
        def send(item):
            self.sent.append(item);entered.set()
            if not release.wait(5):raise RuntimeError('SYNTHETIC_TRANSPORT_NOT_RELEASED')
            return True,''
        self.transport.send=send
        with self.synthetic_cost():
            runtime,barrier=self.started();runtime.accept(self.event())
            self.assertTrue(entered.wait(3));runtime.close(0);barrier.set()
            self.assertFalse(runtime.wait_closed(.05))
            with self.assertRaises(BridgeError):ProcessLock(self.root/'.local/gateway.lock').__enter__()
            release.set();self.stop(runtime,barrier);self.assertEqual(len(self.sent),1);self.free_locks()
            self.assertEqual(len([r for r in self.rows('outbox') if r['state']=='SENT']),1)

    def test_first_callback_failure_is_not_hidden_by_cleanup_error(self):
        with self.synthetic_cost():
            runtime,barrier=self.started()
            with patch.object(runtime._gateway,'accept',side_effect=RuntimeError('private')):
                with self.assertRaisesRegex(BridgeError,'EVENT_FAILED'):runtime.accept(self.event())
            with patch.object(runtime._gateway,'retire',side_effect=RuntimeError('private cleanup')):self.stop(runtime,barrier)
            self.assertEqual(runtime.status['code'],'POE_VIDEO_RUNTIME_EVENT_FAILED')
            self.assertFalse(runtime.status['review_saved']);self.assertFalse(self.health()['connected']);self.free_locks()

    def test_manager_creation_failure_cannot_acquire_process_locks(self):
        runtime,barrier=self.make_runtime();before=self.state()
        with patch('bridge.poe_video_runtime.threading.Thread.start',side_effect=RuntimeError('synthetic thread failure')):
            with self.assertRaisesRegex(BridgeError,'START_FAILED'):runtime.__enter__()
        self.assertTrue(runtime.wait_closed(.1));self.assertEqual(self.state(),before)
        self.assertIsNone(self.health());self.free_locks()

    def test_fresh_unwithdrawn_native_health_keeps_close_pending(self):
        allow=threading.Event();self.addCleanup(allow.set)
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime);original=runtime._write_health
            def write(state):
                if state!='RUNNING' and not allow.is_set():raise OSError('synthetic health write failure')
                return original(state)
            with patch.object(runtime,'_write_health',side_effect=write):
                runtime.close(0);barrier.set();self.assertFalse(runtime.wait_closed(.15))
                with self.assertRaises(BridgeError):ProcessLock(self.root/'.local/gateway.lock').__enter__()
                allow.set();self.stop(runtime,barrier)
            self.assertEqual(runtime.status['code'],'POE_VIDEO_RUNTIME_HEALTH_WRITE_FAILED');self.free_locks()

    def test_submitted_intent_is_reviewed_when_gateway_withdraws_native_health(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();target=self.bind_target(runtime)
            native=VideoNativeSession(self.store,self.owner,target,'chrome-extension://'+'a'*32+'/',
                clock=lambda:self.now,monotonic=lambda:self.mono,poll_interval=.02)
            self.addCleanup(native.close)
            for action in ('hello','prepare','submit_intent'):
                observation={'tab_id':17,'document_id':'synthetic-document','blocked':False,'observed_at_ms':150000,
                    'url':ENTRY_URL,'generation':dict(GENERATION),'attachment_count':0,'message_count':0}
                observation.update({'empty_draft':True} if action=='prepare' else {'question':self.plan['question']})
                payload={} if action=='hello' else {'observation':observation}
                frame={'v':14,'mode':MODE,'capability':CAPABILITY,'action':action,'nonce':str(uuid.uuid4()),
                    'seq':native._seq,'native_session':native.native_session,'run_id':target.run_id,
                    'command_id':target.command_id,'browser_instance':target.browser_instance,
                    'task_id':target.task_id,'request_sha256':target.request_sha256,'payload':payload}
                self.assertTrue(native.respond(frame)['ok'])
            self.stop(runtime,barrier);native.close()
            self.assertEqual(self.rows('tasks')[0]['state'],'NEEDS_REVIEW')
            self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT')
            self.assertEqual(self.values('grant')[0]['used'],1);self.assertFalse(self.health()['connected']);self.free_locks()
