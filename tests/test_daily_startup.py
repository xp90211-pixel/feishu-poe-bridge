"""Offline startup, durable queue gating and current-user launcher boundaries."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import tempfile
import time
import types
import unittest
from unittest.mock import patch, Mock

from bridge.daily_browser_wake import DailyBrowserWake, launch_chrome, recover_browser
from bridge.daily_config import DailyConfig
from bridge.daily_startup import (settings, pause, read_json, write_json, CodeStream,
                                  supervise, login_command, start_background, install, disable, RUN_KEY, RUN_NAME)
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore, migrate
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.store import Store
import test_daily_service as fixture


class StartupFixture(unittest.TestCase):
    def setUp(self):
        self.f = fixture.DailyServiceTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.root = Path(self.f.tmp.name)
        self.f.path = self.root / '.local/state.sqlite3'
        Store(self.f.path)
        migrate(self.f.path)
        self.store = self.f.store = DailyStore(self.f.path)
        self.f.service = DailyService(self.store, self.f.catalog, app_id='app', tenant_key='tenant')
        self.config = {'v': 1, 'root': str(self.root.resolve()), 'enabled': True, 'paused': False,
                       'chrome_exe': 'C:/Program Files/Google/Chrome/Application/chrome.exe',
                       'user_data_dir': 'C:/Users/Example/AppData/Local/Google/Chrome/User Data',
                       'profile': 'Default', 'extension_id': 'a' * 32}
        self.config_path = self.root / '.local/daily-startup.json'
        write_json(self.config_path, self.config)
        self.health(connected=False)

    def health(self, *, connected=False, native=False, at=1000):
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)", (json.dumps({
                'state': 'RUNNING', 'heartbeat': at, 'run_id': 'run', 'connected': connected}),))
            if native:
                c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_native',?)", (json.dumps({
                    'state': 'CONNECTED', 'heartbeat': at, 'gateway_run_id': 'run'}),))

    def wake(self, *, video=False):
        self.launch, self.validate = Mock(return_value=Mock(pid=123, poll=Mock(return_value=None))), Mock()
        result = DailyBrowserWake(self.store, self.f.catalog, DailyConfig('app', 'tenant', 'a' * 32),
                                video_enabled=video, clock=lambda: 1000, identity=lambda: 'login-one',
                                launch=self.launch, validate=self.validate)
        result.running = lambda:False
        return result

    def dump(self):
        with closing(self.store.connect()) as c:
            return '\n'.join(c.iterdump())


class BrowserWakeTests(StartupFixture):
    def test_existing_or_concurrently_opened_chrome_is_not_given_another_window(self):
        self.health(connected=True);self.f.start();wake=self.wake()
        for values in ([True],[False,True]):
            wake.running=Mock(side_effect=values)
            self.assertEqual(wake.tick(),'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE')
        self.launch.assert_not_called()
        self.assertFalse(read_json(wake.path).get('attempted',False))

    def test_process_inventory_failure_and_child_exit_preserve_launch_latch(self):
        self.health(connected=True);self.f.start();wake=self.wake()
        wake.running=Mock(side_effect=BridgeError('DAILY_BROWSER_PROCESS_CHECK_FAILED'))
        self.assertEqual(wake.tick(),'DAILY_BROWSER_PROCESS_CHECK_FAILED')
        self.launch.assert_not_called()
        wake.running=lambda:False
        self.assertEqual(wake.tick(),'DAILY_BROWSER_START_REQUESTED')
        self.launch.return_value.poll.return_value=0;self.launch.return_value.returncode=0
        self.assertEqual(wake.tick(),'DAILY_BROWSER_EXITED_BEFORE_CONNECT')
        self.assertTrue(read_json(wake.path)['attempted'])
        self.assertEqual(self.launch.call_count,1)

    def test_busy_wake_lock_does_not_overwrite_recovery_record(self):
        self.health(connected=True);self.f.start();wake=self.wake()
        write_json(wake.path,{'explicit_recovery':{'state':'INTENT_RECORDED'}})
        before=wake.path.read_bytes()
        with ProcessLock(self.root/'.local/daily-browser-wake.lock'):
            self.assertEqual(wake.tick(),'DAILY_BROWSER_WAKE_BUSY')
        self.assertEqual(wake.path.read_bytes(),before)

    def test_drafts_unconfirmed_cards_and_status_do_not_launch(self):
        self.health(connected=True)
        self.f.message('only a draft')
        before = self.dump()
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        self.launch.assert_not_called()
        self.assertEqual(before, self.dump())

    def test_first_confirmed_question_is_not_claimed_and_launches_once(self):
        self.health(connected=True)
        self.f.start(text='never put this $(content) into a command')
        before = self.dump()
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_UNCONFIRMED')
        self.launch.assert_called_once_with(self.config)
        self.assertEqual(before, self.dump())
        # A gateway restart in the same login cannot replay an uncertain launch.
        again = self.wake()
        self.assertEqual(again.tick(), 'DAILY_BROWSER_START_UNCONFIRMED')
        self.launch.assert_not_called()

    def test_online_chrome_is_reused_without_launch(self):
        self.f.start()
        self.health(connected=True, native=True)
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_CONNECTED')
        self.launch.assert_not_called()

    def test_late_network_then_connect_then_later_browser_close(self):
        self.f.start()
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        self.launch.assert_not_called()
        self.health(connected=True)
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')
        self.health(connected=True, native=True)
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_CONNECTED')
        with self.store.transaction() as c:
            c.execute("DELETE FROM runtime_health WHERE key='daily_native'")
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')
        self.assertEqual(self.launch.call_count, 2)

    def test_unknown_process_creation_is_latched_before_launch(self):
        self.health(connected=True)
        self.f.start()
        wake = self.wake()
        def failure(_):
            self.assertTrue(read_json(wake.path)['attempted'])
            raise OSError('private secret must not be logged')
        self.launch.side_effect = failure
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_WAKE_UNAVAILABLE')
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_UNCONFIRMED')
        self.launch.assert_called_once()

    def test_changed_registration_stops_before_process_and_preserves_queue(self):
        self.health(connected=True)
        self.f.start()
        wake = self.wake()
        before = self.dump()
        self.validate.side_effect = BridgeError('DAILY_CHROME_EXTENSION_PATH_CHANGED')
        self.assertEqual(wake.tick(), 'DAILY_CHROME_EXTENSION_PATH_CHANGED')
        self.launch.assert_not_called()
        self.assertEqual(before, self.dump())

    def test_unknown_old_topic_does_not_block_independent_safe_topic(self):
        self.health(connected=True)
        old = self.f.start()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW'")
            c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (old['id'],))
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        self.f.start(user='bob')
        before = self.dump()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')
        self.assertEqual(before, self.dump())

    def test_same_topic_earlier_review_and_uncertain_outbox_block_wake(self):
        self.health(connected=True)
        topic = self.f.start()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW'")
        self.f.message('next', thread_id=topic['thread_id'])
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        self.launch.assert_not_called()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='FAILED' WHERE state='NEEDS_REVIEW'")
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=(SELECT id FROM daily_outbox LIMIT 1)")
            c.execute("UPDATE daily_outbox SET purpose='video_link' WHERE id=(SELECT id FROM daily_outbox LIMIT 1)")
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        self.launch.assert_not_called()

    def test_dirty_executor_paused_or_disabled_settings_never_launch(self):
        self.health(connected=True)
        self.f.start()
        wake = self.wake()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=0')
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_NO_EXECUTABLE_WORK')
        with self.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=1')
        pause(self.root)
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_WAKE_DISABLED')
        write_json(self.config_path, {**self.config, 'enabled': False})
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_WAKE_DISABLED')
        self.launch.assert_not_called()

    def test_video_cold_start_uses_local_capability_not_absent_native(self):
        self.health(connected=True)
        self.f.start()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET snapshot=json_set(snapshot,'$.model.id','Gemini-Omni-1.1-Flash',"
                      "'$.model.profile','omni-video-v2')")
        wake = self.wake(video=True)
        wake.catalog = Mock()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')
        self.launch.assert_called_once()

    def test_explicit_extension_stop_is_persisted_and_not_a_browser_disconnect(self):
        self.health(connected=True)
        self.f.start()
        with self.store.transaction() as c:
            c.execute("INSERT INTO runtime_health VALUES('daily_browser_preference',?)", (json.dumps({'enabled': False}),))
        wake = self.wake()
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_PAUSED_IN_EXTENSION')
        self.launch.assert_not_called()
        with self.store.transaction() as c:
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_browser_preference'", (json.dumps({'enabled': True}),))
        self.assertEqual(wake.tick(), 'DAILY_BROWSER_START_REQUESTED')


class LoginLauncherTests(StartupFixture):
    def test_stop_and_disable_survive_new_launcher_without_spawn(self):
        pause(self.root)
        process = Mock()
        supervise(self.root, manual=True, popen=process)
        process.assert_not_called()
        self.assertTrue(settings(self.root)['paused'])
        self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['code'], 'DAILY_AUTOSTART_PAUSED')

    def test_login_without_configuration_is_inert(self):
        self.config_path.unlink()
        process = Mock()
        supervise(self.root, popen=process)
        process.assert_not_called()

    def test_two_launchers_cannot_start_two_sdk_sessions(self):
        with ProcessLock(self.root / '.local/daily-launcher.lock'):
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
                supervise(self.root, popen=Mock())

    def test_gateway_lock_without_fresh_health_is_not_overwritten(self):
        process = Mock()
        def wait(_):
            pause(self.root)
        with ProcessLock(self.root / '.local/gateway.lock'):
            supervise(self.root, popen=process, wait=wait)
        process.assert_not_called()

    def test_network_late_has_backoff_and_manual_pause_stops_retries(self):
        now, starts = [2000], []
        def popen(root, args):
            starts.append(now[0])
            write_json(root / '.local/daily-launcher-worker.json', {'code': 'ATTACHMENT_SDK_START_FAILED', 'retry': True})
            return Mock(poll=lambda: 2)
        def wait(seconds):
            now[0] += seconds
            if now[0] >= 2070:
                pause(self.root)
        with patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]):
            supervise(self.root, wait=wait, popen=popen)
        self.assertEqual(starts, [2000, 2032])

    def test_clean_shutdown_is_not_automatically_restarted(self):
        starts = []
        def popen(root, args):
            starts.append(args)
            write_json(root / '.local/daily-launcher-worker.json', {'code': 'DAILY_SERVICE_CLOSED', 'retry': False})
            return Mock(poll=lambda: 0)
        supervise(self.root, wait=lambda _: None, popen=popen)
        self.assertEqual(len(starts), 1)

    def test_worker_preserves_runtime_failure_instead_of_reporting_normal_close(self):
        from bridge.daily_startup import worker
        path = self.root / '.local/result.json'
        with patch('bridge.daily_entry.run_daily', return_value={'state': 'FAILED', 'code': 'ATTACHMENT_SDK_RUNTIME_FAILED'}), \
             patch('bridge.daily_credentials.read_secret', return_value='synthetic'):
            worker(self.root, path)
        self.assertEqual(read_json(path), {'code': 'ATTACHMENT_SDK_RUNTIME_FAILED', 'retry': False})

    def test_fixed_windows_argv_and_redacted_pythonw_stream(self):
        for file in (self.root / '.venv/Scripts/pythonw.exe', self.root / 'scripts/daily-login.py'):
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b'fixture')
        args = login_command(self.root)
        self.assertEqual(args[-1], str(self.root.resolve() / 'scripts/daily-login.py'))
        self.assertNotIn('powershell', ' '.join(args).lower())
        stream = CodeStream(self.root)
        stream.write('secret=never-output\n')
        stream.write('DAILY_SERVICE_READY\n')
        output = (self.root / '.local/daily-startup.log').read_text()
        self.assertNotIn('never-output', output)
        self.assertIn('DAILY_SERVICE_READY', output)

    def test_launch_command_contains_only_pinned_profile_without_url_or_shell(self):
        with patch('bridge.daily_browser_wake.chrome_running',return_value=False), patch('bridge.daily_browser_wake.subprocess.Popen') as popen:
            launch_chrome(self.config)
        args, kwargs = popen.call_args
        self.assertEqual(args[0], [self.config['chrome_exe'], '--user-data-dir=' + self.config['user_data_dir'],
                                   '--profile-directory=Default', '--new-window', 'about:blank'])
        self.assertFalse(kwargs['shell'])
        self.assertEqual(kwargs['stdin'], subprocess.DEVNULL)
        self.assertEqual(kwargs['startupinfo'].wShowWindow,7)


class BrowserRecoveryTests(StartupFixture):
    def setUp(self):
        super().setUp();self.health(connected=True,at=time.time());self.f.start()
        self.task_id=self.f.row('SELECT id FROM tasks')['id']
        with self.store.transaction() as c:
            c.execute("INSERT INTO runtime_health VALUES('daily_browser_preference',?)",(json.dumps({'enabled':True}),))
        self.wake_path=self.root/'.local/daily-browser-wake.json'
        write_json(self.wake_path,{'code':'DAILY_BROWSER_START_UNCONFIRMED','attempted':True,'logon_id':'login-one','at':1000})
        self.launch=Mock(return_value=Mock(pid=321))
        guards=[patch('bridge.daily_browser_wake.chrome_running',return_value=False),
                patch('bridge.daily_browser_wake.logon_id',return_value='login-one'),
                patch('bridge.daily_browser_wake.validate_browser'),
                patch('bridge.daily_browser_wake.launch_chrome',self.launch),
                patch('bridge.daily_config.load_daily_config',return_value=DailyConfig('app','tenant','a'*32)),
                patch('bridge.daily_catalog.DailyCatalog.load',return_value=self.f.catalog)]
        for guard in guards:guard.start();self.addCleanup(guard.stop)

    def test_preview_and_one_explicit_recovery_preserve_original_task_and_failed_attempt(self):
        before=self.dump();original=self.wake_path.read_bytes()
        self.assertEqual(recover_browser(self.root,self.task_id)['code'],'DAILY_BROWSER_RECOVERY_READY')
        self.assertEqual(original,self.wake_path.read_bytes());self.launch.assert_not_called()
        result=recover_browser(self.root,self.task_id,apply=True)
        self.assertEqual(result['code'],'DAILY_BROWSER_RECOVERY_STARTED')
        value=read_json(self.wake_path);self.assertTrue(value['attempted'])
        self.assertEqual(value['explicit_recovery']['previous_launch']['code'],'DAILY_BROWSER_START_UNCONFIRMED')
        self.assertTrue(Path(value['explicit_recovery']['backup']).is_file())
        self.assertEqual(self.dump(),before)
        with self.assertRaisesRegex(BridgeError,'DAILY_BROWSER_RECOVERY_ALREADY_USED'):
            recover_browser(self.root,self.task_id,apply=True)
        self.launch.assert_called_once()

    def test_unknown_recovery_is_consumed_and_cannot_be_repeated(self):
        self.launch.side_effect=OSError('synthetic private detail')
        with self.assertRaisesRegex(BridgeError,'DAILY_BROWSER_RECOVERY_START_UNCONFIRMED'):
            recover_browser(self.root,self.task_id,apply=True)
        value=read_json(self.wake_path)
        self.assertEqual(value['explicit_recovery']['state'],'START_UNCONFIRMED')
        self.assertNotIn('private detail',self.wake_path.read_text())
        with self.assertRaisesRegex(BridgeError,'DAILY_BROWSER_RECOVERY_ALREADY_USED'):
            recover_browser(self.root,self.task_id,apply=True)
        self.launch.assert_called_once()

    def test_bound_job_or_existing_browser_blocks_recovery(self):
        with patch('bridge.daily_browser_wake.chrome_running',return_value=True):
            with self.assertRaisesRegex(BridgeError,'DAILY_BROWSER_RUNNING_WITHOUT_NATIVE'):
                recover_browser(self.root,self.task_id,apply=True)
        with self.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET document_id='already-bound' WHERE task_id=?",(self.task_id,))
        with self.assertRaisesRegex(BridgeError,'DAILY_BROWSER_RECOVERY_ALREADY_BOUND'):
            recover_browser(self.root,self.task_id,apply=True)
        self.launch.assert_not_called()


class RegistrationTests(StartupFixture):
    def setUp(self):
        super().setUp()
        self.config_path.unlink()
        self.values = {'UnrelatedApp': 'keep exactly'}
        self.registry = types.SimpleNamespace(HKEY_CURRENT_USER=1, REG_SZ=1, KEY_SET_VALUE=2)
        class Handle:
            def __enter__(self): return self
            def __exit__(self, *_): pass
        self.registry.CreateKey = self.registry.OpenKey = lambda *_: Handle()
        self.registry.SetValueEx = lambda handle, name, _, kind, data: self.values.__setitem__(name, data)
        self.registry.DeleteValue = lambda handle, name: self.values.pop(name)
        self.args = [str(self.root / 'pythonw.exe'), str(self.root / 'daily-login.py')]
        self.task = {'present':False,'matches':False,'enabled':False,'user_sid':'S-1-5-21-1001'}
        def change_task(root, mode):
            self.task.update(present=True,matches=True,enabled=mode!='Disable')
            return dict(self.task)
        guards = [patch.dict('sys.modules', winreg=self.registry),
                  patch('bridge.daily_startup._registry_value', side_effect=lambda key, name, **_: self.values.get(name)),
                  patch('bridge.daily_startup.registered_chrome', return_value=Path(self.config['chrome_exe'])),
                  patch('bridge.daily_startup.validate_browser'),
                  patch('bridge.daily_startup.load_daily_config', return_value=DailyConfig('app','tenant','a'*32)),
                  patch('bridge.daily_credentials.read_secret', return_value='synthetic-credential'),
                  patch('bridge.daily_startup.login_command', return_value=self.args),
                  patch('bridge.daily_logon_task.invoke', side_effect=lambda *_,**__:dict(self.task)),
                  patch('bridge.daily_logon_task.change', side_effect=change_task)]
        for guard in guards:
            guard.start();self.addCleanup(guard.stop)

    def test_install_is_idempotent_and_disable_removes_only_own_entry(self):
        self.values[RUN_NAME] = subprocess.list2cmdline(self.args)
        result = install(self.root)
        self.assertTrue(result['enabled'] and result['login_entry_matches'])
        self.assertNotIn(RUN_NAME, self.values)
        self.assertTrue(self.task['present'] and self.task['enabled'])
        before = dict(self.values)
        self.assertTrue(install(self.root)['login_entry_matches'])
        self.assertEqual(self.values, before)
        result = disable(self.root)
        self.assertFalse(result['enabled'] or result['login_entry_matches'])
        self.assertTrue(result['paused'])
        self.assertEqual(self.values, {'UnrelatedApp': 'keep exactly'})

    def test_foreign_entry_and_too_long_command_are_not_overwritten(self):
        self.values[RUN_NAME] = 'different checkout command'
        before = dict(self.values)
        with self.assertRaisesRegex(BridgeError, 'DAILY_LOGIN_ENTRY_CONFLICT'):
            install(self.root)
        self.assertEqual(before, self.values)
        self.values.pop(RUN_NAME)
        with patch('bridge.daily_startup.login_command', return_value=['x'*261]):
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGIN_COMMAND_TOO_LONG'):
                install(self.root)
        self.assertNotIn(RUN_NAME, self.values)

    def test_failed_registration_keeps_autostart_disabled(self):
        legacy = subprocess.list2cmdline(self.args)
        self.values[RUN_NAME] = legacy
        with patch('bridge.daily_logon_task.change', side_effect=BridgeError('DAILY_LOGON_TASK_ACCESS_DENIED')):
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_ACCESS_DENIED'):
                install(self.root)
        self.assertFalse(settings(self.root)['enabled'])
        self.assertEqual(self.values[RUN_NAME], legacy)

    def test_foreign_scheduled_task_is_not_overwritten(self):
        self.task.update(present=True,matches=False)
        with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_CONFLICT'):
            install(self.root)
        self.assertIsNone(settings(self.root))


if __name__ == '__main__':
    unittest.main()
