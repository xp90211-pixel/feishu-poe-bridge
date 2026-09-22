from contextlib import closing, redirect_stdout
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from unittest.mock import patch

from bridge import attachment_migration_command as command
from bridge.attachment_migration import SOURCE_CATALOG, TARGET_CATALOG, _legacy_digest, catalog_digest
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from test_attachment_migration import MigrationFixture


class MigrationCommandTests(MigrationFixture):
    def plan(self):return command.migration_plan(self.root)
    def apply(self,plan=None):return command.apply_migration(self.root,(plan or self.plan())['plan_id'],confirmed=True)
    def records(self):
        folder=self.root/'.local/migration-backups'
        return [json.loads(path.read_text(encoding='utf-8')) for path in folder.glob('*.json')]
    def backups(self):return list((self.root/'.local/migration-backups').glob('*.sqlite3'))

    def test_plan_is_readonly_does_not_create_backup_or_expose_rows(self):
        before=self.snapshot();result=self.plan()
        self.assertTrue(result['ready']);self.assertEqual(result['from_version'],6)
        self.assertRegex(result['plan_id'],r'^[0-9a-f]{64}$')
        self.assertNotIn('synthetic migration',json.dumps(result));self.assertNotIn('alice',json.dumps(result))
        self.assertEqual(self.snapshot(),before);self.assertEqual(self.backups(),[]);self.preserved()

    def test_only_runtime_heartbeat_can_change_without_invalidating_the_plan(self):
        original=self.plan()
        self.store.set_health({'heartbeat':123,'gateway':'stopped'})
        self.assertEqual(self.plan()['plan_id'],original['plan_id'])
        # Full proof used by backup/migration still includes the changed health.
        before=self.snapshot();result=self.apply(original)
        self.assertTrue(result['changed']);self.assertEqual(before,self.snapshot())

    def test_changed_answer_invalidates_the_plan_before_any_backup_or_ddl(self):
        before=self.plan()
        with self.store.transaction() as c:c.execute("UPDATE tasks SET result='synthetic changed answer'")
        rows=self.snapshot()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PLAN_CHANGED'):self.apply(before)
        self.assertEqual(self.version(),'6');self.assertEqual(rows,self.snapshot());self.assertEqual(self.backups(),[])

    def test_changed_quota_invalidates_plan_and_is_not_reset(self):
        before=self.plan()
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=used+1')
        used=self.used()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PLAN_CHANGED'):self.apply(before)
        self.assertEqual(self.used(),used);self.assertEqual(self.version(),'6');self.assertEqual(self.backups(),[])

    def test_unconfirmed_apply_does_not_even_open_the_database(self):
        with patch.object(command,'_database',side_effect=AssertionError('must not inspect')):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_CONFIRMATION_REQUIRED'):
                command.apply_migration(self.root,'0'*64)
        self.preserved()

    def test_pending_work_is_reported_then_rejected_without_backup(self):
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='PENDING'")
        plan=self.plan();self.assertFalse(plan['ready']);self.assertGreater(plan['pending']['outbox'],0)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PENDING_WORK'):self.apply(plan)
        self.assertEqual(self.version(),'6');self.assertEqual(self.backups(),[])

    def test_either_active_project_lock_blocks_apply(self):
        plan=self.plan()
        for name in ('gateway.lock','browser-executor.lock'):
            with self.subTest(name=name),ProcessLock(self.root/'.local'/name):
                with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):self.apply(plan)
            self.assertEqual(self.version(),'6');self.assertEqual(self.backups(),[]);self.preserved()

    def test_success_creates_a_verified_schema6_backup_and_preserves_every_legacy_row(self):
        result=self.apply();self.assertTrue(result['changed']);self.assertEqual(self.version(),'7');self.preserved()
        self.assertFalse(result['service_started']);self.assertFalse(result['authorization_renewed'])
        backup=self.root/result['backup'];record=json.loads((self.root/result['receipt']).read_text(encoding='utf-8'))
        self.assertEqual(record['phase'],'COMMITTED')
        self.assertEqual(hashlib.sha256(backup.read_bytes()).hexdigest(),record['backup_sha256'])
        with closing(sqlite3.connect(backup.as_uri()+'?mode=ro',uri=True)) as c:
            self.assertEqual(catalog_digest(c),SOURCE_CATALOG);self.assertEqual(_legacy_digest(c),record['legacy_sha256'])
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0],'6')
            self.assertEqual(c.execute('PRAGMA quick_check').fetchall(),[('ok',)])
        with closing(self.store.connect()) as c:self.assertEqual(catalog_digest(c),TARGET_CATALOG)
        self.assertEqual(self.used(),1);self.assertEqual(len(self.backups()),1)

    def test_backup_failure_prevents_migration(self):
        with patch.object(command,'_backup',side_effect=OSError('synthetic backup failure')):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_COMMAND_FAILED'):self.apply()
        self.assertEqual(self.version(),'6');self.preserved()

    def test_prepared_migration_failure_rolls_back_but_retains_verified_backup(self):
        migrate=command.migrate_schema7
        def fail(c,**kwargs):
            migrate(c,**kwargs)
            raise OSError('synthetic after DDL failure')
        with patch.object(command,'migrate_schema7',side_effect=fail):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_COMMAND_FAILED'):self.apply()
        self.assertEqual(self.version(),'6');self.preserved()
        self.assertEqual(len(self.backups()),1);self.assertEqual(self.records()[0]['phase'],'BACKUP_VERIFIED')

    def test_lost_commit_ack_never_reapplies_or_restores_a_committed_migration(self):
        before=self.plan();commit=command._commit
        def lost(c):commit(c);raise OSError('synthetic acknowledgement loss')
        with patch.object(command,'_commit',side_effect=lost):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_RESULT_REVIEW_REQUIRED'):self.apply(before)
        self.assertEqual(self.version(),'7');self.preserved();self.assertEqual(len(self.backups()),1)
        self.assertEqual(self.records()[0]['phase'],'BACKUP_VERIFIED')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PLAN_CHANGED'):self.apply(before)
        self.assertEqual(len(self.backups()),1);self.assertEqual(self.plan()['action'],'ALREADY_APPLIED')

    def test_final_receipt_failure_keeps_schema7_and_the_prepared_record_for_review(self):
        write=command._write_json
        def fail(path,value,**kwargs):
            if kwargs.get('replace'):raise OSError('synthetic receipt loss')
            return write(path,value,**kwargs)
        with patch.object(command,'_write_json',side_effect=fail):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_RESULT_REVIEW_REQUIRED'):self.apply()
        self.assertEqual(self.version(),'7');self.preserved();self.assertEqual(self.records()[0]['phase'],'BACKUP_VERIFIED')

    def test_a_fresh_already_applied_plan_creates_no_extra_backup_or_row(self):
        self.apply();before=self.snapshot();result=self.apply()
        self.assertFalse(result['changed']);self.assertEqual(result['code'],'ATTACHMENT_MIGRATION_ALREADY_APPLIED')
        self.assertEqual(self.snapshot(),before);self.assertEqual(len(self.backups()),1)

    def test_plan_cannot_be_applied_to_a_different_database_even_with_identical_rows(self):
        before=self.plan();other=self.root/'other';(other/'.local').mkdir(parents=True)
        path=other/'.local/state.sqlite3'
        with closing(self.store.connect()) as source,closing(sqlite3.connect(path)) as dest:source.backup(dest)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_PLAN_CHANGED'):
            command.apply_migration(other,before['plan_id'],confirmed=True)
        self.preserved();self.assertEqual(self.version(),'6')
        self.assertFalse((other/'.local/migration-backups').exists())

    def test_cli_plan_uses_readonly_path_without_the_default_store_constructor(self):
        import bridge.__main__ as cli
        output=io.StringIO()
        with patch.object(cli,'ROOT',self.root),patch('sys.argv',['bridge','attachment-migration','plan']),\
                patch.object(cli.Store,'__init__',side_effect=AssertionError('no Store construction')),redirect_stdout(output):
            cli.main()
        self.assertEqual(json.loads(output.getvalue())['format'],command.FORMAT);self.preserved()

    def test_changed_backup_before_commit_rolls_back_prepared_ddl(self):
        migrate=command.migrate_schema7
        def change_backup(c,**kwargs):
            result=migrate(c,**kwargs)
            self.backups()[0].write_bytes(b'synthetic damaged backup')
            return result
        with patch.object(command,'migrate_schema7',side_effect=change_backup):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_MIGRATION_BACKUP_CHANGED'):self.apply()
        self.assertEqual(self.version(),'6');self.preserved()

    def test_actual_windows_cli_plan_refusal_and_apply_keep_original_database_and_backup(self):
        source=Path(__file__).resolve().parents[1]
        shutil.copytree(source/'bridge',self.root/'bridge',ignore=shutil.ignore_patterns('__pycache__'))
        env={k:v for k,v in os.environ.items() if k!='PYTHONPATH'}
        def run(*args):
            return subprocess.run([sys.executable,'-X','utf8','-m','bridge','attachment-migration',*args],
                cwd=self.root,env=env,capture_output=True,text=True,encoding='utf-8',timeout=15,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        planned=run('plan');self.assertEqual(planned.returncode,0,planned.stderr)
        plan=json.loads(planned.stdout)
        refused=run('apply','--plan-id',plan['plan_id'])
        self.assertEqual(refused.returncode,2);self.assertEqual(refused.stdout,'')
        self.assertEqual(refused.stderr.strip(),'ATTACHMENT_MIGRATION_CONFIRMATION_REQUIRED')
        self.assertEqual(self.version(),'6');self.assertEqual(self.backups(),[])
        applied=run('apply','--plan-id',plan['plan_id'],'--confirm-schema7-migration')
        self.assertEqual(applied.returncode,0,applied.stderr)
        self.assertEqual(json.loads(applied.stdout)['code'],'ATTACHMENT_MIGRATION_COMMITTED')
        self.assertEqual(self.version(),'7');self.preserved();self.assertEqual(len(self.backups()),1)
