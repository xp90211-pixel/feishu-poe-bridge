"""Isolated schema7 integration, synthetic transports only; no live state."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
import copy
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

from bridge.attachment_migration import TARGET_CATALOG, catalog_digest, migrate_schema7
from bridge.attachment_store import AttachmentStore7
from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway import CardGateway
from bridge.card_gateway_runtime import CardOwnerTextRuntime
from bridge.card_gateway_storage import (CardGatewayRecords, MARKER, PREFIX, initialize_card_storage)
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Catalog, Incoming, Scope
from bridge.feishu import Gateway
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from bridge.poe_text import OwnerTextService, authorize_text, load_text_policy
from bridge.service import Service
from bridge.store import Store
from test_m1 import event
from test_card_settings_preview import callback

ROOT = Path(__file__).resolve().parents[1]


class CardGatewayFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / '.local/state.sqlite3')
        self.owner = Scope('app', 'tenant', 'alice', 'chat-alice')
        self.allowed = [dict(app_id='app', tenant_key='tenant', user_id='alice')]
        self.config = FeishuConfig('app', 'synthetic-only', 'tenant', self.allowed)
        self.catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
        Service(self.store, self.catalog, self.allowed).handle(Incoming(self.owner, 'paired', '/settings'))
        (self.root / '.local/access.json').write_text(json.dumps(self.allowed), encoding='utf-8')
        authorize_text(self.root, 5, 1, confirmed=True)
        self.policy, _ = load_text_policy(self.root, 'app')
        OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT'")
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor, self.store.transaction() as c:
            migrate_schema7(c, gateway_lock=gate, executor_lock=executor)
        self.store = OwnerTextGatewayStore7(self.store.path)
        self.cards, self.replies, self.permitted, self.now = [], [], True, time.time()
        fixture = self
        class TextTransport:
            def send(self, item):
                fixture.replies.append(item)
                return True, 'SYNTHETIC_OK'
        self.text_transport = TextTransport()

    def initialize(self):
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            return initialize_card_storage(self.store, self.owner, gateway_lock=gate, executor_lock=executor)

    def transport(self, envelope):
        self.cards.append(envelope)
        return CardAcknowledgement('synthetic-card-' + str(len(self.cards)), self.owner.chat_id)

    def make_gateway(self, *, enabled=True, transport=None):
        gateway = Gateway(self.store, self.catalog, self.config, self.text_transport,
                          executor='browser_text', poe_policy=self.policy, parameters_enabled=True)
        return CardGateway(gateway, enabled=enabled, card_transport=transport or self.transport,
                           authorize=lambda _: self.permitted, clock=lambda: self.now)

    def ready(self):
        self.initialize()
        self.gateway = self.make_gateway()
        return self.gateway

    def records(self, kind):
        with self.store.transaction() as c:
            return CardGatewayRecords(self.store, self.owner).all(c, kind)

    def rows(self, table):
        with closing(self.store.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY 1')]

    def settings(self):
        row = self.rows('poe_text_settings')[0]
        return row['version'], json.loads(row['settings'])

    def request(self, gateway=None, *, mid='card-request', name='verbosity', value='low'):
        return (gateway or self.gateway).accept(event('/settings-card ' + name + ' ' + json.dumps(value), message_id=mid))

    def delivered_card(self):
        self.ready()
        result = self.request()
        self.gateway.poll_once()
        token = json.loads(self.cards[-1].content)['elements'][1]['actions'][0]['value']
        return result, callback(token, message_id='synthetic-card-1')

    def runtime(self, **kwargs):
        runtime = CardOwnerTextRuntime(self.store, self.catalog, self.config, self.text_transport,
            card_callbacks=True, card_transport=self.transport, card_authorize=lambda _: self.permitted,
            poll_interval=.02, heartbeat_interval=.05, startup_timeout=2, shutdown_timeout=.2, **kwargs)
        self.addCleanup(runtime.close, 5)
        return runtime

    def until(self, condition):
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            if condition():
                return
            time.sleep(.02)
        self.fail('synthetic condition timed out')


class CardStorageTests(CardGatewayFixture):
    def test_standard_library_gateway_demo_has_no_network_and_removes_temp_state(self):
        completed = subprocess.run([sys.executable, '-B', '-S', '-E', '-X', 'utf8', '-m', 'bridge.card_gateway_demo'],
                                   cwd=ROOT, check=True, capture_output=True, text=True, encoding='utf-8', timeout=30)
        result = json.loads(completed.stdout)
        self.assertEqual(result['code'], 'CARD_GATEWAY_SYNTHETIC_DEMO_PASSED')
        self.assertEqual(result['network_requests'], 0)
        self.assertEqual(result['restart_duplicate_sends'], 0)
        self.assertTrue(result['temporary_storage_removed'])

    def test_default_disabled_needs_no_namespace_and_preserves_text(self):
        gateway = self.make_gateway(enabled=False)
        self.assertTrue(gateway.accept(event('/set verbosity "low"', message_id='text-set'))['ok'])
        self.assertEqual(self.settings()[0], 2)
        self.assertFalse(self.request(gateway)['ok'])
        self.assertEqual(self.cards, [])
        self.assertFalse(any(row['key'].startswith(PREFIX) for row in self.rows('meta')))

    def test_enable_requires_explicit_storage_initialization(self):
        before = self.rows('meta')
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_STORAGE_REQUIRED'):
            self.make_gateway()
        self.assertEqual(self.rows('meta'), before)

    def test_initialization_requires_both_project_locks(self):
        with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
            initialize_card_storage(self.store, self.owner)
        self.assertFalse(any(row['key'].startswith(PREFIX) for row in self.rows('meta')))

    def test_explicit_init_is_idempotent_and_preserves_schema_and_business_rows(self):
        before = {table: self.rows(table) for table in ('principals', 'poe_text_grants', 'tasks', 'outbox', 'poe_text_settings')}
        self.assertTrue(self.initialize()['changed'])
        meta = self.rows('meta')
        self.assertFalse(self.initialize()['changed'])
        self.assertEqual(self.rows('meta'), meta)
        self.assertEqual({table: self.rows(table) for table in before}, before)
        with closing(AttachmentStore7(self.store.path).connect()) as c:
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '7')

    def test_wrong_owner_or_namespace_is_not_adopted(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO meta VALUES(?,?)', (PREFIX + 'unexpected', '{}'))
        with self.assertRaisesRegex(BridgeError, 'STORAGE_CHANGED'):
            self.initialize()

    def test_preview_and_legacy_stores_are_not_accepted(self):
        legacy = Store(self.root / 'legacy.sqlite3')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_REQUIRED'):
            initialize_card_storage(legacy, self.owner)
        from bridge.card_settings_preview import CardPreviewStore
        preview = CardPreviewStore(self.root / 'preview.sqlite3')
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_REQUIRED'):
            initialize_card_storage(preview, self.owner)

    def test_same_database_transactions_reject_attached_databases(self):
        self.ready()
        with self.store.transaction() as c:
            c.execute("ATTACH DATABASE ':memory:' AS other")
            with self.assertRaisesRegex(BridgeError, 'DATABASE_MISMATCH'):
                self.gateway.controller.records.validate(c)

    def test_namespace_corruption_fails_closed_without_mutating_settings(self):
        _, payload = self.delivered_card()
        action = self.records('action')[0]
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?', ('{"invalid":true}', CardGatewayRecords.key('action', action)))
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_STATE_INVALID')
        self.assertEqual(self.settings()[0], 1)

    def test_backup_restore_keeps_unknown_send_and_schema7_readers(self):
        self.ready()
        request = self.request()
        self.gateway.delivery.send_once(request['send_id'], lambda _: None)
        target_root = self.root / 'synthetic-backup'
        (target_root / '.local').mkdir(parents=True)
        path = target_root / '.local/state.sqlite3'
        with closing(self.store.connect()) as source, closing(sqlite3.connect(path)) as target:
            source.backup(target)
        backup = AttachmentStore7(path)
        with backup.transaction() as c:
            records = CardGatewayRecords(backup, self.owner)
            self.assertEqual(records.all(c, 'delivery')[0]['state'], 'UNKNOWN')
            self.assertEqual(records.all(c, 'request')[0]['send_id'], request['send_id'])
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants').fetchone()[0], 0)

    def test_status_is_read_only_and_available_after_policy_expiry_or_removal(self):
        self.ready()
        request = self.request()
        self.gateway.delivery.send_once(request['send_id'], lambda _: None)
        (self.root / '.local/poe-text-policy.json').unlink()
        before = {table: self.rows(table) for table in ('meta', 'poe_text_settings', 'outbox', 'poe_text_grants')}
        from bridge.card_gateway_entry import status
        result = status(self.root)
        self.assertEqual(result['deliveries'], {'UNKNOWN': 1})
        self.assertFalse(result['automatic_retry'])
        self.assertEqual({table: self.rows(table) for table in before}, before)
        self.assertNotIn('nonce', json.dumps(result))

    def test_cli_run_requires_explicit_flag_before_reading_any_configuration(self):
        from bridge.card_gateway_entry import run
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_DISABLED'):
            run(self.root / 'absent')

    def test_record_values_over_size_limit_are_rejected(self):
        self.ready()
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError, 'CARD_STATE_INVALID'):
                self.gateway.controller.records.insert(c, 'action', dict(id='synthetic', scope=self.owner.key(),
                    message_id=None, value='x' * 65537))
        self.assertEqual(self.records('action'), [])


class CardFlowTests(CardGatewayFixture):
    def test_request_freezes_source_card_owner_version_nonce_and_delivery(self):
        gateway = self.ready()
        before = self.rows('poe_text_grants')
        result = self.request()
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.cards, [])
        action, delivery, source = self.records('action')[0], self.records('delivery')[0], self.records('request')[0]
        self.assertEqual(source['message_id'], 'card-request')
        self.assertEqual(source['send_id'], delivery['id'])
        self.assertEqual(action['scope'], self.owner.key())
        self.assertEqual(action['parameter_version'], 1)
        self.assertEqual(delivery['state'], 'PREPARED')
        self.assertIsNone(delivery['intent_at'])
        self.assertNotIn('nonce', json.dumps(result))
        self.assertNotIn('本地预览', delivery['content'])
        self.assertEqual(self.rows('poe_text_grants'), before)
        self.assertEqual(self.rows('tasks'), [])
        self.assertIs(gateway.gateway.service.controller, gateway.controller)

    def test_repeat_and_concurrent_requests_create_one_frozen_card(self):
        self.ready()
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(lambda _: self.request(), range(4)))
        self.assertTrue(all(r and r['ok'] for r in results))
        self.assertEqual(len({r['send_id'] for r in results}), 1)
        self.assertEqual(sum(not r['duplicate'] for r in results), 1)
        self.assertEqual(len(self.records('action')), 1)
        self.assertEqual(len(self.records('delivery')), 1)

    def test_same_source_id_with_different_command_cannot_create_second_card(self):
        self.ready()
        self.request()
        self.assertIsNone(self.request(value='high'))
        self.assertEqual(len(self.records('action')), 1)

    def test_wrong_source_operator_and_chat_do_not_create_or_return_cards(self):
        self.ready()
        payload = event('/settings-card verbosity "low"', user='bob')
        self.assertIsNone(self.gateway.accept(payload))
        payload = event('/settings-card verbosity "low"')
        payload['event']['message']['chat_id'] = 'other-chat'
        self.assertIsNone(self.gateway.accept(payload))
        self.assertEqual(self.records('action'), [])

    def test_invalid_parameter_json_or_formatted_command_has_durable_error_only(self):
        self.ready()
        for i, text in enumerate(('/settings-card', '/settings-card model "other"',
                                  '/settings-card web_search 1', '/settings-card verbosity NaN',
                                  '/settings-card verbosity nope')):
            result = self.gateway.accept(event(text, message_id='bad-' + str(i)))
            self.assertFalse(result['ok'])
            self.assertTrue(self.gateway.accept(event(text, message_id='bad-' + str(i)))['duplicate'])
        incoming = Incoming(self.owner, 'formatted', '/settings-card verbosity "low"', source_kind='post')
        self.assertFalse(self.gateway.gateway.service.handle(incoming)['ok'])
        self.assertEqual(self.records('action'), [])
        self.assertEqual(self.records('delivery'), [])

    def test_request_failure_rolls_back_card_nonce_delivery_and_inbound(self):
        self.ready()
        # Catalog must remain exact: inject a record operation failure, not a trigger.
        insert = self.gateway.controller.records.insert
        def fail(c, kind, values):
            if kind == 'request':
                raise sqlite3.OperationalError('synthetic storage failure')
            return insert(c, kind, values)
        with patch.object(self.gateway.controller.records, 'insert', side_effect=fail):
            with self.assertRaises(sqlite3.OperationalError):
                self.request()
        self.assertEqual(self.records('action'), [])
        self.assertEqual(self.records('delivery'), [])
        self.assertEqual(len(self.rows('inbound')), 1)
        self.assertEqual(self.cards, [])

    def test_transport_observes_committed_intent_and_duplicate_send_cannot_reenter(self):
        self.ready()
        result = self.request()
        def transport(envelope):
            self.assertEqual(self.records('delivery')[0]['state'], 'INTENT_RECORDED')
            self.assertEqual(self.gateway.delivery.send_once(envelope.send_id, self.transport)['state'], 'INTENT_RECORDED')
            return self.transport(envelope)
        self.gateway.delivery.send_once(result['send_id'], transport)
        self.gateway.delivery.send_once(result['send_id'], transport)
        self.assertEqual(len(self.cards), 1)

    def test_callback_saves_once_with_original_reply_and_text_commands_still_work(self):
        _, payload = self.delivered_card()
        before = self.rows('poe_text_grants')
        saved = self.gateway.controller.accept(payload)
        self.assertEqual(saved['version'], 2)
        self.assertFalse(saved['applied_in_poe'])
        self.assertTrue(self.gateway.controller.accept(payload)['duplicate'])
        payload['header']['event_id'] = 'second-click'
        self.assertTrue(self.gateway.controller.accept(payload)['duplicate'])
        self.assertEqual(self.settings()[0], 2)
        self.assertEqual(len(self.rows('outbox')), 2)
        self.gateway.poll_once()
        self.assertEqual(self.replies[-1]['chat_id'], self.owner.chat_id)
        self.assertEqual(self.rows('poe_text_grants'), before)
        self.assertTrue(self.gateway.accept(event('/set reasoning_effort "low"', message_id='text-set'))['ok'])
        self.assertEqual(self.settings()[0], 3)
        self.assertTrue(self.gateway.accept(event('/settings', message_id='text-settings'))['ok'])

    def test_concurrent_buttons_apply_one_version_and_one_outbox_notice(self):
        _, payload = self.delivered_card()
        events = [copy.deepcopy(payload) for _ in range(4)]
        for i, data in enumerate(events):
            data['header']['event_id'] = 'click-' + str(i)
        local = threading.local()
        transaction = self.gateway.controller.transaction

        @contextmanager
        def observed_transaction():
            try:
                with transaction() as c:
                    yield c
            except (sqlite3.Error, OSError) as exc:
                local.errors.append({'type': type(exc).__name__,
                                     'sqlite_errorcode': getattr(exc, 'sqlite_errorcode', None)})
                raise

        def accept(data):
            local.errors = []
            result = self.gateway.controller.accept(data)
            return {'event_id': data['header']['event_id'], 'result': result, 'errors': local.errors}

        with patch.object(self.gateway.controller, 'transaction', observed_transaction), \
             ThreadPoolExecutor(max_workers=4) as pool:
            observations = list(pool.map(accept, events))
        self.concurrent_observations = observations
        successful = []
        for observation in observations:
            result = observation['result']
            if result['ok']:
                self.assertEqual(observation['errors'], [], observation)
                successful.append(observation)
            else:
                # The 250 ms callback budget permits a real busy refusal, not
                # arbitrary storage errors hidden under the same public code.
                self.assertEqual(result['code'], 'CARD_STORAGE_UNAVAILABLE', observation)
                self.assertIsNone(result['version'], observation)
                self.assertEqual(observation['errors'], [
                    {'type': 'OperationalError', 'sqlite_errorcode': sqlite3.SQLITE_BUSY}], observation)
        self.assertEqual(sum(not item['result']['duplicate'] for item in successful), 1, observations)
        self.assertEqual(self.settings()[0], 2)
        self.assertEqual(len(self.rows('outbox')), 2)
        self.assertEqual({row['event_id'] for row in self.records('event')},
                         {item['event_id'] for item in successful})

    def test_wrong_callback_operator_chat_message_and_nonce_never_apply(self):
        _, payload = self.delivered_card()
        for path, key, value in (('operator', 'open_id', 'bob'), ('context', 'open_chat_id', 'other'),
                                  ('context', 'open_message_id', 'other')):
            wrong = copy.deepcopy(payload)
            wrong['event'][path][key] = value
            self.assertFalse(self.gateway.controller.accept(wrong)['ok'])
        wrong = copy.deepcopy(payload)
        wrong['event']['action']['value']['nonce'] = '0' * 64
        self.assertFalse(self.gateway.controller.accept(wrong)['ok'])
        self.assertEqual(self.settings()[0], 1)
        self.assertEqual(self.records('event'), [])
        self.assertTrue(self.gateway.controller.accept(payload)['ok'])

    def test_expired_card_and_revoked_local_owner_cannot_apply(self):
        _, payload = self.delivered_card()
        self.now += 301
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ACTION_EXPIRED')
        self.permitted = False
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ACCESS_DENIED')
        self.assertIsNone(self.request(mid='revoked'))
        self.assertEqual(self.settings()[0], 1)

    def test_changed_policy_or_access_file_rejects_existing_button(self):
        _, payload = self.delivered_card()
        path = self.root / '.local/access.json'
        path.write_text('[]', encoding='utf-8')
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ACCESS_DENIED')
        self.assertEqual(self.settings()[0], 1)

    def test_text_version_conflict_cannot_overwrite_newer_saved_values(self):
        _, payload = self.delivered_card()
        self.gateway.accept(event('/set web_search false', message_id='text-wins'))
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_VERSION_CONFLICT')
        self.assertEqual(self.settings()[0], 2)
        self.assertFalse(self.settings()[1]['web_search'])

    def test_new_topic_rejects_old_card(self):
        _, payload = self.delivered_card()
        self.gateway.accept(event('/new', message_id='new-topic'))
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_SESSION_CHANGED')
        self.assertEqual(self.settings()[0], 1)

    def test_active_attachment_blocks_card_save(self):
        _, payload = self.delivered_card()
        # Existing draft row shape is supplied by the normal service helper.
        from bridge.attachment_drafts import AttachmentDrafts
        from test_attachment_drafts import MemorySource
        drafts = AttachmentDrafts(self.store, self.policy, MemorySource())
        service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy,
                                   parameters_enabled=True, attachment_drafts=drafts)
        self.assertTrue(service.handle(Incoming(self.owner, 'draft', '/files new'))['ok'])
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings()[0], 1)

    def test_parameter_and_callback_outbox_transaction_rolls_back_on_failure(self):
        _, payload = self.delivered_card()
        with patch('bridge.card_settings_preview.Store.emit', side_effect=sqlite3.OperationalError('synthetic')):
            self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertEqual(self.settings()[0], 1)
        self.assertEqual(self.records('action')[0]['state'], 'BOUND')
        self.assertEqual(self.records('event'), [])
        self.assertTrue(self.gateway.controller.accept(payload)['ok'])

    def test_restart_preserves_button_receipt_and_unknown_text_outbox(self):
        _, payload = self.delivered_card()
        self.gateway.controller.accept(payload)
        item = self.store.claim_delivery()
        self.store.delivered(item['id'], False, 'SYNTHETIC_UNKNOWN')
        reopened = self.make_gateway()
        self.assertTrue(reopened.controller.accept(payload)['duplicate'])
        reopened.poll_once()
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(self.replies, [])
        self.assertIn('DELIVERY_UNKNOWN', [row['state'] for row in self.rows('outbox')])

    def test_unknown_card_send_and_request_restart_never_resend(self):
        self.ready()
        request = self.request()
        self.gateway.delivery.send_once(request['send_id'], lambda _: None)
        reopened = self.make_gateway()
        self.assertTrue(self.request(reopened)['duplicate'])
        self.assertEqual(reopened.delivery.send_once(request['send_id'], self.transport)['state'], 'UNKNOWN')
        reopened.poll_once()
        self.assertEqual(self.cards, [])
        self.assertEqual(self.settings()[0], 1)

    def test_process_interruption_after_intent_stays_unconfirmed_after_reopen(self):
        self.ready()
        request = self.request()
        def interrupted(_):
            raise KeyboardInterrupt()
        with self.assertRaises(KeyboardInterrupt):
            self.gateway.delivery.send_once(request['send_id'], interrupted)
        reopened = self.make_gateway()
        self.assertEqual(reopened.delivery.send_once(request['send_id'], self.transport)['state'], 'INTENT_RECORDED')
        self.assertEqual(self.cards, [])

    def test_malformed_or_wrong_chat_confirmation_cannot_bind(self):
        self.ready()
        result = self.request()
        outcome = self.gateway.delivery.send_once(result['send_id'], lambda _: CardAcknowledgement('wrong', 'other-chat'))
        self.assertEqual(outcome['state'], 'UNKNOWN')
        self.assertIsNone(self.records('action')[0]['message_id'])
        with self.assertRaisesRegex(BridgeError, 'NOT_BOUND'):
            self.gateway.controller.bind_confirmed_message(self.records('action')[0]['id'], 'forged')

    def test_expired_prepared_card_is_cancelled_without_transport(self):
        self.ready()
        self.request()
        self.now += 301
        self.gateway.poll_once()
        self.assertEqual(self.records('delivery')[0]['state'], 'CANCELLED')
        self.assertEqual(self.cards, [])

    def test_same_gateway_cannot_register_second_card_controller(self):
        gateway = self.ready()
        with self.assertRaisesRegex(BridgeError, 'OWNER_TEXT_REQUIRED'):
            CardGateway(gateway.gateway, enabled=True, card_transport=self.transport)

    def test_missing_original_inbound_binding_cannot_send_or_activate(self):
        self.ready()
        request = self.request()
        with self.store.transaction() as c:
            c.execute('DELETE FROM inbound WHERE message_id=?', ('card-request',))
        with self.assertRaisesRegex(BridgeError, 'CARD_REQUEST_CONFLICT'):
            self.gateway.delivery.send_once(request['send_id'], self.transport)
        self.assertEqual(self.cards, [])
        self.assertEqual(self.records('delivery')[0]['state'], 'PREPARED')

    def test_duplicate_confirmed_message_cannot_bind_two_different_cards(self):
        self.ready()
        first = self.request()
        second = self.request(mid='second-request', name='web_search', value=False)
        transport = lambda _: CardAcknowledgement('one-message', self.owner.chat_id)
        self.assertEqual(self.gateway.delivery.send_once(first['send_id'], transport)['state'], 'SENT')
        self.assertEqual(self.gateway.delivery.send_once(second['send_id'], transport)['state'], 'INTENT_RECORDED')
        self.assertEqual(sum(row['message_id'] == 'one-message' for row in self.records('action')), 1)

    def test_callback_lock_wait_is_bounded_below_sdk_deadline(self):
        _, payload = self.delivered_card()
        with closing(self.store.connect()) as locked:
            locked.execute('BEGIN IMMEDIATE')
            start = time.monotonic()
            result = self.gateway.controller.accept(payload)
            elapsed = time.monotonic() - start
            locked.rollback()
        self.assertEqual(result['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertLess(elapsed, 2)
        self.assertEqual(self.settings()[0], 1)


class CardRuntimeTests(CardGatewayFixture):
    def test_same_runtime_worker_delivers_card_and_close_rejects_new_callbacks(self):
        self.initialize()
        runtime = self.runtime()
        runtime.__enter__()
        runtime.accept(event('/settings-card verbosity "low"', message_id='runtime-request'))
        self.until(lambda: len(self.cards) == 1 and self.records('delivery')[0]['state'] == 'SENT')
        token = json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        payload = callback(token, message_id='synthetic-card-1')
        self.assertTrue(runtime.accept_card(payload)['ok'])
        self.until(lambda: len(self.replies) == 1)
        self.assertTrue(runtime.close(5))
        with self.assertRaisesRegex(BridgeError, 'NOT_RUNNING'):
            runtime.accept_card(payload)
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(self.settings()[0], 2)

    def test_close_drains_inflight_card_callback_before_releasing_locks(self):
        self.initialize()
        runtime = self.runtime()
        runtime.__enter__()
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def slow(_):
            entered.set()
            if not release.wait(5):
                raise AssertionError('synthetic callback not released')
            return {'ok': False}
        with patch.object(runtime._gateway.controller, 'accept', side_effect=slow), ThreadPoolExecutor() as pool:
            future = pool.submit(runtime.accept_card, {})
            self.assertTrue(entered.wait(2))
            self.assertFalse(runtime.close(.05))
            with self.assertRaises(BridgeError):
                with ProcessLock(self.root / '.local/gateway.lock'):
                    pass
            release.set()
            self.assertFalse(future.result(timeout=2)['ok'])
        self.assertTrue(runtime.wait_closed(5))

    def test_card_saved_values_only_affect_later_task_snapshot(self):
        self.initialize()
        runtime = self.runtime()
        runtime.__enter__()
        first = runtime.accept(event('first synthetic question', message_id='q1'))
        runtime.accept(event('/settings-card verbosity "low"', message_id='card'))
        self.until(lambda: len(self.cards) == 1 and self.records('delivery')[0]['state'] == 'SENT')
        token = json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        runtime.accept_card(callback(token, message_id='synthetic-card-1'))
        second = runtime.accept(event('second synthetic question', message_id='q2'))
        tasks = {row['id']: json.loads(row['snapshot']) for row in self.rows('tasks')}
        self.assertEqual(tasks[first['task_id']]['config_version'], 1)
        self.assertEqual(tasks[second['task_id']]['config_version'], 2)
        self.assertEqual(self.rows('poe_text_grants')[0]['used'], 2)
        self.assertTrue(runtime.close(5))
