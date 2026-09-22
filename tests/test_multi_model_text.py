"""Synthetic, offline contracts. None of these tests contact Poe or Feishu."""
from contextlib import closing
from dataclasses import replace
import json
import queue
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from bridge import poe_channels as channels
from bridge import poe_parameters as parameters
from bridge.attachment_migration import catalog_digest, migrate_schema7, TARGET_CATALOG
from bridge.domain import BridgeError, Incoming, Scope
from bridge.lock import ProcessLock
from bridge.owner_text_schema7 import OwnerTextHost7
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7, OwnerTextService7, RuntimeOwnerTextHost7
from bridge.owner_text_close7 import close_text_review7
from bridge.poe_text import OwnerTextService, OwnerTextHost, authorize_text, load_text_policy, text_authorization_preflight, text_status
from bridge.poe_test import fingerprint
from bridge.native_protocol import read_message, write_message
from test_owner_text import TextFixture
from test_owner_text import ROOT


class MultiFixture(TextFixture):
    budget = 12

    def setUp(self):
        # Start with a new synthetic grant via the real builder, never edit or
        # replenish an existing grant to obtain multi-model eligibility.
        def create_authorization(*args, **kwargs):
            self.authorization = authorize_text(*args, **kwargs, candidate_bot_ids=list(channels.CANDIDATES))
            return self.authorization
        with patch('test_owner_text.authorize_text', side_effect=create_authorization):
            super().setUp()
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.health['parameter_support'] = True
        self.store.set_health(self.health)

    def call(self, action, **extra):
        if action == 'hello' and 'capabilities' not in extra:
            extra['capabilities'] = [parameters.CAPABILITY, channels.CAPABILITY]
        return super().call(action, **extra)

    def prepare(self):
        result = super().prepare()
        if 'parameters' in self.job:
            self.call('parameters_checked', **self.base(), parameters=self.job['parameters'],
                      parameter_version=self.job['parameter_version'])
        return result

    def intent(self):
        extra = ({'parameters': self.job['parameters'], 'parameter_version': self.job['parameter_version']}
                 if 'parameters' in self.job else {})
        return self.call('submit_intent', **self.base(), target_url=self.job['target_url'], question=self.job['question'], **extra)

    def select(self, bot_id):
        receipt = self.send('/bot ' + bot_id)
        self.assertTrue(receipt['ok'], receipt)
        return receipt

    def settings(self):
        return json.loads(self.send('/settings')['text'])

    def topic(self):
        with closing(self.store.connect()) as c:
            return dict(c.execute('SELECT s.* FROM poe_text_current k JOIN poe_text_sessions s ON s.id=k.session_id '
                                  'WHERE k.scope=?', (self.scope.key(),)).fetchone())

    def snap(self, task_id):
        return json.loads(self.store.task(task_id)['snapshot'])


