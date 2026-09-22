from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest

from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_migration import plan_schema7
from bridge.attachment_repository import AttachmentJobRepository, EXECUTOR, MODE
from bridge.attachment_store import AttachmentStore7
from bridge.attachment_submission import AttachmentSubmissionService
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Incoming
from bridge.feishu import Gateway
from bridge.feishu_files import FileReference
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message
from bridge.poe_text import OwnerTextService, history_hash, ENTRY
from test_attachment_drafts import MemorySource
from test_attachment_migration import MigrationFixture
from test_attachment_native_preview import bound, hello, message
from test_attachment_submission import RecordingTransport
from test_m1 import event

ROOT = Path(__file__).resolve().parents[1]


class Schema7Fixture(MigrationFixture):
    def setUp(self):
        super().setUp(); self.migrate()
        self.store = AttachmentStore7(self.store.path)
        self.source = MemorySource()
        self.drafts = AttachmentDrafts(self.store, self.policy, self.source, profile=getattr(self, 'attachment_profile', 'txt_v1'))
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy,
            parameters_enabled=True, attachment_drafts=self.drafts)
        if getattr(self, 'fresh_attachment_topic', False):
            self.assertTrue(self.send('/new')['ok'])
        self.contents = getattr(self, 'attachment_contents', [('跨块.txt', ('蓝鲸🐋'.encode()*2341)+b'\n'),
                         ('boundary.txt', b'x'*16384), ('bom.txt', b'\xef\xbb\xbf'+'合成附件。\n'.encode())])
        self.draft_id = self.send('/files new', mid='schema7-batch')['draft_id']
        for i, (name, data) in enumerate(self.contents):
            key = 'schema7-file-'+str(i); self.source.files[key] = (data, len(data))
            result = self.service.handle(Incoming(self.scope, key, '', 'file',
                file_reference=FileReference(key, name), reply_to='schema7-batch'))
            self.assertTrue(result['ok']); self.assertTrue(self.drafts.poll_once())
        self.assertTrue(self.send('/files question 只回复附件里的测试代号。')['ok'])
        review = self.send('/files review')
        token = re.search(r'/files confirm ([0-9a-f]{12})', review['text']).group(1)
        sealed = self.send('/files confirm '+token); self.assertTrue(sealed['ok'])
        self.preview_health = {**self.health, 'executor': EXECUTOR, 'mode': MODE, 'heartbeat': time.time()}
        self.store.set_health(self.preview_health)
        self.repo = AttachmentJobRepository(self.store, self.drafts)
        self.grant = self.repo.approve(self.draft_id, sealed['manifest_sha256'], confirmed=True)
        self.transport = RecordingTransport(); self.reopen_service()
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='SENT'")
        self.original_outbox = {row['id'] for row in self.rows('outbox')}
        self.payload = event('/files send '+self.grant, 'alice', 'schema7-submit')
        (self.root/'.local/attachment-schema7-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n')

    def rows(self, table):
        with closing(self.store.connect()) as c: return [dict(row) for row in c.execute('SELECT * FROM '+table)]

    def reopen_service(self):
        self.store = AttachmentStore7(self.store.path)
        self.drafts = AttachmentDrafts(self.store, self.policy, self.source, profile=getattr(self, 'attachment_profile', 'txt_v1'))
        self.repo = AttachmentJobRepository(self.store, self.drafts)
        self.gateway = Gateway(self.store, self.catalog, FeishuConfig('app', 'synthetic', 'tenant', self.allowed),
            self.transport, executor='browser_text', poe_policy=self.policy, parameters_enabled=True,
            attachment_drafts=True, resource_source=self.source, file_profile=getattr(self, 'attachment_profile', 'txt_v1'))
        self.gateway.service = AttachmentSubmissionService(self.repo)  # Offline injection only.

    def enqueue(self):
        result = self.gateway.accept(self.payload); self.assertTrue(result['ok'])
        self.bind_job(result['task_id'])
        return result

    def bind_job(self, task_id):
        self.task_id = task_id
        session = next(row for row in self.rows('poe_text_sessions') if row['id'] ==
                       next(row for row in self.rows('poe_text_jobs') if row['task_id'] == self.task_id)['session_id'])
        self.job = {'task_id': self.task_id, 'tab_id': 12, 'document_id': 'synthetic-document',
                    'target_url': session['chat_url'] or ENTRY, 'history_sha256': history_hash(json.loads(session['history']))}

    def assert_preserved(self, state):
        self.assertEqual(self.used(), 2)  # One old synthetic text task and one new attachment task.
        self.assertEqual(len(self.rows('tasks')), 2)
        self.assertEqual(next(row for row in self.rows('tasks') if row['id'] == self.task_id)['state'], state)
        with closing(self.store.connect()) as c:
            old_task = self.original['tasks'][0]
            self.assertEqual(tuple(c.execute('SELECT rowid,* FROM tasks WHERE id=?', (old_task[1],)).fetchone()), old_task)
        for path in (self.access, self.path):
            self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), self.config_hashes[path.name])
        self.assertEqual(self.version(), '7')

    def assert_review_notice(self, state='PENDING'):
        mid = hashlib.sha256(('attachment-lifecycle:'+self.task_id+':NEEDS_REVIEW').encode()).hexdigest()[:40]
        rows = [row for row in self.rows('outbox') if row['id'] == mid]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]['scope'], rows[0]['chat_id'], rows[0]['state']),
                         (self.scope.key(), self.scope.chat_id, state))
        self.assertEqual(rows[0]['content'], '附件任务已暂停并进入核对；不会自动重试，次数不恢复。')
        self.assertEqual(self.rows('attachment_upload_grants')[0]['revoked'], 1)


