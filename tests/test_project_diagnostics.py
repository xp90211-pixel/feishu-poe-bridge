"""Doctor provenance, exact full coverage and sanitized read-only observations."""
import copy
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge.attachment_refresh_cycle import check_full_report, validate_full_report
from bridge.diagnostic_evidence import (component_report, deployment_report, freshness,
                                        regression_report, source_snapshot)
from bridge.domain import BridgeError
from bridge.extension_debug import source_hashes
from bridge.operations import doctor
from bridge.project_diagnostics import project_report


class ProjectDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        for name in ('bridge', 'extension', 'scripts', 'tests'):
            (self.root / name).mkdir()
        for name in ('package.json', 'package-lock.json', 'pyproject.toml'):
            (self.root / name).write_text('{}', encoding='utf-8')
        (self.root / 'pyproject.toml').write_text('[project]\nversion="0.7.1.dev0"\n', encoding='utf-8')
        (self.root / 'extension/manifest.json').write_text('{"version":"0.6.47"}', encoding='utf-8')
        (self.root / 'bridge/example.py').write_text('VALUE = 1\n', encoding='utf-8')
        self.now = 2000000000.0
        self.identity = '11111111-1111-4111-8111-111111111111'
        self.boot = '22222222-2222-4222-8222-222222222222'
        self.sources = source_hashes(self.root)
        self.checkpoint = {}

    def write(self, name, value):
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def report(self, number=1, **changes):
        relative = f'.local/extension-debug-runs/00000000-0000-4000-8000-{number:012x}/report.json'
        value = dict(ok=True, code='DEBUG_CHECKS_PASSED', mode='check', full_regression=True,
                     checks_passed=True, source_sha256=self.sources,
                     started_at=self.now-20, finished_at=self.now-10,
                     steps=[dict(name=k, state='PASSED', exit_code=0) for k in ('bundles', 'python', 'javascript', 'demo')])
        value.update(changes)
        return relative, self.write(relative, value), value

    def view(self):
        state = dict(present=True, tasks={}, deliveries={}, authorization={'state':'EXPIRED'})
        observation = dict(resources={k:dict(state='IDLE', resource_users=0) for k in ('gateway','native_executor')}, codes=['GATEWAY_STOPPED'])
        extension = dict(codes=['EXTENSION_CONTROL_MULTIPLE_INSTANCES'])
        with patch('bridge.project_diagnostics.time.time', return_value=self.now):
            return project_report(self.root, state, observation, extension)

    def deployment(self):
        instance = dict(instance_id=self.identity, extension_id='a'*32, boot_id=self.boot,
                        manifest_version='0.6.47', background_version='0.6.47', control_version=6)
        relative, path, value = self.report(mode='reload', code='DEBUG_RELOAD_PASSED', full_regression=False,
            reload_verified=True, expected_version='0.6.47', instance_before=instance, instance_after=dict(instance))
        self.checkpoint = dict(latest_deployment_check=relative, original_chrome_instance=self.identity)
        return path, value

    def component(self):
        relative, full_path, full = self.report(ok=False, checks_passed=False, code='DEBUG_CHECK_FAILED')
        full['steps'][2].update(state='FAILED', exit_code=1)
        full['steps'].pop()
        self.write(relative, full)
        record = dict(at=self.now-5, verified=True, current_components_verified=True,
            strict_current_full_report_available=False, python_reexecuted=False,
            source_sha256=self.sources, reference_python_tests=2288, direct_javascript=1096, page_bundles=5,
            step_exits=dict(bundles=0, javascript=0, demo=0), reference_full_report=relative,
            reference_full_report_sha256=hashlib.sha256(full_path.read_bytes()).hexdigest(),
            after={'private-identity':'private-body'})
        path = self.write('.local/synthetic-components/verified.json', record)
        self.checkpoint = dict(current_incremental_report=path.relative_to(self.root).as_posix())
        return path, record

    def test_source_summary_uses_same_inventory_as_existing_full_checker(self):
        summary, actual = source_snapshot(self.root)
        self.assertEqual(actual, self.sources)
        self.assertEqual(summary['file_count'], len(self.sources))
        self.assertEqual(summary['aggregate_sha256'], hashlib.sha256(json.dumps(self.sources,sort_keys=True,separators=(',',':')).encode()).hexdigest())
        self.assertEqual(summary['extension_version'], '0.6.47')
        self.assertEqual(summary['package_version'], '0.7.1.dev0')

    def test_package_version_is_separate_and_untrusted_metadata_is_not_echoed(self):
        for raw in ('[project]\nversion="private-version"', '[project]\nversion=true',
                    '[project]\nversion="0.7.1"\nversion="0.7.2"', '#' + 'x'*16384):
            (self.root/'pyproject.toml').write_text(raw,encoding='utf-8')
            summary,_=source_snapshot(self.root)
            self.assertIsNone(summary['package_version']);self.assertNotIn('private-',json.dumps(summary))
            self.assertEqual(summary['extension_version'],'0.6.47')

    def test_missing_source_or_root_is_unknown_without_creating_it(self):
        missing = self.root / 'never-created'
        report = doctor(missing, {})
        self.assertEqual(report['project']['source']['state'], 'MISSING')
        self.assertIsNone(report['project']['regression']['strict_same_source_full_passed'])
        self.assertIsNone(report['project']['queue']['queued_tasks'])
        self.assertFalse(missing.exists())

    def test_hard_linked_source_is_not_read_or_reported_as_observed(self):
        original = self.root / 'bridge/example.py'
        os.link(original, self.root / 'private-copy')
        with patch('bridge.diagnostic_evidence.source_hashes', side_effect=AssertionError('must not read linked source')):
            report, sources = source_snapshot(self.root)
        self.assertEqual(report['state'], 'UNKNOWN'); self.assertIsNone(sources)

    def test_source_limits_and_walk_errors_fail_closed(self):
        with patch('bridge.diagnostic_evidence.MAX_SOURCE_BYTES', 1):
            self.assertIsNone(source_snapshot(self.root)[1])
        def fail(*args, **kwargs):
            kwargs['onerror'](PermissionError('private-denied-directory'))
            return []
        with patch('bridge.diagnostic_evidence.os.walk', fail):
            report, sources = source_snapshot(self.root)
        self.assertIsNone(sources); self.assertNotIn('private-', json.dumps(report))

    def test_four_step_same_source_full_agrees_with_existing_strict_check(self):
        relative, path, _ = self.report()
        self.assertEqual(check_full_report(self.root, path, self.sources), str(path))
        report = regression_report(self.root, self.sources, self.now)
        self.assertTrue(report['strict_same_source_full_passed'])
        self.assertEqual(report['same_source_full']['report'], relative)
        self.assertFalse(report['snapshot_is_execution_permission'])

    def test_source_change_keeps_old_pass_visible_without_current_coverage(self):
        _, path, _ = self.report()
        (self.root / 'bridge/example.py').write_text('VALUE = 2\n', encoding='utf-8')
        current = source_hashes(self.root)
        with self.assertRaises(BridgeError): check_full_report(self.root, path, current)
        report = regression_report(self.root, current, self.now)
        self.assertFalse(report['strict_same_source_full_passed'])
        self.assertFalse(report['latest_attempt']['source_matches_current'])
        self.assertTrue(all(s['state']=='PASSED' for s in report['latest_attempt']['steps']))

    def test_failed_js_and_unstarted_demo_preserve_python_step_pass(self):
        _, _, value = self.report(ok=False, checks_passed=False, code='DEBUG_CHECK_FAILED')
        value['steps'][2].update(state='FAILED', exit_code=1); value['steps'].pop()
        self.report(**value)
        report = regression_report(self.root, self.sources, self.now)
        self.assertFalse(report['strict_same_source_full_passed'])
        self.assertEqual([s['state'] for s in report['latest_attempt']['steps']], ['PASSED','PASSED','FAILED','NOT_RECORDED'])

    def test_timeout_running_and_duplicate_steps_are_not_success(self):
        for mode in ('TIMED_OUT','RUNNING','DUPLICATE','BOOL_EXIT'):
            with self.subTest(mode=mode):
                _, _, value = self.report()
                if mode=='DUPLICATE': value['steps'].append(dict(value['steps'][0]))
                elif mode=='BOOL_EXIT': value['steps'][0]['exit_code']=False
                else: value['steps'][1].update(state=mode); value['steps'][1].pop('exit_code')
                self.report(**value)
                report=regression_report(self.root,self.sources,self.now)
                self.assertFalse(report['strict_same_source_full_passed'])

    def test_partial_check_does_not_become_full_even_with_all_step_passes(self):
        self.report(full_regression=False)
        report=regression_report(self.root,self.sources,self.now)
        self.assertFalse(report['strict_same_source_full_passed'])
        self.assertIsNone(report['latest_attempt'])

    def test_missing_or_nonboolean_full_marker_is_unclassified_not_a_known_partial(self):
        _,path,_=self.report()
        for value in ({},{'full_regression':None},{'full_regression':'true'},
                      {'full_regression':0},{'full_regression':1},{'full_regression':[]}):
            path.write_text(json.dumps(value),encoding='utf-8')
            result=regression_report(self.root,self.sources,self.now)
            self.assertEqual(result['state'],'PARTIAL');self.assertEqual(result['unclassified_records'],1)
            self.assertIsNone(result['strict_same_source_full_passed']);self.assertIsNone(result['latest_attempt'])
        path.write_text('{"full_regression":false}',encoding='utf-8')
        result=regression_report(self.root,self.sources,self.now)
        self.assertEqual(result['state'],'OBSERVED');self.assertEqual(result['unclassified_records'],0)
        self.assertFalse(result['strict_same_source_full_passed'])

    def test_latest_failure_does_not_disappear_when_older_matching_pass_exists(self):
        self.report()
        self.report(2, started_at=self.now-5, ok=False, checks_passed=False, code='DEBUG_CHECK_FAILED')
        report=regression_report(self.root,self.sources,self.now)
        self.assertTrue(report['strict_same_source_full_passed'])
        self.assertFalse(report['latest_attempt']['strict_same_source_full_passed'])
        self.assertNotEqual(report['latest_attempt']['report'],report['same_source_full']['report'])

    def test_atomic_report_replacement_between_reads_cannot_mix_strict_and_displayed_results(self):
        for initial_ok in (True, False):
            with self.subTest(initial_ok=initial_ok):
                _,path,initial=self.report(ok=initial_ok,checks_passed=initial_ok)
                replacement=copy.deepcopy(initial)
                replacement.update(ok=not initial_ok,checks_passed=not initial_ok)
                replacement['steps'][1]['state']='PASSED' if not initial_ok else 'RUNNING'
                replacement['source_sha256']={} if initial_ok else self.sources
                temporary=path.with_suffix('.tmp');temporary.write_text(json.dumps(replacement),encoding='utf-8')
                calls=[]
                def replacing(value,sources):
                    calls.append(copy.deepcopy(value))
                    try:
                        return validate_full_report(value,sources)
                    finally:
                        os.replace(temporary,path)
                with patch('bridge.attachment_refresh_cycle.validate_full_report',replacing):
                    result=regression_report(self.root,self.sources,self.now)
                self.assertEqual(calls,[initial]);self.assertEqual(json.loads(path.read_text(encoding='utf-8')),replacement)
                self.assertEqual(result['latest_attempt']['evidence_state'],'CHANGED_DURING_READ')
                self.assertIsNone(result['strict_same_source_full_passed'])
                self.assertIsNone(result['latest_attempt']['source_matches_current'])
                self.assertTrue(all(s['state']=='UNKNOWN' for s in result['latest_attempt']['steps']))

    def test_stale_future_and_missing_evidence_times_are_explicit(self):
        for stamp,state in ((self.now-86401,'STALE'),(self.now+1,'FUTURE'),(None,'UNKNOWN'),(True,'UNKNOWN'),(float('nan'),'UNKNOWN')):
            with self.subTest(state=state):
                self.report(finished_at=stamp)
                report=regression_report(self.root,self.sources,self.now)
                self.assertEqual(report['latest_attempt']['freshness'],state)
                self.assertFalse(report['snapshot_is_execution_permission'])

    def test_malformed_duplicate_keys_and_oversized_reports_are_unknown(self):
        _,path,_=self.report()
        for raw in ('[]','{"full_regression":true,"full_regression":false}', '{"private":"'+('x'*1048576)+'"}'):
            path.write_text(raw,encoding='utf-8')
            report=regression_report(self.root,self.sources,self.now)
            self.assertEqual(report['state'],'PARTIAL');self.assertIsNone(report['strict_same_source_full_passed'])
            self.assertIsNone(report['latest_attempt']);self.assertNotIn('private',json.dumps(report))

    def test_report_catalogue_limit_and_linked_report_do_not_claim_zero_failure(self):
        _,path,_=self.report()
        with patch('bridge.diagnostic_evidence.MAX_REPORTS',0):
            report=regression_report(self.root,self.sources,self.now)
        self.assertEqual(report['state'],'LIMIT_EXCEEDED');self.assertIsNone(report['strict_same_source_full_passed'])
        os.link(path,self.root/'linked-report')
        report=regression_report(self.root,self.sources,self.now)
        self.assertEqual(report['unclassified_records'],1);self.assertIsNone(report['latest_attempt'])

    def test_report_private_fields_are_never_echoed(self):
        _,_,value=self.report(private='private-secret',code='private-code',report_path='private-path')
        value['steps'][0]['argv']=['private-argument'];value['steps'][0]['log']='private-log'
        self.report(**value)
        self.assertNotIn('private-',json.dumps(regression_report(self.root,self.sources,self.now)))

    def test_deployment_is_bound_historical_evidence_not_current_browser_proof(self):
        self.deployment()
        result=deployment_report(self.root,self.checkpoint,self.sources,self.now)
        self.assertEqual(result['state'],'RECORDED');self.assertEqual(result['version'],'0.6.47')
        self.assertTrue(result['original_reference_matches']);self.assertTrue(result['extension_bytes_match_current'])
        self.assertFalse(result['live_browser_observed']);self.assertFalse(result['snapshot_is_execution_permission'])
        self.assertNotIn(self.identity,json.dumps(result));self.assertNotIn(self.boot,json.dumps(result))

    def test_old_deployment_and_extension_byte_mismatch_are_separate(self):
        path,value=self.deployment();value['finished_at']=self.now-91;self.write(path.relative_to(self.root).as_posix(),value)
        (self.root/'extension/content.js').write_text('/* new source */',encoding='utf-8')
        result=deployment_report(self.root,self.checkpoint,source_hashes(self.root),self.now)
        self.assertEqual(result['freshness'],'STALE');self.assertFalse(result['extension_bytes_match_current'])
        self.assertEqual(result['version'],'0.6.47')

    def test_wrong_instance_or_extension_and_invalid_version_stay_unknown(self):
        path,value=self.deployment()
        for key,new in (('instance_id',self.boot),('extension_id','b'*32),('boot_id','private-boot'),('manifest_version','private-version'),('control_version',True)):
            changed=copy.deepcopy(value);changed['instance_after'][key]=new
            self.write(path.relative_to(self.root).as_posix(),changed)
            result=deployment_report(self.root,self.checkpoint,self.sources,self.now)
            self.assertEqual(result['state'],'UNKNOWN');self.assertNotIn('private-',json.dumps(result))

    def test_invalid_latest_reference_never_falls_back_to_an_older_success(self):
        self.deployment();self.checkpoint['deployment_report']=self.checkpoint['latest_deployment_check']
        for bad in ('../private.json','.local/../private.json','C:/private.json','https://example.test/private'):
            self.checkpoint['latest_deployment_check']=bad
            result=deployment_report(self.root,self.checkpoint,self.sources,self.now)
            self.assertEqual(result['state'],'UNKNOWN');self.assertIsNone(result['report'])

    def test_component_record_preserves_failed_full_and_prior_python_provenance(self):
        self.component()
        report=component_report(self.root,self.checkpoint,self.sources,self.now)
        self.assertEqual(report['state'],'RECORDED');self.assertEqual(report['reference_python']['kind'],'PRIOR_REPORT_STEP')
        self.assertEqual(report['direct_javascript']['tests'],1096)
        self.assertFalse(report['strict_same_source_full_passed'])
        self.assertFalse(regression_report(self.root,self.sources,self.now)['strict_same_source_full_passed'])
        self.assertNotIn('private-',json.dumps(report))

    def test_changed_source_does_not_inherit_current_component_coverage(self):
        self.component();(self.root/'bridge/example.py').write_text('VALUE=3\n',encoding='utf-8')
        result=component_report(self.root,self.checkpoint,source_hashes(self.root),self.now)
        self.assertFalse(result['source_matches_current']);self.assertFalse(result['reference_python']['source_matches_current'])

    def test_component_evidence_rejects_changed_reference_and_boolean_exits(self):
        path,value=self.component()
        changed=copy.deepcopy(value);changed['step_exits']['javascript']=False
        self.write(path.relative_to(self.root).as_posix(),changed)
        self.assertEqual(component_report(self.root,self.checkpoint,self.sources,self.now)['state'],'UNKNOWN')
        self.write(path.relative_to(self.root).as_posix(),value)
        (self.root/value['reference_full_report']).write_text('{}',encoding='utf-8')
        self.assertEqual(component_report(self.root,self.checkpoint,self.sources,self.now)['state'],'UNKNOWN')

    def test_pause_codes_and_scheduler_status_are_dated_recorded_observations(self):
        context=dict(version=1,source='COORDINATOR_HANDOFF',reported_at=self.now-86401,codes=['OMNI_COST_CAP_UNVERIFIED'])
        self.write('.local/live-checkpoint.json',dict(doctor_pause_context=context,heartbeat_status='PAUSED',heartbeat_updated_at=(self.now-20)*1000,active_node='private-contents'))
        result=self.view()
        self.assertEqual(result['recorded_pauses']['codes'],context['codes']);self.assertEqual(result['recorded_pauses']['freshness'],'STALE')
        self.assertFalse(result['recorded_pauses']['independently_rechecked'])
        self.assertEqual(result['automation']['recorded_status'],'PAUSED');self.assertFalse(result['automation']['scheduler_queried'])
        self.assertNotIn('private-',json.dumps(result));self.assertFalse(result['snapshot_is_execution_permission'])

    def test_unknown_pause_payload_or_checkpoint_is_not_echoed(self):
        for codes in (['private-code'],[['private-list']],['OMNI_FRAME_UNCLASSIFIED']*2):
            self.write('.local/live-checkpoint.json',dict(doctor_pause_context=dict(version=1,source='COORDINATOR_HANDOFF',reported_at=self.now,codes=codes)))
            result=self.view();self.assertEqual(result['recorded_pauses']['state'],'UNKNOWN');self.assertNotIn('private-',json.dumps(result))
        (self.root/'.local/live-checkpoint.json').write_text('[]',encoding='utf-8')
        self.assertEqual(self.view()['checkpoint'],'UNKNOWN')

    def test_overflowing_and_boolean_scheduler_timestamps_remain_unknown(self):
        for stamp in (10**400, True, float('inf'), 'private-timestamp'):
            self.write('.local/live-checkpoint.json',dict(heartbeat_status='PAUSED',heartbeat_updated_at=stamp))
            report=self.view()
            self.assertEqual(report['automation']['freshness'],'UNKNOWN')
            self.assertIsNone(report['automation']['recorded_at'])
            self.assertNotIn('private-',json.dumps(report))

    def test_queue_and_possible_conflicts_never_claim_lock_ownership(self):
        state=dict(present=True,tasks={'QUEUED':2,'RUNNING':1,'NEEDS_REVIEW':3},deliveries={'PENDING':4,'SENDING':1,'DELIVERY_UNKNOWN':2})
        observation=dict(resources={'gateway':dict(state='IN_USE',resource_users=2),'native_executor':dict(state='UNKNOWN',resource_users=None)},codes=[])
        result=project_report(self.root,state,observation,dict(codes=['EXTENSION_BUSINESS_ACTIVE']))
        self.assertEqual(result['queue']['pending_replies'],4);self.assertEqual(result['queue']['delivery_reviews'],3)
        self.assertIn('MULTIPLE_RESOURCE_USERS_OBSERVED',result['potential_conflicts']['codes'])
        self.assertFalse(result['potential_conflicts']['observation_complete']);self.assertFalse(result['potential_conflicts']['exclusive_lock_ownership_verified'])
        self.assertFalse(result['automatic_actions_performed'])

    def test_failed_database_is_not_summarized_as_empty(self):
        result=project_report(self.root,dict(present=True,code='STATE_DIAGNOSTIC_FAILED'),
            dict(resources={},codes=['STATE_DIAGNOSTIC_FAILED']),dict(codes=[]))
        self.assertEqual(result['queue']['state'],'UNKNOWN');self.assertIsNone(result['queue']['pending_replies'])

    def test_doctor_keeps_legacy_fields_and_all_files_unchanged(self):
        relative,_,_=self.report();self.write('.local/live-checkpoint.json',dict(current_full_report=relative))
        before={p.relative_to(self.root).as_posix():(p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        with patch('bridge.operations.Store',side_effect=AssertionError('not read only')), patch('bridge.operations.ProcessLock',side_effect=AssertionError('lock mutation')):
            result=doctor(self.root,{'FEISHU_APP_SECRET':'private-secret'},resource_query=lambda _p:0)
        for key in ('python','feishu_sdk','sdk_matches_lock','configuration','state','observation','extension_control','poe_executor','native_host','live_feishu_verified','live_poe_verified'):
            self.assertIn(key,result)
        after={p.relative_to(self.root).as_posix():(p.read_bytes(),p.stat().st_mtime_ns) for p in self.root.rglob('*') if p.is_file()}
        self.assertEqual(before,after);self.assertNotIn('private-secret',json.dumps(result))
        self.assertIsNone(result['live_feishu_verified']);self.assertIsNone(result['live_poe_verified'])
        self.assertFalse((self.root/'.local/state.sqlite3').exists());self.assertFalse((self.root/'.local/gateway.lock').exists())
