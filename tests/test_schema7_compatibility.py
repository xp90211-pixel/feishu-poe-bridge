from contextlib import closing
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError, Incoming
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.operations import database_report, reconcile, review_list
from bridge.owner_text_schema7 import OwnerTextHost7
from bridge.poe_text import BOT, OwnerTextHost, OwnerTextService, text_status
from bridge.poe_text_review import reconcile_text_answer
from test_attachment_migration import MigrationFixture
from test_attachment_schema7 import Schema7Fixture


class UntypedStoreTests(Schema7Fixture):
    def test_generic_claim_cannot_lease_an_attachment_task_before_checking_its_type(self):
        self.enqueue()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED'):
            self.store.claim()
        self.assert_preserved('QUEUED')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'QUEUED')

    def test_generic_completion_hold_recovery_and_task_review_cannot_split_attachment_state(self):
        self.enqueue()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='RUNNING',lease=?,lease_until=? WHERE id=?",
                      ('f'*32, time.time()+180, self.task_id))
        operations = [('finish', lambda: self.store.finish(self.task_id, 'f'*32, 'synthetic unproved answer')),
                      ('hold', lambda: self.store.hold_for_review(self.task_id, 'f'*32)),
                      ('recover', self.store.recover_execution),
                      ('review', lambda: self.store.resolve_review('task', self.task_id, 'close-without-retry'))]
        for name, operation in operations:
            with self.subTest(operation=name), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED'):
                operation()
        self.assert_preserved('RUNNING')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'QUEUED')


class TypedTextFixture(MigrationFixture):
    def setUp(self):
        super().setUp(); self.migrate()
        self.store = AttachmentStore7(self.store.path)
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy)
        self.store.set_health({**self.health, 'heartbeat':time.time()})
        self.host = OwnerTextHost7(self.root); self.addCleanup(self.host.close)
        self.seq = 0; self.session = None; self.run_id = None; self.job = None

    def rows(self, table):
        with closing(self.store.connect()) as c: return [dict(row) for row in c.execute('SELECT * FROM '+table)]

    def image(self):
        with closing(self.store.connect()) as c:
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
            return {table:[tuple(row) for row in c.execute('SELECT rowid,* FROM '+table+' ORDER BY rowid')] for table in tables}

    def paused_proof(self):
        self.claim('schema7 followup'); self.prepare(); self.intent(); self.submit()
        self.call('fail', task_id=self.job['task_id'], lease=self.job['lease'], code='POE_QUESTION_ID_CHANGED')
        self.host.close()
        prior = self.job['history'][0]
        def msg(mid, role, text):
            return {'id':mid, 'role':role, 'complete':True, 'text':text, 'copy':True, 'follow':role=='assistant'}
        now = time.time()
        page = {'observed_at':now-2, 'tab_id':10, 'url':self.chat, 'bot':BOT, 'draft_empty':True, 'messages':[
            msg(prior['user_message_id'], 'user', 'synthetic migration question'),
            msg(prior['assistant_message_id'], 'assistant', 'synthetic migration answer'),
            msg('message-999', 'user', 'schema7 followup'), msg('message-1000', 'assistant', 'synthetic final answer')]}
        self.proof_path = self.root/'.local/schema7-observed.json'
        self.proof_path.write_text(json.dumps({'v':1,'source':'operator_read_only_poe_dom',
            'pages':[page,{**page,'observed_at':now}]}, ensure_ascii=False), encoding='utf-8')


