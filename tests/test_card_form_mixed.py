"""Multi-field forms retain mixed-topic/draft and unknown-send guards offline."""
import json

from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway_runtime import CardMixedOwnerRuntime
from bridge.card_gateway_storage import initialize_card_storage
from bridge.lock import ProcessLock
from bridge.card_review import CardReview7
from bridge.card_review_records import DECISION
from test_mixed_cards import MixedCardFixture
from test_card_form import FormFixture, form_callback, VALUES, SAVED
from attachment_followup_fixture import FollowupFixture


class MixedFormTests(MixedCardFixture):
    def form(self, runtime):
        self.assertTrue(self.command(runtime, '/settings-form')['ok'])
        self.until(lambda: len(self.cards)==1 and self.records('delivery')[0]['state']=='SENT')
        token = json.loads(self.cards[0].content)['elements'][1]['elements'][-1]['value']
        return form_callback(token, message_id='mixed-card-1')

    def test_draft_blocks_new_form_and_previously_bound_submission(self):
        runtime = self.blank(); payload = self.form(runtime); before = self.settings(); used = self.used()
        self.assertTrue(self.command(runtime, '/files new')['ok'])
        self.assertEqual(self.command(runtime, '/settings-form')['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings(), before); self.assertEqual(self.used(), used)
        self.assertEqual(len(self.cards), 1)

    def test_all_unfinished_draft_states_block_new_form(self):
        runtime = self.ready(); before = self.settings()
        for state in ('OPEN', 'BLOCKED', 'SEALED'):
            with self.subTest(state=state), self.store.transaction() as c:
                c.execute('UPDATE attachment_drafts SET state=? WHERE id=?', (state,self.draft_id))
            self.assertEqual(self.command(runtime, '/settings-form')['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings(), before); self.assertEqual(self.cards, [])

    def test_running_text_snapshot_is_unchanged_by_three_field_save(self):
        runtime = self.blank(); payload = self.form(runtime)
        self.text_host(); self.claim('synthetic running question')
        before = dict(self.store.task(self.job['task_id'])); used = self.used()
        self.assertEqual(before['state'], 'RUNNING')
        self.assertTrue(runtime.accept_card(payload)['ok'])
        self.assertEqual(dict(self.store.task(self.job['task_id'])), before)
        self.assertEqual(self.settings()[1], SAVED); self.assertEqual(self.used(), used)
        self.host.close()


class CompletedTopicFormTests(FollowupFixture):
    def test_completed_attachment_topic_blocks_form_until_new_topic(self):
        before = dict(self.store.task(self.origin_id)); files = self.rows('attachment_files'); used = self.used()
        self.assertTrue(self.runtime.close(5))
        with ProcessLock(self.root/'.local/gateway.lock') as gate, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store,self.scope,gateway_lock=gate,executor_lock=executor)
        cards = []
        def transport(envelope):
            cards.append(envelope)
            return CardAcknowledgement('completed-form', self.scope.chat_id)
        runtime = CardMixedOwnerRuntime(self.store,self.catalog,self.config,self.transport,
            resource_source=self.source,card_callbacks=True,card_transport=transport,
            poll_interval=.02,heartbeat_interval=.05,startup_timeout=2,shutdown_timeout=.5)
        self.addCleanup(runtime.close,5); runtime.__enter__()
        self.assertEqual(self.command(runtime,'/settings-form')['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertTrue(self.command(runtime,'/new')['ok'])
        self.assertTrue(self.command(runtime,'/settings-form')['ok'])
        self.until(lambda:len(cards)==1)
        self.assertEqual(dict(self.store.task(self.origin_id)), before)
        self.assertEqual(self.rows('attachment_files'),files); self.assertEqual(self.used(),used)


class UnknownFormReviewTests(FormFixture):
    def test_close_without_retry_preserves_unknown_form_and_rejects_late_callback(self):
        requested = self.request_form(); envelopes = []
        def unknown(envelope): envelopes.append(envelope); return None
        self.gateway.delivery.send_once(requested['send_id'],unknown)
        reviewer = CardReview7(self.store,self.owner,clock=lambda:self.now)
        self.now += 1
        inspected = reviewer.inspect(requested['send_id']); used = self.rows('poe_text_grants')
        proof = dict(v=1,send_id=requested['send_id'],operator=self.owner.__dict__,decision=DECISION,
                     snapshot_sha256=inspected['snapshot_sha256'],observed_at=self.now,
                     observation='Synthetic unknown form delivery; close without retry.')
        with ProcessLock(self.root/'.local/gateway.lock') as gate, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            reviewer.close(requested['send_id'],evidence=proof,gateway_lock=gate,executor_lock=executor)
        before = self.unchanged()
        self.assertEqual(self.records('delivery')[0]['state'],'CLOSED_UNCONFIRMED')
        self.assertIsNotNone(self.records('delivery')[0]['intent_at'])
        token = json.loads(envelopes[0].content)['elements'][1]['elements'][-1]['value']
        result = self.gateway.controller.accept(form_callback(token))
        self.assertEqual(result['code'],'CARD_ACTION_CLOSED_WITHOUT_RETRY')
        self.assertEqual(self.unchanged(),before); self.assertEqual(self.rows('poe_text_grants'),used)
        self.assertEqual(len(envelopes),1)
