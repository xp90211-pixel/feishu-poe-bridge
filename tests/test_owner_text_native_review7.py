"""Explicit reconciliation of a synthetic submitted followup after Native loss."""
from contextlib import closing
import json
import os
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import RuntimeOwnerTextHost7
from bridge.owner_text_schema7 import OwnerTextStore7
from bridge.poe_text import BOT, text_hash
from bridge.poe_text_review import reconcile_text_answer
from test_owner_text_review7 import ROOT, TextReview7Fixture


class NativeAnswerReview7Tests(TextReview7Fixture):
    def paused_proof(self):
        self.claim('schema7 followup'); self.prepare(); self.intent(); self.submit()
        submitted_id = self.user_id
        # Model an abrupt Native exit. The real Windows process termination
        # boundary is covered separately by test_owner_text_interruption.
        self.host.active = None; self.host.close()
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)
        self.seq = 0; self.call('hello'); self.host.close()
        self.assertEqual(self.store.task(self.job['task_id'])['state'], 'NEEDS_REVIEW')
        prior = self.job['history'][0]
        def msg(mid, role, text):
            return {'id': mid, 'role': role, 'complete': True, 'text': text,
                    'copy': True, 'follow': role == 'assistant'}
        now = time.time()
        page = {'observed_at': now - 2, 'tab_id': 10, 'url': self.chat, 'bot': BOT,
                'draft_empty': True, 'messages': [
                    msg(prior['user_message_id'], 'user', 'synthetic migration question'),
                    msg(prior['assistant_message_id'], 'assistant', 'synthetic migration answer'),
                    msg(submitted_id, 'user', 'schema7 followup'),
                    msg('message-1000', 'assistant', 'synthetic recovered answer')]}
        self.proof = {'v': 1, 'source': 'operator_read_only_poe_dom',
                      'pages': [page, {**page, 'observed_at': now}]}
        self.proof_path = self.root / '.local/native-observed.json'
        self.write_proof(self.proof)

    def write_proof(self, value):
        self.proof_path.write_text(json.dumps(value, ensure_ascii=False), encoding='utf-8')

    def recover(self):
        return reconcile_text_answer(self.root, self.job['task_id'], self.proof_path,
                                     confirmed=True, schema7=True, native_interrupted=True)

    def test_observed_answer_completes_once_with_original_id_route_parameters_and_quota(self):
        self.paused_proof(); before = self.image()
        result = self.recover()
        self.assertTrue(result['completed_from_observed_page'])
        self.assertFalse(result['poe_resubmitted']); self.assertFalse(result['quota_restored'])
        after = self.image()
        for table in ('poe_text_grants', 'poe_text_parameter_checks', 'poe_text_current',
                      'attachment_drafts', 'attachment_files', 'attachment_upload_jobs'):
            self.assertEqual(before[table], after[table])
        with closing(self.store.connect()) as c:
            task = c.execute('SELECT * FROM tasks WHERE id=?', (self.job['task_id'],)).fetchone()
            self.assertEqual(task['state'], 'SUCCEEDED')
            self.assertEqual(task['result'], '[Poe / ' + BOT + ']\nsynthetic recovered answer')
            execution = c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task['id'],)).fetchone()
            self.assertEqual((execution['phase'], execution['user_message_id']), ('COMPLETED', self.user_id))
            delivery = c.execute('SELECT * FROM outbox WHERE id=?', (text_hash('result:' + task['id'])[:40],)).fetchone()
            self.assertEqual((delivery['scope'], delivery['chat_id'], delivery['content']),
                             (task['scope'], json.loads(task['snapshot'])['reply_chat_id'], task['result']))
            audit = json.loads(c.execute('SELECT decision FROM review_audit WHERE object_id=?', (task['id'],)).fetchone()[0])
            self.assertEqual(audit['action'], 'POE_TEXT_NATIVE_INTERRUPTION_RECONCILED')
            self.assertEqual(audit['previous_user_message_id'], audit['confirmed_user_message_id'])
            self.assertEqual(audit['proof_sha256'], text_hash(self.proof_path.read_text(encoding='utf-8')))
        self.assertEqual(self.used(), 2)
        self.rejected_unchanged('STATE_CONFLICT')

    def test_native_reason_requires_explicit_schema_and_observed_answer_confirmation(self):
        self.paused_proof(); before = self.image()
        for kwargs, code in [({'schema7': True, 'confirmed': True}, 'REASON_REJECTED'),
                             ({'native_interrupted': True, 'confirmed': True}, 'MODE_REJECTED'),
                             ({'schema7': True, 'native_interrupted': True}, 'CONFIRMATION_REQUIRED'),
                             ({'schema7': True, 'native_interrupted': 1, 'confirmed': True}, 'MODE_REJECTED')]:
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(BridgeError, code):
                reconcile_text_answer(self.root, self.job['task_id'], self.proof_path, **kwargs)
            self.assertEqual(self.image(), before)

    def test_changed_question_id_history_route_or_unstable_answer_never_writes(self):
        self.paused_proof()
        changes = [lambda p: [x['messages'][-2].update(id='message-999') for x in p['pages']],
                   lambda p: [x['messages'][0].update(text='foreign history') for x in p['pages']],
                   lambda p: [x.update(url='https://poe.com/chat/foreign1234') for x in p['pages']],
                   lambda p: [x.update(tab_id=11) for x in p['pages']],
                   lambda p: [x.update(draft_empty=False) for x in p['pages']],
                   lambda p: [x['messages'][-1].update(complete=False) for x in p['pages']],
                   lambda p: p['pages'][1]['messages'][-1].update(text='unstable answer')]
        for index, change in enumerate(changes):
            with self.subTest(index=index):
                proof = json.loads(json.dumps(self.proof)); change(proof); self.write_proof(proof)
                self.rejected_unchanged()

    def test_pre_submit_or_different_pause_reason_is_not_native_answer_recovery(self):
        self.paused_proof()
        for phase in ('CLAIMED', 'PREPARED', 'SUBMIT_INTENT', 'COMPLETED'):
            with self.subTest(phase=phase):
                with self.store.transaction() as c:
                    c.execute('UPDATE poe_execution SET phase=? WHERE task_id=?', (phase, self.job['task_id']))
                self.rejected_unchanged('STATE_CONFLICT')
        with self.store.transaction() as c:
            c.execute("UPDATE poe_execution SET phase='SUBMITTED' WHERE task_id=?", (self.job['task_id'],))
            c.execute('UPDATE outbox SET content=? WHERE id=?',
                      ('Poe 问答已暂停：POE_QUESTION_ID_CHANGED。请查看网页和 /status 核对；不会自动重发。',
                       text_hash('poe-text-paused:' + self.job['task_id'] + ':' + self.job['lease'])[:40]))
        self.rejected_unchanged('REASON_REJECTED')

    def test_missing_parameter_proof_or_inactive_gateway_prevents_answer_recovery(self):
        self.paused_proof()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_parameter_checks SET before_submit_at=NULL WHERE task_id=?', (self.job['task_id'],))
        self.rejected_unchanged('PARAMETERS_UNVERIFIED')
        self.store.set_health({**self.health, 'schema7_owner_text': False})
        self.rejected_unchanged('GATEWAY_REQUIRED')

    def test_executor_lock_and_outbox_failure_prevent_partial_recovery(self):
        self.paused_proof()
        with ProcessLock(self.root / '.local/browser-executor.lock'):
            self.rejected_unchanged()
        self.send('/set verbosity "high"'); self.send('/new')
        before = self.image()
        with patch.object(OwnerTextStore7, 'emit', side_effect=sqlite3.OperationalError('synthetic emission failure')):
            self.rejected_unchanged('OBSERVATION_INVALID')
        self.assertTrue(self.recover()['ok'])
        after = self.image()
        for table in ('poe_text_settings', 'poe_text_current', 'poe_text_grants'):
            self.assertEqual(after[table], before[table])

    def test_actual_cli_requires_explicit_native_mode_and_rejects_repeat(self):
        self.paused_proof()
        runner = 'from pathlib import Path; import sys; import bridge.__main__ as entry; from bridge.domain import BridgeError; entry.ROOT=Path(sys.argv.pop(1));\ntry: sys.exit(entry.main())\nexcept BridgeError as exc: print(exc.code,file=sys.stderr); sys.exit(2)'
        args = [sys.executable, '-X', 'utf8', '-c', runner, str(self.root), 'reconcile-text-answer',
                '--task-id', self.job['task_id'], '--proof', str(self.proof_path),
                '--schema7', '--confirm-observed-answer']
        def invoke(extra):
            return subprocess.run(args + extra, cwd=ROOT, capture_output=True, timeout=12,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        before = self.image(); default = invoke([])
        self.assertEqual(default.returncode, 2); self.assertIn(b'REASON_REJECTED', default.stderr)
        self.assertEqual(before, self.image())
        result = invoke(['--native-interrupted'])
        self.assertEqual(result.returncode, 0, result.stderr.decode())
        self.assertTrue(json.loads(result.stdout)['result_queued']); after = self.image()
        repeated = invoke(['--native-interrupted'])
        self.assertEqual(repeated.returncode, 2); self.assertIn(b'STATE_CONFLICT', repeated.stderr)
        self.assertEqual(after, self.image())