class LegacyEntryTests(TypedTextFixture):
    def test_default_host_and_generic_reconcile_reject7_without_downgrade_or_leaking_locks(self):
        before = self.image(); host = OwnerTextHost(self.root)
        try:
            with self.assertRaisesRegex(BridgeError, 'SCHEMA_VERSION_MISMATCH'):
                host.respond(self.request('hello'))
        finally: host.close()
        with self.assertRaisesRegex(BridgeError, 'SCHEMA_VERSION_MISMATCH'): reconcile(self.root)
        with ProcessLock(self.root/'.local/gateway.lock'), ProcessLock(self.root/'.local/browser-executor.lock'): pass
        self.assertEqual(self.image(), before)

    def test_existing_readonly_status_database_report_and_review_list_work_without_data_writes(self):
        self.claim('pending synthetic text'); self.host.close()
        before = self.image()
        status = text_status(self.root); report = database_report(self.root/'.local/state.sqlite3'); review = review_list(self.root)
        self.assertTrue(status['ok']); self.assertEqual(status['used_messages'], 2)
        self.assertEqual(status['remaining_messages'], self.budget-2)
        self.assertEqual(report['tasks'], {'SUCCEEDED':1, 'NEEDS_REVIEW':1})
        self.assertEqual([row['id'] for row in review['tasks']], [self.job['task_id']])
        for value in ('alice', 'chat-alice', 'pending synthetic text', self.policy['grant_id']):
            self.assertNotIn(value, json.dumps([status, report, review]))
        self.assertEqual(self.image(), before)

    def test_default_answer_reconcile_rejects7_but_injected_store_keeps_original_proof_rules(self):
        self.paused_proof(); before = self.image()
        with self.assertRaisesRegex(BridgeError, 'SCHEMA_VERSION_MISMATCH'):
            reconcile_text_answer(self.root, self.job['task_id'], self.proof_path, confirmed=True)
        self.assertEqual(self.image(), before)
        # This demonstrates the remaining factory boundary. No production
        # review entry or local approval behavior is changed by the test.
        with patch('bridge.poe_text_review.Store', lambda path: AttachmentStore7(path)):
            with self.assertRaisesRegex(BridgeError, 'CONFIRMATION_REQUIRED'):
                reconcile_text_answer(self.root, self.job['task_id'], self.proof_path)
            result = reconcile_text_answer(self.root, self.job['task_id'], self.proof_path, confirmed=True)
            after = self.image()
            with self.assertRaises(BridgeError):
                reconcile_text_answer(self.root, self.job['task_id'], self.proof_path, confirmed=True)
        self.assertEqual(self.image(), after); self.assertEqual(self.used(), 2)
        self.assertTrue(result['completed_from_observed_page']); self.assertFalse(result['poe_resubmitted'])
        self.assertEqual(self.store.task(self.job['task_id'])['result'], '[Poe / '+BOT+']\nsynthetic final answer')


class TypedTextTests(TypedTextFixture):
    def test_existing_protocol_completes_followup_and_new_topic_with_original_budget_and_routing(self):
        self.claim('schema7 first followup'); self.assertEqual(len(self.job['history']), 1)
        first = self.job['task_id']; self.finish('first synthetic answer')
        self.claim('schema7 second followup'); self.assertEqual(len(self.job['history']), 2)
        self.finish('second synthetic answer')
        self.assertTrue(self.send('/new')['ok']); self.claim('new synthetic topic')
        self.assertEqual(self.job['history'], []); self.finish('new synthetic answer')
        self.assertEqual(self.used(), 4)
        self.assertEqual({row['state'] for row in self.rows('tasks')}, {'SUCCEEDED'})
        self.assertEqual({row['chat_id'] for row in self.rows('outbox')}, {self.scope.chat_id})
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_VALIDATOR_REQUIRED'):
            self.host.store.finish(first, 'f'*32, 'cannot bypass Native proof')

    def test_completion_without_original_proof_validator_cannot_update_result_or_history(self):
        self.claim('synthetic incomplete answer'); self.prepare(); self.intent(); self.submit()
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_COMPLETION_REQUIRED'):
            self.host.store.finish(self.job['task_id'], self.job['lease'], '[Poe / '+BOT+']\nnot proven', validator=lambda c: None)
        self.assertEqual(self.image(), before); self.assertEqual(self.used(), 2)

    def test_queued_fifo_uses_created_then_id_and_does_not_retarget_after_new(self):
        first = self.send('first queued')['task_id']; second = self.send('second queued')['task_id']
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET created=123 WHERE id IN (?,?)', (first, second))
        self.assertTrue(self.send('/new')['ok'])
        expected = sorted([first, second])
        for task_id in expected:
            self.claim(); self.assertEqual(self.job['task_id'], task_id)
            self.assertGreaterEqual(len(self.job['history']), 1)
            self.finish('synthetic queued answer')
        self.assertEqual(self.used(), 3)

    def test_bad_owner_route_is_rejected_before_lease_or_execution_row_and_without_pause_receipt(self):
        task_id = self.send('tampered synthetic route')['task_id']
        with self.store.transaction() as c:
            snapshot = json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?', (task_id,)).fetchone()[0])
            snapshot['reply_chat_id'] = 'other-chat'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(snapshot), task_id))
        self.call('hello'); before = self.image()
        with self.assertRaisesRegex(BridgeError, 'POE_TEXT_TASK_REJECTED'): self.call('claim')
        self.host.close(); self.assertEqual(self.image(), before)
        self.assertEqual(self.store.task(task_id)['state'], 'QUEUED'); self.assertEqual(self.used(), 2)

    def test_expired_text_is_held_and_never_automatically_reclaimed(self):
        self.claim('expired synthetic text'); task_id = self.job['task_id']
        with self.store.transaction() as c: c.execute('UPDATE tasks SET lease_until=? WHERE id=?', (time.time()-1, task_id))
        # A different store connection represents a new process after its lock
        # was recovered. Original Host cleanup still runs at test teardown.
        reply = self.host.store.claim(seconds=180, validator=self.host._check_context)
        self.assertIsNone(reply); self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 2)


