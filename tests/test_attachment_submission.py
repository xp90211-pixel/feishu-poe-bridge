from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import replace
import asyncio
import hashlib
import importlib.util
import json
import sqlite3
import sys
import threading
import time
import unittest
from unittest.mock import patch

from bridge.attachment_repository import EXECUTOR
from bridge.attachment_submission import AttachmentSubmissionService
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Incoming, Scope
from bridge.feishu import Gateway
from bridge.store import Store
from test_attachment_repository import RepositoryFixture
from test_m1 import event


def tearDownModule():
    # Importing the optional SDK creates its module loop. This test never starts
    # WebSocket I/O; close that idle loop and its Windows socketpair on exit.
    runtime = sys.modules.get('lark_oapi.ws.client')
    if runtime is not None and not runtime.loop.is_running() and not runtime.loop.is_closed():
        runtime.loop.close()
    asyncio.set_event_loop(None)


class RecordingTransport:
    def __init__(self): self.items, self.fail = [], False
    def send(self, item):
        self.items.append(dict(item))
        if self.fail: raise RuntimeError('synthetic private transport detail')
        return True, 'FEISHU_0'


class SubmissionFixture(RepositoryFixture):
    def setUp(self):
        super().setUp()
        self.submission = AttachmentSubmissionService(self.repo)
        self.transport = RecordingTransport()
        self.gateway = self.gateway_instance()
        self.grant = self.approve()
        self.msg = Incoming(self.scope, 'submit-file', '/files send ' + self.grant, source_kind='text')
        # Historical fixture command receipts are already delivered. Tests only
        # send the new synthetic receipt, never modify the real project DB.
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='SENT'")
        self.original_outbox_ids = {r['id'] for r in self.rows('outbox')}
        self.original_inbound_ids = {r['message_id'] for r in self.rows('inbound')}

    def gateway_instance(self):
        gateway = Gateway(self.store, self.catalog, FeishuConfig('app', 'synthetic', 'tenant', self.allowed),
            self.transport, executor='browser_text', poe_policy=self.policy, parameters_enabled=True,
            attachment_drafts=True, resource_source=self.source)
        gateway.service = self.submission  # Test injection only; production factory stays closed.
        return gateway

    def payload(self, mid='submit-file', text=None):
        return event(text or self.msg.text, 'alice', mid)

    def new_outbox(self): return [r for r in self.rows('outbox') if r['id'] not in self.original_outbox_ids]
    def new_inbound(self): return [r for r in self.rows('inbound') if r['message_id'] not in self.original_inbound_ids]
    def no_task(self):
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.rows('poe_text_jobs'), [])
        self.assertEqual(self.rows('attachment_upload_jobs'), [])
        self.assertIsNone(self.rows('attachment_upload_grants')[0]['consumed_task_id'])
        self.assertEqual(self.used(), 0)


class CallerTransactionTests(SubmissionFixture):
    def test_caller_transaction_is_not_committed_and_outer_rollback_removes_all_effects(self):
        with self.assertRaisesRegex(RuntimeError, 'caller rollback'):
            with self.store.transaction() as c:
                result = self.repo.enqueue_in_transaction(c, self.msg, self.grant)
                self.assertTrue(c.in_transaction)
                self.assertIsNotNone(c.execute('SELECT id FROM tasks WHERE id=?', (result['task_id'],)).fetchone())
                self.assertEqual(self.rows('tasks'), [])
                self.assertEqual(self.used(), 0)
                self.store.emit(c, 'synthetic-caller-receipt', self.scope.key(), self.scope.chat_id, 'synthetic receipt')
                raise RuntimeError('caller rollback')
        self.no_task(); self.assertEqual(self.new_outbox(), []); self.assertEqual(self.new_inbound(), [])

    def test_savepoint_removes_partial_writes_even_if_caller_catches_sql_failure_and_commits(self):
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER synthetic_failure BEFORE UPDATE OF used ON poe_text_grants BEGIN SELECT RAISE(ABORT,'synthetic'); END")
        with self.store.transaction() as c:
            with self.assertRaises(sqlite3.IntegrityError): self.repo.enqueue_in_transaction(c, self.msg, self.grant)
            c.execute("INSERT INTO meta VALUES('synthetic_caller_work','kept')")
        self.no_task(); self.assertEqual(self.new_inbound(), [])
        self.assertTrue(any(r['key'] == 'synthetic_caller_work' for r in self.rows('meta')))

    def test_inactive_foreign_or_foreign_keys_disabled_connections_are_rejected_before_writes(self):
        with closing(self.store.connect()) as c:
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSACTION_REQUIRED'):
                self.repo.enqueue_in_transaction(c, self.msg, self.grant)
            c.execute('PRAGMA foreign_keys=OFF'); c.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSACTION_DATABASE_MISMATCH'):
                self.repo.enqueue_in_transaction(c, self.msg, self.grant)
            c.rollback()
        other = Store(self.root / 'synthetic-other.sqlite3')
        with other.transaction() as c:
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSACTION_DATABASE_MISMATCH'):
                self.repo.enqueue_in_transaction(c, self.msg, self.grant)
        self.no_task()


