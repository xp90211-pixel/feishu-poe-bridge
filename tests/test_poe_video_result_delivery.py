"""Post-gateway receipt delivery on synthetic stores, with no network or video."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import threading
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_result_delivery import CompletedVideoReply
import test_poe_video_gateway as gateway_fixture
from test_poe_video_completion_delivery import CompleteOriginal


class CompletedVideoReplyTests(CompleteOriginal,unittest.TestCase):
    rows=gateway_fixture.VideoGatewayTests.rows
    values=gateway_fixture.VideoGatewayTests.values
    initialize=gateway_fixture.VideoGatewayTests.initialize
    event=gateway_fixture.VideoGatewayTests.event
    register=gateway_fixture.VideoGatewayTests.register
    pending=gateway_fixture.VideoGatewayTests.pending
    synthetic_cost=gateway_fixture.VideoGatewayTests.synthetic_cost
    state=gateway_fixture.VideoGatewayTests.state
    gateway=gateway_fixture.VideoGatewayTests.gateway
    consume=gateway_fixture.VideoGatewayTests.consume
    retire=gateway_fixture.VideoGatewayTests.retire

    def setUp(self):
        gateway_fixture.VideoGatewayTests.setUp(self)
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway);result=self.complete_host()
        self.reply_id=result['outbox_id']
        while True:
            pending=sorted((r for r in self.rows('outbox') if r['state']=='PENDING'),key=lambda r:(r['created'],r['id']))
            self.assertTrue(pending)
            if pending[0]['id']==self.reply_id:break
            self.assertTrue(gateway.poll_once())
        self.retire(gateway);self.gateway_lock.__exit__(None,None,None)
        self.sent.clear();self.now=250

    @contextmanager
    def service(self,**changes):
        with ProcessLock(self.root/'.local/gateway.lock') as gateway, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            options=dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,task_id=self.task_id,
                         gateway_lock=gateway,executor_lock=executor)
            options.update(changes)
            yield CompletedVideoReply(self.store,self.owner,**options)

    def reply(self):
        return next(r for r in self.rows('outbox') if r['id']==self.reply_id)

    def mutate_reply(self,**changes):
        assert set(changes)<=set(self.reply())
        with self.store.transaction() as c:
            c.execute('UPDATE outbox SET '+','.join(key+'=?' for key in changes)+' WHERE id=?',
                      (*changes.values(),self.reply_id))

    def send(self,service):
        review=service.inspect()
        return service.send_once(review['snapshot_sha256'],self.config,self.transport)

    def test_construction_has_no_store_or_lock_side_effect_and_inspection_is_read_only(self):
        before=self.state()
        with patch.object(self.store,'_open',side_effect=AssertionError('constructor I/O')):
            CompletedVideoReply(self.store,self.owner,intake_id=self.plan['id'],plan_sha256=self.plan_sha,
                task_id=self.task_id,gateway_lock=None,executor_lock=None)
        with self.service() as service,patch.object(self.store,'connect',side_effect=AssertionError('read-write connection')):
            review=service.inspect()
            self.assertTrue(review['read_only']);self.assertTrue(review['delivery_allowed'])
            self.assertFalse(review['generation_allowed']);self.assertFalse(review['usage_restored'])
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_inspection_requires_both_held_original_locks(self):
        before=self.state()
        for name in ('gateway_lock','executor_lock'):
            with self.subTest(name=name),self.service(**{name:None}) as service,self.assertRaises(BridgeError):
                service.inspect()
        self.assertEqual(before,self.state())

    def test_wrong_original_task_intake_or_plan_cannot_select_a_different_reply(self):
        before=self.state()
        for change in ({'task_id':'9'*32},{'intake_id':'9'*32},{'plan_sha256':'9'*64}):
            with self.subTest(change=change),self.service(**change) as service,self.assertRaises(BridgeError):service.inspect()
        with self.service() as service:
            service.records.owner=replace(self.owner,user_id='other-user')
            with self.assertRaises(BridgeError):service.inspect()
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_only_original_receipt_changes_after_expiry_and_intent_precedes_transport(self):
        before=self.state()
        def send(item):
            self.assertEqual(self.reply()['state'],'SENDING')
            self.assertEqual(item['id'],self.reply_id);self.assertEqual(item['chat_id'],self.owner.chat_id)
            self.assertIn('https://poe.com/chat/SyntheticOmni01',item['content'])
            self.sent.append(item);return True,'FEISHU_0'
        self.transport.send=send
        with self.service() as service:
            result=self.send(service)
            self.assertTrue(result['delivery_confirmed']);self.assertTrue(result['attempted'])
        after=self.state()
        expected=deepcopy(before)
        row=next(r for r in expected['outbox'] if r['id']==self.reply_id)
        row.update(state='SENT',error_code='FEISHU_0')
        self.assertEqual(after,expected);self.assertEqual(len(self.sent),1)
        self.assertEqual(self.values('grant')[0]['used'],1);self.assertEqual(self.values('grant')[0]['expires'],200)
        self.assertEqual(self.values('intake')[0]['state'],'CONSUMED')

    def test_fresh_sent_review_is_idempotent_but_old_pending_snapshot_is_stale(self):
        with self.service() as service:
            old=service.inspect();self.send(service);before=self.state()
            with self.assertRaisesRegex(BridgeError,'RESULT_REVIEW_STALE'):
                service.send_once(old['snapshot_sha256'],self.config,self.transport)
            result=self.send(service)
            self.assertFalse(result['attempted']);self.assertTrue(result['already_confirmed'])
        self.assertEqual(before,self.state());self.assertEqual(len(self.sent),1)

    def test_uncertain_and_closed_original_receipts_are_inspected_without_retry(self):
        for state in ('SENDING','DELIVERY_UNKNOWN','CLOSED_UNCONFIRMED'):
            self.mutate_reply(state=state);before=self.state()
            with self.subTest(state=state),self.service() as service:
                review=service.inspect();self.assertEqual(review['state'],state)
                self.assertFalse(review['delivery_allowed'])
                with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):
                    service.send_once(review['snapshot_sha256'],self.config,self.transport)
            self.assertEqual(before,self.state())
        self.assertEqual(self.sent,[])

    def test_wrong_or_expanded_transport_owner_is_rejected_before_intent(self):
        before=self.state()
        for config in (replace(self.config,app_id='other-app'),replace(self.config,tenant_key='other-tenant'),
                       replace(self.config,allowed=self.config.allowed+[dict(self.config.allowed[0])])):
            with self.subTest(config=config),self.service() as service,self.assertRaisesRegex(BridgeError,'TRANSPORT_REQUIRED'):
                service.send_once(service.inspect()['snapshot_sha256'],config,self.transport)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_exception_during_send_is_unknown_and_never_retried(self):
        def lost(item):self.sent.append(item);raise OSError('synthetic private error')
        self.transport.send=lost
        with self.service() as service:
            with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(before,self.state());self.assertEqual(len(self.sent),1)
        self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN');self.assertEqual(self.reply()['error_code'],'TRANSPORT_ERROR')

    def test_negative_transport_ack_is_not_permission_to_send_again(self):
        def negative(item):self.sent.append(item);return False,'FEISHU_500'
        self.transport.send=negative
        with self.service() as service,self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN');self.assertEqual(self.reply()['error_code'],'FEISHU_500')
        self.assertEqual(len(self.sent),1)

    def test_malformed_transport_ack_does_not_claim_sent(self):
        # One disposable completion per malformed acknowledgement, never resetting intent.
        self.transport.send=lambda item: self.sent.append(item) or (True,'raw text or credential')
        with self.service() as service,self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN')
        self.assertEqual(self.reply()['error_code'],'TRANSPORT_RESULT_INVALID');self.assertEqual(len(self.sent),1)

    def test_non_boolean_ack_does_not_claim_sent(self):
        self.transport.send=lambda item:self.sent.append(item) or (1,'FEISHU_0')
        with self.service() as service,self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN');self.assertEqual(len(self.sent),1)

    def lost_commit(self,number):
        original=self.store.transaction;calls=0
        @contextmanager
        def lost():
            nonlocal calls
            calls+=1;current=calls
            with original() as c:yield c
            if current==number:raise OSError('synthetic lost commit return')
        return patch.object(self.store,'transaction',lost)

    def test_lost_intent_commit_return_keeps_sending_without_transport(self):
        with self.service() as service:
            review=service.inspect()
            with self.lost_commit(1),self.assertRaisesRegex(OSError,'lost commit'):
                service.send_once(review['snapshot_sha256'],self.config,self.transport)
            self.assertEqual(service.inspect()['state'],'SENDING')
            with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(self.sent,[])

    def test_lost_final_commit_return_keeps_sent_without_second_transport(self):
        with self.service() as service:
            review=service.inspect()
            with self.lost_commit(2),self.assertRaisesRegex(OSError,'lost commit'):
                service.send_once(review['snapshot_sha256'],self.config,self.transport)
            self.assertEqual(service.inspect()['state'],'SENT');self.assertFalse(self.send(service)['attempted'])
        self.assertEqual(len(self.sent),1)

    def test_changed_snapshot_is_rejected_before_transport(self):
        with self.service() as service:
            review=service.inspect();self.mutate_reply(error_code='CHANGED_AFTER_REVIEW');before=self.state()
            with self.assertRaisesRegex(BridgeError,'RESULT_REVIEW_STALE'):
                service.send_once(review['snapshot_sha256'],self.config,self.transport)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_tampered_content_route_or_task_result_cannot_be_delivered(self):
        self.mutate_reply(content='different video',chat_id='other-chat')
        with self.store.transaction() as c:c.execute("UPDATE tasks SET result='different video' WHERE id=?",(self.task_id,))
        before=self.state()
        with self.service() as service,self.assertRaises(BridgeError):self.send(service)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_unknown_earlier_notice_blocks_later_completion_delivery(self):
        previous=next(r for r in self.rows('outbox') if r['id']!=self.reply_id)
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE id=?",(previous['id'],))
        before=self.state()
        with self.service() as service,self.assertRaisesRegex(BridgeError,'PREVIOUS_DELIVERY_REVIEW_REQUIRED'):self.send(service)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_foreign_pending_reply_keeps_original_delivery_offline(self):
        with self.store.transaction() as c:
            self.store.emit(c,'unrelated-reply',self.owner.key(),self.owner.chat_id,'unrelated')
        before=self.state()
        with self.service() as service,self.assertRaisesRegex(BridgeError,'RESULT_DELIVERY_BUSY'):self.send(service)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_concurrent_senders_cannot_publish_two_original_replies(self):
        entered,release=threading.Event(),threading.Event();self.addCleanup(release.set)
        def send(item):
            self.sent.append(item);entered.set()
            if not release.wait(5):raise TimeoutError('synthetic sender wait')
            return True,''
        self.transport.send=send
        with self.service() as service,ThreadPoolExecutor(max_workers=2) as pool:
            review=service.inspect()
            first=pool.submit(service.send_once,review['snapshot_sha256'],self.config,self.transport)
            self.assertTrue(entered.wait(5))
            try:
                second=pool.submit(service.send_once,review['snapshot_sha256'],self.config,self.transport)
                with self.assertRaisesRegex(BridgeError,'RESULT_REVIEW_STALE'):second.result(5)
            finally:release.set()
            self.assertTrue(first.result(5)['delivery_confirmed'])
        self.assertEqual(len(self.sent),1);self.assertEqual(len(self.values('completion')),1)

    def test_owner_change_during_transport_keeps_unconfirmed_intent(self):
        def send(item):
            self.sent.append(item);self.config.allowed.append(dict(self.config.allowed[0]));return True,''
        self.transport.send=send
        with self.service() as service,self.assertRaisesRegex(BridgeError,'TRANSPORT_REQUIRED'):self.send(service)
        self.assertEqual(self.reply()['state'],'SENDING');self.assertEqual(len(self.sent),1)

    def test_lock_loss_during_transport_cannot_mark_completion_reply_sent(self):
        with self.service() as service:
            def send(item):
                self.sent.append(item);service.executor_lock.__exit__(None,None,None);return True,''
            self.transport.send=send
            with self.assertRaises(BridgeError):self.send(service)
        self.assertEqual(self.reply()['state'],'SENDING');self.assertEqual(len(self.sent),1)

    def test_outbox_change_during_transport_does_not_overwrite_evidence(self):
        def send(item):
            self.sent.append(item);self.mutate_reply(error_code='CHANGED_DURING_SEND');return True,''
        self.transport.send=send
        with self.service() as service,self.assertRaisesRegex(BridgeError,'RESULT_REVIEW_STALE'):self.send(service)
        self.assertEqual(self.reply()['state'],'SENDING');self.assertEqual(self.reply()['error_code'],'CHANGED_DURING_SEND')
        self.assertEqual(len(self.sent),1)
