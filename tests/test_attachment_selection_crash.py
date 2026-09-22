import json
from pathlib import Path
import sys
import time

from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_file_selection import selection_request, result_request, AUDIT_INTENT, AUDIT_RESULT
from bridge.native_protocol import write_message
from test_attachment_upload_intent import IntentFixture, request_for
import test_attachment_upload_intent_process as process_fixture

ROOT = Path(__file__).resolve().parents[1]


class AttachmentSelectionCrashTests(IntentFixture):
    spawn = process_fixture.AttachmentUploadIntentProcessTests.spawn
    read = process_fixture.AttachmentUploadIntentProcessTests.read

    def stop_at_commit(self, action, fault):
        (self.root / '.local/attachment-selection-crash.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_SELECTION_CRASH\n')
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        child = self.spawn([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT / 'tests/attachment_selection_crash_process.py'), str(self.root)])
        self.assertEqual(self.read(child), {'ok': True})
        write_message(child.stdin, {'action': 'start', 'job': self.job}); offer = self.read(child); frames = []
        for seq in range(20):
            write_message(child.stdin, {'action': 'frame', 'request': {'transfer_id': offer['transfer_id'],
                'context_id': offer['context_id'], 'tab_id': self.job['tab_id'], 'document_id': self.job['document_id'], 'seq': seq}})
            frame = self.read(child); frames.append(frame)
            if frame['kind'] == 'end': break
        self.assertEqual(frames[-1]['kind'], 'end')
        write_message(child.stdin, {'action': 'intent', 'request': request_for(self.job, offer, frames[0]['manifest'])})
        intent = self.read(child)
        request = selection_request({'intent_id': intent['intent_id'], 'offer': offer}, self.job, 'b' * 32)
        if action == 'result':
            write_message(child.stdin, {'action': 'permit', 'request': request, 'fault': 'none'})
            request = result_request(self.read(child), self.job)
        write_message(child.stdin, {'action': action, 'request': request, 'fault': fault})
        self.assertEqual(self.read(child), {'checkpoint': fault.upper()})
        child.kill(); child.wait(timeout=8); self.assertEqual(child.stderr.read(), b'')
        self.assert_preserved('RUNNING')
        intent_written = action == 'result' or fault == 'after_commit'
        result_written = action == 'result' and fault == 'after_commit'
        audits = self.rows('review_audit')
        self.assertEqual(len([r for r in audits if r['object_type'] == AUDIT_INTENT]), int(intent_written))
        self.assertEqual(len([r for r in audits if r['object_type'] == AUDIT_RESULT]), int(result_written))
        expected = 'ATTACHMENT_FILE_CARDS_OBSERVED' if result_written else (
            'ATTACHMENT_FILE_SELECTION_INTENT' if intent_written else 'ATTACHMENT_UPLOAD_INTENT')
        self.assertEqual(self.proof()['phase'], expected)
        self.assertIsNone(self.proof()['user_message_id'])
        self.store.set_health({**self.preview_health, 'heartbeat': time.time()})
        with AttachmentHostSession(self.repo) as replacement: self.assertEqual(replacement.status['recovered_tasks'], 1)
        self.reviewed()
        with AttachmentHostSession(self.repo) as replacement: self.assertEqual(replacement.status['recovered_tasks'], 0)
        self.assert_review_notice()

    def test_kill_before_selection_commit_has_no_permit_but_still_requires_review(self): self.stop_at_commit('permit', 'before_commit')
    def test_kill_after_selection_commit_preserves_consumed_permission(self): self.stop_at_commit('permit', 'after_commit')
    def test_kill_before_observation_commit_keeps_uncertain_selection(self): self.stop_at_commit('result', 'before_commit')
    def test_kill_after_observation_commit_keeps_card_evidence_and_no_send_proof(self): self.stop_at_commit('result', 'after_commit')