class MixedQueueTests(Schema7Fixture):
    def text_host(self):
        self.store.set_health({**self.health, 'heartbeat':time.time()})
        host = OwnerTextHost7(self.root); self.addCleanup(host.close)
        from uuid import uuid4
        def call(action, **fields):
            response = host.respond({'v':4,'action':action,'nonce':str(uuid4()),'seq':host.sequence+1,
                **({} if action=='hello' else {'session':host.session,'run_id':host.run_id}), **fields})
            return response
        call('hello'); return host, call

    def queue_text_after_attachment(self):
        self.enqueue()
        service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy)
        # Deliberate mixed-state fixture, not the normal draft-enabled user flow.
        result = service.handle(Incoming(
            self.scope, 'queued-text-behind-attachment', 'synthetic text behind attachment'))
        self.assertTrue(result['ok']); return result['task_id']

    def test_text_host_never_skips_attachment_head_or_treats_renamed_snapshot_as_text(self):
        text_id = self.queue_text_after_attachment(); host, call = self.text_host()
        before_tasks = self.rows('tasks'); before_jobs = self.rows('attachment_upload_jobs')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_TASK_TYPE_REQUIRED'): call('claim')
        self.assertEqual(self.rows('tasks'), before_tasks); self.assertEqual(self.rows('attachment_upload_jobs'), before_jobs)
        with self.store.transaction() as c:
            snapshot = json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?', (self.task_id,)).fetchone()[0])
            snapshot.update(mode='poe_owner_text', attachments=[])
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(snapshot), self.task_id))
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_TASK_TYPE_REQUIRED'): call('claim')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_TASK_TYPE_REQUIRED'):
            host.store.hold_for_review(self.task_id, 'f'*32)
        self.assertEqual(self.store.task(text_id)['state'], 'QUEUED'); self.assertEqual(self.used(), 3)

    def test_mixed_expired_leases_are_rejected_before_any_partial_recovery(self):
        text_id = self.queue_text_after_attachment(); host, call = self.text_host()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='RUNNING',lease='synthetic',lease_until=? WHERE id IN (?,?)",
                      (time.time()-1, self.task_id, text_id))
        before = self.rows('tasks')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_TASK_TYPE_REQUIRED'): call('claim')
        self.assertEqual(self.rows('tasks'), before); self.assertEqual(self.used(), 3)


@unittest.skipUnless(os.name == 'nt', 'Windows Native Messaging required')
class TypedTextProcessTests(TypedTextFixture):
    def test_actual_v4_native_runner_keeps_existing_messages_and_new_topic_on_schema7(self):
        root = Path(__file__).resolve().parents[1]
        (self.root/'.local/owner-text-schema7-test.marker').write_bytes(b'SYNTHETIC_OWNER_TEXT_SCHEMA7_ROOT\n')
        process = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(root/'tests/owner_text_schema7_process.py'), str(self.root)], cwd=root,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        replies = queue.Queue()
        def reader():
            try:
                while True:
                    value = read_message(process.stdout)
                    if value is None: return
                    replies.put(value)
            except Exception: replies.put({'reader_failed':True})
        thread = threading.Thread(target=reader, daemon=True); thread.start()
        def exchange(action, **fields):
            write_message(process.stdin, self.request(action, **fields)); reply = replies.get(timeout=8)
            self.assertTrue(reply.get('ok'), 'Synthetic schema7 Native v4 request failed')
            if action == 'hello': self.session = reply['session']; self.run_id = reply['run_id']
            return reply
        self.call = exchange
        try:
            self.claim('schema7 pipe followup'); self.assertEqual(len(self.job['history']), 1); self.finish('pipe answer')
            self.send('/new'); self.claim('schema7 pipe new topic'); self.assertEqual(self.job['history'], []); self.finish('new pipe answer')
            process.stdin.close(); self.assertEqual(process.wait(timeout=8), 0); self.assertEqual(process.stderr.read(), b'')
            self.assertEqual(self.used(), 3)
            self.assertEqual({row['state'] for row in self.rows('tasks')}, {'SUCCEEDED'})
        finally:
            if process.poll() is None: process.kill()
            process.wait(timeout=8)
            if not process.stdin.closed: process.stdin.close()
            thread.join(timeout=2); process.stdout.close(); process.stderr.close()
