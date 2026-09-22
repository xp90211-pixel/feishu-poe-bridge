"""Immutable video receipts through the real gateway with fake Feishu transport."""
from contextlib import nullcontext
from types import SimpleNamespace
import threading
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_host import VideoHost
from bridge.poe_video_records import digest
from bridge.poe_video_result import context_from_request
import test_poe_video_gateway as gateway_fixture
import test_poe_video_host as host_fixture
import test_poe_video_runtime as runtime_fixture


class CompleteOriginal:
    preparation=host_fixture.VideoHostTests.preparation
    draft=host_fixture.VideoHostTests.draft
    posted_observation=host_fixture.VideoHostTests.posted_observation
    progress=host_fixture.VideoHostTests.progress

    def complete_host(self, mutex=None):
        request=self.values('job')[0]['request']
        self.context=context_from_request(request,tab_id=17,document_id='synthetic-document')
        self.message=SimpleNamespace(text=self.plan['question'])
        def verified(context,reference,observation):
            self.assertEqual(context.task_id,self.task_id)
            self.assertEqual(reference.page_url,'https://poe.com/chat/SyntheticOmni01')
            return {'profile_id':'synthetic-delivery-only','evidence_sha256':digest({
                'task':context.task_id,'url':reference.page_url,'at':observation.observed_at_ms})}
        with mutex or nullcontext(),ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            host=VideoHost(self.store,self.owner,executor_lock=executor,clock=lambda:self.now)
            self.now=151;self.lease=host.claim(self.task_id)['job']['lease']
            self.now=155;host.prepare(self.task_id,self.lease,self.preparation())
            self.now=160;permit=host.submit_intent(self.task_id,self.lease,self.draft())['permit']
            self.now=165;host.submitted(self.task_id,self.lease,permit,self.posted_observation())
            self.now=170
            with patch('bridge.poe_video_completion.verify_completion',side_effect=verified):
                result=host.observe(self.task_id,self.lease,self.progress(video_count=1,completion=True))
        self.assertEqual(result['state'],'COMPLETED')
        return result


class VideoCompletionDeliveryTests(CompleteOriginal,unittest.TestCase):
    rows=gateway_fixture.VideoGatewayTests.rows
    values=gateway_fixture.VideoGatewayTests.values
    initialize=gateway_fixture.VideoGatewayTests.initialize
    event=gateway_fixture.VideoGatewayTests.event
    register=gateway_fixture.VideoGatewayTests.register
    pending=gateway_fixture.VideoGatewayTests.pending
    synthetic_cost=gateway_fixture.VideoGatewayTests.synthetic_cost
    state=gateway_fixture.VideoGatewayTests.state
    setUp=gateway_fixture.VideoGatewayTests.setUp
    gateway=gateway_fixture.VideoGatewayTests.gateway
    consume=gateway_fixture.VideoGatewayTests.consume
    retire=gateway_fixture.VideoGatewayTests.retire

    def completed(self):
        gateway=self.gateway();self.consume(gateway);result=self.complete_host()
        return gateway,result

    def test_completed_original_receipt_is_sent_once_and_can_drain_after_expiry(self):
        with self.synthetic_cost():gateway,result=self.completed()
        self.now=250
        self.assertFalse(gateway.completion_delivery()['delivered'])
        while gateway.poll_once():pass
        self.assertTrue(gateway.completion_delivery()['delivered'])
        sent=[row for row in self.sent if row['id']==result['outbox_id']]
        self.assertEqual(len(sent),1);self.assertEqual(sent[0]['chat_id'],self.owner.chat_id)
        self.assertIn(result['page_url'],sent[0]['content'])
        self.assertEqual(self.values('grant')[0]['used'],1)
        before=self.state();self.assertFalse(gateway.poll_once());self.assertEqual(self.state(),before)

    def test_noncompleted_job_cannot_publish_a_completion_delivery_state(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.assertIsNone(gateway.completion_delivery())
            self.consume(gateway);before=self.state();self.assertIsNone(gateway.completion_delivery())
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_completion_unknown_send_remains_unknown_without_second_transport_call(self):
        with self.synthetic_cost():gateway,result=self.completed()
        def send(item):
            self.sent.append(dict(item))
            return (False,'SYNTHETIC_UNKNOWN') if item['id']==result['outbox_id'] else (True,'')
        self.transport.send=send
        with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):
            while gateway.poll_once():pass
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):gateway.poll_once()
        with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):gateway.completion_delivery()
        self.assertEqual(before,self.state());self.assertEqual(len([r for r in self.sent if r['id']==result['outbox_id']]),1)
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED');self.assertEqual(self.values('grant')[0]['used'],1)

    def test_modified_completion_route_or_content_stops_before_transport(self):
        with self.synthetic_cost():gateway,result=self.completed()
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET content='different video',chat_id='other-chat' WHERE id=?",(result['outbox_id'],))
        before=self.state()
        with self.assertRaises(BridgeError):gateway.poll_once()
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_retire_keeps_completed_result_and_does_not_create_stop_or_new_receipts(self):
        with self.synthetic_cost():gateway,result=self.completed()
        before=self.state();self.retire(gateway);self.assertEqual(before,self.state())
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED')
        self.assertEqual(len(self.values('completion')),1);self.assertEqual(self.values('grant')[0]['used'],1)


