from contextlib import closing
from dataclasses import replace
import json
import os
import threading
import time
import unittest
from unittest.mock import patch

from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
import test_attachment_schema7 as helpers
from test_m1 import event


class RuntimeFixture(helpers.Schema7Fixture):
    def setUp(self):
        super().setUp()
        self.config = FeishuConfig('app', 'synthetic', 'tenant', self.allowed)

    def runtime(self, **kwargs):
        options = dict(resource_source=self.source, poll_interval=.02, heartbeat_interval=.05,
                       startup_timeout=2, shutdown_timeout=.5)
        options.update(kwargs)
        runtime = AttachmentPreviewRuntime(self.store, self.catalog, self.config, self.transport, **options)
        self.addCleanup(runtime.close, 5)
        return runtime

    def ready(self, **kwargs):
        runtime = self.runtime(**kwargs); runtime.__enter__()
        self.gateway = runtime._gateway; self.repo = self.gateway.repository
        return runtime

    def until(self, condition, timeout=4):
        deadline = time.monotonic()+timeout
        while time.monotonic() < deadline:
            if condition(): return
            time.sleep(.02)
        self.fail('Synthetic runtime condition did not complete')

    def health_value(self):
        with closing(self.store.connect()) as c:
            return json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])

    def locks_free(self):
        for name in ('gateway', 'browser-executor'):
            with ProcessLock(self.root/('.local/'+name+'.lock')): pass

    def lock_busy(self, name='gateway'):
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
            with ProcessLock(self.root/('.local/'+name+'.lock')): pass

    def stopped(self, runtime, code=None):
        self.assertTrue(runtime.wait_closed(5))
        self.assertTrue(runtime.close(.5))
        status = runtime.status
        self.assertEqual(status['workers_alive'], 0)
        self.assertEqual(status['state'], 'FAILED' if code else 'CLOSED')
        if code: self.assertEqual(status['code'], code)
        self.locks_free()

    def new_file(self, runtime):
        self.assertTrue(runtime.accept(event('/files clear', 'alice', 'runtime-clear'))['ok'])
        self.assertTrue(runtime.accept(event('/files new', 'alice', 'runtime-batch'))['ok'])
        self.source.files['runtime-file'] = (b'synthetic blocked file\n', 23)
        payload = event('', 'alice', 'runtime-file'); msg = payload['event']['message']
        msg.update(message_type='file', parent_id='runtime-batch',
                   content=json.dumps({'file_key':'runtime-file', 'file_name':'runtime.txt'}))
        return runtime.accept(payload)


