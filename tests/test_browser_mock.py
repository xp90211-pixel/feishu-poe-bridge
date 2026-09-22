import copy
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from bridge.browser_mock import BrowserMockHost, mock_result
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Catalog, Incoming, Scope
from bridge.feishu import Gateway
from bridge.native_protocol import read_message, write_message
from bridge.store import Store

ROOT = Path(__file__).resolve().parent.parent


class Transport:
    def __init__(self):
        self.sent = []

    def send(self, item):
        self.sent.append(item)
        return True, 'FEISHU_0'


class BrowserFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.store = Store(self.root / '.local/state.sqlite3')
        self.allowed = [{'app_id':'app', 'tenant_key':'tenant', 'user_id':'alice'}]
        (self.root / '.local/access.json').write_text(json.dumps(self.allowed), encoding='utf-8')
        catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
        self.transport = Transport()
        self.gateway = Gateway(self.store, catalog, FeishuConfig('app', 'synthetic-only', 'tenant', self.allowed),
                               self.transport, executor='browser_mock')
        self.gateway.update_health(gateway='running', worker='running')
        self.gateway.save_health()
        self.host = BrowserMockHost(self.root)
        self.addCleanup(self.host.close)

    def message(self, action, **extra):
        obj = {'v':2, 'action':action, 'nonce':str(uuid.uuid4()),
               'seq':1 if action == 'hello' else self.host.sequence + 1, **extra}
        if action != 'hello':
            obj.update(session=self.hello['session'], run_id=self.hello['run_id'])
        return obj

    def connect(self):
        self.hello = self.host.respond(self.message('hello'))

    def enqueue(self, text='合成测试 😊', mid='m1'):
        return self.gateway.service.handle(Incoming(Scope('app','tenant','alice','chat-alice'), mid, text))['task_id']

    def claim(self):
        return self.host.respond(self.message('claim'))['job']


