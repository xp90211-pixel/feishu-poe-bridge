"""Mixed cards use temporary stores and synthetic transports only."""
from concurrent.futures import ThreadPoolExecutor
import copy
import json
import sqlite3
import threading
from unittest.mock import patch

from bridge.card_delivery_preview import CardAcknowledgement
from bridge.card_gateway import CardGateway
from bridge.card_gateway_runtime import CardMixedOwnerRuntime
from bridge.card_gateway_storage import CardGatewayRecords, PREFIX, initialize_card_storage
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_followup import configure
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_mixed_entry import mixed_status, run_mixed
from bridge.attachment_transfer import canonical
from bridge.poe_text import history_hash
from test_card_settings_preview import callback
from test_owner_mixed import MixedFixture
from attachment_followup_fixture import FollowupFixture


class MixedCardFixture(MixedFixture):
    initialize_cards = True
    cards_enabled = True

    def setUp(self):
        super().setUp()
        self.cards = []
        if self.initialize_cards:
            with ProcessLock(self.root/'.local/gateway.lock') as gate, \
                 ProcessLock(self.root/'.local/browser-executor.lock') as executor:
                initialize_card_storage(self.store, self.scope, gateway_lock=gate, executor_lock=executor)

    def card_transport(self, envelope):
        self.cards.append(envelope)
        return CardAcknowledgement('mixed-card-'+str(len(self.cards)), self.scope.chat_id)

    def runtime(self, **options):
        self.assertTrue(options.pop('owner_mixed', True))
        timing = dict(poll_interval=.02, heartbeat_interval=.05, startup_timeout=2, shutdown_timeout=.5)
        timing.update(options)
        result = CardMixedOwnerRuntime(self.store, self.catalog, self.config, self.transport,
            resource_source=self.source, card_callbacks=self.cards_enabled, card_transport=self.card_transport, **timing)
        def close():
            host = getattr(self, 'host', None)
            if host is not None: host.close()
            self.assertTrue(result.close(5))
        self.addCleanup(close)
        return result

    def records(self, kind):
        with self.store.transaction() as c:
            return CardGatewayRecords(self.store, self.scope).all(c, kind)

    def settings(self):
        row = self.rows('poe_text_settings')[0]
        return row['version'], json.loads(row['settings'])

    def blank(self, **options):
        runtime = self.ready(**options)
        self.assertTrue(self.command(runtime, '/files clear')['ok'])
        self.assertTrue(self.command(runtime, '/new')['ok'])
        return runtime

    def delivered(self, runtime):
        result = self.command(runtime, '/settings-card verbosity "low"')
        self.assertTrue(result['ok'], result)
        self.until(lambda: len(self.cards)==1 and self.records('delivery')[0]['state']=='SENT')
        token = json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        return result, callback(token, message_id='mixed-card-1')


