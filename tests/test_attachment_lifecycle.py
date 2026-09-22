from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch
from bridge.attachment_lifecycle import AttachmentLifecycle
from bridge.domain import BridgeError, Incoming, Scope
from bridge.lock import ProcessLock
from bridge.native_protocol import write_message
from bridge.poe_text import OwnerTextService
from test_attachment_native_preview import bound, hello, message
from test_attachment_schema7 import Schema7Fixture
from test_m1 import event
from test_schema7_compatibility import TypedTextFixture


class LegacyCancelTests(Schema7Fixture):
    def test_legacy_cancel_cannot_change_only_the_attachment_task_row(self):
        self.enqueue()
        service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy)
        result = service.handle(Incoming(self.scope, 'legacy-cancel', '/cancel '+self.task_id))
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')
        self.assert_preserved('QUEUED')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'QUEUED')


class LifecycleFixture(Schema7Fixture):
    def setUp(self):
        super().setUp(); self.enqueue()
        self.lifecycle = AttachmentLifecycle(self.store)
        self.cancel = Incoming(self.scope,'lifecycle-cancel','/cancel '+self.task_id)
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='SENT'")
        self.old_ids = {row['id'] for row in self.rows('outbox')}

    def image(self):
        with closing(self.store.connect()) as c:
            names = [row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
            return {name:[tuple(row) for row in c.execute('SELECT rowid,* FROM '+name+' ORDER BY rowid')] for name in names}

    def claim_attachment(self):
        return self.repo.claim(self.task_id, run_id=self.preview_health['run_id'], native_session='7'*32,
            tab_id=self.job['tab_id'],document_id=self.job['document_id'],target_url=self.job['target_url'],
            observed_history_sha256=self.job['history_sha256'])

    def notices(self): return [row for row in self.rows('outbox') if row['id'] not in self.old_ids]
    def lifecycle_audit(self): return [row for row in self.rows('review_audit') if row['object_type']=='attachment_lifecycle']
    def assert_terminal(self, state):
        self.assert_preserved(state)
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'],state)
        grant = self.rows('attachment_upload_grants')[0]
        self.assertEqual(grant['revoked'],1); self.assertEqual(grant['consumed_task_id'],self.task_id)
        draft = next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        if state == 'NEEDS_REVIEW': self.assertEqual(draft['state'],'SEALED')
        else:
            self.assertEqual(draft['state'],'CANCELLED'); self.assertIsNone(draft['manifest'])
            for row in self.rows('attachment_files'):
                if row['draft_id']==self.draft_id:
                    self.assertEqual(row['state'],'CANCELLED'); self.assertIsNone(row['file_key'])


class AttachmentCancelTests(LifecycleFixture):
    def test_gateway_cancel_commits_all_state_once_and_unknown_delivery_does_not_resend(self):
        self.gateway.service = self.lifecycle
        payload = event(self.cancel.text,'alice',self.cancel.message_id)
        result = self.gateway.accept(payload); self.assertTrue(result['ok'])
        self.assert_terminal('CANCELLED'); self.assertEqual(len(self.lifecycle_audit()),1)
        self.assertEqual(len(self.notices()),1)
        self.assertEqual(len(list(self.drafts.directory.glob('*.bin'))),3)
        self.transport.fail = True
        with self.assertLogs('bridge',level='ERROR'): self.assertTrue(self.gateway.poll_once())
        again = AttachmentLifecycle(self.store).handle(self.cancel)
        self.assertTrue(again['duplicate']); self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.notices()),1); self.assertEqual(self.notices()[0]['state'],'DELIVERY_UNKNOWN')
        self.assertEqual(len(self.transport.items),1)
        self.drafts.sweep(); self.assertEqual(list(self.drafts.directory.glob('*.bin')),[])
        self.assert_terminal('CANCELLED')

    def test_another_cancel_message_is_idempotent_for_task_notice_audit_and_quota(self):
        self.lifecycle.handle(self.cancel)
        result = self.lifecycle.handle(replace(self.cancel,message_id='another-cancel'))
        self.assertFalse(result['duplicate']); self.assertTrue(result['ok'])
        self.assertEqual(len(self.notices()),1); self.assertEqual(len(self.lifecycle_audit()),1)
        self.assert_terminal('CANCELLED')

    def test_expired_text_and_upload_authorization_still_allow_cleanup_without_renewal(self):
        with patch('time.time',return_value=self.policy['expires_at']+1): self.lifecycle.handle(self.cancel)
        self.assert_terminal('CANCELLED')

    def test_running_task_cannot_be_reported_as_cancelled_and_keeps_transfer_state(self):
        self.claim_attachment(); before = self.image()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_TASK_NOT_CANCELLABLE'): self.lifecycle.handle(self.cancel)
        self.assertEqual(self.image(),before); self.assert_preserved('RUNNING')

    def test_wrong_owner_formatted_message_reply_and_changed_source_are_rejected(self):
        before = self.image()
        for msg in (replace(self.cancel,scope=Scope('app','tenant','alice','other-chat')),
                    replace(self.cancel,source_kind='post'),replace(self.cancel,reply_to='unrelated'),
                    replace(self.cancel,text=self.cancel.text+' extra')):
            with self.assertRaises(BridgeError): self.lifecycle.handle(msg)
            self.assertEqual(self.image(),before)
        self.lifecycle.handle(self.cancel)
        with self.store.transaction() as c:
            row = c.execute('SELECT receipt FROM inbound WHERE message_id=?',(self.cancel.message_id,)).fetchone()
            receipt = json.loads(row[0]); receipt['request_sha256']='0'*64
            c.execute('UPDATE inbound SET receipt=? WHERE message_id=?',(json.dumps(receipt),self.cancel.message_id))
        before = self.image()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_CANCEL_RECEIPT_CHANGED'): self.lifecycle.handle(self.cancel)
        self.assertEqual(self.image(),before)

    def test_sql_failure_at_every_cancel_write_rolls_back_state_audit_receipt_and_source(self):
        targets = [(sqlite3.SQLITE_UPDATE,table) for table in ('tasks','attachment_upload_jobs','attachment_upload_grants',
                   'attachment_drafts','attachment_files')]+[(sqlite3.SQLITE_INSERT,table) for table in ('review_audit','outbox','inbound')]
        original = self.store.transaction
        for action, table in targets:
            before = self.image()
            @contextmanager
            def denied():
                with original() as c:
                    c.set_authorizer(lambda a,b,_c,_d,_e:sqlite3.SQLITE_DENY if (a,b)==(action,table) else sqlite3.SQLITE_OK)
                    try: yield c
                    finally: c.set_authorizer(None)
            with self.subTest(table=table), patch.object(self.store,'transaction',denied):
                with self.assertRaises(sqlite3.DatabaseError): self.lifecycle.handle(self.cancel)
            self.assertEqual(self.image(),before); self.assertEqual(len(list(self.drafts.directory.glob('*.bin'))),3)
        self.assert_preserved('QUEUED')

    def test_missing_terminal_notice_is_not_recreated_or_resent(self):
        self.lifecycle.handle(self.cancel)
        with self.store.transaction() as c: c.execute('DELETE FROM outbox WHERE id=?',(self.notices()[0]['id'],))
        before = self.image()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_LIFECYCLE_RECEIPT_CHANGED'): self.lifecycle.handle(self.cancel)
        self.assertEqual(self.image(),before)

    def test_conflicting_notice_causes_full_rollback_instead_of_overwrite_or_partial_cancel(self):
        key = 'attachment-lifecycle:'+self.task_id+':CANCELLED'
        with self.store.transaction() as c:
            self.store.emit(c,key,self.scope.key(),'other-chat','synthetic conflicting receipt')
        before = self.image()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_LIFECYCLE_RECEIPT_CHANGED'): self.lifecycle.handle(self.cancel)
        self.assertEqual(self.image(),before); self.assert_preserved('QUEUED')

    def test_cache_delete_failure_keeps_committed_cancel_then_sweep_can_retry(self):
        self.lifecycle.handle(self.cancel)
        with patch.object(Path,'unlink',side_effect=PermissionError('synthetic file lock')): self.drafts.sweep()
        self.assertEqual(len(list(self.drafts.directory.glob('*.bin'))),3); self.assert_terminal('CANCELLED')
        self.drafts.sweep(); self.assertEqual(list(self.drafts.directory.glob('*.bin')),[])

    def test_claim_and_cancel_race_has_one_winner_without_partial_state(self):
        barrier = threading.Barrier(2)
        def attempt(action):
            barrier.wait(timeout=5)
            try: action(); return 'ok'
            except BridgeError as exc: return exc.code
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(attempt,action) for action in (self.claim_attachment,lambda:self.lifecycle.handle(self.cancel))]
            results = [future.result(timeout=10) for future in futures]
        self.assertEqual(results.count('ok'),1)
        if results[1]=='ok': self.assert_terminal('CANCELLED')
        else:
            self.assertEqual(results[1],'ATTACHMENT_TASK_NOT_CANCELLABLE')
            self.assert_preserved('RUNNING'); self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'],'BOUND')


