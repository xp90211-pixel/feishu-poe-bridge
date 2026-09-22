"""Content-free diagnostics distinguish observation from connection proof."""
import json
from contextlib import closing
import hashlib
import os
from pathlib import Path
import subprocess
import sys
import time
import unittest
from unittest.mock import patch

from bridge.diagnostics import resource_report
from bridge.operations import database_report, doctor
import test_m1 as m1_helpers
import test_owner_text as text_helpers
import test_attachment_schema7 as schema_helpers


class DiagnosticRegressionTests(m1_helpers.M1Fixture):
    def test_unknown_persisted_state_values_are_counted_without_echoing_their_content(self):
        self.send()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='private-task-state'")
            c.execute("UPDATE outbox SET state='private-delivery-state'")
        report=database_report(self.root/'.local/state.sqlite3')
        self.assertNotIn('private-',json.dumps(report))
        self.assertEqual(report['tasks'],{'UNKNOWN':1})
        self.assertEqual(report['deliveries'],{'UNKNOWN':1})

    def test_doctor_marks_end_to_end_verification_unchecked_instead_of_static_false(self):
        report=doctor(self.root,{})
        self.assertIsNone(report['live_feishu_verified'])
        self.assertIsNone(report['live_poe_verified'])

    def test_missing_root_is_not_created_and_corrupt_database_does_not_become_zero_usage(self):
        fresh=self.root/'not-created';report=doctor(fresh,{})
        self.assertFalse(fresh.exists());self.assertEqual(report['observation']['primary_code'],'STATE_NOT_CREATED')
        other=self.root/'bad';(other/'.local').mkdir(parents=True)
        path=other/'.local/state.sqlite3';path.write_bytes(b'synthetic not sqlite')
        report=doctor(other,{})
        self.assertEqual(report['state'],{'present':True,'code':'STATE_DIAGNOSTIC_FAILED'})
        self.assertEqual(report['observation']['primary_code'],'STATE_DIAGNOSTIC_FAILED')
        self.assertEqual(path.read_bytes(),b'synthetic not sqlite')

    def test_untrusted_health_fields_and_false_timestamps_never_claim_current_capabilities(self):
        for stamp in (True,False,float('nan'),float('inf'),-1,'private-heartbeat',time.time()+60):
            self.store.set_health({'heartbeat':stamp,'gateway':'private-gateway','worker':'private-worker',
                'executor':'private-executor','mode':'private-mode','parameter_support':'private-flag'})
            report=database_report(self.root/'.local/state.sqlite3');value=json.dumps(report)
            self.assertNotIn('private-',value);self.assertFalse(report['worker_heartbeat_recent'])
            self.assertIsNone(report['gateway']['executor']);self.assertIsNone(report['gateway']['features']['web_parameters_reported'])
            self.assertFalse(report['gateway']['features']['snapshot_current'])

    def test_duplicate_and_oversized_health_json_stay_unknown_without_echoing_raw_values(self):
        for value in ('{"heartbeat":1,"heartbeat":2,"secret":"private-value"}',
                      json.dumps({'heartbeat':time.time(),'padding':'private-'*5000})):
            with self.store.transaction() as c:
                c.execute("INSERT OR REPLACE INTO runtime_health(key,value) VALUES('gateway',?)",(value,))
            report=database_report(self.root/'.local/state.sqlite3')
            self.assertEqual(report['gateway']['heartbeat'],'UNKNOWN');self.assertNotIn('private-',json.dumps(report))

    def test_resource_observation_is_bounded_sanitized_and_does_not_create_or_rewrite_locks(self):
        path=self.root/'.local/browser-executor.lock'
        self.assertEqual(resource_report(self.root,'browser-executor.lock')['state'],'MISSING');self.assertFalse(path.exists())
        path.write_bytes(b'synthetic lock marker');before=(path.read_bytes(),path.stat().st_mtime_ns)
        for count,state in ((0,'IDLE'),(1,'IN_USE'),(16,'IN_USE'),(17,'UNKNOWN'),(True,'UNKNOWN'),('private','UNKNOWN')):
            report=resource_report(self.root,'browser-executor.lock',query=lambda _p:count)
            self.assertEqual(report['state'],state);self.assertFalse(report['proves_browser_connection'])
            self.assertNotIn('private',json.dumps(report))
        def fail(_):raise OSError('private operating system detail')
        self.assertEqual(resource_report(self.root,'browser-executor.lock',query=fail)['state'],'UNKNOWN')
        self.assertEqual((path.read_bytes(),path.stat().st_mtime_ns),before)
        with patch('bridge.diagnostics.sys.platform','unsupported'):
            self.assertEqual(resource_report(self.root,'browser-executor.lock')['state'],'UNSUPPORTED')

    def test_linked_state_and_lock_resources_are_refused_without_following_them(self):
        source=self.root/'synthetic-source';source.write_bytes(b'synthetic')
        lock=self.root/'.local/browser-executor.lock';os.link(source,lock)
        queried=[];report=resource_report(self.root,'browser-executor.lock',query=lambda p:queried.append(p))
        self.assertEqual(report['state'],'UNKNOWN');self.assertEqual(queried,[])
        db=self.root/'.local/state.sqlite3';alias=self.root/'database-alias';os.link(db,alias)
        self.assertEqual(database_report(db),{'present':True,'code':'STATE_DIAGNOSTIC_FAILED'})
        self.assertEqual(source.read_bytes(),b'synthetic')

    @unittest.skipUnless(os.name=='nt','Windows Restart Manager required')
    def test_actual_windows_child_resource_use_is_observed_then_idle_without_process_control(self):
        path=self.root/'.local/browser-executor.lock'
        path.write_bytes(b'\0');before_bytes=path.read_bytes()
        code="from bridge.lock import ProcessLock; from pathlib import Path; import sys; lock=ProcessLock(Path(sys.argv[1])); lock.__enter__(); print('LOCKED',flush=True); sys.stdin.read(1); lock.__exit__(None,None,None)"
        proc=subprocess.Popen([sys.executable,'-X','utf8','-c',code,str(path)],cwd=Path(__file__).resolve().parents[1],
            stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=subprocess.CREATE_NO_WINDOW)
        def clean():
            if proc.poll() is None:proc.kill()
            proc.wait(timeout=6)
            for stream in (proc.stdin,proc.stdout,proc.stderr):stream.close()
        self.addCleanup(clean)
        self.assertEqual(proc.stdout.readline(),b'LOCKED\r\n')
        before_modified=path.stat().st_mtime_ns
        report=resource_report(self.root,'browser-executor.lock')
        self.assertEqual(report['state'],'IN_USE');self.assertGreater(report['resource_users'],0)
        self.assertFalse(report['proves_browser_connection']);self.assertIsNone(proc.poll())
        proc.stdin.write(b'x');proc.stdin.flush();proc.wait(timeout=6)
        self.assertEqual(proc.returncode,0);self.assertEqual(proc.stderr.read(),b'')
        self.assertEqual(resource_report(self.root,'browser-executor.lock')['state'],'IDLE')
        self.assertEqual((path.read_bytes(),path.stat().st_mtime_ns),(before_bytes,before_modified))


