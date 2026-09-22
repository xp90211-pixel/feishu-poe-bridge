from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.attachment_store import AttachmentStore7
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_parameters import CAPABILITY
from bridge.native_protocol import read_message, write_message
from bridge.owner_text_gateway7 import OwnerTextGateway7, OwnerTextGatewayStore7, RuntimeOwnerTextHost7
from bridge.owner_text_entry7 import owner_text_status7, prepared_text7, owner_text_native_host
from test_attachment_migration import MigrationFixture
from test_m1 import event


class TextRuntime7Fixture(MigrationFixture):
    def setUp(self):
        super().setUp(); self.migrate()
        self.store = OwnerTextGatewayStore7(self.store.path)
        self.config = FeishuConfig('app', 'synthetic', 'tenant', self.allowed)
        self.sent = []
        class Transport:
            def send(_, item): self.sent.append(item); return True, 'SYNTHETIC_0'
        self.transport = Transport()
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)
        self.seq = 0; self.session = None; self.run_id = None

    def image(self):
        with closing(self.store.connect()) as c:
            return {table:[tuple(r) for r in c.execute('SELECT rowid,* FROM '+table+' ORDER BY rowid')]
                for table in ('principals','poe_text_grants','poe_text_current','poe_text_sessions',
                    'poe_text_settings','tasks','outbox','attachment_upload_jobs','attachment_upload_grants')}

    def health_value(self):
        with closing(self.store.connect()) as c:
            return json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])

    def runtime(self, **options):
        runtime = AttachmentPreviewRuntime(self.store, self.catalog, self.config, self.transport,
            resource_source=None, owner_text=True, poll_interval=.02, heartbeat_interval=.05,
            startup_timeout=.5, shutdown_timeout=.5, **options)
        def close_owned_runtime():
            # unittest cleanups run LIFO. Disconnect the fixture's Native host
            # before waiting for a manager that deliberately keeps its locks
            # while that host is alive, even when an assertion interrupted a test.
            try:
                self.host.close()
            finally:
                self.assertTrue(runtime.close(5), 'Fixture runtime did not finish closing')
        self.addCleanup(close_owned_runtime)
        return runtime

    def ready(self):
        runtime = self.runtime(); runtime.__enter__(); self.service = runtime._gateway.service
        return runtime

    def factory(self):
        with self.locked() as locks:
            return OwnerTextGateway7(self.store, self.catalog, self.config, self.transport,
                resource_source=None, **locks)

    def prepare(self):
        reply = super().prepare()
        if 'parameters' in self.job:
            self.call('parameters_checked', **self.base(), parameters=self.job['parameters'],
                      parameter_version=self.job['parameter_version'])
        return reply

    def intent(self):
        if 'parameters' not in self.job: return super().intent()
        return self.call('submit_intent', **self.base(), target_url=self.job['target_url'],
            question=self.job['question'], parameters=self.job['parameters'],
            parameter_version=self.job['parameter_version'])

    def connect(self):
        self.call('hello', capabilities=[CAPABILITY])

    def until(self, condition):
        deadline = time.monotonic()+4
        while time.monotonic()<deadline:
            if condition(): return
            time.sleep(.02)
        self.fail('Synthetic condition timed out')


