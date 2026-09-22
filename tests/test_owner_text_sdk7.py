import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7, RuntimeOwnerTextHost7
from bridge.owner_text_entry7 import owner_text_status7, prepared_text7
from bridge.domain import BridgeError
from bridge.poe_parameters import CAPABILITY
from bridge.poe_test import fingerprint
from test_attachment_sdk_session import SdkSessionFixture, tearDownModule
from test_m1 import event


class OwnerTextSdk7Tests(SdkSessionFixture):
    def setUp(self):
        super().setUp()
        self.assertTrue(self.send('/files clear')['ok'])
        self.store = OwnerTextGatewayStore7(self.store.path)
        self.host = RuntimeOwnerTextHost7(self.root); self.addCleanup(self.host.close)

    def runtime(self, **options):
        runtime = AttachmentPreviewRuntime(self.store,self.catalog,self.config,self.transport,
            resource_source=None,owner_text=True,poll_interval=.02,heartbeat_interval=.05,
            startup_timeout=2,shutdown_timeout=.5,**options)
        self.addCleanup(runtime.close,5)
        return runtime

    def test_sdk_event_ack_and_original_reply_work_in_schema7_text_runtime(self):
        session = self.make_session(); session.__enter__()
        self.assertEqual(session.runtime.status['workers_alive'],2)
        self.assertTrue(self.health_value()['owner_text_enabled'])
        self.inbound(session,event('/settings','alice','schema7-sdk-settings'))
        self.until(lambda:len(self.sockets[0].acks)==1 and any('schema7_owner_text' in i['content'] for i in self.transport.items))
        self.assertEqual(self.sockets[0].acks[0]['code'],200)
        self.assertTrue(all(i['chat_id']=='chat-alice' for i in self.transport.items))
        self.assertTrue(session.close()); self.settled(session)
        self.assertFalse(self.health_value()['poe_send_enabled'])

    def test_connection_delay_does_not_authorize_native_or_receive_text_early(self):
        self.connect_release = threading.Event(); self.addCleanup(self.connect_release.set)
        session = self.make_session(); errors = []
        def start():
            try: session.__enter__()
            except Exception as exc: errors.append(type(exc).__name__)
        thread = threading.Thread(target=start); thread.start(); self.assertTrue(self.connect_started.wait(3))
        self.assertEqual(session.runtime.status['state'],'PREPARED')
        self.assertFalse(self.health_value()['owner_text_enabled'])
        self.connect_release.set(); thread.join(4)
        self.assertFalse(thread.is_alive()); self.assertEqual(errors,[])
        self.assertTrue(self.health_value()['owner_text_enabled'])
        self.assertTrue(session.close()); self.settled(session)

    def expiry_clock(self, now):
        clock = SimpleNamespace(time=lambda: now[0])
        for module in ('bridge.poe_text', 'bridge.owner_text_gateway7'):
            guard = patch(module + '.time', clock)
            guard.start(); self.addCleanup(guard.stop)

    def started_text_session(self):
        session = self.make_session(); session.__enter__()
        # The fixture's /files clear acknowledgement predates this scenario.
        self.until(lambda: all(row['state'] == 'SENT' for row in self.rows('outbox')))
        return session

    def policy_change_at_deadline(self, session, content):
        # The scenario is "changed policy observed at the deadline". Hold the
        # same lock as save_health so the synthetic write/clock jump cannot
        # interrupt a heartbeat between its valid policy read and clock check.
        with session.runtime._gateway._health_lock:
            self.path.write_text(content, encoding='utf-8')
            self.expiry_clock([self.policy['expires_at']])

    def test_unchanged_deadline_closes_sdk_normally_and_expired_admission_stays_closed(self):
        session = self.started_text_session()
        sent_before = list(self.transport.items)
        before = {name: self.rows(name) for name in ('poe_text_grants', 'tasks', 'outbox')}
        now = [self.policy['expires_at'] - .001]; self.expiry_clock(now)
        session.runtime._gateway.save_health()
        self.assertTrue(self.health_value()['poe_send_enabled'])
        now[0] = self.policy['expires_at']
        self.assertTrue(session.wait_closed(6)); self.settled(session)
        self.assertEqual(session.runtime.status['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
        self.assertEqual((self.health_value()['gateway'], self.health_value()['worker']), ('stopped', 'stopped'))
        self.assertFalse(self.health_value()['poe_send_enabled'])
        self.assertFalse(self.health_value()['owner_text_enabled'])
        self.assertEqual({name: self.rows(name) for name in before}, before)
        self.assertFalse(owner_text_status7(self.root)['ok'])
        with self.assertRaises(BridgeError): prepared_text7(self.root)
        self.assertEqual(self.transport.items, sent_before)

    def test_expiry_keeps_queued_text_and_charged_quota_without_execution_or_resend(self):
        session = self.started_text_session()
        sent_before = len(self.transport.items)
        self.inbound(session, event('synthetic queued expiry', 'alice', 'text-expiry-queued'))
        self.until(lambda: len(self.sockets[0].acks) == 1
                   and len(self.transport.items) == sent_before + 1
                   and all(row['state'] == 'SENT' for row in self.rows('outbox')))
        before = {name: self.rows(name) for name in ('poe_text_grants', 'tasks', 'outbox')}
        self.assertEqual(sum(row['state'] == 'QUEUED' for row in before['tasks']), 1)
        self.assertEqual(self.used(), 2)
        self.expiry_clock([self.policy['expires_at']])
        self.assertTrue(session.wait_closed(6)); self.settled(session)
        self.assertEqual(session.runtime.status['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
        self.assertEqual({name: self.rows(name) for name in before}, before)
        self.assertEqual(len(self.transport.items), sent_before + 1)
        self.assertFalse(owner_text_status7(self.root)['ok'])

    def test_changed_policy_at_deadline_is_a_failure_not_expected_expiry(self):
        session = self.started_text_session()
        before = self.rows('poe_text_grants')
        self.policy_change_at_deadline(session, json.dumps({**self.policy, 'grant_id': 'e' * 32}))
        self.assertTrue(session.wait_closed(6)); self.settled(session, 'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertEqual(session.runtime.status['code'], 'ATTACHMENT_RUNTIME_HEARTBEAT_FAILED')
        self.assertEqual(self.rows('poe_text_grants'), before)

    def test_invalid_policy_at_deadline_remains_a_failure(self):
        session = self.started_text_session()
        before = self.rows('poe_text_grants')
        self.policy_change_at_deadline(session, '{invalid synthetic policy')
        self.assertTrue(session.wait_closed(6)); self.settled(session, 'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertEqual(session.runtime.status['code'], 'ATTACHMENT_RUNTIME_HEARTBEAT_FAILED')
        self.assertEqual(self.rows('poe_text_grants'), before)

    def test_real_elapsed_deadline_closes_synthetic_sdk_without_clock_patch(self):
        # A fresh isolated fixture, shortened before runtime ownership starts.
        # This is real elapsed time with a synthetic socket, not live Feishu.
        policy = {**self.policy, 'expires_at': time.time() + 4}
        self.path.write_text(json.dumps(policy), encoding='utf-8')
        with self.store.transaction() as connection:
            connection.execute('UPDATE poe_text_grants SET policy_hash=? WHERE id=?',
                               (fingerprint(policy), policy['grant_id']))
        before = self.rows('poe_text_grants')
        started = time.monotonic()
        session = self.started_text_session()
        sent_before = list(self.transport.items)
        self.assertEqual(session.status['state'], 'CONNECTED')
        self.assertTrue(session.wait_closed(8))
        self.assertGreaterEqual(time.time(), policy['expires_at'])
        self.assertGreaterEqual(time.monotonic() - started, 3.5)
        self.settled(session)
        self.assertEqual(session.runtime.status['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED')
        self.assertEqual(self.rows('poe_text_grants'), before)
        self.assertEqual(self.transport.items, sent_before)
