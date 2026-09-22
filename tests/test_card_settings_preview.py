"""Synthetic callback transactions only; no live app, card, or Poe requests."""
import asyncio
import base64
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import importlib.util
import json
from pathlib import Path
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import AsyncMock, patch

from bridge.card_settings_preview import (
    CardPreviewStore, CardSettingsPreview, LOCK_WAIT_MS, MODE, normalize_card,
)
from bridge.domain import BridgeError, Catalog, Incoming, Scope
from bridge.poe_text import OwnerTextService, authorize_text, load_text_policy
from bridge.service import Service
from bridge.store import Store

ROOT = Path(__file__).resolve().parent.parent
HAS_SDK = importlib.util.find_spec('lark_oapi') is not None


def callback(value, *, event_id='card-event-1', message_id='synthetic-card-1'):
    return {'schema': '2.0', 'header': {'event_type': 'card.action.trigger', 'event_id': event_id,
            'app_id': 'app', 'tenant_key': 'tenant', 'create_time': '1788754000'},
            'event': {'operator': {'open_id': 'alice', 'tenant_key': 'tenant'},
                      'host': 'im_message', 'context': {'open_chat_id': 'chat-alice',
                                                       'open_message_id': message_id},
                      'action': {'tag': 'button', 'value': copy.deepcopy(value)}}}


class CardFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = CardPreviewStore(self.root / '.local/state.sqlite3')
        self.owner = Scope('app', 'tenant', 'alice', 'chat-alice')
        self.allowed = [dict(app_id='app', tenant_key='tenant', user_id='alice')]
        self.catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
        Service(self.store, self.catalog, self.allowed).handle(Incoming(self.owner, 'paired', '/settings'))
        (self.root / '.local/access.json').write_text(json.dumps(self.allowed), encoding='utf-8')
        authorize_text(self.root, 5, 1, confirmed=True)
        self.policy, _ = load_text_policy(self.root, 'app')
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.permitted, self.now, self.sequence = True, time.time(), 0
        self.controller = CardSettingsPreview(self.store, self.owner, authorize=lambda scope: self.permitted,
                                               clock=lambda: self.now)

    def rows(self, table):
        with closing(self.store.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM ' + table + ' ORDER BY 1')]

    def settings(self):
        row = self.rows('poe_text_settings')[0]
        return row['version'], json.loads(row['settings'])

    def send(self, text):
        self.sequence += 1
        return self.service.handle(Incoming(self.owner, 'text-' + str(self.sequence), text))

    def card(self, name='web_search', value=False, *, seconds=300, bound=True):
        self.sequence += 1
        item = self.controller.issue(name, value, seconds=seconds)
        message = 'synthetic-card-' + str(self.sequence)
        if bound:
            self.controller.bind_confirmed_message(item['card_action']['action_id'], message)
        return item, callback(item['card_action'], event_id='card-event-' + str(self.sequence), message_id=message)


class CardTransactionTests(CardFixture):
    def test_new_store_marker_cannot_adopt_a_business_database(self):
        ordinary = self.root / 'ordinary.sqlite3'
        Store(ordinary)
        before = ordinary.read_bytes()
        with self.assertRaisesRegex(BridgeError, 'CARD_PREVIEW_DATABASE_REQUIRED'):
            CardPreviewStore(ordinary)
        self.assertEqual(ordinary.read_bytes(), before)
        with self.assertRaisesRegex(BridgeError, 'CARD_PREVIEW_DATABASE_REQUIRED'):
            CardSettingsPreview(Store(ordinary), self.owner, authorize=lambda _: True)
        reopened = CardPreviewStore(self.store.path)
        self.assertEqual(reopened.path, self.store.path)

    def test_invalid_unrelated_file_is_not_modified(self):
        path = self.root / 'unrelated.sqlite3'
        path.write_bytes(b'synthetic unrelated bytes')
        with self.assertRaisesRegex(BridgeError, 'CARD_PREVIEW_DATABASE_REQUIRED'):
            CardPreviewStore(path)
        self.assertEqual(path.read_bytes(), b'synthetic unrelated bytes')

    def test_existing_gateway_does_not_activate_card_callbacks(self):
        from bridge.config import FeishuConfig
        from bridge.feishu import Gateway
        _, event = self.card()
        before = {name: self.rows(name) for name in ('poe_text_settings', 'card_settings_actions', 'outbox')}
        gateway = Gateway(self.store, self.catalog,
                          FeishuConfig('app', 'synthetic-secret', 'tenant', self.allowed), object())
        self.assertIsNone(gateway.accept(event))
        self.assertEqual({name: self.rows(name) for name in before}, before)

    def test_standard_library_demo_uses_temporary_storage_and_no_sdk(self):
        command = [sys.executable, '-B', '-S', '-E', '-m', 'bridge.card_demo']
        result = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, check=True, timeout=15)
        report = json.loads(result.stdout)
        self.assertEqual(report['code'], 'CARD_SETTINGS_LOCAL_DEMO_PASSED')
        self.assertTrue(report['temporary_storage_removed'])
        self.assertEqual(report['network_requests'], 0)
        self.assertFalse(report['live_feishu_callback_verified'])
        self.assertFalse(report['live_entry_enabled'])
        self.assertNotIn('nonce', result.stdout)

    def test_issue_freezes_only_supported_parameter_and_hashes_nonce(self):
        for name, value in [('temperature', 1), ('web_search', 0), ('verbosity', 'short'),
                            ('reasoning_effort', 'extreme'), ('web_search', None)]:
            with self.subTest(name=name, value=value):
                with self.assertRaisesRegex(BridgeError, 'CARD_PARAMETER_INVALID'):
                    self.controller.issue(name, value)
        for seconds in (True, 0, 301, 1.0):
            with self.assertRaisesRegex(BridgeError, 'CARD_EXPIRY_INVALID'):
                self.controller.issue('web_search', False, seconds=seconds)
        before = self.rows('outbox')
        item, _ = self.card(bound=False)
        row = self.rows('card_settings_actions')[0]
        self.assertNotIn(item['card_action']['nonce'], json.dumps(row))
        self.assertEqual(row['state'], 'PREPARED')
        self.assertIsNone(row['message_id'])
        self.assertEqual(row['parameter_version'], 1)
        self.assertEqual(item['display'], {'name': 'web_search', 'value': False, 'version': 1, 'applied_in_poe': False})
        self.assertEqual(self.rows('outbox'), before)
        self.assertEqual(self.rows('poe_text_grants')[0]['used'], 0)

    def test_confirmed_original_card_binding_is_required_and_immutable(self):
        item, event = self.card(bound=False)
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACTION_NOT_BOUND')
        self.assertEqual(self.settings()[0], 1)
        self.controller.bind_confirmed_message(item['card_action']['action_id'], event['event']['context']['open_message_id'])
        self.controller.bind_confirmed_message(item['card_action']['action_id'], event['event']['context']['open_message_id'])
        with self.assertRaisesRegex(BridgeError, 'CARD_ACTION_MISMATCH'):
            self.controller.bind_confirmed_message(item['card_action']['action_id'], 'other-message')
        self.assertTrue(self.controller.accept(event)['ok'])

    def test_apply_and_repeat_click_write_one_configuration_change_and_one_reply(self):
        _, event = self.card()
        initial = len(self.rows('outbox'))
        grants, policy = self.rows('poe_text_grants'), (self.root / '.local/poe-text-policy.json').read_bytes()
        result = self.controller.accept(event)
        self.assertEqual(result['code'], 'CARD_SETTINGS_SAVED')
        self.assertFalse(result['applied_in_poe'])
        self.assertFalse(result['duplicate'])
        self.assertEqual(result['version'], 2)
        self.assertFalse(self.settings()[1]['web_search'])
        self.assertTrue(self.controller.accept(event)['duplicate'])
        event['header']['event_id'] = 'second-click'
        self.assertTrue(self.controller.accept(event)['duplicate'])
        self.assertEqual(len(self.rows('outbox')), initial + 1)
        self.assertEqual(len(self.rows('card_settings_events')), 2)
        self.assertEqual(self.rows('outbox')[-1]['chat_id'], self.owner.chat_id)
        self.assertEqual(self.rows('poe_text_grants'), grants)
        self.assertEqual((self.root / '.local/poe-text-policy.json').read_bytes(), policy)
        self.assertEqual(self.rows('tasks'), [])

    def test_same_value_does_not_increment_version(self):
        _, event = self.card('verbosity', 'medium')
        self.assertEqual(self.controller.accept(event)['version'], 1)
        self.assertEqual(self.settings()[0], 1)

    def test_unknown_outbound_reply_is_not_requeued_by_another_click(self):
        _, event = self.card()
        self.assertTrue(self.controller.accept(event)['ok'])
        while item := self.store.claim_delivery():
            self.store.delivered(item['id'], False, 'TRANSPORT_ERROR')
        before = self.rows('outbox')
        self.assertTrue(all(row['state'] == 'DELIVERY_UNKNOWN' for row in before))
        self.assertTrue(self.controller.accept(event)['duplicate'])
        event['header']['event_id'] = 'click-after-unknown-delivery'
        self.assertTrue(self.controller.accept(event)['duplicate'])
        self.assertEqual(self.rows('outbox'), before)
        self.assertIsNone(self.store.claim_delivery())
        self.assertEqual(self.settings()[0], 2)

    def test_queued_snapshot_stays_frozen_and_later_question_uses_new_version(self):
        first = self.send('本地合成问题一')
        before = self.rows('tasks')
        grants = self.rows('poe_text_grants')
        _, event = self.card('verbosity', 'low')
        self.assertTrue(self.controller.accept(event)['ok'])
        self.assertEqual(self.rows('tasks'), before)
        self.assertEqual(self.rows('poe_text_grants'), grants)
        second = self.send('本地合成问题二')
        by_id = {row['id']: json.loads(row['snapshot']) for row in self.rows('tasks')}
        self.assertEqual(by_id[first['task_id']]['settings']['verbosity'], 'medium')
        self.assertEqual(by_id[first['task_id']]['config_version'], 1)
        self.assertEqual(by_id[second['task_id']]['settings']['verbosity'], 'low')
        self.assertEqual(by_id[second['task_id']]['config_version'], 2)
        self.assertEqual(by_id[first['task_id']]['session_id'], by_id[second['task_id']]['session_id'])
        self.assertEqual(by_id[second['task_id']]['reply_chat_id'], self.owner.chat_id)

    def test_text_command_version_conflict_is_terminal_without_overwrite(self):
        _, event = self.card()
        self.send('/set verbosity "low"')
        saved = self.settings()
        result = self.controller.accept(event)
        self.assertEqual(result['code'], 'CARD_VERSION_CONFLICT')
        self.assertEqual(self.settings(), saved)
        self.assertEqual(self.rows('card_settings_actions')[0]['state'], 'REJECTED')
        self.assertTrue(self.controller.accept(event)['duplicate'])

    def test_hash_conflict_even_if_version_was_not_incremented(self):
        _, event = self.card()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_settings SET settings=?',
                      (json.dumps(dict(web_search=True, verbosity='low', reasoning_effort='none')),))
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_VERSION_CONFLICT')

    def test_new_topic_invalidates_previous_card(self):
        _, event = self.card()
        self.send('/new')
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_SESSION_CHANGED')
        self.assertEqual(self.settings()[0], 1)

    def test_expiry_is_terminal_and_consumed_success_is_not_reapplied_after_expiry(self):
        _, event = self.card(seconds=10)
        self.now += 10
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACTION_EXPIRED')
        self.assertTrue(self.controller.accept(event)['duplicate'])
        _, second = self.card(seconds=1)
        self.assertTrue(self.controller.accept(second)['ok'])
        self.now += 2
        second['header']['event_id'] = 'late-redelivery'
        result = self.controller.accept(second)
        self.assertTrue(result['ok'])
        self.assertTrue(result['duplicate'])
        self.assertEqual(self.settings()[0], 2)

    def test_clock_rollback_or_invalid_clock_does_not_consume(self):
        _, event = self.card()
        baseline = self.rows('card_settings_actions')
        for now in (self.now - 1, True, float('nan'), float('inf'), -1):
            self.now = now
            self.assertEqual(self.controller.accept(event)['code'], 'CARD_CLOCK_INVALID')
            self.assertEqual(self.rows('card_settings_actions'), baseline)

    def test_revoked_owner_cannot_issue_apply_or_read_previous_receipt(self):
        _, event = self.card()
        self.permitted = False
        with self.assertRaisesRegex(BridgeError, 'CARD_ACCESS_DENIED'):
            self.controller.issue('web_search', False)
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACCESS_DENIED')
        self.permitted = True
        self.assertTrue(self.controller.accept(event)['ok'])
        self.permitted = False
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACCESS_DENIED')

    def test_authorization_requires_literal_true_and_errors_do_not_leak(self):
        _, event = self.card()
        for value in (1, 'yes', [], None):
            self.controller.authorize = lambda _: value
            self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACCESS_DENIED')
        def failed(_):
            raise RuntimeError('synthetic-private-authorization-detail')
        self.controller.authorize = failed
        result = self.controller.accept(event)
        self.assertEqual(result['code'], 'CARD_ACCESS_DENIED')
        self.assertNotIn('synthetic-private', json.dumps(result))

    def test_operator_and_route_spoofs_cannot_consume_a_valid_action(self):
        _, original = self.card()
        actions, replies = self.rows('card_settings_actions'), self.rows('outbox')
        variants = []
        for object_name, key, value in [('operator', 'open_id', 'bob'), ('operator', 'tenant_key', 'other'),
                                        ('context', 'open_chat_id', 'other-chat'),
                                        ('context', 'open_message_id', 'other-card')]:
            changed = copy.deepcopy(original)
            changed['event'][object_name][key] = value
            variants.append(changed)
        for event in variants:
            self.assertFalse(self.controller.accept(event)['ok'])
        self.assertEqual(self.rows('card_settings_actions'), actions)
        self.assertEqual(self.rows('outbox'), replies)
        self.assertTrue(self.controller.accept(original)['ok'])

    def test_client_values_identities_and_commands_are_not_accepted_as_authority(self):
        _, original = self.card()
        for key, value in [('user_id', 'alice'), ('scope', self.owner.key()), ('name', 'web_search'),
                            ('value', True), ('command', '/new'), ('chat_id', 'chat-alice')]:
            event = copy.deepcopy(original)
            event['event']['action']['value'][key] = value
            self.assertEqual(self.controller.accept(event)['code'], 'CARD_EVENT_INVALID')
        event = copy.deepcopy(original)
        event['event']['operator'] = {'user_id': 'alice', 'tenant_key': 'tenant'}
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_EVENT_INVALID')
        self.assertEqual(self.rows('card_settings_events'), [])

    def test_header_host_shape_and_interactive_input_fail_closed(self):
        _, original = self.card()
        changes = []
        for key, value in [('schema', '1.0'), ('event', []), ('header', None)]:
            changes.append({**original, key: value})
        for key, value in [('app_id', 'other'), ('tenant_key', 'other'), ('event_id', ''),
                            ('event_type', 'card.action.trigger_v1')]:
            changes.append({**original, 'header': {**original['header'], key: value}})
        for key, value in [('host', 'url_preview'), ('operator', None), ('context', {}), ('action', None)]:
            changes.append({**original, 'event': {**original['event'], key: value}})
        for key, value in [('tag', 'input'), ('input_value', '/set web_search true'), ('checked', False),
                            ('form_value', {}), ('option', 'low')]:
            changes.append({**original, 'event': {**original['event'], 'action': {**original['event']['action'], key: value}}})
        for event in changes:
            with self.subTest(event=event):
                self.assertEqual(self.controller.accept(event)['code'], 'CARD_EVENT_INVALID')
        self.assertEqual(self.rows('card_settings_events'), [])

    def test_nonce_version_invalid_payload_size_and_cycles_do_not_write(self):
        _, original = self.card()
        for key, value, code in [('nonce', '0' * 64, 'CARD_ACTION_MISMATCH'),
                                 ('nonce', 'bad', 'CARD_EVENT_INVALID'),
                                 ('action_id', '0' * 32, 'CARD_ACTION_MISMATCH'),
                                 ('action_id', 123, 'CARD_EVENT_INVALID'), ('v', True, 'CARD_EVENT_INVALID')]:
            event = copy.deepcopy(original)
            event['event']['action']['value'][key] = value
            self.assertEqual(self.controller.accept(event)['code'], code)
        event = {**original, 'extra': 'x' * 32769}
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_EVENT_INVALID')
        event['extra'] = event
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_EVENT_INVALID')
        self.assertEqual(self.rows('card_settings_events'), [])

    def test_optional_sdk_identity_fields_do_not_override_open_id(self):
        _, event = self.card()
        event['event']['operator'].update(user_id='unrelated-display-id', union_id='unrelated-union')
        del event['event']['operator']['tenant_key']
        parsed = normalize_card(event, 'app', 'tenant')
        self.assertEqual(parsed.scope, self.owner)
        self.assertTrue(self.controller.accept(event)['ok'])

    def test_same_event_id_for_different_action_is_rejected(self):
        _, first = self.card('web_search', False)
        self.assertTrue(self.controller.accept(first)['ok'])
        _, second = self.card('verbosity', 'low')
        second['header']['event_id'] = first['header']['event_id']
        self.assertEqual(self.controller.accept(second)['code'], 'CARD_EVENT_CONFLICT')
        self.assertEqual(self.settings()[1]['verbosity'], 'medium')
        self.assertEqual(len(self.rows('card_settings_events')), 1)

    def test_attachment_draft_blocks_new_and_existing_cards(self):
        _, event = self.card()
        with self.store.transaction() as c:
            session = c.execute('SELECT session_id FROM poe_text_current').fetchone()[0]
            c.execute('INSERT INTO attachment_drafts '
                      '(id,scope,anchor_message_id,session_id,bot_id,parameter_version,parameters,question,state,version,created,expires_at) '
                      "VALUES('draft',?,'anchor',?,'GPT-5.4-Nano',1,'{}','', 'OPEN',1,?,?)",
                      (self.owner.key(), session, self.now, self.now + 60))
        with self.assertRaisesRegex(BridgeError, 'CARD_ATTACHMENT_ACTIVE'):
            self.card()
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings()[0], 1)

    def test_parameter_version_limit_and_corrupted_settings_are_not_overwritten(self):
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_settings SET version=2147483647')
        _, event = self.card()
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_VERSION_LIMIT')
        self.assertEqual(self.settings()[0], 2147483647)
        _, second = self.card()
        with self.store.transaction() as c:
            c.execute("UPDATE poe_text_settings SET settings='invalid json'")
        self.assertEqual(self.controller.accept(second)['code'], 'CARD_STATE_INVALID')

    def test_failure_between_parameter_update_and_receipt_rolls_back_all_changes(self):
        _, event = self.card()
        tables = ('poe_text_settings', 'card_settings_actions', 'card_settings_events', 'outbox')
        before = {table: self.rows(table) for table in tables}
        with patch.object(Store, 'emit', side_effect=sqlite3.OperationalError('synthetic private database path')):
            result = self.controller.accept(event)
        self.assertEqual(result['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertNotIn('private', json.dumps(result))
        self.assertEqual({table: self.rows(table) for table in tables}, before)
        # This is a local rollback proof, not a retry of a live callback.
        self.assertTrue(self.controller.accept(event)['ok'])

    def test_exclusive_database_lock_returns_before_callback_deadline(self):
        _, event = self.card()
        with closing(self.store.connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            start = time.monotonic()
            result = self.controller.accept(event)
            elapsed = time.monotonic() - start
            c.rollback()
        self.assertEqual(LOCK_WAIT_MS, 250)
        self.assertEqual(result['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertLess(elapsed, 2)
        self.assertEqual(self.settings()[0], 1)

    def test_concurrent_clicks_commit_once(self):
        _, event = self.card()
        before = len(self.rows('outbox'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.controller.accept, [copy.deepcopy(event), copy.deepcopy(event)]))
        self.assertTrue(all(r['ok'] for r in results))
        self.assertEqual(sum(not r['duplicate'] for r in results), 1)
        self.assertEqual(self.settings()[0], 2)
        self.assertEqual(len(self.rows('outbox')), before + 1)

    def test_competing_cards_can_apply_only_one_original_version(self):
        _, first = self.card('web_search', False)
        _, second = self.card('verbosity', 'low')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(self.controller.accept, [first, second]))
        self.assertEqual(sorted(r['code'] for r in results), ['CARD_SETTINGS_SAVED', 'CARD_VERSION_CONFLICT'])
        self.assertEqual(self.settings()[0], 2)

    def test_pairing_record_changes_cannot_read_or_apply_card_receipts(self):
        _, event = self.card()
        self.assertTrue(self.controller.accept(event)['ok'])
        with self.store.transaction() as c:
            c.execute("UPDATE principals SET user_id='other-owner'")
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_ACCESS_DENIED')

    def test_invalid_expiry_in_stored_action_does_not_change_settings(self):
        _, event = self.card()
        with self.store.transaction() as c:
            c.execute('UPDATE card_settings_actions SET expires_at=created+10000')
        self.assertEqual(self.controller.accept(event)['code'], 'CARD_STATE_INVALID')
        self.assertEqual(self.settings()[0], 1)

    def test_event_limit_does_not_block_exact_persisted_receipt_or_change_settings(self):
        _, first = self.card()
        self.assertTrue(self.controller.accept(first)['ok'])
        _, second = self.card('verbosity', 'low')
        with patch('bridge.card_settings_preview.MAX_EVENTS', 1):
            self.assertTrue(self.controller.accept(first)['duplicate'])
            self.assertEqual(self.controller.accept(second)['code'], 'CARD_LIMIT_REACHED')
        self.assertEqual(self.settings()[0], 2)

    def test_action_limit_does_not_issue_more_tokens(self):
        self.card()
        with patch('bridge.card_settings_preview.MAX_ACTIONS', 1):
            with self.assertRaisesRegex(BridgeError, 'CARD_LIMIT_REACHED'):
                self.card()
        self.assertEqual(len(self.rows('card_settings_actions')), 1)

    def test_process_restart_returns_original_receipt_without_another_outbox_item(self):
        _, event = self.card()
        first = self.controller.accept(event)
        before = {name: self.rows(name) for name in ('poe_text_settings', 'outbox', 'card_settings_events')}
        request = self.root / 'callback.json'
        request.write_text(json.dumps(event), encoding='utf-8')
        script = ("import json,sys; from bridge.card_settings_preview import CardPreviewStore,CardSettingsPreview; "
                  "from bridge.domain import Scope; from pathlib import Path; "
                  "c=CardSettingsPreview(CardPreviewStore(sys.argv[1]),Scope('app','tenant','alice','chat-alice'),authorize=lambda _:True); "
                  "print(json.dumps(c.accept(json.loads(Path(sys.argv[2]).read_text(encoding='utf-8')))))")
        result = subprocess.run([sys.executable, '-B', '-S', '-E', '-c', script, self.store.path, str(request)],
                                cwd=ROOT, capture_output=True, text=True, check=True, timeout=15)
        restored = json.loads(result.stdout)
        self.assertEqual(restored, {**first, 'duplicate': True})
        self.assertEqual({name: self.rows(name) for name in before}, before)

    def test_corrupt_saved_receipt_returns_fixed_error_and_no_raw_data(self):
        _, event = self.card()
        self.assertTrue(self.controller.accept(event)['ok'])
        with self.store.transaction() as c:
            c.execute('UPDATE card_settings_events SET receipt=?', ('{"code":"synthetic-private","version":2}',))
        result = self.controller.accept(event)
        self.assertEqual(result['code'], 'CARD_STATE_INVALID')
        self.assertNotIn('synthetic-private', json.dumps(result))


@unittest.skipUnless(HAS_SDK, 'Optional lark-oapi not installed; SDK callback not verified')
class CardSDKTests(CardFixture):
    def setUp(self):
        super().setUp()
        original = socket.socket.connect
        def local_only(sock, address):
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original(sock, address)
            raise AssertionError('OFFLINE_CARD_TEST_NETWORK_FORBIDDEN')
        guard = patch('socket.socket.connect', new=local_only)
        guard.start()
        self.addCleanup(guard.stop)
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        from bridge.feishu import require_sdk
        self.lark = require_sdk()
        from lark_oapi.ws import client as runtime
        loop_patch = patch.object(runtime, 'loop', self.loop)
        loop_patch.start()
        self.addCleanup(loop_patch.stop)
        self.addCleanup(self.close_loop)
        from lark_oapi.core.log import logger
        old = logger.disabled
        logger.disabled = True
        self.addCleanup(setattr, logger, 'disabled', old)
        handler = self.lark.EventDispatcherHandler.builder('', '').register_p2_card_action_trigger(self.controller.on_sdk_card).build()
        self.ws = self.lark.ws.Client('app', 'synthetic-only-secret', event_handler=handler,
                                     log_level=self.lark.LogLevel.ERROR)
        self.ws._write_message = AsyncMock()

    def close_loop(self):
        async def drain():
            pending = asyncio.all_tasks() - {asyncio.current_task()}
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self.loop.run_until_complete(drain())
        self.assertEqual(len(asyncio.all_tasks(self.loop)), 0)
        self.loop.close()
        asyncio.set_event_loop(None)

    def dispatch(self, payload, frame_type='event'):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame = Frame()
        frame.SeqID, frame.LogID, frame.service, frame.method = 0, 0, 1, FrameType.DATA.value
        for key, value in dict(message_id='synthetic-frame', trace_id='synthetic-trace',
                                sum='1', seq='0', type=frame_type).items():
            header = frame.headers.add()
            header.key, header.value = key, value
        frame.payload = json.dumps(payload).encode()
        self.loop.run_until_complete(self.ws._handle_data_frame(frame))
        return frame.payload

    def test_current_sdk_event_dispatches_operator_context_and_returns_toast(self):
        _, event = self.card()
        response = json.loads(self.dispatch(event))
        self.assertEqual(response['code'], 200)
        toast = json.loads(base64.b64decode(response['data']))['toast']
        self.assertEqual(toast['type'], 'success')
        self.assertIn('尚未在 Poe 应用', toast['content'])
        self.assertEqual(self.settings()[0], 2)
        self.ws._write_message.assert_awaited_once()

    def test_current_sdk_card_frame_stays_unsupported_without_any_dispatch(self):
        _, event = self.card()
        before = self.rows('card_settings_actions')
        self.dispatch(event, 'card')
        self.ws._write_message.assert_not_awaited()
        self.assertEqual(self.settings()[0], 1)
        self.assertEqual(self.rows('card_settings_actions'), before)

    def test_sdk_callback_rejects_spoofed_operator_without_reflecting_payload(self):
        _, event = self.card()
        event['event']['operator']['open_id'] = 'synthetic-private-impostor'
        response = json.loads(self.dispatch(event))
        toast = json.loads(base64.b64decode(response['data']))['toast']
        self.assertEqual(toast, {'type': 'error', 'content': 'CARD_ACCESS_DENIED'})
        self.assertEqual(self.settings()[0], 1)

    def test_callback_reply_uses_existing_sdk_text_builder_and_original_route(self):
        from bridge.feishu import build_request
        _, event = self.card()
        self.dispatch(event)
        item = next(r for r in self.rows('outbox') if '本地卡片预览' in r['content'])
        request = build_request(item).request_body
        self.assertEqual(request.receive_id, self.owner.chat_id)
        self.assertEqual(request.uuid, item['id'])
        self.assertEqual(request.msg_type, 'text')
        self.assertIn('尚未在 Poe 应用', json.loads(request.content)['text'])


if __name__ == '__main__':
    unittest.main()
