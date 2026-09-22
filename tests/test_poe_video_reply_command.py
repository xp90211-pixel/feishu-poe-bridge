"""Original completion command with synthetic stores and fixed fake transports."""
from contextlib import contextmanager,redirect_stdout,redirect_stderr
from copy import deepcopy
from io import StringIO
import asyncio
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace,ModuleType
import unittest
from unittest.mock import MagicMock,patch

from bridge.config import FeishuConfig
from bridge.poe_video_reply_command import send_reply,main,_open_transport
from test_poe_video_completion_delivery import CompleteOriginal
import test_poe_video_result_delivery as fixture


class OriginalVideoReplyCommandTests(CompleteOriginal,unittest.TestCase):
    rows=fixture.CompletedVideoReplyTests.rows
    values=fixture.CompletedVideoReplyTests.values
    initialize=fixture.CompletedVideoReplyTests.initialize
    event=fixture.CompletedVideoReplyTests.event
    register=fixture.CompletedVideoReplyTests.register
    pending=fixture.CompletedVideoReplyTests.pending
    synthetic_cost=fixture.CompletedVideoReplyTests.synthetic_cost
    state=fixture.CompletedVideoReplyTests.state
    gateway=fixture.CompletedVideoReplyTests.gateway
    consume=fixture.CompletedVideoReplyTests.consume
    retire=fixture.CompletedVideoReplyTests.retire
    service=fixture.CompletedVideoReplyTests.service
    reply=fixture.CompletedVideoReplyTests.reply
    mutate_reply=fixture.CompletedVideoReplyTests.mutate_reply

    def setUp(self):
        fixture.CompletedVideoReplyTests.setUp(self)
        self.access_path=self.root/'.local/access.json'
        self.access_path.write_text(json.dumps(self.config.allowed),encoding='utf-8')
        guard=patch.dict(os.environ,{'FEISHU_APP_SECRET':'synthetic-cli-secret'})
        guard.start();self.addCleanup(guard.stop)
        self.opens=0;self.closed=0;self.before_open=None

    def review_hash(self):
        with self.service() as service:return service.inspect()['snapshot_sha256']

    @contextmanager
    def transport_context(self,config):
        self.opens+=1
        self.assertEqual(config.app_id,self.owner.app_id);self.assertEqual(config.allowed,self.config.allowed)
        try:
            if self.before_open:self.before_open()
            yield self.transport
        finally:self.closed+=1

    def command(self,**changes):
        options=dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,task_id=self.task_id,
                     expected_snapshot_sha256=self.review_hash())
        options.update(changes)
        with patch('bridge.poe_video_reply_command._open_transport',self.transport_context):
            return send_reply(self.root,**options)

    def argv(self):
        return ['--root',str(self.root),'--intake-id',self.plan['id'],'--plan-sha256',self.plan_sha,
                '--task-id',self.task_id,'--expected-snapshot-sha256',self.review_hash()]

    def test_pending_original_reply_is_the_only_write_and_intent_precedes_one_transport(self):
        before=self.state()
        def send(item):
            self.assertEqual(self.reply()['state'],'SENDING');self.sent.append(item)
            self.assertEqual(item['chat_id'],self.owner.chat_id);self.assertEqual(item['id'],self.reply_id)
            return True,'FEISHU_0'
        self.transport.send=send
        result=self.command();self.assertTrue(result['ok']);self.assertTrue(result['attempted'])
        expected=deepcopy(before);row=next(r for r in expected['outbox'] if r['id']==self.reply_id)
        row.update(state='SENT',error_code='FEISHU_0')
        self.assertEqual(self.state(),expected);self.assertEqual((self.opens,self.closed,len(self.sent)),(1,1,1))
        self.assertFalse(result['poe_send_enabled']);self.assertFalse(result['usage_restored'])

    def test_unknown_receipt_stops_before_credentials_sdk_or_hidden_prompt(self):
        self.mutate_reply(state='DELIVERY_UNKNOWN');before=self.state()
        with patch('bridge.poe_video_reply_command.load_config',side_effect=AssertionError('config read')), \
             patch('bridge.poe_video_reply_command.getpass.getpass',side_effect=AssertionError('secret prompt')):
            result=self.command(prompt_secret=True)
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_DELIVERY_REVIEW_REQUIRED')
        self.assertEqual(before,self.state());self.assertEqual((self.opens,len(self.sent)),(0,0))

    def test_stale_review_stops_before_credentials_and_transport(self):
        old=self.review_hash();self.mutate_reply(error_code='CHANGED_AFTER_REVIEW');before=self.state()
        with patch('bridge.poe_video_reply_command.load_config',side_effect=AssertionError('config read')):
            result=self.command(expected_snapshot_sha256=old)
        self.assertEqual(result['code'],'POE_VIDEO_RESULT_REVIEW_STALE');self.assertEqual(before,self.state())
        self.assertEqual((self.opens,len(self.sent)),(0,0))

    def test_fresh_sent_review_needs_neither_access_file_nor_secret_and_does_not_send(self):
        self.assertTrue(self.command()['ok']);before=self.state();self.access_path.unlink()
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':''}), \
             patch('bridge.poe_video_reply_command.load_config',side_effect=AssertionError('config read')):
            result=self.command(prompt_secret=True)
        self.assertTrue(result['ok']);self.assertFalse(result['attempted']);self.assertTrue(result['already_confirmed'])
        self.assertEqual(before,self.state());self.assertEqual((self.opens,len(self.sent)),(1,1))

    def test_missing_secret_without_prompt_keeps_original_pending_without_sdk(self):
        before=self.state()
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':''}):result=self.command()
        self.assertEqual(result['code'],'FEISHU_APP_SECRET_MISSING');self.assertEqual(before,self.state())
        self.assertEqual(self.opens,0)

    def test_noninteractive_secret_prompt_is_refused_without_echo_fallback(self):
        before=self.state()
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':''}),patch('sys.stdin.isatty',return_value=False), \
             patch('bridge.poe_video_reply_command.getpass.getpass',side_effect=AssertionError('unhidden input')):
            result=self.command(prompt_secret=True)
        self.assertEqual(result['code'],'POE_VIDEO_REPLY_LOCAL_TERMINAL_REQUIRED');self.assertEqual(before,self.state())
        self.assertEqual(self.opens,0)

    def test_expanded_access_is_rejected_before_any_hidden_input_or_sdk(self):
        self.access_path.write_text(json.dumps(self.config.allowed*2),encoding='utf-8');before=self.state()
        with patch('bridge.poe_video_reply_command.getpass.getpass',side_effect=AssertionError('secret prompt')):
            result=self.command(prompt_secret=True)
        self.assertEqual(result['code'],'POE_VIDEO_REPLY_ACCESS_CHANGED');self.assertEqual(before,self.state())
        self.assertEqual(self.opens,0)

    def test_access_change_during_secret_input_keeps_reply_pending(self):
        def entered(prompt):
            self.access_path.write_text('[]',encoding='utf-8');return 'synthetic-cli-secret'
        before=self.state()
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':''}),patch('sys.stdin.isatty',return_value=True), \
             patch('bridge.poe_video_reply_command.getpass.getpass',side_effect=entered):
            result=self.command(prompt_secret=True)
        self.assertFalse(result['ok']);self.assertEqual(before,self.state());self.assertEqual(self.opens,0)

    def test_access_change_during_sdk_setup_stops_before_send_intent(self):
        self.before_open=lambda:self.access_path.write_text('[]',encoding='utf-8');before=self.state()
        result=self.command();self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_REPLY_ACCESS_CHANGED')
        self.assertEqual(before,self.state());self.assertEqual((self.opens,self.closed,len(self.sent)),(1,1,0))

    def test_snapshot_change_during_sdk_setup_is_rechecked_before_intent(self):
        self.before_open=lambda:self.mutate_reply(error_code='CHANGED_DURING_SETUP')
        result=self.command();self.assertEqual(result['code'],'POE_VIDEO_RESULT_REVIEW_STALE')
        self.assertEqual(self.reply()['state'],'PENDING');self.assertEqual(self.reply()['error_code'],'CHANGED_DURING_SETUP')
        self.assertEqual((self.opens,self.closed,len(self.sent)),(1,1,0))

    def test_access_change_during_transport_keeps_unknown_original_delivery(self):
        def send(item):
            self.sent.append(item);self.access_path.write_text('[]',encoding='utf-8');return True,'FEISHU_0'
        self.transport.send=send
        result=self.command();self.assertFalse(result['ok']);self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN')
        before=self.state();again=self.command()
        self.assertEqual(again['code'],'POE_VIDEO_DELIVERY_REVIEW_REQUIRED');self.assertEqual(before,self.state())
        self.assertEqual((self.opens,len(self.sent)),(1,1))

    def test_negative_ack_is_not_retried_or_given_a_new_outbox(self):
        def send(item):self.sent.append(item);return False,'FEISHU_500'
        self.transport.send=send
        result=self.command();self.assertFalse(result['ok']);self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN')
        before=self.state();again=self.command();self.assertFalse(again['ok'])
        self.assertEqual(before,self.state());self.assertEqual((self.opens,len(self.sent)),(1,1))

    def test_transport_exception_does_not_expose_credential_or_mark_sent(self):
        def lost(item):self.sent.append(item);raise OSError('synthetic-cli-secret')
        self.transport.send=lost
        result=self.command();self.assertFalse(result['ok']);self.assertNotIn('synthetic-cli-secret',json.dumps(result))
        self.assertEqual(self.reply()['state'],'DELIVERY_UNKNOWN');self.assertEqual((self.opens,self.closed,len(self.sent)),(1,1,1))

    def test_sdk_setup_failure_keeps_pending_and_redacts_exception(self):
        def fail():raise RuntimeError('synthetic-cli-secret')
        self.before_open=fail;before=self.state();result=self.command()
        self.assertEqual(result['code'],'POE_VIDEO_ORIGINAL_REPLY_UNAVAILABLE')
        self.assertNotIn('synthetic-cli-secret',json.dumps(result));self.assertEqual(before,self.state())
        self.assertEqual((self.opens,self.closed,len(self.sent)),(1,1,0))

    def test_cli_cannot_override_url_recipient_or_supply_a_secret_argument(self):
        before=self.state()
        for extra in (['--url','https://example.test'],['--chat-id','other'],['--app-secret','synthetic-cli-secret']):
            with self.subTest(extra=extra[0]),redirect_stderr(StringIO()),self.assertRaises(SystemExit) as rejected:
                main(self.argv()+extra)
            self.assertEqual(rejected.exception.code,2)
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_actual_cli_process_on_sent_original_needs_no_secret_and_never_reopens_intake(self):
        self.assertTrue(self.command()['ok']);before=self.state()
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':''}):
            process=subprocess.run([sys.executable,'-X','utf8','-m','bridge.poe_video_reply_command',*self.argv()],
                cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=10)
        self.assertEqual(process.returncode,0,process.stderr);result=json.loads(process.stdout)
        self.assertTrue(result['already_confirmed']);self.assertFalse(result['attempted'])
        self.assertEqual(before,self.state());self.assertEqual(len(self.sent),1)


