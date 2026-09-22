from contextlib import closing,contextmanager
import hashlib
import json
import time
from unittest.mock import patch

from bridge.attachment_acceptance_policy import initialize_policy
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from test_attachment_migration import MigrationFixture


class PolicyInitializationTests(MigrationFixture):
    def setUp(self):
        super().setUp();self.migrate()
        self.store=AttachmentStore7(self.store.path)
        self.old_grant=self.policy['grant_id']
        self.new_policy={**self.policy,'grant_id':'a'*32,'max_messages':2,'created_at':time.time(),'expires_at':time.time()+3600}
        self.path.write_text(json.dumps(self.new_policy),encoding='utf-8')
        self.policy_bytes=self.path.read_bytes()
    def grants(self):
        with closing(self.store.connect()) as c:return [dict(r) for r in c.execute('SELECT * FROM poe_text_grants')]
    def initialize(self):return initialize_policy(self.root,confirmed=True)
    def test_new_policy_adds_one_grant_without_changing_old_rows_or_policy_file(self):
        before=self.snapshot();result=self.initialize();self.assertTrue(result['changed'])
        after=self.snapshot()
        for table,rows in before.items():
            self.assertTrue(all(row in after[table] for row in rows),table)
        self.assertEqual(len(self.grants()),2);self.assertEqual(self.path.read_bytes(),self.policy_bytes)
        self.assertEqual(next(r['used'] for r in self.grants() if r['id']==self.old_grant),1)
        self.assertEqual(next(r['used'] for r in self.grants() if r['id']=='a'*32),0)
    def test_repeated_initialization_does_not_reset_existing_used_count_or_audit(self):
        self.initialize()
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=1 WHERE id=?',('a'*32,))
        before=self.snapshot();result=self.initialize()
        self.assertFalse(result['changed']);self.assertEqual(result['used_messages'],1);self.assertEqual(self.snapshot(),before)
    def test_confirmation_is_required_before_database_access(self):
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_POLICY_INITIALIZATION_CONFIRMATION_REQUIRED'):
            initialize_policy(self.root)
        self.assertEqual(len(self.grants()),1)
    def test_either_held_lock_prevents_initialization(self):
        for name in ('gateway.lock','browser-executor.lock'):
            with self.subTest(name=name),ProcessLock(self.root/'.local'/name):
                with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):self.initialize()
        self.assertEqual(len(self.grants()),1)
    def test_expired_policy_is_never_renewed_by_initialization(self):
        self.new_policy['expires_at']=time.time()-1
        self.path.write_text(json.dumps(self.new_policy),encoding='utf-8');before=self.path.read_bytes()
        with self.assertRaisesRegex(BridgeError,'POE_TEXT_POLICY_INVALID_OR_EXPIRED'):self.initialize()
        self.assertEqual(len(self.grants()),1);self.assertEqual(self.path.read_bytes(),before)
    def test_pending_work_prevents_initialization(self):
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='PENDING'")
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_POLICY_INITIALIZATION_PENDING_WORK'):self.initialize()
        self.assertEqual(len(self.grants()),1)
    def test_audit_insert_failure_rolls_back_new_grant(self):
        original=AttachmentStore7.transaction
        @contextmanager
        def failing(store):
            with original(store) as c:
                c.execute("CREATE TEMP TRIGGER block_initialization BEFORE INSERT ON review_audit "
                    "WHEN NEW.object_type='attachment_policy_initialized' BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with patch.object(AttachmentStore7,'transaction',failing):
            with self.assertRaises(Exception):self.initialize()
        self.assertEqual(len(self.grants()),1);self.assertEqual(self.path.read_bytes(),self.policy_bytes)
    def test_changed_existing_grant_is_rejected_and_not_repaired(self):
        self.initialize()
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET policy_hash=? WHERE id=?',('0'*64,'a'*32))
        before=self.snapshot()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED'):self.initialize()
        self.assertEqual(self.snapshot(),before)

