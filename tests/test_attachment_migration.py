from contextlib import closing, contextmanager
import hashlib
from pathlib import Path
import queue
import sqlite3
import subprocess
import sys
import threading
import unittest

from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_migration import (DDL_SHA256, LEGACY_TABLES, MARKER, SCHEMA_7_SQL,
                                        SOURCE_CATALOG, TARGET_CATALOG, catalog_digest,
                                        migrate_schema7, plan_schema7)
from bridge.domain import BridgeError, Incoming
from bridge.feishu_files import FileReference
from bridge.lock import ProcessLock
from bridge.poe_text import OwnerTextService
from bridge.store import Store
from test_attachment_drafts import MemorySource
from test_owner_text import TextFixture

ROOT = Path(__file__).resolve().parents[1]


class MigrationFixture(TextFixture):
    def setUp(self):
        super().setUp()
        self.claim('synthetic migration question'); self.finish('synthetic migration answer'); self.host.close()
        source = MemorySource(); source.files['migration-file'] = (b'synthetic migration file\n', 25)
        drafts = AttachmentDrafts(self.store, self.policy, source)
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy,
                                       parameters_enabled=True, attachment_drafts=drafts)
        self.assertTrue(self.send('/files new', mid='migration-batch')['ok'])
        self.assertTrue(self.service.handle(Incoming(self.scope, 'migration-file', '', 'file',
            file_reference=FileReference('migration-file', 'sample.txt'), reply_to='migration-batch'))['ok'])
        self.assertTrue(drafts.poll_once()); self.assertTrue(self.send('/files clear')['ok'])
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='SENT'")
        self.original = self.snapshot()
        self.config_hashes = {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.access, self.path)}

    def snapshot(self):
        with closing(self.store.connect()) as c:
            return {table: [tuple(r) for r in c.execute('SELECT rowid,* FROM '+table+
                (" WHERE key NOT IN ('schema_version','attachment_schema_7')" if table == 'meta' else '')+' ORDER BY rowid')]
                for table in LEGACY_TABLES}

    def version(self):
        with closing(self.store.connect()) as c:
            return c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]

    @contextmanager
    def locked(self):
        with ProcessLock(self.root / '.local/gateway.lock') as gateway, \
             ProcessLock(self.root / '.local/browser-executor.lock') as executor:
            yield {'gateway_lock': gateway, 'executor_lock': executor}

    def migrate(self):
        with self.locked() as locks, self.store.transaction() as c:
            return migrate_schema7(c, **locks)

    def preserved(self):
        self.assertEqual(self.snapshot(), self.original)
        for p in (self.access, self.path): self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(), self.config_hashes[p.name])


