"""Read-only admission in isolated original-owner/control/source fixtures."""
from contextlib import redirect_stderr
from copy import deepcopy
from dataclasses import asdict
import io
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
import unittest
from unittest.mock import patch
import uuid

from bridge.extension_dev import DevStore
from bridge.poe_video_intake_records import build_intake_record
from bridge.poe_video_records import canonical
from bridge.poe_video_sample_preflight import FORMAT, case_digest, inspect, main
from bridge.poe_video_start import SOURCE_FILES, source_state
import test_poe_video_storage as fixture


class FirstSamplePreflightTests(unittest.TestCase):
    initialize = fixture.VideoStorageTests.initialize
    rows = fixture.VideoStorageTests.rows
    values = fixture.VideoStorageTests.values

    def setUp(self):
        fixture.VideoStorageTests.setUp(self)
        self.now = 150
        for name in SOURCE_FILES:
            path = self.root/name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'version':'0.6.46'}) if name.endswith('manifest.json')
                            else '# Inert sample admission fixture.\n', encoding='utf-8')
        self.instance, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.control = DevStore(self.root, clock=lambda:self.now)
        self.report = dict(manifest_version='0.6.46', background_version='0.6.46', control_version=6,
                           poe_permission=True, business_busy=False, owner_state='stopped', owner_code='STOPPED')
        self.poll()
        source, version = source_state(self.root)
        self.spec = dict(format=FORMAT, owner=asdict(self.owner),
            intake=dict(id='3'*32, task_id=self.task_id, session_id=self.session_id, grant_id=self.grant_id,
                case_id='d'*32, case_sha256='0'*64, question='纯虚构小河视频，不包含真实资料。',
                budget_points=100, budget_evidence_sha256='e'*64, created=100, expires=200),
            source_sha256=source, source_version=version, browser_instance=self.instance,
            tab_id=17, document_id='synthetic-document', max_submissions=1, max_samples=1,
            expected_outcome='ORIGINAL_TASK_REVIEW')
        self.path = self.root/'.local/sample-case.json'; self.write_spec()

    def poll(self):
        self.control.poll(self.instance, self.boot, 'a'*32, self.report)

    def write_spec(self):
        self.spec['intake']['case_sha256'] = case_digest(self.spec)
        self.path.write_text(json.dumps(self.spec, ensure_ascii=False), encoding='utf-8')

    def files_state(self):
        result = {}
        for path in self.root.rglob('*'):
            if not path.is_file(): continue
            name = path.relative_to(self.root).as_posix(); data = path.read_bytes()
            # SQLite mode=ro may create the WAL read index and an empty WAL.
            # Neither is a business write. Keep checking the DB, any nonempty
            # WAL and every other file; the SQL test also forbids all mutations.
            if name == '.local/state.sqlite3-shm': continue
            if name == '.local/state.sqlite3-wal' and data == b'': continue
            result[name] = data
        return result

    def check(self, code='POE_VIDEO_COST_BOUND_UNAVAILABLE', **kwargs):
        before = self.files_state()
        result = inspect(self.root, spec_path=kwargs.pop('spec_path', self.path), clock=lambda:self.now, **kwargs)
        self.assertEqual(result['code'], code)
        self.assertEqual(self.files_state(), before)
        self.assertTrue(result['read_only']); self.assertTrue(result['first_sample_backend_implemented'])
        self.assertTrue(result['first_sample_command_implemented'])
        for key in ('ok', 'completion_profile_verified', 'page_checked',
                    'full_regression_verified', 'lock_ownership_verified', 'intake_registered', 'grant_created',
                    'submission_permitted', 'first_sample_generation_available', 'automatic_completion_allowed',
                    'automatic_retry', 'manual_fallback'):
            self.assertFalse(result[key], key)
        self.assertTrue(result['target_is_declared_only'])
        self.assertEqual(result['next_action'], 'KEEP_LOCAL_CHECKS_ONLY')
        self.assertIn('POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED', result['automatic_completion_blockers'])
        self.assertIn('POE_VIDEO_FIRST_SAMPLE_PAGE_UNVERIFIED', result['first_sample_blockers'])
        self.assertNotIn('POE_VIDEO_FIRST_SAMPLE_START_UNAVAILABLE', result['first_sample_blockers'])
        return result

    def test_valid_case_is_advisory_without_initializing_video_namespace(self):
        with patch('bridge.poe_video_intake.VideoIntakeService.register') as register, \
                patch('bridge.poe_video_storage.initialize_video_storage') as initialize, \
                patch('bridge.feishu.require_sdk') as sdk:
            result = self.check()
        register.assert_not_called(); initialize.assert_not_called(); sdk.assert_not_called()
        self.assertTrue(result['spec_validated']); self.assertTrue(result['control_ready'])
        self.assertTrue(result['original_owner_checked']); self.assertTrue(result['business_idle_observed'])
        self.assertFalse(result['video_namespace_initialized']); self.assertTrue(result['cost_checked'])
        self.assertFalse(result['cost_bound_verified'])
        self.assertEqual(result['maximum_submissions'], 1); self.assertEqual(result['maximum_samples'], 1)

    def test_first_generation_and_automatic_completion_gaps_are_separate(self):
        result = self.check()
        self.assertEqual(result['expected_outcome'], 'ORIGINAL_TASK_REVIEW')
        self.assertNotIn('POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED', result['first_sample_blockers'])
        self.assertIn('POE_VIDEO_COST_BOUND_UNAVAILABLE', result['first_sample_blockers'])
        self.assertNotIn(self.spec['intake']['question'], json.dumps(result, ensure_ascii=False))

    def test_synthetic_future_cost_verifier_still_cannot_start_missing_page(self):
        with patch('bridge.poe_video_sample_preflight.require_intake_cost_bound') as cost:
            result = self.check('POE_VIDEO_FIRST_SAMPLE_PAGE_UNVERIFIED')
        cost.assert_called_once(); self.assertTrue(result['cost_bound_verified'])
        self.assertEqual(cost.call_args.args[0]['budget_points'], 100)

    def test_manifest_hash_binds_prompt_budget_owner_and_target(self):
        original = deepcopy(self.spec)
        for section,key,value in (('intake','question','另一份合成问题'),('intake','budget_points',101),
                                   ('owner','chat_id','other_chat')):
            self.spec = deepcopy(original); self.spec[section][key] = value
            self.path.write_text(json.dumps(self.spec), encoding='utf-8')
            self.check('POE_VIDEO_SAMPLE_CASE_CHANGED')
        self.spec = deepcopy(original); self.spec['tab_id'] = 18
        self.path.write_text(json.dumps(self.spec), encoding='utf-8'); self.check('POE_VIDEO_SAMPLE_CASE_CHANGED')

    def test_no_boolean_flags_or_additional_fields_can_declare_readiness(self):
        original = deepcopy(self.spec)
        for key in ('skip_preflight', 'cost_bound_verified', 'completion_profile_verified', 'script', 'secret'):
            self.spec = deepcopy(original); self.spec[key] = True; self.write_spec()
            self.check('POE_VIDEO_SAMPLE_CASE_INVALID')

    def test_limits_and_outcome_cannot_expand_to_automatic_completion(self):
        original = deepcopy(self.spec)
        for key,value in (('max_submissions',2),('max_samples',2),('max_submissions',True),
                           ('expected_outcome','COMPLETED')):
            self.spec = deepcopy(original); self.spec[key] = value; self.write_spec()
            self.check('POE_VIDEO_SAMPLE_CASE_INVALID')

    def test_target_requires_exact_instance_document_and_nonboolean_tab(self):
        original = deepcopy(self.spec)
        for key,value in (('browser_instance','auto'),('document_id',''),('tab_id',True),('tab_id',0)):
            self.spec = deepcopy(original); self.spec[key] = value; self.write_spec()
            self.check('POE_VIDEO_SAMPLE_TARGET_INVALID')

    def test_other_model_or_url_cannot_be_added_to_intake(self):
        self.spec['intake']['entry_url'] = 'https://poe.com/GPT-5.4-Nano'; self.write_spec()
        self.check('POE_VIDEO_INTAKE_INVALID')

    def test_source_change_is_detected_before_control_or_credentials(self):
        (self.root/'extension/background.js').write_text('# Changed fixture.\n', encoding='utf-8')
        with patch('bridge.poe_video_sample_preflight.video_preflight') as control:
            self.check('POE_VIDEO_FIRST_SAMPLE_SOURCE_CHANGED')
        control.assert_not_called()

    def test_invalid_expired_or_future_case_is_not_registered(self):
        for now in (99,200,201):
            self.now = now; self.check('POE_VIDEO_INTAKE_EXPIRED')

    def test_missing_case_does_not_create_file(self):
        missing = self.path.with_name('absent.json')
        self.check('POE_VIDEO_SAMPLE_PREFLIGHT_LOCAL_ERROR', spec_path=missing)
        self.assertFalse(missing.exists())

    def test_case_outside_local_directory_is_rejected(self):
        other = self.root/'outside-case.json'; other.write_bytes(self.path.read_bytes())
        self.check('POE_VIDEO_SAMPLE_CASE_PATH_REJECTED', spec_path=other)

    def test_linked_case_cannot_alias_another_file(self):
        linked = self.path.with_name('linked-case.json'); os.link(self.path, linked)
        self.check('ATTACHMENT_STORE_PATH_REJECTED', spec_path=linked)

    def test_relative_local_path_and_windows_alias_are_accepted_as_same_file(self):
        result = self.check(spec_path='.local/sample-case.json')
        absolute = self.check(spec_path=self.path)
        self.assertEqual(result['spec_sha256'], absolute['spec_sha256'])

    def test_parse_is_bounded_and_does_not_echo_malformed_contents(self):
        for raw in (b'x'*32769, b'{"format":1,"format":2}', b'{"format":NaN}', b'[]', b'\xffprivate-marker'):
            self.path.write_bytes(raw); before = self.files_state()
            result = inspect(self.root, spec_path=self.path, clock=lambda:self.now)
            self.assertFalse(result['ok']); self.assertFalse(result['spec_validated'])
            self.assertEqual(self.files_state(), before); self.assertNotIn('private-marker', json.dumps(result))

    def test_original_owner_must_match_all_four_identifiers(self):
        original = deepcopy(self.spec)
        for key in ('app_id','tenant_key','user_id','chat_id'):
            self.spec = deepcopy(original); self.spec['owner'][key] = 'other'; self.write_spec()
            self.check('POE_VIDEO_SAMPLE_OWNER_CHANGED')

    def test_missing_business_database_is_not_initialized(self):
        database = self.root/'.local/state.sqlite3'
        original = database.read_bytes(); database.unlink()
        try: self.check('ATTACHMENT_STORE_PATH_REJECTED')
        finally: database.write_bytes(original)

    def test_existing_pending_work_is_observed_without_cancelling_it(self):
        with self.store.transaction() as c:
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      ('1'*32, self.owner.key(), 'NEEDS_REVIEW', '{}', 50))
        self.check('POE_VIDEO_SAMPLE_REQUIRES_IDLE')

    def test_existing_pending_intake_is_not_replaced_by_preflight(self):
        self.initialize()
        with self.store.transaction() as c:
            self.records.insert(c, 'intake', build_intake_record(self.owner, self.spec['intake']))
        self.check('POE_VIDEO_INTAKE_PENDING')

    def test_closed_case_identifiers_cannot_be_reused(self):
        self.initialize()
        with self.store.transaction() as c:
            intake = self.records.insert(c, 'intake', build_intake_record(self.owner, self.spec['intake']))
            self.records.update(c, 'intake', intake, state='CANCELLED', updated=150)
        self.check('POE_VIDEO_SAMPLE_ALREADY_REGISTERED')

    def test_video_namespace_is_validated_when_already_initialized(self):
        self.initialize(); result = self.check()
        self.assertTrue(result['video_namespace_initialized'])

    def test_no_other_browser_can_replace_the_selected_instance(self):
        self.spec['browser_instance'] = str(uuid.uuid4()); self.write_spec()
        result = self.check('DEV_INSTANCE_NOT_RECENT'); self.assertFalse(result['control_ready'])

    def test_deployment_and_permission_gaps_remain_independent_of_case_validity(self):
        self.report['background_version'] = '0.6.44'; self.poll()
        self.check('DEBUG_VERSION_MISMATCH')
        self.report['background_version'] = '0.6.46'; self.report['poe_permission'] = False; self.poll()
        result = self.check('DEV_POE_PERMISSION_REQUIRED'); self.assertFalse(result['cost_checked'])

    def test_existing_control_session_is_not_taken_or_replaced(self):
        self.control.session(self.instance, 1)
        self.check('DEBUG_SESSION_IN_USE')

    def changed_while_cost_checked(self, change, code):
        with patch('bridge.poe_video_sample_preflight.require_intake_cost_bound', side_effect=lambda *a,**kw:change()):
            result = inspect(self.root, spec_path=self.path, clock=lambda:self.now)
        self.assertEqual(result['code'], code); self.assertFalse(result['submission_permitted'])
        self.assertFalse(result['intake_registered']); self.assertFalse(result['grant_created'])

    def test_expiry_during_inspection_stops_without_extending_it(self):
        self.changed_while_cost_checked(lambda:setattr(self,'now',201), 'POE_VIDEO_INTAKE_EXPIRED')
        self.assertEqual(json.loads(self.path.read_text(encoding='utf-8'))['intake']['expires'], 200)

    def test_source_change_during_inspection_stops_without_mutating_state(self):
        self.changed_while_cost_checked(lambda:(self.root/'extension/background.js').write_text('# Changed.\n'),
                                       'POE_VIDEO_FIRST_SAMPLE_SOURCE_CHANGED')

    def test_case_replacement_during_inspection_is_not_a_fresh_permission(self):
        def change():
            self.spec['intake']['question'] = '另一合成问题'; self.write_spec()
        self.changed_while_cost_checked(change, 'POE_VIDEO_SAMPLE_CASE_CHANGED')

    def test_owner_change_during_inspection_stops(self):
        def change():
            with self.store.transaction() as c: c.execute("UPDATE principals SET chat_id='other_chat'")
        self.changed_while_cost_checked(change, 'POE_VIDEO_SAMPLE_OWNER_CHANGED')

    def test_all_sqlite_connections_are_read_only_and_no_credentials_are_read(self):
        (self.root/'.local/access.json').write_bytes(b'not parsed credentials')
        connect = sqlite3.connect; paths = []; trace = []
        def tracked(path, *args, **kwargs):
            paths.append(path); connection = connect(path, *args, **kwargs)
            connection.set_trace_callback(trace.append); return connection
        with patch('sqlite3.connect', side_effect=tracked), patch('bridge.config.load_config') as config:
            self.check()
        config.assert_not_called()
        self.assertTrue(paths); self.assertTrue(all(path.endswith('?mode=ro') for path in paths))
        self.assertIn('PRAGMA query_only=ON', trace)
        self.assertFalse(any(s.split()[0].upper() in ('INSERT','UPDATE','DELETE','CREATE','ALTER','REPLACE') for s in trace))

    def test_cli_exposes_no_generate_skip_proof_or_secret_argument(self):
        for extra in ('--generate','--skip-preflight','--cost-verified','--completion-verified','--secret'):
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as error:
                main(['--root', str(self.root), '--spec', str(self.path), extra])
            self.assertEqual(error.exception.code, 2)

    def test_cli_process_prints_fixed_blocker_and_leaves_temp_state_unchanged(self):
        self.now = time.time(); self.poll()
        self.spec['intake'].update(created=self.now-1, expires=self.now+300); self.write_spec()
        before = self.files_state()
        result = subprocess.run([sys.executable,'-X','utf8','-W','error::ResourceWarning','-m',
            'bridge.poe_video_sample_preflight','--root',str(self.root),'--spec',str(self.path)],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=30,
            creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        self.assertEqual(result.returncode, 3, result.stderr); self.assertEqual(result.stderr, '')
        value = json.loads(result.stdout); self.assertEqual(value['code'], 'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertFalse(value['submission_permitted']); self.assertEqual(self.files_state(), before)


if __name__ == '__main__': unittest.main()
