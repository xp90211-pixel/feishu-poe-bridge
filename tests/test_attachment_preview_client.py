import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from bridge.lock import ProcessLock
from bridge.poe_test import ENTRY
from bridge.poe_text import history_hash
from test_attachment_repository import RepositoryFixture

ROOT = Path(__file__).resolve().parents[1]


class AttachmentClientPipeTests(RepositoryFixture):
    @unittest.skipUnless(sys.platform == 'win32' and shutil.which('node'), 'Windows and Node required')
    def test_javascript_client_and_real_python_driver_transfer_then_eof_preserve_one_task(self):
        task_id = self.enqueue()['task_id']
        (self.root / '.local/attachment-test-root.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_TEST_ROOT\n')
        job = {'task_id': task_id, 'tab_id': 12, 'document_id': 'synthetic-document',
               'target_url': ENTRY, 'history_sha256': history_hash([])}
        proc = subprocess.run([shutil.which('node'), str(ROOT / 'tests/attachment_client_pipe.mjs'),
            sys.executable, str(self.root), json.dumps(job)], cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, 'Synthetic client/Host process failed')
        self.assertEqual(proc.stderr, b'')
        result = json.loads(proc.stdout)
        self.assertEqual(result, {'state': 'READY', 'poe_send_enabled': False,
            'files': [{'name': 'sample.txt', 'size': 25,
                       'sha256': hashlib.sha256(b'synthetic upload preview\n').hexdigest()}],
            'requests': 6, 'disconnects': 1, 'host_exit_code': 0, 'listeners': 0})
        self.assertEqual(len(self.rows('tasks')), 1)
        self.assertEqual(self.rows('tasks')[0]['id'], task_id)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)
        mid = hashlib.sha256(('attachment-lifecycle:'+task_id+':NEEDS_REVIEW').encode()).hexdigest()[:40]
        notices = [row for row in self.rows('outbox') if row['id'] == mid]
        self.assertEqual(len(notices), 1)
        self.assertEqual((notices[0]['scope'], notices[0]['chat_id'], notices[0]['state']),
                         (self.scope.key(), self.scope.chat_id, 'PENDING'))
        with ProcessLock(self.root / '.local/browser-executor.lock'): pass


if __name__ == '__main__': unittest.main()
