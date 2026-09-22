import contextlib
import io
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import uuid

from bridge.domain import BridgeError
from bridge.extension_debug import ControlLease, check_commands, run_cycle
from bridge.extension_dev import DevStore
from bridge.lock import ProcessLock


class ExtensionDebugTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        (self.root / 'extension').mkdir()
        (self.root / 'extension/manifest.json').write_text('{"version":"0.6.25"}', encoding='utf-8')
        self.now = 2000.0
        self.store = DevStore(self.root, clock=lambda: self.now)
        self.instance, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.report = dict(manifest_version='0.6.25', background_version='0.6.25', control_version=1,
                           poe_permission=True, business_busy=False, owner_state='stopped', owner_code='NOT_CONNECTED')
        self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        self.business = self.root / '.local/state.sqlite3'
        self.business.write_bytes(b'original business database is not part of developer control')
        self.original_business = self.business.read_bytes()
        self.operations = []

    def advance(self, seconds, *, revive=True, wrong_version=False):
        self.now += seconds
        reply = self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        command = reply['command']
        if command is None:
            return
        self.operations.append(command['action'])
        code = {'reload': 'DEV_RELOAD_READY', 'probe': 'DEV_PROBE_OK',
                'connect-owner-text': 'POE_TEXT_READY', **{f'connect-{fmt}-attachment': 'ATTACHMENT_ACCEPTANCE_RUNNING' for fmt in ('png', 'txt', 'pdf')}}[command['action']]
        self.store.ack(self.instance, self.boot, 'a' * 32, command['id'], {'ok': True, 'code': code})
        if command['action'] == 'connect-owner-text':
            self.report.update(owner_state='ready', owner_code='POE_TEXT_READY', business_busy=True)
            self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        if command['action'] == 'reload' and revive:
            self.boot = str(uuid.uuid4())
            if wrong_version:
                self.report['background_version'] = '0.6.24'
            self.store.poll(self.instance, self.boot, 'a' * 32, self.report)

    def run_debug(self, **kwargs):
        with patch('bridge.extension_debug.check_commands', return_value=[('check', ['fixed-local-check'])]), \
                contextlib.redirect_stdout(io.StringIO()):
            report = run_cycle(self.root, store=self.store, runner=kwargs.pop('runner', lambda *args: 0),
                               pause=kwargs.pop('pause', self.advance), monotonic=lambda: self.now, wait=2, **kwargs)
        self.assertEqual(self.business.read_bytes(), self.original_business)
        self.assertFalse(report['business_e2e_verified'])
        self.assertFalse(report['automatic_retry'])
        self.assertEqual(json.loads(Path(report['report_path']).read_text(encoding='utf-8')), report)
        return report

    def test_default_checks_only_never_create_session_or_command(self):
        report = self.run_debug()
        self.assertTrue(report['ok'])
        self.assertTrue(report['checks_passed'])
        self.assertEqual(report['native_commands'], [])
        with self.store.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 0)

    def test_attachment_local_checks_do_not_start_business_even_when_command_exists(self):
        report = self.run_debug(workload='pdf')
        self.assertTrue(report['ok'])
        self.assertTrue(report['checks_passed'])
        self.assertTrue(report['automation_capability']['automatic_start_supported'])
        self.assertEqual(report['native_commands'], [])

    def test_attachment_cannot_start_through_text_before_any_test_session_or_command(self):
        calls = []
        for workload in ('txt', 'pdf', 'png', 'video'):
            with self.subTest(workload=workload):
                with self.assertRaisesRegex(BridgeError, 'DEBUG_WORKLOAD_MISMATCH'):
                    self.run_debug(mode='connect-text', workload=workload, instance=self.instance,
                                   runner=lambda *args: calls.append(args))
        self.assertEqual(calls, [])
        self.assertFalse((self.root / '.local/extension-debug-runs').exists())
        with self.store.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 0)

    def test_png_code_can_still_be_probed_and_reloaded_without_starting_an_attachment(self):
        for mode in ('probe', 'reload'):
            with self.subTest(mode=mode):
                report = self.run_debug(mode=mode, workload='png', instance=self.instance)
                self.assertTrue(report['ok'])
                self.assertTrue(report['automation_capability']['automatic_start_supported'])
                self.assertFalse(report['connection_verified'])
        self.assertEqual(self.operations, ['probe', 'probe', 'reload'])

    def test_png_wrapper_records_exact_command_and_only_acknowledges_start(self):
        self.report['control_version'] = 2
        self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        target = dict(tab_id=17, url='https://poe.com/GPT-5.4-Nano',
                      task_id='a' * 32, case_id='b' * 32, case_sha256='c' * 64)
        with patch('bridge.attachment_start_target.inspect_attachment_start_target',
                   return_value={'ok': True, 'code': 'ATTACHMENT_START_TARGET_READY', 'target': target}) as inspect:
            report = self.run_debug(mode='connect-png', workload='png', instance=self.instance, **target)
        self.assertEqual(inspect.call_count, 2)
        self.assertEqual(self.operations, ['probe', 'connect-png-attachment'])
        self.assertEqual(report['native_commands'][-1]['params'], target)
        self.assertEqual(report['code'], 'DEBUG_PNG_START_ACKNOWLEDGED')
        self.assertTrue(report['attachment_start_acknowledged'])
        self.assertFalse(report['connection_verified'])
        self.assertTrue(report['session_closed'])

    def test_png_target_failure_never_opens_developer_session(self):
        with patch('bridge.attachment_start_target.inspect_attachment_start_target',
                   side_effect=BridgeError('ATTACHMENT_START_REVIEW_REQUIRED')):
            report = self.run_debug(mode='connect-png', workload='png', instance=self.instance,
                tab_id=17, url='https://poe.com/GPT-5.4-Nano', task_id='a' * 32, case_id='b' * 32, case_sha256='c' * 64)
        self.assertEqual(report['code'], 'ATTACHMENT_START_REVIEW_REQUIRED')
        self.assertEqual(report['native_commands'], [])
        self.assertFalse(self.store.status()[0]['session_active'])

    def test_txt_pdf_wrappers_keep_the_fixed_format_and_report_only_start_ack(self):
        self.report['control_version'] = 3
        self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        for fmt, profile, task in (('txt', 'txt_v1', 'd'), ('pdf', 'pdf_single_v1', 'e')):
            target = dict(tab_id=17, url='https://poe.com/GPT-5.4-Nano', task_id=task * 32,
                          case_id='b' * 32, case_sha256='c' * 64)
            with self.subTest(fmt=fmt), patch('bridge.attachment_start_target.inspect_attachment_start_target',
                    return_value={'ok': True, 'code': 'ATTACHMENT_START_TARGET_READY', 'target': target}) as inspect:
                report = self.run_debug(mode=f'connect-{fmt}', workload=fmt, instance=self.instance, **target)
                self.assertEqual(inspect.call_count, 2)
                for call in inspect.call_args_list:
                    self.assertEqual(call.args[1:], (target, profile))
                self.assertEqual(report['code'], f'DEBUG_{fmt.upper()}_START_ACKNOWLEDGED')
                self.assertEqual(report['native_commands'][-1]['action'], f'connect-{fmt}-attachment')
                self.assertEqual(report['native_commands'][-1]['params'], target)
                self.assertTrue(report['attachment_start_acknowledged'])
                self.assertTrue(report['session_closed'])
                self.assertFalse(report['connection_verified'])

    def test_format_mismatch_is_rejected_before_checks_and_session(self):
        for fmt in ('txt', 'pdf', 'png'):
            with self.subTest(fmt=fmt), self.assertRaisesRegex(BridgeError, 'DEBUG_WORKLOAD_MISMATCH'):
                self.run_debug(mode=f'connect-{fmt}', workload='text', instance=self.instance,
                    tab_id=17, url='https://poe.com/GPT-5.4-Nano', task_id='a'*32, case_id='b'*32, case_sha256='c'*64)
        self.assertEqual(self.operations, [])
        self.assertFalse(self.store.status()[0]['session_active'])

    def test_failed_test_stops_before_any_native_operation(self):
        report = self.run_debug(mode='reload', instance=self.instance, runner=lambda *args: 1)
        self.assertEqual(report['code'], 'DEBUG_CHECK_FAILED')
        self.assertEqual(report['steps'][0]['state'], 'FAILED')
        self.assertEqual(report['native_commands'], [])
        self.assertFalse(self.store.status()[0]['session_active'])

    def test_source_change_during_checks_prevents_reload(self):
        def changing_runner(*args):
            (self.root / 'extension/changed.js').write_text('code changed after the checks started', encoding='utf-8')
            return 0
        report = self.run_debug(mode='reload', instance=self.instance, runner=changing_runner)
        self.assertEqual(report['code'], 'DEBUG_SOURCE_CHANGED')
        self.assertEqual(report['native_commands'], [])

    def test_reload_requires_new_worker_and_closes_its_own_session(self):
        old_boot = self.boot
        report = self.run_debug(mode='reload', instance=self.instance)
        self.assertEqual(report['code'], 'DEBUG_RELOAD_PASSED')
        self.assertTrue(report['reload_verified'])
        self.assertTrue(report['session_closed'])
        self.assertNotEqual(report['instance_after']['boot_id'], old_boot)
        self.assertEqual(self.operations, ['probe', 'reload'])
        self.assertFalse(self.store.status()[0]['session_active'])

    def test_reload_ack_without_revival_stays_unknown_and_is_not_retried(self):
        report = self.run_debug(mode='reload', instance=self.instance,
                                pause=lambda seconds: self.advance(seconds, revive=False))
        self.assertEqual(report['code'], 'DEBUG_COMMAND_UNCONFIRMED')
        self.assertFalse(report['reload_verified'])
        self.assertEqual(self.operations, ['probe', 'reload'])
        self.assertEqual(report['native_commands'][-1]['state'], 'UNKNOWN')
        again = self.run_debug(mode='reload', instance=self.instance)
        self.assertEqual(again['code'], 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
        self.assertEqual(again['native_commands'], [])

    def test_wrong_version_is_not_reported_as_verified_reload(self):
        report = self.run_debug(mode='reload', instance=self.instance,
                                pause=lambda seconds: self.advance(seconds, wrong_version=True))
        self.assertEqual(report['code'], 'DEBUG_COMMAND_FAILED')
        self.assertFalse(report['reload_verified'])

    def test_other_active_session_is_not_overwritten_or_closed(self):
        expires = self.store.session(self.instance, 5)['expires_at']
        report = self.run_debug(mode='probe', instance=self.instance)
        self.assertEqual(report['code'], 'DEBUG_SESSION_IN_USE')
        self.assertEqual(report['native_commands'], [])
        with self.store.db() as connection:
            self.assertEqual(connection.execute('SELECT expires FROM sessions').fetchone()[0], expires)

    def test_replaced_session_is_preserved_on_cleanup(self):
        lease = ControlLease(self.store, self.instance)
        lease.acquire()
        new_expiry = self.store.session(self.instance, 15)['expires_at']
        self.assertFalse(lease.release([]))
        with self.store.db() as connection:
            self.assertEqual(connection.execute('SELECT expires FROM sessions').fetchone()[0], new_expiry)

    def test_business_execution_and_stale_instance_are_rejected(self):
        self.report['business_busy'] = True
        self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        report = self.run_debug(mode='reload', instance=self.instance)
        self.assertEqual(report['code'], 'DEBUG_BUSINESS_BUSY')
        self.now += 91
        report = self.run_debug(mode='reload', instance=self.instance)
        self.assertEqual(report['code'], 'DEV_INSTANCE_NOT_RECENT')

    def test_live_mode_never_selects_an_instance_implicitly(self):
        for mode in ('probe', 'reload'):
            with self.assertRaisesRegex(BridgeError, 'DEBUG_INSTANCE_REQUIRED'):
                self.run_debug(mode=mode)

    def test_local_runner_timeout_has_failure_evidence_and_no_native_commands(self):
        def timed_out(*args):
            raise subprocess.TimeoutExpired(['fixed-local-check'], 300)
        report = self.run_debug(mode='reload', instance=self.instance, runner=timed_out)
        self.assertEqual(report['code'], 'DEBUG_CHECK_TIMEOUT')
        self.assertEqual(report['steps'][0]['state'], 'TIMED_OUT')
        self.assertEqual(report['native_commands'], [])

    def test_only_full_python_receives_the_larger_recorded_local_budget(self):
        commands = [(name, ['synthetic-' + name]) for name in ('bundles', 'python', 'javascript', 'demo')]
        for full, expected in ((False, [300, 300, 300, 300]), (True, [3600, 5400, 3600, 3600])):
            calls = []
            def runner(argv, root, log, timeout):
                calls.append((argv, timeout))
                return 0
            with self.subTest(full=full), \
                 patch('bridge.extension_debug.check_commands', return_value=commands), \
                 contextlib.redirect_stdout(io.StringIO()):
                report = run_cycle(self.root, full=full, store=self.store, runner=runner)
            self.assertTrue(report['ok'], report)
            self.assertEqual(calls, [(argv, timeout) for (_, argv), timeout in zip(commands, expected)])
            self.assertEqual([step['timeout_seconds'] for step in report['steps']], expected)
            self.assertEqual(report['native_commands'], [])
        self.assertEqual(self.business.read_bytes(), self.original_business)

    def test_full_python_timeout_or_nonzero_exit_stops_before_later_checks_and_native(self):
        commands = [(name, ['synthetic-' + name]) for name in ('bundles', 'python', 'javascript', 'demo')]
        for failure in ('timeout', 'nonzero'):
            calls = []
            def runner(argv, root, log, timeout):
                calls.append((argv, timeout))
                if argv == ['synthetic-python']:
                    if failure == 'timeout':
                        raise subprocess.TimeoutExpired(argv, timeout)
                    return 7
                return 0
            with self.subTest(failure=failure), \
                 patch('bridge.extension_debug.check_commands', return_value=commands), \
                 contextlib.redirect_stdout(io.StringIO()):
                report = run_cycle(self.root, mode='reload', full=True, instance=self.instance,
                                   store=self.store, runner=runner)
            self.assertEqual(calls, [(['synthetic-bundles'], 3600), (['synthetic-python'], 5400)])
            self.assertEqual(report['code'], 'DEBUG_CHECK_TIMEOUT' if failure == 'timeout' else 'DEBUG_CHECK_FAILED')
            self.assertFalse(report['checks_passed'])
            self.assertEqual([step['name'] for step in report['steps']], ['bundles', 'python'])
            self.assertEqual(report['steps'][-1]['state'], 'TIMED_OUT' if failure == 'timeout' else 'FAILED')
            self.assertEqual(report['steps'][-1]['timeout_seconds'], 5400)
            self.assertEqual(report['steps'][-1].get('exit_code'), None if failure == 'timeout' else 7)
            self.assertEqual(report['native_commands'], [])
            self.assertFalse(self.store.status()[0]['session_active'])
        self.assertEqual(self.operations, [])
        with self.store.db() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM sessions').fetchone()[0], 0)
        self.assertEqual(self.business.read_bytes(), self.original_business)

    def test_second_debug_cycle_cannot_take_the_process_lock(self):
        with ProcessLock(self.root / '.local/extension-dev/debug-cycle.lock'):
            report = self.run_debug(mode='reload', instance=self.instance)
        self.assertFalse(report['ok'])
        self.assertEqual(report['steps'], [])
        self.assertEqual(report['native_commands'], [])

    def test_probe_does_not_claim_reload_or_business_success(self):
        report = self.run_debug(mode='probe', instance=self.instance)
        self.assertTrue(report['ok'])
        self.assertEqual(self.operations, ['probe'])
        self.assertFalse(report['reload_verified'])

    def test_text_connection_uses_exact_existing_command_and_keeps_business_running(self):
        target = dict(tab_id=17, url='https://poe.com/GPT-5.4-Nano')
        report = self.run_debug(mode='connect-text', instance=self.instance, **target)
        self.assertTrue(report['ok'])
        self.assertTrue(report['connection_verified'])
        self.assertEqual(report['native_commands'][-1]['params'], target)
        self.assertEqual(self.operations, ['probe', 'connect-owner-text'])
        self.assertEqual(report['instance_after']['owner_state'], 'ready')
        self.assertTrue(report['instance_after']['business_busy'])
        self.assertTrue(report['session_closed'])
        self.assertFalse(report['business_e2e_verified'])

    def test_text_mode_rejects_unknown_urls_and_does_not_accept_targets_in_other_modes(self):
        for url in ('chrome://extensions/', 'chrome-extension://' + 'a' * 32 + '/popup.html',
                    'https://poe.com/OtherBot'):
            with self.assertRaises(BridgeError):
                self.run_debug(mode='connect-text', instance=self.instance, tab_id=17, url=url)
        with self.assertRaisesRegex(BridgeError, 'DEBUG_UNEXPECTED_TARGET'):
            self.run_debug(mode='reload', instance=self.instance, tab_id=17, url='https://poe.com/GPT-5.4-Nano')

    def test_cold_worker_is_awakened_before_first_command_is_bound(self):
        old_boot = self.boot
        awakenings = []
        def cold_start(seconds):
            if not awakenings:
                self.boot = str(uuid.uuid4())
                awakenings.append(self.boot)
            self.advance(seconds)
        report = self.run_debug(mode='connect-text', instance=self.instance, tab_id=17,
                                url='https://poe.com/GPT-5.4-Nano', pause=cold_start)
        self.assertTrue(report['ok'])
        self.assertEqual(report['instance_observed']['boot_id'], old_boot)
        self.assertEqual(report['instance_before']['boot_id'], awakenings[0])
        self.assertGreater(report['handshake']['heartbeat_at'], report['handshake']['session_opened_at'])
        self.assertEqual(self.operations, ['probe', 'connect-owner-text'])

    def test_no_post_session_heartbeat_never_enqueues_any_command(self):
        def advance_clock_only(seconds):
            self.now += seconds
        report = self.run_debug(mode='reload', instance=self.instance, pause=advance_clock_only)
        self.assertEqual(report['code'], 'DEBUG_NATIVE_HEARTBEAT_TIMEOUT')
        self.assertEqual(report['native_commands'], [])
        self.assertTrue(report['session_closed'])

    def test_worker_changing_after_handshake_still_fails_without_retry(self):
        heartbeats = []
        def change_after_handshake(seconds):
            if heartbeats:
                self.boot = str(uuid.uuid4())
            heartbeats.append(self.boot)
            self.advance(seconds)
        report = self.run_debug(mode='probe', instance=self.instance, pause=change_after_handshake)
        self.assertEqual(report['code'], 'DEBUG_COMMAND_FAILED')
        self.assertEqual(len(report['native_commands']), 1)
        self.assertEqual(report['native_commands'][0]['result']['code'], 'DEV_WORKER_CHANGED')
        self.assertEqual(self.operations, [])

    def test_business_starting_during_wakeup_prevents_command_dispatch(self):
        def wake_busy(seconds):
            self.report.update(business_busy=True, owner_state='executing')
            self.advance(seconds)
        report = self.run_debug(mode='reload', instance=self.instance, pause=wake_busy)
        self.assertEqual(report['code'], 'DEBUG_BUSINESS_BUSY')
        self.assertEqual(report['native_commands'], [])

    def test_full_regression_rejects_shell_or_arbitrary_test_arguments(self):
        with patch('bridge.extension_debug.shutil.which', return_value='node'):
            for script in ('node --test tests/test_extension.mjs & arbitrary',
                           'node --test ../external.mjs', 'anything-else'):
                (self.root / 'package.json').write_text(json.dumps({'scripts': {'test': script}}), encoding='utf-8')
                with self.assertRaisesRegex(BridgeError, 'DEBUG_TEST_COMMAND_UNRECOGNIZED'):
                    check_commands(self.root, full=True)


if __name__ == '__main__':
    unittest.main()