class AttachmentRuntimeTests(RuntimeFixture):
    def test_ready_async_delivery_and_idempotent_close_keep_original_grant(self):
        runtime = self.runtime()
        with self.assertRaisesRegex(BridgeError, 'NOT_RUNNING'): runtime.accept(event())
        runtime.__enter__(); self.lock_busy()
        self.assertEqual(runtime.status['state'], 'RUNNING')
        self.assertEqual(runtime.status['workers_alive'], 3)
        self.assertFalse(self.health_value()['poe_send_enabled'])
        result = runtime.accept(event('/settings', 'alice', 'runtime-settings'))
        self.assertTrue(result['ok']); self.until(lambda: len(self.transport.items)==1)
        self.assertTrue(runtime.close()); self.stopped(runtime)
        health = self.health_value()
        self.assertEqual((health['gateway'], health['worker']), ('stopped','stopped'))
        self.assertTrue(runtime.status['review_saved']); self.assertEqual(self.used(), 1)
        self.assertTrue(runtime.close()); self.assertEqual(self.health_value(), health)
        with self.assertRaisesRegex(BridgeError, 'NOT_RUNNING'): runtime.accept(event())
        with self.assertRaisesRegex(BridgeError, 'ALREADY_STARTED'): runtime.__enter__()

    def test_second_runtime_cannot_withdraw_first_runtime_health(self):
        first = self.ready(heartbeat_interval=5); health = self.health_value()
        second = self.runtime()
        with self.assertRaisesRegex(BridgeError, 'START_FAILED'): second.__enter__()
        self.assertEqual(self.health_value(), health)
        self.assertEqual(first.status['state'], 'RUNNING'); self.lock_busy()
        self.assertTrue(first.close()); self.stopped(first)

    def test_invalid_config_startup_withdraws_previous_healthy_identity(self):
        old = self.health_value(); self.config = replace(self.config, tenant_key='different')
        runtime = self.runtime()
        with self.assertRaisesRegex(BridgeError, 'START_FAILED'): runtime.__enter__()
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_START_FAILED')
        health = self.health_value()
        self.assertNotEqual(health['run_id'], old['run_id'])
        self.assertEqual((health['gateway'], health['worker']), ('stopped','failed'))
        self.assertEqual(self.used(), 1); self.assertEqual(self.transport.items, [])

    def test_missing_current_policy_still_retires_old_running_attachment_before_failed_start(self):
        self.enqueue()
        self.repo.claim(self.task_id, run_id=self.preview_health['run_id'], native_session='7'*32,
            tab_id=12, document_id='synthetic-document', target_url=self.job['target_url'],
            observed_history_sha256=self.job['history_sha256'])
        original = self.path.read_bytes(); self.path.unlink()
        try:
            runtime = self.runtime()
            with self.assertRaisesRegex(BridgeError, 'START_FAILED'): runtime.__enter__()
            self.stopped(runtime, 'ATTACHMENT_RUNTIME_START_FAILED')
            self.assert_review_notice(); self.assertEqual(self.transport.items, [])
        finally: self.path.write_bytes(original)
        self.assert_preserved('NEEDS_REVIEW')

    def test_each_owned_worker_failure_stops_other_workers_without_private_error_text(self):
        cases = [('reply','poll_once','ATTACHMENT_RUNTIME_REPLY_FAILED'),
                 ('files','poll_once','ATTACHMENT_RUNTIME_FILE_FAILED'),
                 ('heartbeat','_write_health','ATTACHMENT_RUNTIME_HEARTBEAT_FAILED')]
        for role, method, code in cases:
            with self.subTest(role=role):
                runtime = self.ready()
                target = runtime if role=='heartbeat' else runtime._gateway.attachment_drafts if role=='files' else runtime._gateway
                original = getattr(target, method)
                def fail(*args, **kwargs):
                    if role!='heartbeat' or args[0]=='running': raise RuntimeError('synthetic private detail')
                    return original(*args, **kwargs)
                with patch.object(target, method, side_effect=fail): self.stopped(runtime, code)
                self.assertNotIn('private', json.dumps(runtime.status))

    def test_partial_thread_start_failure_drains_started_workers(self):
        original = threading.Thread.start
        def start(thread):
            if thread.name=='attachment-runtime-files': raise RuntimeError('synthetic thread failure')
            return original(thread)
        runtime = self.runtime()
        with patch.object(threading.Thread, 'start', start):
            with self.assertRaisesRegex(BridgeError, 'START_FAILED'): runtime.__enter__()
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_START_FAILED')

    def test_manager_thread_start_failure_uses_synchronous_cleanup(self):
        original = threading.Thread.start
        def start(thread):
            if thread.name=='attachment-runtime-manager': raise RuntimeError('synthetic manager failure')
            return original(thread)
        runtime = self.runtime()
        with patch.object(threading.Thread, 'start', start):
            with self.assertRaisesRegex(BridgeError, 'START_FAILED'): runtime.__enter__()
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_START_FAILED')

    def test_blocked_reply_keeps_heartbeats_and_lock_until_adapter_returns(self):
        runtime = self.ready(); entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set); original = self.transport.send
        def send(item):
            entered.set()
            if not release.wait(5): raise RuntimeError('Synthetic adapter timeout')
            return original(item)
        with patch.object(self.transport, 'send', side_effect=send):
            runtime.accept(event('/settings','alice','blocked-reply')); self.assertTrue(entered.wait(3))
            heartbeat = self.health_value()['heartbeat']
            self.until(lambda: self.health_value()['heartbeat'] > heartbeat)
            self.assertFalse(runtime.close(.05)); self.lock_busy()
            with self.assertRaisesRegex(BridgeError,'NOT_RUNNING'): runtime.accept(event())
            release.set(); self.stopped(runtime)
        self.assertEqual(len(self.transport.items), 1)
        self.assertEqual([r['state'] for r in self.rows('outbox') if r['id'] not in self.original_outbox], ['SENT'])

    def test_blocked_file_close_waits_then_cancels_download_and_removes_partial_bytes(self):
        runtime = self.ready(); entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(*_):
            entered.set()
            if not release.wait(5): raise RuntimeError('Synthetic file timeout')
        self.source.before_read = block
        received = self.new_file(runtime); self.assertTrue(received['ok']); self.assertTrue(entered.wait(3))
        self.assertFalse(runtime.close(.05)); self.lock_busy()
        release.set(); self.stopped(runtime)
        file = next(r for r in self.rows('attachment_files') if r['id']==received['file_id'])
        self.assertEqual(file['state'], 'FAILED'); self.assertIsNone(file['file_key'])
        self.assertEqual(list((self.root/'.local/attachment-cache').rglob('*.part')), [])
        self.assertEqual(self.used(), 1)

    def test_unexpected_event_failure_stops_runtime_and_raises_only_fixed_code(self):
        runtime = self.ready()
        with patch.object(runtime._gateway, 'accept', side_effect=RuntimeError('synthetic private event')):
            with self.assertRaisesRegex(BridgeError,'^ATTACHMENT_RUNTIME_EVENT_FAILED$'):
                runtime.accept(event())
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_EVENT_FAILED')
        self.assertEqual(self.used(), 1)

    def test_close_waits_for_already_accepted_event_before_releasing_gateway_lock(self):
        runtime = self.ready(); entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set); original = runtime._gateway.accept; answers=[]
        def accept(payload):
            entered.set(); release.wait(5); return original(payload)
        with patch.object(runtime._gateway,'accept',side_effect=accept):
            thread = threading.Thread(target=lambda: answers.append(runtime.accept(event('/settings','alice','inflight-event'))))
            thread.start(); self.assertTrue(entered.wait(3))
            self.assertFalse(runtime.close(.05)); self.lock_busy()
            release.set(); thread.join(3); self.assertFalse(thread.is_alive()); self.stopped(runtime)
        self.assertTrue(answers[0]['ok']); self.assertEqual(len(self.transport.items), 0)
        self.assertEqual([r['state'] for r in self.rows('outbox') if r['id'] not in self.original_outbox], ['PENDING'])
        second = self.ready(); self.until(lambda: len(self.transport.items)==1)
        self.assertTrue(second.close()); self.stopped(second)

    def test_failed_health_write_keeps_both_locks_until_terminal_state_can_be_saved(self):
        runtime = self.ready(heartbeat_interval=5)
        with patch.object(self.store,'set_health',side_effect=RuntimeError('synthetic DB unavailable')):
            self.assertFalse(runtime.close(.15)); self.lock_busy(); self.lock_busy('browser-executor')
            self.assertEqual(runtime.status['state'],'STOPPING')
            self.assertFalse(runtime.status['health_saved'])
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_HEALTH_WRITE_FAILED')
        self.assertTrue(runtime.status['health_saved']); self.assertEqual(self.health_value()['gateway'],'stopped')

    def test_blocked_file_and_failed_health_write_reserve_executor_before_waiting_for_io(self):
        runtime = self.ready(heartbeat_interval=5); entered, release=threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def block(*_):
            entered.set(); release.wait(5)
        self.source.before_read=block
        self.new_file(runtime); self.assertTrue(entered.wait(3))
        try:
            with patch.object(self.store,'set_health',side_effect=RuntimeError('synthetic health failure')):
                self.assertFalse(runtime.close(.15))
                self.lock_busy('browser-executor')
        finally: release.set()
        self.stopped(runtime, 'ATTACHMENT_RUNTIME_HEALTH_WRITE_FAILED')

    def test_failed_health_write_can_close_after_readable_old_health_is_stale(self):
        runtime = self.ready(heartbeat_interval=5); write = self.store.set_health
        with patch.object(self.store,'set_health',side_effect=RuntimeError('synthetic DB unavailable')):
            self.assertFalse(runtime.close(.05)); old=self.health_value(); old['heartbeat']=time.time()-20
            write(old); self.stopped(runtime, 'ATTACHMENT_RUNTIME_HEALTH_WRITE_FAILED')
            self.assertFalse(runtime.status['health_saved'])
        self.assertEqual(self.health_value()['gateway'],'running')  # Explicitly stale, not falsely saved.

    def test_failed_retirement_is_reported_after_withdrawing_healthy_status(self):
        runtime = self.ready()
        with patch.object(runtime._startup,'retire',side_effect=RuntimeError('synthetic retirement failure')):
            self.assertTrue(runtime.close()); self.stopped(runtime, 'ATTACHMENT_RUNTIME_REVIEW_WRITE_FAILED')
        self.assertFalse(runtime.status['review_saved']); self.assertEqual(self.health_value()['gateway'],'stopped')

    def test_executor_lock_io_failure_keeps_shutdown_pending_until_lock_is_available(self):
        runtime = self.ready(); original=ProcessLock.__enter__
        attempted = threading.Event()
        def enter(lock):
            if lock.path.name=='browser-executor.lock':
                attempted.set()
                raise PermissionError('synthetic lock I/O')
            return original(lock)
        with patch.object(ProcessLock,'__enter__',enter):
            self.assertFalse(runtime.close(.1))
            self.assertTrue(attempted.wait(3))
            self.lock_busy()
            self.assertEqual(runtime.status['state'],'STOPPING')
        self.stopped(runtime,'ATTACHMENT_RUNTIME_CLEANUP_FAILED')

    def test_ambiguous_previous_delivery_is_not_sent_again_on_startup(self):
        self.enqueue()
        with self.store.transaction() as c: c.execute("UPDATE outbox SET state='SENDING' WHERE state='PENDING'")
        runtime = self.ready()
        self.assertTrue(runtime.close()); self.stopped(runtime)
        self.assertEqual(self.transport.items, [])
        self.assertEqual([r['state'] for r in self.rows('outbox') if r['id'] not in self.original_outbox], ['DELIVERY_UNKNOWN'])
        self.assert_preserved('QUEUED')

    def test_invalid_timings_and_unused_close_do_not_change_database(self):
        original = self.health_value()
        for value in (True, 0, -1, float('nan'), float('inf'), 9):
            with self.assertRaisesRegex(BridgeError,'TIMING_INVALID'): self.runtime(poll_interval=value)
        runtime = self.runtime(); self.assertTrue(runtime.close()); self.assertEqual(runtime.status['state'],'CLOSED')
        self.assertEqual(self.health_value(), original); self.locks_free()


