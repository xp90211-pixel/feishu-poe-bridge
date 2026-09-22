"""Pinned official SDK EVENT frames with network forbidden and temporary data."""
import asyncio
import importlib.util
import json
import socket
import sys
import unittest
from unittest.mock import AsyncMock, patch

from bridge.domain import BridgeError
from bridge.feishu import require_sdk
from bridge.poe_video_intake import VideoIntakeReceiver
import test_poe_video_intake as intake_fixture


@unittest.skipUnless(importlib.util.find_spec('lark_oapi') is not None, 'Optional Feishu SDK not installed')
class VideoIntakeSdkTests(unittest.TestCase):
    rows = intake_fixture.VideoIntakeTests.rows
    values = intake_fixture.VideoIntakeTests.values
    initialize = intake_fixture.VideoIntakeTests.initialize
    event = intake_fixture.VideoIntakeTests.event
    register = intake_fixture.VideoIntakeTests.register
    pending = intake_fixture.VideoIntakeTests.pending
    synthetic_cost = intake_fixture.VideoIntakeTests.synthetic_cost
    state = intake_fixture.VideoIntakeTests.state

    def setUp(self):
        intake_fixture.VideoIntakeTests.setUp(self)
        self.pending()
        original_connect=socket.socket.connect
        def forbid_network(sock,address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'):
                return original_connect(sock,address)  # Windows asyncio socketpair.
            raise AssertionError('OFFLINE_VIDEO_SDK_NETWORK_FORBIDDEN')
        guard=patch('socket.socket.connect',new=forbid_network);guard.start();self.addCleanup(guard.stop)
        import_owned='lark_oapi.ws.client' not in sys.modules
        self.lark=require_sdk()
        from lark_oapi.ws import client as module
        if import_owned:
            imported_loop=module.loop
            def close_owned_import_loop():
                if not imported_loop.is_closed():self.drain_loop(imported_loop)
                asyncio.set_event_loop(None)
            self.addCleanup(close_owned_import_loop)
        self.loop=asyncio.new_event_loop()
        loop_patch=patch.object(module,'loop',self.loop);loop_patch.start();self.addCleanup(loop_patch.stop)
        self.addCleanup(self.close_client_loop)
        asyncio.set_event_loop(self.loop)
        from lark_oapi.core.log import logger
        old=logger.disabled;logger.disabled=True;self.addCleanup(setattr,logger,'disabled',old)
        self.receiver=VideoIntakeReceiver(self.intakes,self.plan['id'])
        self.handler=(self.lark.EventDispatcherHandler.builder('','')
            .register_p2_im_message_receive_v1(self.receiver.on_sdk_message).build())
        self.ws=self.lark.ws.Client('app_synthetic','synthetic-not-a-live-secret',event_handler=self.handler,
                                   log_level=self.lark.LogLevel.ERROR)
        self.ws._write_message=AsyncMock()

    @staticmethod
    def drain_loop(loop):
        async def drain():
            pending=asyncio.all_tasks()-{asyncio.current_task()}
            for task in pending:task.cancel()
            await asyncio.gather(*pending,return_exceptions=True)
        loop.run_until_complete(drain())
        if asyncio.all_tasks(loop):raise AssertionError('SYNTHETIC_SDK_TASKS_REMAIN')
        loop.close()

    def close_client_loop(self):
        self.drain_loop(self.loop)
        self.assertTrue(self.loop.is_closed())
        asyncio.set_event_loop(None)

    def dispatch(self,payload):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame=Frame();frame.SeqID=0;frame.LogID=0;frame.service=1;frame.method=FrameType.DATA.value
        for key,value in {'message_id':'synthetic-frame','trace_id':'synthetic-trace','sum':'1','seq':'0','type':'event'}.items():
            header=frame.headers.add();header.key=key;header.value=value
        frame.payload=json.dumps(payload,ensure_ascii=False).encode('utf-8')
        self.loop.run_until_complete(self.ws._handle_data_frame(frame))
        return json.loads(frame.payload)

    def test_official_sdk_event_objects_bind_real_fields_and_redeliver_once(self):
        with self.synthetic_cost():self.assertEqual(self.dispatch(self.event())['code'],200)
        before=self.state();self.assertEqual(self.dispatch(self.event())['code'],200)
        self.assertEqual(self.state(),before)
        self.assertEqual(self.ws._write_message.await_count,2)
        self.assertEqual(self.values('intake')[0]['source_message_id'],'om_synthetic_video_source')
        self.assertEqual(self.values('intake')[0]['source_created_at_ms'],150000)
        self.assertEqual(len(self.values('grant')),1);self.assertEqual(self.values('grant')[0]['used'],1)

    def test_sdk_reply_or_file_ack_does_not_mean_video_request_accepted(self):
        before=self.state()
        for name,value in [('parent_id','om_original'),('message_type','file'),('root_id','om_original')]:
            payload=self.event();payload['event']['message'][name]=value
            self.assertEqual(self.dispatch(payload)['code'],200)
        self.assertEqual(self.state(),before);self.assertEqual(self.values('grant'),[])

    def test_unavailable_cost_returns_sdk_500_without_partial_intake_consumption(self):
        before=self.state();self.assertEqual(self.dispatch(self.event())['code'],500)
        self.assertEqual(self.state(),before);self.assertEqual(self.values('grant'),[])

    def test_known_rolled_back_sdk_failure_then_same_event_delivery_creates_one_task(self):
        before=self.state()
        with self.synthetic_cost(),patch.object(self.store,'emit',side_effect=BridgeError('SYNTHETIC_OUTBOX_FAILURE')):
            self.assertEqual(self.dispatch(self.event())['code'],500)
        self.assertEqual(self.state(),before)
        with self.synthetic_cost():self.assertEqual(self.dispatch(self.event())['code'],200)
        self.assertEqual(len(self.rows('tasks')),1);self.assertEqual(len(self.rows('inbound')),1)
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_raw_dictionary_is_not_the_typed_sdk_callback_interface(self):
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'EVENT_TYPE_REQUIRED'):self.receiver.on_sdk_message(self.event())
        self.assertEqual(self.state(),before)


if __name__=='__main__':unittest.main()
