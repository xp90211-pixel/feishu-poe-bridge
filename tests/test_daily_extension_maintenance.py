"""Real SQLite/Native state transitions with synthetic process and browser evidence."""
from contextlib import closing
import json
import time
import unittest
from unittest.mock import patch

import test_daily_native as fixture
from test_daily_headless import report
from bridge.daily_extension_maintenance import CAPABILITY, KEY, command, finish, read, verify_process
from bridge.daily_headless import HeadlessGate, admission
from bridge.daily_native import DailyNativeHost
from bridge.daily_startup import write_json
from bridge.daily_status import execution_notice
from bridge.domain import BridgeError


class MaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.f = fixture.DailyNativeTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.host.close()
        self.root, self.store = self.f.root, self.f.f.store
        self.now = time.time()
        self.config = {'v': 2, 'root': str(self.root.resolve()), 'enabled': True, 'paused': False,
                       'chrome_exe': 'C:/Program Files/Google/Chrome/Application/chrome.exe',
                       'user_data_dir': str(self.root / '.local/headless-lab/user-data'), 'profile': 'Default',
                       'extension_id': 'a'*32, 'mode': 'headless', 'binding_id': '1'*32, 'session_floor': 1}
        self.launch = {'binding_id': '1'*32, 'launch_id': '2'*32, 'mode': 'headless', 'state': 'STARTED',
                       'pid': 100, 'process_birth': '100-birth'}
        write_json(self.root / '.local/daily-startup.json', self.config)
        write_json(self.root / '.local/daily-headless-launch.json', self.launch)
        self.worker = {'capability': CAPABILITY, 'worker_id': '3'*32, 'build': 'old-build', 'reloaded_request_id': None}
        self.f.f.service.admission = admission(self.config)
        self.f.health(heartbeat=self.now)
        self.connect(self.worker)
        self.login()
        p = patch('bridge.daily_extension_maintenance.verify_process')
        self.process_check = p.start()
        self.addCleanup(p.stop)

    def connect(self, worker, *, run_id='b'*32):
        self.f.host.close()
        gate = HeadlessGate(self.config, {'launch_id': self.launch['launch_id'], 'browser_pid': self.launch['pid']},
                            clock=lambda: self.now)
        self.f.host = DailyNativeHost(self.root, 'chrome-extension://'+'a'*32+'/',
                                      headless_gate=gate, clock=lambda: self.now)
        self.addCleanup(self.f.host.close)
        self.f.session = None
        self.f.health(heartbeat=self.now, run_id=run_id)
        return self.f.call('hello', headless_capability='dedicated-headless-v1', maintenance=worker)

    def login(self):
        check = self.f.call('login_begin')['check_id']
        self.f.call('login_report', check_id=check, report=report())
        self.f.host.report_health(force=True)

    def cmd(self, mode, **kwargs):
        return command(self.root, mode, clock=lambda: self.now, **kwargs)

    def saved(self):
        with closing(self.store.connect()) as c:
            return read(c)

    def arm(self):
        token = self.cmd('prepare')['request_id']
        self.cmd('reload', request_id=token, expected_build='new-build')
        return token

    def observe(self, token):
        self.f.call('maintenance_begin', request_id=token)
        worker = {**self.worker, 'worker_id': '4'*32, 'build': 'new-build', 'reloaded_request_id': token}
        self.connect(worker)
        return self.f.call('maintenance_observe', request_id=token)

    def test_hold_preserves_new_input_queue_and_prevents_claim_even_with_login_proof(self):
        first = self.cmd('prepare')
        self.assertEqual(self.cmd('prepare'), first)
        self.f.f.start(text='saved while browser maintenance holds claims')
        before = self.f.f.row('SELECT * FROM tasks')
        self.assertEqual(before['state'], 'QUEUED')
        peek = self.f.call('peek')
        self.assertFalse(peek['work_pending'])
        self.assertEqual(peek['maintenance']['state'], 'HELD')
        with closing(self.store.connect()) as c:
            self.assertIn('新问题和附件继续保存', execution_notice(c))
        with self.assertRaisesRegex(BridgeError, 'DAILY_EXTENSION_MAINTENANCE'):
            self.f.call('poll', tab_id=17)
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        self.cmd('reload', request_id=first['request_id'], expected_build='new-build')
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)

    def test_full_reload_requires_new_worker_event_build_live_login_then_explicit_release(self):
        token = self.arm()
        self.assertTrue(self.observe(token)['reload_verified'])
        with self.assertRaisesRegex(BridgeError, 'BROWSER_NOT_READY'):
            self.cmd('complete', request_id=token)
        self.login()
        self.assertFalse(self.f.call('peek')['work_pending'])
        result = self.cmd('complete', request_id=token)
        self.assertTrue(result['reload_verified'])
        self.assertFalse(result['normal_exit_verified'])
        self.assertIsNone(self.f.call('peek')['maintenance'])
        self.f.f.start()
        self.assertIsNotNone(self.f.call('poll', tab_id=17)['job'])

    def test_lost_begin_ack_never_reissues_reload_permit_or_rearms_request(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        for action in [lambda: self.f.call('maintenance_begin', request_id=token),
                       lambda: self.cmd('reload', request_id=token, expected_build='new-build'),
                       lambda: self.cmd('prepare')]:
            with self.assertRaises(BridgeError):
                action()
        self.assertEqual(self.saved()['state'], 'RELOAD_REQUESTED')
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=? AND decision=?',
                                       (KEY, 'reload-intent')).fetchone()[0], 1)

    def test_proven_wrong_build_aborts_only_after_live_verification_and_normal_shutdown(self):
        token=self.arm();self.f.call('maintenance_begin',request_id=token)
        intent=self.saved()
        worker={**self.worker,'worker_id':'4'*32,'reloaded_request_id':token}
        self.connect(worker);self.f.host.close()
        value=self.cmd('abort-build',request_id=token,expected_build='old-build')
        self.assertTrue(value['deployment_aborted']);self.assertTrue(value['maintenance_hold'])
        self.assertEqual(value['failed_deployment_build'],'new-build')
        self.assertFalse(value['reload_verified'])
        with self.assertRaises(BridgeError):self.cmd('reload',request_id=token,expected_build='new-build')
        self.connect(worker);self.f.call('maintenance_observe',request_id=token);self.login()
        with self.assertRaisesRegex(BridgeError,'ABORT_REQUIRES_SHUTDOWN'):self.cmd('complete',request_id=token)
        done=self.cmd('complete',request_id=token,quiesce=True)
        self.assertTrue(done['deployment_aborted']);self.assertTrue(done['normal_exit_requested'])
        self.assertFalse(done['normal_exit_verified'])
        self.assertTrue(self.f.call('ping')['headless_stop_requested'])
        with closing(self.store.connect()) as c:
            original=json.loads(c.execute("SELECT previous_state FROM review_audit WHERE object_id=? AND decision='reload-intent'",(token,)).fetchone()[0])
            self.assertEqual(original,intent)
            self.assertEqual(c.execute("SELECT COUNT(*) FROM review_audit WHERE object_id=? AND decision='reload-intent'",(token,)).fetchone()[0],1)

    def test_wrong_build_abort_rejects_unknown_old_worker_foreign_run_stale_or_busy_evidence(self):
        token=self.arm();self.f.call('maintenance_begin',request_id=token)
        worker={**self.worker,'worker_id':'4'*32,'reloaded_request_id':token}
        self.connect(worker);self.f.host.close()
        with closing(self.store.connect()) as c:native=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_native'").fetchone()[0])
        original=self.saved()
        for mutation in ('missing-update','original-worker','foreign-run','stale','wrong-target','busy'):
            with self.subTest(mutation=mutation):
                value=json.loads(json.dumps(native));target='old-build'
                if mutation=='missing-update':value['maintenance']['reloaded_request_id']=None
                if mutation=='original-worker':value['maintenance']['worker_id']=self.worker['worker_id']
                if mutation=='foreign-run':value['gateway_run_id']='f'*32
                if mutation=='stale':value['heartbeat']=self.now-91
                if mutation=='wrong-target':target='not-the-observed-build'
                with self.store.transaction() as c:
                    c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'",(json.dumps(value),))
                    c.execute('UPDATE daily_executor SET clean=? WHERE id=1',(0 if mutation=='busy' else 1,))
                with self.assertRaises(BridgeError):self.cmd('abort-build',request_id=token,expected_build=target)
                self.assertEqual(self.saved(),original)

    def test_failed_login_after_proven_abort_can_close_only_after_normal_exit_and_gateway_stop(self):
        token=self.arm();self.f.call('maintenance_begin',request_id=token)
        worker={**self.worker,'worker_id':'4'*32,'reloaded_request_id':token}
        self.connect(worker);self.cmd('abort-build',request_id=token,expected_build='old-build')
        self.f.call('maintenance_observe',request_id=token);self.f.host.close()
        # Simulate the read failure without inventing a login success.
        with self.store.transaction() as c:
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_headless'",
                      (json.dumps({'state':'REVIEW_REQUIRED','code':'HEADLESS_LOGIN_PAGE_READ_FAILED'}),))
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'",(json.dumps({'state':'CLOSED'}),))
        with patch('bridge.headless_chrome.owned_processes',return_value={100}) as owned, \
             patch('bridge.headless_chrome.validate_metadata') as metadata:
            with self.assertRaisesRegex(BridgeError,'PROFILE_BUSY'):self.cmd('complete-aborted-exit',request_id=token)
            owned.return_value=set();metadata.side_effect=BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
            with self.assertRaisesRegex(BridgeError,'NORMAL_EXIT_REQUIRED'):self.cmd('complete-aborted-exit',request_id=token)
            metadata.side_effect=None
            with self.assertRaises(BridgeError):self.cmd('complete-aborted-exit',request_id='f'*32)
            done=self.cmd('complete-aborted-exit',request_id=token)
        self.assertTrue(done['deployment_aborted']);self.assertTrue(done['normal_exit_verified'])
        self.assertFalse(done['live_rechecked']);self.assertFalse(done['maintenance_hold'])
        with closing(self.store.connect()) as c:
            self.assertEqual(json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_headless'").fetchone()[0])['state'],'REVIEW_REQUIRED')
            from bridge.daily_extension_maintenance import terminal_receipt
            self.assertEqual(terminal_receipt(c,self.config,token)['state'],'COMPLETE')
        self.assertEqual(self.saved()['failed_deployment_build'],'new-build')

    def test_cleanup_permission_is_idle_instance_bound_and_does_not_record_reload_intent(self):
        token = self.arm()
        for _ in range(2):
            self.assertTrue(self.f.call('maintenance_check', request_id=token)['cleanup_permitted'])
        with closing(self.store.connect()) as c:
            self.assertIsNone(c.execute('SELECT 1 FROM review_audit WHERE decision=?', ('reload-intent',)).fetchone())
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_check', request_id='f'*32)
        with self.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=0 WHERE id=1')
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_check', request_id=token)
        self.assertEqual(self.saved()['state'], 'ARMED')

    def test_original_worker_not_called_proof_retains_intent_and_hold_until_explicit_cancel(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        original = self.saved()
        for _ in range(2):
            self.assertTrue(self.f.call('maintenance_not_called', request_id=token)['not_called'])
        self.assertEqual(self.saved()['state'], 'NOT_CALLED')
        self.assertTrue(self.cmd('status')['maintenance_hold'])
        self.assertEqual(self.saved()['requested_at'], original['requested_at'])
        self.f.f.start(text='preserved while an uncalled reload awaits cancellation')
        before = self.f.f.row('SELECT * FROM tasks')
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE'):
            self.f.call('poll', tab_id=17)
        with self.assertRaises(BridgeError):
            self.cmd('reload', request_id=token, expected_build='new-build')
        self.assertEqual(self.cmd('cancel', request_id=token)['state'], 'CANCELLED')
        receipt = self.f.call('maintenance_receipt', request_id=token)
        self.assertTrue(receipt['not_called'])
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        with closing(self.store.connect()) as c:
            for decision in ('reload-intent', 'original-worker-confirmed-not-called', 'cancel-before-reload'):
                self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_id=? AND decision=?',
                                           (token, decision)).fetchone()[0], 1)

    def test_not_called_cannot_be_inferred_from_a_new_worker_run_or_wrong_request(self):
        token = self.arm()
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_not_called', request_id=token)
        self.f.call('maintenance_begin', request_id=token)
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_not_called', request_id='f'*32)
        for worker, run in [({**self.worker, 'worker_id': '5'*32}, 'b'*32),
                            (self.worker, 'e'*32),
                            ({**self.worker, 'reloaded_request_id': token}, 'b'*32)]:
            self.connect(worker, run_id=run)
            with self.assertRaises(BridgeError):
                self.f.call('maintenance_not_called', request_id=token)
            self.assertEqual(self.saved()['state'], 'RELOAD_REQUESTED')
        self.connect({**self.worker, 'reloaded_request_id': 'f'*32})
        # Proof of an older maintenance does not mean this new request was called.
        self.assertTrue(self.f.call('maintenance_not_called', request_id=token)['not_called'])

    def test_not_called_requires_intent_audit_and_cancellation_requires_positive_audit(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        with self.store.transaction() as c:
            intent = c.execute('SELECT * FROM review_audit WHERE object_id=? AND decision=?', (token, 'reload-intent')).fetchone()
            c.execute('DELETE FROM review_audit WHERE object_id=? AND decision=?', (token, 'reload-intent'))
        with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
            self.f.call('maintenance_not_called', request_id=token)
        with self.store.transaction() as c:
            columns = ','.join(intent.keys())
            c.execute('INSERT INTO review_audit('+columns+') VALUES('+','.join('?' for _ in intent)+')', tuple(intent))
        self.f.call('maintenance_not_called', request_id=token)
        with self.store.transaction() as c:
            c.execute('DELETE FROM review_audit WHERE object_id=? AND decision=?',
                      (token, 'original-worker-confirmed-not-called'))
        with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
            self.cmd('cancel', request_id=token)
        self.assertEqual(self.saved()['state'], 'NOT_CALLED')

    def run_finish(self, token, during_wait=lambda: None, *, wait_seconds=2, expected_build='new-build'):
        ticks = [0]
        def pause(seconds):
            ticks[0] += seconds
            during_wait()
        return finish(self.root, request_id=token, expected_build=expected_build, wait_seconds=wait_seconds,
                      clock=lambda: self.now, monotonic=lambda: ticks[0], pause=pause)

    def test_finish_arms_once_waits_for_new_worker_login_and_completes_the_existing_request(self):
        token = self.cmd('prepare')['request_id']
        def update():
            self.observe(token)
            self.login()
        result = self.run_finish(token, update)
        self.assertEqual(result['state'], 'COMPLETE')
        self.assertTrue(result['live_rechecked'])
        self.assertFalse(result['maintenance_hold'])
        self.assertFalse(self.run_finish(token)['live_rechecked'])
        with closing(self.store.connect()) as c:
            for decision in ('arm-reload-after-deployment', 'reload-intent', 'new-worker-update-observed',
                             'release-after-live-verification'):
                self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_id=? AND decision=?',
                                           (token, decision)).fetchone()[0], 1)

    def test_finish_reentry_never_rearms_or_reloads_an_armed_or_uncertain_request(self):
        token = self.arm()
        armed = self.run_finish(token)
        self.assertFalse(armed['ok'])
        self.assertEqual(armed['phase'], 'WAITING_FOR_WORKER')
        self.f.call('maintenance_begin', request_id=token)
        for _ in range(2):
            result = self.run_finish(token)
            self.assertEqual(result['code'], 'DAILY_MAINTENANCE_WAIT_TIMEOUT')
            self.assertEqual(result['phase'], 'UNCERTAIN')
            self.assertTrue(result['maintenance_hold'])
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE decision=?', ('reload-intent',)).fetchone()[0], 1)

    def test_finish_reports_not_called_and_does_not_release_or_retry_it(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        self.f.call('maintenance_not_called', request_id=token)
        result = self.run_finish(token)
        self.assertFalse(result['ok'])
        self.assertEqual(result['phase'], 'NOT_CALLED')
        self.assertTrue(result['maintenance_hold'])
        self.assertFalse(result['reload_verified'])

    def test_finish_keeps_verified_held_until_login_and_recovers_a_later_worker_in_same_browser(self):
        token = self.arm()
        self.observe(token)
        pending = self.run_finish(token, wait_seconds=0)
        self.assertEqual(pending['phase'], 'VERIFIED_HELD')
        self.assertTrue(pending['maintenance_hold'])
        self.connect({**self.worker, 'worker_id': '6'*32, 'build': 'new-build', 'reloaded_request_id': token})
        self.login()
        result = self.run_finish(token)
        self.assertEqual(result['state'], 'COMPLETE')
        self.assertEqual(self.saved()['completion_mode'], 'recover')
        self.assertTrue(result['live_rechecked'])

    def test_finish_rejects_changed_request_build_stop_and_cross_run_before_releasing(self):
        token = self.arm()
        self.observe(token)
        self.login()
        for args in [dict(token='f'*32), dict(token=token, expected_build='different-build')]:
            with self.assertRaisesRegex(BridgeError, 'REQUEST_CHANGED'):
                self.run_finish(**args)
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'paused': True})
        with self.assertRaisesRegex(BridgeError, 'NOT_ACTIVE'):
            self.run_finish(token)
        write_json(self.root / '.local/daily-startup.json', self.config)
        self.connect({**self.worker, 'worker_id': '4'*32, 'build': 'new-build', 'reloaded_request_id': token}, run_id='e'*32)
        self.login()
        with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
            self.run_finish(token)
        self.assertEqual(self.saved()['state'], 'VERIFIED')

    def test_observation_ack_can_be_read_again_without_another_reload_or_audit(self):
        token = self.arm()
        first = self.observe(token)
        second = self.f.call('maintenance_observe', request_id=token)
        self.assertEqual(second['seq'], first['seq']+1)
        self.assertEqual({k: v for k, v in second.items() if k != 'seq'},
                         {k: v for k, v in first.items() if k != 'seq'})
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=? AND decision=?',
                                       (KEY, 'new-worker-update-observed')).fetchone()[0], 1)

    def test_event_alone_same_worker_wrong_build_or_wrong_request_cannot_verify(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        for update in [{'worker_id': '3'*32, 'build': 'new-build', 'reloaded_request_id': token},
                       {'worker_id': '4'*32, 'build': 'old-build', 'reloaded_request_id': token},
                       {'worker_id': '4'*32, 'build': 'new-build', 'reloaded_request_id': None},
                       {'worker_id': '4'*32, 'build': 'new-build', 'reloaded_request_id': 'f'*32}]:
            self.connect({**self.worker, **update})
            with self.assertRaisesRegex(BridgeError, 'RELOAD_NOT_VERIFIED'):
                self.f.call('maintenance_observe', request_id=token)
            self.assertEqual(self.saved()['state'], 'RELOAD_REQUESTED')

    def test_dirty_or_submitted_queue_cannot_be_called_idle(self):
        self.f.f.start()
        with self.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET submission_id=?", ('d'*32,))
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_BUSY'):
            self.cmd('prepare')
        with self.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET submission_id=NULL')
            c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_BUSY'):
            self.cmd('prepare')
        self.assertFalse(self.saved())

    def test_complete_cannot_clear_stop_login_failure_changed_run_or_stale_handshake(self):
        token = self.arm()
        self.observe(token)
        self.login()
        with closing(self.store.connect()) as c:
            baseline = {key: read(c, key) for key in ('daily_headless', 'daily_native', 'daily_gateway')}
        for key, change in [('daily_headless', {'state': 'LOGIN_REQUIRED'}),
                            ('daily_gateway', {'heartbeat': self.now-9}),
                            ('daily_native', {'gateway_run_id': 'f'*32}),
                            ('daily_stop', {'run_id': 'b'*32, 'requested': True}),
                            ('daily_browser_preference', {'enabled': False})]:
            with self.store.transaction() as c:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',
                          (key, json.dumps({**baseline.get(key, {}), **change})))
            with self.assertRaises(BridgeError):
                self.cmd('complete', request_id=token)
            self.assertEqual(self.saved()['state'], 'VERIFIED')
            with self.store.transaction() as c:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (key, json.dumps(baseline.get(key, {}))))
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'paused': True})
        with self.assertRaisesRegex(BridgeError, 'NOT_ACTIVE'):
            self.cmd('complete', request_id=token)

    def test_status_is_read_only_and_does_not_infer_current_readiness(self):
        token = self.arm()
        self.observe(token)
        self.f.host.close()
        before = self.saved()
        result = self.cmd('status')
        self.assertEqual(before, self.saved())
        self.assertTrue(result['reload_verified'])
        self.assertTrue(result['maintenance_hold'])
        self.assertFalse(result['live_rechecked'])
        self.assertFalse(result['normal_exit_verified'])
        self.assertEqual(result['state'], 'VERIFIED')

    def test_arbitrary_worker_payload_and_wrong_request_are_rejected(self):
        with self.assertRaisesRegex(BridgeError, 'WORKER_INVALID'):
            self.connect({**self.worker, 'script': 'anything'})
        self.connect(self.worker)
        self.login()
        self.arm()
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_begin', request_id='f'*32)
        self.assertEqual(self.saved()['state'], 'ARMED')

    def test_stop_between_arm_and_permit_blocks_reload_without_clearing_manual_pause(self):
        token = self.arm()
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'paused': True})
        with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
            self.f.call('maintenance_begin', request_id=token)
        self.assertEqual(self.saved()['state'], 'ARMED')
        from bridge.daily_startup import settings
        self.assertTrue(settings(self.root)['paused'])

    def test_files_received_during_hold_are_saved_and_can_be_submitted_without_browser_claim(self):
        from bridge.daily_files import DailyFileDownloads
        from test_daily_downloads import SyntheticSource, SyntheticStream
        token = self.cmd('prepare')['request_id']
        received = self.f.f.message(user='bob', mid='om_maintenance_file', message_type='file',
            content=json.dumps({'file_key':'synthetic-file','file_name':'ordinary.data','file_size':3}))
        self.assertEqual(received['code'], 'FILE_RECEIVED')
        question = self.f.f.message('keep my file and question', user='bob')
        self.assertEqual(question['code'], 'DRAFT_SAVED')
        self.assertEqual(question['session_id'], received['session_id'])
        source = SyntheticSource()
        source.entries['om_maintenance_file'] = (SyntheticStream(3), 3, False)
        def during_download(_):
            with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_BUSY'):
                self.cmd('reload', request_id=token, expected_build='new-build')
        source.before_open = during_download
        self.assertTrue(DailyFileDownloads(self.f.f.service, source).poll_once())
        self.f.f.deliver()
        started = self.f.f.service.accept_card(self.f.f.callback(question['session_id'], operator='bob'))
        self.assertEqual(started['toast']['type'], 'success')
        self.f.f.deliver()
        batch = self.f.f.row("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'", (question['session_id'],))
        submitted = self.f.f.service.accept_card(self.f.f.callback(question['session_id'], action='submit',
                                               operator='bob', batch_id=batch['id']))
        self.assertEqual(submitted['toast']['type'], 'success')
        before = self.f.f.row('SELECT * FROM tasks')
        self.cmd('reload', request_id=token, expected_build='new-build')
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        self.assertEqual(len(json.loads(before['snapshot'])['files']), 1)
        self.assertFalse(self.f.call('peek')['work_pending'])

    def test_complete_and_quiesce_are_atomic_and_lost_ack_does_not_clear_later_stop(self):
        token = self.arm()
        self.observe(token)
        self.login()
        self.f.f.start(text='queued before normal exit')
        before = self.f.f.row('SELECT * FROM tasks')
        result = self.cmd('complete', request_id=token, quiesce=True)
        self.assertTrue(result['normal_exit_requested'])
        self.assertFalse(result['maintenance_hold'])
        self.assertFalse(result['normal_exit_verified'])
        with closing(self.store.connect()) as c:
            stop = read(c, 'daily_headless_stop')
            self.assertEqual(read(c, 'daily_headless')['state'], 'STOPPING')
            self.assertEqual(stop['launch_id'], self.launch['launch_id'])
        with self.assertRaisesRegex(BridgeError, 'STOP_REQUESTED'):
            self.f.call('poll', tab_id=17)
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        self.assertTrue(self.f.call('headless_quiesce')['shutdown_permitted'])
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'enabled': False, 'paused': True})
        self.process_check.reset_mock()
        self.assertEqual(self.cmd('complete', request_id=token, quiesce=True), {**result, 'live_rechecked': False})
        self.process_check.assert_not_called()
        with closing(self.store.connect()) as c:
            self.assertEqual(read(c, 'daily_headless_stop'), stop)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=? AND decision=?',
                                       (KEY, 'release-after-live-verification')).fetchone()[0], 1)
        with self.assertRaisesRegex(BridgeError, 'REQUEST_CHANGED'):
            self.cmd('complete', request_id=token, quiesce=False)

    def test_final_confirmation_refuses_changed_nonce_worker_and_new_submission_intent(self):
        token = self.arm()
        self.observe(token)
        self.login()
        with self.assertRaisesRegex(BridgeError, 'REQUEST_CHANGED'):
            self.cmd('complete', request_id='f'*32, quiesce=True)
        with self.store.transaction() as c:
            native = read(c, 'daily_native')
            changed = {**native, 'maintenance': {**native['maintenance'], 'build': 'unexpected'}}
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'", (json.dumps(changed),))
        with self.assertRaisesRegex(BridgeError, 'RELOAD_NOT_VERIFIED'):
            self.cmd('complete', request_id=token, quiesce=True)
        with self.store.transaction() as c:
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'", (json.dumps(native),))
        self.f.f.start()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET submission_id=?', ('f'*32,))
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_BUSY'):
            self.cmd('complete', request_id=token, quiesce=True)
        self.assertEqual(self.saved()['state'], 'VERIFIED')
        with closing(self.store.connect()) as c:
            self.assertFalse(read(c, 'daily_headless_stop'))

    def test_prepare_can_be_abandoned_once_without_touching_queue_or_stop_flags(self):
        token = self.cmd('prepare')['request_id']
        self.f.f.start(text='keep this queued question')
        before = self.f.f.row('SELECT * FROM tasks')
        cancelled = self.cmd('cancel', request_id=token)
        self.assertEqual(cancelled['state'], 'CANCELLED')
        self.assertEqual(self.cmd('cancel', request_id=token), cancelled)
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        self.assertTrue(self.f.call('peek')['work_pending'])
        self.assertIsNotNone(self.f.call('poll', tab_id=17)['job'])
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=? AND decision=?',
                                      (KEY, 'cancel-before-reload')).fetchone()[0], 1)
            self.assertFalse(read(c, 'daily_headless_stop'))

    def test_prepare_stop_new_run_can_cancel_without_enabling_disabled_service(self):
        token = self.cmd('prepare')['request_id']
        self.f.f.start(text='preserve through explicit Stop and Background')
        before = self.f.f.row('SELECT * FROM tasks')
        self.f.host.close()
        paused = {**self.config, 'paused': True, 'enabled': False}
        write_json(self.root / '.local/daily-startup.json', paused)
        stop = {'run_id': 'b'*32, 'requested': True}
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_stop',?)", (json.dumps(stop),))
        self.f.health(run_id='e'*32, heartbeat=self.now)
        self.cmd('cancel', request_id=token)
        from bridge.daily_startup import settings
        self.assertEqual(settings(self.root), paused)
        with closing(self.store.connect()) as c:
            self.assertEqual(read(c, 'daily_stop'), stop)
            self.assertEqual(read(c, 'daily_native')['state'], 'CLOSED')
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)
        # Only this independent, explicit Background-equivalent action resumes.
        write_json(self.root / '.local/daily-startup.json', self.config)
        self.connect(self.worker, run_id='e'*32)
        self.login()
        self.assertIsNotNone(self.f.call('poll', tab_id=17)['job'])

    def test_cancel_armed_request_invalidates_a_delayed_permit_but_not_an_unknown_reload(self):
        token = self.arm()
        self.cmd('cancel', request_id=token)
        with self.assertRaises(BridgeError):
            self.f.call('maintenance_begin', request_id=token)
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        before = self.saved()
        with self.assertRaisesRegex(BridgeError, 'CANCEL_NOT_PERMITTED'):
            self.cmd('cancel', request_id=token)
        self.assertEqual(self.saved(), before)

    def test_cancel_requires_exact_nonce_configuration_and_original_audit(self):
        token = self.cmd('prepare')['request_id']
        with self.assertRaisesRegex(BridgeError, 'REQUEST_CHANGED'):
            self.cmd('cancel', request_id='f'*32)
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'binding_id': '9'*32})
        with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
            self.cmd('cancel', request_id=token)
        write_json(self.root / '.local/daily-startup.json', self.config)
        with self.store.transaction() as c:
            c.execute('DELETE FROM review_audit WHERE object_type=?', (KEY,))
        with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
            self.cmd('cancel', request_id=token)
        self.assertEqual(self.saved()['state'], 'HELD')

    def test_new_worker_and_run_can_read_hold_cancel_and_honor_existing_safe_exit(self):
        token = self.cmd('prepare')['request_id']
        self.f.f.start(text='do not claim during control-only reconnect')
        before = self.f.f.row('SELECT * FROM tasks')
        stop = {'binding_id': self.config['binding_id'], 'browser_pid': 100, 'launch_id': self.launch['launch_id']}
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_headless_stop',?)", (json.dumps(stop),))
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_browser_preference',?)", ('{"enabled":false}',))
        hello = self.connect({**self.worker, 'worker_id': '5'*32}, run_id='e'*32)
        self.assertTrue(hello['maintenance']['recovery_required'])
        self.assertFalse(hello['maintenance']['context_matches'])
        self.assertTrue(hello['headless_stop_requested'])
        for action, fields in [('poll', {'tab_id': 17}), ('image_poll', {'task_id': None, 'reader': None}),
                               ('video_link_recover', {'task_id': 'synthetic', 'document_id': 'doc', 'tab_id': 17, 'transfer_id': 'f'*32})]:
            with self.assertRaisesRegex(BridgeError, 'DAILY_EXTENSION_MAINTENANCE'):
                self.f.call(action, **fields)
        with self.assertRaises(BridgeError):
            self.cmd('reload', request_id=token, expected_build='new-build')
        self.assertTrue(self.f.call('headless_quiesce')['shutdown_permitted'])
        self.cmd('cancel', request_id=token)
        with closing(self.store.connect()) as c:
            self.assertEqual(read(c, 'daily_headless_stop'), stop)
            self.assertIs(read(c, 'daily_browser_preference')['enabled'], False)
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)

    def test_same_run_worker_restart_requires_cancel_before_a_new_reload(self):
        token = self.arm()
        hello = self.connect({**self.worker, 'worker_id': '5'*32})
        self.assertTrue(hello['maintenance']['context_matches'])
        self.assertTrue(hello['maintenance']['recovery_required'])
        with self.assertRaisesRegex(BridgeError, 'RELOAD_UNCERTAIN'):
            self.f.call('maintenance_begin', request_id=token)
        self.cmd('cancel', request_id=token)
        self.login()
        new_token = self.arm()
        self.assertNotEqual(new_token, token)
        receipt = self.f.call('maintenance_receipt', request_id=token)
        self.assertEqual(receipt['state'], 'CANCELLED')
        with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
            self.f.call('maintenance_receipt', request_id=new_token)
        self.assertTrue(self.f.call('maintenance_begin', request_id=new_token)['reload_permitted'])

    def test_update_event_after_control_connection_can_attest_only_that_same_worker(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        fresh = {**self.worker, 'worker_id': '4'*32, 'build': 'new-build'}
        hello = self.connect(fresh)
        self.assertTrue(hello['maintenance']['recovery_required'])
        for changes in [{'worker_id': '5'*32}, {'build': 'other-build'}]:
            with self.assertRaisesRegex(BridgeError, 'WORKER_CHANGED'):
                self.f.call('maintenance_observe', request_id=token,
                            maintenance={**fresh, 'reloaded_request_id': token, **changes})
        observed = {**fresh, 'reloaded_request_id': token}
        self.assertTrue(self.f.call('maintenance_observe', request_id=token, maintenance=observed)['reload_verified'])
        with closing(self.store.connect()) as c:
            self.assertEqual(read(c, 'daily_native')['maintenance'], observed)
        self.login()
        self.assertEqual(self.cmd('complete', request_id=token)['state'], 'COMPLETE')

    def test_verified_new_worker_and_run_can_recover_same_browser_once_without_reload(self):
        token = self.arm()
        self.observe(token)
        verified = self.saved()
        fresh = {**self.worker, 'worker_id': '5'*32, 'build': 'new-build'}
        hello = self.connect(fresh, run_id='e'*32)
        self.assertTrue(hello['maintenance']['recovery_required'])
        with self.assertRaisesRegex(BridgeError, 'BROWSER_NOT_READY'):
            self.cmd('recover', request_id=token, expected_build='new-build')
        self.login()
        self.f.f.start(text='retained through worker restart')
        before = self.f.f.row('SELECT * FROM tasks')
        result = self.cmd('recover', request_id=token, expected_build='new-build', quiesce=True)
        saved = self.saved()
        self.assertEqual(saved['gateway_run_id'], verified['gateway_run_id'])
        self.assertEqual(saved['verified_worker_id'], verified['verified_worker_id'])
        self.assertEqual(saved['recovery_evidence']['gateway_run_id'], 'e'*32)
        self.assertEqual(saved['recovery_evidence']['worker'], fresh)
        self.assertEqual(self.f.call('maintenance_receipt', request_id=token)['state'], 'COMPLETE')
        with closing(self.store.connect()) as c:
            self.assertEqual(read(c, 'daily_headless')['state'], 'STOPPING')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit WHERE object_type=? AND decision=?',
                                      (KEY, 'reload-intent')).fetchone()[0], 1)
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'enabled': False, 'paused': True})
        self.process_check.reset_mock()
        self.assertEqual(self.cmd('recover', request_id=token, expected_build='new-build', quiesce=True),
                         {**result, 'live_rechecked': False})
        self.process_check.assert_not_called()
        self.assertEqual(self.f.f.row('SELECT * FROM tasks'), before)

    def test_recovery_preserves_stop_disable_stale_login_and_fresh_intent_guards(self):
        token = self.arm()
        self.observe(token)
        self.connect({**self.worker, 'worker_id': '5'*32, 'build': 'new-build'}, run_id='e'*32)
        self.login()
        with closing(self.store.connect()) as c:
            baseline = {key: read(c, key) for key in ('daily_headless', 'daily_native', 'daily_gateway')}
        for key, change in [('daily_headless', {'state': 'LOGIN_REQUIRED'}),
                            ('daily_gateway', {'heartbeat': self.now-9}),
                            ('daily_native', {'heartbeat': self.now-9}),
                            ('daily_stop', {'run_id': 'e'*32, 'requested': True}),
                            ('daily_browser_preference', {'enabled': False})]:
            with self.store.transaction() as c:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',
                          (key, json.dumps({**baseline.get(key, {}), **change})))
            with self.assertRaises(BridgeError):
                self.cmd('recover', request_id=token, expected_build='new-build')
            self.assertEqual(self.saved()['state'], 'VERIFIED')
            with self.store.transaction() as c:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (key, json.dumps(baseline.get(key, {}))))
        write_json(self.root / '.local/daily-startup.json', {**self.config, 'enabled': False})
        with self.assertRaisesRegex(BridgeError, 'NOT_ACTIVE'):
            self.cmd('recover', request_id=token, expected_build='new-build')
        write_json(self.root / '.local/daily-startup.json', self.config)
        self.f.f.start()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET submission_id=?', ('f'*32,))
        with self.assertRaisesRegex(BridgeError, 'MAINTENANCE_BUSY'):
            self.cmd('recover', request_id=token, expected_build='new-build')

    def test_recovery_requires_original_browser_birth_build_nonce_and_verified_audit(self):
        token = self.arm()
        self.observe(token)
        self.connect({**self.worker, 'worker_id': '5'*32, 'build': 'new-build'})
        self.login()
        for fields in [{'request_id': 'f'*32, 'expected_build': 'new-build'},
                       {'request_id': token, 'expected_build': 'unexpected'}]:
            with self.assertRaises(BridgeError):
                self.cmd('recover', **fields)
        for changes in [{'pid': 101}, {'launch_id': 'f'*32}, {'process_birth': 'reused-pid-new-birth'}]:
            changed = {**self.launch, **changes}
            write_json(self.root / '.local/daily-headless-launch.json', changed)
            with self.store.transaction() as c:
                browser = read(c, 'daily_headless')
                c.execute("UPDATE runtime_health SET value=? WHERE key='daily_headless'",
                          (json.dumps({**browser, 'browser_pid': changed['pid'], 'launch_id': changed['launch_id']}),))
            with self.assertRaises(BridgeError):
                self.cmd('recover', request_id=token, expected_build='new-build')
            with self.store.transaction() as c:
                c.execute("UPDATE runtime_health SET value=? WHERE key='daily_headless'", (json.dumps(browser),))
        write_json(self.root / '.local/daily-headless-launch.json', self.launch)
        with self.store.transaction() as c:
            c.execute('DELETE FROM review_audit WHERE object_type=? AND decision=?', (KEY, 'new-worker-update-observed'))
        with self.assertRaisesRegex(BridgeError, 'AUDIT_REQUIRED'):
            self.cmd('recover', request_id=token, expected_build='new-build')
        self.assertEqual(self.saved()['state'], 'VERIFIED')

    def test_unknown_reload_cross_run_cannot_cancel_recover_or_issue_another_permit(self):
        token = self.arm()
        self.f.call('maintenance_begin', request_id=token)
        hello = self.connect({**self.worker, 'worker_id': '4'*32, 'build': 'new-build',
                              'reloaded_request_id': token}, run_id='e'*32)
        self.assertTrue(hello['maintenance']['recovery_required'])
        self.assertFalse(hello['maintenance']['context_matches'])
        self.login()
        for mode in ('cancel', 'recover', 'reload', 'complete'):
            with self.assertRaises(BridgeError):
                self.cmd(mode, request_id=token, expected_build='new-build')
        for action in ('maintenance_begin', 'maintenance_observe', 'maintenance_receipt', 'maintenance_check', 'maintenance_not_called'):
            with self.assertRaises(BridgeError):
                self.f.call(action, request_id=token)
        self.assertEqual(self.saved()['state'], 'RELOAD_REQUESTED')

    def test_cancel_and_native_begin_serialize_the_winning_intent_before_the_loser_can_mutate(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Event
        from bridge import daily_extension_maintenance as maintenance
        original_record = maintenance.record
        for winner in ('cancel', 'begin'):
            token = self.arm()
            stored, release, attempting = Event(), Event(), Event()
            decision = 'cancel-before-reload' if winner == 'cancel' else 'reload-intent'
            def hold_transaction(c, value, action, now):
                original_record(c, value, action, now)
                if action == decision:
                    stored.set()
                    if not release.wait(5):
                        raise AssertionError('test did not release the transaction')
            operations = {'cancel': lambda: self.cmd('cancel', request_id=token),
                          'begin': lambda: self.f.call('maintenance_begin', request_id=token)}
            def losing_operation():
                attempting.set()
                return operations['begin' if winner == 'cancel' else 'cancel']()
            with patch.object(maintenance, 'record', hold_transaction), ThreadPoolExecutor(max_workers=2) as pool:
                first = pool.submit(operations[winner])
                try:
                    self.assertTrue(stored.wait(5))
                    second = pool.submit(losing_operation)
                    self.assertTrue(attempting.wait(5))
                finally:
                    release.set()
                first.result(timeout=10)
                with self.assertRaises(BridgeError):
                    second.result(timeout=10)
            self.assertEqual(self.saved()['state'], 'CANCELLED' if winner == 'cancel' else 'RELOAD_REQUESTED')


class IdentityTests(unittest.TestCase):
    def test_process_inspection_verifies_exact_launch_and_rejects_extra_profile_root(self):
        config = {'user_data_dir': 'dedicated'}
        launch = {'pid': 10}
        rows = {10: {'Name': 'chrome.exe', 'CommandLine': 'root'},
                11: {'Name': 'chrome.exe', 'CommandLine': 'child'},
                12: {'Name': 'chrome.exe', 'CommandLine': 'another-root'}}
        with patch('bridge.headless_chrome.validate_metadata') as metadata, \
             patch('bridge.headless_chrome.inventory', return_value=rows), \
             patch('bridge.headless_chrome.verify_native_browser') as native, \
             patch('bridge.headless_chrome.owned_processes', return_value={10, 11}) as owned, \
             patch('bridge.headless_chrome.split_commandline', side_effect=lambda raw: ['--type=renderer'] if raw == 'child' else []):
            verify_process('root', config, launch)
            metadata.assert_called_once_with('root', config, normal=False)
            native.assert_called_once_with(config, launch, rows=rows, pid=10)
            owned.return_value = {10, 11, 12}
            with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'):
                verify_process('root', config, launch)


if __name__ == '__main__':
    unittest.main()
