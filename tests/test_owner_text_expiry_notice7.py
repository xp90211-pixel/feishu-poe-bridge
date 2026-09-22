"""Expiry explanations must not grant execution or erase unknown submission."""
from contextlib import closing
import json
import time
from types import SimpleNamespace
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.poe_test import fingerprint
from test_owner_text_runtime7 import TextRuntime7Fixture


EXPIRED = 'POE_TEXT_AUTHORIZATION_EXPIRED'
DISCONNECTED = 'HOST_DISCONNECTED'


class TextExpiryNotice7Tests(TextRuntime7Fixture):
    def in_flight(self):
        runtime = self.ready()
        self.connect(); self.claim('synthetic expiry explanation'); self.prepare()
        return runtime

    def advance_clock(self):
        clock = SimpleNamespace(time=lambda: self.policy['expires_at'])
        for module in ('bridge.poe_text', 'bridge.owner_text_gateway7'):
            guard = patch(module + '.time', clock)
            guard.start(); self.addCleanup(guard.stop)

    def expire(self):
        runtime = self.in_flight(); self.advance_clock()
        self.until(lambda: self.health_value().get('owner_text_stop_reason') == EXPIRED)
        self.assertEqual(runtime.status['state'], 'STOPPING')
        return runtime

    def preserved_execution(self):
        with closing(self.store.connect()) as c:
            return {table: [tuple(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY rowid')]
                    for table in ('poe_execution', 'poe_text_jobs', 'poe_text_grants', 'poe_text_sessions')}

    def close_and_notice(self, runtime, code):
        before = self.preserved_execution()
        self.host.close(); self.host.close()
        self.assertTrue(runtime.wait_closed(5))
        self.assertEqual(self.store.task(self.job['task_id'])['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 2)
        self.assertEqual(self.preserved_execution(), before)
        with closing(self.store.connect()) as c:
            notices = [dict(row) for row in c.execute("SELECT * FROM outbox WHERE content LIKE 'Poe 问答已暂停：%'")]
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]['scope'], self.scope.key())
        self.assertEqual(notices[0]['chat_id'], self.scope.chat_id)
        self.assertIn('：' + code + '。', notices[0]['content'])
        self.assertIn('不要点击 Retry 或重新发题' if code == 'POE_SEND_FAILURE_VISIBLE' else '不会自动重发',
                      notices[0]['content'])
        return notices[0]

    def test_manual_stop_is_not_relabelled_when_native_closes_after_deadline(self):
        runtime = self.in_flight()
        self.assertFalse(runtime.close(.05))
        self.until(lambda: self.health_value()['gateway'] == 'stopping')
        self.advance_clock()
        self.assertIsNone(self.health_value()['owner_text_stop_reason'])
        notice = self.close_and_notice(runtime, DISCONNECTED)
        self.assertNotIn(EXPIRED, notice['content'])
        self.assertEqual(runtime.status['code'], 'ATTACHMENT_RUNTIME_STOPPED')

    def test_unexpired_disconnect_does_not_invent_expiry(self):
        runtime = self.in_flight()
        self.assertIsNone(self.health_value()['owner_text_stop_reason'])
        self.host.close(); self.assertTrue(runtime.close(5))
        self.close_and_notice(runtime, DISCONNECTED)

    def test_health_update_cannot_invent_the_gateway_expiry_observation(self):
        runtime = self.in_flight()
        runtime._gateway.update_health(owner_text_stop_reason=EXPIRED)
        runtime._gateway.save_health()
        self.assertIsNone(self.health_value()['owner_text_stop_reason'])
        self.assertFalse(runtime.close(.05))
        self.until(lambda: self.health_value()['gateway'] == 'stopping')
        self.assertIsNone(self.health_value()['owner_text_stop_reason'])
        self.close_and_notice(runtime, DISCONNECTED)

    def test_invalid_foreign_or_stale_health_keeps_original_disconnect(self):
        runtime = self.expire(); good = self.health_value()
        changes = [
            {'run_id': 'f' * 32}, {'app_id': 'other'}, {'poe_policy_hash': '0' * 64},
            {'gateway': 'running'}, {'worker': 'failed'}, {'executor': 'browser_mixed'},
            {'mode': 'MOCK_ONLY'}, {'schema7_owner_text': False}, {'owner_text_enabled': True},
            {'poe_send_enabled': True}, {'poe_attachment_upload_support': True},
            {'owner_text_stop_reason': None}, {'owner_text_stop_reason': 'OTHER_FAILURE'},
            {'heartbeat': self.policy['expires_at'] - 15},
            {'heartbeat': self.policy['expires_at'] + 1}, {'heartbeat': True},
            {'heartbeat': float('nan')}, {'heartbeat': float('inf')},
            {'heartbeat': 10 ** 500},
        ]
        with self.store.transaction() as c:
            row = c.execute('SELECT * FROM tasks WHERE id=?', (self.job['task_id'],)).fetchone()
            for value in [*[json.dumps({**good, **change}) for change in changes], '[]', '{invalid', 'null']:
                with self.subTest(health=value):
                    c.execute("UPDATE runtime_health SET value=? WHERE key='gateway'", (value,))
                    writes = c.total_changes
                    self.assertEqual(self.host._disconnect_code(c, row), DISCONNECTED)
                    self.assertEqual(c.total_changes, writes)
            c.execute("UPDATE runtime_health SET value=? WHERE key='gateway'", (json.dumps(good),))
        self.close_and_notice(runtime, EXPIRED)

    def test_policy_identity_or_task_binding_changes_do_not_claim_natural_expiry(self):
        runtime = self.expire(); original = self.path.read_bytes()
        with self.store.transaction() as c:
            row = c.execute('SELECT * FROM tasks WHERE id=?', (self.job['task_id'],)).fetchone()
            for value in ('{invalid', json.dumps({**self.policy, 'grant_id': 'e' * 32}),
                          json.dumps({**self.policy, 'expires_at': self.policy['expires_at'] + 1})):
                self.path.write_text(value, encoding='utf-8')
                self.assertEqual(self.host._disconnect_code(c, row), DISCONNECTED)
            self.path.write_bytes(original)
            updates = [
                ("UPDATE poe_text_grants SET policy_hash=? WHERE id=?", ('0' * 64, self.policy['grant_id'])),
                ("UPDATE poe_text_grants SET used=0 WHERE id=?", (self.policy['grant_id'],)),
                ("UPDATE poe_text_jobs SET ordinal=99 WHERE task_id=?", (self.job['task_id'],)),
                ("UPDATE principals SET chat_id='other-chat' WHERE scope=?", (self.scope.key(),)),
            ]
            for sql, args in updates:
                with self.subTest(sql=sql):
                    c.execute('SAVEPOINT changed'); c.execute(sql, args)
                    writes = c.total_changes
                    self.assertEqual(self.host._disconnect_code(c, row), DISCONNECTED)
                    self.assertEqual(c.total_changes, writes)
                    c.execute('ROLLBACK TO changed'); c.execute('RELEASE changed')
            changed = dict(row); snapshot = json.loads(row['snapshot'])
            for field, value in (('grant_id', 'e' * 32), ('policy_hash', '0' * 64),
                                 ('session_id', 'f' * 32), ('user_id', 'other')):
                changed['snapshot'] = json.dumps({**snapshot, field: value})
                self.assertEqual(self.host._disconnect_code(c, changed), DISCONNECTED)
        self.close_and_notice(runtime, EXPIRED)

    def test_missing_health_cannot_prevent_hold_or_release(self):
        runtime = self.expire()
        with self.store.transaction() as c:
            c.execute("DELETE FROM runtime_health WHERE key='gateway'")
        self.close_and_notice(runtime, DISCONNECTED)

    def test_expiry_does_not_replace_a_specific_page_failure(self):
        runtime = self.expire()
        self.call('fail', task_id=self.job['task_id'], lease=self.job['lease'], code='POE_SEND_FAILURE_VISIBLE')
        notice = self.close_and_notice(runtime, 'POE_SEND_FAILURE_VISIBLE')
        self.assertIn('不能确认问题未提交', notice['content'])
        self.assertNotIn(EXPIRED, notice['content'])

    def test_real_elapsed_expiry_explains_pause_without_changing_prepared_evidence(self):
        # Isolated synthetic state; no browser, SDK connection or live grant.
        self.policy = {**self.policy, 'expires_at': time.time() + 6}
        self.path.write_text(json.dumps(self.policy), encoding='utf-8')
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_grants SET policy_hash=? WHERE id=?',
                      (fingerprint(self.policy), self.policy['grant_id']))
        runtime = self.in_flight(); deadline = time.monotonic() + 9
        while self.health_value().get('owner_text_stop_reason') != EXPIRED and time.monotonic() < deadline:
            time.sleep(.03)
        self.assertGreaterEqual(time.time(), self.policy['expires_at'])
        self.assertEqual(self.health_value()['owner_text_stop_reason'], EXPIRED)
        with self.assertRaises(BridgeError): self.call('claim')
        notice = self.close_and_notice(runtime, EXPIRED)
        self.assertIn('任务保留待核对', notice['content'])
        self.assertNotIn('未提交', notice['content'])
