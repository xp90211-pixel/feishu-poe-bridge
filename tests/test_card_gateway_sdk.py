"""Official SDK EVENT objects and one owned session over synthetic sockets."""
import base64
import importlib.util
import json
import sqlite3
import unittest
from unittest.mock import patch

from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway import OfficialCardTransport
from bridge.card_gateway_runtime import CardOwnerTextRuntime
from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from test_attachment_sdk_session import SdkSessionFixture, tearDownModule
from test_card_settings_preview import callback
from test_m1 import event


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional lark-oapi missing; gateway SDK routing unverified')
class CardGatewaySdkTests(SdkSessionFixture):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.send('/files clear')['ok'])
        self.store = OwnerTextGatewayStore7(self.store.path)
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store, self.scope, gateway_lock=gate, executor_lock=executor)
        self.cards, self.cards_enabled = [], True

    def card_transport(self, envelope):
        self.cards.append(envelope)
        return CardAcknowledgement('sdk-card-' + str(len(self.cards)), self.scope.chat_id)

    def runtime(self, **options):
        runtime = CardOwnerTextRuntime(self.store, self.catalog, self.config, self.transport,
            card_callbacks=self.cards_enabled, card_transport=self.card_transport, poll_interval=.02,
            heartbeat_interval=.05, startup_timeout=2, shutdown_timeout=.5, **options)
        self.addCleanup(runtime.close, 5)
        return runtime

    def card_rows(self, kind):
        with self.store.transaction() as c:
            return CardGatewayRecords(self.store, self.scope).all(c, kind)

    def card_session(self):
        session = self.make_session()
        session.__enter__()
        self.inbound(session, event('/settings-card verbosity "low"', message_id='sdk-card-request'))
        self.until(lambda: len(self.cards) == 1 and self.card_rows('delivery')[0]['state'] == 'SENT'
                   and len(self.sockets[-1].acks) == 1)
        token = json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        return session, callback(token, message_id='sdk-card-1')

    def test_sdk_routes_both_text_and_real_card_objects_through_one_dispatcher(self):
        session, payload = self.card_session()
        controller = session.runtime._gateway.controller
        with patch.object(controller, 'on_sdk_card', wraps=controller.on_sdk_card) as receive:
            self.inbound(session, payload)
            self.until(lambda: len(self.sockets[0].acks) == 2)
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTrigger
        self.assertIs(type(receive.call_args.args[0]), P2CardActionTrigger)
        response = json.loads(base64.b64decode(self.sockets[0].acks[-1]['data']))
        toast = response['toast']
        self.assertEqual(toast['type'], 'success')
        self.assertIn('尚未在 Poe 应用', toast['content'])
        self.assertEqual(response['card']['type'], 'raw')
        self.assertIn('已保存', json.dumps(response['card']['data'], ensure_ascii=False))
        self.assertNotIn('"button"', json.dumps(response['card']['data']))
        self.assertEqual(self.card_rows('action')[0]['state'], 'APPLIED')
        self.inbound(session, event('/settings', message_id='text-after-card'))
        self.until(lambda: len(self.sockets[0].acks) == 3)
        self.assertEqual(len(self.clients), 1)
        self.assertEqual(session.runtime.status['workers_alive'], 2)
        self.assertTrue(session.close())
        self.settled(session)

    def test_raw_card_frame_remains_unsupported_while_following_event_acks(self):
        session, payload = self.card_session()
        frame = self.frame(payload)
        for header in frame.headers:
            if header.key == 'type':
                header.value = 'card'
        session._loop.call_soon_threadsafe(self.sockets[0].inbox.put_nowait, frame.SerializeToString())
        self.inbound(session, event('/settings', message_id='after-unsupported-card'))
        self.until(lambda: len(self.sockets[0].acks) == 2)
        self.assertEqual(self.card_rows('event'), [])
        self.assertEqual(self.card_rows('action')[0]['state'], 'BOUND')
        self.assertTrue(session.close())
        self.settled(session)

    def test_spoofed_operator_returns_error_toast_without_reflecting_identity(self):
        session, payload = self.card_session()
        payload['event']['operator']['open_id'] = 'private-other-user'
        self.inbound(session, payload)
        self.until(lambda: len(self.sockets[0].acks) == 2)
        toast = json.loads(base64.b64decode(self.sockets[0].acks[-1]['data']))['toast']
        self.assertEqual(toast, {'type': 'error', 'content': 'CARD_ACCESS_DENIED'})
        self.assertEqual(self.card_rows('event'), [])
        self.assertTrue(session.close())
        self.settled(session)

    def test_failed_callback_ack_retains_transaction_and_replay_does_not_save_twice(self):
        session, payload = self.card_session()
        self.sockets[0].write_failure = True
        self.inbound(session, payload)
        self.settled(session, 'ATTACHMENT_SDK_WRITE_FAILED')
        self.assertEqual(self.card_rows('action')[0]['state'], 'APPLIED')
        before = self.rows('poe_text_settings')
        second = self.make_session()
        second.__enter__()
        self.inbound(second, payload)
        self.until(lambda: len(self.sockets[-1].acks) == 1 and all(r['state'] == 'SENT' for r in self.rows('outbox')))
        self.assertEqual(self.rows('poe_text_settings'), before)
        self.assertEqual(len(self.card_rows('event')), 1)
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(sum('网页参数已保存' in item['content'] for item in self.transport.items), 1)
        self.assertTrue(second.close())
        self.settled(second)

    def test_storage_failure_returns_error_and_never_confirms_parameter_save(self):
        session, payload = self.card_session()
        before = self.rows('poe_text_settings')
        with patch('bridge.card_settings_preview.Store.emit', side_effect=sqlite3.OperationalError('private-failure')):
            self.inbound(session, payload)
            self.until(lambda: len(self.sockets[0].acks) == 2)
        toast = json.loads(base64.b64decode(self.sockets[0].acks[-1]['data']))['toast']
        self.assertEqual(toast, {'type': 'error', 'content': 'CARD_STORAGE_UNAVAILABLE'})
        self.assertEqual(self.rows('poe_text_settings'), before)
        self.assertEqual(self.card_rows('event'), [])
        self.assertTrue(session.close())
        self.settled(session)

    def test_disabled_card_runtime_keeps_text_ack_and_no_card_registration(self):
        self.cards_enabled = False
        session = self.make_session()
        session.__enter__()
        self.inbound(session, event('/settings', message_id='disabled-settings'))
        self.until(lambda: len(self.sockets[0].acks) == 1)
        self.assertEqual(self.sockets[0].acks[0]['code'], 200)
        self.assertIsNone(session.runtime._gateway.__dict__.get('controller'))
        handler = session.runtime.build_event_handler()
        # The real dispatcher rejects an unregistered callback; no app dispatch is emulated.
        token = {'v': 1, 'action_id': 'a' * 32, 'nonce': 'b' * 64}
        self.assertEqual(handler._callback_processor_map, {})
        with self.assertRaisesRegex(Exception, 'processor not found, type: card.action.trigger'):
            handler._do_without_validation(json.dumps(callback(token)).encode())
        self.assertEqual(self.card_rows('action'), [])
        self.assertTrue(session.close())
        self.settled(session)

    def test_sdk_type_whitelist_rejects_unknown_runtime_subclasses(self):
        class UnknownRuntime(CardOwnerTextRuntime):
            pass
        runtime = UnknownRuntime(self.store, self.catalog, self.config, self.transport)
        self.addCleanup(runtime.close, 5)
        with self.assertRaisesRegex(BridgeError, 'CONFIGURATION_INVALID'):
            AttachmentSdkSession(runtime, client_factory=self.factory)
        class UnknownOriginalRuntime(AttachmentPreviewRuntime):
            pass
        original = UnknownOriginalRuntime(self.store, self.catalog, self.config, self.transport,
                                           resource_source=None, owner_text=True)
        self.addCleanup(original.close, 5)
        with self.assertRaisesRegex(BridgeError, 'CONFIGURATION_INVALID'):
            AttachmentSdkSession(original, client_factory=self.factory)

    def test_official_injected_transport_builds_interactive_request_and_parses_response(self):
        session, _ = self.card_session()
        from lark_oapi.api.im.v1 import CreateMessageResponse
        from types import SimpleNamespace
        calls = []
        def create(request):
            calls.append(request)
            return CreateMessageResponse({'code': 0, 'data': {
                'message_id': 'official-synthetic', 'chat_id': 'chat-alice', 'msg_type': 'interactive', 'deleted': False}})
        transport = OfficialCardTransport(SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(
            message=SimpleNamespace(create=create)))))
        ack = transport(self.cards[0])
        self.assertEqual(ack, CardAcknowledgement('official-synthetic', 'chat-alice'))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].request_body.receive_id, self.scope.chat_id)
        self.assertEqual(calls[0].request_body.uuid, self.cards[0].send_id)
        self.assertEqual(calls[0].request_body.msg_type, 'interactive')
        self.assertTrue(session.close())
        self.settled(session)
