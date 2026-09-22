"""Schema7 operator review on temporary synthetic databases; no live I/O."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import copy
import io
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch

from bridge.attachment_migration import TARGET_CATALOG, catalog_digest
from bridge.attachment_store import AttachmentStore7
from bridge.card_delivery_preview import CardAcknowledgement, CardEnvelope
from bridge.card_gateway_storage import CardGatewayRecords
from bridge.card_review import CardReview7
from bridge.card_review_entry import main, read_evidence
from bridge.card_review_records import CLOSED, CLOSE_CODE, DECISION
from bridge.card_settings_preview import digest
from bridge.domain import BridgeError, Scope
from bridge.lock import ProcessLock
from test_card_gateway import CardGatewayFixture, ROOT
from test_card_settings_preview import callback
from test_m1 import event


class ReviewFixture(CardGatewayFixture):
    def setUp(self):
        super().setUp()
        self.ready()
        self.reviewer = CardReview7(self.store, self.owner, clock=lambda: self.now)

    def unknown(self, *, intent=False, mid='card-request'):
        result = self.request(mid=mid)
        self.assertTrue(result['ok'], result)
        send_id = result['send_id']
        def interrupted(envelope):
            raise SystemExit('synthetic process interruption')
        if intent:
            with self.assertRaises(SystemExit):
                self.gateway.delivery.send_once(send_id, interrupted)
        else:
            self.gateway.delivery.send_once(send_id, lambda _: None)
        self.now += 1
        return send_id

    def proof(self, send_id):
        inspected = self.reviewer.inspect(send_id)
        return dict(v=1, send_id=send_id, operator=self.owner.__dict__, decision=DECISION,
                    snapshot_sha256=inspected['snapshot_sha256'], observed_at=self.now,
                    observation='已核对原卡片发送意图和原聊天；结果未确认，明确停止本次操作。')

    def close_card(self, send_id, proof=None, reviewer=None):
        proof = self.proof(send_id) if proof is None else proof
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            return (reviewer or self.reviewer).close(send_id, evidence=proof,
                                                    gateway_lock=gate, executor_lock=executor)

    def database_rows(self):
        with closing(self.store.connect()) as c:
            tables = [row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            return {table: [tuple(row) for row in c.execute('SELECT * FROM "' + table + '" ORDER BY rowid')]
                    for table in tables}

    def envelope(self, send_id):
        row = next(r for r in self.records('delivery') if r['id'] == send_id)
        return CardEnvelope(send_id, row['action_id'], self.owner, row['content'], row['content_sha256'])

    def cli_args(self, mode, send_id=None, proof=None):
        args = [mode, '--root', str(self.root)]
        for k, v in self.owner.__dict__.items():
            args.extend(['--' + k.replace('_', '-'), v])
        if send_id is not None:
            args.extend(['--send-id', send_id])
        if proof is not None:
            path = self.root / '.local/review-evidence.json'
            path.write_text(json.dumps(proof, ensure_ascii=False), encoding='utf-8')
            args.extend(['--evidence', str(path)])
        return args


class CardReviewInspectionTests(ReviewFixture):
    def test_non_object_source_receipt_rejects_review_and_repeat_without_writes(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        for receipt in ([], None, 'synthetic-invalid-receipt'):
            with self.store.transaction() as c:
                c.execute('UPDATE inbound SET receipt=? WHERE message_id=?',
                          (json.dumps(receipt), 'card-request'))
            before = self.database_rows()
            operations = {
                'inspect': lambda: self.reviewer.inspect(send_id),
                'list': self.reviewer.list,
                'close': lambda: self.close_card(send_id, proof),
            }
            for name, operation in operations.items():
                with self.subTest(receipt=receipt, operation=name):
                    try:
                        with self.assertRaisesRegex(BridgeError, 'CARD_REQUEST_CONFLICT'):
                            operation()
                    finally:
                        self.assertEqual(self.database_rows(), before)
            with self.subTest(receipt=receipt, operation='duplicate-request'):
                try:
                    self.assertIsNone(self.request())
                finally:
                    self.assertEqual(self.database_rows(), before)
        self.assertEqual(self.cards, [])

    def test_inspection_and_listing_are_read_only_redacted_and_leave_all_business_rows(self):
        send_id = self.unknown()
        before = self.database_rows()
        raw = Path(self.store.path).read_bytes()
        result = self.reviewer.inspect(send_id)
        self.assertEqual(result['state'], 'UNKNOWN')
        self.assertEqual(result['source_message_id'], 'card-request')
        self.assertTrue(result['close_eligible'])
        self.assertFalse(result['delivery_confirmed'])
        self.assertIsNone(result['card_message_id'])
        self.assertEqual(self.reviewer.list()['deliveries'], [result])
        self.assertNotIn('nonce', json.dumps(result))
        self.assertNotIn(self.records('delivery')[0]['content'], json.dumps(result))
        self.assertEqual(self.database_rows(), before)
        self.assertEqual(Path(self.store.path).read_bytes(), raw)

    def test_inspection_opens_only_read_only_connections(self):
        send_id = self.unknown(intent=True)
        original = self.store._open
        modes = []
        def opened(mode):
            modes.append(mode)
            return original(mode)
        with patch.object(self.store, '_open', side_effect=opened), \
             patch.object(self.store, 'connect', side_effect=AssertionError('write connection forbidden')):
            self.assertEqual(self.reviewer.inspect(send_id)['state'], 'INTENT_RECORDED')
            self.assertEqual(len(self.reviewer.list()['deliveries']), 1)
        self.assertEqual(modes, ['ro', 'ro'])

    def test_active_project_locks_do_not_block_read_only_inspection(self):
        send_id = self.unknown()
        with ProcessLock(self.root / '.local/gateway.lock'), ProcessLock(self.root / '.local/browser-executor.lock'):
            self.assertEqual(self.reviewer.inspect(send_id)['state'], 'UNKNOWN')

    def test_inspect_and_close_after_policy_and_access_revocation(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        (self.root / '.local/poe-text-policy.json').unlink()
        (self.root / '.local/access.json').unlink()
        before = self.rows('poe_text_grants')
        self.assertEqual(self.reviewer.inspect(send_id)['state'], 'UNKNOWN')
        result = self.close_card(send_id, proof)
        self.assertEqual(result['state'], CLOSED)
        self.assertEqual(self.rows('poe_text_grants'), before)

    def test_close_after_expiry_and_new_topic_keeps_original_session(self):
        send_id = self.unknown()
        original_session = self.reviewer.inspect(send_id)['session_id']
        self.gateway.accept(event('/new', message_id='fresh-topic'))
        self.now += 7200
        result = self.close_card(send_id)
        self.assertEqual(result['session_id'], original_session)
        self.assertGreater(result['finished_at'], result['expires_at'])

    def test_all_four_operator_fields_are_checked_for_inspection_and_closure(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        before = self.database_rows()
        for key in self.owner.__dict__:
            with self.subTest(key=key):
                other = Scope(**{**self.owner.__dict__, key: 'different'})
                reviewer = CardReview7(self.store, other)
                with self.assertRaises(BridgeError):
                    reviewer.inspect(send_id)
                bad_proof = {**proof, 'operator': other.__dict__}
                with self.assertRaises(BridgeError):
                    self.close_card(send_id, bad_proof, reviewer)
        self.assertEqual(self.database_rows(), before)

    def test_wrong_or_missing_send_id_is_rejected(self):
        self.unknown()
        for value in (None, 1, '', '../state', 'A' * 32, 'a' * 32):
            with self.subTest(value=value), self.assertRaises(BridgeError):
                self.reviewer.inspect(value)

    def test_legacy_and_preview_store_cannot_be_reviewed(self):
        from bridge.store import Store
        from bridge.card_settings_preview import CardPreviewStore
        for store in (Store(self.root / 'legacy.db'), CardPreviewStore(self.root / 'preview.db')):
            with self.assertRaisesRegex(BridgeError, 'SCHEMA7_REQUIRED'):
                CardReview7(store, self.owner)

    def test_unpaired_owner_fails_closed(self):
        send_id = self.unknown()
        with self.store.transaction() as c:
            c.execute('DELETE FROM principals')
        with self.assertRaisesRegex(BridgeError, 'OPERATOR_REQUIRED'):
            self.reviewer.inspect(send_id)

    def test_second_paired_owner_is_not_silently_selected(self):
        send_id = self.unknown()
        with self.store.transaction() as c:
            row = dict(c.execute('SELECT * FROM principals').fetchone())
            row.update(scope=Scope('app', 'tenant', 'bob', 'chat-bob').key(), user_id='bob', chat_id='chat-bob')
            c.execute('INSERT INTO principals (' + ','.join(row) + ') VALUES ('
                      + ','.join('?' for _ in row) + ')', tuple(row.values()))
        with self.assertRaisesRegex(BridgeError, 'OPERATOR_REQUIRED'):
            self.reviewer.list()

    def test_review_context_cannot_issue_or_send_with_revoked_business_authority(self):
        send_id = self.unknown()
        with self.assertRaisesRegex(BridgeError, 'CARD_ACCESS_DENIED'):
            self.reviewer.context.issue('verbosity', 'high')
        with self.assertRaisesRegex(BridgeError, 'CARD_ACCESS_DENIED'):
            self.reviewer.reader.send_once(send_id, self.transport)
        self.assertEqual(self.cards, [])


class CardReviewCloseTests(ReviewFixture):
    def test_close_unknown_preserves_every_original_record_and_changes_only_card_meta(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        before = self.database_rows()
        old_delivery, old_action = self.records('delivery')[0], self.records('action')[0]
        result = self.close_card(send_id, proof)
        self.assertTrue(result['changed'])
        self.assertEqual(result['state'], CLOSED)
        self.assertEqual(result['code'], CLOSE_CODE)
        for key in ('delivery_confirmed', 'action_bound', 'resubmitted', 'quota_restored',
                    'settings_changed', 'reply_queued', 'automatic_retry', 'close_eligible'):
            self.assertFalse(result[key], key)
        review = self.records('review')[0]
        self.assertEqual(review['snapshot']['delivery'], old_delivery)
        self.assertEqual(review['snapshot']['action'], old_action)
        self.assertEqual(review['evidence'], proof)
        self.assertEqual(review['snapshot_sha256'], proof['snapshot_sha256'])
        after = self.database_rows()
        self.assertEqual({k: v for k, v in after.items() if k != 'meta'},
                         {k: v for k, v in before.items() if k != 'meta'})
        changed_keys = {k for k, v in dict(after['meta']).items() if dict(before['meta']).get(k) != v}
        self.assertEqual(changed_keys, {CardGatewayRecords.key('review', review),
                                      CardGatewayRecords.key('delivery', old_delivery),
                                      CardGatewayRecords.key('action', old_action)})
        with closing(AttachmentStore7(self.store.path).connect()) as c:
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)
        self.assertFalse(self.gateway.delivery.status(send_id)['manual_review_required'])

    def test_intent_closes_without_asserting_that_transport_was_called_or_card_was_delivered(self):
        send_id = self.unknown(intent=True)
        before = self.records('delivery')[0]
        result = self.close_card(send_id)
        self.assertEqual(result['state'], CLOSED)
        self.assertEqual(result['review']['previous_state'], 'INTENT_RECORDED')
        self.assertEqual(self.records('delivery')[0]['intent_at'], before['intent_at'])
        self.assertIsNone(self.records('review')[0]['snapshot']['delivery']['finished_at'])
        self.assertEqual(self.cards, [])

    def test_restart_repeat_with_same_evidence_is_idempotent(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        self.close_card(send_id, proof)
        before = self.database_rows()
        other = CardReview7(AttachmentStore7(self.store.path), self.owner)
        result = self.close_card(send_id, proof, other)
        self.assertFalse(result['changed'])
        self.assertEqual(self.database_rows(), before)

    def test_repeat_with_different_evidence_never_overwrites_audit(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        self.close_card(send_id, proof)
        before = self.database_rows()
        with self.assertRaisesRegex(BridgeError, 'EVIDENCE_CONFLICT'):
            self.close_card(send_id, {**proof, 'observation': 'Changed review statement'})
        self.assertEqual(self.database_rows(), before)

    def test_prepared_sent_and_cancelled_cards_cannot_be_closed(self):
        prepared = self.request(mid='prepared')['send_id']
        sent = self.request(mid='sent')['send_id']
        self.gateway.delivery.send_once(sent, self.transport)
        cancelled = self.request(mid='cancelled')['send_id']
        self.now += 301
        self.gateway.delivery.send_once(cancelled, self.transport)
        before = self.database_rows()
        for send_id in (prepared, sent, cancelled):
            with self.subTest(send_id=send_id), self.assertRaisesRegex(BridgeError, 'STATE_CONFLICT'):
                self.close_card(send_id)
        self.assertEqual(self.database_rows(), before)

    def test_bound_and_applied_confirmed_card_are_not_reviewable(self):
        send_id = self.request()['send_id']
        self.gateway.delivery.send_once(send_id, self.transport)
        token = json.loads(self.cards[-1].content)['elements'][1]['actions'][0]['value']
        self.assertTrue(self.gateway.controller.accept(callback(token, message_id='synthetic-card-1'))['ok'])
        before = self.database_rows()
        with self.assertRaisesRegex(BridgeError, 'STATE_CONFLICT'):
            self.close_card(send_id)
        self.assertEqual(self.database_rows(), before)

    def test_malformed_evidence_cannot_change_state(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        before = self.database_rows()
        for change in ({'v': True}, {'send_id': 'f' * 32}, {'decision': 'confirmed-sent'},
                       {'operator': {}}, {'snapshot_sha256': 'bad'}, {'observation': ' '},
                       {'observation': '界' * 1500}, {'observed_at': -1}, {'observed_at': True}):
            with self.subTest(change=repr(change)[:80]), self.assertRaises(BridgeError):
                self.close_card(send_id, {**proof, **change})
        with self.assertRaises(BridgeError):
            self.close_card(send_id, {**proof, 'extra': True})
        self.assertEqual(self.database_rows(), before)

    def test_evidence_for_another_snapshot_or_future_observation_is_rejected(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        for change, code in (({'snapshot_sha256': 'f' * 64}, 'SNAPSHOT_CHANGED'),
                             ({'observed_at': self.now + 1}, 'OBSERVATION_TIME_INVALID'),
                             ({'observed_at': self.now - 2}, 'OBSERVATION_TIME_INVALID')):
            with self.subTest(code=code), self.assertRaisesRegex(BridgeError, code):
                self.close_card(send_id, {**proof, **change})
        self.assertEqual(self.records('review'), [])

    def test_intent_to_unknown_between_inspection_and_close_requires_new_evidence(self):
        send_id = self.unknown(intent=True)
        proof = self.proof(send_id)
        self.gateway.delivery._finish(self.envelope(send_id), None)
        with self.assertRaisesRegex(BridgeError, 'SNAPSHOT_CHANGED'):
            self.close_card(send_id, proof)
        self.assertEqual(self.records('review'), [])
        self.assertEqual(self.records('delivery')[0]['state'], 'UNKNOWN')

    def test_no_locks_or_wrong_project_locks_are_rejected(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
            self.reviewer.close(send_id, evidence=proof)
        with ProcessLock(self.root / 'wrong-gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
                self.reviewer.close(send_id, evidence=proof, gateway_lock=gate, executor_lock=executor)

    def test_running_gateway_or_executor_blocks_cli_closure(self):
        send_id = self.unknown()
        args = self.cli_args(DECISION, send_id, self.proof(send_id))
        before = self.database_rows()
        for name in ('gateway.lock', 'browser-executor.lock'):
            with self.subTest(name=name), ProcessLock(self.root / '.local' / name), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(main(args), 1)
                self.assertEqual(json.loads(output.getvalue())['code'], 'GATEWAY_ALREADY_RUNNING')
        self.assertEqual(self.database_rows(), before)

    def test_queued_business_work_or_sending_reply_blocks_closure(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        self.assertTrue(self.gateway.accept(event('synthetic question', message_id='queued-business'))['ok'])
        with self.assertRaisesRegex(BridgeError, 'WORK_PENDING'):
            self.close_card(send_id, proof)
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='CANCELLED'")
            c.execute("UPDATE outbox SET state='SENDING'")
        with self.assertRaisesRegex(BridgeError, 'WORK_PENDING'):
            self.close_card(send_id, proof)
        self.assertEqual(self.records('review'), [])

    def test_transaction_rolls_back_failure_at_each_write(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        before = self.database_rows()
        for fail_kind in ('review', 'action', 'delivery'):
            method = 'insert' if fail_kind == 'review' else 'update'
            original = getattr(self.reviewer.records, method)
            def fail(c, kind, *args, **kwargs):
                if kind == fail_kind:
                    raise sqlite3.OperationalError('synthetic write failure')
                return original(c, kind, *args, **kwargs)
            with self.subTest(kind=fail_kind), patch.object(self.reviewer.records, method, side_effect=fail):
                with self.assertRaises(sqlite3.Error):
                    self.close_card(send_id, proof)
            self.assertEqual(self.database_rows(), before)

    def test_lost_lock_before_commit_rolls_back_audit_and_terminal_state(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        before = self.database_rows()
        calls = 0
        original = self.reviewer._locks
        def check(gate, executor):
            nonlocal calls
            calls += 1
            if calls == 3:
                executor.__exit__(None, None, None)
            original(gate, executor)
        with patch.object(self.reviewer, '_locks', side_effect=check), self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
            self.close_card(send_id, proof)
        self.assertEqual(self.database_rows(), before)

    def test_concurrent_closes_with_same_proof_commit_one_review(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(lambda _: self.reviewer.close(send_id, evidence=proof,
                    gateway_lock=gate, executor_lock=executor), range(2)))
        self.assertEqual(sum(r['changed'] for r in results), 1)
        self.assertEqual(len(self.records('review')), 1)

    def test_backup_contains_original_snapshot_and_reopens_with_schema7_readers(self):
        send_id = self.unknown(intent=True)
        proof = self.proof(send_id)
        self.close_card(send_id, proof)
        target = self.root / 'backup/.local/state.sqlite3'
        target.parent.mkdir(parents=True)
        with closing(self.store.connect()) as source, closing(sqlite3.connect(target)) as dest:
            source.backup(dest)
        restored = CardReview7(AttachmentStore7(target), self.owner)
        self.assertEqual(restored.inspect(send_id), self.reviewer.inspect(send_id))

    def test_concurrent_different_proofs_cannot_replace_the_winner(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        alternative = {**proof, 'observation': '独立的另一份核对说明。'}
        with ProcessLock(self.root / '.local/gateway.lock') as gate, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            def attempt(evidence):
                try:
                    return self.reviewer.close(send_id, evidence=evidence, gateway_lock=gate, executor_lock=executor)
                except BridgeError as exc:
                    return {'code': exc.code, 'changed': False}
            with ThreadPoolExecutor(max_workers=2) as pool:
                results = list(pool.map(attempt, (proof, alternative)))
        self.assertEqual(sum(r['changed'] for r in results), 1)
        self.assertEqual({r['code'] for r in results}, {CLOSE_CODE, 'CARD_REVIEW_EVIDENCE_CONFLICT'})
        self.assertEqual(len(self.records('review')), 1)

    def test_busy_database_does_not_create_partial_review_or_retry(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        with self.store.transaction():
            with self.assertRaises(sqlite3.OperationalError):
                self.close_card(send_id, proof)
        self.assertEqual(self.records('review'), [])
        self.assertEqual(self.records('delivery')[0]['state'], 'UNKNOWN')

    def test_explicit_reinitialization_and_record_api_cannot_overwrite_closure(self):
        send_id = self.unknown()
        self.close_card(send_id)
        audit = self.records('review')[0]
        before = self.database_rows()
        self.assertFalse(self.initialize()['changed'])
        with self.store.transaction() as c:
            with self.assertRaises(BridgeError):
                self.reviewer.records.update(c, 'review', audit, closed_at=self.now + 1)
        self.assertEqual(self.database_rows(), before)


class CardReviewLateResultTests(ReviewFixture):
    def test_late_confirmed_ack_cannot_bind_or_modify_closed_action(self):
        send_id = self.unknown(intent=True)
        envelope = self.envelope(send_id)
        self.close_card(send_id)
        before = self.database_rows()
        result = self.gateway.delivery._finish(envelope, CardAcknowledgement('late-card', self.owner.chat_id))
        self.assertEqual(result['state'], CLOSED)
        self.assertFalse(result['action_bound'])
        self.assertEqual(self.database_rows(), before)

    def test_close_during_synthetic_transport_return_stays_terminal(self):
        send_id = self.request()['send_id']
        def slow_transport(envelope):
            self.now += 1
            self.close_card(send_id)
            return CardAcknowledgement('late-card', self.owner.chat_id)
        result = self.gateway.delivery.send_once(send_id, slow_transport)
        self.assertEqual(result['state'], CLOSED)
        self.assertFalse(result['manual_review_required'])
        self.assertEqual(self.records('review')[0]['snapshot']['delivery']['state'], 'INTENT_RECORDED')

    def test_confirmed_ack_wins_race_and_closure_refuses_it(self):
        send_id = self.unknown(intent=True)
        proof = self.proof(send_id)
        self.gateway.delivery._finish(self.envelope(send_id), CardAcknowledgement('on-time-card', self.owner.chat_id))
        with self.assertRaisesRegex(BridgeError, 'STATE_CONFLICT'):
            self.close_card(send_id, proof)
        self.assertEqual(self.records('delivery')[0]['state'], 'SENT')
        self.assertEqual(self.records('review'), [])

    def test_late_duplicate_callbacks_send_once_and_original_request_never_reactivate(self):
        send_id = self.unknown()
        envelope = self.envelope(send_id)
        token = json.loads(envelope.content)['elements'][1]['actions'][0]['value']
        self.close_card(send_id)
        before = self.database_rows()
        for i in range(2):
            payload = callback(token, message_id='unknown-card')
            result = self.gateway.controller.accept(payload)
            self.assertEqual(result['code'], 'CARD_ACTION_CLOSED_WITHOUT_RETRY')
        with patch.object(self, 'transport', side_effect=AssertionError('must never resend')) as transport:
            self.assertEqual(self.gateway.delivery.send_once(send_id, transport)['state'], CLOSED)
        duplicate = self.request()
        self.assertTrue(duplicate['duplicate'])
        self.gateway.poll_once()
        self.assertEqual(self.cards, [])
        self.assertEqual(self.database_rows(), before)

    def test_missing_audit_prevents_send_finish_and_review(self):
        send_id = self.unknown(intent=True)
        envelope = self.envelope(send_id)
        self.close_card(send_id)
        audit = self.records('review')[0]
        key = CardGatewayRecords.key('review', audit)
        with self.store.transaction() as c:
            c.execute('DELETE FROM meta WHERE key=?', (key,))
        before = self.database_rows()
        for operation in (lambda: self.reviewer.inspect(send_id),
                          lambda: self.gateway.delivery.send_once(send_id, self.transport),
                          lambda: self.gateway.delivery._finish(envelope, CardAcknowledgement('late', self.owner.chat_id))):
            with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
                operation()
        self.assertEqual(self.database_rows(), before)

    def test_state_reopening_next_to_preserved_audit_is_rejected(self):
        send_id = self.unknown(intent=True)
        self.close_card(send_id)
        audit = self.records('review')[0]
        with self.store.transaction() as c:
            for kind in ('action', 'delivery'):
                record = audit['snapshot'][kind]
                c.execute('UPDATE meta SET value=? WHERE key=?',
                          (json.dumps(record), CardGatewayRecords.key(kind, record)))
        with self.assertRaisesRegex(BridgeError, 'AUDIT_CONFLICT'):
            self.gateway.delivery._finish(self.envelope(send_id), CardAcknowledgement('late', self.owner.chat_id))

    def test_corrupt_prior_snapshot_or_evidence_hash_fails_closed(self):
        send_id = self.unknown()
        self.close_card(send_id)
        audit = self.records('review')[0]
        key = CardGatewayRecords.key('review', audit)
        variants = [copy.deepcopy(audit) for _ in range(3)]
        variants[0]['snapshot']['delivery']['intent_at'] -= 1
        variants[1]['evidence_sha256'] = 'f' * 64
        variants[2]['operator']['user_id'] = 'bob'
        for value in variants:
            with self.subTest(value=digest(value)):
                with self.store.transaction() as c:
                    c.execute('UPDATE meta SET value=? WHERE key=?', (json.dumps(value), key))
                with self.assertRaises(BridgeError):
                    self.reviewer.inspect(send_id)
                with self.assertRaises(BridgeError):
                    self.gateway.delivery.status(send_id)

    def test_tampered_frozen_action_prevents_closure(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        action = self.records('action')[0]
        with self.store.transaction() as c:
            self.reviewer.records.update(c, 'action', action, parameter_version=999)
        before = self.database_rows()
        with self.assertRaisesRegex(BridgeError, 'SEND_STATE_INVALID'):
            self.close_card(send_id, proof)
        self.assertEqual(self.database_rows(), before)

    def test_wrong_original_source_is_rejected_before_closure(self):
        send_id = self.unknown()
        proof = self.proof(send_id)
        with self.store.transaction() as c:
            c.execute("UPDATE inbound SET scope='other' WHERE message_id='card-request'")
        before = self.database_rows()
        with self.assertRaisesRegex(BridgeError, 'REQUEST_CONFLICT'):
            self.close_card(send_id, proof)
        self.assertEqual(self.database_rows(), before)


class CardReviewCliTests(ReviewFixture):
    def test_non_object_source_receipt_returns_fixed_cli_error_without_writes(self):
        send_id = self.unknown()
        self.now = time.time()
        proof = self.proof(send_id)
        for receipt in ([], None, 'synthetic-invalid-receipt'):
            with self.store.transaction() as c:
                c.execute('UPDATE inbound SET receipt=? WHERE message_id=?',
                          (json.dumps(receipt), 'card-request'))
            before = self.database_rows()
            for mode in ('inspect', 'list', DECISION):
                args = self.cli_args(mode, None if mode == 'list' else send_id,
                                     proof if mode == DECISION else None)
                with self.subTest(receipt=receipt, mode=mode), patch('sys.stdout', new_callable=io.StringIO) as output:
                    try:
                        self.assertEqual(main(args), 1)
                        self.assertEqual(json.loads(output.getvalue()), {
                            'ok': False, 'code': 'CARD_REQUEST_CONFLICT', 'automatic_retry': False})
                    finally:
                        self.assertEqual(self.database_rows(), before)

    def test_cli_inspects_closes_and_repeats_using_frozen_evidence(self):
        send_id = self.unknown()
        # CLI uses real wall time, while most tests use a controlled clock.
        self.now = time.time()
        proof = self.proof(send_id)
        for mode, expected in (('inspect', 'UNKNOWN'), (DECISION, CLOSED), (DECISION, CLOSED)):
            with self.subTest(mode=mode), patch('sys.stdout', new_callable=io.StringIO) as output:
                self.assertEqual(main(self.cli_args(mode, send_id, proof if mode == DECISION else None)), 0)
                self.assertEqual(json.loads(output.getvalue())['state'], expected)

    def test_cli_standard_library_inspection_without_sdk_policy_or_access(self):
        send_id = self.unknown()
        (self.root / '.local/access.json').unlink()
        (self.root / '.local/poe-text-policy.json').unlink()
        completed = subprocess.run([sys.executable, '-B', '-S', '-E', '-X', 'utf8', '-m',
            'bridge.card_review_entry', *self.cli_args('inspect', send_id)], cwd=ROOT,
            check=True, capture_output=True, text=True, encoding='utf-8', timeout=30)
        self.assertEqual(json.loads(completed.stdout)['state'], 'UNKNOWN')

    def test_cli_requires_explicit_operator_id_and_evidence_and_never_opens_on_bad_usage(self):
        with patch('bridge.card_review_entry.AttachmentStore7', side_effect=AssertionError('must not open')):
            for args in ([DECISION], self.cli_args(DECISION, 'a' * 32), self.cli_args('inspect'),
                         self.cli_args('list', 'a' * 32)):
                with self.subTest(args=args), patch('sys.stderr', new_callable=io.StringIO), self.assertRaises(SystemExit):
                    main(args)

    def test_cli_malformed_json_is_sanitized_and_never_writes_audit(self):
        send_id = self.unknown()
        args = self.cli_args(DECISION, send_id, self.proof(send_id))
        Path(args[-1]).write_text('{secret-not-json', encoding='utf-8')
        before = self.database_rows()
        with patch('sys.stdout', new_callable=io.StringIO) as output:
            self.assertEqual(main(args), 1)
            self.assertNotIn('secret', output.getvalue())
        self.assertEqual(self.database_rows(), before)

    def test_duplicate_json_keys_and_oversize_evidence_are_rejected(self):
        path = self.root / '.local/invalid-proof.json'
        for text in ('{"v":1,"v":1}', ' ' * 8193):
            path.write_text(text, encoding='utf-8')
            with self.assertRaisesRegex(BridgeError, 'EVIDENCE_INVALID'):
                read_evidence(path)

    def test_gateway_summary_reports_closed_delivery_without_reactivating(self):
        send_id = self.unknown()
        self.close_card(send_id)
        from bridge.card_gateway_entry import status
        before = self.database_rows()
        result = status(self.root)
        self.assertEqual(result['deliveries'], {CLOSED: 1})
        self.assertFalse(result['gateway_started'])
        self.assertEqual(self.database_rows(), before)
