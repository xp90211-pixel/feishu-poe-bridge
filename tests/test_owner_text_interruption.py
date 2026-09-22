"""Actual owned Windows process termination; no browser or real service."""
from contextlib import closing
import json
import os
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.owner_text_gateway7 import OwnerTextService7, RuntimeOwnerTextHost7
from bridge.owner_text_schema7 import OwnerTextStore7
from bridge.poe_parameters import CAPABILITY
from bridge.poe_text import text_hash
from test_owner_text_runtime7 import TextRuntime7Fixture

ROOT = Path(__file__).resolve().parents[1]


class OwnedPeer:
    def __init__(self, root, mode):
        self.process = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT / 'tests/owner_text_interruption_process.py'), str(root), mode], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        self.replies = queue.Queue(); self.closed = False
        def read():
            try:
                while True:
                    value = read_message(self.process.stdout)
                    if value is None: break
                    self.replies.put(value)
            except Exception as exc:
                self.replies.put({'reader_error': type(exc).__name__})
        self.thread = threading.Thread(target=read, daemon=True)
        self.thread.start()

    def send(self, value):
        write_message(self.process.stdin, value)

    def receive(self):
        return self.replies.get(timeout=8)

    def terminate(self):
        if self.process.poll() is not None:
            raise AssertionError('Owned child exited before the intended fault boundary')
        self.process.kill()
        self.process.wait(timeout=8)
        self.close()

    def close(self):
        if self.closed: return
        try:
            if not self.process.stdin.closed:
                self.process.stdin.close()
            try:
                self.process.wait(timeout=8)
            except subprocess.TimeoutExpired:
                self.process.kill(); self.process.wait(timeout=8)
                raise
        finally:
            self.thread.join(timeout=2)
            self.stderr = self.process.stderr.read()
            self.process.stdout.close(); self.process.stderr.close()
            self.closed = True


