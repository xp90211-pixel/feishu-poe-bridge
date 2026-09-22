"""Official EVENT decoding and form response over a synthetic socket only."""
import base64
import json
import threading
import unittest

from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway_runtime import CardOwnerTextRuntime
from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from test_attachment_sdk_session import SdkSessionFixture, tearDownModule
from test_card_settings_preview import HAS_SDK
from test_card_form import form_callback, SAVED
from test_m1 import event


@unittest.skipUnless(HAS_SDK, 'optional official Feishu SDK is not installed')
class FormEventSdkTests(SdkSessionFixture):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.send('/files clear')['ok'])
        self.store = OwnerTextGatewayStore7(self.store.path)
        with ProcessLock(self.root/'.local/gateway.lock') as gate, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store,self.scope,gateway_lock=gate,executor_lock=executor)
        self.cards = []

    def card_transport(self,envelope):
        self.cards.append(envelope)
        return CardAcknowledgement('sdk-form-1', self.scope.chat_id)

    def runtime(self,**options):
        runtime = CardOwnerTextRuntime(self.store,self.catalog,self.config,self.transport,
            card_callbacks=True,card_transport=self.card_transport,poll_interval=.02,
            heartbeat_interval=.05,startup_timeout=2,shutdown_timeout=.5,**options)
        self.addCleanup(runtime.close,5)
        return runtime

    def sent(self):
        with self.store.transaction() as c:
            rows=CardGatewayRecords(self.store,self.scope).all(c,'delivery')
            return len(rows)==1 and rows[0]['state']=='SENT'

    def test_event_decoder_preserves_whole_form_and_ack_replaces_old_editable_card(self):
        session=self.make_session(); session.__enter__()
        self.inbound(session,event('/settings-form',message_id='sdk-form-request'))
        self.until(lambda:len(self.cards)==1 and self.sent() and len(self.sockets[-1].acks)==1)
        token=json.loads(self.cards[0].content)['elements'][1]['elements'][-1]['value']
        self.inbound(session,form_callback(token,message_id='sdk-form-1'))
        self.until(lambda:len(self.sockets[0].acks)==2)
        response=json.loads(base64.b64decode(self.sockets[0].acks[-1]['data']))
        self.assertEqual(response['toast']['type'],'success')
        self.assertEqual(response['card']['type'],'raw')
        self.assertNotIn('"form"',json.dumps(response['card']['data']))
        row=self.rows('poe_text_settings')[0]
        self.assertEqual(json.loads(row['settings']),SAVED)
        self.assertEqual(row['version'],2)
        # close() initiates cleanup and may report pending. ACK delivery does
        # not imply the SDK loop/workers have already drained within 0.5 s.
        session.close(0)
        self.settled(session)

    def test_pending_socket_close_is_not_success_until_owned_resources_settle(self):
        session=self.make_session(); session.__enter__()
        self.until(lambda:len(self.sockets)==1)
        release=threading.Event(); self.addCleanup(release.set)
        self.sockets[0].close_release=release
        try:
            self.assertFalse(session.close(0))
            self.assertTrue(self.sockets[0].close_started.wait(2))
            self.assertFalse(session.wait_closed(0))
            self.assertFalse(session.status['sdk_cleanup_complete'])
        finally:
            release.set()
        # Bounded wait plus CLOSED, no owned tasks/workers, released locks,
        # restored SDK globals and both dead threads, not just an exit flag.
        self.settled(session)
