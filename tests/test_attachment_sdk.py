"""Actual SDK EVENT frames to the preview runtime; network is forbidden."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import importlib.util
import json
import socket
import threading
import unittest
from unittest.mock import AsyncMock, patch

from bridge.attachment_gateway import AttachmentPreviewGateway
from bridge.domain import BridgeError
from bridge.feishu import require_sdk
import test_attachment_runtime as runtime_helpers
import test_feishu_sdk as sdk_helpers
from test_attachment_drafts import file_event
from test_m1 import event


def tearDownModule():
    # SDK import creates an idle Windows event loop; it is not a connection.
    import sys
    sdk = sys.modules.get('lark_oapi.ws.client')
    if sdk is not None and not sdk.loop.is_running() and not sdk.loop.is_closed(): sdk.loop.close()
    asyncio.set_event_loop(None)


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional SDK required')
class AttachmentSdkTests(runtime_helpers.RuntimeFixture):
    frame = sdk_helpers.SDKIntegrationTests.frame

    def setUp(self):
        super().setUp()
        original = socket.socket.connect
        def connect(sock, address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'):
                return original(sock,address)  # Windows asyncio socketpair only.
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        guard=patch('socket.socket.connect',connect); guard.start(); self.addCleanup(guard.stop)
        self.lark=require_sdk()
        self.sdk_loop=asyncio.new_event_loop()
        self.addCleanup(self.close_sdk_loop)
        from lark_oapi.core.log import logger
        old=logger.disabled; logger.disabled=True; self.addCleanup(setattr,logger,'disabled',old)

    def attach(self, runtime):
        self.handler=runtime.build_event_handler()
        # Each WS client creates an ExpiringCache task on the current loop.
        # asyncio.run clears that thread's current loop after each dispatch;
        # always restore the fixture-owned loop before creating another client.
        asyncio.set_event_loop(self.sdk_loop)
        self.ws=self.lark.ws.Client('app','synthetic-secret',event_handler=self.handler,log_level=self.lark.LogLevel.ERROR)
        self.ws._write_message=AsyncMock()

    def close_sdk_loop(self):
        async def drain():
            tasks=asyncio.all_tasks()-{asyncio.current_task()}
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
        self.sdk_loop.run_until_complete(drain())
        self.sdk_loop.close(); asyncio.set_event_loop(None)

    def dispatch(self, payload):
        frame=self.frame(payload)
        asyncio.run(self.ws._handle_data_frame(frame))
        return json.loads(frame.payload)

    def received(self, mid):
        with closing(self.store.connect()) as c:
            row=c.execute('SELECT receipt FROM inbound WHERE message_id=?',(mid,)).fetchone()
            return json.loads(row[0]) if row else None

    def test_sdk_submit_ack_follows_durable_frozen_task_and_single_charge(self):
        runtime=self.ready(); self.attach(runtime); seen=[]
        async def ack(_):
            self.assertIsNotNone(self.received('schema7-submit'))
            self.assertEqual(self.used(),2); seen.append(True)
        self.ws._write_message=AsyncMock(side_effect=ack)
        self.assertEqual(self.dispatch(self.payload)['code'],200)
        self.assertEqual(self.dispatch(self.payload)['code'],200)
        self.assertEqual(seen,[True,True]); self.assertEqual(len(self.rows('tasks')),2)
        task=self.rows('attachment_upload_jobs')[0]['task_id']
        self.task_id=task; self.assert_preserved('QUEUED')
        self.until(lambda: len(self.transport.items)==1)
        self.assertEqual(self.transport.items[0]['chat_id'],'chat-alice')
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_sdk_before_ready_and_after_close_returns_500_without_even_decoding(self):
        runtime=self.runtime(); self.attach(runtime); before=self.rows('inbound')
        with patch('bridge.feishu.require_sdk') as decode_sdk, self.assertLogs('bridge',level='ERROR'):
            self.assertEqual(self.dispatch(event('/settings','alice','too-early'))['code'],500)
            decode_sdk.assert_not_called()
        self.assertEqual(self.rows('inbound'),before)
        runtime.__enter__(); self.assertTrue(runtime.close()); self.stopped(runtime)
        with patch('bridge.feishu.require_sdk') as decode_sdk, self.assertLogs('bridge',level='ERROR'):
            self.assertEqual(self.dispatch(event('/settings','alice','too-late'))['code'],500)
            decode_sdk.assert_not_called()
        self.assertEqual(self.rows('inbound'),before)

    def test_sdk_during_factory_construction_does_not_acknowledge_acceptance(self):
        runtime=self.runtime(); self.attach(runtime); entered,release=threading.Event(),threading.Event(); errors=[]
        self.addCleanup(release.set)
        def factory(*args,**kwargs):
            entered.set(); release.wait(5); return AttachmentPreviewGateway(*args,**kwargs)
        def start():
            try: runtime.__enter__()
            except Exception as exc: errors.append(type(exc).__name__)
        with patch('bridge.attachment_runtime.AttachmentPreviewGateway',side_effect=factory):
            thread=threading.Thread(target=start); thread.start(); self.assertTrue(entered.wait(3))
            with self.assertLogs('bridge',level='ERROR'):
                self.assertEqual(self.dispatch(event('/settings','alice','during-start'))['code'],500)
            self.assertIsNone(self.received('during-start')); self.assertEqual(self.health_value()['gateway'],'starting')
            release.set(); thread.join(4); self.assertFalse(thread.is_alive()); self.assertEqual(errors,[])
        self.assertEqual(self.dispatch(event('/settings','alice','after-start'))['code'],200)
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_sdk_plain_and_rich_text_return_persisted_preview_rejection_without_task(self):
        runtime=self.ready(); self.attach(runtime)
        payloads=[event('synthetic ordinary question','alice','sdk-plain')]
        rich=event('','alice','sdk-rich'); msg=rich['event']['message']
        msg.update(message_type='post',content=json.dumps({'zh_cn':{'title':'','content':[[{'tag':'text','text':'synthetic rich question'}]]}}))
        payloads.append(rich)
        for payload in payloads:
            mid=payload['event']['message']['message_id']
            self.assertEqual(self.dispatch(payload)['code'],200)
            self.assertEqual(self.received(mid)['code'],'ATTACHMENT_PREVIEW_TEXT_DISABLED')
        self.assertEqual(len(self.rows('tasks')),1); self.assertEqual(self.used(),1)
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_sdk_invalid_identity_is_acknowledged_as_ignored_without_new_receipt(self):
        runtime=self.ready(); self.attach(runtime); before=self.rows('inbound')
        payloads=[]
        for key,value in (('app_id','other-app'),('tenant_key','other-tenant')):
            payload=event('/settings','alice','foreign-'+key); payload['header'][key]=value; payloads.append(payload)
        payloads.append(event('/settings','bob','foreign-user'))
        payload=event('/settings','alice','foreign-chat'); payload['event']['message']['chat_id']='other-chat'; payloads.append(payload)
        for payload in payloads: self.assertEqual(self.dispatch(payload)['code'],200)
        self.assertEqual(self.rows('inbound'),before); self.assertEqual(self.used(),1)
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_real_sdk_file_parent_and_async_download_keep_original_route_and_bytes(self):
        runtime=self.ready(); self.attach(runtime)
        self.assertEqual(self.dispatch(event('/files clear','alice','sdk-clear'))['code'],200)
        self.assertEqual(self.dispatch(event('/files new','alice','sdk-batch'))['code'],200)
        data='合成SDK附件内容。\n'.encode(); self.source.files['sdk-resource']=(data,len(data))
        payload=file_event(mid='sdk-file',parent='sdk-batch',key='sdk-resource',name='sdk.txt')
        self.assertEqual(self.dispatch(payload)['code'],200); self.assertEqual(self.dispatch(payload)['code'],200)
        def file(): return next(row for row in self.rows('attachment_files') if row['source_message_id']=='sdk-file')
        self.until(lambda: file()['state']=='READY')
        self.assertEqual(self.source.calls[-1],('sdk-file','sdk-resource'))
        self.assertEqual(sum(mid=='sdk-file' for mid,_ in self.source.calls),1)
        self.assertEqual((runtime._gateway.attachment_drafts.directory/(file()['id']+'.bin')).read_bytes(),data)
        self.until(lambda: any('附件检查通过' in item['content'] for item in self.transport.items))
        self.assertTrue(all(item['chat_id']=='chat-alice' for item in self.transport.items))
        self.assertEqual(self.used(),1); self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_concurrent_duplicate_sdk_frames_create_one_task_and_one_receipt(self):
        runtime=self.ready(); self.attach(runtime)
        with ThreadPoolExecutor(max_workers=4) as pool:
            responses=list(pool.map(lambda _:self.dispatch(self.payload),range(4)))
        self.assertEqual([r['code'] for r in responses],[200]*4)
        self.assertEqual(self.used(),2); self.assertEqual(len(self.rows('attachment_upload_jobs')),1)
        self.assertEqual(len([r for r in self.rows('outbox') if r['id'] not in self.original_outbox]),1)
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_failed_storage_ack_is_500_and_runtime_stops_before_redelivery_on_next_run(self):
        runtime=self.ready(); self.attach(runtime)
        with patch.object(self.store,'emit',side_effect=RuntimeError('synthetic private storage detail')):
            with self.assertLogs('bridge',level='ERROR') as logs:
                self.assertEqual(self.dispatch(self.payload)['code'],500)
        self.assertNotIn('private',str(logs.output)); self.stopped(runtime,'ATTACHMENT_RUNTIME_EVENT_FAILED')
        self.assertIsNone(self.received('schema7-submit')); self.assertEqual(self.used(),1)
        second=self.ready(); self.attach(second)
        self.assertEqual(self.dispatch(self.payload)['code'],200); self.assertEqual(self.used(),2)
        self.assertTrue(second.close()); self.stopped(second)

    def test_ack_transport_failure_after_commit_keeps_task_and_redelivery_is_duplicate(self):
        runtime=self.ready(); self.attach(runtime)
        self.ws._write_message=AsyncMock(side_effect=RuntimeError('synthetic lost ack'))
        with self.assertRaisesRegex(RuntimeError,'synthetic lost ack'): self.dispatch(self.payload)
        self.assertEqual(runtime.status['state'],'RUNNING'); self.assertEqual(self.used(),2)
        self.assertIsNotNone(self.received('schema7-submit'))
        self.ws._write_message=AsyncMock()
        self.assertEqual(self.dispatch(self.payload)['code'],200)
        self.assertEqual(self.used(),2); self.assertEqual(len(self.rows('attachment_upload_jobs')),1)
        self.assertTrue(runtime.close(5)); self.stopped(runtime)

    def test_sdk_conversion_failure_returns_fixed_500_and_stops_runtime(self):
        runtime=self.ready(); self.attach(runtime); original=self.lark.JSON.marshal
        def marshal(data,*args,**kwargs):
            if type(data).__name__=='P2ImMessageReceiveV1': raise ValueError('synthetic private conversion')
            return original(data,*args,**kwargs)
        with patch.object(self.lark.JSON,'marshal',side_effect=marshal), self.assertLogs('bridge',level='ERROR') as logs:
            response=self.dispatch(self.payload)
        self.assertEqual(response['code'],500); self.assertNotIn('private',str(logs.output))
        self.stopped(runtime,'ATTACHMENT_RUNTIME_EVENT_FAILED'); self.assertEqual(self.used(),1)

    def test_slow_sdk_conversion_is_drained_and_waiting_callback_is_rejected_after_stop(self):
        runtime=self.ready(); self.attach(runtime); original=self.lark.JSON.marshal
        entered,release,waiting=threading.Event(),threading.Event(),threading.Event(); results={}
        self.addCleanup(release.set)
        def marshal(data,*args,**kwargs):
            if type(data).__name__=='P2ImMessageReceiveV1' and data.event.message.message_id=='slow-conversion':
                entered.set(); release.wait(5)
            return original(data,*args,**kwargs)
        def dispatch(mid):
            if mid=='waiting-callback': waiting.set()
            results[mid]=self.dispatch(event('/settings','alice',mid))['code']
        with patch.object(self.lark.JSON,'marshal',side_effect=marshal), self.assertLogs('bridge',level='ERROR'):
            first=threading.Thread(target=dispatch,args=('slow-conversion',)); first.start(); self.assertTrue(entered.wait(3))
            second=threading.Thread(target=dispatch,args=('waiting-callback',)); second.start(); self.assertTrue(waiting.wait(2))
            self.assertFalse(runtime.close(.05)); self.lock_busy()
            release.set(); first.join(4); second.join(4)
            self.assertFalse(first.is_alive()); self.assertFalse(second.is_alive()); self.stopped(runtime)
        self.assertEqual(results,{'slow-conversion':200,'waiting-callback':500})
        self.assertIsNotNone(self.received('slow-conversion')); self.assertIsNone(self.received('waiting-callback'))
        self.assertEqual(self.used(),1)

    def test_sdk_after_owned_worker_failure_returns_500_without_receipt(self):
        runtime=self.ready(); self.attach(runtime)
        with patch.object(runtime._gateway,'poll_once',side_effect=RuntimeError('synthetic worker')):
            self.stopped(runtime,'ATTACHMENT_RUNTIME_REPLY_FAILED')
        with self.assertLogs('bridge',level='ERROR'):
            self.assertEqual(self.dispatch(event('/settings','alice','after-failure'))['code'],500)
        self.assertIsNone(self.received('after-failure'))

    def test_changed_redelivery_cannot_replace_frozen_submit_or_charge_again(self):
        runtime=self.ready(); self.attach(runtime)
        self.assertEqual(self.dispatch(self.payload)['code'],200); before=self.received('schema7-submit')
        changed=event('/files send '+'e'*32,'alice','schema7-submit')
        self.assertEqual(self.dispatch(changed)['code'],200)
        self.assertEqual(self.received('schema7-submit'),before); self.assertEqual(self.used(),2)
        self.assertTrue(runtime.close()); self.stopped(runtime)

    def test_building_handler_requires_optional_sdk_without_starting_runtime(self):
        runtime=self.runtime(); before=self.health_value()
        with patch('bridge.feishu.require_sdk',side_effect=BridgeError('FEISHU_SDK_MISSING')):
            with self.assertRaisesRegex(BridgeError,'SDK_MISSING'): runtime.build_event_handler()
        self.assertEqual(runtime.status['state'],'NEW'); self.assertEqual(self.health_value(),before)
        self.locks_free()


if __name__=='__main__': unittest.main()