class MixedCardAdmissionTests(MixedCardFixture):
    def test_card_save_and_duplicate_callbacks_keep_one_receipt_and_current_version(self):
        runtime = self.blank(); before = self.settings(); usage = self.used()
        _, payload = self.delivered(runtime)
        saved = runtime.accept_card(payload)
        self.assertTrue(saved['ok'], saved)
        self.assertEqual(self.settings(), (before[0]+1, {**before[1], 'verbosity':'low'}))
        self.assertTrue(runtime.accept_card(payload)['duplicate'])
        again = copy.deepcopy(payload); again['header']['event_id'] = 'mixed-second-event'
        self.assertTrue(runtime.accept_card(again)['duplicate'])
        self.assertEqual(len(self.records('action')), 1)
        self.assertEqual(sum('网页参数已保存' in r['content'] for r in self.rows('outbox')), 1)
        self.assertEqual(self.used(), usage)
        card = runtime._gateway.controller.callback_card(saved)
        self.assertIn('已保存', json.dumps(card, ensure_ascii=False))
        self.assertNotIn('"button"', json.dumps(card))

    def test_saved_parameters_do_not_retarget_already_queued_text(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        before = self.command(runtime, 'synthetic question before card')
        frozen = dict(self.store.task(before['task_id']))
        self.assertTrue(runtime.accept_card(payload)['ok'])
        after = self.command(runtime, 'synthetic question after card')
        self.assertTrue(after['ok'], after)
        self.assertEqual(dict(self.store.task(before['task_id'])), frozen)
        original = json.loads(frozen['snapshot'])
        next_snapshot = json.loads(self.store.task(after['task_id'])['snapshot'])
        self.assertEqual(original['settings']['verbosity'], 'medium')
        self.assertEqual(next_snapshot['settings']['verbosity'], 'low')
        self.assertEqual(next_snapshot['config_version'], original['config_version']+1)

    def test_same_value_does_not_increase_version(self):
        runtime = self.blank()
        self.assertTrue(self.command(runtime, '/set verbosity "low"')['ok'])
        before = self.settings(); _, payload = self.delivered(runtime)
        self.assertTrue(runtime.accept_card(payload)['ok'])
        self.assertEqual(self.settings(), before)

    def test_running_text_keeps_its_snapshot_when_card_saves_next_parameters(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        self.text_host(); self.claim('synthetic already running text')
        task_id = self.job['task_id']; before = dict(self.store.task(task_id)); used = self.used()
        self.assertEqual(before['state'], 'RUNNING')
        self.assertTrue(runtime.accept_card(payload)['ok'])
        self.assertEqual(dict(self.store.task(task_id)), before)
        self.assertEqual(self.used(), used)
        self.assertEqual(self.settings()[1]['verbosity'], 'low')
        self.host.close()

    def test_each_identity_dimension_and_nonce_or_message_must_match(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        variants = [('app', ('header','app_id')), ('tenant', ('header','tenant_key')),
                    ('user', ('event','operator','open_id')), ('chat', ('event','context','open_chat_id')),
                    ('message', ('event','context','open_message_id')), ('nonce', ('event','action','value','nonce'))]
        for name, path in variants:
            with self.subTest(name=name):
                bad = copy.deepcopy(payload); value = bad
                for key in path[:-1]: value = value[key]
                value[path[-1]] = 'wrong-synthetic-value'
                self.assertFalse(runtime.accept_card(bad)['ok'])
                self.assertEqual(self.settings(), before)
        self.assertEqual(self.records('event'), [])

    def test_draft_blocks_new_card_and_bound_callback_without_changing_parameters(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        self.assertTrue(self.command(runtime, '/files new')['ok'])
        result = self.command(runtime, '/settings-card verbosity "high"')
        self.assertEqual(result['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertIn('/new', result['text'])
        result = runtime.accept_card(payload)
        self.assertEqual(result['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.records('action')[0]['state'], 'REJECTED')
        self.assertIn('冻结参数', runtime._gateway.controller.toast(result))

    def test_all_unfinished_draft_states_block_card_creation(self):
        runtime = self.ready(); before = self.settings()
        for state in ('OPEN', 'BLOCKED', 'SEALED'):
            with self.subTest(state=state), self.store.transaction() as c:
                c.execute('UPDATE attachment_drafts SET state=? WHERE id=?', (state, self.draft_id))
            result = self.command(runtime, '/settings-card verbosity "low"')
            self.assertEqual(result['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.cards, [])

    def test_new_topic_rejects_old_card(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        self.assertTrue(self.command(runtime, '/new')['ok'])
        before = self.settings()
        self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_SESSION_CHANGED')
        self.assertEqual(self.settings(), before)

    def test_other_parameter_change_rejects_old_card(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        self.assertTrue(self.command(runtime, '/set web_search false')['ok'])
        before = self.settings()
        self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_VERSION_CONFLICT')
        self.assertEqual(self.settings(), before)

    def test_case_change_rejects_requests_and_callbacks_before_heartbeat(self):
        runtime = self.blank(heartbeat_interval=5); _, payload = self.delivered(runtime); before = self.settings()
        self.case['purpose'] = 'changed synthetic case'
        self.case_path.write_bytes(canonical(self.case))
        self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_ACCESS_DENIED')
        self.assertIsNone(self.command(runtime, '/settings-card verbosity "high"'))
        self.assertEqual(len(self.records('action')), 1)
        self.assertEqual(self.settings(), before)

    def test_prepared_card_is_cancelled_if_attachment_draft_appears_before_send(self):
        runtime = self.blank(); entered, release = threading.Event(), threading.Event()
        delivery = runtime._gateway.delivery; original = delivery.send_once
        def gated(*args):
            entered.set()
            if not release.wait(3): raise AssertionError('controlled sender was not released')
            return original(*args)
        with patch.object(delivery, 'send_once', gated):
            self.assertTrue(self.command(runtime, '/settings-card verbosity "low"')['ok'])
            try:
                self.assertTrue(entered.wait(2))
                self.assertTrue(self.command(runtime, '/files new')['ok'])
            finally: release.set()
            self.until(lambda:self.records('delivery')[0]['state']=='CANCELLED')
        self.assertEqual(self.records('delivery')[0]['code'], 'CARD_SEND_ATTACHMENT_ACTIVE')
        self.assertEqual(self.cards, [])

    def test_case_replacement_prevents_transport_for_a_prepared_card(self):
        runtime = self.blank(heartbeat_interval=5); entered, release = threading.Event(), threading.Event()
        delivery = runtime._gateway.delivery; original = delivery.send_once
        def gated(*args):
            entered.set()
            if not release.wait(3): raise AssertionError('controlled sender was not released')
            return original(*args)
        with patch.object(delivery, 'send_once', gated):
            self.assertTrue(self.command(runtime, '/settings-card verbosity "low"')['ok'])
            try:
                self.assertTrue(entered.wait(2))
                self.case['purpose']='replaced before card send'
                self.case_path.write_bytes(canonical(self.case))
            finally: release.set()
            self.until(lambda:runtime.wait_closed(0),timeout=5)
        self.assertEqual(self.cards, [])
        self.assertEqual(self.records('delivery')[0]['state'], 'PREPARED')
        self.assertIsNone(self.records('delivery')[0]['intent_at'])

    def test_unknown_card_delivery_is_not_resent_or_bound(self):
        runtime = self.blank(); before = self.settings()
        def unknown(envelope):
            self.cards.append(envelope)
            return None
        runtime._gateway.card_transport = unknown
        self.assertTrue(self.command(runtime, '/settings-card verbosity "low"')['ok'])
        self.until(lambda:self.records('delivery')[0]['state']=='UNKNOWN')
        original = self.records('delivery')[0]
        runtime._gateway.delivery.send_once(original['id'], unknown)
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(self.records('delivery')[0], original)
        token = json.loads(self.cards[0].content)['elements'][1]['actions'][0]['value']
        self.assertEqual(runtime.accept_card(callback(token,message_id='unconfirmed-card'))['code'], 'CARD_ACTION_NOT_BOUND')
        self.assertEqual(self.settings(), before)

    def test_completed_callback_stays_duplicate_after_a_new_attachment_draft(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        self.assertTrue(runtime.accept_card(payload)['ok']); before = self.settings()
        self.assertTrue(self.command(runtime, '/files new')['ok'])
        result = runtime.accept_card(payload)
        self.assertTrue(result['ok'] and result['duplicate'])
        self.assertEqual(self.settings(), before)
        self.assertEqual(sum('网页参数已保存' in r['content'] for r in self.rows('outbox')), 1)

    def test_queued_attachment_in_another_topic_still_blocks_new_cards(self):
        runtime = self.blank()
        text_topic = self.rows('poe_text_current')[0]['session_id']
        task_id = self.enqueue_attachment(runtime)
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_current SET session_id=? WHERE scope=?',(text_topic,self.scope.key()))
        before = dict(self.store.task(task_id)); uploads = self.rows('attachment_upload_jobs')
        result = self.command(runtime, '/settings-card verbosity "low"')
        self.assertEqual(result['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(dict(self.store.task(task_id)), before)
        self.assertEqual(self.rows('attachment_upload_jobs'), uploads)
        self.assertEqual(self.cards, [])

    def test_running_and_review_attachment_in_old_topic_block_without_resetting_it(self):
        runtime = self.blank(); text_topic = self.rows('poe_text_current')[0]['session_id']
        task_id = self.enqueue_attachment(runtime)
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_current SET session_id=? WHERE scope=?', (text_topic,self.scope.key()))
        with AttachmentHostSession(self.repo,poll_interval=.02) as host:
            host.start_transfer(task_id,tab_id=12,document_id='synthetic-card-document',
                target_url=self.case['entry_url'],observed_history_sha256=history_hash([]))
            before = dict(self.store.task(task_id)); uploads = self.rows('attachment_upload_jobs'); used = self.used()
            self.assertEqual(before['state'], 'RUNNING')
            self.assertEqual(self.command(runtime, '/settings-card verbosity "low"')['code'], 'CARD_ATTACHMENT_ACTIVE')
            self.assertEqual(dict(self.store.task(task_id)), before)
            self.assertEqual(self.rows('attachment_upload_jobs'), uploads); self.assertEqual(self.used(), used)
        before = dict(self.store.task(task_id)); uploads = self.rows('attachment_upload_jobs')
        self.assertEqual(before['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.command(runtime, '/settings-card verbosity "low"')['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(dict(self.store.task(task_id)), before)
        self.assertEqual(self.rows('attachment_upload_jobs'), uploads); self.assertEqual(self.used(), used)
        self.assertEqual(self.cards, [])

    def test_expired_case_loader_cannot_admit_a_callback(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        with patch('bridge.card_gateway_mixed.load_case', side_effect=BridgeError('ATTACHMENT_ACCEPTANCE_CASE_EXPIRED')):
            self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_ACCESS_DENIED')
        self.assertEqual(self.settings(), before)

    def test_storage_failure_does_not_save_or_confirm(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        with patch.object(runtime._gateway.controller, 'attachment_active', side_effect=sqlite3.OperationalError('synthetic')):
            self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.records('action')[0]['state'], 'BOUND')

    def test_non_boolean_guard_cannot_be_treated_as_idle(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        with patch.object(runtime._gateway.controller, '_attachment_guard', return_value=None):
            self.assertEqual(runtime.accept_card(payload)['code'], 'CARD_STATE_INVALID')
        self.assertEqual(self.settings(), before)

    def test_callback_and_draft_admission_share_the_same_mutex_and_transaction_order(self):
        runtime = self.blank(); _, payload = self.delivered(runtime)
        entered, release, draft_started = threading.Event(), threading.Event(), threading.Event()
        controller = runtime._gateway.controller; original = controller.attachment_active
        def guarded(c):
            entered.set()
            if not release.wait(3): raise AssertionError('controlled callback was not released')
            return original(c)
        def create_draft():
            draft_started.set()
            return self.command(runtime, '/files new')
        with ThreadPoolExecutor(max_workers=2) as pool, patch.object(controller, 'attachment_active', guarded):
            saved = pool.submit(runtime.accept_card, payload)
            try:
                self.assertTrue(entered.wait(2))
                draft = pool.submit(create_draft)
                self.assertTrue(draft_started.wait(2)); self.assertFalse(draft.done())
            finally:
                release.set()
            self.assertTrue(saved.result(3)['ok'])
            created = draft.result(3); self.assertTrue(created['ok'], created)
        row = next(r for r in self.rows('attachment_drafts') if r['id']==created['draft_id'])
        self.assertEqual(row['parameter_version'], self.settings()[0])
        self.assertEqual(json.loads(row['parameters'])['verbosity'], 'low')

    def test_stopped_runtime_rejects_card_callback(self):
        runtime = self.blank(); _, payload = self.delivered(runtime); before = self.settings()
        self.assertTrue(runtime.close(5))
        with self.assertRaisesRegex(BridgeError, 'NOT_RUNNING'):
            runtime.accept_card(payload)
        self.assertEqual(self.settings(), before)


class MixedCardDefaultTests(MixedCardFixture):
    initialize_cards = False
    cards_enabled = False

    def test_default_disabled_needs_no_card_namespace_and_preserves_router(self):
        before = [r for r in self.rows('meta') if r['key'].startswith(PREFIX)]
        with patch('bridge.card_gateway.CardGatewayRecords', side_effect=AssertionError('disabled card storage access')):
            runtime = self.ready()
        self.assertNotIsInstance(runtime._gateway, CardGateway)
        self.assertEqual([r for r in self.rows('meta') if r['key'].startswith(PREFIX)], before)
        self.assertTrue(self.command(runtime, '/files clear')['ok'])
        self.assertTrue(self.command(runtime, 'synthetic default mixed question')['ok'])
        self.assertFalse(self.command(runtime, '/settings-card verbosity "low"')['ok'])
        self.assertEqual(self.cards, [])

    def test_status_without_flag_is_readonly_but_cards_require_prior_storage(self):
        before = self.snapshot()
        self.assertTrue(mixed_status(self.root)['ok'])
        result = mixed_status(self.root, enable_cards=True)
        self.assertEqual(result['code'], 'CARD_GATEWAY_STORAGE_REQUIRED')
        self.assertEqual(self.snapshot(), before)

    def test_missing_card_storage_stops_entry_before_secret_or_sdk_client(self):
        with patch('bridge.config.load_config') as config, patch('bridge.feishu.require_sdk') as sdk:
            with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_STORAGE_REQUIRED'):
                run_mixed(self.root, enable_cards=True)
            config.assert_not_called(); sdk.assert_not_called()

    def test_explicit_mixed_flag_does_not_relax_legacy_text_facade(self):
        runtime = self.ready()
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_OWNER_TEXT_REQUIRED'):
            CardGateway(runtime._gateway, enabled=True, card_transport=self.card_transport)
        self.assertNotIsInstance(runtime._gateway, CardGateway)

    def test_flags_require_real_booleans(self):
        self.assertEqual(mixed_status(self.root, enable_cards=1)['code'], 'CARD_GATEWAY_FLAG_INVALID')
        with self.assertRaisesRegex(BridgeError, 'CARD_GATEWAY_FLAG_INVALID'):
            run_mixed(self.root, enable_cards=1)


class MixedCardCompletedAttachmentTests(FollowupFixture):
    def card_runtime(self):
        self.assertTrue(self.runtime.close(5))
        with ProcessLock(self.root/'.local/gateway.lock') as gate, \
             ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            initialize_card_storage(self.store, self.scope, gateway_lock=gate, executor_lock=executor)
        sent = []
        def transport(envelope):
            sent.append(envelope)
            return CardAcknowledgement('completed-topic-card', self.scope.chat_id)
        runtime = CardMixedOwnerRuntime(self.store,self.catalog,self.config,self.transport,
            resource_source=self.source,card_callbacks=True,card_transport=transport,
            poll_interval=.02,heartbeat_interval=.05,startup_timeout=2,shutdown_timeout=.5)
        self.addCleanup(runtime.close,5); runtime.__enter__()
        return runtime, sent

    def test_completed_attachment_topic_blocks_cards_until_new_without_touching_origin(self):
        before = dict(self.store.task(self.origin_id))
        files, uploads, used = self.rows('attachment_files'), self.rows('attachment_upload_jobs'), self.used()
        runtime, sent = self.card_runtime()
        rejected = self.command(runtime, '/settings-card verbosity "low"')
        self.assertEqual(rejected['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertTrue(self.command(runtime, '/new')['ok'])
        self.assertTrue(self.command(runtime, '/settings-card verbosity "low"')['ok'])
        self.until(lambda:len(sent)==1)
        self.assertEqual(dict(self.store.task(self.origin_id)), before)
        self.assertEqual(self.rows('attachment_files'), files)
        self.assertEqual(self.rows('attachment_upload_jobs'), uploads)
        self.assertEqual(self.used(), used)

    def test_attachment_followup_in_an_old_topic_still_blocks_new_cards(self):
        runtime, sent = self.card_runtime()
        self.assertTrue(configure(self.root, self.origin_id)['ok'])
        result = self.command(runtime, 'synthetic pending attachment followup')
        self.assertTrue(result['ok'], result); task_id = result['task_id']
        before = dict(self.store.task(task_id)); used = self.used()
        self.assertIn('attachment_followup', json.loads(before['snapshot']))
        with self.store.transaction() as c:
            empty_topic = c.execute('SELECT id FROM poe_text_sessions WHERE id<>? ORDER BY created LIMIT 1',
                (self.origin_snapshot['session_id'],)).fetchone()['id']
            # Fixture-only pointer change proves old-topic task guards separately.
            c.execute('UPDATE poe_text_current SET session_id=? WHERE scope=?', (empty_topic,self.scope.key()))
        self.assertEqual(self.command(runtime, '/settings-card verbosity "low"')['code'], 'CARD_ATTACHMENT_ACTIVE')
        self.assertEqual(dict(self.store.task(task_id)), before)
        self.assertEqual(self.used(), used); self.assertEqual(sent, [])