class OwnerDiagnosticTests(text_helpers.TextFixture):
    def report(self, native=0):
        self.store.set_health({**self.health,'attachment_drafts_local_only':True,'poe_attachment_upload_support':False})
        (self.root/'.local/gateway.lock').write_bytes(b'\0')
        return doctor(self.root,{},resource_query=lambda p:1 if p.name=='gateway.lock' else native)

    def test_active_owner_usage_is_distinct_from_missing_native_and_report_is_read_only(self):
        self.claim('synthetic doctor question');self.finish('synthetic doctor answer');self.host.close()
        self.store.set_health({**self.health,'attachment_drafts_local_only':True,'poe_attachment_upload_support':False})
        (self.root/'.local/gateway.lock').write_bytes(b'\0')
        with closing(self.store.connect()) as c:before=list(c.iterdump())
        files={p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.access,self.path)}
        report=doctor(self.root,{},resource_query=lambda p:1 if p.name=='gateway.lock' else 0)
        self.assertEqual(report['observation']['primary_code'],'NATIVE_EXECUTOR_NOT_OBSERVED')
        self.assertTrue(report['state']['worker_heartbeat_recent']);self.assertEqual(report['native_host'],'IDLE')
        self.assertEqual(report['state']['schema'],6);self.assertEqual(report['state']['authorization']['remaining_messages'],4)
        self.assertTrue(report['state']['authorization']['matches_reported_gateway'])
        self.assertIsNone(report['live_poe_verified'])
        for value in ('alice','chat-alice','synthetic doctor question',self.policy['grant_id'],self.policy['scope']):
            self.assertNotIn(value,json.dumps(report))
        with closing(self.store.connect()) as c:self.assertEqual(list(c.iterdump()),before)
        self.assertEqual({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in (self.access,self.path)},files)

    def test_busy_native_file_is_not_a_browser_connection_and_unknown_query_is_not_idle(self):
        report=self.report(native=1)
        self.assertEqual(report['native_host'],'IN_USE');self.assertIn('BROWSER_READINESS_UNVERIFIED',report['observation']['codes'])
        self.assertFalse(report['observation']['resources']['native_executor']['proves_browser_connection'])
        report=doctor(self.root,{},resource_query=lambda _p:None)
        self.assertEqual(report['native_host'],'UNKNOWN');self.assertIn('NATIVE_EXECUTOR_OBSERVATION_UNKNOWN',report['observation']['codes'])

    def test_expired_exhausted_and_invalid_counters_are_reported_without_reset_or_regrant(self):
        self.report()
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        self.assertEqual(doctor(self.root,{},resource_query=lambda _p:0)['state']['authorization']['state'],'EXHAUSTED')
        with patch('bridge.diagnostics.time.time',return_value=self.policy['expires_at']+1):
            result=doctor(self.root,{},resource_query=lambda _p:0)
            self.assertEqual(result['state']['authorization']['state'],'EXPIRED')
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages+1')
        result=doctor(self.root,{},resource_query=lambda _p:0)
        self.assertEqual(result['state']['authorization']['state'],'UNKNOWN')
        self.assertIsNone(result['state']['authorization']['remaining_messages'])
        self.assertEqual(self.used(),self.budget+1)

    def test_stale_or_mismatched_health_does_not_make_authorization_or_upload_current(self):
        self.report()
        self.store.set_health({**self.health,'heartbeat':time.time()-30,'poe_policy_hash':'0'*64,
                               'poe_attachment_upload_support':True})
        report=doctor(self.root,{},resource_query=lambda _p:1)
        self.assertEqual(report['observation']['primary_code'],'GATEWAY_HEARTBEAT_STALE')
        self.assertIn('GATEWAY_AUTHORIZATION_UNCONFIRMED',report['observation']['codes'])
        self.assertIn('UNSUPPORTED_UPLOAD_REPORTED',report['observation']['codes'])
        self.assertFalse(report['state']['gateway']['features']['poe_attachment_upload_supported_by_live_entry'])
        self.assertFalse(report['state']['gateway']['features']['snapshot_current'])


