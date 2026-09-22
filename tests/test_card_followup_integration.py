"""Completed attachments and explicit card metadata coexist in one temporary DB."""
from bridge.card_gateway import CardGateway
from bridge.card_gateway_storage import CardGatewayRecords, initialize_card_storage
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from attachment_followup_fixture import FollowupFixture


class CardMetadataFollowupIntegrationTests(FollowupFixture):
    def test_explicit_card_metadata_does_not_change_completed_attachment_or_enable_mixed_cards(self):
        self.assertTrue(self.runtime.close(5))
        before_task = dict(self.store.task(self.origin_id))
        before_files = self.rows('attachment_files')
        before_uploads = self.rows('attachment_upload_jobs')
        before_usage = self.used()
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store, self.scope, gateway_lock=gate, executor_lock=executor)
        # The fixture stores its active instance under the factory method name.
        # Restore method lookup before constructing the replacement runtime.
        del self.runtime
        self.runtime = self.ready()
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_OWNER_TEXT_REQUIRED'):
            CardGateway(self.runtime._gateway, enabled=True, card_transport=lambda _: None)
        self.assertEqual(self.command(self.runtime, 'still disabled without followup opt-in')['code'],
                         'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')
        self.assertEqual(self.used(), before_usage)
        self.enable(); self.claim('synthetic followup with independent card metadata')
        self.finish('synthetic confirmed continuation')
        self.assertEqual(dict(self.store.task(self.origin_id)), before_task)
        self.assertEqual(self.rows('attachment_files'), before_files)
        self.assertEqual(self.rows('attachment_upload_jobs'), before_uploads)
        self.assertEqual(self.used(), before_usage + 1)
        with self.store.transaction() as c:
            records = CardGatewayRecords(self.store, self.scope)
            self.assertEqual({kind: records.count(c, kind) for kind in ('action', 'delivery', 'request', 'event')},
                             {'action': 0, 'delivery': 0, 'request': 0, 'event': 0})
