"""Real SDK objects/frames, simulated network. No Feishu/Poe requests are sent."""
import asyncio
import importlib.util
import json
import os
import socket
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch

from test_m1 import M1Fixture, event
from bridge.domain import BridgeError
from bridge.feishu import Gateway, FeishuTransport, require_sdk, run
from bridge.lock import ProcessLock
from bridge.operations import database_report

HAS_SDK = importlib.util.find_spec('lark_oapi') is not None


@unittest.skipUnless(HAS_SDK, 'Optional lark-oapi not installed; SDK integration not verified')
class SDKIntegrationTests(M1Fixture):
    def setUp(self):
        super().setUp()
        # Any accidental outbound connection fails the test before transmission.
        original_connect = socket.socket.connect
        def local_event_loop_only(sock, address):
            # Windows asyncio creates an internal loopback socketpair.
            if isinstance(address, tuple) and address[0] in ('127.0.0.1', '::1'):
                return original_connect(sock, address)
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        guard = patch('socket.socket.connect', new=local_event_loop_only)
        guard.start()
        self.addCleanup(guard.stop)
        self.lark = require_sdk()
        from lark_oapi.ws import client as runtime
        self.loop = asyncio.new_event_loop()
        loop_patch = patch.object(runtime, 'loop', self.loop)
        loop_patch.start()
        self.addCleanup(loop_patch.stop)
        self.addCleanup(self.close_test_loop)
        asyncio.set_event_loop(self.loop)
        from lark_oapi.core.log import logger
        old_disabled = logger.disabled
        logger.disabled = True
        self.addCleanup(setattr, logger, 'disabled', old_disabled)
        self.requests = []
        def create(request):
            from lark_oapi.api.im.v1 import CreateMessageResponse
            self.requests.append(request)
            response = CreateMessageResponse()
            response.code = 0
            return response
        self.client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=SimpleNamespace(create=create))))
        self.gateway = Gateway(self.store, self.catalog, self.config, FeishuTransport(self.client))
        self.handler = self.lark.EventDispatcherHandler.builder('', '').register_p2_im_message_receive_v1(self.gateway.on_sdk_message).build()
        self.ws = self.lark.ws.Client('app', 'synthetic-secret', event_handler=self.handler, log_level=self.lark.LogLevel.ERROR)
        self.ws._write_message = AsyncMock()

    def frame(self, payload, frame_type='event'):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame = Frame()
        frame.SeqID, frame.LogID, frame.service, frame.method = 0, 0, 1, FrameType.DATA.value
        for key, value in {'message_id': 'frame-id', 'trace_id': 'synthetic-trace', 'sum': '1', 'seq': '0', 'type': frame_type}.items():
            header = frame.headers.add()
            header.key, header.value = key, value
        frame.payload = json.dumps(payload).encode('utf-8')
        return frame

    def dispatch(self, payload):
        frame = self.frame(payload)
        asyncio.run(self.ws._handle_data_frame(frame))
        return json.loads(frame.payload)

    def test_real_event_frames_commands_and_two_user_mock_round_trip(self):
        commands = ['/bots', '/bot mock-b', '/settings', '/set response_style "short"', '/new', '/status']
        for index, command in enumerate(commands):
            self.assertEqual(self.dispatch(event(command, 'alice', 'command-' + str(index)))['code'], 200)
        for user, text, mid in [('alice', 'alice-private-question', 'qa'), ('bob', 'bob-private-question', 'qb')]:
            self.assertEqual(self.dispatch(event(text, user, mid))['code'], 200)
        self.dispatch(event('alice-private-question', 'alice', 'qa'))
        while self.gateway.poll_once():
            pass
        results = [r.request_body for r in self.requests if '[MOCK /' in r.request_body.content]
        self.assertEqual(len(results), 2)
        for body in results:
            expected = 'alice' if body.receive_id == 'chat-alice' else 'bob'
            self.assertIn(expected + '-private-question', body.content)
            self.assertNotIn(('bob' if expected == 'alice' else 'alice') + '-private-question', body.content)
            self.assertIn('模拟机器人 B' if expected == 'alice' else '模拟机器人 A', body.content)
            self.assertEqual(body.msg_type, 'text')
            self.assertEqual(len(body.uuid), 40)
        self.assertEqual(len({r.request_body.uuid for r in self.requests}), len(self.requests))
        self.assertEqual(database_report(self.root / '.local/state.sqlite3')['tasks'], {'SUCCEEDED': 2})

    def test_card_frame_is_not_dispatched_by_this_sdk_version(self):
        frame = self.frame({'schema': '2.0', 'header': {'event_type': 'card.action.trigger'}}, 'card')
        with patch.object(self.handler, '_do_without_validation') as callback:
            asyncio.run(self.ws._handle_data_frame(frame))
        callback.assert_not_called()
        self.ws._write_message.assert_not_awaited()

    def test_real_sdk_post_frames_preserve_owner_text_and_reject_mixed_resources(self):
        from bridge.domain import Incoming, Scope
        from bridge.poe_text import authorize_text, load_text_policy, OwnerTextService
        from bridge.service import Service
        from test_feishu_post import post_doc, post_event
        owner = self.allowed[:1]
        Service(self.store, self.catalog, owner).handle(Incoming(Scope('app', 'tenant', 'alice', 'chat-alice'), 'pair', '/settings'))
        (self.root / '.local/access.json').write_text(json.dumps(owner), encoding='utf-8')
        authorize_text(self.root, 3, 1, confirmed=True)
        policy, _ = load_text_policy(self.root, 'app')
        self.gateway.service = OwnerTextService(self.store, self.catalog, owner, policy)
        self.gateway.executor = 'browser_text'
        doc = {'title': '测试', 'content': [[{'tag': 'text', 'text': '请计算', 'style': ['bold']}],
                                           [{'tag': 'code_block', 'language': 'TEXT', 'text': '7+9'}]]}
        self.assertEqual(self.dispatch(post_event(doc))['code'], 200)
        self.assertEqual(self.dispatch(post_event(doc))['code'], 200)
        mixed = post_doc('must not forward'); mixed['content'][0].append({'tag': 'img', 'image_key': 'synthetic'})
        self.assertEqual(self.dispatch(post_event(mixed, mid='mixed'))['code'], 200)
        with self.store.transaction() as c:
            tasks = c.execute('SELECT snapshot FROM tasks').fetchall()
            self.assertEqual(len(tasks), 1)
            snapshot = json.loads(tasks[0][0])
            self.assertEqual(snapshot['question'], '测试\n请计算\n7+9')
            self.assertEqual(snapshot['source_message_type'], 'post')
            self.assertEqual(snapshot['reply_chat_id'], 'chat-alice')
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants').fetchone()[0], 1)
            rejected = json.loads(c.execute("SELECT receipt FROM inbound WHERE message_id='mixed'").fetchone()[0])
            self.assertEqual(rejected['code'], 'FEISHU_POST_HAS_RESOURCE')

    def test_real_sdk_file_frame_keeps_parent_binding_and_download_receipt_in_original_chat(self):
        from bridge.attachment_drafts import AttachmentDrafts
        from bridge.domain import Incoming, Scope
        from bridge.poe_text import authorize_text, load_text_policy, OwnerTextService
        from bridge.service import Service
        from test_attachment_drafts import MemorySource, file_event
        owner = self.allowed[:1]
        Service(self.store,self.catalog,owner).handle(Incoming(Scope('app','tenant','alice','chat-alice'),'pair','/settings'))
        (self.root/'.local/access.json').write_text(json.dumps(owner),encoding='utf-8')
        authorize_text(self.root,3,1,confirmed=True)
        policy,_=load_text_policy(self.root,'app')
        source=MemorySource();source.files['resource-1']=(b'non-sensitive test',18)
        drafts=AttachmentDrafts(self.store,policy,source)
        self.gateway.attachment_drafts=drafts
        self.gateway.service=OwnerTextService(self.store,self.catalog,owner,policy,parameters_enabled=True,attachment_drafts=drafts)
        self.gateway.executor='browser_text'
        self.assertEqual(self.dispatch(event('/files new',message_id='batch-1'))['code'],200)
        payload=file_event()
        self.assertEqual(self.dispatch(payload)['code'],200)
        self.assertEqual(self.dispatch(payload)['code'],200)
        drafts.poll_once()
        while self.gateway.poll_once(): pass
        with self.store.transaction() as c:
            row=c.execute('SELECT state,source_message_id FROM attachment_files').fetchone()
            self.assertEqual(tuple(row),('READY','file-1'))
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],0)
            receipts=c.execute("SELECT chat_id,state FROM outbox WHERE content LIKE '附件检查通过%' ").fetchall()
            self.assertEqual([tuple(r) for r in receipts],[('chat-alice','SENT')])
        self.assertEqual(source.calls,[('file-1','resource-1')])

        # Actual SDK frames must retain a text reply's parent after Feishu Web
        # emits an unquoted file. Receiving that file alone cannot download it.
        source.files['resource-2']=(b'second synthetic note\n',22)
        unquoted=file_event(mid='web-file',name='web.txt',key='resource-2',parent=None)
        self.assertEqual(self.dispatch(unquoted)['code'],200)
        self.assertFalse(drafts.poll_once())
        with self.store.transaction() as c:
            self.assertEqual(c.execute("SELECT state FROM attachment_files WHERE source_message_id='web-file'").fetchone()[0],'UNBOUND')
            draft_id=c.execute('SELECT id FROM attachment_drafts').fetchone()[0]
        binding=event('/files add '+draft_id[:12],message_id='web-binding')
        binding['event']['message']['parent_id']='web-file'
        self.assertEqual(self.dispatch(binding)['code'],200)
        self.assertEqual(self.dispatch(binding)['code'],200)
        self.assertTrue(drafts.poll_once())
        with self.store.transaction() as c:
            self.assertEqual(c.execute("SELECT state FROM attachment_files WHERE source_message_id='web-file'").fetchone()[0],'READY')
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants').fetchone()[0],0)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],0)
        self.assertEqual(source.calls,[('file-1','resource-1'),('web-file','resource-2')])

    def test_storage_failure_returns_failed_ack_without_raw_exception(self):
        with patch.object(self.gateway.service, 'handle', side_effect=RuntimeError('sensitive-body-must-not-leak')):
            with self.assertLogs('bridge', level='ERROR') as logs:
                response = self.dispatch(event())
        self.assertEqual(response['code'], 500)
        self.assertNotIn('sensitive-body', str(logs.output))
        self.assertEqual(database_report(self.root / '.local/state.sqlite3')['tasks'], {})

    def test_api_error_retains_unknown_delivery_without_retry(self):
        from lark_oapi.api.im.v1 import CreateMessageResponse
        def create(request):
            self.requests.append(request)
            response = CreateMessageResponse()
            response.code, response.msg = 99991672, 'sensitive upstream explanation'
            return response
        self.client.im.v1.message.create = create
        self.dispatch(event('/bots'))
        with self.assertLogs('bridge', level='ERROR') as logs:
            self.gateway.poll_once()
        self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.requests), 1)
        self.assertNotIn('sensitive upstream', str(logs.output))
        with self.store.transaction() as c:
            row = c.execute('SELECT state,error_code FROM outbox').fetchone()
            self.assertEqual(tuple(row), ('DELIVERY_UNKNOWN', 'FEISHU_99991672'))

    def run_with_fake_connection(self, start, *, executor='local_mock', attachment_drafts=False):
        (self.root / '.local/access.json').write_text(json.dumps(self.allowed), encoding='utf-8')
        (self.root / 'config').mkdir(exist_ok=True)
        (self.root / 'config/bots.example.json').write_text(json.dumps(list(self.catalog.entries.values())), encoding='utf-8')
        with patch.object(self.lark.ws.Client, 'start', start), patch.dict(os.environ, {'FEISHU_APP_ID': 'app', 'FEISHU_APP_SECRET': 'synthetic-local-secret'}):
            run(self.root, executor=executor, attachment_drafts=attachment_drafts)

    def close_test_loop(self):
        async def drain():
            pending = asyncio.all_tasks() - {asyncio.current_task()}
            for task in pending:
                task.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
        self.loop.run_until_complete(drain())
        self.loop.close()
        asyncio.set_event_loop(None)

    def test_failed_startup_is_sanitized_and_releases_process_lock(self):
        def start(ws):
            raise RuntimeError('wss://sensitive-connection/?secret=do-not-print')
        with self.assertRaisesRegex(BridgeError, '^FEISHU_CONNECTION_FAILED$'):
            self.run_with_fake_connection(start)
        with ProcessLock(self.root / '.local/gateway.lock'):
            pass
        self.assertTrue(database_report(self.root / '.local/state.sqlite3')['gateway_stopped'])

    def test_worker_failure_stops_websocket_instead_of_accepting_forever(self):
        from lark_oapi.ws import client as runtime
        def start(ws):
            runtime.loop.run_until_complete(asyncio.sleep(5))
        with patch.object(Gateway, 'poll_once', side_effect=RuntimeError('synthetic failure')):
            with self.assertLogs('bridge', level='ERROR'):
                with self.assertRaisesRegex(BridgeError, '^GATEWAY_WORKER_FAILED$'):
                    self.run_with_fake_connection(start)
        report = database_report(self.root / '.local/state.sqlite3')
        self.assertTrue(report['gateway_stopped'])
        self.assertTrue(report['worker_failed'])

    def test_attachment_worker_failure_stops_gateway_and_does_not_consume_text_budget(self):
        from bridge.domain import Incoming, Scope
        from bridge.service import Service
        from bridge.poe_text import authorize_text
        from bridge.attachment_drafts import AttachmentDrafts
        from lark_oapi.ws import client as runtime
        self.allowed=self.allowed[:1]
        Service(self.store,self.catalog,self.allowed).handle(Incoming(Scope('app','tenant','alice','chat-alice'),'pair','/settings'))
        (self.root/'.local/access.json').write_text(json.dumps(self.allowed),encoding='utf-8')
        authorize_text(self.root,3,1,confirmed=True)
        def start(ws): runtime.loop.run_until_complete(asyncio.sleep(5))
        with patch.object(AttachmentDrafts,'poll_once',side_effect=RuntimeError('private synthetic failure')), \
                patch.object(FeishuTransport,'send',return_value=(True,'FEISHU_0')):
            with self.assertLogs('bridge',level='ERROR') as logs:
                with self.assertRaisesRegex(BridgeError,'GATEWAY_WORKER_FAILED'):
                    self.run_with_fake_connection(start,executor='browser_text',attachment_drafts=True)
        self.assertNotIn('private synthetic failure',str(logs.output))
        report=database_report(self.root/'.local/state.sqlite3')
        self.assertTrue(report['gateway_stopped']);self.assertTrue(report['worker_failed'])
        with self.store.transaction() as c:
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants').fetchone()[0],0)

    @classmethod
    def tearDownClass(cls):
        from lark_oapi.ws import client as runtime
        if not runtime.loop.is_running():
            runtime.loop.close()
        asyncio.set_event_loop(None)


if __name__ == '__main__':
    unittest.main()
