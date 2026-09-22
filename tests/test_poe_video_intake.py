"""One-use source intake in temporary schema7 databases, never live SDK I/O."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_intake import VideoIntakeService, normalize_video_source
from bridge.poe_video_intake_records import build_intake_record
from bridge.poe_video_records import canonical, digest, record_key
import test_poe_video_storage as storage_fixture


class VideoIntakeTests(unittest.TestCase):
    rows = storage_fixture.VideoStorageTests.rows
    values = storage_fixture.VideoStorageTests.values
    initialize = storage_fixture.VideoStorageTests.initialize

    def setUp(self):
        storage_fixture.VideoStorageTests.setUp(self)
        self.initialize();self.now=150
        self.gateway_lock=ProcessLock(self.root/'.local/gateway.lock').__enter__()
        self.addCleanup(self.gateway_lock.__exit__,None,None,None)
        self.intakes=VideoIntakeService(self.store,self.owner,gateway_lock=self.gateway_lock,clock=lambda:self.now)
        self.plan={'id':'3'*32,'task_id':self.task_id,'session_id':self.session_id,'grant_id':self.grant_id,
            'case_id':'d'*32,'case_sha256':'4'*64,'question':'合成小河与树林视频。',
            'budget_points':100,'budget_evidence_sha256':'e'*64,'created':100,'expires':200}

    def event(self, message_id='om_synthetic_video_source'):
        return {'schema':'2.0','header':{'event_id':'event_synthetic_video','event_type':'im.message.receive_v1',
            'app_id':self.owner.app_id,'tenant_key':self.owner.tenant_key,'create_time':'150000'},
            'event':{'sender':{'sender_type':'user','tenant_key':self.owner.tenant_key,
                'sender_id':{'open_id':self.owner.user_id}},
                'message':{'message_id':message_id,'chat_id':self.owner.chat_id,'chat_type':'p2p',
                    'message_type':'text','create_time':150000,'content':json.dumps({'text':self.plan['question']},ensure_ascii=False)}}}

    def register(self, plan=None):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            return self.intakes.register(plan or self.plan,executor_lock=executor)

    def pending(self):
        with patch('bridge.poe_video_intake.require_intake_cost_bound'):
            return self.register()

    @contextmanager
    def synthetic_cost(self):
        # These two test-only substitutions are not a production approval flag.
        def check_intake(intake,*,now):
            self.assertEqual(intake['budget_points'],100);self.assertLess(now,200)
        def check_request(request,grant,*,now):
            self.assertEqual(request['payload']['question'],self.plan['question'])
            self.assertEqual(grant['budget_points'],100);self.assertLess(now,200)
        with patch('bridge.poe_video_intake.require_intake_cost_bound',side_effect=check_intake) as first, \
             patch('bridge.poe_video_service.require_video_cost_bound',side_effect=check_request) as second:
            yield first,second

    def accept(self, payload=None):
        return self.intakes.accept_payload(payload or self.event(),intake_id=self.plan['id'])

    def state(self):
        return {table:self.rows(table) for table in ('meta','tasks','inbound','outbox','poe_text_grants','principals')}

    def consumed(self):
        self.pending()
        with self.synthetic_cost():return self.accept()

    def test_default_intake_cost_gate_refuses_registration_without_any_grant(self):
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.register()
        self.assertEqual(self.state(),before);self.assertEqual(self.values('intake'),[]);self.assertEqual(self.values('grant'),[])

    def test_pending_intake_is_not_a_grant_or_submission_permission(self):
        result=self.pending()
        self.assertFalse(result['source_bound']);self.assertFalse(result['grant_created']);self.assertFalse(result['video_submission_allowed'])
        self.assertEqual(self.values('intake')[0]['state'],'PENDING');self.assertEqual(self.values('grant'),[])
        self.assertEqual(self.rows('inbound'),[]);self.assertEqual(self.rows('outbox'),[])

    def test_no_flags_or_fee_hashes_unlock_consumption(self):
        self.pending();before=self.state()
        with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.accept()
        self.assertEqual(self.state(),before)

    def test_final_request_cost_gate_still_blocks_after_intake_precheck(self):
        self.pending();before=self.state()
        with patch('bridge.poe_video_intake.require_intake_cost_bound'),self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):
            self.accept()
        self.assertEqual(self.state(),before);self.assertEqual(self.values('grant'),[])

    def test_source_binds_once_with_grant_task_receipt_and_outbox_together(self):
        self.pending();old=self.rows('poe_text_grants')
        with self.synthetic_cost() as (intake_check,request_check):result=self.accept()
        self.assertFalse(result['duplicate']);self.assertEqual(intake_check.call_count,2);self.assertEqual(request_check.call_count,2)
        intake=self.values('intake')[0]
        self.assertEqual(intake['state'],'CONSUMED');self.assertEqual(intake['source_message_id'],self.event()['event']['message']['message_id'])
        self.assertEqual(intake['source_event_id'],'event_synthetic_video');self.assertEqual(intake['source_created_at_ms'],150000)
        self.assertEqual(len(self.values('grant')),1);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(len(self.rows('tasks')),1);self.assertEqual(len(self.rows('inbound')),1);self.assertEqual(len(self.rows('outbox')),1)
        self.assertEqual(self.rows('poe_text_grants'),old)

    def test_duplicate_same_source_after_expiry_uses_original_receipt_and_charge(self):
        first=self.consumed();self.now=250;before=self.state()
        duplicate=self.accept()
        self.assertTrue(duplicate['duplicate']);self.assertEqual(first['task_id'],duplicate['task_id']);self.assertEqual(self.state(),before)

    def test_redelivery_header_changes_do_not_replace_original_event_id(self):
        self.consumed();payload=self.event();payload['header']['event_id']='second_delivery_header'
        before=self.state();self.assertTrue(self.accept(payload)['duplicate']);self.assertEqual(self.state(),before)

    def test_second_same_text_message_cannot_reuse_consumed_intake(self):
        self.consumed();before=self.state()
        with self.assertRaisesRegex(BridgeError,'ALREADY_CONSUMED'):self.accept(self.event('om_second_same_text'))
        self.assertEqual(self.state(),before)

    def test_changed_source_timestamp_cannot_masquerade_as_redelivery(self):
        self.consumed();payload=self.event();payload['event']['message']['create_time']=150001;before=self.state()
        with self.assertRaisesRegex(BridgeError,'ALREADY_CONSUMED'):self.accept(payload)
        self.assertEqual(self.state(),before)

    def test_concurrent_duplicate_events_create_only_one_grant_and_task(self):
        self.pending()
        with self.synthetic_cost(),ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.accept(),range(2)))
        self.assertEqual(sorted(x['duplicate'] for x in results),[False,True])
        self.assertEqual(len(self.values('grant')),1);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(len(self.rows('tasks')),1);self.assertEqual(len(self.rows('outbox')),1)

    def test_distinct_messages_racing_for_same_intake_have_one_winner(self):
        self.pending()
        def deliver(mid):
            try:return self.accept(self.event(mid))
            except BridgeError as exc:return exc.code
        with self.synthetic_cost(),ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(deliver,('om_first_candidate','om_second_candidate')))
        self.assertEqual(sum(type(x) is dict for x in results),1);self.assertIn('POE_VIDEO_INTAKE_ALREADY_CONSUMED',results)
        self.assertEqual(len(self.rows('inbound')),1)

    def test_foreign_owner_chat_post_file_and_reply_sources_are_rejected(self):
        self.pending();before=self.state()
        changes=[('message','chat_id','other_chat'),('message','chat_type','group'),('message','message_type','file'),
            ('message','message_type','post'),('message','parent_id','om_parent'),('message','parent_id',True),
            ('message','root_id','om_root'),('message','thread_id','thread'),('message','mentions',[{'id':'someone'}]),
            ('sender','sender_type','app')]
        for part,key,value in changes:
            payload=self.event();payload['event'][part][key]=value
            with self.subTest(key=key,value=value):self.assertFalse(self.accept(payload)['accepted'])
        payload=self.event();payload['event']['sender']['sender_id']['open_id']='other_owner'
        self.assertFalse(self.accept(payload)['accepted']);self.assertEqual(self.state(),before)

    def test_duplicate_content_keys_edits_and_invalid_times_are_rejected(self):
        self.pending();before=self.state()
        for key,value in [('content','{"text":"a","text":"b"}'),('content','{"text":"a","file":"x"}'),
                          ('create_time',True),('create_time','-1'),('create_time','0150000'),('update_time',150001)]:
            payload=self.event();payload['event']['message'][key]=value
            with self.subTest(key=key,value=value):self.assertFalse(self.accept(payload)['accepted'])
        self.assertEqual(self.state(),before)

    def test_sdk_string_or_integer_millisecond_timestamp_normalizes_same_source(self):
        integer=normalize_video_source(self.event(),self.owner)
        payload=self.event();payload['event']['message']['create_time']='150000'
        string=normalize_video_source(payload,self.owner)
        self.assertEqual(integer,string);self.assertEqual(integer.created_at_ms,150000)

    def test_old_or_future_message_cannot_consume_new_pending_intake(self):
        self.pending();before=self.state()
        for timestamp in (99000,150001):
            payload=self.event();payload['event']['message']['create_time']=timestamp
            with self.subTest(timestamp=timestamp),self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'SOURCE_TIME_MISMATCH'):
                self.accept(payload)
        self.assertEqual(self.state(),before)

    def test_expired_intake_does_not_create_an_independent_grant(self):
        self.pending();self.now=200;before=self.state()
        with self.assertRaisesRegex(BridgeError,'INTAKE_EXPIRED'):self.accept()
        self.assertEqual(self.state(),before)

    def test_question_changes_are_rejected_without_partial_source_binding(self):
        self.pending();before=self.state();payload=self.event();payload['event']['message']['content']='{"text":"different"}'
        with self.assertRaisesRegex(BridgeError,'QUESTION_MISMATCH'):self.accept(payload)
        self.assertEqual(self.state(),before)

    def test_failure_after_grant_insert_rolls_back_every_intake_side_effect(self):
        self.pending();before=self.state()
        with self.synthetic_cost(),patch.object(self.intakes.service,'_enqueue_transaction',side_effect=BridgeError('SYNTHETIC_ENQUEUE_FAILED')), \
             self.assertRaisesRegex(BridgeError,'ENQUEUE_FAILED'):self.accept()
        self.assertEqual(self.state(),before)

    def test_expiry_after_outbox_write_rolls_back_grant_job_receipt_and_intake(self):
        self.pending();before=self.state();original=self.store.emit
        def emit(*args,**kwargs):
            result=original(*args,**kwargs);self.now=200;return result
        with self.synthetic_cost(),patch.object(self.store,'emit',side_effect=emit),self.assertRaisesRegex(BridgeError,'EXPIRED_OR_REVOKED'):
            self.accept()
        self.assertEqual(self.state(),before)

    def test_lost_return_after_atomic_commit_is_safe_original_message_redelivery(self):
        self.pending();original=self.store.transaction
        @contextmanager
        def lost_return():
            with original() as c:yield c
            raise BridgeError('SYNTHETIC_COMMITTED_RETURN_LOST')
        with self.synthetic_cost(),patch.object(self.store,'transaction',lost_return),self.assertRaisesRegex(BridgeError,'RETURN_LOST'):
            self.accept()
        self.assertEqual(self.values('intake')[0]['state'],'CONSUMED');before=self.state()
        self.assertTrue(self.accept()['duplicate']);self.assertEqual(self.state(),before)

    def test_unknown_outbox_delivery_does_not_restart_video_generation(self):
        first=self.consumed()
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE id=?",(first['outbox_id'],))
        before=self.state();self.assertTrue(self.accept()['duplicate']);self.assertEqual(self.state(),before)

    def test_only_exact_unconsumed_intake_can_close_without_reusing_its_ids(self):
        result=self.pending();before=self.state()
        with self.assertRaisesRegex(BridgeError,'CLOSURE_MISMATCH'):
            self.intakes.close_pending(self.plan['id'],plan_sha256='f'*64)
        self.assertEqual(self.state(),before)
        closed=self.intakes.close_pending(self.plan['id'],plan_sha256=result['plan_sha256'])
        self.assertEqual(closed['state'],'CANCELLED');self.assertFalse(closed['usage_restored'])
        plan={**self.plan,'id':'5'*32}
        with patch('bridge.poe_video_intake.require_intake_cost_bound'),self.assertRaisesRegex(BridgeError,'ALREADY_REGISTERED'):
            self.register(plan)
        self.assertEqual(self.values('grant'),[])

    def test_consumed_intake_cannot_close_or_reset_its_frozen_source(self):
        self.consumed();intake=self.values('intake')[0];before=self.state()
        with self.assertRaisesRegex(BridgeError,'CLOSURE_MISMATCH'):
            self.intakes.close_pending(intake['id'],plan_sha256=intake['plan_sha256'])
        with self.store.transaction() as c,self.assertRaisesRegex(BridgeError,'ALREADY_CONSUMED'):
            self.records.update(c,'intake',intake,state='CONSUMED',source_event_id='changed')
        self.assertEqual(self.state(),before)

    def test_corrupt_frozen_plan_is_detected_before_any_grant_or_receipt(self):
        self.pending();intake=self.values('intake')[0];intake['question']='tampered'
        with self.store.transaction() as c:c.execute('UPDATE meta SET value=? WHERE key=?',(canonical(intake),record_key('intake',intake)))
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'PLAN_CHANGED'):self.accept()
        self.assertEqual(self.rows('tasks'),[]);self.assertEqual(self.rows('inbound'),[])


if __name__=='__main__':unittest.main()
