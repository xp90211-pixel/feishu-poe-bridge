"""Synthetic transaction tests. The real cost verifier remains unavailable."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import hashlib
import unittest
from unittest.mock import Mock, patch

from bridge.domain import BridgeError, Incoming, Scope
from bridge.lock import ProcessLock
from bridge.poe_video_records import canonical, digest
from bridge.poe_video_request import build_video_request
from bridge.poe_video_service import VideoService, video_snapshot
import test_poe_video_storage as storage_fixture


class VideoServiceTests(unittest.TestCase):
    rows = storage_fixture.VideoStorageTests.rows
    values = storage_fixture.VideoStorageTests.values
    initialize = storage_fixture.VideoStorageTests.initialize

    def setUp(self):
        storage_fixture.VideoStorageTests.setUp(self)
        self.now = 150
        self.message = Incoming(self.owner, 'om_synthetic_prompt', '合成小河与树林视频。')
        self.request = self.request_for(self.message)
        self.grant['request_sha256'] = self.request['request_sha256']
        self.initialize()
        with self.store.transaction() as c: self.records.insert(c, 'grant', self.grant)
        self.lock = ProcessLock(self.root / '.local/gateway.lock').__enter__()
        self.addCleanup(self.lock.__exit__, None, None, None)
        self.service = VideoService(self.store, self.owner, gateway_lock=self.lock, clock=lambda: self.now)

    def request_for(self, message, *, task_id=None, session_id=None):
        snapshot = video_snapshot(message.scope, message.message_id, session_id or self.session_id, message.text)
        reference = dict(app_id=message.scope.app_id, tenant_key=message.scope.tenant_key, user_id=message.scope.user_id,
            reply_chat_id=message.scope.chat_id, source_message_id=message.message_id, scope=message.scope.key(),
            task_id=task_id or self.task_id, session_id=session_id or self.session_id, snapshot_sha256=digest(snapshot))
        return build_video_request(reference, message.text, declared_budget_points=100)

    def state(self):
        return {table: self.rows(table) for table in ('meta', 'tasks', 'inbound', 'outbox', 'poe_text_grants', 'principals')}

    def synthetic_cost(self):
        # There is deliberately no runtime constructor flag for this test hook.
        def checked(request, grant, *, now):
            self.assertEqual(request['request_sha256'], self.request['request_sha256'])
            self.assertEqual(grant['budget_points'], 100)
            self.assertGreaterEqual(now, 100)
            self.assertLess(now, 200)
        return patch('bridge.poe_video_service.require_video_cost_bound', side_effect=checked)

    def enqueue(self, message=None, request=None):
        return self.service.enqueue(message or self.message, request or self.request, grant_id=self.grant_id)

    def test_default_cost_gate_blocks_every_real_request_without_business_writes(self):
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.enqueue()
        self.assertEqual(self.state(), before)
        self.assertEqual(self.values('grant')[0]['used'], 0)

    def test_browser_ready_or_budget_verified_flags_cannot_unlock_the_cost_gate(self):
        before = self.state()
        for key in ('ready', 'cost_verified', 'poe_send_enabled'):
            request = {**self.request, key: True}
            with self.subTest(key=key), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                self.enqueue(request=request)
        self.assertEqual(self.state(), before)

    def test_owner_and_source_question_must_match_frozen_request(self):
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'ACCESS_DENIED'):
            self.enqueue(message=Incoming(Scope('app','tenant','other','chat'), self.message.message_id, self.message.text))
        with self.assertRaisesRegex(BridgeError, 'SOURCE_REQUEST_MISMATCH'):
            self.enqueue(message=Incoming(self.owner, self.message.message_id, 'different synthetic question'))
        self.assertEqual(self.state(), before)

    def test_files_replies_commands_and_other_source_types_are_rejected(self):
        for changes in ({'kind':'file'}, {'source_kind':'post'}, {'file_reference':{}}, {'reply_to':'om_other'},
                        {'input_error':'FILE_UNKNOWN'}, {'text':'/settings'}):
            message = Incoming(**{**self.message.__dict__, **changes})
            with self.subTest(changes=changes), self.assertRaisesRegex(BridgeError, 'TEXT_ONLY'):
                self.enqueue(message=message)
        self.assertEqual(self.rows('tasks'), [])

    def test_synthetic_admission_commits_task_slot_receipt_and_queue_notice_together(self):
        with self.synthetic_cost() as cost:
            result = self.enqueue()
        self.assertTrue(result['ok']); self.assertFalse(result['duplicate'])
        self.assertEqual(cost.call_count, 2)
        self.assertEqual(len(self.rows('tasks')), 1)
        self.assertEqual(len(self.rows('inbound')), 1)
        self.assertEqual(len(self.rows('outbox')), 1)
        self.assertEqual(self.values('grant')[0]['used'], 1)
        self.assertEqual(self.values('grant')[0]['consumed_task_id'], self.task_id)
        self.assertEqual(self.values('job')[0]['phase'], 'QUEUED')
        self.assertEqual(self.values('execution'), [])
        self.assertEqual(self.rows('poe_text_grants')[0]['used'], 2)
        self.assertEqual(self.rows('outbox')[0]['chat_id'], self.owner.chat_id)
        self.assertIn('尚未提交', self.rows('outbox')[0]['content'])

    def test_simultaneous_duplicate_events_consume_one_slot_and_emit_one_notice(self):
        with self.synthetic_cost() as cost, ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.enqueue(), range(2)))
        self.assertEqual(sorted(row['duplicate'] for row in results), [False, True])
        self.assertEqual(cost.call_count, 2)
        self.assertEqual(len(self.rows('tasks')), 1); self.assertEqual(len(self.rows('outbox')), 1)
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_duplicate_after_expiry_keeps_original_unknown_delivery_and_usage(self):
        with self.synthetic_cost(): result = self.enqueue()
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE id=?", (result['outbox_id'],))
        self.now = 300; before = self.state()
        # The normal unavailable verifier is restored: replay is a read of the
        # original accepted event, not permission to enqueue or regenerate.
        self.assertTrue(self.enqueue()['duplicate'])
        self.assertEqual(self.state(), before)

    def test_changed_event_cannot_reuse_an_existing_inbound_identity(self):
        with self.synthetic_cost(): self.enqueue()
        before = self.state()
        changed = Incoming(self.owner, self.message.message_id, 'changed synthetic scene')
        with self.assertRaisesRegex(BridgeError, 'INBOUND_CONFLICT'):
            self.enqueue(message=changed, request=self.request_for(changed))
        self.assertEqual(self.state(), before)

    def test_notification_failure_rolls_back_grant_task_job_and_inbound(self):
        before = self.state(); emit = self.store.emit
        def failed(*args):
            emit(*args)
            raise RuntimeError('synthetic outbox failure')
        with self.synthetic_cost(), patch.object(self.store, 'emit', side_effect=failed):
            with self.assertRaisesRegex(RuntimeError, 'synthetic outbox failure'): self.enqueue()
        self.assertEqual(self.state(), before)

    def test_expiry_before_commit_rolls_back_all_prepared_changes(self):
        before = self.state()
        self.service.clock = Mock(side_effect=[150, 201])
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'EXPIRED_OR_REVOKED'): self.enqueue()
        self.assertEqual(self.state(), before)

    def test_gateway_lock_loss_before_commit_rolls_back_the_entire_enqueue(self):
        before = self.state(); emit = self.store.emit
        def lost(*args):
            emit(*args); self.lock.__exit__(None, None, None)
        with self.synthetic_cost(), patch.object(self.store, 'emit', side_effect=lost):
            with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'): self.enqueue()
        self.assertEqual(self.state(), before)

    def test_orphan_queue_outbox_is_not_adopted_even_with_matching_content(self):
        key = 'poe-video-queued-v1:' + self.task_id
        with self.store.transaction() as c:
            self.store.emit(c, key, self.owner.key(), self.owner.chat_id, self.service._queued_text(self.task_id))
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN'")
        before = self.state()
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'OUTBOX_ALREADY_EXISTS'): self.enqueue()
        self.assertEqual(self.state(), before)

    def test_revoked_grant_is_rejected_before_the_cost_verifier(self):
        with self.store.transaction() as c:
            grant = self.records.find(c, 'grant', id=self.grant_id)
            self.records.update(c, 'grant', grant, revoked=True)
        before = self.state()
        with self.synthetic_cost() as cost, self.assertRaisesRegex(BridgeError, 'EXPIRED_OR_REVOKED'): self.enqueue()
        self.assertEqual(cost.call_count, 0); self.assertEqual(self.state(), before)

    def test_queue_does_not_claim_or_skip_older_tasks(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      ('1'*32, self.owner.key(), 'QUEUED', '{}', 90))
        with self.synthetic_cost(): self.enqueue()
        with self.store.transaction() as c:
            rows = c.execute('SELECT id,state FROM tasks ORDER BY created,id').fetchall()
        self.assertEqual([tuple(row) for row in rows], [('1'*32,'QUEUED'), (self.task_id,'QUEUED')])
        self.assertEqual(self.values('execution'), [])

    def test_existing_text_session_cannot_be_reassigned_to_new_video_job(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO poe_text_sessions(id,scope,chat_url,history,created) VALUES(?,?,?,?,?)',
                      (self.session_id, self.owner.key(), None, '[]', 100))
        before = self.state()
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'SESSION_ALREADY_REGISTERED'): self.enqueue()
        self.assertEqual(self.state(), before)

    def test_corrupt_receipt_is_not_returned_as_an_accepted_duplicate(self):
        with self.synthetic_cost(): self.enqueue()
        with self.store.transaction() as c:
            receipt = c.execute('SELECT receipt FROM inbound').fetchone()[0]
            c.execute('UPDATE inbound SET receipt=?', (receipt[:-1]+',"ok":true}',))
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'INBOUND_CONFLICT'): self.enqueue()
        self.assertEqual(self.state(), before)


if __name__ == '__main__':
    unittest.main()
