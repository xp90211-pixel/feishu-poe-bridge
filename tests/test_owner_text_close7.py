from contextlib import closing, contextmanager, redirect_stdout
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
import sys
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_text_close7 import close_text_review7
from test_owner_text_runtime7 import TextRuntime7Fixture
from test_owner_text import TextFixture


class CloseText7Tests(TextRuntime7Fixture):
    def paused(self, phase='prepared', *, queued=False):
        runtime = self.ready(); self.connect(); self.claim('Synthetic reviewed text')
        self.addCleanup(runtime.close, 3); self.addCleanup(self.host.close)
        if phase in ('prepared', 'intent', 'submitted'): self.prepare()
        if phase in ('intent', 'submitted'): self.intent()
        if phase == 'submitted': self.submit()
        if queued: self.assertTrue(self.send('Second synthetic queued question')['ok'])
        self.task_id = self.job['task_id']
        self.host.close(); self.assertTrue(runtime.close(3))
        self.assertEqual(self.store.task(self.task_id)['state'], 'NEEDS_REVIEW')

    def close_review(self):
        return close_text_review7(self.root, self.task_id, decision='close-without-retry')

    def evidence(self):
        with closing(self.store.connect()) as c:
            return {t: [dict(r) for r in c.execute('SELECT * FROM '+t+' ORDER BY rowid')]
                    for t in ('tasks', 'poe_execution', 'poe_text_jobs', 'poe_text_grants',
                              'poe_text_current', 'poe_text_sessions', 'poe_text_parameter_checks', 'outbox', 'review_audit')}

    def successful_close(self, phase):
        self.paused(phase); before = self.evidence()
        result = self.close_review(); after = self.evidence()
        self.assertEqual(result, {'ok': True, 'state': 'CLOSED_UNCONFIRMED', 'resubmitted': False,
                                 'quota_restored': False, 'result_queued': False})
        for t in before:
            if t not in ('tasks', 'review_audit'): self.assertEqual(before[t], after[t], t)
        for old, new in zip(before['tasks'], after['tasks']):
            if old['id'] == self.task_id:
                self.assertEqual(new['state'], 'CLOSED_UNCONFIRMED')
                self.assertIsNotNone(new['finished'])
                self.assertEqual({k: v for k, v in old.items() if k not in ('state', 'finished')},
                                 {k: v for k, v in new.items() if k not in ('state', 'finished')})
            else: self.assertEqual(old, new)
        self.assertEqual(after['review_audit'][:-1], before['review_audit'])
        audit = json.loads(after['review_audit'][-1]['decision'])
        self.assertEqual(audit['action'], 'SCHEMA7_TEXT_CLOSED_WITHOUT_RETRY')
        self.assertFalse(audit['quota_restored']); self.assertEqual(self.used(), 2)

    def test_prepared_close_preserves_all_evidence_and_quota(self): self.successful_close('prepared')
    def test_intent_remains_unknown_without_retry(self): self.successful_close('intent')
    def test_submitted_ids_are_preserved(self): self.successful_close('submitted')
    def test_claimed_close_is_supported(self): self.successful_close('claimed')

    def test_expired_policy_does_not_require_renewal(self):
        self.paused(); raw = self.path.read_bytes()
        with patch('bridge.poe_text.time', SimpleNamespace(time=lambda: self.policy['expires_at']+1)):
            self.assertTrue(self.close_review()['ok'])
        self.assertEqual(raw, self.path.read_bytes()); self.assertEqual(self.used(), 2)

    def rejected(self):
        before = self.evidence()
        with self.assertRaises(BridgeError): self.close_review()
        self.assertEqual(self.evidence(), before)

    def test_repeated_close_does_not_duplicate_audit(self):
        self.paused(); self.close_review(); self.rejected()

    def test_grant_binding_change_is_rejected(self):
        self.paused()
        with self.store.transaction() as c:
            c.execute("UPDATE poe_text_grants SET policy_hash=? WHERE id=?", ('a'*64, self.policy['grant_id']))
        self.rejected()

    def test_changed_current_policy_is_rejected(self):
        self.paused()
        self.path.write_text(json.dumps({**self.policy, 'max_messages': 4}), encoding='utf-8')
        self.rejected()

    def test_wrong_reply_route_is_rejected(self):
        self.paused()
        with self.store.transaction() as c:
            task = self.store.task(self.task_id); snap = json.loads(task['snapshot']); snap['reply_chat_id'] = 'other'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(snap), self.task_id))
        self.rejected()

    def test_attachment_task_shape_is_rejected(self):
        self.paused()
        with self.store.transaction() as c:
            task = self.store.task(self.task_id); snap = json.loads(task['snapshot']); snap['attachments'] = ['synthetic']
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(snap), self.task_id))
        self.rejected()

    def test_live_native_lock_prevents_close(self):
        self.paused()
        with ProcessLock(self.root/'.local/browser-executor.lock'): self.rejected()

    def test_live_gateway_lock_prevents_close(self):
        self.paused()
        with ProcessLock(self.root/'.local/gateway.lock'): self.rejected()

    def test_audit_failure_rolls_back_closing_state(self):
        self.paused()
        import bridge.owner_text_close7 as module
        original = module.OwnerTextGatewayStore7.transaction
        class Connection:
            def __init__(self, real): self.real = real
            def execute(self, sql, *args):
                if sql.startswith('INSERT INTO review_audit'):
                    raise OSError('synthetic audit write failure after task update')
                return self.real.execute(sql, *args)
        @contextmanager
        def failing(store):
            with original(store) as c: yield Connection(c)
        with patch.object(module.OwnerTextGatewayStore7, 'transaction', failing): self.rejected()

    def test_other_queued_task_prevents_review(self):
        self.paused(queued=True)
        self.rejected()

    def test_explicit_cli_flag_uses_typed_close(self):
        self.paused()
        import bridge.__main__ as cli
        output = io.StringIO()
        with patch.object(cli, 'ROOT', self.root), patch.object(sys, 'argv',
                ['bridge', 'review', 'resolve-task', self.task_id, '--decision', 'close-without-retry', '--schema7-text']), redirect_stdout(output):
            cli.main()
        self.assertEqual(json.loads(output.getvalue())['state'], 'CLOSED_UNCONFIRMED')

    def test_missing_database_is_not_created(self):
        root = self.root/'missing'
        with self.assertRaisesRegex(BridgeError, 'STATE_FILE_MISSING'):
            close_text_review7(root, 'a'*32, decision='close-without-retry')
        self.assertFalse(root.exists())

    def test_unapproved_decision_does_not_modify_state(self):
        self.paused(); before = self.evidence()
        with self.assertRaisesRegex(BridgeError, 'INVALID_REVIEW_DECISION'):
            close_text_review7(self.root, self.task_id, decision='retry')
        self.assertEqual(before, self.evidence())


class LegacyCloseTests(TextFixture):
    def test_explicit_schema7_close_rejects_legacy_without_migration(self):
        self.claim('legacy synthetic task'); self.host.close()
        with closing(self.store.connect()) as c: before = list(c.iterdump())
        with self.assertRaises(BridgeError):
            close_text_review7(self.root, self.job['task_id'], decision='close-without-retry')
        with closing(self.store.connect()) as c: self.assertEqual(before, list(c.iterdump()))


if __name__ == '__main__': unittest.main()
