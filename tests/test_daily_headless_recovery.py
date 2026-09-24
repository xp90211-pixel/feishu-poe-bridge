"""Synthetic lost document and audited delivery; no live browser or generation."""
from contextlib import closing, redirect_stdout
import io
import json
import time
import unittest
from unittest.mock import Mock, patch

import test_daily_video_results as fixture
from bridge.daily_execution import DailyExecution
from bridge.daily_headless import read_health, save_health
from bridge.daily_headless_lifecycle import HeadlessLifecycle
from bridge.daily_headless_recovery import binding, context, release, consume_restart, ERROR, RELEASED, KEY
from bridge.daily_startup import write_json, read_json
from bridge.daily_status import request_stop
from bridge.daily_store import encoded
from bridge.daily_video_links import link_text
from bridge.domain import BridgeError
from bridge.lock import ProcessLock


class LostDocumentTests(unittest.TestCase):
    def setUp(self):
        self.v = fixture.DailyVideoResultsTests(); self.v.setUp(); self.addCleanup(self.v.doCleanups)
        self.store, self.root, self.tid = self.v.f.store, self.v.root, self.v.job['id']
        self.config = {'v': 2, 'mode': 'headless', 'binding_id': 'a'*32, 'session_floor': 1,
                      'root': str(self.root.resolve()), 'enabled': True, 'paused': False,
                      'chrome_exe': 'C:/installed/chrome.exe', 'profile': 'Default', 'extension_id': 'b'*32,
                      'user_data_dir': str(self.root/'.local/headless-lab/user-data')}
        self.launch = {'binding_id': 'a'*32, 'launch_id': 'c'*32, 'mode': 'headless', 'state': 'STARTED',
                       'pid': 100, 'process_birth': 'old-birth', 'logon_id': 'old-logon', 'at': 1}
        self.headless = {'binding_id': 'a'*32, 'launch_id': 'c'*32, 'browser_pid': 100,
                         'state': 'DISCONNECTED', 'clean_disconnect': False, 'shutdown_safe': False}
        write_json(self.root/'.local/daily-startup.json', self.config)
        write_json(self.root/'.local/daily-headless-launch.json', self.launch)
        DailyExecution(self.store).fail(self.tid, self.v.job['lease'], ERROR)
        self.v.f.deliver()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET question_id=NULL,answer_id=NULL')
            c.execute('UPDATE daily_sessions SET poe_url=NULL,last_question_id=NULL,last_answer_id=NULL')
            save_health(c, self.headless)
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_native',?)", (encoded({'state': 'CLOSED'}),))
            task = dict(c.execute('SELECT * FROM tasks WHERE id=?', (self.tid,)).fetchone())
            job = dict(c.execute('SELECT * FROM daily_jobs WHERE task_id=?', (self.tid,)).fetchone())
            topic = self.store.topic(c, job['session_id'], task['scope'])
            self.original = {'task': task, 'job': job, 'topic': topic,
                             'batch': dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()),
                             'executor': dict(c.execute('SELECT * FROM daily_executor').fetchone())}
            source = 'https://pfst.cf2.poecdn.net/base/video/synthetic-original'
            proof = {'ok': True, 'page_url': 'https://poe.com/chat/Synthetic123', 'question_id': 'message-101',
                     'answer_id': 'message-102', 'question': json.loads(task['snapshot'])['question'],
                     'source': source, 'credentials': 'omit', 'redirect': 'error', 'status': 200,
                     'mime': 'video/mp4', 'same_binding_after': True}
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('video_observed_link', self.tid, encoded({'binding': self.original, 'observation': proof,
                       'observation_is_new_document': True}), 'operator-observed-original-link-once', time.time()))
            self.mid = self.store.emit_daily(c, 'observed-original-video-link:'+self.tid, topic,
                                            link_text(source), purpose='video_observed_link')
        self.v.f.deliver()
        self.owned = self.enterContext(patch('bridge.headless_chrome.owned_processes', return_value=set()))
        self.validate = self.enterContext(patch('bridge.headless_chrome.validate_metadata'))

    def dump(self):
        with closing(self.store.connect()) as c:
            return '\n'.join(c.iterdump())

    def test_preview_then_atomic_release_preserves_failed_job_and_receipt(self):
        before = self.dump()
        self.assertFalse(release(self.store, self.tid)['applied'])
        self.assertEqual(self.dump(), before)
        result = release(self.store, self.tid, apply=True)
        self.assertFalse(result['will_resubmit']); self.assertFalse(result['page_cleanup_verified'])
        with closing(self.store.connect()) as c:
            current = binding(self.store, c, self.tid, released=True)
            for key in ('task', 'job', 'topic', 'batch'):
                self.assertEqual(current[key], self.original[key])
            self.assertEqual(read_health(c), self.headless)
            self.assertEqual(json.loads(c.execute('SELECT value FROM runtime_health WHERE key=?', (KEY,)).fetchone()[0])['state'], 'PREPARED')
        self.assertEqual(len(list((self.root/'.local/backups').glob('before-lost-document-release-*.sqlite3'))), 1)
        after = self.dump()
        with self.assertRaisesRegex(BridgeError, 'ALREADY_USED'): release(self.store, self.tid, apply=True)
        self.assertEqual(self.dump(), after)

    def test_normal_exit_and_zero_children_are_both_required(self):
        before = self.dump()
        self.validate.side_effect = BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError, 'NORMAL_EXIT_REQUIRED'): release(self.store, self.tid, apply=True)
        self.validate.side_effect = None
        for values in ([{101}], [set(), {101}], [set(), set(), set(), {101}]):
            self.owned.side_effect = values
            with self.assertRaisesRegex(BridgeError, 'PROFILE_BUSY'): release(self.store, self.tid, apply=True)
            self.assertEqual(self.dump(), before)

    def test_all_maintenance_locks_and_backup_are_required(self):
        before = self.dump()
        for name in ('gateway.lock', 'browser-executor.lock', 'daily-headless-lifecycle.lock', 'daily-startup-config.lock'):
            with ProcessLock(self.root/'.local'/name), self.assertRaises(BridgeError):
                release(self.store, self.tid, apply=True)
        with patch('bridge.daily_headless_recovery.sqlite3.connect', side_effect=OSError('backup unavailable')):
            with self.assertRaises(OSError): release(self.store, self.tid, apply=True)
        self.assertEqual(self.dump(), before)

    def test_unknown_delivery_wrong_binding_and_active_work_never_release(self):
        changes = ["UPDATE outbox SET state='UNKNOWN' WHERE id='"+self.mid+"'",
                   "UPDATE daily_outbox SET thread_id='foreign' WHERE id='"+self.mid+"'",
                   "DELETE FROM review_audit", "UPDATE daily_executor SET document_id='different'",
                   "UPDATE daily_jobs SET error_code='DAILY_NATIVE_INTERRUPTED'",
                   "UPDATE daily_sessions SET root_id='other-root'",
                   "UPDATE tasks SET state='RUNNING'",
                   "UPDATE runtime_health SET value='{}' WHERE key='daily_native'"]
        before = self.dump()
        for sql in changes:
            with closing(self.store.connect()) as c:
                c.execute('BEGIN IMMEDIATE'); c.execute(sql)
                with self.assertRaises(BridgeError): context(self.store, c, self.tid)
                c.rollback()
        self.assertEqual(self.dump(), before)

    def gateway(self):
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)", (encoded({
                'state': 'RUNNING', 'mode': 'daily', 'run_id': 'run', 'heartbeat': time.time(), 'connected': True}),))

    def test_graceful_stop_needs_exact_review_without_releasing_lease(self):
        self.gateway()
        with self.assertRaisesRegex(BridgeError, 'DAILY_SERVICE_BUSY'): request_stop(self.store)
        with self.assertRaises(BridgeError): request_stop(self.store, lost_document_task_id='d'*32)
        with self.assertRaises(BridgeError): request_stop(self.store, review_task_id=self.tid, lost_document_task_id=self.tid)
        self.assertEqual(request_stop(self.store, lost_document_task_id=self.tid)['code'], 'DAILY_SERVICE_STOP_REQUESTED')
        self.assertEqual(self.v.row('SELECT clean FROM daily_executor')['clean'], 0)
        self.assertEqual(self.v.row('SELECT state FROM tasks')['state'], 'NEEDS_REVIEW')

    def runner(self, launch):
        self.gateway()
        return HeadlessLifecycle(self.root, self.store, owned=self.owned, validate=self.validate,
                                 launch=launch, birth=lambda _: 'new-birth', identity=lambda: 'new-logon')

    def test_review_restart_consumes_before_launch_and_keeps_old_failure(self):
        release(self.store, self.tid, apply=True)
        def start(config, mode):
            self.assertEqual(mode, 'headless')
            self.assertEqual(read_json(self.root/'.local/daily-headless-launch.json')['state'], 'INTENT_RECORDED')
            with closing(self.store.connect()) as c:
                self.assertEqual(json.loads(c.execute('SELECT value FROM runtime_health WHERE key=?', (KEY,)).fetchone()[0])['state'], 'CONSUMED')
            return Mock(pid=200, poll=Mock(return_value=0))
        launch = Mock(side_effect=start); runner = self.runner(launch)
        self.assertEqual(runner.tick(self.config), 'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(self.v.row('SELECT error_code FROM daily_jobs')['error_code'], ERROR)
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'], 'REVIEW')
        runner.last_scan = None
        with self.assertRaisesRegex(BridgeError, 'EXIT_UNCONFIRMED'): runner.tick(self.config)
        self.assertEqual(launch.call_count, 1)

    def test_unknown_launch_is_not_retried_by_new_lifecycle(self):
        release(self.store, self.tid, apply=True)
        launch = Mock(side_effect=OSError('unknown start'))
        with self.assertRaises(OSError): self.runner(launch).tick(self.config)
        with self.assertRaisesRegex(BridgeError, 'START_UNCONFIRMED'): self.runner(launch).tick(self.config)
        self.assertEqual(launch.call_count, 1)

    def test_changed_launch_or_receipt_cannot_consume_restart(self):
        release(self.store, self.tid, apply=True)
        for changes in ({'pid': 101}, {'launch_id': 'd'*32}, {'process_birth': 'foreign'}):
            with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
                consume_restart(self.store, self.config, {**self.launch, **changes}, self.headless)
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?", (self.mid,))
        with self.assertRaisesRegex(BridgeError, 'DELIVERY_UNCONFIRMED'):
            consume_restart(self.store, self.config, self.launch, self.headless)
        with closing(self.store.connect()) as c:
            self.assertEqual(json.loads(c.execute('SELECT value FROM runtime_health WHERE key=?', (KEY,)).fetchone()[0])['state'], 'PREPARED')

    def test_crash_after_consumption_cannot_reuse_restart_permission(self):
        release(self.store, self.tid, apply=True)
        self.assertTrue(consume_restart(self.store, self.config, self.launch, self.headless))
        launch = Mock()
        with self.assertRaisesRegex(BridgeError, 'EXIT_UNCONFIRMED'): self.runner(launch).tick(self.config)
        launch.assert_not_called()

    def test_cli_preview_is_read_only_and_stop_does_not_release(self):
        from bridge import daily_entry
        with patch.object(daily_entry, '__file__', str(self.root/'bridge/daily_entry.py')), redirect_stdout(io.StringIO()):
            before = self.dump()
            self.assertEqual(daily_entry.main(['review', 'release-lost-video-document', '--task-id', self.tid]), 0)
            self.assertEqual(self.dump(), before)
            self.gateway()
            self.assertEqual(daily_entry.main(['stop', '--lost-document-task-id', self.tid, '--wait', '0']), 2)
            self.assertEqual(self.v.row('SELECT clean FROM daily_executor')['clean'], 0)
            self.assertTrue(read_json(self.root/'.local/daily-startup.json')['paused'])

    def test_only_maintenance_pause_can_change_between_release_and_restart(self):
        config = {**self.config, 'paused': True}
        write_json(self.root/'.local/daily-startup.json', config)
        release(self.store, self.tid, apply=True)
        with self.assertRaisesRegex(BridgeError, 'INSTANCE_CHANGED'):
            consume_restart(self.store, {**self.config, 'extension_id': 'e'*32}, self.launch, self.headless)
        self.assertTrue(consume_restart(self.store, self.config, self.launch, self.headless))


if __name__ == '__main__': unittest.main()
