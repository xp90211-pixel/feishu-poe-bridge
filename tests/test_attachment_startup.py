from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import unittest
from unittest.mock import patch

from bridge.attachment_startup import AttachmentStartupRecovery
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.native_protocol import write_message
from test_attachment_notices import NoticeFixture
from test_attachment_repository import RepositoryFixture
import test_attachment_schema7 as schema7_helpers

ROOT = Path(__file__).resolve().parents[1]


class StartupFixture(NoticeFixture):
    def setUp(self):
        super().setUp(); self.startup = AttachmentStartupRecovery(self.store)

    def retired(self, result, count=1):
        self.assertEqual(result, {'ok':True, 'retired':count, 'other_running_tasks':0,
            'new_execution_allowed':False, 'poe_resubmitted':False, 'quota_restored':False})


class AttachmentStartupTests(StartupFixture):
    def test_current_access_and_policy_can_be_missing_while_old_work_is_retired_once(self):
        self.claim_attachment(); access, policy = self.access.read_bytes(), self.path.read_bytes()
        try:
            self.access.unlink(); self.path.unlink()
            with self.assertRaises(BridgeError): self.start_host()
            with self.locked() as locks:
                with self.assertRaises(BridgeError): self.lifecycle.recover(**locks)
                first = self.startup.retire(**locks); before = self.image()
                second = self.startup.retire(**locks)
                self.assertEqual(self.image(), before)
            self.retired(first); self.retired(second, 0)
            self.assertFalse(self.access.exists()); self.assertFalse(self.path.exists())
        finally:
            self.access.write_bytes(access); self.path.write_bytes(policy)
        self.assert_review()

    def test_revoked_access_expired_policy_and_invalid_document_binding_do_not_authorize_restart(self):
        self.claim_attachment(); access = self.access.read_bytes()
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_upload_grants SET revoked=1')
            c.execute("UPDATE attachment_upload_jobs SET binding='invalid old document binding'")
        try:
            self.access.write_bytes(b'{}')
            with self.locked() as locks, patch('time.time', return_value=self.policy['expires_at']+1):
                self.retired(self.startup.retire(**locks))
            with self.assertRaises(BridgeError): self.start_host()
            self.assertEqual(self.access.read_bytes(), b'{}')
        finally: self.access.write_bytes(access)
        self.assert_review()

    def test_retirement_does_not_read_policy_access_or_original_cached_file_bytes(self):
        self.claim_attachment()
        with self.locked() as locks, patch('bridge.attachment_lifecycle.load_access', side_effect=AssertionError('read access')), \
             patch.object(self.repo, '_context', side_effect=AssertionError('read context')), \
             patch.object(self.repo, 'read_file', side_effect=AssertionError('read file')):
            self.retired(self.startup.retire(**locks))
        self.assert_review(); self.assertEqual(len(list(self.drafts.directory.glob('*.bin'))), 3)

    def test_both_correct_project_locks_are_required_and_foreign_locks_are_refused(self):
        self.claim_attachment(); before = self.image()
        with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'): self.startup.retire()
        with ProcessLock(self.root/'.local/gateway.lock') as gateway:
            with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'): self.startup.retire(gateway_lock=gateway)
        with ProcessLock(self.root/'other/gateway.lock') as gateway, ProcessLock(self.root/'other/browser-executor.lock') as executor:
            with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
                self.startup.retire(gateway_lock=gateway, executor_lock=executor)
        self.assertEqual(self.image(), before)

    def test_dropped_lock_during_retirement_rolls_back_notification_and_state(self):
        from bridge import attachment_notices
        self.claim_attachment(); before = self.image(); original = attachment_notices.hold
        with self.locked() as locks:
            def release_after_hold(*args, **kwargs):
                result = original(*args, **kwargs); locks['executor_lock'].__exit__(None,None,None); return result
            with patch('bridge.attachment_startup.notices.hold', side_effect=release_after_hold):
                with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'): self.startup.retire(**locks)
        self.assertEqual(self.image(), before)
        with self.locked() as locks: self.retired(self.startup.retire(**locks))
        self.assert_review()

    def test_borrowed_transaction_never_commits_and_later_caller_failure_rolls_back(self):
        self.claim_attachment(); before = self.image()
        with self.locked() as locks:
            with self.assertRaisesRegex(RuntimeError, 'synthetic caller rollback'):
                with self.store.transaction() as c:
                    self.retired(self.startup.retire_in_transaction(c, **locks))
                    self.assertTrue(c.in_transaction); self.assertEqual(self.image(), before)
                    raise RuntimeError('synthetic caller rollback')
        self.assertEqual(self.image(), before)

    def test_inactive_and_foreign_transactions_cannot_retire_tasks(self):
        self.claim_attachment(); before = self.image()
        with self.locked() as locks, closing(self.store.connect()) as c:
            with self.assertRaisesRegex(BridgeError, 'TRANSACTION_REQUIRED'): self.startup.retire_in_transaction(c, **locks)
        with self.locked() as locks, closing(sqlite3.connect(':memory:', isolation_level=None)) as c:
            c.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(BridgeError, 'STORE_TRANSACTION_DATABASE_MISMATCH'): self.startup.retire_in_transaction(c, **locks)
            c.rollback()
        self.assertEqual(self.image(), before)

    def test_outbox_failure_rolls_back_and_second_start_retains_one_original_notice(self):
        self.claim_attachment(); before = self.image()
        with self.locked() as locks, self.deny_write(sqlite3.SQLITE_INSERT, 'outbox'):
            with self.assertRaises(sqlite3.DatabaseError): self.startup.retire(**locks)
        self.assertEqual(self.image(), before)
        with self.locked() as locks: self.retired(self.startup.retire(**locks))
        self.assert_review()

    def test_caught_borrowed_transaction_error_cannot_commit_partial_retirement(self):
        self.claim_attachment(); before = self.image()
        with self.locked() as locks, self.store.transaction() as c:
            c.execute('INSERT INTO meta(key,value) VALUES(?,?)', ('synthetic-startup-caller','kept'))
            c.set_authorizer(lambda a,b,_c,_d,_e: sqlite3.SQLITE_DENY
                if (a,b)==(sqlite3.SQLITE_INSERT,'outbox') else sqlite3.SQLITE_OK)
            try:
                with self.assertRaises(sqlite3.DatabaseError): self.startup.retire_in_transaction(c, **locks)
            finally: c.set_authorizer(None)
            self.assertTrue(c.in_transaction)
        after = self.image()
        retained = [row for row in after['meta'] if row[1] == 'synthetic-startup-caller']
        self.assertEqual(len(retained), 1); self.assertEqual(retained[0][2], 'kept')
        after['meta'].remove(retained[0]); self.assertEqual(after, before)

    def test_all_candidates_validate_before_any_task_is_retired(self):
        self.claim_attachment()
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'RUNNING',?,99999999999)",
                ('e'*32, self.scope.key(), json.dumps({'mode':'poe_owner_attachment_preview'})))
        before = self.image()
        with self.locked() as locks, self.assertRaisesRegex(BridgeError, 'TASK_INVALID'): self.startup.retire(**locks)
        self.assertEqual(self.image(), before); self.assertEqual(self.notices(), [])

    def test_queued_attachment_and_other_running_task_are_not_changed_or_enabled(self):
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'RUNNING',?,99999999999)",
                ('e'*32, self.scope.key(), json.dumps({'mode':'poe_owner_text'})))
        before = self.image()
        with self.locked() as locks: result = self.startup.retire(**locks)
        self.assertEqual(result, {'ok':True, 'retired':0, 'other_running_tasks':1,
            'new_execution_allowed':False, 'poe_resubmitted':False, 'quota_restored':False})
        self.assertEqual(self.image(), before)

    def test_missing_review_notice_is_not_repaired_by_startup_retirement(self):
        self.claim_attachment()
        with self.locked() as locks: self.startup.retire(**locks)
        mid = self.notices()[0]['id']
        with self.store.transaction() as c: c.execute('DELETE FROM outbox WHERE id=?', (mid,))
        before = self.image()
        with self.locked() as locks, self.assertRaisesRegex(BridgeError, 'RECEIPT_CHANGED'): self.startup.retire(**locks)
        self.assertEqual(self.image(), before)