class MultiPolicyTests(MultiFixture):
    def test_exact_catalog_has_separate_display_id_url_and_evidence(self):
        listed = json.loads(self.send('/bots')['text'])
        self.assertEqual(listed['current'], channels.DEFAULT_BOT)
        self.assertEqual([b['id'] for b in listed['bots']], channels.enabled_ids(self.policy))
        muse = listed['bots'][-1]
        self.assertEqual((muse['id'], muse['display_name'], muse['entry_url']),
            ('muse-spark-1-1', 'Muse-Spark-1.1', 'https://poe.com/muse-spark-1-1'))
        for item in listed['bots'][1:]:
            self.assertTrue(item['text_enabled'])
            self.assertEqual(item['verification'], 'owner_synthetic_text_verified')
            self.assertEqual(item['composer_verification'], 'original_chrome_owner_text_20260911')
            self.assertEqual(item['answer_verification'], 'original_chrome_owner_text_20260911')
            self.assertEqual(item['text_mode'], 'bounded_synthetic_acceptance')
            self.assertIsNone(item['parameter_profile'])
            self.assertFalse(item['attachments_enabled'])
        policy = self.path.read_bytes()
        for result in (self.authorization, text_status(self.root)):
            self.assertTrue(result['candidates_verified'])
            self.assertEqual(result['candidate_verification_scope'], 'original_chrome_owner_text_20260911')
        self.assertEqual(self.path.read_bytes(), policy)
        self.assertNotIn('candidates_verified', self.policy)
        self.assertNotIn('candidate_verification_scope', self.policy)
        self.assertEqual(self.used(), 0)

    def test_v1_lists_candidates_as_disabled_and_retains_nano_default(self):
        original = self.path.read_bytes()
        p = {k: v for k, v in self.policy.items() if k != 'candidate_bot_ids'}; p['v'] = 1
        self.path.write_text(json.dumps(p), encoding='utf-8')
        self.assertEqual(channels.enabled_ids(load_text_policy(self.root, 'app')[0]), [channels.DEFAULT_BOT])
        listed = channels.describe(p)
        self.assertTrue(listed[0]['text_enabled']); self.assertFalse(any(b['text_enabled'] for b in listed[1:]))
        self.assertTrue(all(b['verification'] == 'owner_synthetic_text_verified' and b['text_mode'] == 'disabled'
                            for b in listed[1:]))
        for bot in channels.CANDIDATES:
            with self.assertRaisesRegex(BridgeError, 'BOT_NOT_ENABLED'): channels.enabled_channel(p, bot)
        self.path.write_bytes(original)

    def test_exact_allowlist_and_muse_entry_reject_aliases_urls_and_video(self):
        for wrong in ('Muse-Spark-1.1', 'muse-spark-1.1', 'grok-4.6', 'Gemini-Omni-1.1-Flash',
                      'https://poe.com/Grok-4.6', 'Grok-4.6/', 'Grok-4.6?x=1', '__proto__'):
            before = self.topic()
            self.assertFalse(self.send('/bot ' + wrong)['ok'])
            self.assertEqual(self.topic(), before)
        self.assertEqual(self.used(), 0)

    def test_invalid_v2_candidates_cannot_load_or_create_authorization(self):
        before = self.path.read_bytes()
        for bad in ([], ['Grok-4.6'] * 2, ['Muse-Spark-1.1'], ['GPT-5.4-Nano'], 'Grok-4.6', [True], None):
            self.path.write_text(json.dumps({**self.policy, 'candidate_bot_ids': bad}), encoding='utf-8')
            with self.assertRaisesRegex(BridgeError, 'POLICY_INVALID'): load_text_policy(self.root, 'app')
        self.path.write_bytes(before)
        for bad in ([], ['other'], ['Grok-4.6'] * 2):
            result = text_authorization_preflight(self.root, candidate_bot_ids=bad)
            self.assertFalse(result['ok']); self.assertFalse(result['authorization_created'])
            with self.assertRaisesRegex(BridgeError, 'CANDIDATES_INVALID'):
                authorize_text(self.root, confirmed=True, candidate_bot_ids=bad)
            self.assertEqual(self.path.read_bytes(), before)

    def test_active_v2_grant_cannot_be_expanded_or_renewed_to_restore_slots(self):
        self.send('synthetic charged question')
        before = self.path.read_bytes()
        with self.assertRaisesRegex(BridgeError, 'PENDING_WORK'):
            authorize_text(self.root, confirmed=True, renew=True, candidate_bot_ids=['Grok-4.6'])
        self.assertEqual(self.path.read_bytes(), before); self.assertEqual(self.used(), 1)

    def test_old_extension_rejected_before_claiming_any_candidate(self):
        self.select('Grok-4.6'); task = self.send('synthetic question')['task_id']
        with self.assertRaisesRegex(BridgeError, 'EXTENSION_UPDATE_REQUIRED'):
            self.call('hello', capabilities=[parameters.CAPABILITY])
        self.assertEqual(self.store.task(task)['state'], 'QUEUED')

    def test_handshake_freezes_only_this_grants_allowed_ids(self):
        reply = self.call('hello')
        self.assertEqual(reply['text_bot_ids'], channels.enabled_ids(self.policy))
        self.assertNotIn('owner_synthetic_text_verified', json.dumps(reply))

    def test_candidates_do_not_enable_attachment_or_card_gateway(self):
        from bridge.card_gateway import CardSettingsController7
        with self.assertRaisesRegex(BridgeError, 'PLAIN_GATEWAY_REQUIRED'):
            OwnerTextService(self.store, self.catalog, self.allowed, self.policy, attachment_drafts=object())
        with self.assertRaisesRegex(BridgeError, 'CARDS_UNAVAILABLE'):
            CardSettingsController7(self.store, self.scope, self.policy)
        self.select('Grok-4.6')
        for command in ('/files new', '/settings-card', '/set web_search true'):
            self.assertFalse(self.send(command)['ok'])
        self.assertFalse(self.send(kind='file')['ok']); self.assertEqual(self.used(), 0)


