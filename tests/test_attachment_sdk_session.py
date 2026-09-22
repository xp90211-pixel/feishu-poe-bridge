"""Real SDK receive/dispatch/reconnect tasks with a synthetic socket only."""
import asyncio
import gc
import importlib.util
import json
import socket
import threading
import unittest
from unittest.mock import patch

from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.domain import BridgeError
from bridge.feishu import require_sdk
import test_attachment_runtime as runtime_helpers
import test_feishu_sdk as sdk_helpers
from test_m1 import event


def tearDownModule():
    import sys
    sdk=sys.modules.get('lark_oapi.ws.client')
    if sdk is not None and not sdk.loop.is_running() and not sdk.loop.is_closed():
        async def drain():
            tasks=asyncio.all_tasks()-{asyncio.current_task()}
            for task in tasks: task.cancel()
            await asyncio.gather(*tasks,return_exceptions=True)
        sdk.loop.run_until_complete(drain()); sdk.loop.close()
    asyncio.set_event_loop(None)


class SyntheticSocket:
    def __init__(self):
        self.inbox=asyncio.Queue(); self.acks=[]; self.closed=False; self.close_calls=0
        self.close_started=threading.Event(); self.close_release=None
        self.close_failures=0; self.write_failure=False

    async def recv(self):
        item=await self.inbox.get()
        if isinstance(item,Exception): raise item
        return item

    async def send(self, data):
        from lark_oapi.ws.pb.pbbp2_pb2 import Frame
        from lark_oapi.ws.enum import FrameType
        frame=Frame(); frame.ParseFromString(data)
        if frame.method==FrameType.DATA.value:
            if self.write_failure: raise RuntimeError('synthetic private acknowledgement error')
            self.acks.append(json.loads(frame.payload))

    async def close(self):
        self.close_calls+=1; self.close_started.set()
        if self.close_failures:
            self.close_failures-=1; raise RuntimeError('synthetic private close error')
        while self.close_release is not None and not self.close_release.is_set(): await asyncio.sleep(.01)
        self.closed=True


