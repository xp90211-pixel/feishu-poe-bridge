"""Pinned SDK lifecycle on one fake socket, with external network forbidden."""
import asyncio
import importlib.util
import json
import socket
import sys
import threading
import unittest
from unittest.mock import patch

from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.domain import BridgeError
from bridge.feishu import require_sdk
from bridge.lock import ProcessLock
from bridge.poe_video_runtime import VideoGatewayRuntime
import test_poe_video_runtime as helpers
from test_attachment_sdk_session import SyntheticSocket


@unittest.skipUnless(importlib.util.find_spec('lark_oapi') is not None, 'Optional Feishu SDK not installed')
class VideoRuntimeSdkTests(unittest.TestCase):
    rows = helpers.VideoRuntimeTests.rows
    values = helpers.VideoRuntimeTests.values
    initialize = helpers.VideoRuntimeTests.initialize
    event = helpers.VideoRuntimeTests.event
    register = helpers.VideoRuntimeTests.register
    pending = helpers.VideoRuntimeTests.pending
    synthetic_cost = helpers.VideoRuntimeTests.synthetic_cost
    state = helpers.VideoRuntimeTests.state
    health = helpers.VideoRuntimeTests.health
    wait_for = helpers.VideoRuntimeTests.wait_for
    free_locks = helpers.VideoRuntimeTests.free_locks
    bind_target = helpers.VideoRuntimeTests.bind_target

    def setUp(self):
        helpers.VideoRuntimeTests.setUp(self)
        original_connect=socket.socket.connect
        def no_network(sock,address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'):return original_connect(sock,address)
            raise AssertionError('OFFLINE_VIDEO_SDK_NETWORK_FORBIDDEN')
        for guard in (patch('socket.socket.connect',new=no_network),
                      patch('requests.sessions.Session.request',side_effect=AssertionError('OFFLINE_VIDEO_HTTP_FORBIDDEN'))):
            guard.start();self.addCleanup(guard.stop)
        import_owned='lark_oapi.ws.client' not in sys.modules
        self.lark=require_sdk()
        from lark_oapi.ws import client as module
        self.sdk=module;self.old_loop=module.loop
        if import_owned:
            def close_import_loop():
                if not self.old_loop.is_closed():
                    self.assertFalse(asyncio.all_tasks(self.old_loop));self.old_loop.close()
                asyncio.set_event_loop(None)
            self.addCleanup(close_import_loop)
        self.sockets=[];self.connect_started=threading.Event();self.connect_release=None
        async def websocket(*args,**kwargs):
            self.connect_started.set()
            while self.connect_release is not None and not self.connect_release.is_set():await asyncio.sleep(.01)
            connection=SyntheticSocket();self.sockets.append(connection);return connection
        guard=patch('lark_oapi.ws.client.websockets.connect',side_effect=websocket);guard.start();self.addCleanup(guard.stop)

    def factory(self,lark,handler):
        from lark_oapi.ws.const import DEVICE_ID,SERVICE_ID
        client=lark.ws.Client(self.owner.app_id,'synthetic-no-live-secret',event_handler=handler,log_level=lark.LogLevel.ERROR)
        client._get_conn_url=lambda:'wss://synthetic.invalid/socket?'+DEVICE_ID+'=synthetic&'+SERVICE_ID+'=1'
        client._reconnect_nonce=0;client._reconnect_interval=.02;client._reconnect_count=1
        return client

    def session(self, **changes):
        runtime=VideoGatewayRuntime(self.store,self.owner,self.config,self.transport,
            intake_id=self.plan['id'],plan_sha256=self.plan_sha,clock=lambda:self.now,monotonic=lambda:self.mono,
            poll_interval=.02,heartbeat_interval=.04,startup_timeout=.2,shutdown_timeout=.1)
        options=dict(client_factory=self.factory,startup_timeout=4,shutdown_timeout=.1);options.update(changes)
        session=AttachmentSdkSession(runtime,**options)
        def cleanup():
            self.assertTrue(session.close(6))
            self.assertTrue(session.status['loop_closed']);self.assertTrue(session.status['sdk_cleanup_complete'])
            self.assertEqual(session.status['owned_tasks'],0);self.assertEqual(runtime.status['workers_alive'],0)
            self.assertIs(self.sdk.loop,self.old_loop);self.free_locks()
        self.addCleanup(cleanup)
        return session

    def inbound(self,session,payload):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame=Frame();frame.SeqID=0;frame.LogID=0;frame.service=1;frame.method=FrameType.DATA.value
        for key,value in {'message_id':'synthetic-runtime-frame','trace_id':'synthetic-trace','sum':'1','seq':'0','type':'event'}.items():
            header=frame.headers.add();header.key=key;header.value=value
        frame.payload=json.dumps(payload,ensure_ascii=False).encode('utf-8')
        session._loop.call_soon_threadsafe(self.sockets[-1].inbox.put_nowait,frame.SerializeToString())

    def test_sdk_start_receives_one_source_and_drains_all_owned_tasks(self):
        with self.synthetic_cost():
            session=self.session();session.__enter__()
            self.assertEqual(session.status['state'],'CONNECTED');self.assertFalse(self.health()['connected'])
            self.inbound(session,self.event());self.wait_for(lambda:len(self.sockets[0].acks)==1)
            self.assertEqual(self.sockets[0].acks[0]['code'],200)
            self.wait_for(lambda:len(self.sent)==1)
            self.assertEqual(self.values('grant')[0]['used'],1)
            self.assertTrue(session.close(6));self.assertTrue(self.sockets[0].closed)
            self.assertEqual(session.status['state'],'CLOSED');self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')

    def test_default_cost_stops_before_sdk_factory_or_socket(self):
        def forbidden(*args):self.fail('SDK factory must not run before cost readiness')
        session=self.session(client_factory=forbidden);before=self.state()
        with self.assertRaisesRegex(BridgeError,'SDK_START_FAILED'):session.__enter__()
        self.assertTrue(session.close(6));self.assertFalse(self.connect_started.is_set())
        self.assertEqual(self.state(),before);self.assertEqual(self.sockets,[])
        self.assertEqual(session.runtime.status['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE')

    def test_sdk_disconnect_stops_video_without_second_source_or_reconnect(self):
        with self.synthetic_cost():
            session=self.session();session.__enter__();self.inbound(session,self.event())
            self.wait_for(lambda:len(self.sockets[0].acks)==1)
            session._loop.call_soon_threadsafe(self.sockets[0].inbox.put_nowait,RuntimeError('synthetic connection lost'))
            self.assertTrue(session.wait_closed(6));self.assertTrue(session.close(1))
            self.assertEqual(session.runtime.status['code'],'POE_VIDEO_SDK_DISCONNECTED')
            self.assertEqual(self.values('grant')[0]['used'],1)
            self.assertEqual(len(self.rows('tasks')),1);self.assertFalse(self.health()['connected'])

    def test_sdk_malformed_second_source_fails_without_another_grant(self):
        with self.synthetic_cost():
            session=self.session();session.__enter__();self.inbound(session,self.event())
            self.wait_for(lambda:len(self.sockets[0].acks)==1)
            self.inbound(session,self.event('om_another_source'))
            self.assertTrue(session.wait_closed(6));self.assertTrue(session.close(1))
            self.assertEqual(session.runtime.status['code'],'POE_VIDEO_RUNTIME_EVENT_FAILED')
            self.assertEqual(len(self.rows('tasks')),1);self.assertEqual(self.values('grant')[0]['used'],1)

    def test_sdk_slow_close_keeps_runtime_locks_and_closed_health(self):
        release=threading.Event();self.addCleanup(release.set)
        with self.synthetic_cost():
            session=self.session();session.__enter__();self.sockets[0].close_release=release
            self.assertFalse(session.close(.03));self.assertTrue(self.sockets[0].close_started.wait(3))
            self.assertFalse(session.runtime.wait_closed(.03));self.assertFalse(self.health()['connected'])
            with self.assertRaises(BridgeError):ProcessLock(self.root/'.local/gateway.lock').__enter__()
            release.set();self.assertTrue(session.close(6))

    def test_factory_failure_drains_sdk_loop_before_releasing_gateway(self):
        def failure(*args):raise RuntimeError('synthetic private factory failure')
        with self.synthetic_cost():
            session=self.session(client_factory=failure)
            with self.assertRaisesRegex(BridgeError,'SDK_START_FAILED'):session.__enter__()
            self.assertTrue(session.close(6));self.assertEqual(self.sockets,[])
            self.assertEqual(self.values('intake')[0]['state'],'CANCELLED');self.assertEqual(self.values('grant'),[])

    def test_second_sdk_owner_cannot_replace_running_video_session(self):
        with self.synthetic_cost():
            first=self.session();first.__enter__();second=self.session()
            with self.assertRaisesRegex(BridgeError,'SDK_START_FAILED'):second.__enter__()
            self.assertTrue(second.close(2));self.assertEqual(first.status['state'],'CONNECTED')
            self.assertEqual(len(self.sockets),1);self.assertTrue(first.close(6))