class MultiSessionTests(MultiFixture):
    def test_every_selection_and_new_create_independent_sessions_without_history_migration(self):
        self.claim('Nano context'); self.finish('Nano answer')
        ids = {self.topic()['id']}
        for bot in [*channels.CANDIDATES, channels.DEFAULT_BOT, channels.DEFAULT_BOT]:
            receipt = self.select(bot); topic = self.topic()
            if bot != channels.DEFAULT_BOT:
                self.assertIn('已通过本人环境的最小合成文字验收', receipt['text'])
                self.assertIn('网页参数、附件和卡片暂不可用', receipt['text'])
            self.assertNotIn(topic['id'], ids); ids.add(topic['id'])
            self.assertEqual(topic['history'], '[]'); self.assertIsNone(topic['chat_url'])
            self.assertEqual(self.settings()['bot'], bot)
        self.send('/new'); self.assertNotIn(self.topic()['id'], ids)
        self.assertEqual(self.used(), 1)

    def test_switch_after_enqueue_preserves_snapshot_parameter_version_and_original_reply(self):
        self.send('/set verbosity "high"')
        nano = self.send('Nano queued')['task_id']; nano_snapshot = self.snap(nano)
        self.select('muse-spark-1-1')
        muse = self.send('Muse queued')['task_id']; muse_snapshot = self.snap(muse)
        self.select('Grok-4.6')
        self.assertEqual(self.snap(nano), nano_snapshot); self.assertEqual(self.snap(muse), muse_snapshot)
        self.assertEqual(nano_snapshot['settings']['verbosity'], 'high')
        self.assertEqual(muse_snapshot['settings'], {}); self.assertNotIn('parameters_schema', muse_snapshot)
        for task, bot in ((nano, channels.DEFAULT_BOT), (muse, 'muse-spark-1-1')):
            self.claim(); self.assertEqual(self.job['task_id'], task); self.assertEqual(self.job['bot_id'], bot)
            self.finish('synthetic answer ' + bot)
            result = self.store.task(task)['result']
            self.assertTrue(result.startswith('[Poe / ' + channels.channel(bot).display_name + ']'))
            with closing(self.store.connect()) as c:
                row = c.execute('SELECT * FROM outbox WHERE content=?', (result,)).fetchone()
                self.assertEqual(row['chat_id'], 'chat-alice'); self.assertEqual(row['scope'], self.scope.key())
        self.assertEqual(self.settings()['bot'], 'Grok-4.6'); self.assertEqual(self.used(), 2)

    def test_all_candidates_complete_two_offline_turns_and_keep_history_per_bot(self):
        seen = set()
        for bot in channels.CANDIDATES:
            self.select(bot); self.claim('synthetic first ' + bot)
            self.assertEqual(self.job['entry_url'], channels.channel(bot).entry_url)
            self.assertEqual(self.job['target_url'], self.job['entry_url'])
            self.assertNotIn('parameters', self.job); self.finish('synthetic first answer')
            chat = self.topic()['chat_url']; self.assertNotIn(chat, seen); seen.add(chat)
            self.claim('synthetic followup'); self.assertEqual(self.job['target_url'], chat)
            self.assertEqual(len(self.job['history']), 1); self.finish('synthetic second answer')
        self.assertEqual(self.used(), 8)

    def test_nano_parameter_state_survives_candidate_switch_and_cannot_be_changed_there(self):
        self.send('/set web_search false'); self.send('/set verbosity "high"')
        saved = self.settings()['web_parameters']
        self.select('Gemini-3.8-Flash')
        self.assertFalse(self.settings()['web_parameters']['available'])
        self.assertIn('此入口的网页参数尚未验证', self.send('/help')['text'])
        self.assertNotIn('/params 网页参数', self.send('/help')['text'])
        for command in ('/params', '/set', '/set verbosity "low"'):
            self.assertEqual(self.send(command)['code'], 'POE_TEXT_BOT_PARAMETERS_UNVERIFIED')
        self.select(channels.DEFAULT_BOT)
        self.assertEqual(self.settings()['web_parameters'], saved)

    def test_one_gateway_grant_and_host_switch_a_b_a_creates_three_independent_topics(self):
        self.call('hello')
        original_run = self.run_id
        original_grant = self.policy['grant_id']
        topics, chats = set(), set()
        for index, bot in enumerate(('Grok-4.6', 'muse-spark-1-1', 'Grok-4.6'), 1):
            self.select(bot)
            before = self.topic()
            self.assertNotIn(before['id'], topics); topics.add(before['id'])
            self.assertEqual(before['history'], '[]'); self.assertIsNone(before['chat_url'])
            self.claim('synthetic switch ' + str(index))
            self.assertEqual(self.job['bot_id'], bot); self.assertEqual(self.job['history'], [])
            snapshot = self.snap(self.job['task_id'])
            self.assertEqual(snapshot['grant_id'], original_grant); self.assertEqual(snapshot['settings'], {})
            self.assertEqual(snapshot['reply_chat_id'], 'chat-alice'); self.assertEqual(self.run_id, original_run)
            self.finish('synthetic switch answer ' + str(index))
            after = self.topic()
            self.assertNotIn(after['chat_url'], chats); chats.add(after['chat_url'])
            self.assertEqual(len(json.loads(after['history'])), 1)
            result = self.store.task(self.job['task_id'])['result']
            with closing(self.store.connect()) as c:
                receipts = c.execute('SELECT chat_id FROM outbox WHERE content=?', (result,)).fetchall()
                self.assertEqual([r['chat_id'] for r in receipts], ['chat-alice'])
            self.assertEqual(self.used(), index)

    def test_restart_restores_selected_candidate_queue_and_context(self):
        self.select('Claude-Fable-5.1'); self.claim('synthetic context'); self.finish('synthetic saved answer')
        task = self.send('synthetic next')['task_id']; snap = self.snap(task); topic = self.topic()
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.reconnect(); self.assertEqual(self.topic(), topic); self.assertEqual(self.settings()['bot'], 'Claude-Fable-5.1')
        self.claim(); self.assertEqual(self.job['task_id'], task); self.assertEqual(len(self.job['history']), 1)
        self.assertEqual(self.snap(task), snap); self.finish()

    def test_verification_update_preserves_legacy_session_queued_followup_and_used_grant(self):
        legacy = tuple(replace(item, verification='candidate_unverified')
                       if item.bot_id in channels.CANDIDATES else item for item in channels.CHANNELS)
        with patch.object(channels, 'CHANNELS', legacy):
            self.select('Grok-4.6'); self.claim('synthetic old context'); self.finish('synthetic saved answer')
            task = self.send('synthetic queued follow-up')['task_id']
            snapshot = self.store.task(task)['snapshot']; topic = self.topic()
            self.assertEqual(json.loads(snapshot)['bot'], {
                'id': 'Grok-4.6', 'label': 'Grok-4.6', 'adapter': 'poe_owner_text_v1',
                'url': 'https://poe.com/Grok-4.6'})
            self.assertEqual(self.settings()['verification'], 'candidate_unverified')
            with closing(self.store.connect()) as c:
                bindings = [tuple(r) for r in c.execute('SELECT key,value FROM meta WHERE key LIKE ? ORDER BY key',
                            (channels.SESSION_PREFIX + '%',))]
                grants = [tuple(r) for r in c.execute('SELECT * FROM poe_text_grants ORDER BY id')]
            policy = self.path.read_bytes()

        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.reconnect()
        self.assertEqual(self.settings()['verification'], 'owner_synthetic_text_verified')
        self.assertEqual(self.topic(), topic)
        self.assertEqual(self.store.task(task)['snapshot'], snapshot)
        self.assertEqual(self.path.read_bytes(), policy)
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT key,value FROM meta WHERE key LIKE ? ORDER BY key',
                             (channels.SESSION_PREFIX + '%',))], bindings)
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM poe_text_grants ORDER BY id')], grants)
        self.claim()
        self.assertEqual(self.job['task_id'], task)
        self.assertEqual(self.job['target_url'], topic['chat_url'])
        self.assertEqual(len(self.job['history']), 1)
        self.assertTrue(self.finish('synthetic preserved context')['ok'])
        self.assertEqual(self.store.task(task)['snapshot'], snapshot)
        self.assertEqual(self.store.task(task)['state'], 'SUCCEEDED')
        self.assertEqual(self.used(), 2)
        with closing(self.store.connect()) as c:
            replies = c.execute('SELECT chat_id FROM outbox WHERE content=?',
                                ('[Poe / Grok-4.6]\nsynthetic preserved context',)).fetchall()
            self.assertEqual([r['chat_id'] for r in replies], ['chat-alice'])

    def test_foreign_owner_tenant_app_and_same_user_other_chat_cannot_select_or_enqueue(self):
        for scope in (Scope('app','tenant','alice','chat-other'), Scope('other','tenant','alice','chat-alice'),
                      Scope('app','other','alice','chat-alice'), Scope('app','tenant','bob','chat-alice')):
            for command in ('/bot Grok-4.6', 'synthetic question'):
                with self.assertRaises(BridgeError): self.send(command, scope=scope)
        self.assertEqual(self.used(), 0)

    def test_unknown_submission_survives_switch_and_restart_without_retry_or_refund(self):
        self.select('Grok-4.6'); self.claim('synthetic unknown'); self.prepare(); self.intent()
        task = self.job['task_id']; snapshot = self.snap(task)
        self.select('Claude-Fable-5.1'); self.reconnect()
        self.assertEqual(self.store.task(task)['state'], 'NEEDS_REVIEW'); self.assertEqual(self.snap(task), snapshot)
        reply = self.call('claim'); self.assertIsNone(reply['job']); self.assertTrue(reply['blocked'])
        self.assertEqual(self.send('must not enqueue')['code'], 'POE_TEXT_REVIEW_REQUIRED')
        with self.assertRaises(BridgeError): self.call('resume_unsubmitted')
        self.assertEqual(self.used(), 1)

    def test_session_binding_tampering_does_not_retarget_frozen_work(self):
        self.select('Grok-4.6'); task = self.send('synthetic frozen')['task_id']; snap = self.snap(task)
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?',
                      (json.dumps({'scope':self.scope.key(),'bot':channels.channel('Claude-Fable-5.1').snapshot()}),
                       channels.SESSION_PREFIX + snap['session_id']))
        with self.assertRaisesRegex(BridgeError, 'TASK_REJECTED'): self.claim()
        self.assertEqual(self.snap(task), snap); self.assertEqual(self.used(), 1)

    def test_malformed_binding_fails_instead_of_becoming_nano(self):
        self.select('Grok-4.6'); topic = self.topic()
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?', ('{}', channels.SESSION_PREFIX + topic['id']))
        self.assertEqual(self.send('synthetic')['code'], 'POE_TEXT_CHANNEL_BINDING_CHANGED')
        self.assertEqual(self.used(), 0)

    def test_lost_candidate_binding_is_not_silently_reinitialized_as_nano(self):
        self.select('Grok-4.6'); topic = self.topic()
        with self.store.transaction() as c:
            c.execute('DELETE FROM meta WHERE key=?', (channels.SESSION_PREFIX + topic['id'],))
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.assertEqual(self.send('synthetic')['code'], 'POE_TEXT_CHANNEL_BINDING_CHANGED')
        self.assertEqual(self.used(), 0)

    def test_different_bot_cannot_bind_to_prior_poe_chat(self):
        self.select('Grok-4.6'); self.claim('first'); self.finish('first answer'); old_chat = self.chat
        self.select('Claude-Fable-5.1'); self.claim('second'); self.prepare(); self.intent()
        with self.assertRaisesRegex(BridgeError, 'CHAT_ALREADY_BOUND'): self.submit(old_chat)
        self.assertEqual(self.used(), 2)

    def test_outbox_unknown_never_reexecutes_completed_candidate(self):
        self.select('muse-spark-1-1'); self.claim('synthetic'); self.finish('synthetic result')
        task = self.job['task_id']
        while item := self.store.claim_delivery(): self.store.delivered(item['id'], False, 'SYNTHETIC_LOST_ACK')
        self.reconnect(); self.assertIsNone(self.call('claim')['job'])
        self.assertEqual(self.store.task(task)['state'], 'SUCCEEDED'); self.assertEqual(self.used(), 1)