class AttachmentReviewTests(LifecycleFixture):
    def pause(self):
        claim = self.claim_attachment(); self.repo.hold(claim)

    def test_review_requires_confirmation_and_both_correct_idle_process_locks(self):
        self.pause(); before = self.image()
        with self.assertRaisesRegex(BridgeError,'CONFIRMATION_REQUIRED'): self.lifecycle.close_review(self.task_id)
        with self.assertRaisesRegex(BridgeError,'LOCKS_REQUIRED'): self.lifecycle.close_review(self.task_id,confirmed=True)
        with ProcessLock(self.root/'other/gateway.lock') as gateway, ProcessLock(self.root/'other/browser-executor.lock') as executor:
            with self.assertRaisesRegex(BridgeError,'LOCKS_REQUIRED'):
                self.lifecycle.close_review(self.task_id,confirmed=True,gateway_lock=gateway,executor_lock=executor)
        self.assertEqual(self.image(),before)

    def test_close_review_preserves_last_execution_evidence_and_is_idempotent(self):
        self.pause(); execution = self.rows('poe_execution')
        with self.locked() as locks:
            first = self.lifecycle.close_review(self.task_id,confirmed=True,**locks)
            second = self.lifecycle.close_review(self.task_id,confirmed=True,**locks)
        self.assertTrue(first['changed']); self.assertFalse(second['changed'])
        self.assert_terminal('CLOSED_UNCONFIRMED'); self.assertEqual(self.rows('poe_execution'),execution)
        self.assertEqual(len(self.notices()),2); self.assertEqual(len(self.lifecycle_audit()),1)
        self.assertEqual({row['content'] for row in self.notices()},
                         {self.lifecycle._message('NEEDS_REVIEW'), self.lifecycle._message('CLOSED_UNCONFIRMED')})
        self.drafts.sweep(); self.assertEqual(list(self.drafts.directory.glob('*.bin')),[])

    def test_queued_state_or_changed_frozen_snapshot_cannot_be_closed(self):
        with self.locked() as locks:
            with self.assertRaisesRegex(BridgeError,'STATE_CONFLICT'):
                self.lifecycle.close_review(self.task_id,confirmed=True,**locks)
        self.pause()
        with self.store.transaction() as c: c.execute("UPDATE tasks SET snapshot='{}' WHERE id=?",(self.task_id,))
        before = self.image()
        with self.locked() as locks, self.assertRaisesRegex(BridgeError,'TASK_INVALID'):
            self.lifecycle.close_review(self.task_id,confirmed=True,**locks)
        self.assertEqual(self.image(),before)


