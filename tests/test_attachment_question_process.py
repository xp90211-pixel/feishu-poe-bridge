import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_question_submit import AUDIT_TYPE, EXECUTION_PHASE
from bridge.attachment_host_session import AttachmentHostSession
from bridge.native_protocol import read_message, write_message
from test_attachment_question_submit import QuestionSubmitFixture

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('node') and (ROOT / 'node_modules/linkedom').exists(), 'Node/linkedom required')
class AttachmentQuestionProcessTests(QuestionSubmitFixture):
    def run_scenario(self, scenario):
        (self.root / '.local/attachment-question-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_QUESTION_ROOT\n')
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        payload = {'root': str(self.root), 'python': sys.executable, 'scenario': scenario}
        child = subprocess.run(['node', 'tests/attachment_question_process_client.mjs'], cwd=ROOT,
            input=json.dumps(payload)+'\n', text=True, encoding='utf-8', capture_output=True, timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(child.returncode, 0, child.stderr[:5000]); self.assertEqual(child.stderr, '')
        result = json.loads(child.stdout)
        self.assertEqual(result['counts'], {'intent': 1, 'selection_permit': 1, 'selection_result': 1, 'question_submit': 1})
        self.assertEqual(result['assignments'], 1); self.assertEqual(result['events'], ['input', 'change'])
        self.assertEqual((result['files'], result['bytes']), (3, 39814))
        self.assertEqual((result['buffered_bytes'], result['prepared_files'], result['native_exit']),
            (0, 0, 2 if scenario == 'changed_parameters' else 0))
        self.assertFalse(result['real_poe_used']); self.assertFalse(result['upload_verified']); self.assertFalse(result['answer_observed'])
        self.assertEqual(result['clicks'], int(scenario in ('success', 'click_throws')))
        self.assertEqual(result['submit_attempted'], scenario in ('success', 'click_throws'))
        self.assertEqual(result['state'], 'CLICK_ATTEMPTED' if scenario == 'success' else 'NEEDS_REVIEW')
        self.assertEqual(result['intent_state'], 'UNKNOWN' if scenario in ('lost_permit', 'changed_parameters') else 'RECORDED')
        expected_intents = int(scenario != 'changed_parameters')
        self.assertEqual(len(self.audits(AUDIT_TYPE)), expected_intents)
        self.assertEqual(self.proof()['phase'], EXECUTION_PHASE if expected_intents else 'ATTACHMENT_FILE_CARDS_OBSERVED')
        actions = result['preparation_actions']
        self.assertEqual((actions['open'], actions['close'], actions['fill'], actions['files']), (1, 1, 1, 1))
        self.assertEqual(actions['send'], result['clicks'])
        snapshot = json.loads(next(r for r in self.rows('tasks') if r['id'] == self.task_id)['snapshot'])
        self.assertEqual(result['preparation']['parameters'], snapshot['settings'])
        self.assertEqual(result['preparation']['parameter_version'], snapshot['config_version'])
        self.assertIsNone(self.proof()['user_message_id']); self.assertIsNone(self.proof()['answer_hash']); self.reviewed()
        with AttachmentHostSession(self.repo) as replacement: self.assertEqual(replacement.status['recovered_tasks'], 0)
        self.assertEqual(len(self.audits(AUDIT_TYPE)), expected_intents)

    def test_native_bytes_selection_and_question_gate_commit_before_one_synthetic_click(self): self.run_scenario('success')
    def test_lost_native_submit_receipt_leaves_one_intent_and_zero_clicks(self): self.run_scenario('lost_permit')
    def test_question_changed_after_native_commit_leaves_zero_clicks(self): self.run_scenario('edited_draft')
    def test_unknown_click_after_native_commit_is_never_repeated(self): self.run_scenario('click_throws')
    def test_native_rejects_parameter_readback_from_another_version_without_committing_send(self): self.run_scenario('changed_parameters')

    def test_registered_default_native_host_rejects_v8_without_claiming_task(self):
        stream = io.BytesIO()
        write_message(stream, {'v': 8, 'action': 'hello', 'seq': 1,
            'nonce': '12345678-1234-1234-1234-123456789abc',
            'capabilities': ['attachment_bytes_v1', 'attachment_upload_intent_v1',
                'attachment_file_selection_v1', 'attachment_question_submit_v2']})
        child = subprocess.run([sys.executable, '-X', 'utf8', '-c',
            'import sys; from bridge.native_host import main; raise SystemExit(main(sys.argv[1]))', str(self.root)],
            cwd=ROOT, input=stream.getvalue(), capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(child.returncode, 2); self.assertEqual(child.stderr, b'')
        response = io.BytesIO(child.stdout)
        self.assertEqual(read_message(response), {'v': 1, 'ok': False, 'code': 'INVALID_NATIVE_MESSAGE'})
        self.assertIsNone(read_message(response)); self.assert_preserved('QUEUED')