class StartupSchema6Tests(RepositoryFixture):
    def test_current_schema6_even_with_preview_tables_has_no_startup_retirement_entry(self):
        before = self.rows('tasks')
        with self.assertRaisesRegex(BridgeError, 'STORE_REQUIRED'): AttachmentStartupRecovery(self.store)
        self.assertEqual(self.rows('tasks'), before)


@unittest.skipUnless(os.name == 'nt', 'Windows process locks required')
class StartupProcessTests(StartupFixture):
    def child(self):
        proc = subprocess.Popen([sys.executable, '-X', 'utf8', '-W', 'error::ResourceWarning',
            str(ROOT/'tests/attachment_startup_process.py'), str(self.root)], cwd=ROOT,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin, proc.stdout, proc.stderr):
                if not stream.closed: stream.close()
        self.addCleanup(cleanup); return proc

    read = schema7_helpers.Schema7ProcessTests.read

    def test_killed_process_before_commit_rolls_back_then_second_start_retires_once(self):
        self.claim_attachment(); before = self.image(); proc = self.child()
        self.assertEqual(self.read(proc), {'stage':'locked'})
        with self.assertRaises(BridgeError):
            with ProcessLock(self.root/'.local/gateway.lock'): pass
        write_message(proc.stdin, {'action':'retire'}); staged = self.read(proc)
        self.assertEqual(staged['stage'], 'uncommitted'); self.assertEqual(staged['retired'], 1)
        self.assertEqual(self.image(), before)
        proc.kill(); proc.wait(timeout=8); self.assertEqual(self.image(), before)
        with self.locked() as locks:
            self.retired(self.startup.retire(**locks)); self.retired(self.startup.retire(**locks), 0)
        self.assert_review()

    def test_committed_process_without_access_or_policy_never_starts_new_execution(self):
        self.claim_attachment(); access, policy = self.access.read_bytes(), self.path.read_bytes()
        try:
            self.access.unlink(); self.path.unlink(); proc = self.child()
            self.assertEqual(self.read(proc), {'stage':'locked'})
            write_message(proc.stdin, {'action':'retire'}); staged = self.read(proc)
            self.assertEqual(staged['retired'], 1); self.assertIs(staged['new_execution_allowed'], False)
            write_message(proc.stdin, {'action':'commit'})
            self.assertEqual(self.read(proc), {'stage':'committed', 'new_execution_allowed':False})
            proc.stdin.close(); proc.wait(timeout=8)
            self.assertEqual(proc.returncode, 0); self.assertEqual(proc.stderr.read(), b'')
            with self.locked() as locks: self.retired(self.startup.retire(**locks), 0)
            with self.assertRaises(BridgeError): self.start_host()
        finally:
            self.access.write_bytes(access); self.path.write_bytes(policy)
        self.assert_review()