class AttachmentRecoveryTests(LifecycleFixture):
    def test_recovery_does_not_cancel_queued_work_or_create_new_receipts(self):
        before = self.image()
        with self.locked() as locks: result = self.lifecycle.recover(**locks)
        self.assertEqual(result['recovered'],0); self.assertEqual(self.image(),before)

    def test_expired_revoked_and_malformed_binding_still_hold_with_unchanged_budget(self):
        self.claim_attachment()
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_upload_grants SET revoked=1')
            c.execute("UPDATE attachment_upload_jobs SET binding='malformed'")
        with self.locked() as locks, patch('time.time',return_value=self.policy['expires_at']+1):
            first = self.lifecycle.recover(**locks); second = self.lifecycle.recover(**locks)
        self.assertEqual(first['recovered'],1); self.assertEqual(second['recovered'],0)
        self.assert_terminal('NEEDS_REVIEW'); self.assertEqual(len(self.notices()),1)
        self.assertEqual(len(self.lifecycle_audit()),1)

    def test_recovery_notice_write_failure_rolls_back_every_state_change(self):
        self.claim_attachment(); before = self.image(); original = self.store.transaction
        @contextmanager
        def denied():
            with original() as c:
                c.set_authorizer(lambda a,b,_c,_d,_e:sqlite3.SQLITE_DENY if (a,b)==(sqlite3.SQLITE_INSERT,'outbox') else sqlite3.SQLITE_OK)
                try: yield c
                finally: c.set_authorizer(None)
        with self.locked() as locks, patch.object(self.store,'transaction',denied):
            with self.assertRaises(sqlite3.DatabaseError): self.lifecycle.recover(**locks)
        self.assertEqual(self.image(),before)

    @unittest.skipUnless(os.name=='nt','Windows Native process required')
    def test_real_killed_host_recovers_once_under_both_locks_and_queues_original_route(self):
        from test_attachment_schema7 import Schema7ProcessTests
        proc = Schema7ProcessTests.child(self)
        write_message(proc.stdin,hello()); connection = bound(Schema7ProcessTests.read(self,proc))
        write_message(proc.stdin,message('start',2,**connection,**self.job))
        self.assertTrue(Schema7ProcessTests.read(self,proc)['ok'])
        proc.kill(); proc.wait(timeout=8)
        self.assert_preserved('RUNNING')
        with self.locked() as locks:
            first = self.lifecycle.recover(**locks); second = self.lifecycle.recover(**locks)
        self.assertEqual(first['recovered'],1); self.assertEqual(second['recovered'],0)
        self.assert_terminal('NEEDS_REVIEW'); self.assertEqual(len(self.notices()),1)
        self.assertEqual(self.notices()[0]['chat_id'],self.scope.chat_id)


class TypedTextCancellationTests(TypedTextFixture):
    def test_typed_text_cancel_still_preserves_text_quota_and_existing_attachment_guards(self):
        self.call('hello'); self.service.store = self.host.store
        task_id = self.send('text to cancel')['task_id']
        result = self.send('/cancel '+task_id)
        self.assertTrue(result['ok']); self.assertEqual(self.store.task(task_id)['state'],'CANCELLED')
        self.assertEqual(self.used(),2)