class SdkSessionFixture(runtime_helpers.RuntimeFixture):
    frame=sdk_helpers.SDKIntegrationTests.frame

    def setUp(self):
        super().setUp()
        original=socket.socket.connect
        def connect(sock,address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'): return original(sock,address)
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        for guard in (patch('socket.socket.connect',connect),
                      patch('requests.sessions.Session.request',side_effect=AssertionError('OFFLINE_TEST_HTTP_FORBIDDEN'))):
            guard.start(); self.addCleanup(guard.stop)
        self.lark=require_sdk()
        from lark_oapi.ws import client as sdk
        self.sdk=sdk; self.original_loop=sdk.loop
        from lark_oapi.core.log import logger
        self.sdk_logger=logger; self.original_logging=(logger.disabled,logger.level)
        self.sockets=[]; self.clients=[]; self.connect_started=threading.Event(); self.connect_release=None
        self.connect_failure=False; self.factory_hook=None
        async def websocket(*_,**__):
            self.connect_started.set()
            while self.connect_release is not None and not self.connect_release.is_set(): await asyncio.sleep(.01)
            if self.connect_failure: raise RuntimeError('synthetic private connect error')
            connection=SyntheticSocket(); self.sockets.append(connection); return connection
        guard=patch('lark_oapi.ws.client.websockets.connect',side_effect=websocket)
        guard.start(); self.addCleanup(guard.stop)

    def factory(self,lark,handler):
        client=lark.ws.Client('app','synthetic-secret',event_handler=handler,log_level=lark.LogLevel.ERROR)
        from lark_oapi.ws.const import DEVICE_ID,SERVICE_ID
        client._get_conn_url=lambda: 'wss://synthetic.invalid/socket?'+DEVICE_ID+'=synthetic&'+SERVICE_ID+'=1'
        client._reconnect_nonce=0; client._reconnect_interval=.02; client._reconnect_count=1
        self.clients.append(client)
        if self.factory_hook: self.factory_hook(client)
        return client

    def make_session(self,**kwargs):
        runtime=self.runtime(); options=dict(client_factory=self.factory,startup_timeout=4,shutdown_timeout=.5)
        options.update(kwargs); session=AttachmentSdkSession(runtime,**options)
        self.addCleanup(session.close,6); return session

    def connected(self,**kwargs):
        session=self.make_session(**kwargs); session.__enter__()
        self.gateway=session.runtime._gateway; self.repo=self.gateway.repository
        return session

    def inbound(self,session,payload,connection=None):
        connection=connection or self.sockets[-1]
        session._loop.call_soon_threadsafe(connection.inbox.put_nowait,self.frame(payload).SerializeToString())

    def settled(self,session,code=None):
        self.assertTrue(session.wait_closed(6)); self.assertTrue(session.close(.5))
        status=session.status
        self.assertEqual(status['state'],'FAILED' if code else 'CLOSED')
        if code: self.assertEqual(status['code'],code)
        self.assertTrue(status['loop_closed']); self.assertTrue(status['sdk_cleanup_complete'])
        self.assertEqual(status['owned_tasks'],0)
        self.assertEqual(session.runtime.status['workers_alive'],0)
        if session._thread is not None: self.assertFalse(session._thread.is_alive())
        if session._watcher is not None and session._watcher.ident is not None: self.assertFalse(session._watcher.is_alive())
        self.assertIs(self.sdk.loop,self.original_loop); self.locks_free()
        self.assertEqual((self.sdk_logger.disabled,self.sdk_logger.level),self.original_logging)


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional SDK required')
class AttachmentSdkSessionTests(SdkSessionFixture):
    def test_real_sdk_socket_frame_ack_and_runtime_outbox_complete_under_owned_loop(self):
        session=self.connected(); self.assertEqual(session.status['state'],'CONNECTED')
        self.assertIs(self.sdk.loop,session._loop); self.assertIsNot(self.sdk.loop,self.original_loop)
        self.inbound(session,event('/settings','alice','session-settings'))
        self.until(lambda: len(self.sockets[0].acks)==1 and len(self.transport.items)==1)
        self.assertEqual(self.sockets[0].acks[0]['code'],200)
        self.assertEqual(self.transport.items[0]['chat_id'],'chat-alice'); self.assertEqual(self.used(),1)
        self.assertTrue(session.close()); self.settled(session)
        self.assertTrue(self.sockets[0].closed); self.assertTrue(self.clients[0]._cache._cron.done())

    def test_delayed_first_connection_keeps_runtime_prepared_and_native_authority_unavailable(self):
        self.connect_release=threading.Event(); self.addCleanup(self.connect_release.set)
        session=self.make_session(); errors=[]
        def start():
            try: session.__enter__()
            except Exception as exc: errors.append(type(exc).__name__)
        thread=threading.Thread(target=start); thread.start(); self.assertTrue(self.connect_started.wait(3))
        self.assertEqual(session.runtime.status['state'],'PREPARED')
        self.assertEqual(self.health_value()['gateway'],'starting')
        with self.assertRaisesRegex(BridgeError,'NOT_RUNNING'): session.runtime.accept(self.payload)
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'PREVIEW_GATEWAY_REQUIRED'): self.repo._context(c)
        self.connect_release.set(); thread.join(4); self.assertFalse(thread.is_alive()); self.assertEqual(errors,[])
        self.assertEqual(session.runtime.status['state'],'RUNNING'); self.assertTrue(session.close()); self.settled(session)

    def test_factory_failure_stops_prepared_runtime_and_drains_created_sdk_cache_task(self):
        def fail(_): raise RuntimeError('synthetic private factory failure')
        self.factory_hook=fail; session=self.make_session()
        with self.assertRaisesRegex(BridgeError,'^ATTACHMENT_SDK_START_FAILED$'): session.__enter__()
        self.settled(session,'ATTACHMENT_SDK_START_FAILED')
        self.assertEqual(self.sockets,[]); self.assertTrue(self.clients[0]._cache._cron.done())
        self.assertEqual(self.used(),1); self.assertNotIn('private',str(session.status))

    def test_initial_async_connect_failure_is_fixed_and_cleans_all_runtime_resources(self):
        self.connect_failure=True; session=self.make_session()
        with self.assertRaisesRegex(BridgeError,'^ATTACHMENT_SDK_START_FAILED$'): session.__enter__()
        self.settled(session,'ATTACHMENT_SDK_TASK_FAILED')
        self.assertEqual(self.sockets,[]); self.assertEqual(self.health_value()['gateway'],'stopped')

    def test_acknowledgement_write_failure_swallowed_by_sdk_still_stops_runtime_and_preserves_dedupe(self):
        session=self.connected(); self.sockets[0].write_failure=True
        self.inbound(session,self.payload)
        self.settled(session,'ATTACHMENT_SDK_WRITE_FAILED')
        self.assertEqual(self.used(),2); self.assertEqual(len(self.rows('attachment_upload_jobs')),1)
        self.assertEqual(self.sockets[0].acks,[])
        second=self.connected(); self.inbound(second,self.payload)
        self.until(lambda: len(self.sockets[-1].acks)==1)
        self.assertEqual(self.sockets[-1].acks[0]['code'],200)
        self.assertEqual(self.used(),2); self.assertEqual(len(self.rows('attachment_upload_jobs')),1)
        self.assertTrue(second.close()); self.settled(second)

    def test_read_disconnect_reconnects_with_same_runtime_and_retains_original_grant(self):
        session=self.connected(); original_run=self.health_value()['run_id']; first=self.sockets[0]
        self.connect_release=threading.Event(); self.addCleanup(self.connect_release.set)
        session._loop.call_soon_threadsafe(first.inbox.put_nowait,RuntimeError('synthetic disconnection'))
        self.until(lambda: session.status['state']=='RECONNECTING')
        self.assertTrue(first.closed); self.assertEqual(session.runtime.status['state'],'RUNNING')
        self.connect_release.set(); self.until(lambda: len(self.sockets)==2 and session.status['state']=='CONNECTED')
        self.inbound(session,event('/settings','alice','after-reconnect'))
        self.until(lambda: len(self.sockets[-1].acks)==1)
        self.assertEqual(self.health_value()['run_id'],original_run); self.assertEqual(self.used(),1)
        self.assertTrue(session.close()); self.settled(session)

    def test_runtime_worker_failure_stops_sdk_receive_ping_and_cache_tasks(self):
        session=self.connected()
        with patch.object(session.runtime._gateway,'poll_once',side_effect=RuntimeError('synthetic worker failure')):
            self.settled(session,'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertEqual(session.runtime.status['code'],'ATTACHMENT_RUNTIME_REPLY_FAILED')
        self.assertTrue(self.clients[0]._cache._cron.done()); self.assertTrue(self.sockets[0].closed)

    def test_unhandled_sdk_background_task_failure_is_retrieved_and_stops_session(self):
        async def fail():
            await asyncio.sleep(.08); raise RuntimeError('synthetic private background detail')
        self.factory_hook=lambda _:asyncio.get_event_loop().create_task(fail())
        session=self.connected(); self.settled(session,'ATTACHMENT_SDK_TASK_FAILED')
        self.assertNotIn('private',str(session.status))

    def test_socket_close_failure_retains_reference_and_retries_until_closed(self):
        session=self.connected(); connection=self.sockets[0]; connection.close_failures=1
        self.assertTrue(session.close(5)); self.settled(session,'ATTACHMENT_SDK_CLEANUP_FAILED')
        self.assertEqual(connection.close_calls,2); self.assertTrue(connection.closed)

    def test_blocked_socket_close_keeps_sdk_loop_and_both_runtime_locks_until_it_returns(self):
        session=self.connected(); connection=self.sockets[0]; connection.close_release=threading.Event()
        reserve_started,reserve_release,reserved=[threading.Event() for _ in range(3)]
        self.addCleanup(connection.close_release.set); self.addCleanup(reserve_release.set)
        acquire=session.runtime._executor
        def delayed_reservation(**kwargs):
            reserve_started.set()
            if not reserve_release.wait(5): raise RuntimeError('synthetic reservation barrier timed out')
            executor=acquire(**kwargs); reserved.set(); return executor
        with patch.object(session.runtime,'_executor',delayed_reservation):
            self.assertFalse(session.close(.05)); self.assertTrue(connection.close_started.wait(3))
            self.assertTrue(reserve_started.wait(3)); self.assertFalse(reserved.is_set())
            # Socket close and executor reservation run on different threads.
            # The close-start event alone does not prove reservation completed.
            # Deliberately delay it, then wait for its own acquisition barrier.
            self.assertEqual(self.health_value()['gateway'],'stopping'); self.lock_busy()
            reserve_release.set(); self.assertTrue(reserved.wait(3))
            self.lock_busy(); self.lock_busy('browser-executor')
            self.assertFalse(session.runtime.wait_closed(0)); self.assertFalse(session.status['loop_closed'])
            with self.assertRaisesRegex(BridgeError,'SHUTDOWN_PENDING'): session.__exit__()
            connection.close_release.set(); self.settled(session)

    def test_cancelled_receive_disconnect_cannot_discard_a_still_open_connection(self):
        session=self.connected(); connection=self.sockets[0]; connection.close_release=threading.Event()
        self.addCleanup(connection.close_release.set)
        session._loop.call_soon_threadsafe(connection.inbox.put_nowait,RuntimeError('synthetic receive failure'))
        self.assertTrue(connection.close_started.wait(3))
        try:
            self.assertFalse(session.close(.15))
            self.lock_busy(); self.assertFalse(connection.closed)
        finally: connection.close_release.set()
        self.settled(session); self.assertTrue(connection.closed)

    def test_slow_cancellation_cleanup_does_not_release_runtime_locks_or_close_loop_early(self):
        started,cancelled,release=threading.Event(),threading.Event(),threading.Event(); self.addCleanup(release.set)
        async def slow():
            try:
                started.set(); await asyncio.Future()
            except asyncio.CancelledError:
                cancelled.set()
                while not release.is_set(): await asyncio.sleep(.01)
        self.factory_hook=lambda _:asyncio.get_event_loop().create_task(slow())
        session=self.connected(); self.assertTrue(started.wait(3))
        gc.collect()  # Pending cleanup tasks must have a session-owned reference.
        self.assertFalse(session.close(.05)); self.assertTrue(cancelled.wait(3))
        self.lock_busy(); self.assertFalse(session.status['sdk_cleanup_complete'])
        release.set(); self.settled(session)

    def test_blocked_factory_start_timeout_keeps_gateway_until_factory_returns(self):
        entered,release=threading.Event(),threading.Event(); self.addCleanup(release.set)
        def block(_): entered.set(); release.wait(5)
        self.factory_hook=block; session=self.make_session(startup_timeout=.3,shutdown_timeout=.05)
        with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
        self.assertTrue(entered.is_set()); self.assertFalse(session.wait_closed(0)); self.lock_busy()
        release.set(); self.settled(session,'ATTACHMENT_SDK_START_FAILED')
        self.assertEqual(self.sockets,[])

    def test_second_sdk_session_cannot_replace_first_loop_or_health(self):
        first=self.connected(); before=self.health_value(); second=self.make_session()
        with self.assertRaisesRegex(BridgeError,'START_FAILED'): second.__enter__()
        self.assertTrue(second.wait_closed(0)); self.assertIs(self.sdk.loop,first._loop)
        self.assertEqual(self.health_value()['run_id'],before['run_id']); self.assertEqual(first.status['state'],'CONNECTED')
        self.assertTrue(first.close()); self.settled(first)

    def test_preexisting_running_sdk_loop_is_refused_and_left_running(self):
        previous=self.original_loop; active=asyncio.new_event_loop(); started=threading.Event()
        thread=threading.Thread(target=active.run_forever); active.call_soon(started.set); thread.start()
        self.assertTrue(started.wait(3)); self.sdk.loop=active; self.original_loop=active
        try:
            session=self.make_session()
            with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
            self.settled(session,'ATTACHMENT_SDK_START_FAILED')
            self.assertTrue(active.is_running()); self.assertEqual(self.sockets,[])
        finally:
            active.call_soon_threadsafe(active.stop); thread.join(3); active.close()
            self.sdk.loop=previous; self.original_loop=previous

    def test_wrong_handler_factory_client_is_refused_and_cleaned(self):
        self.factory_hook=lambda client:setattr(client,'_event_handler',object())
        session=self.make_session()
        with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
        self.settled(session,'ATTACHMENT_SDK_START_FAILED'); self.assertEqual(self.sockets,[])

    def test_optional_sdk_failure_leaves_stopped_health_and_restores_global_loop(self):
        session=self.make_session()
        with patch('bridge.attachment_sdk_session.require_sdk',side_effect=BridgeError('FEISHU_SDK_MISSING')):
            with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
        self.settled(session,'ATTACHMENT_SDK_START_FAILED')
        self.assertEqual(self.health_value()['gateway'],'stopped')

    def test_cleanup_of_existing_sdk_objects_does_not_require_reloading_optional_package(self):
        session=self.connected()
        with patch('bridge.attachment_sdk_session.require_sdk',side_effect=BridgeError('FEISHU_SDK_MISSING')):
            self.assertTrue(session.close(5)); self.settled(session)

    def test_session_thread_start_failure_releases_process_singleton_without_starting_runtime(self):
        session=self.make_session(); original=threading.Thread.start
        def start(thread):
            if thread.name=='attachment-sdk-session': raise RuntimeError('synthetic thread failure')
            return original(thread)
        with patch.object(threading.Thread,'start',start):
            with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
        self.assertTrue(session.wait_closed(0)); self.locks_free()
        second=self.connected(); self.assertTrue(second.close()); self.settled(second)

    def test_watch_thread_start_failure_cancels_partially_started_session(self):
        session=self.make_session(); original=threading.Thread.start
        def start(thread):
            if thread.name=='attachment-sdk-watch': raise RuntimeError('synthetic watcher failure')
            return original(thread)
        with patch.object(threading.Thread,'start',start):
            with self.assertRaisesRegex(BridgeError,'START_FAILED'): session.__enter__()
        self.settled(session,'ATTACHMENT_SDK_START_FAILED')

    def test_unused_close_and_invalid_timing_do_not_touch_live_state(self):
        before=self.health_value(); runtime=self.runtime()
        for value in (True,0,float('nan'),float('inf'),31):
            with self.assertRaisesRegex(BridgeError,'TIMING_INVALID'):
                AttachmentSdkSession(runtime,client_factory=self.factory,startup_timeout=value)
        session=AttachmentSdkSession(runtime,client_factory=self.factory)
        self.assertTrue(session.close()); self.assertEqual(session.status['state'],'CLOSED')
        self.assertEqual(self.health_value(),before); self.locks_free()
        with self.assertRaisesRegex(BridgeError,'ALREADY_STARTED'): session.__enter__()


if __name__=='__main__': unittest.main()