class AttachmentMigrationTests(MigrationFixture):
    def test_readonly_plan_has_no_schema_or_data_writes_and_no_private_payload(self):
        with closing(sqlite3.connect(Path(self.store.path).as_uri()+'?mode=ro', uri=True)) as c:
            c.execute('PRAGMA foreign_keys=ON')
            result = plan_schema7(c); self.assertEqual(c.total_changes, 0)
            self.assertEqual(result, {'from_version':6,'to_version':7,'action':'MIGRATE','ready':True,
                'pending':{'tasks':0,'outbox':0,'drafts':0},'advisory_only':True,'poe_upload_enabled':False})
        self.assertEqual(self.version(),'6'); self.preserved()

    def test_migration_preserves_all_legacy_rows_and_configs_and_installs_exact_schema(self):
        result = self.migrate(); self.assertTrue(result['changed']); self.assertFalse(result['committed'])
        self.assertEqual(self.version(),'7'); self.preserved(); self.assertEqual(self.used(),1)
        with closing(self.store.connect()) as c:
            self.assertEqual(catalog_digest(c),TARGET_CATALOG)
            self.assertEqual(c.execute('SELECT value FROM meta WHERE key=?',(MARKER,)).fetchone()[0],DDL_SHA256)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM attachment_upload_grants').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM attachment_upload_jobs').fetchone()[0],0)

    def test_second_migration_does_not_write_rows_counters_or_version(self):
        self.migrate()
        with self.locked() as locks, self.store.transaction() as c:
            before = c.total_changes; result = migrate_schema7(c,**locks)
            self.assertFalse(result['changed']); self.assertEqual(c.total_changes,before)
        self.preserved(); self.assertEqual(self.used(),1)

    def test_caller_rollback_restores_both_tables_marker_version_and_legacy_rows(self):
        with self.assertRaisesRegex(RuntimeError,'synthetic rollback'):
            with self.locked() as locks, self.store.transaction() as c:
                migrate_schema7(c,**locks); self.assertTrue(c.in_transaction)
                self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],'7')
                self.assertEqual(self.version(),'6')
                raise RuntimeError('synthetic rollback')
        self.assertEqual(self.version(),'6'); self.preserved()
        with closing(self.store.connect()) as c: self.assertEqual(catalog_digest(c),SOURCE_CATALOG)

    def test_sql_denial_at_each_ddl_or_marker_stage_rolls_back_even_when_caught_by_caller(self):
        targets = [(sqlite3.SQLITE_CREATE_TABLE,'attachment_upload_grants'),
                   (sqlite3.SQLITE_CREATE_TABLE,'attachment_upload_jobs'),
                   (sqlite3.SQLITE_INSERT,'meta'),(sqlite3.SQLITE_UPDATE,'meta')]
        for action,table in targets:
            with self.subTest(action=action,table=table), self.locked() as locks, self.store.transaction() as c:
                c.set_authorizer(lambda a,b,_c,_d,_e: sqlite3.SQLITE_DENY if (a,b)==(action,table) else sqlite3.SQLITE_OK)
                with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_FAILED'): migrate_schema7(c,**locks)
                c.set_authorizer(None)
                self.assertTrue(c.in_transaction)
                self.assertEqual(catalog_digest(c),SOURCE_CATALOG)
            self.assertEqual(self.version(),'6'); self.preserved()

    def test_two_held_project_locks_and_active_correct_transaction_are_required(self):
        gateway = ProcessLock(self.root/'.local/gateway.lock'); executor = ProcessLock(self.root/'.local/browser-executor.lock')
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_LOCKS_REQUIRED'):
                migrate_schema7(c,gateway_lock=gateway,executor_lock=executor)
        with gateway, self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_LOCKS_REQUIRED'):
                migrate_schema7(c,gateway_lock=gateway,executor_lock=executor)
        with self.locked() as locks, closing(self.store.connect()) as c:
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_TRANSACTION_REQUIRED'): migrate_schema7(c,**locks)
        self.preserved(); self.assertEqual(self.version(),'6')

    def test_locks_from_another_root_cannot_authorize_this_database(self):
        with ProcessLock(self.root/'other/gateway.lock') as gateway, \
             ProcessLock(self.root/'other/browser-executor.lock') as executor, self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_LOCKS_REQUIRED'):
                migrate_schema7(c,gateway_lock=gateway,executor_lock=executor)
        self.preserved()

    def test_unknown_versions_and_unmarked_existing_preview_tables_are_not_adopted(self):
        for version in ('1','5','8','999'):
            with self.store.transaction() as c: c.execute("UPDATE meta SET value=? WHERE key='schema_version'",(version,))
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_SCHEMA_UNSUPPORTED'): self.migrate()
            self.assertEqual(self.version(),version); self.preserved()
        with self.store.transaction() as c:
            c.execute("UPDATE meta SET value='6' WHERE key='schema_version'")
            for statement in SCHEMA_7_SQL.strip().split(';'):
                if statement.strip(): c.execute(statement)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_SCHEMA_CHANGED'): self.migrate()
        self.assertEqual(self.version(),'6'); self.preserved()

    def test_unexpected_objects_including_sqlite_similar_names_are_detected(self):
        with self.store.transaction() as c: c.execute('CREATE TABLE sqliteXunexpected(value TEXT)')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_SCHEMA_CHANGED'): self.migrate()
        self.assertEqual(self.version(),'6'); self.preserved()

    def test_empty_temp_schema_is_allowed_but_shadow_tables_and_attached_databases_are_rejected(self):
        with closing(self.store.connect()) as c:
            c.execute('CREATE TEMP TABLE synthetic_temp(value TEXT)')
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_DATABASE_REQUIRED'): plan_schema7(c)
            c.execute('DROP TABLE synthetic_temp')
            self.assertTrue(plan_schema7(c)['ready'])
            c.execute("ATTACH DATABASE ':memory:' AS synthetic_attached")
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_DATABASE_REQUIRED'): plan_schema7(c)
        self.preserved()

    def test_pending_tasks_receipts_and_even_expired_open_drafts_block_migration(self):
        cases = [('tasks','state','QUEUED'),('tasks','state','RUNNING'),('tasks','state','NEEDS_REVIEW'),
                 ('outbox','state','PENDING'),('outbox','state','SENDING'),('outbox','state','DELIVERY_UNKNOWN'),
                 ('attachment_drafts','state','OPEN'),('attachment_drafts','state','BLOCKED'),('attachment_drafts','state','SEALED')]
        for table,column,value in cases:
            with self.subTest(table=table,state=value), self.store.transaction() as c:
                previous = [tuple(r) for r in c.execute('SELECT rowid,'+column+' FROM '+table)]
                c.execute('UPDATE '+table+' SET '+column+'=?',(value,))
            try:
                with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PENDING_WORK'): self.migrate()
                self.assertEqual(self.version(),'6')
            finally:
                with self.store.transaction() as c:
                    c.executemany('UPDATE '+table+' SET '+column+'=? WHERE rowid=?',[(v,k) for k,v in previous])
        self.preserved()

    def test_foreign_key_corruption_is_rejected_without_rewriting_old_rows(self):
        with closing(self.store.connect()) as c:
            c.execute('PRAGMA foreign_keys=OFF')
            c.execute("UPDATE attachment_files SET draft_id='missing-parent'")
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_INTEGRITY_FAILED'): self.migrate()
        self.assertEqual(self.version(),'6')

    def test_existing_store_rejects_schema7_without_downgrading_or_changing_rows(self):
        self.migrate()
        with self.assertRaisesRegex(BridgeError,'SCHEMA_VERSION_MISMATCH'): Store(self.store.path)
        self.assertEqual(self.version(),'7'); self.preserved()

    def test_changed_schema7_marker_or_schema_is_rejected_on_repeat(self):
        self.migrate()
        with self.store.transaction() as c: c.execute('UPDATE meta SET value=? WHERE key=?',('0'*64,MARKER))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_SCHEMA_CHANGED'): self.migrate()
        self.assertEqual(self.version(),'7'); self.preserved()