class PreviewDiagnosticTests(schema_helpers.Schema7Fixture):
    def mixed_health(self, **changes):
        return {**self.preview_health,'heartbeat':time.time(),'gateway':'running','worker':'running',
            'mode':'POE_OWNER_MIXED','executor':'browser_owner_mixed','schema7_owner_mixed':True,
            'owner_text_enabled':True,'poe_attachment_upload_support':True,**changes}

    def test_completed_attachments_and_stopped_mixed_gateway_are_not_unknown_or_preview_only(self):
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_drafts SET state='COMPLETED'")
            c.execute("UPDATE attachment_files SET state='COMPLETED'")
        self.store.set_health(self.mixed_health(gateway='stopped',worker='stopped',heartbeat=time.time()-60,
            owner_text_enabled=False,poe_attachment_upload_support=False))
        before=self.snapshot();result=doctor(self.root,{},resource_query=lambda _p:0)
        self.assertEqual(result['observation']['primary_code'],'GATEWAY_STOPPED')
        self.assertNotIn('PREVIEW_SCHEMA_ONLY',result['observation']['codes'])
        self.assertNotIn('GATEWAY_RUNNING_UNCONFIRMED',result['observation']['codes'])
        self.assertNotIn('UNKNOWN',result['state']['attachments']['drafts'])
        self.assertNotIn('UNKNOWN',result['state']['attachments']['files'])
        self.assertGreater(result['state']['attachments']['drafts']['COMPLETED'],0)
        gateway=result['state']['gateway']
        self.assertEqual(gateway['reported_schema7_entry'],'feishu-owner-mixed')
        self.assertTrue(gateway['profile_consistent']);self.assertFalse(gateway['features']['snapshot_current'])
        self.assertFalse(gateway['features']['owner_text_reported'])
        self.assertFalse(result['state']['default_entry_schema_compatible'])
        self.assertIsNone(result['live_poe_verified']);self.assertEqual(self.snapshot(),before)

    def test_mixed_profile_and_upload_claim_require_the_explicit_mode_flag(self):
        for flag in (None,False,1,'true'):
            with self.subTest(flag=flag):
                self.store.set_health(self.mixed_health(schema7_owner_mixed=flag))
                result=doctor(self.root,{},resource_query=lambda _p:0)
                gateway=result['state']['gateway']
                self.assertFalse(gateway['profile_consistent']);self.assertIsNone(gateway['reported_schema7_entry'])
                self.assertIn('UNSUPPORTED_UPLOAD_REPORTED',result['observation']['codes'])
                self.assertFalse(gateway['features']['poe_attachment_upload_supported_by_live_entry'])

    def test_recognized_mixed_entry_does_not_prove_connection_or_restore_expired_quota(self):
        self.store.set_health(self.mixed_health())
        before=self.snapshot()
        with patch('bridge.diagnostics.time.time',return_value=self.policy['expires_at']+1):
            result=doctor(self.root,{},resource_query=lambda _p:1)
        gateway=result['state']['gateway']
        self.assertEqual(gateway['reported_schema7_entry'],'feishu-owner-mixed')
        self.assertTrue(gateway['features']['poe_attachment_upload_supported_by_live_entry'])
        self.assertFalse(gateway['features']['snapshot_current'])
        self.assertNotIn('UNSUPPORTED_UPLOAD_REPORTED',result['observation']['codes'])
        self.assertIn('OWNER_AUTHORIZATION_EXPIRED',result['observation']['codes'])
        self.assertIsNone(result['live_poe_verified']);self.assertIsNone(result['live_feishu_verified'])
        self.assertFalse(result['observation']['snapshot_is_execution_permission'])
        self.assertEqual(self.snapshot(),before)

    def test_explicit_schema7_text_and_registered_attachment_profiles_are_reported_separately(self):
        for profile,expected in (
            ({'executor':'browser_text','mode':'POE_OWNER_TEXT','schema7_owner_text':True},'feishu-schema7-text'),
            ({'executor':'browser_attachment_repository_preview','mode':'POE_ATTACHMENT_REPOSITORY_PREVIEW',
              'attachment_acceptance_case':'a'*64},'feishu-attachment-acceptance')):
            with self.subTest(entry=expected):
                self.store.set_health({**self.preview_health,**profile})
                result=doctor(self.root,{},resource_query=lambda _p:0)
                self.assertEqual(result['state']['gateway']['reported_schema7_entry'],expected)
                self.assertNotIn('PREVIEW_SCHEMA_ONLY',result['observation']['codes'])
                self.assertFalse(result['state']['default_entry_schema_compatible'])

    def test_schema7_counts_and_expired_drafts_are_read_only_and_do_not_enable_default_entry(self):
        with self.store.transaction() as c:c.execute("UPDATE attachment_drafts SET expires_at=? WHERE state='SEALED'",(time.time()-1,))
        before=self.snapshot();result=doctor(self.root,{},resource_query=lambda _p:0)
        self.assertEqual(result['state']['schema'],7);self.assertFalse(result['state']['default_entry_schema_compatible'])
        self.assertEqual(result['state']['attachments']['preview_tables_present'],2)
        self.assertEqual(result['state']['attachments']['expired_active_drafts'],1)
        self.assertIn('PREVIEW_SCHEMA_ONLY',result['observation']['codes'])
        self.assertIn('ATTACHMENT_CLEANUP_PENDING',result['observation']['codes'])
        self.assertEqual(self.snapshot(),before);self.assertEqual(self.used(),1)