class EntryAndGateway7Tests(TextRuntime7Fixture):
    def test_readonly_preflight_and_factory_preserve_existing_budget_topic_parameters(self):
        before = self.image(); status = owner_text_status7(self.root)
        self.assertTrue(status['ok'], status); self.assertEqual(status['used_messages'], 1)
        self.assertFalse(status['poe_send_enabled']); prepared_text7(self.root)
        self.factory(); self.assertEqual(self.image(), before)
        self.assertEqual(self.health_value()['gateway'], 'starting')

    def test_missing_grant_topic_or_parameters_is_never_implicitly_initialized(self):
        for table in ('poe_text_current','poe_text_settings','poe_text_grants'):
            with self.subTest(table=table), self.store.transaction() as c:
                c.execute('SAVEPOINT missing')
                c.execute('DELETE FROM '+table)
                with self.assertRaises(BridgeError):
                    from bridge.owner_text_gateway7 import existing_text_context
                    existing_text_context(self.store, c)
                self.assertEqual(c.execute('SELECT COUNT(*) FROM '+table).fetchone()[0], 0)
                c.execute('ROLLBACK TO missing'); c.execute('RELEASE missing')

    def test_owner_change_or_active_draft_prevents_switch_without_spending(self):
        before = self.image(); self.config = replace(self.config, tenant_key='other')
        with self.assertRaisesRegex(BridgeError, 'OWNER_CHANGED'): self.factory()
        self.assertEqual(self.image(), before)
        self.config = replace(self.config, tenant_key='tenant')
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_drafts SET state='OPEN'")
        before = self.image()
        self.assertEqual(owner_text_status7(self.root)['code'], 'SCHEMA7_TEXT_ATTACHMENTS_PENDING')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENTS_PENDING'): self.factory()
        self.assertEqual(self.image(), before)

    def test_health_pins_mode_identity_and_withdraws_capabilities_when_stopping(self):
        runtime = self.ready(); gateway = runtime._gateway; original = self.health_value()
        gateway.update_health(executor='other', run_id='f'*32, app_id='other', poe_policy_hash='0'*64,
            schema7_owner_text=False, owner_text_enabled=False, poe_attachment_upload_support=True)
        gateway.save_health(); current = self.health_value()
        for key in ('executor','run_id','app_id','poe_policy_hash','schema7_owner_text','owner_text_enabled'):
            self.assertEqual(current[key], original[key])
        self.assertFalse(current['poe_attachment_upload_support'])
        self.assertTrue(runtime.close(5)); self.assertFalse(self.health_value()['poe_send_enabled'])
        self.assertFalse(self.health_value()['owner_text_enabled'])

    def test_legacy_health_cannot_activate_typed_native_and_schema6_is_unchanged(self):
        host = owner_text_native_host(self.root)
        self.addCleanup(host.close)
        with self.assertRaisesRegex(BridgeError, 'SCHEMA7_TEXT_GATEWAY_REQUIRED'):
            host.respond(self.request('hello', capabilities=[CAPABILITY]))
        self.assertEqual(self.used(), 1)

    def test_invalid_mode_combinations_cannot_start_workers(self):
        with self.assertRaisesRegex(BridgeError, 'MODE_INVALID'): self.runtime(acceptance=True)
        with self.assertRaisesRegex(BridgeError, 'MODE_INVALID'):
            AttachmentPreviewRuntime(self.store, self.catalog, self.config, self.transport,
                resource_source=object(), owner_text=True)