class GatewaySubmissionTests(SubmissionFixture):
    def test_gateway_normalization_task_snapshot_and_durable_receipt_share_original_route(self):
        result = self.gateway.accept(self.payload())
        self.assertTrue(result['ok']); self.assertFalse(result['duplicate'])
        snapshot = json.loads(self.rows('tasks')[0]['snapshot'])
        self.assertEqual(snapshot['source_message_id'], self.msg.message_id)
        self.assertEqual(snapshot['reply_chat_id'], self.scope.chat_id)
        self.assertEqual(snapshot['upload_grant_id'], self.grant)
        self.assertEqual(snapshot['attachments'][0]['id'], self.file_id)
        self.assertEqual(snapshot['question'], '只回复测试代号。')
        row = self.new_outbox()[0]
        self.assertEqual(row['id'], hashlib.sha256(b'app:submit-file').hexdigest()[:40])
        self.assertEqual((row['scope'], row['chat_id'], row['content']), (self.scope.key(), self.scope.chat_id, result['text']))
        self.assertIn('未提交 Poe', row['content']); self.assertNotIn(self.grant, row['content'])
        self.assertNotIn('request_sha256', result)
        with patch('bridge.feishu.work_once', side_effect=AssertionError('No Poe/mock task execution')):
            self.assertTrue(self.gateway.poll_once()); self.assertFalse(self.gateway.poll_once())
        self.assertEqual(self.new_outbox()[0]['state'], 'SENT')
        self.assertEqual(self.rows('tasks')[0]['state'], 'QUEUED')
        self.assertEqual(self.used(), 1)

    def test_parallel_duplicate_events_create_one_task_charge_receipt_and_outbox(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.gateway.accept(self.payload()), range(4)))
        self.assertEqual(len({r['task_id'] for r in results}), 1)
        self.assertEqual(sum(r['duplicate'] for r in results), 3)
        self.assertEqual(len(self.new_inbound()), 1); self.assertEqual(len(self.new_outbox()), 1)
        self.assertEqual(self.used(), 1)

    def test_parallel_distinct_commands_consume_one_grant_and_record_each_rejection_once(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda n: self.gateway.accept(self.payload(mid='submit-' + str(n))), range(4)))
        self.assertEqual(sum(r['ok'] for r in results), 1)
        self.assertEqual(sum(r.get('code') == 'ATTACHMENT_UPLOAD_GRANT_CONSUMED' for r in results), 3)
        self.assertEqual(len(self.rows('tasks')), 1); self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.new_inbound()), 4); self.assertEqual(len(self.new_outbox()), 4)

    def test_business_rejection_is_durable_and_duplicate_does_not_become_a_later_success(self):
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        first = self.gateway.accept(self.payload()); self.assertFalse(first['ok'])
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=0')
        again = self.gateway.accept(self.payload())
        self.assertEqual(again, {**first, 'duplicate': True})
        self.no_task(); self.assertEqual(len(self.new_outbox()), 1)
        self.assertTrue(self.gateway.accept(self.payload(mid='new-explicit-command'))['ok'])
        self.assertEqual(self.used(), 1)

    def test_late_business_error_rolls_back_task_and_charge_before_saving_failure_receipt(self):
        original = self.repo.enqueue_in_transaction
        def fail(*args):
            original(*args)
            raise BridgeError('synthetic private detail')
        with patch.object(self.repo, 'enqueue_in_transaction', side_effect=fail):
            result = self.gateway.accept(self.payload())
        self.assertEqual(result['code'], 'ATTACHMENT_SUBMISSION_REJECTED')
        self.no_task(); self.assertEqual(len(self.new_outbox()), 1); self.assertEqual(len(self.new_inbound()), 1)
        self.assertNotIn('private', self.new_outbox()[0]['content'])

    def test_cache_read_crossing_authority_deadline_cannot_charge_or_queue(self):
        original = self.repo.read_file
        for index, delay in enumerate((301, 2)):
            with self.subTest(delay=delay):
                clock = [time.time()]
                with self.store.transaction() as c:
                    c.execute('UPDATE attachment_upload_grants SET created=?,expires=?',
                              (clock[0] if delay == 301 else clock[0]-299, clock[0]+(300 if delay == 301 else 1)))
                def slow_read(file_id):
                    data = original(file_id); clock[0] += delay
                    return data
                with patch('bridge.attachment_repository.time.time', side_effect=lambda: clock[0]), \
                     patch.object(self.repo, 'read_file', side_effect=slow_read):
                    result = self.gateway.accept(self.payload(mid='late-read-'+str(index)))
                self.assertFalse(result['ok']); self.no_task()
        self.assertEqual(len(self.new_outbox()), 2)

    def test_unexpected_error_after_enqueue_rolls_back_entire_event_and_redelivery_can_try_once(self):
        original = self.repo.enqueue_in_transaction
        def fail(*args): original(*args); raise RuntimeError('synthetic unexpected error')
        with patch.object(self.repo, 'enqueue_in_transaction', side_effect=fail):
            with self.assertRaises(RuntimeError): self.gateway.accept(self.payload())
        self.no_task(); self.assertEqual(self.new_outbox(), []); self.assertEqual(self.new_inbound(), [])
        self.assertTrue(self.gateway.accept(self.payload())['ok']); self.assertEqual(self.used(), 1)

    def test_sql_failures_at_every_write_stage_roll_back_counts_receipts_and_tasks(self):
        stages = [('INSERT','tasks'), ('INSERT','poe_text_jobs'), ('INSERT','attachment_upload_jobs'),
                  ('UPDATE OF used','poe_text_grants'), ('UPDATE OF consumed_task_id','attachment_upload_grants'),
                  ('INSERT','inbound'), ('UPDATE OF receipt','inbound'), ('INSERT','outbox')]
        for operation, table in stages:
            with self.subTest(stage=(operation, table)):
                with self.store.transaction() as c:
                    c.execute(f"CREATE TRIGGER synthetic_failure BEFORE {operation} ON {table} BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                try:
                    with self.assertRaises(sqlite3.IntegrityError): self.gateway.accept(self.payload())
                    self.no_task(); self.assertEqual(self.new_inbound(), []); self.assertEqual(self.new_outbox(), [])
                finally:
                    with self.store.transaction() as c: c.execute('DROP TRIGGER synthetic_failure')
        self.assertTrue(self.gateway.accept(self.payload())['ok']); self.assertEqual(self.used(), 1)

    def test_queue_and_budget_remain_invisible_to_another_connection_until_outbox_commit(self):
        entered, release = threading.Event(), threading.Event()
        original = self.store.emit
        def blocked(*args):
            original(*args); entered.set()
            if not release.wait(5): raise RuntimeError('synthetic gate timeout')
        with patch.object(self.store, 'emit', side_effect=blocked), ThreadPoolExecutor(max_workers=1) as pool:
            pending = pool.submit(self.gateway.accept, self.payload())
            try:
                self.assertTrue(entered.wait(3)); self.no_task()
                self.assertEqual(self.new_inbound(), []); self.assertEqual(self.new_outbox(), [])
            finally: release.set()
            self.assertTrue(pending.result(timeout=3)['ok'])
        self.assertEqual(self.used(), 1); self.assertEqual(len(self.new_outbox()), 1)

    def test_delivery_unknown_is_never_requeued_or_used_to_create_another_poe_task(self):
        first = self.gateway.accept(self.payload()); self.transport.fail = True
        with self.assertLogs('bridge', level='ERROR'):
            self.assertTrue(self.gateway.poll_once())
        self.assertEqual(self.new_outbox()[0]['state'], 'DELIVERY_UNKNOWN')
        self.assertEqual(self.new_outbox()[0]['error_code'], 'TRANSPORT_ERROR')
        self.assertFalse(self.gateway.poll_once())
        again = self.gateway.accept(self.payload()); self.assertEqual(again['task_id'], first['task_id'])
        self.assertTrue(again['duplicate']); self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.transport.items), 1); self.assertEqual(self.used(), 1)

    def test_restart_sends_existing_pending_receipt_without_recreating_task_or_ordinal(self):
        first = self.gateway.accept(self.payload()); restarted = self.gateway_instance()
        self.assertEqual(restarted.accept(self.payload()), {**first, 'duplicate': True})
        self.assertTrue(restarted.poll_once()); self.assertFalse(restarted.poll_once())
        self.assertEqual(len(self.transport.items), 1); self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('poe_text_jobs')), 1)

    def test_restart_with_sending_receipt_holds_delivery_without_retry_or_refund(self):
        first = self.gateway.accept(self.payload()); self.assertIsNotNone(self.store.claim_delivery())
        self.store.recover_delivery(); restarted = self.gateway_instance()
        self.assertTrue(restarted.accept(self.payload())['duplicate']); self.assertFalse(restarted.poll_once())
        self.assertEqual(self.new_outbox()[0]['state'], 'DELIVERY_UNKNOWN')
        self.assertEqual(self.rows('tasks')[0]['id'], first['task_id']); self.assertEqual(self.used(), 1)

    def test_wrong_owner_chat_or_non_plain_command_cannot_consume_grant_or_create_receipts(self):
        bad = [replace(self.msg, scope=Scope('app','tenant','bob','chat-bob')),
               replace(self.msg, scope=Scope('app','tenant','alice','other-chat')),
               replace(self.msg, source_kind='post'), replace(self.msg, kind='file'),
               replace(self.msg, file_reference=object()), replace(self.msg, reply_to='another-message'),
               replace(self.msg, text=self.msg.text+' '), replace(self.msg, text='/files approve '+self.grant),
               replace(self.msg, text='/files send '+self.grant+'; arbitrary code')]
        for msg in bad:
            with self.subTest(msg_type=msg.kind):
                with self.assertRaises(BridgeError): self.submission.handle(msg)
        self.no_task(); self.assertEqual(self.new_outbox(), []); self.assertEqual(self.new_inbound(), [])

    def test_source_id_conflicts_and_corrupt_receipts_cannot_redirect_or_repeat_work(self):
        self.submission.handle(self.msg)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SOURCE_MESSAGE_REUSED'):
            self.submission.handle(replace(self.msg, text='/files send '+'0'*32))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SOURCE_MESSAGE_REUSED'):
            self.submission.handle(replace(self.msg, message_id='file-batch'))
        with self.store.transaction() as c:
            row = c.execute('SELECT receipt FROM inbound WHERE message_id=?', (self.msg.message_id,)).fetchone()
            receipt = json.loads(row[0]); receipt['text'] = 'synthetic wrong answer'
            c.execute('UPDATE inbound SET receipt=? WHERE message_id=?', (json.dumps(receipt), self.msg.message_id))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_RECEIPT_INVALID'): self.submission.handle(self.msg)
        self.assertEqual(len(self.new_outbox()), 1); self.assertEqual(len(self.rows('tasks')), 1); self.assertEqual(self.used(), 1)

    def test_orphan_or_silently_ignored_outbox_cannot_commit_a_task_without_its_receipt(self):
        with self.store.transaction() as c:
            self.store.emit(c, 'app:submit-file', 'synthetic-other-scope', 'synthetic-other-chat', 'orphan')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SOURCE_MESSAGE_REUSED'): self.submission.handle(self.msg)
        self.no_task(); self.assertEqual(self.new_inbound(), [])
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER synthetic_ignore BEFORE INSERT ON outbox BEGIN SELECT RAISE(IGNORE); END")
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_RECEIPT_INVALID'):
            self.submission.handle(replace(self.msg, message_id='submit-ignored'))
        self.no_task(); self.assertEqual(self.new_inbound(), [])

    def test_real_gateway_factory_still_rejects_preview_executor_and_does_not_route_send(self):
        with self.assertRaisesRegex(BridgeError, 'EXECUTOR_NOT_IMPLEMENTED'):
            Gateway(self.store, self.catalog, self.gateway.config, self.transport, executor=EXECUTOR)
        plain = Gateway(self.store, self.catalog, self.gateway.config, self.transport, executor='browser_text',
            poe_policy=self.policy, parameters_enabled=True, attachment_drafts=True, resource_source=self.source)
        result = plain.accept(self.payload()); self.assertFalse(result['ok']); self.no_task()

    @unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional Feishu SDK required')
    def test_storage_failure_escapes_sdk_callback_as_fixed_error_before_successful_redelivery(self):
        with patch('lark_oapi.JSON.marshal', return_value=json.dumps(self.payload())), \
             patch.object(self.store, 'emit', side_effect=sqlite3.OperationalError('private database detail')):
            with self.assertLogs('bridge', level='ERROR') as logs:
                with self.assertRaisesRegex(RuntimeError, '^BRIDGE_EVENT_FAILURE$'):
                    self.gateway.on_sdk_message(object())
            self.assertNotIn('private', '\n'.join(logs.output))
        self.no_task(); self.assertEqual(self.new_outbox(), []); self.assertEqual(self.new_inbound(), [])
        self.assertTrue(self.gateway.accept(self.payload())['ok']); self.assertEqual(self.used(), 1)


if __name__ == '__main__': unittest.main()
