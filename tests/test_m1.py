import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from bridge.config import FeishuConfig, configuration_report, load_config, load_access
from bridge.domain import BridgeError, Catalog, Incoming, Scope
from bridge.feishu import Gateway, normalize
from bridge.lock import ProcessLock
from bridge.operations import doctor, review_list, reconcile, database_report
from bridge.service import Service, work_once
from bridge.store import Store

ROOT = Path(__file__).resolve().parent.parent


def event(text='hello', user='alice', message_id='m1'):
    return {'schema': '2.0', 'header': {'event_id': 'event-' + message_id, 'event_type': 'im.message.receive_v1',
            'app_id': 'app', 'tenant_key': 'tenant', 'create_time': '1788754000'},
            'event': {'sender': {'sender_type': 'user', 'tenant_key': 'tenant', 'sender_id': {'open_id': user}},
                      'message': {'chat_type': 'p2p', 'chat_id': 'chat-' + user, 'message_id': message_id,
                                  'message_type': 'text', 'content': json.dumps({'text': text})}}}


class M1Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / '.local/state.sqlite3')
        self.catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
        self.allowed = [{'app_id': 'app', 'tenant_key': 'tenant', 'user_id': u} for u in ('alice', 'bob')]
        self.config = FeishuConfig('app', 'synthetic-secret-not-real', 'tenant', self.allowed)
        self.service = Service(self.store, self.catalog, self.allowed)

    def send(self, text='hello', mid='m1'):
        return self.service.handle(Incoming(Scope('app', 'tenant', 'alice', 'chat-alice'), mid, text))


class ConfigurationTests(M1Fixture):
    def test_doctor_never_outputs_secrets_or_identity_values(self):
        (self.root / '.local/access.json').write_text(json.dumps(self.allowed), encoding='utf-8')
        env = {'FEISHU_APP_ID': 'app', 'FEISHU_APP_SECRET': self.config.app_secret, 'UNRELATED_SECRET': 'never-include-me'}
        report = configuration_report(self.root, env)
        self.assertTrue(report['valid'])
        output = json.dumps(doctor(self.root, env))
        for value in (self.config.app_secret, 'never-include-me', 'alice', 'bob'):
            self.assertNotIn(value, output)
        self.assertNotIn(self.config.app_secret, repr(self.config))

    def test_missing_configuration_is_actionable_and_read_only(self):
        fresh = self.root / 'new-project'
        result = doctor(fresh, {})
        self.assertEqual(result['configuration']['code'], 'FEISHU_APP_ID_MISSING_OR_INVALID')
        self.assertFalse(fresh.exists())

    def test_access_rejects_wrong_shapes_cross_tenant_and_cross_app(self):
        cases = [({}, 'ACCESS_LIST_INVALID'), ([], 'ACCESS_LIST_INVALID'),
                 ([None], 'ACCESS_ENTRY_INVALID'),
                 (self.allowed + [self.allowed[0]], 'ACCESS_ENTRY_DUPLICATE'),
                 ([{**self.allowed[0], 'app_id': 'other'}], 'ACCESS_APP_MISMATCH'),
                 ([self.allowed[0], {**self.allowed[1], 'tenant_key': 'external'}], 'MULTIPLE_TENANTS_DISABLED'),
                 ([{**self.allowed[0], 'user_id': '*'}], 'ACCESS_ENTRY_INVALID')]
        path = self.root / '.local/access.json'
        for entries, code in cases:
            with self.subTest(code=code):
                path.write_text(json.dumps(entries), encoding='utf-8')
                with self.assertRaisesRegex(BridgeError, code):
                    load_access(path, 'app')

    def test_bom_and_missing_secret(self):
        path = self.root / '.local/access.json'
        path.write_text(json.dumps(self.allowed), encoding='utf-8-sig')
        config = load_config(self.root, {'FEISHU_APP_ID': 'app', 'FEISHU_APP_SECRET': 'local-test-only'})
        self.assertEqual(config.tenant_key, 'tenant')
        with self.assertRaisesRegex(BridgeError, 'FEISHU_APP_SECRET_MISSING'):
            load_config(self.root, {'FEISHU_APP_ID': 'app'})