@unittest.skipUnless(os.name == 'nt', 'Windows process termination required')
class TextInterruptionTests(TextRuntime7Fixture):
    def setUp(self):
        super().setUp()
        (self.root / '.local/owner-text-interruption.marker').write_bytes(b'SYNTHETIC_TEXT_INTERRUPTION_ROOT\n')

    def rows(self, table):
        with closing(self.store.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY rowid')]

    def durable(self):
        return {name: self.rows(name) for name in ('poe_text_grants', 'poe_text_jobs', 'poe_execution',
                'poe_text_parameter_checks', 'poe_text_sessions', 'poe_text_current')}

    def peer(self, mode):
        peer = OwnedPeer(self.root, mode); self.addCleanup(peer.close)
        return peer

    def native(self, mode='native'):
        peer = self.peer(mode)
        self.seq = 0; self.session = None; self.run_id = None
        def exchange(action, **fields):
            peer.send(self.request(action, **fields)); reply = peer.receive()
            self.assertTrue(reply.get('ok'), reply)
            if action == 'hello': self.session = reply['session']; self.run_id = reply['run_id']
            return reply
        self.call = exchange
        self.connect()
        return peer

    def clean_peer(self, peer):
        peer.close()
        self.assertEqual(peer.process.returncode, 0)
        self.assertFalse(peer.thread.is_alive())
        self.assertEqual(peer.stderr, b'')

    def crash_peer(self, peer):
        peer.terminate()
        self.assertNotEqual(peer.process.returncode, 0)
        self.assertFalse(peer.thread.is_alive())
        self.assertEqual(peer.stderr, b'')

    def drained(self):
        self.until(lambda: all(row['state'] != 'PENDING' for row in self.rows('outbox')))

    def check_native_interruption(self, phase):
        runtime = self.ready(); peer = self.native()
        self.claim('synthetic interruption ' + phase); self.prepare()
        if phase in ('intent', 'submitted'): self.intent()
        if phase == 'submitted': self.submit()
        self.drained()
        task_id = self.job['task_id']; before = self.durable(); task = self.store.task(task_id)
        expected = {'prepared': 'PREPARED', 'intent': 'SUBMIT_INTENT', 'submitted': 'SUBMITTED'}[phase]
        self.assertEqual(before['poe_execution'][-1]['phase'], expected)
        self.assertEqual(self.used(), 2)
        self.crash_peer(peer)
        with ProcessLock(self.root / '.local/browser-executor.lock'): pass
        # TerminateProcess skips Native.close; evidence stays RUNNING until recovery.
        self.assertEqual(self.store.task(task_id), task)
        self.assertEqual(self.durable(), before)
        reconnect = self.native()
        self.assertEqual(self.store.task(task_id), {**task, 'state': 'NEEDS_REVIEW'})
        status = self.call('claim')
        self.assertIsNone(status['job']); self.assertTrue(status['blocked'])
        self.clean_peer(reconnect)
        original_run = self.health_value()['run_id']
        self.assertTrue(runtime.close(5))
        self.assertEqual(self.store.task(task_id), {**task, 'state': 'NEEDS_REVIEW'})
        second = self.ready(); self.drained()
        self.assertNotEqual(self.health_value()['run_id'], original_run)
        blocked = self.native()
        self.assertTrue(self.call('claim')['blocked'])
        blocked.send(self.request('resume_unsubmitted'))
        refused = blocked.receive()
        self.assertFalse(refused['ok'])
        self.assertEqual(refused['code'], 'POE_RESUME_NOT_PROVEN_UNSUBMITTED')
        blocked.close(); self.assertEqual(blocked.process.returncode, 2)
        self.assertEqual(blocked.stderr, b'')
        self.assertTrue(second.close(5))
        third = self.ready(); self.drained(); self.assertTrue(third.close(5))
        self.assertEqual(self.durable(), before)
        self.assertEqual(self.store.task(task_id), {**task, 'state': 'NEEDS_REVIEW'})
        pauses = [row for row in self.rows('outbox') if 'SCHEMA7_TEXT_NATIVE_INTERRUPTED' in row['content']]
        self.assertEqual(len(pauses), 1)
        self.assertEqual(pauses[0]['state'], 'SENT')
        self.assertEqual(pauses[0]['chat_id'], json.loads(task['snapshot'])['reply_chat_id'])
        self.assertEqual(sum(item['id'] == pauses[0]['id'] for item in self.sent), 1)
        self.assertEqual(len(self.rows('tasks')), 2)
        for name in ('gateway', 'browser-executor'):
            with ProcessLock(self.root / ('.local/' + name + '.lock')): pass

    def test_native_killed_after_prepare_preserves_draft_evidence_without_reclaim(self):
        self.check_native_interruption('prepared')

    def test_native_killed_after_intent_preserves_unknown_submission_without_retry(self):
        self.check_native_interruption('intent')

    def test_native_killed_after_submit_preserves_question_route_and_parameter_proof(self):
        self.check_native_interruption('submitted')

    def test_committed_answer_with_lost_native_ack_survives_restart_and_is_delivered_once(self):
        runtime = self.ready(); peer = self.native('native-complete-ack')
        self.claim('synthetic interruption completed_ack_lost')
        self.prepare(); self.intent(); self.submit()
        peer.send(self.request('complete', **self.completion('synthetic retained answer')))
        signal = self.root / '.local/native-ack-withheld'
        self.until(lambda: signal.exists() and signal.read_bytes() == b'COMPLETED_COMMITTED_ACK_WITHHELD\n')
        self.assertTrue(peer.replies.empty())
        task_id = self.job['task_id']; task = self.store.task(task_id); before = self.durable()
        self.assertEqual(task['state'], 'SUCCEEDED')
        self.assertEqual(before['poe_execution'][-1]['phase'], 'COMPLETED')
        self.crash_peer(peer); self.drained(); self.assertTrue(runtime.close(5))
        second = self.ready(); reconnect = self.native()
        self.assertIsNone(self.call('claim')['job']); self.clean_peer(reconnect)
        self.drained(); self.assertTrue(second.close(5))
        self.assertEqual(self.store.task(task_id), task); self.assertEqual(self.durable(), before)
        results = [row for row in self.rows('outbox') if row['id'] == text_hash('result:' + task_id)[:40]]
        self.assertEqual(len(results), 1); self.assertEqual(results[0]['state'], 'SENT')
        self.assertEqual(sum(item['id'] == results[0]['id'] for item in self.sent), 1)
        self.assertEqual(results[0]['content'], task['result'])
        self.assertEqual(results[0]['chat_id'], json.loads(task['snapshot'])['reply_chat_id'])
        self.assertEqual(self.used(), 2)

    def test_gateway_killed_after_synthetic_delivery_preserves_unknown_until_explicit_review(self):
        gateway = self.peer('gateway-reply-ack')
        self.assertEqual(gateway.receive(), {'ok': True, 'state': 'RUNNING'})
        self.service = OwnerTextService7(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        peer = self.native(); self.claim('synthetic interruption reply_ack_lost')
        self.finish('synthetic retained answer'); self.clean_peer(peer)
        signal = self.root / '.local/reply-ack-withheld'
        self.until(lambda: signal.exists() and signal.read_bytes() == b'SYNTHETIC_REPLY_ACCEPTED_ACK_WITHHELD\n')
        task_id = self.job['task_id']; task = self.store.task(task_id); before = self.durable()
        result_id = text_hash('result:' + task_id)[:40]
        original = next(row for row in self.rows('outbox') if row['id'] == result_id)
        self.assertEqual(original['state'], 'SENDING')
        receipts_path = self.root / '.local/synthetic-receipts.jsonl'
        receipts = [json.loads(line) for line in receipts_path.read_text(encoding='utf-8').splitlines()]
        self.assertEqual(sum(row['id'] == result_id for row in receipts), 1)
        self.crash_peer(gateway)
        with ProcessLock(self.root / '.local/gateway.lock'): pass
        expected = {**original, 'state': 'DELIVERY_UNKNOWN', 'error_code': 'PROCESS_RESTART'}
        for _ in range(2):
            runtime = self.ready(); reconnect = self.native()
            self.assertIsNone(self.call('claim')['job']); self.clean_peer(reconnect)
            self.drained(); self.assertTrue(runtime.close(5))
            self.assertEqual(self.store.task(task_id), task); self.assertEqual(self.durable(), before)
            self.assertEqual(next(row for row in self.rows('outbox') if row['id'] == result_id), expected)
            self.assertFalse(any(row['id'] == result_id for row in self.sent))
        # Only the synthetic receiver's persisted receipt permits this local decision.
        receipt = next(row for row in receipts if row['id'] == result_id)
        self.assertEqual((receipt['chat_id'], receipt['content']), (original['chat_id'], task['result']))
        reviewed = self.store.resolve_review('delivery', result_id, 'confirmed-sent')
        self.assertFalse(reviewed['resubmitted']); self.assertEqual(reviewed['state'], 'SENT')
        with self.assertRaises(BridgeError):
            self.store.resolve_review('delivery', result_id, 'confirmed-sent')
        runtime = self.ready(); self.drained(); self.assertTrue(runtime.close(5))
        self.assertFalse(any(row['id'] == result_id for row in self.sent))
        self.assertEqual(self.durable(), before); self.assertEqual(self.used(), 2)
        self.assertEqual(len([row for row in self.rows('review_audit') if row['object_id'] == result_id]), 1)
        for name in ('gateway', 'browser-executor'):
            with ProcessLock(self.root / ('.local/' + name + '.lock')): pass


class TextReconnectGuardTests(TextRuntime7Fixture):
    def frozen(self):
        with closing(self.store.connect()) as c:
            return {name: [dict(row) for row in c.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
                    for name in ('tasks', 'outbox', 'poe_execution', 'poe_text_grants', 'poe_text_parameter_checks')}

    def reconnect_host(self):
        host = RuntimeOwnerTextHost7(self.root); self.addCleanup(host.close)
        return host

    def hello(self, host):
        return host.respond({**self.request('hello', capabilities=[CAPABILITY]), 'seq': 1})

    def orphan(self):
        runtime = self.ready(); self.connect(); self.claim('synthetic interruption guard')
        self.prepare(); self.intent(); self.submit()
        self.until(lambda: all(row['state'] == 'SENT' for row in self.frozen()['outbox']))
        self.host.active = None; self.host.close()
        return runtime

    def test_connected_executor_cannot_be_mistaken_for_an_orphan(self):
        runtime = self.ready(); self.connect(); self.claim('synthetic active executor')
        self.prepare()
        self.until(lambda: all(row['state'] == 'SENT' for row in self.frozen()['outbox']))
        before = self.frozen(); other = self.reconnect_host()
        with self.assertRaisesRegex(BridgeError, 'EXECUTOR_ALREADY_CONNECTED'):
            self.hello(other)
        self.assertEqual(self.frozen(), before)
        self.host.close(); self.assertTrue(runtime.close(5))

    def test_incompatible_queued_work_prevents_partial_orphan_recovery(self):
        runtime = self.orphan()
        queued = self.send('synthetic incompatible queued work')['task_id']
        self.until(lambda: all(row['state'] == 'SENT' for row in self.frozen()['outbox']))
        original = self.store.task(queued)['snapshot']
        changed = json.loads(original); changed['mode'] = 'synthetic_unknown_mode'
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(changed), queued))
        try:
            before = self.frozen(); other = self.reconnect_host()
            with self.assertRaisesRegex(BridgeError, 'TASK_TYPE_REQUIRED'):
                self.hello(other)
            self.assertEqual(self.frozen(), before)
            other.close()
        finally:
            with self.store.transaction() as c:
                c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (original, queued))
        self.assertTrue(runtime.close(5))

    def test_failed_pause_write_rolls_back_task_then_next_connection_records_one_notice(self):
        runtime = self.orphan(); before = self.frozen(); other = self.reconnect_host()
        with patch.object(OwnerTextStore7, 'emit', side_effect=sqlite3.OperationalError('synthetic pause write failure')):
            with self.assertRaises(sqlite3.OperationalError):
                self.hello(other)
        self.assertEqual(self.frozen(), before); other.close()
        retry = self.reconnect_host()
        self.assertTrue(self.hello(retry)['ok'])
        self.assertEqual(self.store.task(self.job['task_id'])['state'], 'NEEDS_REVIEW')
        after = self.frozen()
        for name in ('poe_execution', 'poe_text_grants', 'poe_text_parameter_checks'):
            self.assertEqual(after[name], before[name])
        self.assertEqual(len([row for row in after['outbox'] if 'SCHEMA7_TEXT_NATIVE_INTERRUPTED' in row['content']]), 1)
        retry.close(); self.assertTrue(runtime.close(5))