class TextRuntime7Tests(TextRuntime7Fixture):
    def check_expiry_with_native(self, phase):
        runtime = self.ready(); self.connect(); self.claim('synthetic in-flight policy expiry')
        self.prepare()
        if phase in ('intent', 'submitted'): self.intent()
        if phase == 'submitted': self.submit()
        task_id = self.job['task_id']
        with closing(self.store.connect()) as c:
            execution = dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone())
            grants = [dict(row) for row in c.execute('SELECT * FROM poe_text_grants')]
        clock = SimpleNamespace(time=lambda: self.policy['expires_at'])
        for module in ('bridge.poe_text', 'bridge.owner_text_gateway7'):
            guard = patch(module + '.time', clock)
            guard.start(); self.addCleanup(guard.stop)
        self.until(lambda: runtime.status['state'] == 'STOPPING')
        self.assertFalse(runtime.wait_closed(.05))
        self.assertFalse(runtime.status['poe_send_enabled'])
        # STOPPING begins shutdown; it does not acknowledge the health write.
        # The connected Native host keeps this runtime owned until we close it.
        def stopping_health_committed():
            health = self.health_value()
            if health['gateway'] != 'stopping': return False
            self.assertFalse(health['poe_send_enabled'])
            self.assertEqual(health['owner_text_stop_reason'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
            return True
        self.until(stopping_health_committed)
        with self.assertRaises(BridgeError): self.call('claim')
        self.host.close()
        self.assertTrue(runtime.wait_closed(5))
        self.assertEqual(runtime.status['state'], 'CLOSED')
        self.assertEqual(runtime.status['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 2)
        with closing(self.store.connect()) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()), execution)
            self.assertEqual([dict(row) for row in c.execute('SELECT * FROM poe_text_grants')], grants)
            notices = c.execute("SELECT * FROM outbox WHERE content LIKE '%Poe 问答已暂停%' ").fetchall()
            self.assertEqual(len(notices), 1)
            self.assertEqual(notices[0]['chat_id'], self.scope.chat_id)
            self.assertIn('POE_TEXT_AUTHORIZATION_EXPIRED', notices[0]['content'])
            self.assertIn('任务保留待核对', notices[0]['content'])
            self.assertIn('不会自动重发或退回已用次数', notices[0]['content'])
            self.assertNotIn('HOST_DISCONNECTED', notices[0]['content'])
        with self.assertRaises(BridgeError): prepared_text7(self.root)
        for name in ('gateway', 'browser-executor'):
            with ProcessLock(self.root / ('.local/' + name + '.lock')): pass

    def test_expiry_before_submit_preserves_preparation_for_review(self):
        self.check_expiry_with_native('prepared')

    def test_expiry_after_intent_preserves_unknown_submission_without_retry(self):
        self.check_expiry_with_native('intent')

    def test_expiry_after_submitted_preserves_original_question_without_refund(self):
        self.check_expiry_with_native('submitted')

    def test_expiry_waits_for_stopping_health_commit_before_review(self):
        entered, release = threading.Event(), threading.Event()
        original_ready, original_health = self.ready, self.health_value
        runtimes, observations = [], []

        def delayed_ready():
            runtime = original_ready(); runtimes.append(runtime)
            original = runtime._try_health
            def delayed(state):
                if state == 'stopping':
                    entered.set()
                    if not release.wait(4): raise RuntimeError('Synthetic stopping gate timed out')
                return original(state)
            gate = patch.object(runtime, '_try_health', delayed)
            gate.start(); self.addCleanup(gate.stop); self.addCleanup(release.set)
            return runtime

        def observe_health():
            health = original_health()
            if entered.is_set() and not release.is_set():
                observations.append((runtimes[0].status['state'], runtimes[0].status['poe_send_enabled'],
                                     health['gateway'], health['poe_send_enabled']))
                release.set()
            return health

        with patch.object(self, 'ready', delayed_ready), patch.object(self, 'health_value', observe_health):
            self.check_expiry_with_native('intent')
        self.assertEqual(observations, [('STOPPING', False, 'running', True)])

    def test_visible_send_failure_keeps_intent_and_one_notice_across_restart_without_refund(self):
        runtime = self.ready(); self.connect(); self.claim('synthetic visible send failure')
        self.prepare(); self.intent(); task_id = self.job['task_id']
        with closing(self.store.connect()) as c:
            intent = dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone())
            history = list(c.execute('SELECT id,chat_url,history FROM poe_text_sessions ORDER BY id'))
        message = self.request('fail', task_id=task_id, lease=self.job['lease'], code='POE_SEND_FAILURE_VISIBLE')
        reply = self.host.respond(message); self.assertTrue(reply['held'])
        self.assertEqual(self.host.respond(message), reply)
        self.until(lambda: len([i for i in self.sent if 'POE_SEND_FAILURE_VISIBLE' in i['content']]) == 1)
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW'); self.assertEqual(self.used(), 2)
        self.host.close(); self.assertTrue(runtime.close(5))
        with closing(self.store.connect()) as c:
            notices = [dict(r) for r in c.execute("SELECT * FROM outbox WHERE content LIKE '%POE_SEND_FAILURE_VISIBLE%'")]
            self.assertEqual(len(notices), 1); self.assertEqual(notices[0]['state'], 'SENT')
            self.assertEqual(notices[0]['chat_id'], self.scope.chat_id)
            self.assertIn('不能确认问题未提交', notices[0]['content'])
            self.assertIn('不要点击 Retry 或重新发题', notices[0]['content'])
        task = self.store.task(task_id)
        second = self.ready()
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)
        self.seq = 0; self.session = None; self.run_id = None; self.connect()
        claim = self.call('claim'); self.assertIsNone(claim['job']); self.assertTrue(claim['blocked'])
        with self.assertRaisesRegex(BridgeError, 'NOT_PROVEN_UNSUBMITTED'):
            self.call('resume_unsubmitted')
        self.assertEqual(self.used(), 2); self.assertEqual(self.store.task(task_id), task)
        self.host.close(); self.assertTrue(second.close(5))
        with closing(self.store.connect()) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM poe_execution WHERE task_id=?', (task_id,)).fetchone()), intent)
            self.assertEqual(list(c.execute('SELECT id,chat_url,history FROM poe_text_sessions ORDER BY id')), history)
            self.assertEqual([dict(r) for r in c.execute("SELECT * FROM outbox WHERE content LIKE '%POE_SEND_FAILURE_VISIBLE%'")], notices)

    def test_parameters_followup_new_and_frozen_reply_route_survive_schema7(self):
        runtime = self.ready(); self.connect()
        self.claim('ordinary followup after switch'); self.assertEqual(len(self.job['history']),1)
        self.finish('ordinary answer')
        first = self.job['task_id']; self.assertTrue(self.send('/new')['ok'])
        self.claim('new ordinary question'); self.assertEqual(self.job['history'], [])
        self.finish('new ordinary answer')
        self.until(lambda: len([i for i in self.sent if i['content'].startswith('[Poe /')]) == 2)
        self.assertEqual(self.used(), 3); self.assertEqual(self.store.task(first)['state'], 'SUCCEEDED')
        self.assertTrue(all(i['chat_id']=='chat-alice' for i in self.sent))
        self.host.close(); self.assertTrue(runtime.close(5))

    def test_file_rejection_and_duplicate_inbound_never_create_attachment_or_second_task(self):
        runtime = self.ready(); before = self.used()
        payload = event(message_id='file-reject')
        payload['event']['message'].update(message_type='file', content='{"file_key":"synthetic","file_name":"a.txt"}')
        self.assertFalse(runtime.accept(payload)['ok']); self.assertEqual(self.used(), before)
        one = runtime.accept(event('one question', message_id='same'))
        two = runtime.accept(event('one question', message_id='same'))
        self.assertTrue(two['duplicate']); self.assertEqual(one['task_id'],two['task_id'])
        self.assertEqual(self.used(), before+1)
        cancel = runtime.accept(event('/cancel '+one['task_id'], message_id='cancel'))
        self.assertTrue(cancel['ok']); self.assertEqual(self.store.task(one['task_id'])['state'],'CANCELLED')

    def test_stop_with_native_connected_waits_for_disconnect_and_retires_without_retry(self):
        runtime = self.ready(); self.connect(); self.claim('interrupted question')
        entered, release = threading.Event(), threading.Event()
        original = runtime._try_health
        def delayed_stopping(state):
            if state == 'stopping':
                entered.set()
                if not release.wait(4): raise RuntimeError('Synthetic stopping gate timed out')
            return original(state)
        try:
            with patch.object(runtime, '_try_health', delayed_stopping):
                self.assertFalse(runtime.close(.05)); self.assertTrue(entered.wait(1))
                # A pending close is not a disk-write acknowledgement. Its
                # in-memory admission is already disabled while the manager
                # is deliberately paused before committing stopping health.
                self.assertFalse(runtime.status['poe_send_enabled'])
                self.assertTrue(self.health_value()['poe_send_enabled'])
                with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_RUNTIME_NOT_RUNNING'):
                    runtime.accept(event('must not enter', message_id='after-stop'))
                def stopping_health_saved():
                    self.assertFalse(runtime.wait_closed(0))
                    with self.assertRaises(BridgeError):
                        with ProcessLock(self.root/'.local/gateway.lock'): pass
                    return self.health_value()['gateway'] == 'stopping'
                release.set(); self.until(stopping_health_saved)
                self.assertFalse(self.health_value()['poe_send_enabled'])
                with self.assertRaises(BridgeError): self.call('prepare', **self.base(), tab_id=10,
                    target_url=self.job['target_url'], history_hash='0'*64, empty_draft=True)
                self.host.close(); self.assertTrue(runtime.close(5))
        finally:
            release.set(); self.host.close(); self.assertTrue(runtime.close(5))
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
        self.assertEqual(self.used(), 2)

    def test_scheduled_heartbeat_cannot_reopen_persisted_stopping_health(self):
        runtime = self.ready(); self.connect(); self.claim('late heartbeat question')
        entered, release = threading.Event(), threading.Event()
        original, saved = runtime._write_health, []
        def delayed_heartbeat(state):
            if state == 'running':
                entered.set()
                if not release.wait(4): raise RuntimeError('Synthetic heartbeat gate timed out')
            value = original(state); saved.append(state); return value
        try:
            with patch.object(runtime, '_write_health', delayed_heartbeat):
                self.assertTrue(entered.wait(1)); self.assertFalse(runtime.close(.05))
                self.until(lambda: self.health_value()['gateway'] == 'stopping')
                self.assertFalse(self.health_value()['poe_send_enabled'])
                release.set(); self.host.close(); self.assertTrue(runtime.close(5))
                self.assertNotIn('running', saved)
                self.assertEqual(self.health_value()['gateway'], 'stopped')
                self.assertFalse(self.health_value()['poe_send_enabled'])
        finally:
            release.set(); self.host.close(); self.assertTrue(runtime.close(5))
        self.assertEqual(self.store.task(self.job['task_id'])['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 2)

    def test_assertion_failure_still_disconnects_native_and_drains_before_temp_cleanup(self):
        class InterruptedFixture(TextRuntime7Fixture):
            def runTest(inner):
                inner.observed_runtime = inner.ready(); inner.connect(); inner.claim('cleanup failure fixture')
                inner.fail('Synthetic assertion before Native disconnect')
        case = InterruptedFixture('runTest'); result = unittest.TestResult(); case.run(result)
        self.assertEqual(len(result.failures), 1)
        self.assertIn('Synthetic assertion before Native disconnect', result.failures[0][1])
        self.assertEqual(result.errors, [])
        self.assertEqual(case.observed_runtime.status['state'], 'CLOSED')
        self.assertEqual(case.observed_runtime.status['workers_alive'], 0)
        self.assertFalse(case.root.exists())

    def test_restart_changes_run_identity_and_does_not_retarget_queued_work(self):
        first = self.ready(); receipt = self.send('queued question'); task = self.store.task(receipt['task_id'])
        old = self.health_value()['run_id']; self.assertTrue(first.close(5))
        second = self.ready(); self.assertNotEqual(self.health_value()['run_id'],old)
        self.assertEqual(self.store.task(receipt['task_id']),task)
        self.connect(); self.claim(); self.assertEqual(self.job['task_id'],receipt['task_id'])
        self.finish('resumed queue answer'); self.host.close(); self.assertTrue(second.close(5))

    def test_changed_policy_stops_runtime_instead_of_publishing_stale_readiness(self):
        runtime = self.ready()
        self.path.write_text(json.dumps({**self.policy,'grant_id':'e'*32}),encoding='utf-8')
        self.assertTrue(runtime.wait_closed(5)); self.assertFalse(self.health_value()['poe_send_enabled'])
        self.assertEqual(self.used(), 1)

    def test_orphaned_running_text_is_held_once_with_original_notice_and_budget(self):
        runtime = self.ready(); self.connect(); self.claim('orphaned question')
        # Simulate loss of the Native process before its normal close handler.
        self.host.active = None; self.host.close()
        self.assertTrue(runtime.close(5))
        task = self.store.task(self.job['task_id']); self.assertEqual(task['state'],'NEEDS_REVIEW')
        with closing(self.store.connect()) as c:
            pauses = list(c.execute("SELECT content FROM outbox WHERE content LIKE '%SCHEMA7_TEXT_PROCESS_STOPPED%'"))
        self.assertEqual(len(pauses),1); self.assertEqual(self.used(),2)
        second = self.ready()
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)
        self.seq = 0; self.session = None; self.run_id = None
        self.connect(); self.assertIsNone(self.call('claim')['job'])
        self.host.close(); self.assertTrue(second.close(5))

    def test_two_runtimes_cannot_share_gateway_or_retire_each_others_health(self):
        first = self.ready(); original = self.health_value()
        second = self.runtime()
        with self.assertRaisesRegex(BridgeError,'START_FAILED'): second.__enter__()
        self.assertEqual(self.health_value()['run_id'], original['run_id'])
        self.assertEqual(first.status['state'],'RUNNING'); self.assertTrue(first.close(5))


@unittest.skipUnless(os.name == 'nt', 'Windows Native Messaging required')
class NativeRuntime7Tests(TextRuntime7Fixture):
    def test_production_native_main_selects_explicit_text_runtime_and_completes_v4(self):
        runtime = self.ready(); root = Path(__file__).resolve().parents[1]
        (self.root/'.local/owner-text-runtime7-test.marker').write_bytes(b'SYNTHETIC_OWNER_TEXT_RUNTIME7_ROOT\n')
        process = subprocess.Popen([sys.executable,'-X','utf8','-W','error::ResourceWarning',
            str(root/'tests/owner_text_runtime7_process.py'), str(self.root)], cwd=root,
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW)
        replies = queue.Queue()
        def reader():
            try:
                while True:
                    value = read_message(process.stdout)
                    if value is None: return
                    replies.put(value)
            except Exception: replies.put({'reader_failed':True})
        thread = threading.Thread(target=reader, daemon=True); thread.start()
        def exchange(action, **fields):
            write_message(process.stdin,self.request(action, **fields)); reply = replies.get(timeout=8)
            self.assertTrue(reply.get('ok'), reply)
            if action == 'hello': self.session=reply['session']; self.run_id=reply['run_id']
            return reply
        self.call = exchange
        try:
            self.connect(); self.claim('native schema7 followup'); self.finish('native answer')
            self.send('/new'); self.claim('native schema7 fresh'); self.finish('fresh answer')
            process.stdin.close(); self.assertEqual(process.wait(timeout=8),0)
            self.assertEqual(process.stderr.read(),b''); self.assertEqual(self.used(),3)
            self.assertTrue(runtime.close(5))
        finally:
            if process.poll() is None: process.kill()
            process.wait(timeout=8)
            if not process.stdin.closed: process.stdin.close()
            thread.join(timeout=2); process.stdout.close(); process.stderr.close()