@unittest.skipUnless(os.name=='nt', 'Windows Native pipes required')
class AttachmentRuntimeProcessTests(RuntimeFixture):
    child = helpers.Schema7ProcessTests.child
    read = helpers.Schema7ProcessTests.read
    start = helpers.Schema7ProcessTests.start

    def test_runtime_shutdown_interrupts_actual_native_pipe_and_preserves_single_review_notice(self):
        runtime = self.ready(); proc = self.start()
        self.assertTrue(runtime.close(5)); self.stopped(runtime)
        proc.wait(timeout=5); self.assertEqual(proc.returncode, 2); self.assertEqual(proc.stderr.read(), b'')
        self.assertEqual(self.read(proc)['code'], 'NATIVE_PREVIEW_IO_STOPPED')
        self.assert_preserved('NEEDS_REVIEW')
        # A reply poll that entered before stop may finish the newly written
        # Native review notice. Match its durable state to actual transport
        # evidence after all workers have joined, rather than assuming order.
        sent = [i for i in self.transport.items if i['content'].startswith('附件任务已暂停')]
        self.assertLessEqual(len(sent), 1)
        self.assert_review_notice('SENT' if sent else 'PENDING')
        # Force evidence of at least one completed poll after restart even if
        # the notice was already SENT; then verify it was not sent again.
        polled = threading.Event(); gateway_type = type(runtime._gateway)
        original_poll = gateway_type.poll_once
        def observe_poll(gateway):
            result = original_poll(gateway); polled.set(); return result
        with patch.object(gateway_type, 'poll_once', observe_poll):
            second = self.ready(); self.until(polled.is_set)
            self.assertTrue(second.close()); self.stopped(second)
        self.assert_review_notice('SENT')
        self.assertEqual(len([i for i in self.transport.items if i['content'].startswith('附件任务已暂停')]), 1)

    def test_startup_withdraws_old_health_and_waits_for_actual_old_native_process(self):
        proc = self.start(); runtime = self.ready()
        proc.wait(timeout=5); self.assertEqual(proc.returncode, 2); self.assertEqual(proc.stderr.read(), b'')
        self.assertEqual(self.read(proc)['code'], 'NATIVE_PREVIEW_IO_STOPPED')
        self.assert_preserved('NEEDS_REVIEW')
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_startup_timeout_does_not_release_gateway_while_external_executor_still_held(self):
        lock=ProcessLock(self.root/'.local/browser-executor.lock'); lock.__enter__()
        runtime = self.runtime(startup_timeout=.1, shutdown_timeout=.05)
        self.addCleanup(lock.__exit__,None,None,None)
        with self.assertRaisesRegex(BridgeError,'START_FAILED'): runtime.__enter__()
        self.assertFalse(runtime.wait_closed(.05))
        # close(timeout) is deliberately bounded: the manager can still be
        # committing its stopping health on a busy Windows disk. Wait for
        # that observable state while asserting the protected interval.
        def stopping_health_saved():
            self.lock_busy(); self.assertFalse(runtime.wait_closed(0))
            health = self.health_value()
            self.assertIn(health['gateway'], ('starting', 'stopping'))
            self.assertFalse(health['poe_send_enabled'])
            self.assertFalse(health['poe_attachment_upload_support'])
            return health['gateway'] == 'stopping'
        self.until(stopping_health_saved)
        lock.__exit__(None,None,None); self.stopped(runtime,'ATTACHMENT_RUNTIME_START_FAILED')


if __name__=='__main__': unittest.main()