class MultiSchema7Tests(MultiFixture):
    def setUp(self):
        super().setUp(); self.host.close()
        with ProcessLock(self.root/'.local/gateway.lock') as gateway, ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            with self.store.transaction() as c:
                c.execute("UPDATE outbox SET state='SENT'")
                migrate_schema7(c, gateway_lock=gateway, executor_lock=executor)
        self.store = OwnerTextGatewayStore7(self.store.path)
        self.service = OwnerTextService7(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.health.update(schema7_owner_text=True, owner_text_enabled=True, poe_send_enabled=True,
                           poe_attachment_upload_support=False, heartbeat=time.time())
        self.store.set_health(self.health)
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)

    def test_schema7_completion_is_typed_dynamic_label_and_original_route(self):
        self.select('muse-spark-1-1'); self.claim('synthetic schema7'); self.select('Grok-4.6'); self.finish('synthetic complete')
        self.assertEqual(self.store.task(self.job['task_id'])['result'], '[Poe / Muse-Spark-1.1]\nsynthetic complete')
        with closing(self.store.connect()) as c: self.assertEqual(catalog_digest(c), TARGET_CATALOG)

    def test_schema7_wrong_result_label_cannot_complete_or_write_outbox(self):
        self.select('Grok-4.6'); self.claim('synthetic schema7'); self.prepare(); self.intent(); self.submit()
        with self.assertRaisesRegex(BridgeError, 'COMPLETION_REQUIRED'):
            self.host.store.finish(self.job['task_id'], self.job['lease'], '[Poe / GPT-5.4-Nano]\nsynthetic', validator=lambda c: None)
        self.assertEqual(self.store.task(self.job['task_id'])['state'], 'RUNNING')

    def test_schema7_unknown_can_be_closed_with_phase_and_used_quota_preserved(self):
        self.select('Grok-4.6'); self.claim('synthetic schema7'); self.prepare(); self.intent()
        task = self.job['task_id']; snap = self.snap(task); self.host.close()
        result = close_text_review7(self.root, task, decision='close-without-retry')
        self.assertTrue(result['ok']); self.assertFalse(result['quota_restored']); self.assertFalse(result['resubmitted'])
        self.assertEqual(self.snap(task), snap); self.assertEqual(self.used(), 1)
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT phase FROM poe_execution WHERE task_id=?', (task,)).fetchone()[0], 'SUBMIT_INTENT')

    def test_real_native_dispatch_frames_keep_candidate_id_and_complete_original_route(self):
        self.select('muse-spark-1-1'); task = self.send('synthetic native dispatch')['task_id']
        marker = self.root/'.local/owner-text-runtime7-test.marker'
        marker.write_bytes(b'SYNTHETIC_OWNER_TEXT_RUNTIME7_ROOT\n')
        process = subprocess.Popen([sys.executable, str(ROOT/'tests/owner_text_runtime7_process.py'), str(self.root)],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        messages = queue.Queue()
        def consume():
            try:
                while True:
                    value = read_message(process.stdout)
                    if value is None: break
                    messages.put(value)
            except Exception as exc: messages.put(exc)
        reader = threading.Thread(target=consume, daemon=True); reader.start()
        def call(action, **extra):
            if action == 'hello': extra['capabilities'] = [parameters.CAPABILITY, channels.CAPABILITY]
            write_message(process.stdin, self.request(action, **extra)); reply = messages.get(timeout=20)
            self.assertIsInstance(reply, dict); self.assertTrue(reply['ok'], reply)
            if action == 'hello': self.session=reply['session']; self.run_id=reply['run_id']
            return reply
        try:
            call('hello'); self.job = call('claim')['job']
            self.assertEqual(self.job['bot_id'], 'muse-spark-1-1'); self.assertNotIn('parameters', self.job)
            from bridge.poe_text import history_hash
            call('prepare', **self.base(), tab_id=10, target_url=self.job['target_url'], empty_draft=True, history_hash=history_hash([]))
            call('submit_intent', **self.base(), target_url=self.job['target_url'], question=self.job['question'])
            proof={**self.base(),'chat_url':'https://poe.com/chat/syntheticNative1234','user_message_id':'message-501'}
            call('submitted', **proof)
            call('complete', **proof, assistant_message_id='message-502', answer='synthetic Muse result', data_complete=True)
            process.stdin.close(); self.assertEqual(process.wait(timeout=20), 0); self.assertEqual(process.stderr.read(), b'')
            self.assertEqual(self.store.task(task)['result'], '[Poe / Muse-Spark-1.1]\nsynthetic Muse result')
            self.assertEqual(self.used(), 1)
        finally:
            if process.poll() is None: process.kill(); process.wait(timeout=20)
            if not process.stdin.closed: process.stdin.close()
            reader.join(timeout=2); process.stdout.close(); process.stderr.close()
