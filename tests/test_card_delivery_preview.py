"""No live card sends: injected receipts, real SQLite and optional SDK models."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import json
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import Mock, patch

from bridge.card_delivery_preview import (
    CardAcknowledgement, CardDeliveryPreview, CardEnvelope, acknowledgement_from_sdk,
    build_card_request, content_hash, render_card,
)
from bridge.card_settings_preview import CardPreviewStore, CardSettingsPreview
from bridge.domain import BridgeError, Scope
from test_card_settings_preview import CardFixture, HAS_SDK, ROOT, callback


class DeliveryFixture(CardFixture):
    def setUp(self):
        super().setUp()
        self.delivery = CardDeliveryPreview(self.controller)
        self.calls = []
        original = socket.socket.connect
        def local_only(sock, address):
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original(sock, address)
            raise AssertionError('OFFLINE_CARD_DELIVERY_NETWORK_FORBIDDEN')
        guard = patch('socket.socket.connect', new=local_only)
        guard.start()
        self.addCleanup(guard.stop)

    def prepared(self, name='web_search', value=False, *, seconds=300):
        item = self.controller.issue(name, value, seconds=seconds)
        ready = self.delivery.prepare(item)
        return item, ready['send_id']

    def transport(self, envelope):
        self.calls.append(envelope)
        return CardAcknowledgement('synthetic-sent-card', self.owner.chat_id)

    def reopen(self):
        store = CardPreviewStore(self.store.path)
        return CardDeliveryPreview(CardSettingsPreview(store, self.owner,
            authorize=lambda _: self.permitted, clock=lambda: self.now))

    def event(self, item, message_id='synthetic-sent-card'):
        return callback(item['card_action'], message_id=message_id)


class DeliveryTests(DeliveryFixture):
    def test_standard_library_demo_keeps_unknown_receipt_and_never_uses_network(self):
        result = subprocess.run([sys.executable, '-B', '-S', '-E', '-m', 'bridge.card_delivery_demo'],
                                cwd=ROOT, capture_output=True, text=True, check=True, timeout=15)
        report = json.loads(result.stdout)
        self.assertEqual(report['code'], 'CARD_DELIVERY_LOCAL_DEMO_PASSED')
        self.assertTrue(report['unknown_receipt_preserved_after_reopen'])
        self.assertTrue(report['temporary_storage_removed'])
        self.assertEqual(report['network_requests'], 0)
        self.assertEqual(report['duplicate_transport_calls'], 0)
        self.assertFalse(report['live_entry_enabled'])
        self.assertNotIn('nonce', result.stdout)

    def test_demo_binding_cannot_override_prepared_unknown_or_inactive_delivery(self):
        item, send_id = self.prepared()
        for stage in ('prepared', 'unknown'):
            with self.subTest(stage=stage):
                if stage == 'unknown':
                    self.delivery.send_once(send_id, lambda _: None)
                with self.assertRaisesRegex(BridgeError, 'CARD_ACTION_NOT_BOUND'):
                    self.controller.bind_confirmed_message(item['card_action']['action_id'], 'synthetic-sent-card')
        second, second_id = self.prepared(seconds=1)
        def late(envelope):
            self.now += 1
            return self.transport(envelope)
        self.delivery.send_once(second_id, late)
        with self.assertRaisesRegex(BridgeError, 'CARD_ACTION_NOT_BOUND'):
            self.controller.bind_confirmed_message(second['card_action']['action_id'], 'synthetic-sent-card')

    def test_existing_confirmed_binding_can_be_checked_but_never_replaced(self):
        item, send_id = self.prepared()
        self.delivery.send_once(send_id, self.transport)
        self.controller.bind_confirmed_message(item['card_action']['action_id'], 'synthetic-sent-card')
        with self.assertRaisesRegex(BridgeError, 'CARD_ACTION_NOT_BOUND'):
            self.controller.bind_confirmed_message(item['card_action']['action_id'], 'synthetic-other-card')

    def test_explicit_preview_controller_required_and_existing_core_not_migrated(self):
        with self.assertRaisesRegex(BridgeError, 'CARD_PREVIEW_DATABASE_REQUIRED'):
            CardDeliveryPreview(object())
        self.assertEqual(len(self.rows('card_delivery_preview')), 0)
        with closing(self.store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='card_delivery_preview_schema'").fetchone()[0]
        self.assertEqual(marker, '1')
        self.assertEqual(self.rows('tasks'), [])

    def test_prepare_freezes_fixed_card_original_route_and_no_send_intent(self):
        item, send_id = self.prepared()
        row = self.rows('card_delivery_preview')[0]
        self.assertEqual(row['id'], send_id)
        self.assertEqual(row['scope'], self.owner.key())
        self.assertEqual(row['state'], 'PREPARED')
        self.assertIsNone(row['intent_at'])
        self.assertEqual(row['content_sha256'], content_hash(row['content']))
        card = json.loads(row['content'])
        self.assertNotIn('schema', card)  # Official legacy MessageCard, not a v2 mixed layout.
        button = card['elements'][1]['actions'][0]
        self.assertEqual(button, {'tag': 'button', 'type': 'primary',
            'text': {'tag': 'plain_text', 'content': '保存设置'}, 'value': item['card_action']})
        self.assertEqual(set(button['value']), {'v', 'action_id', 'nonce'})
        for part in (self.owner.chat_id, self.owner.user_id, 'app_secret', 'http', '<at'):
            self.assertNotIn(part, row['content'])
        self.assertEqual(self.settings()[0], 1)
        self.assertEqual(self.calls, [])

    def test_same_preparation_returns_original_uuid_even_after_delivery(self):
        item, send_id = self.prepared('verbosity', 'low')
        self.assertEqual(self.delivery.prepare(item)['send_id'], send_id)
        first = self.delivery.send_once(send_id, self.transport)
        self.assertEqual(self.delivery.prepare(item), first)
        self.assertEqual(len(self.rows('card_delivery_preview')), 1)
        self.assertEqual(len(self.calls), 1)

    def test_forged_display_nonce_or_extra_token_fields_never_create_delivery(self):
        issued = self.controller.issue('verbosity', 'low')
        variants = []
        for key, value in (('name', 'web_search'), ('value', 'high'), ('version', 2)):
            item = copy.deepcopy(issued)
            item['display'][key] = value
            variants.append(item)
        item = copy.deepcopy(issued)
        item['card_action']['nonce'] = '0' * 64
        variants.append(item)
        item = copy.deepcopy(issued)
        item['card_action']['receive_id'] = 'other-chat'
        variants.append(item)
        item = copy.deepcopy(issued)
        item['expires_at'] += 1
        variants.append(item)
        for item in variants:
            with self.subTest(item=list(item)):
                with self.assertRaisesRegex(BridgeError, 'CARD_SEND_CONTENT_INVALID'):
                    self.delivery.prepare(item)
        self.assertEqual(self.rows('card_delivery_preview'), [])

    def test_transport_sees_committed_intent_and_cannot_claim_a_second_send(self):
        item, send_id = self.prepared()
        before = len(self.rows('outbox'))
        def transport(envelope):
            self.assertEqual(self.delivery.status(send_id)['state'], 'INTENT_RECORDED')
            second = self.reopen().send_once(send_id, Mock(side_effect=AssertionError('SECOND_SEND')))
            self.assertTrue(second['manual_review_required'])
            # A separate writer succeeds: there is no database lock across I/O.
            with self.store.transaction() as c:
                c.execute("INSERT INTO meta VALUES('synthetic-transport-observed','yes')")
            early = self.controller.accept(self.event(item))
            self.assertEqual(early['code'], 'CARD_ACTION_NOT_BOUND')
            return self.transport(envelope)
        result = self.delivery.send_once(send_id, transport)
        self.assertTrue(result['delivery_confirmed'])
        self.assertTrue(result['action_bound'])
        self.assertFalse(result['applied_in_poe'])
        self.assertEqual(len(self.rows('outbox')), before)
        accepted = self.controller.accept(self.event(item))
        self.assertTrue(accepted['ok'])
        self.assertEqual(self.settings()[0], 2)
        self.assertEqual(len(self.rows('outbox')), before + 1)
        self.assertEqual(len(self.calls), 1)

    def test_repeat_send_and_duplicate_callback_do_not_resend_or_save_again(self):
        item, send_id = self.prepared()
        first = self.delivery.send_once(send_id, self.transport)
        self.assertTrue(self.controller.accept(self.event(item))['ok'])
        before = {t: self.rows(t) for t in ('outbox', 'poe_text_settings', 'card_delivery_preview')}
        self.assertEqual(self.reopen().send_once(send_id, self.transport), first)
        self.assertTrue(self.controller.accept(self.event(item))['duplicate'])
        self.assertEqual({t: self.rows(t) for t in before}, before)
        self.assertEqual(len(self.calls), 1)

    def test_transport_timeout_or_exception_records_unknown_without_raw_error(self):
        for error in (TimeoutError('synthetic-secret'), ConnectionError('synthetic-token')):
            with self.subTest(error=type(error).__name__):
                item, send_id = self.prepared()
                transport = Mock(side_effect=error)
                first = self.delivery.send_once(send_id, transport)
                self.assertEqual(first['state'], 'UNKNOWN')
                self.assertFalse(first['action_bound'])
                self.assertNotIn('synthetic-', json.dumps(first))
                self.assertEqual(self.reopen().send_once(send_id, transport), first)
                transport.assert_called_once()
                self.assertEqual(self.controller.accept(self.event(item))['code'], 'CARD_ACTION_NOT_BOUND')

    def test_missing_wrong_chat_or_untyped_acknowledgements_do_not_bind(self):
        receipts = (None, {}, {'message_id': 'synthetic'},
                    CardAcknowledgement('', self.owner.chat_id),
                    CardAcknowledgement('synthetic-card', 'other-chat'),
                    CardAcknowledgement('bad\nmessage', self.owner.chat_id))
        for receipt in receipts:
            with self.subTest(receipt=receipt):
                _, send_id = self.prepared()
                result = self.delivery.send_once(send_id, lambda _: receipt)
                self.assertEqual(result['state'], 'UNKNOWN')
                self.assertFalse(result['delivery_confirmed'])
        self.assertTrue(all(row['state'] == 'PREPARED' for row in self.rows('card_settings_actions')))

    def test_process_death_leaves_intent_and_no_automatic_recovery(self):
        _, send_id = self.prepared()
        with self.assertRaises(SystemExit):
            self.delivery.send_once(send_id, Mock(side_effect=SystemExit('synthetic-exit')))
        repeated = Mock()
        result = self.reopen().send_once(send_id, repeated)
        self.assertEqual(result['state'], 'INTENT_RECORDED')
        self.assertTrue(result['manual_review_required'])
        repeated.assert_not_called()

    def test_real_process_exit_after_intent_is_not_replayed_in_new_process(self):
        _, send_id = self.prepared()
        script = ("import os,sys; from bridge.card_settings_preview import CardPreviewStore,CardSettingsPreview; "
                  "from bridge.card_delivery_preview import CardDeliveryPreview; from bridge.domain import Scope; "
                  "c=CardSettingsPreview(CardPreviewStore(sys.argv[1]),Scope('app','tenant','alice','chat-alice'),authorize=lambda _:True); "
                  "CardDeliveryPreview(c).send_once(sys.argv[2],lambda _:os._exit(77))")
        result = subprocess.run([sys.executable, '-B', '-S', '-E', '-c', script, self.store.path, send_id],
                                cwd=ROOT, capture_output=True, text=True, timeout=15)
        self.assertEqual(result.returncode, 77)
        transport = Mock()
        self.assertEqual(self.reopen().send_once(send_id, transport)['state'], 'INTENT_RECORDED')
        transport.assert_not_called()

    def test_failure_recording_intent_never_calls_transport(self):
        _, send_id = self.prepared()
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER stop_intent BEFORE UPDATE ON card_delivery_preview "
                      "WHEN NEW.state='INTENT_RECORDED' BEGIN SELECT RAISE(ABORT,'synthetic disk fault'); END")
        transport = Mock()
        with self.assertRaises(sqlite3.Error):
            self.delivery.send_once(send_id, transport)
        transport.assert_not_called()
        self.assertEqual(self.delivery.status(send_id)['state'], 'PREPARED')

    def test_failure_after_binding_rolls_back_binding_and_receipt_together(self):
        item, send_id = self.prepared()
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER stop_receipt BEFORE UPDATE ON card_delivery_preview "
                      "WHEN NEW.state='SENT' BEGIN SELECT RAISE(ABORT,'synthetic disk fault'); END")
        result = self.delivery.send_once(send_id, self.transport)
        self.assertEqual(result['code'], 'CARD_SEND_RECORD_UNCONFIRMED')
        self.assertEqual(self.rows('card_settings_actions')[0]['state'], 'PREPARED')
        self.assertIsNone(self.rows('card_settings_actions')[0]['message_id'])
        self.assertEqual(self.reopen().send_once(send_id, self.transport)['state'], 'INTENT_RECORDED')
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.controller.accept(self.event(item))['code'], 'CARD_ACTION_NOT_BOUND')

    def test_expired_prepared_card_is_cancelled_without_transport(self):
        _, send_id = self.prepared(seconds=2)
        self.now += 2
        result = self.delivery.send_once(send_id, self.transport)
        self.assertEqual(result['code'], 'CARD_SEND_EXPIRED')
        self.assertEqual(self.calls, [])
        self.assertEqual(self.reopen().send_once(send_id, self.transport), result)

    def test_new_topic_or_saved_configuration_cancels_obsolete_preparation(self):
        _, first = self.prepared()
        self.send('/new')
        self.assertEqual(self.delivery.send_once(first, self.transport)['code'], 'CARD_SEND_SESSION_CHANGED')
        _, second = self.prepared()
        self.send('/set verbosity "low"')
        self.assertEqual(self.delivery.send_once(second, self.transport)['code'], 'CARD_SEND_VERSION_CONFLICT')
        self.assertEqual(self.calls, [])

    def test_active_attachment_draft_cancels_card_before_transport(self):
        _, send_id = self.prepared()
        with patch.object(self.controller, 'attachment_active', return_value=True):
            result = self.delivery.send_once(send_id, self.transport)
        self.assertEqual(result['code'], 'CARD_SEND_ATTACHMENT_ACTIVE')
        self.assertEqual(self.calls, [])

    def test_late_confirmed_delivery_stays_recorded_but_action_never_activates(self):
        item, send_id = self.prepared(seconds=2)
        def transport(envelope):
            self.now += 2
            return self.transport(envelope)
        result = self.delivery.send_once(send_id, transport)
        self.assertEqual(result['code'], 'CARD_SEND_CONFIRMED_INACTIVE')
        self.assertTrue(result['delivery_confirmed'])
        self.assertFalse(result['action_bound'])
        self.assertEqual(self.controller.accept(self.event(item))['code'], 'CARD_ACTION_NOT_BOUND')
        self.assertEqual(self.reopen().send_once(send_id, self.transport), result)
        self.assertEqual(len(self.calls), 1)

    def test_authorization_revoked_during_transport_does_not_discard_delivery_evidence(self):
        item, send_id = self.prepared()
        def transport(envelope):
            self.permitted = False
            return self.transport(envelope)
        result = self.delivery.send_once(send_id, transport)
        self.assertEqual(result['code'], 'CARD_SEND_CONFIRMED_INACTIVE')
        self.assertEqual(self.rows('card_delivery_preview')[0]['message_id'], 'synthetic-sent-card')
        self.assertEqual(self.controller.accept(self.event(item))['code'], 'CARD_ACCESS_DENIED')
        self.permitted = True
        self.assertEqual(self.controller.accept(self.event(item))['code'], 'CARD_ACTION_NOT_BOUND')
        self.assertEqual(self.delivery.send_once(send_id, self.transport), result)

    def test_changed_topic_during_transport_records_card_without_binding(self):
        _, send_id = self.prepared()
        def transport(envelope):
            self.send('/new')
            return self.transport(envelope)
        result = self.delivery.send_once(send_id, transport)
        self.assertEqual(result['code'], 'CARD_SEND_CONFIRMED_INACTIVE')
        self.assertEqual(self.settings()[0], 1)

    def test_revoked_owner_cannot_prepare_read_or_send_existing_item(self):
        item, send_id = self.prepared()
        self.permitted = False
        for operation in (lambda: self.delivery.prepare(item), lambda: self.delivery.status(send_id),
                          lambda: self.delivery.send_once(send_id, self.transport)):
            with self.assertRaisesRegex(BridgeError, 'CARD_ACCESS_DENIED'):
                operation()
        self.assertEqual(self.calls, [])

    def test_changed_pairing_cannot_send_or_read_other_scope(self):
        _, send_id = self.prepared()
        with self.store.transaction() as c:
            c.execute("UPDATE principals SET user_id='other-owner'")
        with self.assertRaisesRegex(BridgeError, 'CARD_ACCESS_DENIED'):
            self.delivery.send_once(send_id, self.transport)
        self.assertEqual(self.calls, [])

    def test_content_and_frozen_action_corruption_fail_before_transport(self):
        _, first = self.prepared()
        with self.store.transaction() as c:
            c.execute("UPDATE card_delivery_preview SET content='{}' WHERE id=?", (first,))
        with self.assertRaisesRegex(BridgeError, 'CARD_SEND_STATE_INVALID'):
            self.delivery.send_once(first, self.transport)
        item, second = self.prepared()
        with self.store.transaction() as c:
            c.execute("UPDATE card_settings_actions SET session_id='other-session' WHERE id=?",
                      (item['card_action']['action_id'],))
        with self.assertRaisesRegex(BridgeError, 'CARD_SEND_STATE_INVALID'):
            self.delivery.send_once(second, self.transport)
        self.assertEqual(self.calls, [])

    def test_invalid_stored_expiry_fails_before_preparation_or_send(self):
        item = self.controller.issue('web_search', False)
        with self.store.transaction() as c:
            c.execute('UPDATE card_settings_actions SET expires_at=created+10000')
        with self.assertRaisesRegex(BridgeError, 'CARD_SEND_STATE_INVALID'):
            self.delivery.prepare(item)
        self.assertEqual(self.rows('card_delivery_preview'), [])

    def test_clock_rollback_after_transport_keeps_unknown_intent(self):
        _, send_id = self.prepared()
        def transport(envelope):
            self.now -= 5
            return self.transport(envelope)
        result = self.delivery.send_once(send_id, transport)
        self.assertEqual(result['code'], 'CARD_SEND_RECORD_UNCONFIRMED')
        self.assertEqual(self.delivery.status(send_id)['state'], 'INTENT_RECORDED')
        self.now += 5
        self.assertEqual(self.delivery.send_once(send_id, self.transport)['state'], 'INTENT_RECORDED')
        self.assertEqual(len(self.calls), 1)

    def test_same_confirmed_message_id_cannot_bind_two_actions(self):
        _, first = self.prepared()
        _, second = self.prepared('verbosity', 'low')
        self.assertTrue(self.delivery.send_once(first, self.transport)['action_bound'])
        result = self.delivery.send_once(second, self.transport)
        self.assertEqual(result['code'], 'CARD_SEND_RECORD_UNCONFIRMED')
        self.assertEqual(sum(row['state'] == 'BOUND' for row in self.rows('card_settings_actions')), 1)
        self.assertEqual(self.delivery.send_once(second, self.transport)['state'], 'INTENT_RECORDED')
        self.assertEqual(len(self.calls), 2)

    def test_concurrent_send_calls_invoke_transport_once(self):
        _, send_id = self.prepared()
        entered, finish = threading.Event(), threading.Event()
        def transport(envelope):
            entered.set()
            self.assertTrue(finish.wait(3))
            return self.transport(envelope)
        with ThreadPoolExecutor(max_workers=2) as pool:
            first = pool.submit(self.delivery.send_once, send_id, transport)
            self.assertTrue(entered.wait(3))
            try:
                second = pool.submit(self.reopen().send_once, send_id, self.transport).result(timeout=3)
                self.assertEqual(second['state'], 'INTENT_RECORDED')
            finally:
                finish.set()
            self.assertTrue(first.result(timeout=3)['delivery_confirmed'])
        self.assertEqual(len(self.calls), 1)

    def test_lock_failure_is_bounded_and_never_invokes_transport(self):
        _, send_id = self.prepared()
        with closing(self.store.connect()) as c:
            c.execute('BEGIN IMMEDIATE')
            before = time.monotonic()
            with self.assertRaises(sqlite3.Error):
                self.delivery.send_once(send_id, self.transport)
            self.assertLess(time.monotonic() - before, 2)
        self.assertEqual(self.calls, [])

    def test_envelope_representation_and_result_omit_nonce_and_card_body(self):
        item, send_id = self.prepared()
        result = self.delivery.send_once(send_id, self.transport)
        for raw in (repr(self.calls[0]), json.dumps(result)):
            self.assertNotIn(item['card_action']['nonce'], raw)
            self.assertNotIn('网页参数', raw)
            self.assertNotIn(self.owner.chat_id, raw)

    def test_fixed_renderer_rejects_unsupported_values_and_token_shape(self):
        issued = self.controller.issue('web_search', False)
        for name,value,version,seconds in (('unknown',False,1,30),('web_search',1,1,30),
                                          ('verbosity','arbitrary',1,30),('verbosity','low',True,30),
                                          ('verbosity','low',1,301)):
            with self.assertRaisesRegex(BridgeError, 'CARD_SEND_CONTENT_INVALID'):
                render_card(name,value,version,issued['card_action'],seconds)


@unittest.skipUnless(HAS_SDK, 'Optional lark-oapi not installed; SDK card transport models not verified')
class DeliverySDKTests(DeliveryFixture):
    def setUp(self):
        super().setUp()
        self.loop = asyncio.new_event_loop()
        asyncio.set_event_loop(self.loop)
        self.addCleanup(self.close_loop)
        from bridge.feishu import require_sdk
        self.sdk = require_sdk()

    def close_loop(self):
        async def drain():
            tasks = asyncio.all_tasks() - {asyncio.current_task()}
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        self.loop.run_until_complete(drain())
        self.loop.close()
        asyncio.set_event_loop(None)

    def test_official_builder_uses_original_chat_interactive_content_and_frozen_uuid(self):
        item, send_id = self.prepared()
        from lark_oapi.api.im.v1 import CreateMessageResponse
        def transport(envelope):
            request = build_card_request(envelope)
            self.assertEqual(request.queries, [('receive_id_type','chat_id')])
            body = request.request_body
            self.assertEqual(body.receive_id, self.owner.chat_id)
            self.assertEqual(body.msg_type, 'interactive')
            self.assertEqual(body.uuid, send_id)
            self.assertEqual(body.content, self.rows('card_delivery_preview')[0]['content'])
            self.assertEqual(json.loads(body.content)['elements'][1]['actions'][0]['value'], item['card_action'])
            return acknowledgement_from_sdk(CreateMessageResponse({'code':0, 'data': {
                'msg_type':'interactive', 'chat_id':self.owner.chat_id, 'message_id':'synthetic-sent-card'}}))
        self.assertTrue(self.delivery.send_once(send_id, transport)['action_bound'])

    def test_sdk_incomplete_failed_wrong_type_or_deleted_responses_stay_unknown(self):
        from lark_oapi.api.im.v1 import CreateMessageResponse
        good = {'code':0, 'data': {'msg_type':'interactive', 'chat_id':self.owner.chat_id, 'message_id':'synthetic-card'}}
        bad = [{'code':True, 'data':good['data']}, {'code':999, 'msg':'synthetic-private', 'data':good['data']},
               {'code':0}, {**good,'data':{**good['data'],'message_id':None}},
               {**good,'data':{**good['data'],'msg_type':'text'}},
               {**good,'data':{**good['data'],'deleted':True}}]
        for raw in bad:
            with self.subTest(keys=list(raw)):
                self.assertIsNone(acknowledgement_from_sdk(CreateMessageResponse(raw)))
        self.assertIsNone(acknowledgement_from_sdk(good))

    def test_corrupted_envelope_cannot_build_sdk_request(self):
        _, send_id = self.prepared()
        envelope = CardEnvelope(send_id,'a'*32,self.owner,'{}','0'*64)
        with self.assertRaisesRegex(BridgeError, 'CARD_SEND_CONTENT_INVALID'):
            build_card_request(envelope)


if __name__ == '__main__':
    unittest.main()