class BrowserHostTests(BrowserFixture):
    def test_opt_in_host_does_not_create_a_database_when_gateway_is_absent(self):
        host = BrowserMockHost(self.root / 'absent')
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_NOT_READY'):
            host.respond(self.message('hello'))
        host.close()
        self.assertFalse((self.root / 'absent').exists())

    def test_default_executor_and_stale_gateway_cannot_export_tasks(self):
        self.enqueue()
        for update in ({'executor':'local_mock'}, {'executor':'browser_mock','worker':'failed'},
                       {'worker':'running','gateway':'stopped'}):
            self.gateway.update_health(**update)
            self.gateway.save_health()
            with self.assertRaisesRegex(BridgeError, 'GATEWAY_NOT_READY'):
                self.host.respond(self.message('hello'))
        self.gateway.update_health(gateway='running')
        self.gateway.save_health()
        with self.store.transaction() as c:
            health = json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
            health['heartbeat'] = time.time() - 16
            c.execute("UPDATE runtime_health SET value=? WHERE key='gateway'", (json.dumps(health),))
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_NOT_READY'):
            self.host.respond(self.message('hello'))

    def test_gateway_defers_execution_and_sends_browser_result_to_original_chat_once(self):
        task_id = self.enqueue()
        self.assertTrue(self.gateway.poll_once())
        self.assertEqual(self.store.task(task_id)['state'], 'QUEUED')
        self.assertFalse(self.gateway.poll_once())
        self.connect()
        job = self.claim()
        self.assertGreater(job['deadline_ms'], time.time() * 1000)
        for key in ('app_id','tenant_key','user_id','reply_chat_id','source_message_id','scope'):
            self.assertNotIn(key, job)
        request = self.message('complete', task_id=job['task_id'], lease=job['lease'], result=mock_result(job))
        response = self.host.respond(request)
        self.assertEqual(self.host.respond(request), response)
        self.assertTrue(self.gateway.poll_once())
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(self.store.task(task_id)['state'], 'SUCCEEDED')
        self.assertEqual(len(self.transport.sent), 2)
        self.assertTrue(all(item['chat_id'] == 'chat-alice' for item in self.transport.sent))
        self.assertIn('Chrome 扩展', self.transport.sent[-1]['content'])

    def test_claim_nonce_replay_does_not_claim_another_task(self):
        self.enqueue()
        self.enqueue(mid='m2')
        self.connect()
        request = self.message('claim')
        first = self.host.respond(request)
        self.assertEqual(self.host.respond(request), first)
        changed = {**request, 'action':'complete', 'task_id':first['job']['task_id'],
                   'lease':first['job']['lease'], 'result':mock_result(first['job'])}
        with self.assertRaisesRegex(BridgeError, 'NONCE_REUSED'):
            self.host.respond(changed)

    def test_old_claim_cannot_be_replayed_after_successful_completion(self):
        self.enqueue()
        second = self.enqueue(mid='m2')
        self.connect()
        request = self.message('claim')
        job = self.host.respond(request)['job']
        self.host.respond(self.message('complete', task_id=job['task_id'], lease=job['lease'], result=mock_result(job)))
        with self.assertRaisesRegex(BridgeError, 'REQUEST_OUT_OF_ORDER'):
            self.host.respond(request)
        self.assertEqual(self.store.task(second)['state'], 'QUEUED')

    def test_arbitrary_result_or_route_cannot_be_returned(self):
        task_id = self.enqueue()
        self.connect()
        job = self.claim()
        request = self.message('complete', task_id=job['task_id'], lease=job['lease'], result='unapproved result')
        with self.assertRaisesRegex(BridgeError, 'RESULT_REJECTED'):
            self.host.respond(request)
        with self.assertRaisesRegex(BridgeError, 'INVALID_BROWSER_MOCK_MESSAGE'):
            self.host.respond({**request, 'chat_id':'another-chat'})
        self.host.close()
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')

    def test_new_gateway_run_and_expired_lease_cannot_finish_old_task(self):
        task_id = self.enqueue()
        self.connect()
        job = self.claim()
        request = self.message('complete', task_id=job['task_id'], lease=job['lease'], result=mock_result(job))
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET lease_until=? WHERE id=?', (time.time()-1, task_id))
        with self.assertRaisesRegex(BridgeError, 'EXPIRED_EXECUTOR'):
            self.host.respond(request)
        self.gateway.update_health(run_id=uuid.uuid4().hex)
        self.gateway.save_health()
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_CHANGED'):
            self.host.respond(request)
        self.host.close()
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')

    def test_second_native_port_is_excluded_until_first_closes(self):
        self.connect()
        second = BrowserMockHost(self.root)
        self.addCleanup(second.close)
        with self.assertRaisesRegex(BridgeError, 'EXECUTOR_ALREADY_CONNECTED'):
            second.respond(self.message('hello'))
        second.close()
        self.host.close()
        third = BrowserMockHost(self.root)
        self.addCleanup(third.close)
        self.assertTrue(third.respond(self.message('hello'))['ok'])

    def test_changed_allowlist_and_non_mock_snapshot_never_reach_browser(self):
        task_id = self.enqueue()
        self.connect()
        changed = [{'app_id':'app','tenant_key':'tenant','user_id':'bob'}]
        (self.root / '.local/access.json').write_text(json.dumps(changed), encoding='utf-8')
        with self.assertRaisesRegex(BridgeError, 'TASK_REJECTED'):
            self.claim()
        self.host.close()
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')

    def test_live_adapter_and_multiple_owners_are_refused(self):
        task_id = self.enqueue()
        self.connect()
        with self.store.transaction() as c:
            snapshot = json.loads(self.store.task(task_id)['snapshot'])
            snapshot['mode'] = 'live'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (json.dumps(snapshot), task_id))
        with self.assertRaisesRegex(BridgeError, 'TASK_REJECTED'):
            self.claim()
        self.host.close()
        owners = self.allowed + [{'app_id':'app','tenant_key':'tenant','user_id':'bob'}]
        (self.root / '.local/access.json').write_text(json.dumps(owners), encoding='utf-8')
        other = BrowserMockHost(self.root)
        self.addCleanup(other.close)
        with self.assertRaisesRegex(BridgeError, 'OWNER_ONLY'):
            other.respond(self.message('hello'))

    def test_disconnect_holds_task_and_blocks_next_task_without_retry(self):
        first = self.enqueue()
        second = self.enqueue(mid='m2')
        self.connect()
        self.claim()
        self.host.close()
        self.assertEqual(self.store.task(first)['state'], 'NEEDS_REVIEW')
        next_host = BrowserMockHost(self.root)
        self.addCleanup(next_host.close)
        hello = next_host.respond(self.message('hello'))
        response = next_host.respond({**self.message('claim'), 'seq':2, 'session':hello['session'],'run_id':hello['run_id']})
        self.assertIsNone(response['job'])
        self.assertEqual(self.store.task(second)['state'], 'QUEUED')


