"""Offline startup, durable queue gating and current-user launcher boundaries."""
from contextlib import closing
import json
from pathlib import Path
import subprocess
import sqlite3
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
    def test_database_busy_keeps_the_original_child_and_launcher_lock(self):
        from bridge.daily_status import availability as current
        busy = sqlite3.OperationalError('synthetic private message')
        busy.sqlite_errorcode = sqlite3.SQLITE_BUSY
        reads, states, starts = [], [], []
        child = Mock(pid=99, poll=Mock(return_value=None))
        def observe(connection):
            reads.append(1)
            if len(reads) in (2, 3):
                raise busy
            return current(connection)
        def popen(root, args):
            starts.append(args[1])
            return child
        def wait(_):
            value = read_json(self.root / '.local/daily-launcher-state.json')
            states.append(value)
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
                with ProcessLock(self.root / '.local/daily-launcher.lock'):
                    pass
            if len(states) == 4:
                write_json(self.root / '.local/daily-launcher-worker.json',
                           {'worker_id': starts[0], 'code': 'DAILY_SERVICE_CLOSED'})
                child.poll.return_value = 0
        before = self.dump()
        with patch('bridge.daily_startup.availability', side_effect=observe):
            self.assertEqual(supervise(self.root, wait=wait, popen=popen), 'DAILY_SERVICE_CLOSED')
        self.assertEqual(len(starts), 1)
        self.assertEqual([s['code'] for s in states[1:3]], ['DAILY_DATABASE_BUSY_WAITING'] * 2)
        self.assertTrue(all(s['worker_pid'] == 99 and s['worker_id'] == starts[0] for s in states))
        self.assertEqual(before, self.dump())
        logs = (self.root / '.local/daily-startup.log').read_text(encoding='utf8')
        self.assertNotIn('synthetic private message', logs)
        self.assertEqual(logs.count('DAILY_DATABASE_BUSY_WAITING'), 1)
        self.assertEqual(json.loads(logs.splitlines()[0])['sqlite_errorcode'], sqlite3.SQLITE_BUSY)

    def test_pause_during_database_contention_never_spawns_another_worker(self):
        from bridge.daily_status import availability as current
        busy = sqlite3.OperationalError('synthetic')
        busy.sqlite_errorcode = sqlite3.SQLITE_LOCKED
        calls = []
        child = Mock(pid=99, poll=Mock(return_value=None))
        process = Mock(return_value=child)
        def observe(connection):
            calls.append(1)
            if len(calls) == 2:
                raise busy
            return current(connection)
        def wait(_):
            if len(calls) == 1:
                pause(self.root)
            else:
                self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['code'],
                                 'DAILY_DATABASE_BUSY_WAITING')
                child.poll.return_value = 0
        with patch('bridge.daily_startup.availability', side_effect=observe):
            self.assertEqual(supervise(self.root, wait=wait, popen=process), 'DAILY_AUTOSTART_PAUSED')
        process.assert_called_once()
        self.assertTrue(settings(self.root)['paused'])

    def test_noncontention_database_errors_are_not_retried(self):
        for number in (sqlite3.SQLITE_CORRUPT, sqlite3.SQLITE_CANTOPEN, None):
            error = sqlite3.OperationalError('synthetic')
            if number is not None:
                error.sqlite_errorcode = number
            process, wait = Mock(), Mock()
            with patch('bridge.daily_startup.availability', side_effect=error):
                with self.assertRaises(sqlite3.OperationalError):
                    supervise(self.root, wait=wait, popen=process)
            process.assert_not_called()
            wait.assert_not_called()

    def test_replacement_waits_for_orphan_still_loading_sdk(self):
        before = self.dump()
        process = Mock()
        def wait(_):
            self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['code'],
                             'DAILY_WORKER_OWNED_WAITING')
            pause(self.root)
        with ProcessLock(self.root / '.local/daily-worker.lock'):
            self.assertEqual(supervise(self.root, wait=wait, popen=process), 'DAILY_AUTOSTART_PAUSED')
        process.assert_not_called()
        self.assertEqual(before, self.dump())

    def test_worker_lock_covers_sdk_start_and_releases_after_return(self):
        from bridge.daily_startup import worker
        path = self.root / '.local/result.json'
        def run(*args, **kwargs):
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
                with ProcessLock(self.root / '.local/daily-worker.lock'):
                    pass
            return {'state': 'CLOSED'}
        with patch('bridge.daily_entry.run_daily', side_effect=run), \
             patch('bridge.daily_credentials.read_secret', return_value='synthetic'):
            self.assertEqual(worker(self.root, path, worker_id='a'*32), 'DAILY_SERVICE_CLOSED')
        with ProcessLock(self.root / '.local/daily-worker.lock'):
            pass

    def test_unexpected_startup_error_records_safe_type_and_locations(self):
        from bridge.daily_startup import login_main
        error = sqlite3.OperationalError('secret user message')
        error.sqlite_errorcode = sqlite3.SQLITE_CANTOPEN
        fake_sys = types.SimpleNamespace()
        with patch('bridge.daily_startup.sys', fake_sys), \
             patch('bridge.daily_startup.supervise', side_effect=error):
            self.assertEqual(login_main(self.root, ['--scheduled']), 2)
        fake_sys.stdin.close()
        text = (self.root / '.local/daily-startup.log').read_text(encoding='utf8')
        record = json.loads(text)
        self.assertEqual(record['exception_type'], 'OperationalError')
        self.assertEqual(record['sqlite_errorcode'], sqlite3.SQLITE_CANTOPEN)
        self.assertTrue(record['frames'])
        self.assertNotIn('secret user message', text)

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
            write_json(root / '.local/daily-launcher-worker.json', {'code': 'ATTACHMENT_SDK_START_FAILED', 'retry': True, 'worker_id': args[1]})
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
            write_json(root / '.local/daily-launcher-worker.json', {'code': 'DAILY_SERVICE_CLOSED', 'retry': False, 'worker_id': args[1]})
            return Mock(poll=lambda: 0)
        supervise(self.root, wait=lambda _: None, popen=popen)
        self.assertEqual(len(starts), 1)

    def test_worker_preserves_runtime_failure_instead_of_reporting_normal_close(self):
        from bridge.daily_startup import worker
        path = self.root / '.local/result.json'
        with patch('bridge.daily_entry.run_daily', return_value={'state': 'FAILED', 'code': 'ATTACHMENT_SDK_RUNTIME_FAILED'}) as run, \
             patch('bridge.daily_credentials.read_secret', return_value='synthetic'):
            worker(self.root, path, worker_id='a'*32)
        self.assertEqual(read_json(path), {'code': 'ATTACHMENT_SDK_RUNTIME_FAILED', 'retry': True, 'worker_id': 'a'*32})
        run.assert_called_once_with(self.root, 'synthetic', worker_id='a'*32)

    def test_scheduler_restarts_only_supervisor_crashes_not_deliberate_stops(self):
        from bridge.daily_startup import login_main
        for outcome, expected in (('DAILY_AUTOSTART_PAUSED', 0), ('DAILY_SERVICE_CLOSED', 0),
                                  ('DAILY_WORKER_RESTART_EXHAUSTED', 0),
                                  (BridgeError('GATEWAY_ALREADY_RUNNING'), 0), (RuntimeError('synthetic crash'), 2)):
            fake_sys = types.SimpleNamespace()
            with patch('bridge.daily_startup.sys', fake_sys), \
                 patch('bridge.daily_startup.supervise', side_effect=outcome if isinstance(outcome, Exception) else None,
                       return_value=outcome):
                self.assertEqual(login_main(self.root, ['--scheduled']), expected)
            fake_sys.stdin.close()

    def test_killed_worker_empty_or_previous_result_restarts_with_backoff(self):
        for stale in (None, {'worker_id': 'previous', 'code': 'DAILY_SERVICE_CLOSED', 'retry': False}):
            with self.subTest(stale=stale):
                pause(self.root, False)
                write_json(self.root / '.local/daily-launcher-state.json', {})
                now, starts = [2000], []
                def popen(root, args):
                    starts.append((now[0], args[1]))
                    if len(starts) == 1 and stale is not None:
                        write_json(root / '.local/daily-launcher-worker.json', stale)
                    elif len(starts) == 2:
                        write_json(root / '.local/daily-launcher-worker.json',
                                   {'worker_id': args[1], 'code': 'DAILY_SERVICE_CLOSED', 'retry': False})
                    return Mock(poll=lambda: 9 if len(starts) == 1 else 0)
                with patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]):
                    self.assertEqual(supervise(self.root, wait=lambda delay: now.__setitem__(0, now[0]+delay), popen=popen),
                                     'DAILY_SERVICE_CLOSED')
                self.assertEqual([x[0] for x in starts], [2000, 2032])
                self.assertNotEqual(starts[0][1], starts[1][1])

    def test_worker_crash_loop_is_bounded_and_does_not_touch_business_records(self):
        self.f.start()
        before = self.dump()
        starts, now = [], [2000]
        def popen(root, args):
            starts.append(now[0])
            return Mock(poll=lambda: 9)
        with patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]):
            code = supervise(self.root, wait=lambda delay: now.__setitem__(0, now[0]+delay), popen=popen)
        self.assertEqual(code, 'DAILY_WORKER_RESTART_EXHAUSTED')
        self.assertEqual(len(starts), 6)
        self.assertEqual([b-a for a,b in zip(starts, starts[1:])], [32, 62, 122, 242, 302])
        self.assertEqual(before, self.dump())

    def test_disable_during_crash_backoff_prevents_new_worker_even_for_manual(self):
        starts, now = [], [2000]
        def popen(root, args):
            starts.append(now[0])
            return Mock(poll=lambda: 9)
        def wait(delay):
            now[0] += delay
            if now[0] >= 2010:
                write_json(self.config_path, {**settings(self.root), 'enabled': False})
        with patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]):
            self.assertEqual(supervise(self.root, manual=True, wait=wait, popen=popen), 'DAILY_AUTOSTART_PAUSED')
        self.assertEqual(starts, [2000])

    def test_scheduler_replacement_waits_for_existing_gateway_lock_without_mutation(self):
        self.f.start()
        before = self.dump()
        process = Mock()
        with ProcessLock(self.root / '.local/gateway.lock'):
            supervise(self.root, wait=lambda _: pause(self.root), popen=process)
        process.assert_not_called()
        self.assertEqual(before, self.dump())

    def test_background_task_upgrade_failure_keeps_pause_and_does_not_spawn(self):
        pause(self.root)
        with patch('bridge.daily_logon_task.change', side_effect=BridgeError('DAILY_LOGON_TASK_ACCESS_DENIED')), \
             patch('bridge.daily_startup.spawn') as spawn:
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_ACCESS_DENIED'):
                start_background(self.root)
        self.assertTrue(settings(self.root)['paused'])
        spawn.assert_not_called()

    def test_background_run_failure_restores_pause_without_direct_process_fallback(self):
        pause(self.root)
        with patch('bridge.daily_logon_task.change', side_effect=[{'enabled': True}, BridgeError('DAILY_LOGON_TASK_UNAVAILABLE')]) as change, \
             patch('bridge.daily_startup.spawn') as spawn:
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_UNAVAILABLE'):
                start_background(self.root)
        self.assertEqual([call.args[1] for call in change.call_args_list], ['Upgrade', 'Run'])
        self.assertTrue(settings(self.root)['paused'])
        spawn.assert_not_called()

    def test_background_run_ack_and_unowned_fresh_gateway_are_not_ready(self):
        self.health(connected=True, at=time.time())
        now = [2000]
        with patch('bridge.daily_logon_task.change', return_value={'enabled': True}), \
             patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]), \
             patch('bridge.daily_startup.time.sleep', side_effect=lambda delay: now.__setitem__(0, now[0]+delay)), \
             patch('bridge.daily_startup.status', return_value={}), patch('bridge.daily_startup.spawn') as spawn:
            result = start_background(self.root)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], 'DAILY_SERVICE_START_PENDING')
        spawn.assert_not_called()

    def scheduled_ready(self):
        self.health(connected=True, at=time.time())
        with self.store.transaction() as c:
            value = json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()[0])
            value.update(process_id=125, launcher_worker_id='owned-worker')
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'", (json.dumps(value),))
        write_json(self.root / '.local/daily-launcher-state.json',
                   {'contract': 3, 'pid': 123, 'worker_pid': 124, 'gateway_pid': 125,
                    'worker_id': 'owned-worker', 'gateway_run_id': 'run',
                    'at': time.time(), 'code': 'DAILY_LISTENER_ONLINE'})
        write_json(self.root / '.local/daily-login-entry.json', {'mode': 'scheduled', 'pid': 123})

    def test_background_ready_requires_scheduler_state_and_current_launcher_heartbeat(self):
        self.scheduled_ready()
        with patch('bridge.daily_logon_task.change', return_value={'enabled': True}) as change, \
             patch('bridge.daily_logon_task.invoke', return_value={'matches': True, 'enabled': True, 'state': 4}), \
             patch('bridge.daily_startup.spawn') as spawn, ProcessLock(self.root / '.local/daily-launcher.lock'):
            result = start_background(self.root)
        self.assertTrue(result['ok'])
        self.assertEqual(result['startup_owner'], 'WINDOWS_TASK_SCHEDULER')
        self.assertEqual([call.args[1] for call in change.call_args_list], ['Upgrade', 'Run'])
        spawn.assert_not_called()

    def test_background_transient_snapshot_contention_observes_same_start(self):
        for filename in ('daily-launcher-state.json', 'daily-login-entry.json'):
            with self.subTest(filename=filename):
                self.scheduled_ready()
                reads = []
                def observe(path, *args):
                    if Path(path).name == filename:
                        reads.append(path)
                        if len(reads) < 3:
                            raise PermissionError('synthetic file contention')
                    return read_json(path, *args)
                with patch('bridge.daily_startup.read_json', side_effect=observe), \
                     patch('bridge.daily_startup.time.sleep') as sleep, \
                     patch('bridge.daily_logon_task.change', return_value={'enabled': True}) as change, \
                     patch('bridge.daily_logon_task.invoke', return_value={'matches': True, 'enabled': True, 'state': 4}), \
                     patch('bridge.daily_startup.spawn') as spawn, ProcessLock(self.root / '.local/daily-launcher.lock'):
                    result = start_background(self.root)
                self.assertTrue(result['ok'])
                self.assertEqual(result['startup_owner'], 'WINDOWS_TASK_SCHEDULER')
                self.assertEqual(len(reads), 3)
                self.assertEqual([call.args for call in sleep.call_args_list], [(.1,), (.1,)])
                self.assertEqual([call.args[1] for call in change.call_args_list], ['Upgrade', 'Run'])
                spawn.assert_not_called()

    def test_background_unreadable_snapshot_does_not_repeat_or_undo_start(self):
        for filename in ('daily-launcher-state.json', 'daily-login-entry.json'):
            with self.subTest(filename=filename):
                self.scheduled_ready()
                pause(self.root)
                saved = read_json(self.root / '.local/daily-launcher-state.json')
                reads = []
                def observe(path, *args):
                    if Path(path).name == filename:
                        reads.append(path)
                        raise PermissionError('synthetic inaccessible file')
                    return read_json(path, *args)
                with patch('bridge.daily_startup.read_json', side_effect=observe), \
                     patch('bridge.daily_startup.time.sleep') as sleep, \
                     patch('bridge.daily_logon_task.change', return_value={'enabled': True}) as change, \
                     patch('bridge.daily_startup.spawn') as spawn, ProcessLock(self.root / '.local/daily-launcher.lock'):
                    with self.assertRaisesRegex(BridgeError, 'DAILY_STARTUP_OBSERVATION_UNAVAILABLE'):
                        start_background(self.root)
                self.assertEqual(len(reads), 3)
                self.assertEqual(sleep.call_count, 2)
                self.assertEqual([call.args[1] for call in change.call_args_list], ['Upgrade', 'Run'])
                self.assertFalse(settings(self.root)['paused'])
                self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json'), saved)
                spawn.assert_not_called()

    def test_background_invalid_snapshot_remains_invalid_without_read_retry(self):
        self.scheduled_ready()
        (self.root / '.local/daily-launcher-state.json').write_text('{', encoding='utf-8')
        with patch('bridge.daily_startup.time.sleep') as sleep, \
             patch('bridge.daily_logon_task.change', return_value={'enabled': True}) as change, \
             patch('bridge.daily_startup.spawn') as spawn, ProcessLock(self.root / '.local/daily-launcher.lock'):
            with self.assertRaisesRegex(BridgeError, 'DAILY_STARTUP_FILE_INVALID'):
                start_background(self.root)
        self.assertEqual([call.args[1] for call in change.call_args_list], ['Upgrade', 'Run'])
        sleep.assert_not_called()
        spawn.assert_not_called()

    def test_configuration_read_failure_is_not_retried_or_started(self):
        pause(self.root)
        saved = self.config_path.read_bytes()
        with patch('bridge.daily_startup.read_json', side_effect=PermissionError('synthetic config denial')) as read, \
             patch('bridge.daily_startup.time.sleep') as sleep, \
             patch('bridge.daily_logon_task.change') as change:
            with self.assertRaises(PermissionError):
                start_background(self.root)
        self.assertEqual(read.call_count, 1)
        self.assertEqual(self.config_path.read_bytes(), saved)
        sleep.assert_not_called()
        change.assert_not_called()

    def test_status_snapshot_retries_are_read_only_and_exhaustion_is_explicit(self):
        from bridge.daily_startup import status
        for filename in ('daily-launcher-state.json', 'daily-login-entry.json'):
            for permanent in (False, True):
                with self.subTest(filename=filename, permanent=permanent):
                    self.scheduled_ready()
                    saved = self.config_path.read_bytes()
                    reads = []
                    def observe(path, *args):
                        if Path(path).name == filename:
                            reads.append(path)
                            if permanent or len(reads) < 3:
                                raise PermissionError('synthetic snapshot denial')
                        return read_json(path, *args)
                    with patch('bridge.daily_startup.read_json', side_effect=observe), \
                         patch('bridge.daily_startup.time.sleep') as sleep, \
                         patch('bridge.daily_startup.login_command', return_value=['synthetic']), \
                         patch('bridge.daily_startup._registry_value', return_value=None), \
                         patch('bridge.daily_logon_task.invoke', return_value={'present': True, 'matches': True, 'enabled': True}), \
                         patch('bridge.daily_logon_task.change') as change, patch('bridge.daily_startup.spawn') as spawn:
                        if permanent:
                            with self.assertRaisesRegex(BridgeError, 'DAILY_STARTUP_OBSERVATION_UNAVAILABLE'):
                                status(self.root)
                        else:
                            result = status(self.root)
                            self.assertEqual(result['launcher_code'], 'DAILY_LISTENER_ONLINE')
                            self.assertEqual(result['bootstrap'], {'mode': 'scheduled', 'pid': 123})
                    self.assertEqual(len(reads), 3)
                    self.assertEqual(sleep.call_count, 2)
                    self.assertEqual(self.config_path.read_bytes(), saved)
                    change.assert_not_called()
                    spawn.assert_not_called()

    def test_snapshot_missing_and_unrelated_io_errors_keep_their_meaning(self):
        from bridge.daily_startup import _read_startup_observation
        path = self.root / '.local/daily-login-entry.json'
        self.assertEqual(_read_startup_observation(path), {})
        with patch('bridge.daily_startup.read_json', side_effect=OSError('synthetic io failure')) as read, \
             patch('bridge.daily_startup.time.sleep') as sleep:
            with self.assertRaisesRegex(OSError, 'synthetic io failure'):
                _read_startup_observation(path)
        self.assertEqual(read.call_count, 1)
        sleep.assert_not_called()

    def test_scheduler_supervisor_cannot_claim_an_existing_manual_gateway(self):
        self.health(connected=True, at=time.time())
        observed = []
        def wait(_):
            observed.append(read_json(self.root / '.local/daily-launcher-state.json'))
            pause(self.root)
        process = Mock()
        supervise(self.root, wait=wait, popen=process)
        process.assert_not_called()
        self.assertEqual(observed[0]['code'], 'DAILY_GATEWAY_OWNED_WAITING')
        self.assertIsNone(observed[0]['worker_pid'])
        self.assertIsNone(observed[0]['gateway_run_id'])

    def test_dead_child_with_fresh_old_heartbeat_is_never_reported_online(self):
        observed = []
        def popen(root, args):
            self.health(connected=True, at=time.time())
            with self.store.transaction() as c:
                value = json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()[0])
                value.update(process_id=125, launcher_worker_id=args[1])
                c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'", (json.dumps(value),))
            return Mock(pid=124, poll=lambda: 9)
        def wait(_):
            observed.append(read_json(self.root / '.local/daily-launcher-state.json'))
            if len(observed) == 2: pause(self.root)
        supervise(self.root, wait=wait, popen=popen)
        self.assertEqual(observed[-1]['code'], 'DAILY_GATEWAY_OWNED_WAITING')
        self.assertIsNone(observed[-1]['gateway_run_id'])

    def test_periodic_trigger_preserves_normal_close_and_exhausted_worker_budget(self):
        for code in ('DAILY_SERVICE_CLOSED', 'DAILY_WORKER_RESTART_EXHAUSTED', 'FEISHU_APP_SECRET_MISSING'):
            saved = {'code': code, 'at': 2000, 'supervisor_restart_attempt': 2}
            write_json(self.root / '.local/daily-launcher-state.json', saved)
            spawn = Mock()
            self.assertEqual(supervise(self.root, popen=spawn), code)
            spawn.assert_not_called()
            self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json'), saved)

    def test_supervisor_crashes_have_persistent_backoff_and_a_finite_budget(self):
        class SimulatedCrash(Exception): pass
        now, starts = [2000], []
        def popen(root, args):
            starts.append(now[0])
            return Mock(pid=123, poll=lambda: None)
        def wait(delay):
            state = read_json(self.root / '.local/daily-launcher-state.json')
            if state['code'] == 'DAILY_LISTENER_STARTING': raise SimulatedCrash()
            now[0] += delay
        with patch('bridge.daily_startup.time.time', side_effect=lambda: now[0]), \
             patch('bridge.daily_startup.time.monotonic', side_effect=lambda: now[0]):
            for _ in range(4):
                with self.assertRaises(SimulatedCrash): supervise(self.root, wait=wait, popen=popen)
            self.assertEqual(supervise(self.root, wait=wait, popen=popen), 'DAILY_SUPERVISOR_RESTART_EXHAUSTED')
            self.assertEqual(supervise(self.root, wait=wait, popen=popen), 'DAILY_SUPERVISOR_RESTART_EXHAUSTED')
        self.assertEqual(starts, [2000, 2030, 2090, 2210])
        self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['supervisor_restart_attempt'], 3)

    def test_stop_during_supervisor_backoff_preserves_stop_and_count(self):
        write_json(self.root / '.local/daily-launcher-state.json',
                   {'at': 2000, 'code': 'DAILY_LISTENER_ONLINE', 'supervisor_restart_attempt': 1})
        process = Mock()
        with patch('bridge.daily_startup.time.time', return_value=2001):
            self.assertEqual(supervise(self.root, wait=lambda _: pause(self.root), popen=process), 'DAILY_AUTOSTART_PAUSED')
        process.assert_not_called()
        self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['supervisor_restart_attempt'], 2)
        supervise(self.root, popen=process)
        process.assert_not_called()

    def test_explicit_background_alone_resets_terminal_launcher_after_task_validation(self):
        saved = {'code': 'DAILY_SUPERVISOR_RESTART_EXHAUSTED', 'at': 2000, 'supervisor_restart_attempt': 3}
        write_json(self.root / '.local/daily-launcher-state.json', saved)
        def change(root, mode):
            if mode == 'Upgrade':
                self.assertEqual(read_json(root / '.local/daily-launcher-state.json'), saved)
                return {'enabled': True}
            self.assertEqual(read_json(root / '.local/daily-launcher-state.json')['code'], 'DAILY_MANUAL_START_REQUESTED')
            raise BridgeError('DAILY_LOGON_TASK_ACCESS_DENIED')
        with patch('bridge.daily_logon_task.change', side_effect=change):
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_ACCESS_DENIED'): start_background(self.root)
        self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json'), saved)

    def orphan_worker(self, **changes):
        identity = {'run_id': 'b'*32, 'process_id': 123, 'launcher_worker_id': 'c'*32}
        value = {'mode': 'daily', 'state': 'RUNNING', 'connected': True,
                 'heartbeat': time.time(), **identity, **changes}
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)", (json.dumps(value),))
        write_json(self.root / '.local/daily-launcher-state.json', {
            'contract': 3, 'code': 'DAILY_GATEWAY_OWNED_WAITING', 'at': time.time(),
            'observed_worker': identity, 'supervisor_restart_attempt': 2})
        return identity

    def test_paused_or_disabled_replacement_waits_for_own_busy_orphan_then_stops_it(self):
        for flags in ({'paused': True}, {'enabled': False}):
            with self.subTest(flags=flags):
                self.f.start(user='alice' if flags.get('paused') else 'bob')
                with self.store.transaction() as c:
                    c.execute("UPDATE tasks SET state='RUNNING' WHERE state='QUEUED'")
                    c.execute("DELETE FROM runtime_health WHERE key='daily_stop'")
                identity = self.orphan_worker()
                write_json(self.config_path, {**self.config, **flags})
                stages, process = [], Mock()
                def wait(_):
                    stages.append(read_json(self.root / '.local/daily-launcher-state.json')['code'])
                    with self.store.transaction() as c:
                        stop = c.execute("SELECT value FROM runtime_health WHERE key='daily_stop'").fetchone()
                        if len(stages) == 1:
                            self.assertIsNone(stop)
                            c.execute("UPDATE tasks SET state='FAILED' WHERE state='RUNNING'")
                        else:
                            self.assertEqual(json.loads(stop[0]), {'run_id': identity['run_id'], 'requested': True})
                            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'",
                                      (json.dumps({'state': 'CLOSED', **identity}),))
                self.assertEqual(supervise(self.root, wait=wait, popen=process), 'DAILY_AUTOSTART_PAUSED')
                self.assertEqual(stages, ['DAILY_STOP_WAITING_FOR_IDLE']*2)
                self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['supervisor_restart_attempt'], 2)
                process.assert_not_called()

    def test_paused_replacement_does_not_stop_a_different_worker_or_run(self):
        for changes in ({'run_id': 'd'*32}, {'process_id': 456}, {'launcher_worker_id': 'e'*32}):
            self.orphan_worker(**changes)
            pause(self.root)
            before = self.dump()
            process = Mock()
            self.assertEqual(supervise(self.root, popen=process), 'DAILY_AUTOSTART_PAUSED')
            process.assert_not_called()
            self.assertEqual(self.dump(), before)

    def test_stale_orphan_keeps_pending_stop_only_while_gateway_lock_is_held(self):
        identity = self.orphan_worker(heartbeat=1)
        pause(self.root)
        process = Mock()
        with ProcessLock(self.root / '.local/gateway.lock'):
            def wait(_):
                self.assertEqual(read_json(self.root / '.local/daily-launcher-state.json')['code'], 'DAILY_STOP_WAITING_FOR_IDLE')
                with self.store.transaction() as c:
                    self.assertIsNone(c.execute("SELECT 1 FROM runtime_health WHERE key='daily_stop'").fetchone())
                    c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'",
                              (json.dumps({'state': 'CLOSED', **identity}),))
            self.assertEqual(supervise(self.root, wait=wait, popen=process), 'DAILY_AUTOSTART_PAUSED')
        self.orphan_worker(heartbeat=1)
        self.assertEqual(supervise(self.root, popen=process), 'DAILY_AUTOSTART_PAUSED')
        process.assert_not_called()

    def test_explicit_start_retains_verified_orphan_without_resetting_business_state(self):
        from bridge.daily_startup import manual_start_record, known_worker
        identity = self.orphan_worker()
        before = self.dump()
        previous, request = manual_start_record(self.root)
        state = read_json(self.root / '.local/daily-launcher-state.json')
        self.assertEqual(state['request_id'], request)
        self.assertEqual(known_worker(state), identity)
        self.assertEqual(previous['supervisor_restart_attempt'], 2)
        self.assertNotIn('supervisor_restart_attempt', state)
        self.assertEqual(before, self.dump())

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