class FixedVideoReplySdkBuilderTests(unittest.TestCase):
    def test_fixed_rest_builder_uses_timeout_and_restores_logger_without_websocket_client(self):
        builder=MagicMock();client=SimpleNamespace(im=SimpleNamespace())
        for name in ('app_id','app_secret','timeout','log_level'):getattr(builder,name).return_value=builder
        builder.build.return_value=client
        sdk=SimpleNamespace(Client=SimpleNamespace(builder=lambda:builder),LogLevel=SimpleNamespace(ERROR='ERROR'))
        logger=SimpleNamespace(disabled=False);module=ModuleType('lark_oapi.core.log');module.logger=logger
        config=FeishuConfig('synthetic-app','synthetic-secret','synthetic-tenant',[])
        with patch('bridge.feishu.require_sdk',return_value=sdk),patch.dict(sys.modules,{'lark_oapi.core.log':module}):
            with _open_transport(config) as transport:
                self.assertIs(transport.client,client);self.assertTrue(logger.disabled)
            self.assertFalse(logger.disabled)
        builder.timeout.assert_called_once_with(10);builder.app_id.assert_called_once_with('synthetic-app')
        builder.app_secret.assert_called_once_with('synthetic-secret');builder.build.assert_called_once()

    def test_first_sdk_import_does_not_close_an_existing_callers_loop(self):
        caller=asyncio.new_event_loop();self.addCleanup(caller.close)
        builder=MagicMock()
        for name in ('app_id','app_secret','timeout','log_level'):getattr(builder,name).return_value=builder
        sdk=SimpleNamespace(Client=SimpleNamespace(builder=lambda:builder),LogLevel=SimpleNamespace(ERROR='ERROR'))
        log=ModuleType('lark_oapi.core.log');log.logger=SimpleNamespace(disabled=False)
        def imported():
            sys.modules['lark_oapi.ws.client']=SimpleNamespace(loop=caller)
            return sdk
        with patch.dict(sys.modules,{'lark_oapi.core.log':log}),patch('bridge.feishu.require_sdk',side_effect=imported):
            sys.modules.pop('lark_oapi.ws.client',None)
            with _open_transport(FeishuConfig('synthetic-app','synthetic-secret','synthetic-tenant',[])):pass
            self.assertFalse(caller.is_closed())

    @unittest.skipUnless(importlib.util.find_spec('lark_oapi') is not None,'Optional Feishu SDK not installed')
    def test_pinned_sdk_rest_request_and_process_cleanup_with_network_forbidden(self):
        code='''
import asyncio,faulthandler,json,socket,sys
faulthandler.dump_traceback_later(45)
from unittest.mock import patch
from bridge.config import FeishuConfig
from bridge.poe_video_reply_command import _open_transport,_close_process_sdk
original=socket.socket.connect
def no_network(sock,address):
    if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'):return original(sock,address)
    raise AssertionError('OFFLINE_NETWORK_FORBIDDEN')
seen=[]
with patch('socket.socket.connect',new=no_network),patch('requests.sessions.Session.request',side_effect=AssertionError('OFFLINE_HTTP_FORBIDDEN')):
    with _open_transport(FeishuConfig('synthetic-app','synthetic-secret','synthetic-tenant',[])) as transport:
        from lark_oapi.api.im.v1 import CreateMessageResponse
        from lark_oapi.core.log import logger
        assert logger.disabled
        def create(request):
            assert request.receive_id_type=='chat_id'
            assert request.request_body.receive_id=='synthetic-original-chat'
            assert request.request_body.uuid=='a'*40
            assert json.loads(request.request_body.content)=={'text':'original private result'}
            seen.append(request);response=CreateMessageResponse();response.code=0;return response
        with patch.object(transport.client.im.v1.message,'create',side_effect=create):
            assert transport.send({'id':'a'*40,'chat_id':'synthetic-original-chat','content':'original private result'})==(True,'FEISHU_0')
    _close_process_sdk()
    from lark_oapi.ws import client
    assert client.loop.is_closed() and len(seen)==1
faulthandler.cancel_dump_traceback_later()
print(json.dumps({'ok':True,'requests_built':1,'network_calls':0,'sdk_loop_closed':True}))
'''
        result=subprocess.run([sys.executable,'-X','utf8','-W','error::ResourceWarning','-c',code],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=60)
        self.assertEqual(result.returncode,0,result.stderr)
        self.assertEqual(json.loads(result.stdout),{'ok':True,'requests_built':1,'network_calls':0,'sdk_loop_closed':True})
        self.assertNotIn('ResourceWarning',result.stderr);self.assertNotIn('synthetic-secret',result.stdout+result.stderr)