class NativePipeTests(BrowserFixture):
    def start_pipe(self):
        process = subprocess.Popen([sys.executable, '-X', 'utf8', '-c',
            'import sys; from pathlib import Path; from bridge.native_host import main; raise SystemExit(main(Path(sys.argv[1])))', str(self.root)],
            cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        outputs = queue.Queue()
        def read():
            try:
                while True:
                    item = read_message(process.stdout)
                    if item is None: break
                    outputs.put(item)
            except Exception:
                outputs.put({'test_reader_failed':True})
        thread = threading.Thread(target=read, daemon=True)
        thread.start()
        def cleanup():
            if not process.stdin.closed: process.stdin.close()
            try: process.wait(timeout=5)
            except subprocess.TimeoutExpired: process.kill(); process.wait(timeout=5)
            thread.join(timeout=2)
            process.stdout.close(); process.stderr.close()
        self.addCleanup(cleanup)
        def exchange(obj):
            obj['seq'] = exchange.sequence + 1
            write_message(process.stdin, obj)
            response = outputs.get(timeout=5)
            if response.get('ok'): exchange.sequence += 1
            return response
        exchange.sequence = 0
        return process, exchange

    @unittest.skipUnless(shutil.which('node'), 'Node required for cross-language framed transport test')
    def test_windows_native_frames_to_real_javascript_mock_executor_and_back(self):
        task_id = self.enqueue('合成😊' * 200)
        process, exchange = self.start_pipe()
        self.hello = exchange(self.message('hello'))
        self.assertTrue(self.hello['ok'])
        job = exchange(self.message('claim'))['job']
        script = ('import {readFileSync} from "node:fs"; import {mockResult} from ' +
                  json.dumps((ROOT / 'extension/browser-mock.mjs').as_uri()) + ';\n' +
                  'process.stdout.write(JSON.stringify(mockResult(JSON.parse(readFileSync(0,"utf8")))));')
        result = subprocess.run(['node','--input-type=module','-e',script], input=json.dumps(job, ensure_ascii=False),
                                encoding='utf-8', stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=5, check=True,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        response = exchange(self.message('complete', task_id=job['task_id'], lease=job['lease'], result=json.loads(result.stdout)))
        self.assertTrue(response['completed'])
        process.stdin.close()
        self.assertEqual(process.wait(timeout=5), 0)
        self.assertEqual(self.store.task(task_id)['state'], 'SUCCEEDED')

    def test_pipe_eof_holds_unfinished_task_and_invalid_frame_does_not_dump_data(self):
        task_id = self.enqueue()
        process, exchange = self.start_pipe()
        self.hello = exchange(self.message('hello'))
        exchange(self.message('claim'))
        reply = exchange({**self.message('claim'), 'secret':'synthetic-do-not-echo'})
        self.assertFalse(reply['ok'])
        self.assertNotIn('synthetic-do-not-echo', json.dumps(reply))
        self.assertEqual(process.wait(timeout=5), 2)
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