class Schema7ServiceTests(Schema7Fixture):
    def test_reopen_with_pending_batch_task_and_receipt_preserves_dedupe_and_unknown_delivery(self):
        first = self.enqueue(); self.transport.fail = True
        with self.assertLogs('bridge', level='ERROR'): self.assertTrue(self.gateway.poll_once())
        self.reopen_service(); self.store.recover_delivery()
        again = self.gateway.accept(self.payload)
        self.assertTrue(again['duplicate']); self.assertEqual(again['task_id'], first['task_id'])
        self.assertFalse(self.gateway.poll_once()); self.assertEqual(len(self.transport.items), 1)
        self.assertEqual([row['state'] for row in self.rows('outbox') if row['id'] not in self.original_outbox], ['DELIVERY_UNKNOWN'])
        with closing(self.store.connect()) as c:
            plan = plan_schema7(c)
            self.assertEqual(plan['from_version'], 7); self.assertFalse(plan['ready'])
            self.assertEqual(plan['pending'], {'tasks': 1, 'outbox': 1, 'drafts': 1})
        self.assert_preserved('QUEUED')


@unittest.skipUnless(os.name == 'nt' and shutil.which('node'), 'Windows and Node required')
class Schema7ClientTests(Schema7Fixture):
    def test_migrated_database_gateway_native_and_actual_js_preserve_all_original_bytes(self):
        first = self.enqueue(); duplicate = self.gateway.accept(self.payload)
        self.assertTrue(duplicate['duplicate']); self.assertEqual(duplicate['task_id'], first['task_id'])
        self.assertTrue(self.gateway.poll_once()); self.assertFalse(self.gateway.poll_once())
        proc = subprocess.run([shutil.which('node'), str(ROOT/'tests/attachment_client_pipe.mjs'),
            sys.executable, str(self.root), json.dumps(self.job), 'schema7'], cwd=ROOT, capture_output=True, timeout=15)
        self.assertEqual(proc.returncode, 0, 'Synthetic migrated client/Host failed'); self.assertEqual(proc.stderr, b'')
        result = json.loads(proc.stdout)
        metadata = [{'name': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()} for name, data in self.contents]
        self.assertEqual(result, {'state': 'READY', 'poe_send_enabled': False, 'files': metadata,
            'requests': 9, 'disconnects': 1, 'host_exit_code': 0, 'listeners': 0})
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'NEEDS_REVIEW')
        self.reopen_service(); self.assertTrue(self.gateway.accept(self.payload)['duplicate'])
        with AttachmentHostSession(self.repo) as host:
            self.assertEqual(host.status['recovered_tasks'], 0)
            # A held attachment also revokes its consumed upload grant.
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_UPLOAD_GRANT_INVALID'):
                host.start_transfer(self.task_id, tab_id=12, document_id='synthetic-document',
                    target_url=self.job['target_url'], observed_history_sha256=self.job['history_sha256'])
        self.assertTrue(self.gateway.poll_once()); self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.transport.items), 2)
        self.assert_preserved('NEEDS_REVIEW')
        self.assert_review_notice('SENT')
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass


@unittest.skipUnless(os.name == 'nt', 'Windows Native pipes required')
class Schema7ProcessTests(Schema7Fixture):
    def child(self):
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT/'tests/attachment_schema7_process.py'), str(self.root)], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed: stream.close()
        self.addCleanup(cleanup); return proc

    def read(self, proc):
        result = queue.Queue()
        def read_owned_pipe():
            try: result.put(read_message(proc.stdout))
            except Exception as exc: result.put(exc)
        thread = threading.Thread(target=read_owned_pipe, daemon=True); thread.start()
        value = result.get(timeout=8); thread.join(timeout=1)
        if isinstance(value, Exception): raise value
        return value

    def start(self):
        self.enqueue(); proc = self.child()
        write_message(proc.stdin, hello()); connection = bound(self.read(proc))
        write_message(proc.stdin, message('start', 2, **connection, **self.job))
        reply = self.read(proc); self.assertTrue(reply['ok']); offer = reply['offer']
        write_message(proc.stdin, message('frame', 3, **connection, task_id=self.task_id,
            transfer_id=offer['transfer_id'], context_id=offer['context_id'], tab_id=12,
            document_id='synthetic-document', frame_seq=0))
        self.assertEqual(self.read(proc)['frame']['kind'], 'begin')
        return proc

    def test_eof_before_chunks_on_migrated_database_holds_without_partial_success_or_refund(self):
        proc = self.start(); proc.stdin.close(); proc.wait(timeout=8)
        self.assertEqual(proc.returncode, 0); self.assertEqual(proc.stderr.read(), b'')
        self.reopen_service(); self.assertTrue(self.gateway.accept(self.payload)['duplicate'])
        self.assert_preserved('NEEDS_REVIEW')
        self.assert_review_notice()
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'NEEDS_REVIEW')
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass

    def test_forced_host_exit_recovers_under_new_schema7_host_without_a_second_claim(self):
        proc = self.start(); proc.kill(); proc.wait(timeout=8)
        self.assertEqual(next(row for row in self.rows('tasks') if row['id'] == self.task_id)['state'], 'RUNNING')
        self.reopen_service()
        with AttachmentHostSession(self.repo) as host:
            self.assertEqual(host.status['recovered_tasks'], 1)
        with AttachmentHostSession(self.repo) as second:
            self.assertEqual(second.status['recovered_tasks'], 0)
        self.assertTrue(self.gateway.accept(self.payload)['duplicate'])
        self.assert_preserved('NEEDS_REVIEW')
        self.assert_review_notice()

    def test_revocation_interrupts_idle_native_input_and_preserves_migrated_task(self):
        proc = self.start()
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        proc.wait(timeout=8); self.assertEqual(proc.returncode, 2); self.assertEqual(proc.stderr.read(), b'')
        self.assertEqual(self.read(proc)['code'], 'NATIVE_PREVIEW_IO_STOPPED')
        self.reopen_service(); self.assert_preserved('NEEDS_REVIEW')
        self.assert_review_notice()
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass
