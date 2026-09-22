"""Real SDK frames over synthetic sockets, plus explicit mixed entry checks."""
import base64
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import time
import unittest
from unittest.mock import patch

from bridge.attachment_acceptance import FORMAT, PDF_FORMAT, PNG_FORMAT
from bridge.attachment_formats import PDF, PNG
from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.attachment_transfer import canonical
from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway_runtime import CardMixedOwnerRuntime
from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from bridge.owner_mixed_entry import mixed_status, _card_preflight
from bridge.poe_test import BOT, ENTRY, fingerprint
from test_attachment_sdk_session import SdkSessionFixture, tearDownModule
from test_card_settings_preview import callback
from test_m1 import event
import test_mixed_cards as card_fixtures
from pdf_fixture import pdf_bytes
from png_fixture import png_bytes


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'optional official Feishu SDK required')
class MixedCardSdkTests(SdkSessionFixture):
    fresh_attachment_topic = True

    def setUp(self):
        super().setUp()
        self.store = OwnerTextGatewayStore7(self.store.path)
        draft = next(r for r in self.rows('attachment_drafts') if r['id']==self.draft_id)
        manifest = json.loads(draft['manifest'])
        case = {'format':FORMAT,'case_id':'c'*32,'scope':self.policy['scope'],'grant_id':self.policy['grant_id'],
            'policy_sha256':fingerprint(self.policy),'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),
            'expires_at':min(time.time()+600,self.policy['expires_at']),'max_questions':1,
            'purpose':'synthetic mixed cards SDK routing','question':manifest['question'],
            'files':[{k:f[k] for k in ('name','size','sha256','mime')} for f in manifest['files']],
            'synthetic':True,'stop_on_unknown':True}
        (self.root/'.local/attachment-acceptance.json').write_bytes(canonical(case))
        self.assertTrue(self.send('/files clear')['ok'])
        with ProcessLock(self.root/'.local/gateway.lock') as gate, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store,self.scope,gateway_lock=gate,executor_lock=executor)
        self.cards, self.cards_enabled = [], True

    def card_transport(self,envelope):
        self.cards.append(envelope)
        return CardAcknowledgement('mixed-sdk-card-'+str(len(self.cards)),self.scope.chat_id)

    def runtime(self,**options):
        runtime = CardMixedOwnerRuntime(self.store,self.catalog,self.config,self.transport,
            resource_source=self.source,card_callbacks=self.cards_enabled,card_transport=self.card_transport,
            poll_interval=.02,heartbeat_interval=.05,startup_timeout=2,shutdown_timeout=.5,**options)
        self.addCleanup(runtime.close,5)
        return runtime

    def card_rows(self,kind):
        with self.store.transaction() as c:
            return CardGatewayRecords(self.store,self.scope).all(c,kind)

    def card_session(self):
        session = self.connected()
        self.inbound(session,event('/settings-card verbosity "low"',message_id='mixed-sdk-request'))
        self.until(lambda:len(self.cards)==1 and self.card_rows('delivery')[0]['state']=='SENT'
                   and len(self.sockets[-1].acks)==1)
        token=json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        return session,callback(token,message_id='mixed-sdk-card-1')

    def test_one_sdk_dispatches_real_card_response_and_subsequent_attachment_commands(self):
        session,payload=self.card_session();before=self.used();run=self.health_value()['run_id']
        self.inbound(session,payload)
        self.until(lambda:len(self.sockets[0].acks)==2)
        response=json.loads(base64.b64decode(self.sockets[0].acks[-1]['data']))
        self.assertEqual(response['toast']['type'],'success')
        self.assertEqual(response['card']['type'],'raw')
        self.assertIn('已保存',json.dumps(response['card']['data'],ensure_ascii=False))
        self.assertNotIn('"button"',json.dumps(response['card']['data']))
        self.inbound(session,event('/files new',message_id='mixed-sdk-new-draft'))
        self.until(lambda:len(self.sockets[0].acks)==3)
        self.assertEqual(len(self.clients),1);self.assertEqual(session.runtime.status['workers_alive'],3)
        self.assertEqual(self.health_value()['run_id'],run);self.assertEqual(self.used(),before)
        self.assertEqual(self.card_rows('action')[0]['state'],'APPLIED')
        self.assertTrue(session.close());self.settled(session)

    def test_lost_callback_ack_and_reconnect_do_not_save_or_send_card_twice(self):
        session,payload=self.card_session();self.sockets[0].write_failure=True
        self.inbound(session,payload)
        self.settled(session,'ATTACHMENT_SDK_WRITE_FAILED')
        self.assertEqual(self.card_rows('action')[0]['state'],'APPLIED')
        before=self.rows('poe_text_settings')
        second=self.connected();self.inbound(second,payload)
        self.until(lambda:len(self.sockets[-1].acks)==1 and all(r['state']=='SENT' for r in self.rows('outbox')))
        self.assertEqual(self.rows('poe_text_settings'),before)
        self.assertEqual(len(self.card_rows('event')),1);self.assertEqual(len(self.cards),1)
        self.assertEqual(sum('网页参数已保存' in item['content'] for item in self.transport.items),1)
        self.assertTrue(second.close());self.settled(second)

    def test_disabled_flag_does_not_register_card_callbacks(self):
        self.cards_enabled=False;session=self.connected()
        self.inbound(session,event('/settings',message_id='mixed-disabled-status'))
        self.until(lambda:len(self.sockets[0].acks)==1)
        handler=session.runtime.build_event_handler()
        self.assertEqual(handler._callback_processor_map,{})
        token={'v':1,'action_id':'a'*32,'nonce':'b'*64}
        with self.assertRaisesRegex(Exception,'processor not found, type: card.action.trigger'):
            handler._do_without_validation(json.dumps(callback(token)).encode())
        self.assertEqual(self.card_rows('action'),[])
        self.assertTrue(session.close());self.settled(session)

    def test_raw_card_frame_does_not_become_a_new_decoder_path(self):
        session,payload=self.card_session();frame=self.frame(payload)
        for header in frame.headers:
            if header.key=='type':header.value='card'
        session._loop.call_soon_threadsafe(self.sockets[0].inbox.put_nowait,frame.SerializeToString())
        self.inbound(session,event('/settings',message_id='mixed-after-raw-card'))
        self.until(lambda:len(self.sockets[0].acks)==2)
        self.assertEqual(self.card_rows('event'),[])
        self.assertEqual(self.card_rows('action')[0]['state'],'BOUND')
        self.assertTrue(session.close());self.settled(session)

    def test_sdk_still_rejects_unknown_mixed_runtime_subclasses(self):
        class UnknownMixedRuntime(CardMixedOwnerRuntime):pass
        runtime=UnknownMixedRuntime(self.store,self.catalog,self.config,self.transport,resource_source=self.source)
        self.addCleanup(runtime.close,5)
        with self.assertRaisesRegex(BridgeError,'CONFIGURATION_INVALID'):
            AttachmentSdkSession(runtime,client_factory=self.factory)


class MixedCardEntryTests(unittest.TestCase):
    def test_cli_passes_explicit_flag_without_starting_a_second_entry(self):
        from bridge import __main__ as main
        with patch('sys.argv',['bridge','feishu-owner-mixed','--enable-cards']), \
             patch('bridge.owner_mixed_entry.run_mixed') as run:
            main.main()
            run.assert_called_once_with(main.ROOT,enable_cards=True)

    def test_cli_default_remains_disabled(self):
        from bridge import __main__ as main
        with patch('sys.argv',['bridge','feishu-owner-mixed']),patch('bridge.owner_mixed_entry.run_mixed') as run:
            main.main()
            run.assert_called_once_with(main.ROOT,enable_cards=False)

    def test_cli_status_is_only_readonly_preflight(self):
        from bridge import __main__ as main
        with patch('sys.argv',['bridge','mixed-owner-status','--enable-cards']), \
             patch('bridge.owner_mixed_entry.mixed_status',return_value={'ok':True}) as status, \
             patch('bridge.owner_mixed_entry.run_mixed') as run,redirect_stdout(io.StringIO()):
            self.assertEqual(main.main(),0)
            status.assert_called_once_with(main.ROOT,enable_cards=True);run.assert_not_called()

    def test_candidate_policy_is_rejected_before_card_storage_is_read(self):
        with patch('bridge.card_gateway_entry.status') as status:
            with self.assertRaisesRegex(BridgeError,'POE_MULTI_TEXT_CARDS_UNAVAILABLE'):
                _card_preflight(Path('synthetic-unused'),{'v':2})
            status.assert_not_called()


@unittest.skipUnless(importlib.util.find_spec('pypdf'),'optional PDF parser required')
class MixedPdfCardSmokeTests(card_fixtures.MixedCardFixture):
    attachment_profile=PDF
    attachment_contents=[('mixed-card.pdf',pdf_bytes())]
    case_format=PDF_FORMAT

    def test_pdf_profile_stays_frozen_when_cards_are_enabled(self):
        before=self.snapshot();status=mixed_status(self.root,enable_cards=True)
        self.assertTrue(status['ok'] and status['settings_cards_enabled'])
        self.assertEqual(self.snapshot(),before)
        runtime=self.blank();self.assertEqual(runtime._gateway.attachment_drafts.profile,PDF)
        _,payload=self.delivered(runtime);self.assertTrue(runtime.accept_card(payload)['ok'])
        self.assertEqual(self.health_value()['attachment_file_profile'],PDF)


class MixedPngCardSmokeTests(card_fixtures.MixedCardFixture):
    attachment_profile=PNG
    attachment_contents=[('mixed-card.png',png_bytes())]
    case_format=PNG_FORMAT

    def test_png_profile_stays_frozen_when_cards_are_enabled(self):
        runtime=self.blank();self.assertEqual(runtime._gateway.attachment_drafts.profile,PNG)
        _,payload=self.delivered(runtime);self.assertTrue(runtime.accept_card(payload)['ok'])
        self.assertEqual(self.health_value()['attachment_file_profile'],PNG)
