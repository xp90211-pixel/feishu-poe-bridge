"""Doctor observes Native control without claiming a browser or changing it."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import tempfile
import time
import unittest
from unittest.mock import patch

from bridge.extension_dev import DevStore
from bridge.operations import doctor


class ExtensionDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve()
        self.now=time.time()
        self.instance='11111111-1111-4111-8111-111111111111'
        self.boot='22222222-2222-4222-8222-222222222222'
        self.origin='a'*32
        self.value=dict(manifest_version='0.6.31',background_version='0.6.31',control_version=3,
                        poe_permission=True,business_busy=False,owner_state='stopped',owner_code='PRIVATE_MARKER')
        (self.root/'extension').mkdir()
        (self.root/'extension/manifest.json').write_text(json.dumps({'version':'0.6.31'}),encoding='utf-8')
        self.store=DevStore(self.root,clock=lambda:self.now)

    def register(self, **changes):
        self.store.poll(self.instance,self.boot,self.origin,{**self.value,**changes})

    def observe(self):
        with patch('bridge.extension_diagnostics.time.time',return_value=self.now):
            return doctor(self.root,{})['extension_control']

    def snapshot(self):
        with closing(sqlite3.connect(self.store.path)) as c:
            return list(c.iterdump())

    def test_doctor_missing_control_does_not_initialize_database_or_claim_connection(self):
        report=doctor(self.root,{})
        self.assertIn('extension_control',report)
        self.assertEqual(report['extension_control']['code'],'EXTENSION_CONTROL_NOT_CONFIGURED')
        self.assertFalse((self.root/'.local').exists())
        self.assertIsNone(report['live_poe_verified'])
        self.assertEqual(report['observation']['primary_code'],'STATE_NOT_CREATED')

    def test_fresh_native_snapshot_is_separate_from_gateway_and_has_no_identity_content(self):
        self.register()
        report=doctor(self.root,{})
        self.assertIn('extension_control',report)
        value=report['extension_control']
        self.assertEqual(value['code'],'EXTENSION_CONTROL_OBSERVED')
        self.assertEqual(value['source_version'],'0.6.31')
        self.assertEqual(value['heartbeat_counts']['RECENT'],1)
        self.assertTrue(value['clients'][0]['source_version_matches'])
        self.assertTrue(value['clients'][0]['poe_permission'])
        self.assertFalse(value['original_chrome_identified'])
        self.assertFalse(value['snapshot_is_execution_permission'])
        self.assertEqual(value['end_to_end_verification'],'NOT_CHECKED')
        self.assertEqual(report['observation']['primary_code'],'STATE_NOT_CREATED')
        for secret in (self.instance,self.boot,self.origin,'PRIVATE_MARKER'):
            self.assertNotIn(secret,json.dumps(report))

    def test_observation_preserves_control_rows_files_and_business_absence(self):
        self.register()
        before=self.snapshot()
        files={p.relative_to(self.root).as_posix():(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns)
               for p in self.root.rglob('*') if p.is_file()}
        report=doctor(self.root,{})
        self.assertIn('extension_control',report)
        self.assertEqual(self.snapshot(),before)
        after={p.relative_to(self.root).as_posix():(hashlib.sha256(p.read_bytes()).hexdigest(),p.stat().st_mtime_ns)
               for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(after,files)
        self.assertFalse((self.root/'.local/state.sqlite3').exists())

    def test_missing_project_and_empty_existing_catalog_are_distinct(self):
        missing=self.root/'missing-project'
        self.assertEqual(doctor(missing,{})['extension_control']['code'],'EXTENSION_CONTROL_NOT_CONFIGURED')
        self.assertFalse(missing.exists())
        with self.store.db():pass
        report=self.observe()
        self.assertEqual(report['code'],'EXTENSION_CONTROL_EMPTY')
        self.assertEqual(report['client_count'],0)
        self.assertEqual(report['heartbeat_counts']['RECENT'],0)

    def test_stale_future_and_invalid_timestamps_do_not_become_current(self):
        self.register()
        # Also inspect a damaged catalog that has lost its NOT NULL constraint.
        with self.store.db() as c:
            c.execute('CREATE TABLE changed_clients AS SELECT * FROM clients')
            c.execute('DROP TABLE clients')
            c.execute('ALTER TABLE changed_clients RENAME TO clients')
        for seen,expected in ((self.now-91,'STALE'),(self.now+6,'FUTURE'),
                              (None,'UNKNOWN'),(-1,'UNKNOWN'),('private-stamp','UNKNOWN'),
                              (float('inf'),'UNKNOWN')):
            with self.subTest(seen=seen):
                with self.store.db() as c:c.execute('UPDATE clients SET seen=?',(seen,))
                report=self.observe()
                self.assertEqual(report['heartbeat_counts'][expected],1)
                self.assertEqual(report['heartbeat_counts']['RECENT'],0)
                self.assertNotEqual(report['code'],'EXTENSION_CONTROL_OBSERVED')
                self.assertNotIn('private-stamp',json.dumps(report))
        for seen in (self.now-90,self.now+5):
            with self.store.db() as c:c.execute('UPDATE clients SET seen=?',(seen,))
            self.assertEqual(self.observe()['heartbeat_counts']['RECENT'],1)

    def test_newest_client_is_not_selected_as_original_chrome(self):
        self.register()
        with self.store.db() as c:c.execute('UPDATE clients SET seen=?',(self.now-300,))
        self.store.poll('33333333-3333-4333-8333-333333333333',self.boot,self.origin,
                        {**self.value,'manifest_version':'0.6.30','background_version':'0.6.30'})
        report=self.observe()
        self.assertEqual(report['client_count'],2)
        self.assertEqual(report['heartbeat_counts'],{'RECENT':1,'STALE':1,'FUTURE':0,'UNKNOWN':0})
        self.assertIn('EXTENSION_CONTROL_MULTIPLE_INSTANCES',report['codes'])
        self.assertIn('EXTENSION_LOADED_VERSION_MISMATCH',report['codes'])
        self.assertFalse(report['original_chrome_identified'])

    def test_loaded_versions_permission_and_business_state_remain_separate(self):
        self.register(background_version='0.6.30',poe_permission=False,business_busy=True,owner_state='executing')
        report=self.observe()
        for code in ('EXTENSION_LOADED_VERSION_MISMATCH','EXTENSION_POE_PERMISSION_NOT_OBSERVED','EXTENSION_BUSINESS_ACTIVE'):
            self.assertIn(code,report['codes'])
        self.assertFalse(report['snapshot_is_execution_permission'])
        self.assertEqual(report['clients'][0]['control_version'],3)

    def test_stale_business_and_permission_reports_are_not_treated_as_current(self):
        self.register(background_version='0.6.30',poe_permission=False,business_busy=True,owner_state='executing')
        with self.store.db() as c:c.execute('UPDATE clients SET seen=?',(self.now-300,))
        report=self.observe()
        self.assertEqual(report['code'],'EXTENSION_HEARTBEAT_STALE')
        self.assertNotIn('EXTENSION_BUSINESS_ACTIVE',report['codes'])
        self.assertNotIn('EXTENSION_LOADED_VERSION_MISMATCH',report['codes'])
        self.assertFalse(report['clients'][0]['source_version_matches'])

    def test_missing_or_untrusted_manifest_version_is_unknown(self):
        self.register()
        path=self.root/'extension/manifest.json'
        for value in ('{"version":"0.6.31","version":"private-version"}',
                      json.dumps({'version':'private-version'}),'[]',
                      json.dumps({'version':'0.6.31','padding':'x'*16384})):
            with self.subTest(value=value[:35]):
                path.write_text(value,encoding='utf-8')
                report=self.observe()
                self.assertIsNone(report['source_version'])
                self.assertIsNone(report['clients'][0]['source_version_matches'])
                self.assertIn('EXTENSION_SOURCE_VERSION_UNCONFIRMED',report['codes'])
                self.assertNotIn('private-version',json.dumps(report))
        path.unlink()
        self.assertIsNone(self.observe()['source_version'])

    def test_invalid_report_json_and_fields_never_echo_content_or_claim_ready(self):
        self.register()
        bad=[json.dumps({**self.value,'owner_state':'private-state'}),
             json.dumps({**self.value,'poe_permission':'true'}),
             json.dumps({**self.value,'control_version':True}),
             json.dumps({**self.value,'background_version':'private-version'}),
             json.dumps({**self.value,'padding':'private-'*1000}),
             '{"poe_permission":true,"poe_permission":false}',
             '['*1001+']'*1001,'[]','private-invalid-json']
        for value in bad:
            with self.subTest(value=value[:35]):
                with self.store.db() as c:c.execute('UPDATE clients SET report=?',(value,))
                report=self.observe()
                self.assertEqual(report['code'],'EXTENSION_REPORT_UNCONFIRMED')
                self.assertFalse(report['clients'][0]['report_valid'])
                self.assertIsNone(report['clients'][0]['poe_permission'])
                self.assertNotIn('private-',json.dumps(report))

    def test_invalid_instance_identity_is_not_reused_or_echoed(self):
        self.register()
        with self.store.db() as c:c.execute("UPDATE clients SET boot_id='private-invalid-identity'")
        report=self.observe()
        self.assertEqual(report['code'],'EXTENSION_REPORT_UNCONFIRMED')
        self.assertNotIn('private-',json.dumps(report))

    def test_active_and_expired_sessions_are_counted_without_renewal(self):
        self.register()
        for expires,key in ((self.now+20,'ACTIVE'),(self.now,'EXPIRED'),('private-time','UNKNOWN')):
            with self.subTest(expires=expires):
                with self.store.db() as c:
                    c.execute('INSERT OR REPLACE INTO sessions VALUES(?,?)',(self.instance,expires))
                before=self.snapshot()
                report=self.observe()
                self.assertEqual(report['session_counts'][key],1)
                self.assertEqual(self.snapshot(),before)
                self.assertNotIn('private-time',json.dumps(report))

    def test_expired_unresolved_commands_stay_for_review_and_never_read_payloads(self):
        self.register()
        with self.store.db() as c:
            for index,state in enumerate(('QUEUED','DISPATCHED','RELOAD_REQUESTED','private-state','DONE')):
                c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)',
                          (str(index),self.instance,self.boot,'private-action','private-params',self.now-100,state,'private-result'))
        before=self.snapshot()
        report=self.observe()
        self.assertEqual(report['unresolved_command_counts'],{'QUEUED':1,'DISPATCHED':1,'RELOAD_REQUESTED':1,'UNKNOWN':1})
        self.assertIn('EXTENSION_COMMAND_REVIEW_REQUIRED',report['codes'])
        self.assertEqual(self.snapshot(),before)
        self.assertNotIn('private-',json.dumps(report))

    def test_corrupt_or_incomplete_control_database_is_unknown_not_zero(self):
        self.store.path.parent.mkdir(parents=True)
        self.store.path.write_bytes(b'private-corrupt-database')
        report=self.observe()
        self.assertEqual(report['code'],'EXTENSION_CONTROL_UNAVAILABLE')
        self.assertIsNone(report['client_count'])
        self.assertIsNone(report['session_counts'])
        self.assertEqual(self.store.path.read_bytes(),b'private-corrupt-database')
        self.store.path.unlink()
        with closing(sqlite3.connect(self.store.path)) as c:
            c.execute('CREATE TABLE clients(id TEXT)');c.commit()
        before=self.snapshot()
        self.assertEqual(self.observe()['code'],'EXTENSION_CONTROL_UNAVAILABLE')
        self.assertEqual(self.snapshot(),before)

    def test_views_cannot_stand_in_for_control_tables(self):
        self.register()
        with self.store.db() as c:
            c.execute('DROP TABLE sessions')
            c.execute("CREATE VIEW sessions AS SELECT 'private-id' AS client_id, 0 AS expires")
        report=self.observe()
        self.assertEqual(report['code'],'EXTENSION_CONTROL_UNAVAILABLE')
        self.assertNotIn('private-id',json.dumps(report))

    def test_bounded_catalog_does_not_silently_truncate_clients_sessions_or_commands(self):
        self.register()
        for table,count in (('clients',33),('sessions',129),('commands',257)):
            with self.subTest(table=table):
                with self.store.db() as c:
                    c.execute('DELETE FROM '+table)
                    for index in range(count):
                        if table=='clients':
                            c.execute('INSERT INTO clients VALUES(?,?,?,?,?)',(str(index),self.origin,self.boot,json.dumps(self.value),self.now))
                        elif table=='sessions':c.execute('INSERT INTO sessions VALUES(?,?)',(str(index),self.now))
                        else:c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',(str(index),self.instance,self.boot,'probe','{}',self.now,'QUEUED'))
                report=self.observe()
                self.assertEqual(report['code'],'EXTENSION_CONTROL_LIMIT_EXCEEDED')
                self.assertIsNone(report['client_count'])
                self.assertIsNone(report['unresolved_command_counts'])
                with self.store.db() as c:c.execute('DELETE FROM '+table)

    def test_linked_database_manifest_and_sidecar_are_rejected(self):
        self.register()
        alias=self.root/'control-alias'
        os.link(self.store.path,alias)
        self.assertEqual(self.observe()['code'],'EXTENSION_CONTROL_UNAVAILABLE')
        alias.unlink()
        source=self.root/'extension/manifest.json'
        os.link(source,alias)
        self.assertIsNone(self.observe()['source_version'])
        alias.unlink()
        marker=self.root/'synthetic-marker';marker.write_bytes(b'private-marker')
        sidecar=Path(str(self.store.path)+'-journal')
        os.link(marker,sidecar)
        self.assertEqual(self.observe()['code'],'EXTENSION_CONTROL_UNAVAILABLE')
        self.assertEqual(marker.read_bytes(),b'private-marker')

    def test_intermediate_reparse_directory_is_rejected_before_sqlite_open(self):
        self.register()
        original=Path.lstat
        def observe_stat(path,*args,**kwargs):
            value=original(path,*args,**kwargs)
            if path==self.root/'.local/extension-dev':
                from types import SimpleNamespace
                return SimpleNamespace(st_mode=value.st_mode,st_file_attributes=0x400,st_nlink=value.st_nlink)
            return value
        with patch.object(Path,'lstat',observe_stat),patch('bridge.extension_diagnostics.sqlite3.connect') as connect:
            self.assertEqual(self.observe()['code'],'EXTENSION_CONTROL_UNAVAILABLE')
            connect.assert_not_called()

    def test_no_write_helper_or_sql_mutation_is_used(self):
        self.register()
        connect=sqlite3.connect
        statements=[]
        def readonly(*args,**kwargs):
            self.assertTrue(args[0].endswith('?mode=ro'))
            connection=connect(*args,**kwargs)
            connection.set_trace_callback(statements.append)
            def authorize(action,*_args):
                return sqlite3.SQLITE_DENY if action in (
                    sqlite3.SQLITE_INSERT,sqlite3.SQLITE_UPDATE,sqlite3.SQLITE_DELETE,
                    sqlite3.SQLITE_CREATE_TABLE,sqlite3.SQLITE_DROP_TABLE) else sqlite3.SQLITE_OK
            connection.set_authorizer(authorize)
            return connection
        with (patch.object(DevStore,'db',side_effect=AssertionError('write helper called')),
              patch('bridge.extension_diagnostics.sqlite3.connect',readonly)):
            self.assertEqual(self.observe()['code'],'EXTENSION_CONTROL_OBSERVED')
        self.assertIn('PRAGMA query_only=ON',statements)
        self.assertIn('PRAGMA trusted_schema=OFF',statements)
        self.assertIn('BEGIN',statements)
        self.assertNotIn('BEGIN IMMEDIATE',statements)

    def test_wal_snapshot_keeps_rows_and_allows_writer_to_continue(self):
        self.register()
        with closing(sqlite3.connect(self.store.path)) as writer:
            self.assertEqual(writer.execute('PRAGMA journal_mode=WAL').fetchone()[0],'wal')
            writer.execute('BEGIN IMMEDIATE')
            writer.execute('UPDATE clients SET seen=?',(self.now+1,))
            report=self.observe()
            self.assertEqual(report['heartbeat_counts']['RECENT'],1)
            self.assertEqual(report['clients'][0]['age_seconds'],0)
            writer.commit()
            self.assertEqual(writer.execute('SELECT seen FROM clients').fetchone()[0],self.now+1)

    def test_locked_database_is_unavailable_without_exception_detail_or_state_changes(self):
        self.register()
        before=self.snapshot()
        with closing(sqlite3.connect(self.store.path)) as writer:
            writer.execute('BEGIN EXCLUSIVE')
            report=self.observe()
            self.assertEqual(report['code'],'EXTENSION_CONTROL_UNAVAILABLE')
            self.assertIsNone(report['client_count'])
            writer.rollback()
        self.assertEqual(self.snapshot(),before)

    def test_old_instance_unresolved_command_is_associated_only_with_its_own_observation(self):
        self.register()
        old='33333333-3333-4333-8333-333333333333'
        self.store.poll(old,self.boot,self.origin,self.value)
        with self.store.db() as c:
            c.execute('UPDATE clients SET seen=? WHERE id=?',(self.now-300,old))
            c.execute('INSERT INTO sessions VALUES(?,?)',(old,self.now-200))
            c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',
                      ('old',old,self.boot,'reload','{}',self.now-200,'RELOAD_REQUESTED'))
        report=self.observe()
        current=next(client for client in report['clients'] if client['heartbeat']=='RECENT')
        historical=next(client for client in report['clients'] if client['heartbeat']=='STALE')
        self.assertEqual(report['catalog_scope'],'ALL_RECORDED_INSTANCES')
        self.assertEqual(report['unresolved_command_counts']['RELOAD_REQUESTED'],1)
        self.assertEqual(current['unresolved_command_counts']['RELOAD_REQUESTED'],0)
        self.assertEqual(current['session_counts']['EXPIRED'],0)
        self.assertEqual(historical['unresolved_command_counts']['RELOAD_REQUESTED'],1)
        self.assertEqual(historical['session_counts']['EXPIRED'],1)
        self.assertNotIn(old,json.dumps(report))

    def test_orphan_command_reference_is_unknown_and_does_not_modify_any_client(self):
        self.register()
        with self.store.db() as c:
            c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',
                      ('orphan','private-reference',self.boot,'probe','{}',self.now,'QUEUED'))
        before=self.snapshot()
        report=self.observe()
        self.assertIn('EXTENSION_CONTROL_REFERENCES_UNCONFIRMED',report['codes'])
        self.assertEqual(report['unresolved_command_counts']['QUEUED'],1)
        self.assertEqual(report['clients'][0]['unresolved_command_counts']['QUEUED'],0)
        self.assertEqual(self.snapshot(),before)
        self.assertNotIn('private-reference',json.dumps(report))


if __name__=='__main__':
    unittest.main()
