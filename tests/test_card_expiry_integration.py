"""Card dispatch and text expiry share one temporary, synthetic runtime."""
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway_runtime import CardOwnerTextRuntime
from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from test_m1 import event
from test_owner_text_runtime7 import TextRuntime7Fixture


class CardExpiryIntegrationTests(TextRuntime7Fixture):
    def setUp(self):
        super().setUp()
        self.cards = []
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store, self.scope, gateway_lock=gate, executor_lock=executor)

    def runtime(self, **options):
        def card_transport(envelope):
            self.cards.append(envelope)
            return CardAcknowledgement('integration-card-1', self.scope.chat_id)
        runtime = CardOwnerTextRuntime(self.store, self.catalog, self.config, self.transport,
            card_callbacks=True, card_transport=card_transport, poll_interval=.02,
            heartbeat_interval=.05, startup_timeout=2, shutdown_timeout=.5, **options)
        self.addCleanup(runtime.close, 5)
        return runtime

    def card_rows(self):
        with self.store.transaction() as c:
            records = CardGatewayRecords(self.store, self.scope)
            return {kind: records.all(c, kind) for kind in ('action', 'delivery', 'request', 'event')}

    def test_card_facade_preserves_current_expiry_reason_and_original_evidence(self):
        runtime = self.ready()
        receipt = runtime.accept(event('/settings-card verbosity "low"', message_id='integration-card-request'))
        self.assertTrue(receipt['ok'], receipt)
        self.until(lambda: self.card_rows()['delivery'][0]['state'] == 'SENT')
        card_before = self.card_rows()
        self.connect(); self.claim('synthetic expiry with a bound settings card'); self.prepare()
        task_id = self.job['task_id']
        with closing(self.store.connect()) as c:
            proof = dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone())
            grants = [dict(row) for row in c.execute('SELECT * FROM poe_text_grants')]
        clock = SimpleNamespace(time=lambda: self.policy['expires_at'])
        with patch('bridge.poe_text.time', clock), patch('bridge.owner_text_gateway7.time', clock):
            self.until(lambda: self.health_value().get('owner_text_stop_reason') == 'POE_TEXT_AUTHORIZATION_EXPIRED')
            self.host.close(); self.host.close()
            self.assertTrue(runtime.wait_closed(5))
            self.assertEqual(runtime.status['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
        self.assertEqual(self.card_rows(), card_before)
        self.assertEqual(len(self.cards), 1)
        with self.assertRaises(BridgeError): runtime.accept_card({})
        with closing(self.store.connect()) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()), proof)
            self.assertEqual([dict(row) for row in c.execute('SELECT * FROM poe_text_grants')], grants)
            notices = c.execute("SELECT * FROM outbox WHERE content LIKE 'Poe 问答已暂停：%'").fetchall()
        self.assertEqual(len(notices), 1)
        self.assertEqual(notices[0]['chat_id'], self.scope.chat_id)
        self.assertIn('POE_TEXT_AUTHORIZATION_EXPIRED', notices[0]['content'])
        self.assertIn('不会自动重发或退回已用次数', notices[0]['content'])
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
