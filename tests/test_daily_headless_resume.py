"""Real-store lifecycle tests; no actual browser or business submissions."""
from contextlib import closing
import json
import os
import time
import unittest
from unittest.mock import patch

import test_daily_headless as fixture
from bridge.daily_browser_wake import DailyBrowserWake
from bridge.daily_config import DailyConfig
from bridge.daily_headless import read_health, save_health
from bridge.daily_headless_lifecycle import HeadlessLifecycle
from bridge.daily_headless_resume import KEY, read, request
from bridge.daily_startup import settings, write_json, read_json, pause, disable
from bridge.domain import BridgeError
from bridge.lock import ProcessLock


class ResumeTests(unittest.TestCase):
    def unconnected_fixture(self):
        self.closed_fixture()
        with self.store.transaction() as c:
            save_health(c, {'binding_id':self.config['binding_id'],'launch_id':self.old['launch_id'],
                            'state':'STARTING','code':'DAILY_POE_LOGIN_NOT_READY'})
            self.put(c,'daily_native',{'state':'CLOSED'})

    def test_unconnected_start_recovery_preserves_original_and_starts_once(self):
        self.unconnected_fixture()
        with closing(self.store.connect()) as c:before=read_health(c)
        first=request(self.root,recover_start=True)
        self.assertEqual(request(self.root,recover_start=True),first)
        self.assertEqual(self.saved()['context']['headless'],before)
        self.assertEqual(self.saved()['recovery'],'closed-unconnected-start')
        from pathlib import Path
        self.assertTrue(Path(self.saved()['backup']).is_file())
        self.closed_online()
        self.assertEqual(self.wake().tick(),'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.saved()['state'],'CONSUMED')
        self.assertEqual(self.f.launch.call_count,2)
        with closing(self.store.connect()) as c:
            self.assertEqual(read_health(c)['state'],'STARTING')
            self.assertNotEqual(read_health(c)['launch_id'],before['launch_id'])
        self.f.owned.return_value={200}
        self.assertEqual(self.wake().tick(),'DAILY_HEADLESS_WAITING')
        self.assertEqual(self.f.launch.call_count,2)

    def test_unconnected_start_recovery_rejects_active_or_unconfirmed_exit(self):
        self.unconnected_fixture()
        self.f.owned.return_value={100}
        with self.assertRaisesRegex(BridgeError,'PROFILE_BUSY'):request(self.root,recover_start=True)
        self.f.owned.return_value=set();self.f.validate.side_effect=BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError,'NORMAL_EXIT_REQUIRED'):request(self.root,recover_start=True)
        self.f.validate.side_effect=None
        with self.store.transaction() as c:self.put(c,'daily_native',{'state':'CONNECTED','heartbeat':time.time()-600})
        with self.assertRaisesRegex(BridgeError,'NATIVE_CONNECTED'):request(self.root,recover_start=True)
        self.assertFalse(self.saved())

    def test_unconnected_start_cannot_release_unknown_bound_or_blocked_instances(self):
        for patch_value in ({'browser_pid':100},{'state':'LOGIN_REQUIRED'},{'state':'REVIEW_REQUIRED'},
                            {'launch_id':'wrong'},{'code':'HEADLESS_LOGIN_CHECK_FAILED'}):
            self.unconnected_fixture()
            with self.store.transaction() as c:save_health(c,{**read_health(c),**patch_value})
            with self.assertRaisesRegex(BridgeError,'START_RECOVERY_UNSUPPORTED'):request(self.root,recover_start=True)
        self.unconnected_fixture();write_json(self.runner.path,{**self.old,'state':'INTENT_RECORDED'})
        with self.assertRaisesRegex(BridgeError,'START_RECOVERY_UNSUPPORTED'):request(self.root,recover_start=True)
        self.assertFalse(self.saved())

    def test_unconnected_start_requires_idle_audited_maintenance_and_unchanged_context(self):
        self.unconnected_fixture()
        with self.store.transaction() as c:self.put(c,'daily_extension_maintenance',{'state':'RELOAD_REQUESTED'})
        with self.assertRaisesRegex(BridgeError,'MAINTENANCE_UNRESOLVED'):request(self.root,recover_start=True)
        with self.store.transaction() as c:
            self.put(c,'daily_extension_maintenance',{'state':'CANCELLED'});c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError,'RESUME_BUSY'):request(self.root,recover_start=True)
        with self.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=1')
        request(self.root,recover_start=True);self.closed_online()
        with self.store.transaction() as c:save_health(c,{**read_health(c),'browser_pid':100})
        self.assertEqual(self.wake().tick(),'DAILY_HEADLESS_START_RECOVERY_UNSUPPORTED')
        self.assertEqual(self.f.launch.call_count,1)

    def test_unconnected_start_is_never_automatic_or_rearmed_after_unknown_launch(self):
        self.unconnected_fixture();self.closed_online()
        self.assertNotEqual(self.wake().tick(),'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.f.launch.call_count,1)
        self.unconnected_fixture();request(self.root,recover_start=True);self.closed_online()
        with patch.object(self.runner,'_start',side_effect=OSError('unknown launch')):
            self.assertEqual(self.wake().tick(),'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.saved()['state'],'CONSUMED')
        self.unconnected_fixture()
        with self.assertRaisesRegex(BridgeError,'ALREADY_CONSUMED'):request(self.root,recover_start=True)

    def failed_check_fixture(self, code='HEADLESS_LOGIN_CHECK_FAILED'):
        self.closed_fixture()
        with self.store.transaction() as c:
            save_health(c, {**read_health(c), 'state': 'REVIEW_REQUIRED', 'code': code})
            self.put(c, 'daily_native', {'state': 'CLOSED'})

    def test_explicit_failed_check_recovery_preserves_failure_and_requires_fresh_login(self):
        self.failed_check_fixture('HEADLESS_LOGIN_BROWSER_SECURITY_PAGE')
        with closing(self.store.connect()) as c:
            before = read_health(c)
        first = request(self.root, recover_check=True)
        self.assertEqual(request(self.root, recover_check=True), first)
        self.assertEqual(self.saved()['context']['headless'], before)
        self.assertEqual(self.saved()['recovery'], 'closed-login-check-instance')
        self.closed_online()
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        with closing(self.store.connect()) as c:
            self.assertEqual(read_health(c)['state'], 'STARTING')
        self.assertEqual(self.f.launch.call_count, 2)

    def test_failed_check_without_explicit_request_stays_paused(self):
        self.failed_check_fixture()
        self.closed_online()
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_REVIEW_REQUIRED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_failed_check_recovery_requires_closed_normal_profile_and_clean_executor(self):
        self.failed_check_fixture()
        self.f.owned.return_value = {101}
        with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'):
            request(self.root, recover_check=True)
        self.f.owned.return_value = set()
        self.f.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError, 'NORMAL_EXIT_REQUIRED'):
            request(self.root, recover_check=True)
        self.f.validate.side_effect = None
        with self.store.transaction() as c:
            self.put(c, 'daily_native', {'state': 'CONNECTED', 'heartbeat': time.time()-600})
        with self.assertRaisesRegex(BridgeError, 'NATIVE_CONNECTED'):
            request(self.root, recover_check=True)
        with self.store.transaction() as c:
            self.put(c, 'daily_native', {'state': 'CLOSED'})
            c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError, 'RESUME_BUSY'):
            request(self.root, recover_check=True)
        self.assertFalse(self.saved())

    def test_check_recovery_cannot_release_login_challenge_permission_or_unknown_layout(self):
        for code in ('HEADLESS_LOGIN_REQUIRED', 'HEADLESS_LOGIN_CHALLENGE',
                     'HEADLESS_LOGIN_PERMISSION_REQUIRED', 'HEADLESS_LOGIN_LAYOUT_UNCONFIRMED'):
            self.failed_check_fixture(code)
            with self.assertRaisesRegex(BridgeError, 'RECOVERY_UNSUPPORTED'):
                request(self.root, recover_check=True)
        self.assertFalse(self.saved())

    def test_check_recovery_does_not_rearm_unknown_launch_or_rewrite_cancelled_tasks(self):
        self.failed_check_fixture()
        self.f.f.f.start(text='synthetic cancelled task')
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='CANCELLED'")
            before = [tuple(r) for r in c.execute('SELECT * FROM tasks')]
        request(self.root, recover_check=True)
        self.closed_online()
        with patch.object(self.runner, '_start', side_effect=OSError('unknown launch')):
            self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        self.failed_check_fixture()
        with self.assertRaisesRegex(BridgeError, 'ALREADY_CONSUMED'):
            request(self.root, recover_check=True)
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM tasks')], before)

    def closed_fixture(self):
        pause(self.root)
        with self.store.transaction() as c:
            save_health(c, {**read_health(c), 'state': 'READY', 'shutdown_safe': False})
            self.put(c, 'daily_native', {'state': 'CONNECTED', 'heartbeat': time.time() - 600})
            self.put(c, 'daily_gateway', {**read(c, 'daily_gateway'), 'state': 'CLOSED'})

    def closed_online(self):
        pause(self.root, False)
        with self.store.transaction() as c:
            self.put(c, 'daily_gateway', {**read(c, 'daily_gateway'), 'state': 'RUNNING'})

    def disconnected_fixture(self):
        self.closed_fixture()
        with self.store.transaction() as c:
            save_health(c, {**read_health(c), 'binding_id':self.config['binding_id'],
                           'launch_id':self.old['launch_id'], 'browser_pid':self.old['pid'], 'state':'DISCONNECTED',
                           'code':'DAILY_HEADLESS_NATIVE_DISCONNECTED', 'clean_disconnect':False})
            self.put(c, 'daily_native', {'state':'CLOSED'})

    def test_closed_disconnected_recovery_keeps_old_failure_and_review_task(self):
        self.disconnected_fixture()
        self.f.f.f.start(text='synthetic paused question')
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW'")
            before = read_health(c)
            tasks = [tuple(r) for r in c.execute('SELECT * FROM tasks')]
        requested = request(self.root, recover_closed=True)
        self.assertEqual(request(self.root, recover_closed=True), requested)
        self.assertEqual(self.saved()['context']['headless'], before)
        self.assertEqual(self.saved()['recovery'], 'closed-disconnected-instance')
        self.closed_online()
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.assertEqual(self.f.launch.call_count, 2)
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM tasks')], tasks)
            self.assertEqual(read_health(c)['state'], 'STARTING')
        self.f.owned.return_value = {200}
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_WAITING')
        self.assertEqual(self.f.launch.call_count, 2)

    def test_closed_disconnected_recovery_requires_current_clean_normal_closed_instance(self):
        self.disconnected_fixture()
        with self.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError, 'RESUME_BUSY'):request(self.root, recover_closed=True)
        with self.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=1')
        self.f.owned.return_value = {100}
        with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'):request(self.root, recover_closed=True)
        self.f.owned.return_value = set()
        self.f.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError, 'NORMAL_EXIT_REQUIRED'):request(self.root, recover_closed=True)
        self.f.validate.side_effect = None
        with self.store.transaction() as c:
            self.put(c, 'daily_native', {'state':'CONNECTED', 'heartbeat':time.time()-600})
        with self.assertRaisesRegex(BridgeError, 'NATIVE_CONNECTED'):request(self.root, recover_closed=True)
        self.assertFalse(self.saved())

    def test_closed_disconnected_recovery_rejects_unknown_or_changed_context(self):
        for change in ({'code':'UNKNOWN'}, {'state':'LOGIN_REQUIRED'}, {'launch_id':'wrong'}):
            self.disconnected_fixture()
            with self.store.transaction() as c:save_health(c, {**read_health(c), **change})
            with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):request(self.root, recover_closed=True)
        self.disconnected_fixture()
        with self.store.transaction() as c:self.put(c, 'daily_extension_maintenance', {'state':'RELOAD_REQUESTED'})
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_UNRESOLVED'):request(self.root, recover_closed=True)
        with self.store.transaction() as c:self.put(c, 'daily_extension_maintenance', {'state':'CANCELLED'})
        request(self.root, recover_closed=True)
        self.closed_online()
        with self.store.transaction() as c:save_health(c, {**read_health(c), 'clean_disconnect':True})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_closed_disconnected_requires_explicit_request_and_never_rearms_unknown_start(self):
        self.disconnected_fixture(); self.closed_online()
        self.f.now += 6
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_EXIT_UNCONFIRMED')
        self.assertEqual(self.f.launch.call_count, 1)
        self.disconnected_fixture(); request(self.root, recover_closed=True); self.closed_online()
        with patch.object(self.runner, '_start', side_effect=OSError('unknown launch')):
            self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.disconnected_fixture()
        with self.assertRaisesRegex(BridgeError, 'ALREADY_CONSUMED'):request(self.root, recover_closed=True)

    def test_closed_ready_recovery_preserves_old_proofs_backs_up_and_starts_once(self):
        self.closed_fixture()
        with closing(self.store.connect()) as c:
            before = {k: read(c, k) for k in ('daily_headless', 'daily_native', 'daily_headless_stop')}
        first = request(self.root, recover_closed=True)
        self.assertEqual(request(self.root, recover_closed=True), first)
        from pathlib import Path
        self.assertTrue(Path(self.saved()['backup']).is_file())
        with closing(self.store.connect()) as c:
            self.assertEqual({k: read(c, k) for k in before}, before)
        self.closed_online()
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.assertEqual(self.f.launch.call_count, 2)

    def test_closed_recovery_requires_stop_normal_exit_no_process_and_stale_native(self):
        with self.assertRaisesRegex(BridgeError, 'RECOVERY_REQUIRES_STOP'):
            request(self.root, recover_closed=True)
        self.closed_fixture()
        self.f.owned.return_value = {101}
        with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'):
            request(self.root, recover_closed=True)
        self.f.owned.return_value = set()
        self.f.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError, 'NORMAL_EXIT_REQUIRED'):
            request(self.root, recover_closed=True)
        self.f.validate.side_effect = None
        with self.store.transaction() as c:
            self.put(c, 'daily_native', {'state': 'CONNECTED', 'heartbeat': time.time()})
        with self.assertRaisesRegex(BridgeError, 'NATIVE_CONNECTED'):
            request(self.root, recover_closed=True)
        self.assertFalse(self.saved())

    def test_closed_recovery_cannot_retire_unknown_reload_or_blocked_login(self):
        self.closed_fixture()
        for state in ('HELD', 'ARMED', 'RELOAD_REQUESTED', 'VERIFIED'):
            with self.store.transaction() as c:
                self.put(c, 'daily_extension_maintenance', {'state': state})
            with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_UNRESOLVED'):
                request(self.root, recover_closed=True)
        with self.store.transaction() as c:
            self.put(c, 'daily_extension_maintenance', {'state': 'COMPLETE'})
            save_health(c, {**read_health(c), 'state': 'LOGIN_REQUIRED'})
        with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
            request(self.root, recover_closed=True)

    def test_closed_recovery_consumption_without_launch_is_not_rearmed(self):
        self.closed_fixture()
        request(self.root, recover_closed=True)
        self.closed_online()
        with patch.object(self.runner, '_start', side_effect=OSError('unknown launch')):
            self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        self.closed_fixture()
        with self.assertRaisesRegex(BridgeError, 'ALREADY_CONSUMED'):
            request(self.root, recover_closed=True)
        self.assertEqual(self.f.launch.call_count, 1)

    def test_closed_recovery_rechecks_original_native_and_stop_cancels(self):
        self.closed_fixture()
        request(self.root, recover_closed=True)
        self.closed_online()
        with self.store.transaction() as c:
            self.put(c, 'daily_native', {'state': 'CLOSED'})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        pause(self.root)
        self.assertEqual(self.saved()['state'], 'CANCELLED')
        self.closed_online()
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')

    def setUp(self):
        self.f = fixture.LifecycleTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root, self.store, self.config = self.f.f.root, self.f.f.store, self.f.config
        self.runner = self.f.runner
        write_json(self.f.f.config_path, self.config)
        self.runner.tick(self.config)
        self.old = read_json(self.runner.path)
        context = {'binding_id': self.config['binding_id'], 'launch_id': self.old['launch_id'], 'browser_pid': 100}
        with self.store.transaction() as c:
            save_health(c, {**context, 'state': 'STOP_REQUESTED', 'shutdown_safe': True})
            self.put(c, 'daily_headless_stop', context)
            self.put(c, 'daily_native', {'state': 'CLOSED'})
            self.put(c, 'daily_gateway', {**read(c, 'daily_gateway'), 'process_id': os.getpid()})
        for name, value in [('owned_processes', self.f.owned), ('validate_metadata', self.f.validate)]:
            p = patch('bridge.headless_chrome.' + name, value)
            p.start()
            self.addCleanup(p.stop)

    def put(self, c, key, value):
        c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (key, json.dumps(value)))

    def saved(self):
        with closing(self.store.connect()) as c:
            return read(c, KEY)

    def wake(self):
        value = DailyBrowserWake(self.store, self.f.f.f.catalog, DailyConfig('app', 'tenant', 'a' * 32),
                                 clock=lambda: self.f.now)
        value.headless = self.runner
        return value

    def test_plain_stop_stays_paused_and_queued_work_cannot_resume_it(self):
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        self.f.f.f.start(text='new work cannot lift a stop')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        self.assertEqual(self.f.launch.call_count, 1)
        self.assertEqual(read_json(self.runner.path), self.old)

    def test_lost_request_ack_is_idempotent_and_sdk_wake_launches_only_once(self):
        with closing(self.store.connect()) as c:
            before = read_health(c)
        first = request(self.root)
        self.assertEqual(request(self.root), first)
        self.assertEqual(self.f.launch.call_count, 1)
        with closing(self.store.connect()) as c:
            self.assertEqual(read_health(c), before)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=?', (KEY,)).fetchone()[0], 1)
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.assertEqual(self.saved()['owner_pid'], os.getpid())
        new = read_json(self.runner.path)
        self.assertEqual(new['previous']['launch_id'], self.old['launch_id'])
        self.assertNotEqual(new['launch_id'], self.old['launch_id'])
        self.f.owned.return_value = {200}
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_WAITING')
        self.assertEqual(self.f.launch.call_count, 2)

    def test_failed_or_unknown_launch_and_gateway_restart_do_not_retry(self):
        request(self.root)
        self.f.launch.side_effect = OSError('start result unknown')
        self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.assertEqual(read_json(self.runner.path)['state'], 'INTENT_RECORDED')
        self.runner = HeadlessLifecycle(self.root, self.store, clock=lambda: self.f.now,
            owned=self.f.owned, validate=self.f.validate, launch=self.f.launch,
            birth=self.runner.birth, identity=self.runner.identity)
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_UNCONFIRMED')
        self.assertEqual(self.f.launch.call_count, 2)
        with self.assertRaisesRegex(BridgeError, 'RESUME_INSTANCE_CHANGED'):
            request(self.root)

    def test_crash_after_consumption_before_intent_cannot_rearm_old_launch(self):
        request(self.root)
        with patch.object(self.runner, '_start', side_effect=OSError('crash before launch intent')):
            self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(self.saved()['state'], 'CONSUMED')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        with self.assertRaisesRegex(BridgeError, 'ALREADY_CONSUMED'):
            request(self.root)
        self.assertEqual(self.f.launch.call_count, 1)

    def test_stop_cancels_pending_request_even_after_later_background_unpauses(self):
        request(self.root)
        pause(self.root)
        self.assertEqual(self.saved()['state'], 'CANCELLED')
        pause(self.root, False)
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        self.assertEqual(self.f.launch.call_count, 1)
        # Only a fresh explicit request can resume the still-normal old instance.
        old = self.saved()['request_id']
        self.assertNotEqual(request(self.root)['request_id'], old)
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')

    def test_disable_cancels_pending_request_without_disabling_another_task(self):
        request(self.root)
        with patch('bridge.daily_startup.login_command', return_value=['pythonw', 'owned']), \
                patch('bridge.daily_startup._registry_value', return_value=None), \
                patch('bridge.daily_logon_task.invoke', return_value={'present': True, 'owned': True, 'matches': True, 'enabled': False}), \
                patch('bridge.daily_logon_task.change') as change:
            disable(self.root)
        change.assert_called_once_with(self.root.resolve(), 'Disable')
        self.assertEqual(self.saved()['state'], 'CANCELLED')
        self.assertFalse(settings(self.root)['enabled'])
        self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_DISABLED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_stop_config_lock_and_consumption_are_mutually_exclusive(self):
        request(self.root)
        with ProcessLock(self.root / '.local/daily-startup-config.lock'):
            self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_BUSY')
        self.assertEqual(self.saved()['state'], 'PREPARED')
        pause(self.root)
        self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_DISABLED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_stop_cannot_interleave_after_consumption_before_start_intent(self):
        request(self.root)
        original = self.runner._start
        def start(config, mode, launch):
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
                pause(self.root)
            return original(config, mode, launch)
        with patch.object(self.runner, '_start', side_effect=start):
            self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        pause(self.root)
        self.assertTrue(settings(self.root)['paused'])
        self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_WAKE_DISABLED')
        self.assertEqual(self.f.launch.call_count, 2)

    def test_request_rejects_live_children_dirty_executor_and_non_normal_exit(self):
        self.f.owned.return_value = {101}
        with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'): request(self.root)
        self.f.owned.return_value = set()
        self.f.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError, 'NORMAL_EXIT_REQUIRED'): request(self.root)
        self.f.validate.side_effect = None
        with self.store.transaction() as c: c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError, 'RESUME_BUSY'): request(self.root)
        self.assertFalse(self.saved())
        self.assertEqual(self.f.launch.call_count, 1)

    def test_changed_launch_config_or_stop_proof_cannot_consume(self):
        request(self.root)
        for field, value in [('launch_id', 'c' * 32), ('process_birth', 'different'), ('state', 'INTENT_RECORDED')]:
            write_json(self.runner.path, {**self.old, field: value})
            self.assertIn('INSTANCE_CHANGED', self.wake().tick())
        write_json(self.runner.path, self.old)
        write_json(self.f.f.config_path, {**self.config, 'extension_id': 'c' * 32})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        write_json(self.f.f.config_path, self.config)
        with self.store.transaction() as c: save_health(c, {**read_health(c), 'shutdown_safe': False})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_INSTANCE_CHANGED')
        self.assertEqual(self.saved()['state'], 'PREPARED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_consumer_rechecks_normal_idle_and_actual_gateway_process(self):
        request(self.root)
        self.f.owned.return_value = {999}
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PROFILE_BUSY')
        self.f.owned.return_value = set()
        self.f.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        self.f.validate.side_effect = None
        with self.store.transaction() as c: c.execute('UPDATE daily_executor SET clean=0')
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_BUSY')
        with self.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=1')
            self.put(c, 'daily_gateway', {**read(c, 'daily_gateway'), 'process_id': os.getpid() + 100000})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_GATEWAY_OWNER_REQUIRED')
        self.assertEqual(self.saved()['state'], 'PREPARED')
        self.assertEqual(self.f.launch.call_count, 1)

    def test_preexisting_unsubmitted_queue_survives_explicit_resume(self):
        self.f.f.f.start(text='already queued original question')
        with closing(self.store.connect()) as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM tasks')]
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_PAUSED')
        request(self.root)
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM tasks')], before)

    def test_new_queue_and_browser_dependent_outbox_after_prepare_do_not_deadlock(self):
        request(self.root)
        self.f.f.f.start(text='arrived after explicit resume request')
        with self.store.transaction() as c:
            # A waiting generated-file delivery depends on the browser; only a
            # genuinely SENDING transfer would block the lifecycle transition.
            c.execute("UPDATE outbox SET state='WAITING_FILE' WHERE rowid=(SELECT MAX(rowid) FROM outbox)")
            c.execute("UPDATE outbox SET state='PENDING' WHERE rowid=(SELECT MIN(rowid) FROM outbox)")
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_START_REQUESTED')
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT state FROM tasks').fetchone()[0], 'QUEUED')
            self.assertIsNotNone(c.execute("SELECT 1 FROM outbox WHERE state='WAITING_FILE'").fetchone())

    def test_active_delivery_and_queued_submission_intent_are_not_reinterpreted(self):
        self.f.f.f.start(text='original queued question')
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENDING' WHERE rowid=(SELECT MAX(rowid) FROM outbox)")
        with self.assertRaisesRegex(BridgeError, 'RESUME_BUSY'): request(self.root)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE state='SENDING'")
            c.execute("UPDATE daily_jobs SET phase='INTENT'")
        with self.assertRaisesRegex(BridgeError, 'RESUME_BUSY'): request(self.root)
        with closing(self.store.connect()) as c:
            self.assertIsNotNone(c.execute("SELECT 1 FROM outbox WHERE state='UNKNOWN'").fetchone())
            self.assertEqual(c.execute('SELECT phase FROM daily_jobs').fetchone()[0], 'INTENT')
        self.assertFalse(self.saved())

    def test_missing_audit_native_connection_and_extension_stop_cannot_resume(self):
        request(self.root)
        with self.store.transaction() as c: c.execute('DELETE FROM review_audit WHERE object_type=?', (KEY,))
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_AUDIT_REQUIRED')
        with self.store.transaction() as c: self.put(c, 'daily_native', {'state': 'CONNECTED'})
        self.assertEqual(self.wake().tick(), 'DAILY_HEADLESS_RESUME_NATIVE_CONNECTED')
        with self.store.transaction() as c: self.put(c, 'daily_browser_preference', {'enabled': False})
        self.assertEqual(self.wake().tick(), 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
        self.assertEqual(self.saved()['state'], 'PREPARED')
        self.assertEqual(self.f.launch.call_count, 1)


if __name__ == '__main__':
    unittest.main()
