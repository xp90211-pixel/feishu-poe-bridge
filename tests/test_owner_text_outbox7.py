"""Restart admission must not strand replies after the last charged question."""
from contextlib import closing
import json
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.owner_text_entry7 import owner_text_status7, prepared_text7
from bridge.poe_text import text_hash
from test_owner_text_runtime7 import TextRuntime7Fixture
from test_m1 import event


class TextOutboxStartup7Tests(TextRuntime7Fixture):
    budget = 1  # MigrationFixture completes the sole authorized question.

    def reply(self, state='PENDING', *, scope=None, chat='chat-alice'):
        key = 'synthetic-final-reply'
        with self.store.transaction() as c:
            self.store.emit(c, key, scope or self.scope.key(), chat, 'synthetic final reply')
            c.execute('UPDATE outbox SET state=? WHERE id=?', (state, text_hash(key)[:40]))
        return text_hash(key)[:40]

    def delivery(self, reply_id):
        with closing(self.store.connect()) as c:
            return dict(c.execute('SELECT * FROM outbox WHERE id=?', (reply_id,)).fetchone())

    def test_final_pending_reply_can_start_and_drain_without_new_question_budget(self):
        self.assertEqual(owner_text_status7(self.root)['code'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')
        reply_id = self.reply(); before = self.image()
        _, policy, _, grant = prepared_text7(self.root)
        self.assertEqual((grant['used'], grant['max_messages']), (1, 1))
        self.assertEqual(policy, self.policy)
        self.assertEqual(self.image(), before)
        runtime = self.ready()
        self.until(lambda: self.delivery(reply_id)['state'] == 'SENT')
        self.assertEqual([item['id'] for item in self.sent], [reply_id])
        rejected = runtime.accept(event('synthetic denied question', 'alice', 'exhausted-restart'))
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['code'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')
        self.until(lambda: len(self.sent) == 2)
        self.assertEqual(self.image()['tasks'], before['tasks'])
        self.assertEqual(self.image()['poe_text_grants'], before['poe_text_grants'])
        self.assertTrue(runtime.close(5))
        self.assertEqual(owner_text_status7(self.root)['code'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')

    def test_sending_and_unknown_survive_two_restarts_without_transport_calls(self):
        reply_id = self.reply('SENDING'); before = self.image()
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                prepared_text7(self.root)
                runtime = self.ready()
                self.assertEqual(self.delivery(reply_id)['state'], 'DELIVERY_UNKNOWN')
                self.assertEqual(self.delivery(reply_id)['error_code'], 'PROCESS_RESTART')
                self.assertTrue(runtime.close(5))
                self.assertEqual(self.sent, [])
                for table in ('tasks', 'poe_text_grants', 'poe_text_sessions', 'poe_text_settings'):
                    self.assertEqual(self.image()[table], before[table])

    def test_terminal_delivery_cannot_enable_exhausted_entry(self):
        for state in ('SENT', 'CLOSED_UNCONFIRMED'):
            with self.subTest(state=state):
                self.reply(state); before = self.image()
                self.assertEqual(owner_text_status7(self.root)['code'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')
                self.assertEqual(self.image(), before)

    def test_foreign_pending_route_rejected_even_with_available_question_budget(self):
        for scope, chat in (('foreign-scope', 'chat-alice'), (self.scope.key(), 'another-chat')):
            for used in (0, 1):
                with self.subTest(scope=scope, chat=chat, used=used):
                    reply_id = self.reply()
                    with self.store.transaction() as c:
                        c.execute('UPDATE outbox SET scope=?,chat_id=? WHERE id=?', (scope, chat, reply_id))
                        c.execute('UPDATE poe_text_grants SET used=?', (used,))
                    before = self.image()
                    self.assertEqual(owner_text_status7(self.root)['code'], 'SCHEMA7_TEXT_OUTBOX_TARGET_CHANGED')
                    with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_OUTBOX_TARGET_CHANGED'):
                        self.factory()
                    self.assertEqual(self.image(), before)

    def test_factory_rechecks_outbox_after_readonly_preflight(self):
        reply_id = self.reply(); prepared_text7(self.root)
        with self.store.transaction() as c:
            c.execute('UPDATE outbox SET chat_id=? WHERE id=?', ('another-chat', reply_id))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_OUTBOX_TARGET_CHANGED'):
            self.factory()
        self.assertEqual(self.image(), before)

    def test_pending_reply_does_not_override_expiry_or_changed_grant(self):
        self.reply(); before = self.image()
        with patch('bridge.poe_text.time.time', return_value=self.policy['expires_at']):
            self.assertFalse(owner_text_status7(self.root)['ok'])
            with self.assertRaises(BridgeError): prepared_text7(self.root)
        changed = {**self.policy, 'grant_id': 'e' * 32}
        self.path.write_text(json.dumps(changed), encoding='utf-8')
        self.assertEqual(owner_text_status7(self.root)['code'], 'SCHEMA7_TEXT_EXISTING_GRANT_REQUIRED')
        self.assertEqual(self.image(), before)
