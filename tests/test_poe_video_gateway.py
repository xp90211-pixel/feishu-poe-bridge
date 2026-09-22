"""Owner-only video delivery and shutdown transactions on disposable stores."""
from copy import deepcopy
from dataclasses import replace
import hashlib
import json
import unittest
from unittest.mock import patch

from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_gateway import VideoGateway
from bridge.poe_video_host import VideoHost
from bridge.poe_video_records import record_key, canonical
import test_poe_video_intake as helpers


class VideoGatewayTests(unittest.TestCase):
    rows = helpers.VideoIntakeTests.rows
    values = helpers.VideoIntakeTests.values
    initialize = helpers.VideoIntakeTests.initialize
    event = helpers.VideoIntakeTests.event
    register = helpers.VideoIntakeTests.register
    pending = helpers.VideoIntakeTests.pending
    synthetic_cost = helpers.VideoIntakeTests.synthetic_cost
    state = helpers.VideoIntakeTests.state

    def setUp(self):
        helpers.VideoIntakeTests.setUp(self)
        self.pending(); self.plan_sha = self.values('intake')[0]['plan_sha256']
        self.config = FeishuConfig(self.owner.app_id,'synthetic-secret',self.owner.tenant_key,
            [{key:getattr(self.owner,key) for key in ('app_id','tenant_key','user_id')}])
        self.sent = []
        class Transport:
            def send(_,item): self.sent.append(dict(item)); return True,''
        self.transport = Transport()

    def gateway(self, **changes):
        options = dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,gateway_lock=self.gateway_lock,
                       clock=lambda:self.now)
        options.update(changes)
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            return VideoGateway(self.store,self.owner,self.config,self.transport,executor_lock=executor,**options)

    def consume(self,gateway):
        return gateway.accept(self.event())

    def retire(self,gateway):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor: return gateway.retire(executor)

    def test_default_cost_gate_stops_before_any_grant_or_receipt(self):
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.gateway()
        self.assertEqual(self.state(),before);self.assertEqual(self.sent,[])

    def test_gateway_rejects_another_config_or_changed_intake_hash(self):
        before=self.state()
        self.config=replace(self.config,allowed=[])
        with self.assertRaisesRegex(BridgeError,'CONFIGURATION_INVALID'):self.gateway()
        self.assertEqual(self.state(),before)

    def test_gateway_never_reopens_a_consumed_intake(self):
        with self.synthetic_cost():
            first=self.gateway();self.consume(first)
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'IDLE_INTAKE_REQUIRED'):self.gateway()
            self.assertEqual(self.state(),before)

    def test_original_sdk_source_has_one_delivery_despite_redelivery(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            self.assertTrue(gateway.poll_once());self.assertFalse(gateway.poll_once())
            self.assertTrue(gateway.accept(self.event())['duplicate'])
            self.assertFalse(gateway.poll_once());self.assertEqual(len(self.sent),1)
            self.assertEqual(self.sent[0]['chat_id'],self.owner.chat_id)
            self.assertEqual(self.values('grant')[0]['used'],1)

    def test_delivery_intent_precedes_transport_and_failure_never_resends(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            def failed(item):
                self.assertEqual(self.rows('outbox')[0]['state'],'SENDING')
                self.sent.append(item);raise RuntimeError('synthetic-private-transport-failure')
            self.transport.send=failed
            with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):gateway.poll_once()
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'DELIVERY_REVIEW_REQUIRED'):gateway.poll_once()
            self.assertEqual(self.state(),before);self.assertEqual(len(self.sent),1)
            self.assertEqual(self.rows('outbox')[0]['state'],'DELIVERY_UNKNOWN')
            self.assertEqual(self.rows('outbox')[0]['error_code'],'TRANSPORT_ERROR')

    def test_foreign_pending_delivery_is_rejected_before_any_send(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            with self.store.transaction() as c:self.store.emit(c,'unrelated',self.owner.key(),'other-chat','unrelated')
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'OUTBOX_CHANGED'):gateway.poll_once()
            self.assertEqual(self.state(),before);self.assertEqual(self.sent,[])

    def test_changed_known_delivery_content_is_not_sent(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            with self.store.transaction() as c:c.execute("UPDATE outbox SET content='changed'")
            with self.assertRaisesRegex(BridgeError,'OUTBOX_CHANGED'):gateway.poll_once()
            self.assertEqual(self.sent,[])

    def test_cancelled_poll_never_persists_send_intent(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway);before=self.state()
            self.assertFalse(gateway.poll_once(cancelled=lambda:True))
            self.assertEqual(self.state(),before);self.assertEqual(self.sent,[])

    def test_pending_close_has_no_grant_and_expiry_is_distinct(self):
        with self.synthetic_cost():gateway=self.gateway()
        self.now=200;self.retire(gateway)
        self.assertEqual(self.values('intake')[0]['state'],'EXPIRED')
        self.assertEqual(self.values('grant'),[]);self.assertEqual(self.rows('outbox'),[])

    def test_queued_close_keeps_used_slot_and_cannot_resume(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            self.assertFalse(self.retire(gateway)['automatic_resume'])
            self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')
            self.assertEqual(self.values('grant')[0]['used'],1)
            self.assertEqual(self.values('intake')[0]['state'],'CONSUMED')
            before=self.state();self.retire(gateway);self.assertEqual(self.state(),before)
            self.assertTrue(gateway.poll_once());self.assertTrue(gateway.poll_once());self.assertFalse(gateway.poll_once())

    def test_shutdown_after_claim_has_no_submit_intent(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
                host=VideoHost(self.store,self.owner,executor_lock=executor,clock=lambda:self.now)
                host.claim(self.task_id)
            self.retire(gateway)
            self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')
            self.assertEqual(self.values('execution')[0]['phase'],'CLAIMED')
            self.assertEqual(self.values('grant')[0]['used'],1)

    def test_close_rejects_foreign_outbox_without_partial_job_cancel(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            with self.store.transaction() as c:self.store.emit(c,'unrelated',self.owner.key(),self.owner.chat_id,'other')
            before=self.state()
            with self.assertRaisesRegex(BridgeError,'OUTBOX_CHANGED'):self.retire(gateway)
            self.assertEqual(self.state(),before)

    def test_pending_send_at_shutdown_becomes_unknown_without_transport_call(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            with self.store.transaction() as c:c.execute("UPDATE outbox SET state='SENDING'")
            self.retire(gateway)
            self.assertEqual(len([r for r in self.rows('outbox') if r['state']=='DELIVERY_UNKNOWN']),1)
            self.assertEqual(self.sent,[]);self.assertEqual(self.values('grant')[0]['used'],1)

    def test_retire_rolls_back_if_final_lock_check_fails(self):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway);before=self.state()
            original=gateway.service._lock;calls=0
            def lock():
                nonlocal calls
                calls+=1
                if calls==2:raise BridgeError('SYNTHETIC_GATEWAY_LOCK_LOST')
                return original()
            with patch.object(gateway.service,'_lock',side_effect=lock):
                with self.assertRaisesRegex(BridgeError,'SYNTHETIC_GATEWAY_LOCK_LOST'):self.retire(gateway)
            self.assertEqual(self.state(),before)