class MigrationProcessTests(MigrationFixture):
    def child(self):
        (self.root/'.local/attachment-migration-test.marker').write_bytes(b'SYNTHETIC_MIGRATION_TEST_ROOT\n')
        proc = subprocess.Popen([sys.executable,'-X','utf8','-W','error::ResourceWarning',
            str(ROOT/'tests/attachment_migration_process.py'),str(self.root)],cwd=ROOT,
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=5)
            for stream in (proc.stdin,proc.stdout,proc.stderr): stream.close()
        self.addCleanup(cleanup)
        box=queue.Queue()
        thread=threading.Thread(target=lambda:box.put(proc.stdout.readline()),daemon=True);thread.start()
        self.assertEqual(box.get(timeout=5),b'PREPARED\r\n' if sys.platform=='win32' else b'PREPARED\n')
        thread.join(timeout=1);self.assertFalse(thread.is_alive())
        return proc

    def test_real_process_killed_before_commit_rolls_back_and_releases_both_locks(self):
        proc=self.child();self.assertEqual(self.version(),'6')
        proc.kill();proc.wait(timeout=5)
        self.assertEqual(proc.stderr.read(),b'');self.assertEqual(self.version(),'6');self.preserved()
        self.assertTrue(self.migrate()['changed']);self.assertEqual(self.version(),'7')

    def test_real_process_commit_persists_all_or_nothing_and_new_connection_rechecks_schema(self):
        proc=self.child();proc.stdin.write(b'c');proc.stdin.flush();proc.stdin.close()
        proc.wait(timeout=5);self.assertEqual(proc.returncode,0);self.assertEqual(proc.stderr.read(),b'')
        self.assertEqual(self.version(),'7');self.preserved()
        with self.locked() as locks,self.store.transaction() as c:
            self.assertFalse(migrate_schema7(c,**locks)['changed'])


if __name__ == '__main__': unittest.main()