class VideoCompletionRuntimeTests(CompleteOriginal,unittest.TestCase):
    rows=runtime_fixture.VideoRuntimeTests.rows
    values=runtime_fixture.VideoRuntimeTests.values
    initialize=runtime_fixture.VideoRuntimeTests.initialize
    event=runtime_fixture.VideoRuntimeTests.event
    register=runtime_fixture.VideoRuntimeTests.register
    pending=runtime_fixture.VideoRuntimeTests.pending
    synthetic_cost=runtime_fixture.VideoRuntimeTests.synthetic_cost
    state=runtime_fixture.VideoRuntimeTests.state
    setUp=runtime_fixture.VideoRuntimeTests.setUp
    make_runtime=runtime_fixture.VideoRuntimeTests.make_runtime
    started=runtime_fixture.VideoRuntimeTests.started
    stop=runtime_fixture.VideoRuntimeTests.stop
    health=runtime_fixture.VideoRuntimeTests.health
    wait_for=runtime_fixture.VideoRuntimeTests.wait_for
    free_locks=runtime_fixture.VideoRuntimeTests.free_locks
    bind_target=runtime_fixture.VideoRuntimeTests.bind_target

    def test_completion_racing_live_heartbeat_is_rechecked_before_declaring_failure(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime)
            original=runtime._gateway.check_live
            def raced():
                self.complete_host()
                return original()
            with runtime._health_mutex,patch.object(runtime._gateway,'check_live',side_effect=raced):
                completed=runtime._write_health('RUNNING')
            self.assertIsNotNone(completed);self.assertFalse(self.health()['connected'])
            self.wait_for(runtime._stop.is_set);self.stop(runtime,barrier)
        self.assertEqual(runtime.status['state'],'CLOSED')
        self.assertTrue(all(row['state']=='SENT' for row in self.rows('outbox')))
        self.assertEqual(len(self.values('completion')),1);self.assertEqual(self.values('grant')[0]['used'],1)
        self.free_locks()

    def test_completed_receipt_drains_then_sdk_and_workers_close_normally(self):
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime)
            result=self.complete_host(runtime._health_mutex)
            self.wait_for(runtime._stop.is_set)
            self.stop(runtime,barrier)
        self.assertEqual(runtime.status['state'],'CLOSED');self.assertEqual(runtime.status['workers_alive'],0)
        self.assertEqual(runtime.status['code'],'POE_VIDEO_GATEWAY_CLOSED')
        self.assertFalse(self.health()['connected']);self.assertEqual(self.health()['state'],'STOPPED')
        self.assertTrue(all(row['state']=='SENT' for row in self.rows('outbox')))
        self.assertEqual(len([r for r in self.sent if r['id']==result['outbox_id']]),1)
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED');self.free_locks()

    def test_waiting_completion_transport_withdraws_native_readiness_without_grant_extension(self):
        entered,release=threading.Event(),threading.Event();self.addCleanup(release.set)
        def send(item):
            self.sent.append(dict(item))
            if '视频已核对完成' in item['content']:
                entered.set()
                if not release.wait(5):raise TimeoutError('synthetic transport not released')
            return True,''
        self.transport.send=send
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime)
            self.complete_host(runtime._health_mutex)
            self.assertTrue(entered.wait(5))
            self.wait_for(lambda:self.health()['state']=='COMPLETING')
            self.assertFalse(self.health()['connected']);self.assertFalse(runtime._stop.is_set())
            with runtime._health_mutex:self.now=250
            self.wait_for(lambda:self.health()['updated_at_ms']==250000)
            self.assertEqual(self.values('grant')[0]['expires'],200)
            release.set();self.wait_for(runtime._stop.is_set);self.stop(runtime,barrier)
        self.assertEqual(runtime.status['state'],'CLOSED');self.assertEqual(self.values('grant')[0]['used'],1)
        self.free_locks()

    def test_lost_completion_delivery_stops_runtime_and_keeps_one_unknown_original_receipt(self):
        def send(item):
            self.sent.append(dict(item))
            if '视频已核对完成' in item['content']:raise OSError('synthetic dropped receipt')
            return True,''
        self.transport.send=send
        with self.synthetic_cost():
            runtime,barrier=self.started();self.bind_target(runtime);result=self.complete_host(runtime._health_mutex)
            self.wait_for(runtime._stop.is_set);self.stop(runtime,barrier)
        self.assertEqual(runtime.status['state'],'FAILED')
        self.assertEqual(runtime.status['code'],'POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
        self.assertEqual(len([r for r in self.sent if r['id']==result['outbox_id']]),1)
        self.assertEqual([r['state'] for r in self.rows('outbox') if r['id']==result['outbox_id']],['DELIVERY_UNKNOWN'])
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED');self.assertEqual(self.values('grant')[0]['used'],1)
        self.free_locks()
