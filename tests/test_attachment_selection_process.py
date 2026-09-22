import json
import io
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import unittest

from bridge.attachment_file_selection import AUDIT_INTENT, AUDIT_RESULT
from bridge.attachment_host_session import AttachmentHostSession
from bridge.native_protocol import read_message, write_message
from test_attachment_upload_intent import IntentFixture

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(shutil.which('node') and (ROOT / 'node_modules/linkedom').exists(), 'Node/linkedom not installed')
class AttachmentSelectionProcessTests(IntentFixture):
    def test_registered_default_host_does_not_enable_v7_or_consume_a_task(self):
        stream = io.BytesIO()
        write_message(stream, {'v': 7, 'action': 'hello', 'seq': 1,
            'nonce': '12345678-1234-1234-1234-123456789abc',
            'capabilities': ['attachment_bytes_v1', 'attachment_upload_intent_v1', 'attachment_file_selection_v1']})
        child = subprocess.run([sys.executable, '-X', 'utf8', '-c',
            'import sys; from bridge.native_host import main; raise SystemExit(main(sys.argv[1]))', str(self.root)],
            cwd=ROOT, input=stream.getvalue(), capture_output=True, timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(child.returncode, 2); self.assertEqual(child.stderr, b'')
        response = io.BytesIO(child.stdout)
        self.assertEqual(read_message(response), {'v': 1, 'ok': False, 'code': 'INVALID_NATIVE_MESSAGE'})
        self.assertIsNone(read_message(response)); self.assert_preserved('QUEUED')

    def run_scenario(self, scenario):
        (self.root / '.local/attachment-selection-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_SELECTION_ROOT\n')
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        history = json.loads(next(r['history'] for r in self.rows('poe_text_sessions') if r['chat_url'] == self.job['target_url']))
        payload = {'root': str(self.root), 'python': sys.executable, 'scenario': scenario, 'history': history,
            'target_url': self.job['target_url'], 'rows': [
                {'id': history[0]['user_message_id'], 'role': 'user', 'text': 'synthetic migration question'},
                {'id': history[0]['assistant_message_id'], 'role': 'assistant', 'text': 'synthetic migration answer'}]}
        child = subprocess.run(['node', 'tests/attachment_selection_process_client.mjs'], cwd=ROOT,
            input=json.dumps(payload, ensure_ascii=False)+'\n', text=True, encoding='utf-8', capture_output=True,
            timeout=35, creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(child.returncode, 0, child.stderr[:4000]); self.assertEqual(child.stderr, '')
        result = json.loads(child.stdout)
        self.assertEqual(result['native_exit'], 0); self.assertEqual(result['disconnects'], 1)
        self.assertEqual(result['timers'], 0); self.assertFalse(result['real_poe_used']); self.assertFalse(result['question_sent'])
        selected = scenario in ('success', 'lost_result_receipt', 'setter_failure')
        journal = scenario not in ('foreign_document', 'disconnect_chunk')
        report = scenario in ('success', 'lost_result_receipt')
        self.assertEqual(result['assignments'], int(selected))
        self.assertEqual(result['files'], 3 if selected else 0)
        self.assertEqual(result['bytes'], 39814 if selected else 0)
        self.assertEqual(result['events'], ['input', 'change'] if report else [])
        self.assertEqual(result['state'], 'RECORDED' if scenario == 'success' else 'FAILED')
        self.assertEqual(result['counts'], {'intent': int(journal), 'selection_permit': int(journal), 'selection_result': int(report)})
        self.assertEqual(len([r for r in self.rows('review_audit') if r['object_type'] == AUDIT_INTENT]), int(journal))
        self.assertEqual(len([r for r in self.rows('review_audit') if r['object_type'] == AUDIT_RESULT]), int(report))
        self.reviewed(journal=journal)
        self.assertIsNone(self.proof()['user_message_id']); self.assertIsNone(self.proof()['answer_hash'])
        with AttachmentHostSession(self.repo) as replacement: self.assertEqual(replacement.status['recovered_tasks'], 0)
        self.assert_review_notice()

    def test_windows_native_to_bundled_document_files_selection_and_journal(self): self.run_scenario('success')
    def test_windows_native_lost_selection_permit_never_reaches_input(self): self.run_scenario('lost_permit_receipt')
    def test_windows_native_lost_observation_receipt_keeps_one_selection(self): self.run_scenario('lost_result_receipt')
    def test_windows_native_original_document_mismatch_prevents_file_transfer(self): self.run_scenario('foreign_document')
    def test_windows_native_partial_bytes_disconnect_releases_page_buffers(self): self.run_scenario('disconnect_chunk')
    def test_windows_native_setter_effect_then_failure_retains_review(self): self.run_scenario('setter_failure')
