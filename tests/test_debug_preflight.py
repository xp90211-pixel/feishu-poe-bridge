import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from bridge.debug_preflight import automation_capability, automation_preflight
from bridge.domain import BridgeError
from bridge.extension_debug import main
from bridge.extension_dev import DevStore
from bridge.poe_channels import channel


class DebugPreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'extension').mkdir()
        (self.root / 'extension/manifest.json').write_text('{"version":"0.6.26"}', encoding='utf-8')
        self.now = 2000.0
        self.instance, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.store = DevStore(self.root, clock=lambda: self.now)
        self.state = dict(manifest_version='0.6.26', background_version='0.6.26', control_version=1,
                          poe_permission=True, business_busy=False, owner_state='stopped', owner_code='NOT_CONNECTED')

    def poll(self):
        self.store.poll(self.instance, self.boot, 'a' * 32, self.state)

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes()
                for p in self.root.rglob('*') if p.is_file()}

    def preflight(self, workload='text', instance=True):
        before = self.snapshot()
        result = automation_preflight(self.root, workload=workload,
                                      instance=self.instance if instance else None, clock=lambda: self.now)
        self.assertEqual(self.snapshot(), before)
        self.assertTrue(result['read_only'])
        self.assertFalse(result['connection_verified'])
        self.assertFalse(result['business_e2e_verified'])
        self.assertFalse(result['manual_fallback'])
        return result

    def test_attachment_requires_instance_before_any_database_is_created(self):
        for workload in ('txt', 'pdf'):
            with self.subTest(workload=workload):
                result = self.preflight(workload, instance=False)
                self.assertEqual(result['code'], 'DEBUG_INSTANCE_REQUIRED')
                self.assertFalse(result['ok'])
                self.assertTrue(result['capability']['automatic_start_supported'])
                self.assertEqual(result['next_action'], 'KEEP_LOCAL_CHECKS_ONLY')
                self.assertFalse((self.root / '.local').exists())

    def test_attachment_permission_failure_does_not_fall_back_to_manual(self):
        self.state['control_version'] = 3
        self.state['poe_permission'] = False
        self.poll()
        result = self.preflight('pdf')
        self.assertEqual(result['code'], 'DEV_POE_PERMISSION_REQUIRED')
        self.assertFalse(result['manual_fallback'])

    def test_txt_and_pdf_require_control_three(self):
        for workload in ('txt', 'pdf'):
            for version in (1, 2, 3):
                self.state['control_version'] = version
                self.poll()
                result = self.preflight(workload)
                with self.subTest(workload=workload, version=version):
                    self.assertEqual(result['code'], 'DEBUG_CONTROL_PREFLIGHT_READY' if version == 3 else 'DEV_CONTROL_UPGRADE_REQUIRED')
                    self.assertEqual(result['capability']['native_action'], f'connect-{workload}-attachment')
                    self.assertFalse(result['connection_verified'])

    def test_missing_fixed_action_remains_a_capability_gap(self):
        with patch('bridge.debug_preflight.ACTIONS', ('probe',)):
            result = self.preflight('pdf', instance=False)
        self.assertEqual(result['code'], 'DEBUG_AUTOSTART_UNAVAILABLE')
        self.assertFalse((self.root / '.local').exists())

    def test_idle_supported_attachment_refresh_requires_control_five_without_starting_anything(self):
        for workload in ('txt-refresh', 'pdf-refresh', 'png-refresh'):
            for version in (3, 4, 5):
                with self.subTest(workload=workload, version=version):
                    self.state['control_version'] = version
                    self.poll()
                    result = self.preflight(workload)
                    self.assertEqual(result['code'], 'DEBUG_CONTROL_PREFLIGHT_READY' if version == 5 else 'DEV_CONTROL_UPGRADE_REQUIRED')
                    self.assertEqual(result['capability']['native_action'], 'inspect-attachment-refresh')
                    self.assertFalse(result['business_e2e_verified'])
                    if version == 5:
                        self.assertEqual(result['next_action'], 'VALIDATE_IDLE_'+workload[:3].upper()+'_REFRESH_AND_FULL_REGRESSION')

    def test_pdf_refresh_checks_capability_instance_and_permission_before_any_business_work(self):
        with patch('bridge.debug_preflight.ACTIONS', ('probe',)):
            self.assertEqual(self.preflight('pdf-refresh', instance=False)['code'], 'DEBUG_AUTOSTART_UNAVAILABLE')
        self.assertEqual(self.preflight('pdf-refresh', instance=False)['code'], 'DEBUG_INSTANCE_REQUIRED')
        self.state.update(control_version=5, poe_permission=False)
        self.poll()
        self.assertEqual(self.preflight('pdf-refresh')['code'], 'DEV_POE_PERMISSION_REQUIRED')

    def test_missing_workload_is_not_implicitly_text(self):
        self.assertEqual(self.preflight(None)['code'], 'DEBUG_WORKLOAD_REQUIRED')

    def test_control_six_preserves_existing_text_attachment_and_refresh_preflights(self):
        self.state['control_version']=6;self.poll()
        for workload in ('text','png','txt','pdf','txt-refresh','pdf-refresh','png-refresh'):
            with self.subTest(workload=workload):
                result=self.preflight(workload)
                self.assertEqual(result['code'],'DEBUG_CONTROL_PREFLIGHT_READY')
                self.assertFalse(result['business_e2e_verified'])
        self.assertEqual(self.preflight('video')['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE')

    def test_video_requires_instance_before_state_access_and_never_uses_text_channel(self):
        with patch('bridge.debug_preflight.sqlite3.connect') as connect, \
                patch('bridge.debug_preflight.channel') as text_channel:
            result = automation_preflight(self.root, workload='video',
                                          bot_id='Gemini-Omni-1.1-Flash')
        connect.assert_not_called()
        text_channel.assert_not_called()
        self.assertFalse((self.root / '.local').exists())
        self.assertEqual(result['code'], 'DEBUG_INSTANCE_REQUIRED')
        self.assertFalse(result['ok'])
        self.assertFalse(result['manual_fallback'])
        self.assertFalse(result['video_preflight']['submission_permitted'])
        self.assertFalse(result['video_preflight']['cost_bound_verified'])
        self.assertFalse(result['video_preflight']['completion_profile_verified'])

    def test_unregistered_similarly_named_action_does_not_enable_video(self):
        self.state['control_version'] = 5
        self.poll()
        with patch('bridge.debug_preflight.ACTIONS', ('probe', 'connect-owner-text', 'connect-video')):
            result = self.preflight('video')
            capability = automation_capability('video')
        self.assertEqual(result['code'], 'DEBUG_AUTOSTART_UNAVAILABLE')
        self.assertFalse(capability['automatic_start_supported'])
        self.assertIsNone(capability['native_action'])
        self.assertEqual(capability['required_capability'], 'poe_video_link_v1')
        self.assertEqual(result['next_action'], 'KEEP_LOCAL_CHECKS_ONLY')

    def test_video_cli_gap_is_structured_and_does_not_enter_a_debug_cycle(self):
        output = io.StringIO()
        with patch('bridge.extension_debug.run_cycle') as cycle, contextlib.redirect_stdout(output):
            code = main(['--mode', 'preflight', '--workload', 'video',
                         '--bot-id', 'Gemini-Omni-1.1-Flash'])
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output.getvalue())['code'], 'DEBUG_INSTANCE_REQUIRED')
        cycle.assert_not_called()
        with self.assertRaisesRegex(BridgeError, 'POE_TEXT_BOT_UNAVAILABLE'):
            channel('Gemini-Omni-1.1-Flash')

    def test_text_requires_explicit_instance_and_does_not_pick_another_profile(self):
        self.poll()
        self.assertEqual(self.preflight(instance=False)['code'], 'DEBUG_INSTANCE_REQUIRED')
        self.instance = str(uuid.uuid4())
        self.assertEqual(self.preflight()['code'], 'DEV_INSTANCE_NOT_RECENT')

    def test_missing_control_database_is_not_created(self):
        self.assertEqual(self.preflight()['code'], 'DEBUG_NATIVE_STATE_UNAVAILABLE')
        self.assertFalse((self.root / '.local').exists())

    def test_text_snapshot_ready_has_no_business_success_or_runtime_writes(self):
        self.poll()
        (self.root / '.local/state.sqlite3').write_bytes(b'not a database; must never be opened')
        (self.root / '.local/access.json').write_bytes(b'not JSON; no credentials are needed')
        result = self.preflight()
        self.assertEqual(result['code'], 'DEBUG_CONTROL_PREFLIGHT_READY')
        self.assertTrue(result['ok'])
        self.assertTrue(result['control_ready'])
        self.assertEqual(result['capability']['native_action'], 'connect-owner-text')

    def test_stale_and_future_heartbeat_are_not_ready(self):
        self.poll()
        for now in (2091.0, 1994.0):
            self.now = now
            self.assertEqual(self.preflight()['code'], 'DEV_INSTANCE_NOT_RECENT')

    def test_loaded_version_and_source_version_must_match(self):
        for field in ('manifest_version', 'background_version'):
            self.state[field] = '0.6.25'
            self.poll()
            self.assertEqual(self.preflight()['code'], 'DEBUG_VERSION_MISMATCH')
            self.state[field] = '0.6.26'

    def test_missing_permission_does_not_try_to_request_it(self):
        self.state['poe_permission'] = False
        self.poll()
        self.assertEqual(self.preflight()['code'], 'DEV_POE_PERMISSION_REQUIRED')

    def test_business_owner_and_another_developer_session_are_preserved(self):
        for field, value in (('business_busy', True), ('owner_state', 'ready')):
            prior = self.state[field]
            self.state[field] = value
            self.poll()
            self.assertEqual(self.preflight()['code'], 'DEBUG_BUSINESS_BUSY')
            self.state[field] = prior
        self.poll()
        self.store.session(self.instance, 5)
        self.assertEqual(self.preflight()['code'], 'DEBUG_SESSION_IN_USE')

    def test_expired_dispatched_command_is_not_replayed_or_cleared(self):
        self.poll()
        self.store.session(self.instance, 1)
        command_id = self.store.enqueue(self.instance, 'probe', {}, ttl=1)
        self.poll()  # Deliver without acknowledging it.
        self.now += 61
        self.poll()
        result = self.preflight()
        self.assertEqual(result['code'], 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
        self.assertEqual(self.store.result(command_id)['state'], 'UNKNOWN')

    def test_bad_native_report_is_not_a_ready_control(self):
        self.poll()
        with self.store.db() as connection:
            connection.execute('UPDATE clients SET report=?', ('{not-json',))
        self.assertEqual(self.preflight()['code'], 'DEBUG_PREFLIGHT_LOCAL_ERROR')

    def test_unknown_control_protocol_is_rejected_without_schema_changes(self):
        self.state['control_version'] = 99
        self.poll()
        self.assertEqual(self.preflight()['code'], 'DEV_INVALID_REQUEST')

    def test_cli_preflight_outputs_failure_without_invoking_debug_cycle(self):
        output = io.StringIO()
        with patch('bridge.extension_debug.run_cycle') as cycle, contextlib.redirect_stdout(output):
            code = main(['--mode', 'preflight', '--workload', 'pdf'])
        self.assertEqual(code, 3)
        self.assertEqual(json.loads(output.getvalue())['code'], 'DEBUG_INSTANCE_REQUIRED')
        cycle.assert_not_called()

    def test_png_control_needs_version_two_and_never_claims_business_success(self):
        self.poll()
        self.assertEqual(self.preflight('png')['code'], 'DEV_CONTROL_UPGRADE_REQUIRED')
        self.state['control_version'] = 2
        self.poll()
        result = self.preflight('png')
        self.assertEqual(result['code'], 'DEBUG_CONTROL_PREFLIGHT_READY')
        self.assertEqual(result['capability']['native_action'], 'connect-png-attachment')
        self.assertFalse(result['business_e2e_verified'])

    def test_cli_does_not_silently_ignore_a_page_or_full_regression_request(self):
        for arguments in (['--tab-id', '17'], ['--url', 'https://poe.com/GPT-5.4-Nano'], ['--full']):
            with patch('bridge.extension_debug.run_cycle') as cycle, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--mode', 'preflight', '--workload', 'png', *arguments]), 2)
            cycle.assert_not_called()


if __name__ == '__main__':
    unittest.main()
