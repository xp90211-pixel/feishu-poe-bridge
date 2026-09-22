"""Video ledger integration on disposable synthetic schema7 databases only."""
from contextlib import closing
from copy import deepcopy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bridge.attachment_migration import TARGET_CATALOG, catalog_digest, migrate_schema7
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError, Scope
from bridge.lock import ProcessLock
from bridge.owner_text_schema7 import OwnerTextStore7
from bridge.poe_video_records import (LIMITS, MARKER, PREFIX, canonical, check_record, digest, record_key)
from bridge.poe_video_request import BOT_ID, CAPABILITY, build_video_request
from bridge.poe_video_result import VideoStatus
from bridge.poe_video_storage import VideoRecords, initialize_video_storage
from bridge.store import Store


class VideoStorageTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        legacy = Store(self.root / '.local/state.sqlite3')
        self.owner = Scope('app_synthetic', 'tenant_synthetic', 'owner_synthetic', 'chat_synthetic')
        self.task_id, self.session_id, self.grant_id = 'a' * 32, 'b' * 32, 'c' * 32
        with legacy.transaction() as c:
            c.execute('INSERT INTO principals VALUES(?,?,?,?,?,?,?,?,?)',
                (self.owner.key(), self.owner.app_id, self.owner.tenant_key, self.owner.user_id,
                 self.owner.chat_id, 'mock-a', self.session_id, '{}', 1))
            c.execute('INSERT INTO poe_text_grants VALUES(?,?,?,?,?)', ('old-text', 'old-hash', self.owner.key(), 3, 2))
        with ProcessLock(self.root / '.local/gateway.lock') as gateway, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor, legacy.transaction() as c:
            migrate_schema7(c, gateway_lock=gateway, executor_lock=executor)
        self.store = AttachmentStore7(legacy.path)
        self.records = VideoRecords(self.store, self.owner)
        self.snapshot = {'mode': 'poe_owner_video', 'capability': CAPABILITY, 'bot': {'id': BOT_ID},
            'attachments': [], 'session_id': self.session_id, 'reply_chat_id': self.owner.chat_id,
            'source_message_id': 'om_synthetic_prompt', 'question': '合成小河与树林视频。'}
        reference = dict(app_id=self.owner.app_id, tenant_key=self.owner.tenant_key, user_id=self.owner.user_id,
            reply_chat_id=self.owner.chat_id, source_message_id=self.snapshot['source_message_id'],
            scope=self.owner.key(), task_id=self.task_id, session_id=self.session_id, snapshot_sha256=digest(self.snapshot))
        self.request = build_video_request(reference, self.snapshot['question'], declared_budget_points=100)
        self.grant = {'id': self.grant_id, 'scope': self.owner.key(), 'case_id': 'd' * 32,
            'request_sha256': self.request['request_sha256'], 'max_messages': 1, 'used': 0,
            'consumed_task_id': None, 'budget_points': 100, 'budget_evidence_sha256': 'e' * 64,
            'created': 100, 'expires': 200, 'revoked': False}

    def initialize(self, owner=None):
        with ProcessLock(self.root / '.local/gateway.lock') as gateway, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            return initialize_video_storage(self.store, owner or self.owner,
                                            gateway_lock=gateway, executor_lock=executor)

    def rows(self, table):
        assert table in ('meta', 'tasks', 'outbox', 'inbound', 'principals', 'poe_text_grants', 'poe_execution')
        with closing(self.store.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY 1')]

    def values(self, kind):
        with self.store.transaction() as c:
            return self.records.all(c, kind)

    def prepared(self):
        self.initialize()
        with self.store.transaction() as c:
            grant = self.records.insert(c, 'grant', self.grant)
            self.records.update(c, 'grant', grant, used=1, consumed_task_id=self.task_id)
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      (self.task_id, self.owner.key(), 'QUEUED', canonical(self.snapshot), 100))
            job = self.records.insert(c, 'job', {'task_id': self.task_id, 'scope': self.owner.key(),
                'session_id': self.session_id, 'grant_id': self.grant_id, 'request': self.request,
                'phase': 'QUEUED', 'notice_status': None, 'first_error': None, 'created': 100, 'updated': 100})
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=200 WHERE id=?", ('f' * 32, self.task_id))
            self.records.update(c, 'job', job, phase='PREPARED', updated=110)
            self.records.insert(c, 'execution', {'task_id': self.task_id, 'scope': self.owner.key(),
                'request_sha256': self.request['request_sha256'], 'phase': 'PREPARED', 'tab_id': 17,
                'document_id': 'synthetic-document', 'lease_token': 'f' * 32, 'observe_until': 200,
                'permit_sha256': None, 'chat_url': None, 'user_message_id': None, 'prepared_at': 110,
                'claimed_at': 100, 'submit_intent_at': None, 'submitted_at': None, 'observation_count': 0, 'updated': 110})

    def review(self, *, submitted=False):
        self.prepared()
        with self.store.transaction() as c:
            execution = self.records.find(c, 'execution', task_id=self.task_id)
            execution = self.records.update(c, 'execution', execution, phase='SUBMIT_INTENT',
                                            permit_sha256='1' * 64, submit_intent_at=120, updated=120)
            job = self.records.require_job(c, self.task_id)
            job = self.records.update(c, 'job', job, phase='SUBMIT_INTENT', updated=120)
            if submitted:
                self.records.update(c, 'execution', execution, phase='SUBMITTED', submitted_at=130, updated=130,
                    chat_url='https://poe.com/chat/SyntheticOmni01', user_message_id='message-501')
                job = self.records.update(c, 'job', job, phase='SUBMITTED', updated=130)
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (self.task_id,))
            self.records.update(c, 'job', job, phase='NEEDS_REVIEW', first_error='POE_VIDEO_INTERRUPTED', updated=140)
            self.records.emit_status(c, self.task_id, VideoStatus.NEEDS_REVIEW, now=145)

    def review_snapshot(self, c):
        return {'job': self.records.require_job(c, self.task_id),
                'execution': self.records.find(c, 'execution', task_id=self.task_id),
                'grant': self.records.find(c, 'grant', id=self.grant_id)}

    def test_construction_never_initializes_and_legacy_store_cannot_write_video_namespace(self):
        before = self.rows('meta')
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'STORAGE_REQUIRED'):
            self.records.validate(c)
        self.assertEqual(self.rows('meta'), before)
        legacy = Store(self.root / 'legacy.sqlite3')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_REQUIRED'):
            VideoRecords(legacy, self.owner)

    def test_initialization_requires_both_locks_and_the_registered_owner(self):
        with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
            initialize_video_storage(self.store, self.owner)
        with self.assertRaisesRegex(BridgeError, 'ACCESS_DENIED'):
            self.initialize(Scope('app_synthetic', 'tenant_synthetic', 'other_owner', 'chat_synthetic'))
        self.assertFalse(any(row['key'].startswith(PREFIX) for row in self.rows('meta')))

    def test_explicit_idempotent_initialization_preserves_catalog_and_legacy_rows(self):
        before = {table: self.rows(table) for table in ('tasks', 'inbound', 'outbox', 'principals', 'poe_text_grants')}
        self.assertTrue(self.initialize()['changed'])
        meta = self.rows('meta')
        result = self.initialize()
        self.assertFalse(result['changed']); self.assertFalse(result['video_submission_allowed'])
        self.assertEqual(self.rows('meta'), meta)
        self.assertEqual(before, {table: self.rows(table) for table in before})
        with closing(self.store.connect()) as c:
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)

    def test_initialization_refuses_pending_business_work(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      (self.task_id, self.owner.key(), 'QUEUED', '{}', 100))
        with self.assertRaisesRegex(BridgeError, 'REQUIRES_IDLE'): self.initialize()
        self.assertFalse(any(row['key'] == MARKER for row in self.rows('meta')))

    def test_unrecognized_namespace_and_foreign_marker_are_never_adopted(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO meta VALUES(?,?)', (PREFIX + 'unknown', '{}'))
        with self.assertRaisesRegex(BridgeError, 'STORAGE_CHANGED'): self.initialize()

    def test_reads_require_original_database_transaction_and_reject_attached_database(self):
        self.initialize()
        with closing(self.store.connect()) as c, self.assertRaisesRegex(BridgeError, 'TRANSACTION_REQUIRED'):
            self.records.emit_status(c, self.task_id, VideoStatus.NOT_SUBMITTED, now=110)
        with self.store.transaction() as c:
            c.execute("ATTACH DATABASE ':memory:' AS other")
            with self.assertRaisesRegex(BridgeError, 'DATABASE_MISMATCH'): self.records.validate(c)

    def test_records_are_detached_and_unknown_fields_or_nonfinite_values_are_rejected(self):
        self.initialize()
        for changes in ({'unexpected': True}, {'max_messages': True}, {'budget_points': float('inf')},
                        {'created': float('nan')}, {'scope': 'other'}, {'used': 1}, {'id': 'x' * 33}):
            with self.subTest(changes=changes), self.store.transaction() as c, self.assertRaises(BridgeError):
                self.records.insert(c, 'grant', {**self.grant, **changes})
        with self.store.transaction() as c:
            saved = self.records.insert(c, 'grant', self.grant)
            saved['budget_points'] = 999
        self.assertEqual(self.values('grant')[0]['budget_points'], 100)

    def test_corruption_in_another_kind_is_detected_before_a_targeted_read(self):
        self.initialize()
        with self.store.transaction() as c:
            c.execute('INSERT INTO meta VALUES(?,?)', (PREFIX + 'review:' + '2' * 64, '{"x":1}'))
        with self.store.transaction() as c, self.assertRaises(BridgeError):
            self.records.find(c, 'grant', id=self.grant_id)

    def test_oversized_storage_and_nested_request_are_rejected_without_outbox(self):
        self.initialize()
        with self.store.transaction() as c:
            c.execute('INSERT INTO meta VALUES(?,?)', (record_key('grant', self.grant), ' ' * 32769))
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'RECORD_INVALID'):
            self.records.validate(c)
        self.assertEqual(self.rows('outbox'), [])

    def test_record_count_limit_and_duplicate_case_do_not_overwrite_original_grant(self):
        self.initialize()
        with self.store.transaction() as c: self.records.insert(c, 'grant', self.grant)
        other = {**self.grant, 'id': '2' * 32}
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'ALREADY_REGISTERED'):
            self.records.insert(c, 'grant', other)
        other.update(case_id='3' * 32, request_sha256='4' * 64)
        with patch.dict(LIMITS, grant=1), self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'RECORD_LIMIT'):
            self.records.insert(c, 'grant', other)
        self.assertEqual(self.values('grant'), [self.grant])

    def test_used_slot_cannot_be_refunded_or_reassigned_and_old_text_usage_is_unchanged(self):
        self.prepared()
        with self.store.transaction() as c:
            grant = self.records.find(c, 'grant', id=self.grant_id)
            for changes in ({'used': 0, 'consumed_task_id': None}, {'consumed_task_id': '2' * 32}):
                with self.assertRaisesRegex(BridgeError, 'CANNOT_RESET'): self.records.update(c, 'grant', grant, **changes)
        self.assertEqual(self.rows('poe_text_grants')[0]['used'], 2)
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_revoked_declaration_cannot_be_consumed_or_reenabled(self):
        self.initialize()
        with self.store.transaction() as c:
            grant = self.records.insert(c, 'grant', self.grant)
            grant = self.records.update(c, 'grant', grant, revoked=True)
            with self.assertRaisesRegex(BridgeError, 'GRANT_REVOKED'):
                self.records.update(c, 'grant', grant, used=1, consumed_task_id=self.task_id)
            with self.assertRaisesRegex(BridgeError, 'CANNOT_RESET'):
                self.records.update(c, 'grant', grant, revoked=False)

    def test_request_binding_and_grant_fields_are_immutable(self):
        self.prepared()
        with self.store.transaction() as c:
            job = self.records.require_job(c, self.task_id)
            with self.assertRaisesRegex(BridgeError, 'IMMUTABLE'):
                self.records.update(c, 'job', job, request=deepcopy(self.request))
            grant = self.records.find(c, 'grant', id=self.grant_id)
            with self.assertRaisesRegex(BridgeError, 'IMMUTABLE'):
                self.records.update(c, 'grant', grant, expires=300)

    def test_changed_task_snapshot_or_cross_type_job_is_rejected(self):
        self.prepared()
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', ('{}', self.task_id))
            with self.assertRaisesRegex(BridgeError, 'TASK_MISMATCH'):
                self.records.require_job(c, self.task_id)
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (canonical(self.snapshot), self.task_id))
            c.execute('INSERT INTO poe_execution(task_id,phase,updated) VALUES(?,?,?)', (self.task_id, 'PREPARED', 110))
            with self.assertRaisesRegex(BridgeError, 'TYPE_MISMATCH'):
                self.records.require_job(c, self.task_id)

    def test_text_claim_cannot_consume_video_task_or_skip_it_in_fifo(self):
        self.prepared()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='QUEUED' WHERE id=?", (self.task_id,))
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      ('2' * 32, self.owner.key(), 'QUEUED', '{}', 120))
        text = OwnerTextStore7(self.store.path, task_validator=lambda c, task: self.fail('video reached text validator'))
        before = self.rows('tasks')
        with self.assertRaisesRegex(BridgeError, 'TEXT_TASK_TYPE_REQUIRED'):
            text.claim(validator=lambda c: None)
        self.assertEqual(self.rows('tasks'), before)

    def test_execution_cannot_skip_intent_or_change_original_document_and_permit(self):
        self.prepared()
        with self.store.transaction() as c:
            execution = self.records.find(c, 'execution', task_id=self.task_id)
            with self.assertRaisesRegex(BridgeError, 'TRANSITION_REJECTED'):
                self.records.update(c, 'execution', execution, phase='SUBMITTED', permit_sha256='1' * 64,
                    submit_intent_at=120, submitted_at=130, chat_url='https://poe.com/chat/SyntheticOmni01',
                    user_message_id='message-501', updated=130)
            with self.assertRaisesRegex(BridgeError, 'IMMUTABLE'):
                self.records.update(c, 'execution', execution, document_id='other-document')
            execution = self.records.update(c, 'execution', execution, phase='SUBMIT_INTENT',
                permit_sha256='1' * 64, submit_intent_at=120, updated=120)
            with self.assertRaisesRegex(BridgeError, 'ORIGINAL_EVIDENCE_REQUIRED'):
                self.records.update(c, 'execution', execution, permit_sha256='2' * 64, updated=125)

    def test_valid_request_and_budget_reference_cannot_manufacture_success(self):
        self.prepared()
        with self.store.transaction() as c:
            job = self.records.require_job(c, self.task_id)
            with self.assertRaises(BridgeError): self.records.update(c, 'job', job, phase='SUCCEEDED', updated=120)
            with self.assertRaises(BridgeError): self.records.emit_status(c, self.task_id, 'COMPLETED', now=120)
        self.assertEqual(self.rows('outbox'), [])

    def test_notice_and_original_chat_outbox_are_created_once_across_reopen(self):
        self.prepared()
        with self.store.transaction() as c:
            first = self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
        self.records = VideoRecords(AttachmentStore7(self.store.path), self.owner)
        with self.records.store.transaction() as c:
            second = self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=125)
        self.assertTrue(first['changed']); self.assertFalse(second['changed'])
        self.assertEqual(first['outbox_id'], second['outbox_id'])
        self.assertEqual(len(self.values('notice')), 1)
        outbox = self.rows('outbox'); self.assertEqual(len(outbox), 1)
        self.assertEqual(outbox[0]['chat_id'], self.owner.chat_id)
        self.assertIn('单次总费用上限未确认', outbox[0]['content'])
        self.assertFalse(first['video_submission_allowed'])

    def test_unknown_delivery_stays_unknown_without_new_notice_or_quota(self):
        self.prepared()
        with self.store.transaction() as c:
            result = self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN',error_code='SYNTHETIC_TIMEOUT' WHERE id=?", (result['outbox_id'],))
        before = {table: self.rows(table) for table in ('meta', 'tasks', 'outbox', 'poe_text_grants')}
        with self.store.transaction() as c:
            self.assertFalse(self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=130)['changed'])
        self.assertEqual(before, {table: self.rows(table) for table in before})

    def test_notification_failure_rolls_back_even_if_caller_catches_inside_transaction(self):
        self.prepared()
        before = {table: self.rows(table) for table in ('meta', 'tasks', 'outbox')}
        emit = self.store.emit
        def fail_after_insert(*args):
            emit(*args)
            raise RuntimeError('synthetic persistence interruption')
        with self.store.transaction() as c, patch.object(self.store, 'emit', side_effect=fail_after_insert):
            with self.assertRaisesRegex(RuntimeError, 'synthetic persistence interruption'):
                self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
        self.assertEqual(before, {table: self.rows(table) for table in before})

    def test_outer_transaction_rollback_removes_notification_with_its_status(self):
        self.prepared()
        before = self.rows('meta')
        with self.assertRaises(RuntimeError), self.store.transaction() as c:
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            raise RuntimeError('synthetic outer rollback')
        self.assertEqual(self.rows('meta'), before); self.assertEqual(self.rows('outbox'), [])

    def test_existing_outbox_id_with_another_target_is_not_adopted(self):
        self.prepared()
        import hashlib
        key = 'poe-video-status-v1:' + self.task_id + ':COST_UNCONFIRMED'
        with self.store.transaction() as c:
            c.execute('INSERT INTO outbox(id,scope,chat_id,content,created) VALUES(?,?,?,?,?)',
                      (hashlib.sha256(key.encode()).hexdigest()[:40], self.owner.key(), 'other_chat', 'synthetic', 100))
        before = self.rows('meta')
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'OUTBOX_MISMATCH'):
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
        self.assertEqual(self.rows('meta'), before); self.assertEqual(len(self.rows('outbox')), 1)

    def test_review_notice_uses_persisted_original_page_without_claiming_completion(self):
        self.review(submitted=True)
        text = self.rows('outbox')[0]['content']
        self.assertIn('https://poe.com/chat/SyntheticOmni01', text)
        self.assertIn('视频结果尚未核验', text)
        self.assertNotIn('视频已完成', text)
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMITTED')

    def test_close_without_retry_preserves_original_intent_grant_and_error(self):
        self.review()
        execution, grant = self.values('execution'), self.values('grant')
        with self.store.transaction() as c:
            snapshot = self.review_snapshot(c)
            result = self.records.close_without_retry(c, self.task_id, operator=self.owner,
                reason='合成未确认关闭，不重新生成。', expected_snapshot_sha256=digest(snapshot), now=150)
        self.assertEqual(result['state'], 'CLOSED_UNCONFIRMED')
        self.assertFalse(result['resubmitted']); self.assertFalse(result['usage_restored'])
        self.assertEqual(self.values('execution'), execution); self.assertEqual(self.values('grant'), grant)
        self.assertEqual(self.values('job')[0]['first_error'], 'POE_VIDEO_INTERRUPTED')
        self.assertEqual(self.values('review')[0]['snapshot'], snapshot)
        self.assertEqual(self.rows('tasks')[0]['state'], 'CLOSED_UNCONFIRMED')
        self.assertIsNone(self.rows('tasks')[0]['result'])
        with self.store.transaction() as c, self.assertRaises(BridgeError):
            self.records.update(c, 'job', self.records.find(c, 'job', task_id=self.task_id), phase='QUEUED', updated=160)

    def test_stale_or_wrong_owner_review_cannot_close_any_task(self):
        self.review(submitted=True)
        before = {table: self.rows(table) for table in ('meta', 'tasks', 'outbox')}
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError, 'SNAPSHOT_CHANGED'):
                self.records.close_without_retry(c, self.task_id, operator=self.owner, reason='synthetic',
                                                  expected_snapshot_sha256='0' * 64, now=150)
            with self.assertRaisesRegex(BridgeError, 'ACCESS_DENIED'):
                self.records.close_without_retry(c, self.task_id, operator=Scope('other','tenant','user','chat'),
                    reason='synthetic', expected_snapshot_sha256=digest(self.review_snapshot(c)), now=150)
        self.assertEqual(before, {table: self.rows(table) for table in before})

    def test_close_failure_rolls_back_task_review_and_new_notice_as_one_unit(self):
        self.review()
        before = {table: self.rows(table) for table in ('meta', 'tasks', 'outbox')}
        with self.store.transaction() as c:
            fingerprint = digest(self.review_snapshot(c))
            with patch.object(self.store, 'emit', side_effect=RuntimeError('synthetic close failure')):
                with self.assertRaisesRegex(RuntimeError, 'synthetic close failure'):
                    self.records.close_without_retry(c, self.task_id, operator=self.owner, reason='synthetic',
                                                      expected_snapshot_sha256=fingerprint, now=150)
        self.assertEqual(before, {table: self.rows(table) for table in before})

    def test_duplicate_json_members_do_not_become_a_valid_grant_on_read(self):
        self.initialize()
        raw = canonical(self.grant)
        raw = raw[:-1] + ',"used":0}'
        with self.store.transaction() as c:
            c.execute('INSERT INTO meta VALUES(?,?)', (record_key('grant', self.grant), raw))
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'RECORD_INVALID'):
            self.records.find(c, 'grant', id=self.grant_id)

    def test_changed_marker_or_principal_cannot_be_used_after_reopen(self):
        self.initialize()
        marker = next(row['value'] for row in self.rows('meta') if row['key'] == MARKER)
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?', ('x' * 32769, MARKER))
            with self.assertRaisesRegex(BridgeError, 'STORAGE_REQUIRED'): self.records.validate(c)
            c.execute('UPDATE meta SET value=? WHERE key=?', (marker, MARKER))
            c.execute('UPDATE principals SET chat_id=? WHERE scope=?', ('different_chat', self.owner.key()))
            with self.assertRaisesRegex(BridgeError, 'ACCESS_DENIED'): self.records.validate(c)

    def test_changed_notice_content_is_rejected_even_if_outbox_was_changed_to_match(self):
        self.prepared()
        with self.store.transaction() as c:
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            notice = self.records.find(c, 'notice', task_id=self.task_id, status='COST_UNCONFIRMED')
            notice['content'] = '合成损坏记录：视频已完成。'
            c.execute('UPDATE meta SET value=? WHERE key=?', (canonical(notice), record_key('notice', notice)))
            c.execute('UPDATE outbox SET content=? WHERE id=?', (notice['content'], notice['outbox_id']))
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'NOTICE_RECORD_CHANGED'):
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=125)
        self.assertEqual(len(self.rows('outbox')), 1)

    def test_missing_previous_notice_is_not_recreated_or_resent(self):
        self.prepared()
        with self.store.transaction() as c:
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            key = record_key('notice', {'task_id': self.task_id, 'status': 'COST_UNCONFIRMED'})
            c.execute('DELETE FROM meta WHERE key=?', (key,))
        before = {table: self.rows(table) for table in ('meta', 'tasks', 'outbox')}
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'NOTICE_RECORD_REQUIRED'):
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=125)
        self.assertEqual(before, {table: self.rows(table) for table in before})

    def test_notice_status_cannot_regress_even_when_task_phase_is_unchanged(self):
        self.prepared()
        with self.store.transaction() as c:
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            job = self.records.require_job(c, self.task_id)
            for status in (None, 'NOT_SUBMITTED'):
                with self.assertRaisesRegex(BridgeError, 'NOTICE_TRANSITION_REJECTED'):
                    self.records.update(c, 'job', job, notice_status=status, updated=125)

    def test_known_text_conversation_ownership_blocks_video_reference_binding(self):
        self.prepared()
        with self.store.transaction() as c:
            execution = self.records.find(c, 'execution', task_id=self.task_id)
            execution = self.records.update(c, 'execution', execution, phase='SUBMIT_INTENT',
                                            permit_sha256='1' * 64, submit_intent_at=120, updated=120)
            c.execute('INSERT INTO poe_text_sessions(id,scope,chat_url,history,created) VALUES(?,?,?,?,?)',
                      ('legacy-session', self.owner.key(), 'https://poe.com/chat/SyntheticOmni01', '[]', 100))
            with self.assertRaisesRegex(BridgeError, 'PAGE_OWNERSHIP_CONFLICT'):
                self.records.update(c, 'execution', execution, phase='SUBMITTED', submitted_at=130, updated=130,
                    chat_url='https://poe.com/chat/SyntheticOmni01', user_message_id='message-501')
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMIT_INTENT')

    def test_other_video_job_cannot_claim_existing_page_or_question_id(self):
        self.review(submitted=True)
        original = self.values('execution')[0]
        with self.store.transaction() as c:
            for changes in ({'chat_url': original['chat_url'], 'user_message_id': 'message-502'},
                            {'chat_url': 'https://poe.com/chat/SyntheticOmni02', 'user_message_id': original['user_message_id']}):
                duplicate = {**original, **changes, 'task_id': '2' * 32}
                with self.assertRaisesRegex(BridgeError, 'PAGE_OWNERSHIP_CONFLICT'):
                    self.records._execution_binding(c, duplicate)

    def test_nested_request_mutation_and_reply_target_change_fail_before_status_creation(self):
        self.prepared()
        with self.store.transaction() as c:
            job = self.records.require_job(c, self.task_id)
            job['request']['payload']['question'] = 'changed synthetic question'
            with self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                check_record('job', job, self.owner)
            task = {**self.snapshot, 'reply_chat_id': 'other_chat'}
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (canonical(task), self.task_id))
            with self.assertRaisesRegex(BridgeError, 'TASK_MISMATCH'):
                self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
        self.assertEqual(self.rows('outbox'), [])

    def test_compare_and_replace_keeps_frozen_numeric_encoding(self):
        self.initialize()
        with self.store.transaction() as c:
            grant = self.records.insert(c, 'grant', self.grant)
            changed = {**grant, 'budget_points': 100.0}
            with self.assertRaisesRegex(BridgeError, 'RECORD_STALE'):
                self.records.update(c, 'grant', changed, revoked=True)
        self.assertEqual(type(self.values('grant')[0]['budget_points']), int)
        self.assertFalse(self.values('grant')[0]['revoked'])

    def test_existing_card_namespace_and_video_records_preserve_each_other(self):
        from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
        with ProcessLock(self.root / '.local/gateway.lock') as gateway, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store, self.owner, gateway_lock=gateway, executor_lock=executor)
        before = [row for row in self.rows('meta') if not row['key'].startswith(PREFIX)]
        self.prepared()
        with self.store.transaction() as c:
            self.records.emit_status(c, self.task_id, VideoStatus.COST_UNCONFIRMED, now=120)
            CardGatewayRecords(self.store, self.owner).validate(c)
            self.records.validate(c)
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)
        self.assertEqual([row for row in self.rows('meta') if not row['key'].startswith(PREFIX)], before)


if __name__ == '__main__':
    unittest.main()