class BoundaryTests(M1Fixture):
    def test_malformed_events_fail_closed(self):
        cases = [None, [], {'header': None}, {'header': [], 'event': {}}, {'header': {}, 'event': None}]
        for field in ('sender', 'message'):
            payload = event()
            payload['event'][field] = []
            cases.append(payload)
        for key, value in (('sender_id', None), ('tenant_key', None)):
            payload = event()
            payload['event']['sender'][key] = value
            cases.append(payload)
        for value in ('[]', 'null', '{"text":12}', '{"text":{}}'):
            payload = event()
            payload['event']['message']['content'] = value
            cases.append(payload)
        for payload in cases:
            with self.subTest(payload=payload):
                self.assertIsNone(normalize(payload, 'app', 'tenant'))

    def test_header_cannot_approve_a_different_tenant(self):
        payload = event()
        payload['header']['tenant_key'] = payload['event']['sender']['tenant_key'] = 'outside'
        self.assertIsNone(normalize(payload, 'app', 'tenant'))

    def test_transport_failure_does_not_reexecute_or_expose_exception(self):
        class Broken:
            calls = 0
            def send(inner, item):
                inner.calls += 1
                raise TimeoutError('https://secret-url/?token=must-not-appear')
        transport = Broken()
        gateway = Gateway(self.store, self.catalog, self.config, transport)
        gateway.accept(event())
        with self.assertLogs('bridge', level='ERROR') as logs:
            while gateway.poll_once():
                pass
        self.assertNotIn('must-not-appear', '\n'.join(logs.output))
        self.assertEqual(transport.calls, 2)  # queue acknowledgement and answer
        self.assertFalse(gateway.poll_once())
        self.assertEqual(database_report(self.root / '.local/state.sqlite3')['tasks'], {'SUCCEEDED': 1})
        self.assertEqual(database_report(self.root / '.local/state.sqlite3')['deliveries'], {'DELIVERY_UNKNOWN': 2})

    def test_health_has_no_chat_content_and_ages_out(self):
        gateway = Gateway(self.store, self.catalog, self.config, None)
        gateway.accept(event('do not include this message in health'))
        gateway.save_health()
        report = database_report(self.root / '.local/state.sqlite3')
        self.assertTrue(report['worker_heartbeat_recent'])
        self.assertNotIn('do not include', json.dumps(report))
        self.store.set_health({'heartbeat': time.time() - 60})
        self.assertFalse(database_report(self.root / '.local/state.sqlite3')['worker_heartbeat_recent'])


class RecoveryTests(M1Fixture):
    def test_restart_holds_even_unexpired_running_work(self):
        receipt = self.send()
        self.store.claim(seconds=3600)
        self.store.claim_delivery()
        self.assertFalse(reconcile(self.root)['resubmitted'])
        report = review_list(self.root)
        self.assertEqual(report['tasks'][0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(report['deliveries'][0]['state'], 'DELIVERY_UNKNOWN')
        self.assertNotIn('hello', json.dumps(report))
        self.assertIsNone(self.store.claim())

    def test_explicit_close_is_audited_and_cannot_requeue(self):
        receipt = self.send()
        self.store.claim()
        reconcile(self.root)
        self.assertFalse(reconcile(self.root, 'task', receipt['task_id'], 'close-without-retry')['resubmitted'])
        self.assertEqual(self.store.task(receipt['task_id'])['state'], 'CLOSED_UNCONFIRMED')
        self.assertIsNone(self.store.claim())
        with self.store.transaction() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit').fetchone()[0], 1)
        with self.assertRaisesRegex(BridgeError, 'REVIEW_STATE_CONFLICT'):
            reconcile(self.root, 'task', receipt['task_id'], 'close-without-retry')

    def test_delivery_review_never_calls_executor_or_requeues(self):
        self.send('/help')
        item = self.store.claim_delivery()
        self.store.delivered(item['id'], False, 'TIMEOUT')
        result = reconcile(self.root, 'delivery', item['id'], 'confirmed-sent')
        self.assertEqual(result['state'], 'SENT')
        self.assertFalse(result['resubmitted'])
        self.assertIsNone(self.store.claim_delivery())

    def test_review_refuses_active_gateway(self):
        with ProcessLock(self.root / '.local/gateway.lock'):
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
                reconcile(self.root)

    def test_live_running_and_invalid_actions_cannot_be_closed(self):
        receipt = self.send()
        self.store.claim()
        with self.assertRaisesRegex(BridgeError, 'REVIEW_STATE_CONFLICT'):
            self.store.resolve_review('task', receipt['task_id'], 'close-without-retry')
        for kind, decision in [('task', 'retry'), ('delivery', 'retry'), ('unknown', 'anything')]:
            with self.assertRaisesRegex(BridgeError, 'INVALID_REVIEW_DECISION'):
                self.store.resolve_review(kind, receipt['task_id'], decision)

    def test_schema_upgrade_preserves_completed_task_and_outbox(self):
        receipt = self.send()
        work_once(self.store)
        with self.store.transaction() as c:
            c.execute("UPDATE meta SET value='1' WHERE key='schema_version'")
            c.execute('DROP TABLE review_audit')
            c.execute('DROP TABLE runtime_health')
        upgraded = Store(self.store.path)
        self.assertEqual(upgraded.task(receipt['task_id'])['state'], 'SUCCEEDED')
        with upgraded.transaction() as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM outbox').fetchone()[0], 2)
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '6')

    def test_lock_survives_contention_and_is_released_for_next_process(self):
        path = self.root / '.local/gateway.lock'
        code = 'from bridge.lock import ProcessLock\nimport sys\nwith ProcessLock(sys.argv[1]): pass'
        with ProcessLock(path):
            blocked = subprocess.run([sys.executable, '-c', code, str(path)], cwd=ROOT, capture_output=True, timeout=10)
            self.assertNotEqual(blocked.returncode, 0)
            self.assertIn(b'GATEWAY_ALREADY_RUNNING', blocked.stderr)
        released = subprocess.run([sys.executable, '-c', code, str(path)], cwd=ROOT, capture_output=True, timeout=10)
        self.assertEqual(released.returncode, 0, released.stderr)


if __name__ == '__main__':
    unittest.main()
