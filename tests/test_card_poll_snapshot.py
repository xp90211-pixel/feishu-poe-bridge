"""Background card inspection must coexist with the gateway's writer."""
from contextlib import closing
import sqlite3
from unittest.mock import patch

from bridge.card_gateway_storage import MARKER
from bridge.domain import BridgeError
from test_card_gateway import CardGatewayFixture


class CardPollSnapshotTests(CardGatewayFixture):
    def poll_during_writer(self, mutate=lambda c: None):
        original = self.gateway.gateway.poll_once
        with closing(self.store.connect()) as writer:
            def text_then_writer():
                worked = original()
                writer.execute('BEGIN IMMEDIATE')
                mutate(writer)
                return worked
            with patch.object(self.gateway.gateway, 'poll_once', side_effect=text_then_writer):
                result = self.gateway.poll_once()
            self.assertTrue(writer.in_transaction)
            writer.rollback()
        return result

    def test_empty_card_scan_does_not_fail_while_another_worker_owns_writer(self):
        self.ready()
        before = self.rows('meta')
        self.assertFalse(self.poll_during_writer())
        self.assertEqual(self.rows('meta'), before)
        self.assertEqual(self.cards, [])
        self.assertEqual(self.replies, [])

    def test_scan_ignores_uncommitted_delivery_changes(self):
        self.delivered_card()
        row = self.records('delivery')[0]
        def uncommitted(c):
            self.gateway.controller.records.update(c, 'delivery', row, state='PREPARED')
        self.assertFalse(self.poll_during_writer(uncommitted))
        self.assertEqual(self.records('delivery'), [row])
        self.assertEqual(len(self.cards), 1)

    def test_idle_inspection_connection_cannot_write(self):
        self.ready()
        original = self.gateway.controller.records.all
        inspected = []
        def inspect(c, kind):
            if kind == 'delivery':
                with self.assertRaises(sqlite3.OperationalError) as caught:
                    c.execute("UPDATE runtime_health SET value=value WHERE key='gateway'")
                self.assertEqual(caught.exception.sqlite_errorcode, sqlite3.SQLITE_READONLY)
                inspected.append(True)
            return original(c, kind)
        with patch.object(self.gateway.controller.records, 'all', side_effect=inspect):
            self.assertFalse(self.gateway.poll_once())
        self.assertEqual(inspected, [True])
        self.assertEqual(self.cards, [])

    def test_inspection_is_closed_before_sending_one_prepared_card(self):
        self.ready()
        request = self.request()
        original = self.gateway.controller.records.all
        inspected = []
        def inspect(c, kind):
            if kind == 'delivery':
                inspected.append(c)
            return original(c, kind)
        def send(envelope):
            self.assertTrue(inspected)
            with self.assertRaises(sqlite3.ProgrammingError):
                inspected[0].execute('SELECT 1')
            return self.transport(envelope)
        self.gateway.card_transport = send
        with patch.object(self.gateway.controller.records, 'all', side_effect=inspect):
            self.assertTrue(self.gateway.poll_once())
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(self.records('delivery')[0]['id'], request['send_id'])
        self.assertEqual(self.records('delivery')[0]['state'], 'SENT')

    def test_storage_corruption_still_stops_inspection(self):
        self.ready()
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?', ('{}', MARKER))
        before = self.rows('meta')
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_STORAGE_REQUIRED'):
            self.gateway.poll_once()
        self.assertEqual(self.rows('meta'), before)
        self.assertEqual(self.cards, [])
