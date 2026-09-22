import contextlib
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid

from bridge.debug_preflight import automation_capability, automation_preflight, require_automatic_start
from bridge.domain import BridgeError
from bridge.extension_debug import main
from bridge.extension_dev import DevStore
from bridge.poe_video_request import BOT_ID


class VideoPreflightTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root/'extension').mkdir()
        (self.root/'extension/manifest.json').write_text('{"version":"0.6.45"}', encoding='utf-8')
        self.now = 2000.0
        self.instance, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.store = DevStore(self.root, clock=lambda: self.now)
        self.state = dict(manifest_version='0.6.45', background_version='0.6.45', control_version=6,
                          poe_permission=True, business_busy=False, owner_state='stopped', owner_code='NOT_CONNECTED')

    def poll(self):
        self.store.poll(self.instance, self.boot, 'a'*32, self.state)

    def snapshot(self):
        return {p.relative_to(self.root).as_posix(): p.read_bytes() for p in self.root.rglob('*') if p.is_file()}

    def check(self, code, **kwargs):
        before = self.snapshot()
        result = automation_preflight(self.root, workload='video',
                                      **({'instance': self.instance, 'clock': lambda: self.now} | kwargs))
        self.assertEqual(result['code'], code)
        self.assertEqual(before, self.snapshot())
        for key in ('ok', 'connection_verified', 'business_e2e_verified', 'manual_fallback'):
            self.assertFalse(result[key], key)
        self.assertTrue(result['read_only'])
        self.assertEqual(result['next_action'], 'KEEP_LOCAL_CHECKS_ONLY')
        self.assertFalse(result['capability']['automatic_start_supported'])
        video = result['video_preflight']
        self.assertTrue(video['implemented'])
        self.assertTrue(video['completion_transaction_implemented'])
        for key in ('cost_bound_verified', 'completion_profile_verified', 'submission_permitted',
                    'page_checked', 'grant_checked', 'full_regression_verified'):
            self.assertFalse(video[key], key)
        for gap in ('POE_VIDEO_COST_BOUND_UNAVAILABLE', 'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED'):
            self.assertIn(gap, video['blockers'])
        return result

    def update(self, sql, args):
        with self.store.db() as c:
            c.execute(sql, args)

    def test_registered_control_is_described_without_advertising_automatic_generation(self):
        capability = automation_capability('video')
        self.assertTrue(capability['fixed_start_registered'])
        self.assertEqual(capability['native_action'], 'connect-owner-video')
        self.assertEqual(capability['required_control_version'], 6)
        self.assertEqual(capability['code'], 'DEBUG_VIDEO_PREREQUISITES_UNAVAILABLE')
        with self.assertRaisesRegex(BridgeError, 'DEBUG_VIDEO_PREREQUISITES_UNAVAILABLE'):
            require_automatic_start('video')

    def test_missing_fixed_command_stops_before_any_state_access(self):
        with patch('bridge.debug_preflight.ACTIONS', ('probe', 'connect-video')), \
                patch('bridge.poe_video_preflight.sqlite3.connect') as connect:
            self.check('DEBUG_AUTOSTART_UNAVAILABLE', instance=None)
        connect.assert_not_called()
        self.assertFalse((self.root/'.local').exists())

    def test_explicit_instance_required_without_creating_control_or_business_database(self):
        for instance in (None, '', 'automatic', 'not-a-uuid'):
            with self.subTest(instance=instance):
                self.check('DEBUG_INSTANCE_REQUIRED', instance=instance)
        self.assertFalse((self.root/'.local').exists())

    def test_missing_database_is_not_initialized(self):
        self.check('DEBUG_NATIVE_STATE_UNAVAILABLE')
        self.assertFalse((self.root/'.local').exists())

    def test_only_omni_is_accepted_and_it_does_not_enter_text_channel_validation(self):
        self.poll()
        with patch('bridge.debug_preflight.channel', side_effect=AssertionError('text path')):
            self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE', bot_id=BOT_ID)
            self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')
            for bot in ('GPT-5.4-Nano', 'Grok-4.6', '', BOT_ID.lower()):
                with self.subTest(bot=bot):
                    self.check('POE_VIDEO_BOT_UNAVAILABLE', bot_id=bot)

    def test_matching_control_snapshot_still_reports_cost_and_completion_gaps(self):
        self.poll()
        result = self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertTrue(result['instance_checked'])
        self.assertTrue(result['control_ready'])
        self.assertEqual(result['video_preflight']['control_code'], 'DEBUG_CONTROL_PREFLIGHT_READY')
        self.assertEqual(len(result['video_preflight']['blockers']), 2)
        self.assertEqual(result['expected_version'], '0.6.45')

    def test_selected_instance_is_not_replaced_by_another_idle_client(self):
        self.poll()
        self.check('DEV_INSTANCE_NOT_RECENT', instance=str(uuid.uuid4()))

    def test_loaded_source_and_background_versions_must_match(self):
        for field in ('manifest_version', 'background_version'):
            with self.subTest(field=field):
                self.state[field] = '0.6.44'; self.poll()
                result = self.check('DEBUG_VERSION_MISMATCH')
                self.assertFalse(result['control_ready'])
                self.assertEqual(result['video_preflight']['blockers'][0], 'DEBUG_VERSION_MISMATCH')
                self.state[field] = '0.6.45'

    def test_source_version_is_validated_without_reloading_extension(self):
        self.poll()
        for content, code in (('{"version":"newest"}', 'DEBUG_INVALID_VERSION'), ('{}', 'DEBUG_PREFLIGHT_LOCAL_ERROR')):
            (self.root/'extension/manifest.json').write_text(content, encoding='utf-8')
            self.check(code)

    def test_exact_control_six_is_required(self):
        # Control 7 is a valid general report, but it does not satisfy this
        # video-specific control-6 gate or establish cost/completion evidence.
        for version, code in (
            (1, 'DEV_CONTROL_UPGRADE_REQUIRED'),
            (5, 'DEV_CONTROL_UPGRADE_REQUIRED'),
            (6, 'POE_VIDEO_COST_BOUND_UNAVAILABLE'),
            (7, 'DEV_CONTROL_UPGRADE_REQUIRED'),
            (8, 'DEV_INVALID_REQUEST'),
            (True, 'DEV_INVALID_REQUEST'),
            ('6', 'DEV_INVALID_REQUEST'),
        ):
            with self.subTest(version=version):
                self.state['control_version'] = version; self.poll()
                self.check(code)

    def test_unavailable_cost_verifier_cannot_be_replaced_by_a_readiness_flag(self):
        self.poll()
        with patch('bridge.poe_video_service.require_video_cost_bound') as verifier:
            self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')
        verifier.assert_not_called()  # There is no request/grant to evaluate at this stage.
        for field in ('cost_bound_verified', 'completion_profile_verified', 'submission_permitted'):
            self.state[field] = True; self.poll()
            self.check('DEV_INVALID_REQUEST')
            del self.state[field]

    def test_report_is_bounded_and_rejects_duplicate_keys_and_nonfinite_values(self):
        self.poll()
        for raw, code in (
            ('x'*32769, 'DEBUG_NATIVE_STATE_INVALID'),
            ('{"control_version":6,"control_version":6}', 'POE_VIDEO_NATIVE_JSON_INVALID'),
            ('{"control_version":NaN}', 'POE_VIDEO_NATIVE_JSON_INVALID'),
            ('{"control_version":Infinity}', 'POE_VIDEO_NATIVE_JSON_INVALID'),
            ('[]', 'POE_VIDEO_NATIVE_FRAME_INVALID'),
            ('secret-response-not-json', 'POE_VIDEO_NATIVE_JSON_INVALID'),
        ):
            with self.subTest(code=code):
                self.update('UPDATE clients SET report=?', (raw,))
                result = self.check(code)
                self.assertNotIn('secret-response', json.dumps(result))

    def test_heartbeat_cannot_be_future_stale_or_malformed(self):
        self.poll()
        for seen in (self.now+0.001, self.now-90.001, 'not-time', float('inf')):
            self.update('UPDATE clients SET seen=?', (seen,))
            self.check('DEV_INSTANCE_NOT_RECENT')
        for seen in (self.now, self.now-90):
            self.update('UPDATE clients SET seen=?', (seen,))
            self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')

    def test_clock_is_finite_nonnegative_and_not_bool(self):
        self.poll()
        for now in (float('nan'), float('inf'), -1, True, 2**53, '2000'):
            with self.subTest(now=now):
                self.check('POE_VIDEO_CLOCK_INVALID', clock=lambda: now)

    def test_invalid_client_identity_does_not_become_verified(self):
        self.poll()
        for field, value in (('boot_id', 'wrong'), ('extension_id', 'z'*32)):
            with self.subTest(field=field):
                self.poll(); self.update('UPDATE clients SET '+field+'=?', (value,))
                result = self.check('DEBUG_NATIVE_STATE_INVALID')
                self.assertFalse(result['instance_checked'])

    def test_permission_is_observed_and_not_requested(self):
        self.state['poe_permission'] = False; self.poll()
        self.check('DEV_POE_PERMISSION_REQUIRED')

    def test_busy_owner_or_executor_cannot_be_stopped_by_preflight(self):
        for field, value in (('business_busy', True), ('owner_state', 'ready'), ('owner_state', 'failed')):
            prior = self.state[field]
            self.state[field] = value; self.poll()
            self.check('DEBUG_BUSINESS_BUSY')
            self.state[field] = prior

    def test_developer_session_is_not_taken_or_expired(self):
        self.poll(); self.store.session(self.instance, 5)
        self.check('DEBUG_SESSION_IN_USE')
        self.update('UPDATE sessions SET expires=?', (self.now,))
        self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')

    def test_bad_session_expiry_is_not_treated_as_idle(self):
        self.poll(); self.store.session(self.instance, 5)
        for expiry in ('unknown', float('inf'), -1, 2**53):
            self.update('UPDATE sessions SET expires=?', (expiry,))
            self.check('DEBUG_NATIVE_STATE_INVALID')

    def test_expired_unknown_command_is_preserved_and_never_replayed(self):
        self.poll(); self.store.session(self.instance, 1)
        command = self.store.enqueue(self.instance, 'probe', {}, ttl=1)
        self.poll(); self.now += 61; self.poll()
        self.check('DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
        self.assertEqual(self.store.result(command)['state'], 'UNKNOWN')

    def test_other_instances_unknown_command_is_not_selected_or_modified(self):
        self.poll(); self.store.session(self.instance, 1)
        command = self.store.enqueue(self.instance, 'probe', {}, ttl=1)
        self.poll(); self.now += 61; self.poll()
        self.instance, self.boot = str(uuid.uuid4()), str(uuid.uuid4()); self.poll()
        self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertEqual(self.store.result(command)['state'], 'UNKNOWN')

    def test_only_existing_control_is_opened_in_query_only_mode(self):
        self.poll()
        for file in ('state.sqlite3', 'access.json', 'poe-video.json'):
            (self.root/'.local'/file).write_bytes(b'deliberately not valid state or credentials')
        original = sqlite3.connect
        calls, trace = [], []
        def tracked(path, **kwargs):
            calls.append((path, kwargs))
            connection = original(path, **kwargs)
            connection.set_trace_callback(trace.append)
            return connection
        with patch('bridge.poe_video_preflight.sqlite3.connect', side_effect=tracked):
            self.check('POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0][0].endswith('/control.sqlite3?mode=ro'))
        self.assertTrue(calls[0][1]['uri'])
        self.assertIn('PRAGMA query_only=ON', trace)
        self.assertFalse(any(statement.split()[0].upper() in ('INSERT','UPDATE','DELETE','CREATE','ALTER') for statement in trace))

    def test_replaced_control_path_is_not_a_ready_snapshot(self):
        self.poll()
        with patch('bridge.poe_video_preflight.AttachmentStore7._path_signature', side_effect=[('before',), ('after',)]):
            self.check('DEBUG_NATIVE_STATE_CHANGED')

    def test_cli_has_no_page_or_grant_inputs_and_does_not_start_a_cycle(self):
        for extra in (['--tab-id', '42'], ['--full'], ['--task-id', 'a'*32], ['--url', 'https://poe.com/'+BOT_ID]):
            with patch('bridge.extension_debug.run_cycle') as cycle, contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(['--mode','preflight','--workload','video',*extra]), 2)
            cycle.assert_not_called()
        output = io.StringIO()
        with patch('bridge.extension_debug.run_cycle') as cycle, contextlib.redirect_stdout(output):
            self.assertEqual(main(['--mode','preflight','--workload','video','--bot-id',BOT_ID]), 3)
        cycle.assert_not_called()
        self.assertEqual(json.loads(output.getvalue())['code'], 'DEBUG_INSTANCE_REQUIRED')


if __name__ == '__main__':
    unittest.main()
