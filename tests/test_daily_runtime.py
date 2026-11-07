"""Daily service with real pinned SDK tasks and a synthetic socket, no network."""
import asyncio
from contextlib import closing, contextmanager, nullcontext
import io
import json
import os
from pathlib import Path
import socket
import sqlite3
import threading
import time
import unittest
from unittest.mock import patch

from bridge.attachment_sdk_session import AttachmentSdkSession
from bridge.daily_config import DailyConfig
from bridge.daily_runtime import DailyGatewayRuntime
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore,migrate
from bridge.daily_status import request_stop
from bridge.domain import BridgeError
from bridge.feishu import require_sdk
from bridge.feishu_threads import ThreadReceipt
from bridge.lock import ProcessLock
from bridge.store import Store
import test_daily_service as daily_fixture
import test_attachment_sdk_session as sdk_fixture
from test_m1 import event


def tearDownModule():
    sdk_fixture.tearDownModule()


class ClosingSocket(sdk_fixture.SyntheticSocket):
    async def close(self):
        first=not self.closed
        await super().close()
        if first:self.inbox.put_nowait(RuntimeError('synthetic socket closed'))


class DailyRuntimeTests(unittest.TestCase):
    frame=sdk_fixture.SdkSessionFixture.frame
    factory=sdk_fixture.SdkSessionFixture.factory
    inbound=sdk_fixture.SdkSessionFixture.inbound

    def setUp(self):
        self.f=daily_fixture.DailyServiceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.root=Path(self.f.tmp.name)
        self.f.path=self.root/'.local/state.sqlite3';Store(self.f.path);migrate(self.f.path)
        self.store=self.f.store=DailyStore(self.f.path)
        self.f.service=DailyService(self.store,self.f.catalog,app_id='app',tenant_key='tenant')
        self.config=DailyConfig('app','tenant','a'*32)
        self.sent=[];self.send_failure=False;self.send_gate=None;self.send_started=threading.Event()
        self.lark=require_sdk()
        self.sockets=[];self.clients=[];self.factory_hook=None
        self.connect_started=threading.Event();self.connect_release=None;self.connect_failure=False
        async def websocket(*_,**__):
            self.connect_started.set()
            while self.connect_release is not None and not self.connect_release.is_set():await asyncio.sleep(.01)
            if self.connect_failure:raise RuntimeError('synthetic connect error')
            connection=ClosingSocket();self.sockets.append(connection);return connection
        original=socket.socket.connect
        def connect(sock,address):
            if isinstance(address,tuple) and address[0] in ('127.0.0.1','::1'):return original(sock,address)
            raise AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN')
        for guard in (patch('socket.socket.connect',connect),
                      patch('requests.sessions.Session.request',side_effect=AssertionError('OFFLINE_TEST_HTTP_FORBIDDEN')),
                      patch('lark_oapi.ws.client.websockets.connect',side_effect=websocket)):
            guard.start();self.addCleanup(guard.stop)

    def send(self,item):
        self.sent.append(item);self.send_started.set()
        if self.send_gate is not None:self.send_gate.wait(4)
        if self.send_failure:raise OSError('synthetic delivery uncertain')
        thread='omt_'+item['session_id'] if item['purpose']=='start_topic' else item['thread_id']
        mid=item['reply_to'] if item['purpose'].startswith('update_card:') else 'om_'+item['id']
        return ThreadReceipt(mid,item['chat_id'],thread,item['reply_to'] or None,item['reply_to'] or None)

    def runtime(self):
        # No file is queued by this module; a resource request is a test failure.
        source=type('NoResources',(),{'open':lambda *_:self.fail('unexpected resource request')})()
        runtime=DailyGatewayRuntime(self.store,self.f.catalog,self.config,self,resource_source=source)
        self.addCleanup(runtime.close,4)
        return runtime

    def connected(self):
        session=AttachmentSdkSession(self.runtime(),client_factory=self.factory,startup_timeout=4,shutdown_timeout=.5)
        self.addCleanup(session.close,6);session.__enter__();return session

    def until(self,condition,timeout=5):
        deadline=time.monotonic()+timeout
        while time.monotonic()<deadline:
            if condition():return
            time.sleep(.02)
        self.fail('synthetic condition did not finish')

    def health(self):
        with closing(self.store.connect()) as c:
            return json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()[0])

    def test_health_identifies_the_live_launcher_worker_and_current_process(self):
        runtime = self.runtime()
        runtime.launcher_worker_id = 'a'*32
        with AttachmentSdkSession(runtime, client_factory=self.factory, startup_timeout=4, shutdown_timeout=.5):
            value = self.health()
            self.assertEqual(value['launcher_worker_id'], 'a'*32)
            self.assertEqual(value['process_id'], os.getpid())
            self.assertEqual(value['run_id'], runtime.run_id)
            self.assertEqual(value['prebind_capability'], 'daily-prebind-cleanup-v1')
            self.assertEqual(value['close_capability'], 'daily-result-close-v1')
            self.assertFalse(runtime.image_results.enabled)
            self.assertEqual(value['models_capability'], 'daily-models-20261106-v4')
            self.assertTrue(value['connected'])

    def lock_busy(self):
        with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
            with ProcessLock(self.root/'.local/gateway.lock'):pass

    def settled(self,session):
        self.assertTrue(session.close(6));self.assertTrue(session.status['loop_closed'])
        self.assertTrue(session.status['sdk_cleanup_complete'])
        self.assertEqual(session.runtime.status['workers_alive'],0)
        for name in ('gateway','browser-executor'):
            with ProcessLock(self.root/('.local/'+name+'.lock')):pass

    def test_real_event_creates_real_user_card_then_drains_sdk_and_workers(self):
        session=self.connected();self.inbound(session,event('bob question','bob','om_bob'))
        self.until(lambda:len(self.sent)==1 and len(self.sockets[0].acks)==1)
        self.assertEqual(self.sent[0]['chat_id'],'chat-bob')
        self.assertEqual(self.f.row('SELECT user_id FROM daily_sessions')['user_id'],'bob')
        self.assertIsNone(self.f.row('SELECT id FROM tasks'))
        self.assertTrue(self.health()['connected']);self.lock_busy();self.settled(session)
        self.assertEqual(self.health()['state'],'CLOSED')

    def test_slow_browser_start_never_holds_sdk_message_or_card_callback(self):
        runtime=self.runtime(); entered=threading.Event();release=threading.Event()
        self.addCleanup(release.set)
        def slow():
            entered.set();release.wait(5)
        runtime.browser_wake.tick=slow
        session=AttachmentSdkSession(runtime,client_factory=self.factory,startup_timeout=4,shutdown_timeout=.5)
        self.addCleanup(session.close,6);session.__enter__()
        self.assertTrue(entered.wait(2))
        self.inbound(session,event('while browser starts','bob','om_waking'))
        self.until(lambda:len(self.sent)==1 and len(self.sockets[0].acks)==1,timeout=2)
        self.assertFalse(release.is_set())
        self.assertIsNone(self.f.row('SELECT id FROM tasks'))
        release.set();self.settled(session)

    def test_sdk_post_keeps_two_top_level_files_and_text_in_one_confirmable_batch(self):
        calls=[]

        class Source:
            @contextmanager
            def open(self,mid,key,*,resource_type='file'):
                calls.append((mid,key,resource_type))
                with io.BytesIO(b'A' if key=='file_one' else b'B') as stream:
                    yield stream,1

        runtime=self.runtime();runtime.files.source=Source()
        session=AttachmentSdkSession(runtime,client_factory=self.factory,startup_timeout=4,shutdown_timeout=.5)
        self.addCleanup(session.close,6);session.__enter__()
        rows=[[{'tag':'text','text':'read both synthetic files','style':[]}]]
        doc={'title':'','content':rows,'content_v2':rows,'files':[
            {'file_key':'file_one','file_name':'same.dat','is_folder':False},
            {'file_key':'file_two','file_name':'same.dat','is_folder':False}]}
        payload=event('','bob','om_post_files')
        payload['event']['message'].update(message_type='post',content=json.dumps(doc))
        self.inbound(session,payload)
        self.until(lambda:self.f.row("SELECT COUNT(*) n FROM daily_files WHERE state='READY'")['n']==2)
        receipt=json.loads(self.f.row("SELECT receipt FROM inbound WHERE message_id='om_post_files'")['receipt'])
        self.assertEqual(receipt['source_message_type'],'post');self.assertEqual(receipt['resource_count'],2)
        self.assertEqual(calls,[('om_post_files','file_one','file'),('om_post_files','file_two','file')])
        self.assertEqual(self.f.row('SELECT question FROM daily_batches')['question'],'read both synthetic files')
        self.assertEqual(self.f.row('SELECT user_id FROM daily_sessions')['user_id'],'bob')
        self.assertIsNone(self.f.row('SELECT id FROM tasks'))
        self.settled(session)

    def test_sdk_mention_survives_event_decode_as_readable_text_once(self):
        session=self.connected();payload=event('@_user_1 synthetic question','bob','om_mention')
        payload['event']['message']['mentions']=[{'key':'@_user_1','name':'Test Bot',
            'id':{'open_id':'ou_bot'},'tenant_key':'tenant'}]
        self.inbound(session,payload);self.until(lambda:len(self.sockets[0].acks)==1)
        self.assertEqual(self.f.row('SELECT question FROM daily_batches')['question'],
                         '[提及：Test Bot] synthetic question')
        self.inbound(session,payload);self.until(lambda:len(self.sockets[0].acks)==2)
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM daily_batches')['n'],1)
        self.assertEqual(self.f.row('SELECT user_id FROM daily_sessions')['user_id'],'bob')
        self.settled(session)

    def test_idle_stop_command_drains_sdk_and_old_request_does_not_stop_new_run(self):
        session=self.connected();old_run=self.health()['run_id']
        self.assertEqual(request_stop(self.store)['code'],'DAILY_SERVICE_STOP_REQUESTED')
        self.until(lambda:session.wait_closed(0),timeout=8)
        self.assertEqual(self.health()['state'],'CLOSED')
        self.assertTrue(session.status['sdk_cleanup_complete'])
        self.assertEqual(session.runtime.status['workers_alive'],0)
        next_session=self.connected()
        self.assertNotEqual(self.health()['run_id'],old_run)
        self.assertEqual(self.health()['state'],'RUNNING')
        with self.assertRaisesRegex(BridgeError, 'DAILY_SERVICE_RUN_CHANGED'):
            request_stop(self.store, expected_run_id=old_run)
        self.assertTrue(self.health()['connected'])
        self.assertEqual(request_stop(self.store, expected_run_id=self.health()['run_id'])['code'],
                         'DAILY_SERVICE_STOP_REQUESTED')
        self.settled(next_session)

    def test_read_disconnect_keeps_runtime_and_reconnects_without_duplicate_inbound(self):
        session=self.connected();payload=event('saved first','alice','om_one')
        self.inbound(session,payload);self.until(lambda:len(self.sockets[0].acks)==1)
        run_id=self.health()['run_id'];first=self.sockets[0]
        self.connect_release=threading.Event();self.addCleanup(self.connect_release.set)
        session._loop.call_soon_threadsafe(first.inbox.put_nowait,RuntimeError('synthetic disconnect'))
        # SDK state is published before its runtime health callback commits.
        # Wait for both observable checkpoints, not a thread-scheduling race.
        self.until(lambda:session.status['state']=='RECONNECTING' and not self.health()['connected'])
        self.assertEqual(session.runtime.status['state'],'RUNNING');self.assertFalse(self.health()['connected'])
        self.connect_release.set();self.until(lambda:len(self.sockets)==2 and session.status['state']=='CONNECTED')
        self.inbound(session,payload);self.until(lambda:len(self.sockets[-1].acks)==1)
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM inbound')['n'],1)
        self.assertEqual(self.health()['run_id'],run_id);self.settled(session)

    def test_ack_write_failure_really_reconnects_and_redelivery_is_deduplicated(self):
        session=self.connected();self.sockets[0].write_failure=True
        payload=event('saved before failed ACK','alice','om_ack')
        self.inbound(session,payload)
        self.until(lambda:len(self.sockets)==2 and session.status['state']=='CONNECTED')
        self.assertTrue(self.sockets[0].closed)
        self.inbound(session,payload);self.until(lambda:len(self.sockets[-1].acks)==1)
        self.assertEqual(self.f.row('SELECT COUNT(*) n FROM inbound')['n'],1)
        self.assertEqual(self.f.row('SELECT question FROM daily_batches')['question'],'saved before failed ACK')
        self.settled(session)

    def test_uncertain_delivery_is_not_retried_and_service_keeps_receiving(self):
        self.send_failure=True;session=self.connected()
        self.inbound(session,event('hello','alice','om_uncertain'))
        self.until(lambda:self.f.row("SELECT id FROM outbox WHERE state='UNKNOWN'") is not None)
        time.sleep(.35);self.assertEqual(len(self.sent),1)
        self.assertEqual(session.runtime.status['state'],'RUNNING')
        self.assertIsNone(self.f.row('SELECT id FROM tasks'));self.settled(session)

    def test_failure_after_transport_does_not_repeat_send_on_restart(self):
        session=self.connected()
        with patch.object(session.runtime.service,'delivered_receipt',side_effect=OSError('synthetic DB failure')):
            self.inbound(session,event('hello','alice','om_receipt'))
            self.assertTrue(session.wait_closed(6))
        self.assertEqual(len(self.sent),1)
        self.assertEqual(self.f.row('SELECT state FROM outbox')['state'],'SENDING')
        again=self.connected();self.assertEqual(self.f.row('SELECT state FROM outbox')['state'],'UNKNOWN')
        time.sleep(.35);self.assertEqual(len(self.sent),1);self.settled(again)

    def test_close_keeps_gateway_while_a_delivery_is_in_flight(self):
        self.send_gate=threading.Event();session=self.connected()
        try:
            self.inbound(session,event('hello','alice','om_wait'))
            self.assertTrue(self.send_started.wait(4));self.assertFalse(session.close(.05));self.lock_busy()
        finally:self.send_gate.set()
        self.settled(session)

    def test_card_callback_returns_promptly_when_another_event_holds_mutex(self):
        session=self.connected();lock=session.runtime._event_mutex;lock.acquire()
        try:
            start=time.monotonic();reply=session.runtime.on_sdk_card(None)
            self.assertLess(time.monotonic()-start,.5)
            self.assertEqual(reply.toast.type,'error')
        finally:lock.release()
        self.settled(session)

    def test_partial_worker_start_failure_drains_started_threads_before_unlock(self):
        runtime=self.runtime();runtime._bind_sdk(threading.Event())
        original=threading.Thread.start
        def start(thread):
            if thread.name=='daily-heartbeat':raise RuntimeError('synthetic thread start failure')
            return original(thread)
        with patch('threading.Thread.start',start):
            with self.assertRaises(RuntimeError):runtime.__enter__()
        self.assertTrue(runtime.wait_closed(0));self.assertEqual(runtime.status['workers_alive'],0)
        with ProcessLock(self.root/'.local/gateway.lock'):pass

    def test_browser_owner_delays_gateway_release_until_native_drains(self):
        session=self.connected();executor=ProcessLock(self.root/'.local/browser-executor.lock');executor.__enter__()
        try:
            self.assertFalse(session.close(.05));self.lock_busy()
            self.until(lambda:self.health()['state']=='STOPPING')
        finally:executor.__exit__(None,None,None)
        self.settled(session)

    def cleanup_failure_recovers(self,stage):
        session=self.connected();runtime=session.runtime
        self.inbound(session,event('saved before shutdown','alice','om_before_cleanup'))
        self.until(lambda:len(self.sent)==1 and len(self.sockets[0].acks)==1)
        first_card=self.sent[0]
        # send() records entry before the receipt commits. Closing in that
        # interval may correctly enqueue a PATCH with the STOPPING notice.
        # Compare delivery identities below, not the number of HTTP actions.
        release=threading.Event();self.addCleanup(release.set)
        failures=[]
        target=runtime.store if stage=='RECOVERY' else runtime
        name='recover_execution' if stage=='RECOVERY' else '_write_health'
        original=getattr(target,name)
        def fail_until_released():
            selected=(stage!='FINAL_HEALTH' or runtime._state in ('CLOSED','FAILED'))
            if threading.current_thread().name=='daily-close' and selected and not release.is_set():
                failures.append(1)
                raise sqlite3.OperationalError('synthetic-private-secret-and-question')
            return original()
        with patch.object(target,name,side_effect=fail_until_released):
            try:
                self.assertFalse(session.close(.05))
                self.until(lambda:len(failures)>=2)
                self.assertFalse(session.wait_closed(0));self.lock_busy()
                self.assertTrue(runtime._manager.is_alive())
                self.assertEqual(runtime.status['state'],'STOPPING')
                release.set();self.settled(session)
            finally:release.set()
        self.assertEqual(session.status['code'],'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertEqual(self.health()['state'],'FAILED')
        log=(self.root/'.local/daily-startup.log').read_text()
        self.assertNotIn('synthetic-private-secret-and-question',log)
        records=[json.loads(line) for line in log.splitlines()]
        failure=[r for r in records if r['code']=='DAILY_CLEANUP_'+stage+'_FAILED']
        self.assertEqual(len(failure),1)
        self.assertEqual(failure[0]['exception_type'],'OperationalError')
        self.assertTrue(failure[0]['frames'])
        self.assertEqual(set(failure[0]['frames'][-1]),{'file','function','line'})
        # A new session can acquire ownership after confirmed drain; the
        # already delivered card is never sent again during cleanup/restart.
        again=self.connected();self.settled(again)
        self.assertEqual(sum(item['id']==first_card['id'] for item in self.sent),1)
        self.assertEqual(len({item['id'] for item in self.sent}),len(self.sent))
        for item in self.sent[1:]:
            self.assertEqual(item['purpose'],'update_'+first_card['purpose'])
            self.assertEqual(item['reply_to'],'om_'+first_card['id'])

    def test_shutdown_health_failure_retries_without_stranding_sdk(self):
        self.cleanup_failure_recovers('HEALTH')

    def test_shutdown_recovery_failure_retains_ownership_until_recovered(self):
        self.cleanup_failure_recovers('RECOVERY')

    def test_shutdown_final_health_failure_does_not_resend_delivered_card(self):
        self.cleanup_failure_recovers('FINAL_HEALTH')

    def test_failed_diagnostic_log_does_not_prevent_worker_shutdown(self):
        session=self.connected()
        with patch.object(session.runtime,'_deliver',side_effect=OSError('private-worker-error')), \
             patch('bridge.daily_startup.log_code',side_effect=OSError('log unavailable')):
            self.until(lambda:session.wait_closed(0),timeout=8)
            self.settled(session)
        self.assertEqual(session.runtime.status['code'],'DAILY_DELIVERY_FAILED')

    def ready_video_upload(self):
        from bridge.daily_execution import DailyExecution
        from bridge.daily_video_results import DailyVideoResults,migrate_video_results
        from test_daily_video_results import video_record
        migrate_video_results(self.root)
        job,topic,permit=video_record(self.f)
        results=DailyVideoResults(self.store)
        transfer=results.begin(job['id'],job['lease'],'doc-1',17,permit,'message-101','message-102',3)
        results.append(job['id'],job['lease'],'doc-1',17,transfer,0,'YWJj')
        mid=results.finish(job['id'],job['lease'],'doc-1',17,transfer,3)
        DailyExecution(self.store).cleaned(job['id'],tab_id=17,document_id='doc-1')
        self.f.deliver()
        return results,topic,mid

    def test_blocked_input_download_does_not_block_ready_output_upload(self):
        self.ready_video_upload()
        runtime=self.runtime();entered=threading.Event();release=threading.Event();uploaded=threading.Event()
        def download():
            entered.set();release.wait(5);return False
        def upload(source,name):
            self.assertTrue(entered.wait(3));self.assertEqual(source.read(),b'abc')
            uploaded.set();return 'file_independent_output'
        self.upload_video=upload
        with patch.object(runtime.files,'poll_once',download),patch.object(self,'runtime',return_value=runtime):
            session=self.connected()
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(uploaded.wait(3),'output waited for an unrelated input worker')
                self.assertFalse(release.is_set())
            finally:release.set()
            self.settled(session)

    def test_blocked_output_upload_does_not_block_input_worker(self):
        self.ready_video_upload()
        runtime=self.runtime();entered=threading.Event();release=threading.Event();input_progress=threading.Event()
        def upload(source,name):
            self.assertEqual(source.read(),b'abc');entered.set();release.wait(5)
            return 'file_independent_input'
        def download():
            if entered.is_set():input_progress.set()
            return False
        self.upload_video=upload
        with patch.object(runtime.files,'poll_once',download),patch.object(self,'runtime',return_value=runtime):
            session=self.connected()
            try:
                self.assertTrue(entered.wait(3))
                self.assertTrue(input_progress.wait(3),'input waited for an unrelated output worker')
                self.assertFalse(release.is_set())
            finally:release.set()
            self.settled(session)

    @contextmanager
    def unrelated_writer(self,event_mutex=None):
        held,release=threading.Event(),threading.Event();errors=[]
        def write():
            try:
                with self.store.transaction() as c, event_mutex or nullcontext():
                    c.execute("INSERT OR REPLACE INTO runtime_health VALUES('synthetic_writer_probe','{}')")
                    held.set()
                    if not release.wait(5):raise AssertionError('synthetic writer release timed out')
            except BaseException as error:errors.append(error)
        writer=threading.Thread(target=write,name='synthetic-unrelated-sqlite-writer')
        writer.start()
        try:
            self.assertTrue(held.wait(5),'synthetic writer did not acquire SQLite write lock')
            self.assertNotEqual(writer.ident,threading.get_ident())
            yield
        finally:
            release.set();writer.join(5)
            self.assertFalse(writer.is_alive(),'synthetic writer did not finish')
            if errors:raise errors[0]

    @contextmanager
    def upload_lock_probe(self,runtime):
        # Observe this store's actual transactions by calling thread. A fresh
        # zero-timeout write attempt also detects unrelated background writers.
        active=threading.local();original_transaction=self.store.transaction
        @contextmanager
        def transaction(*args,**kwargs):
            with original_transaction(*args,**kwargs) as connection:
                if not hasattr(active,'connections'):active.connections=[]
                active.connections.append(connection)
                try:yield connection
                finally:active.connections.pop()

        class EventMutex:
            def __init__(self,lock):self.lock,self.owner=lock,None
            def acquire(self,*args,**kwargs):
                acquired=self.lock.acquire(*args,**kwargs)
                if acquired:self.owner=threading.get_ident()
                return acquired
            def release(self):
                self.owner=None
                self.lock.release()
            def __enter__(self):self.acquire();return self
            def __exit__(self,*_):self.release()

        mutex=EventMutex(runtime._event_mutex)
        def assert_unlocked():
            self.assertFalse(any(c.in_transaction for c in getattr(active,'connections',())),
                             'UPLOAD_CALLER_DATABASE_TRANSACTION_HELD')
            self.assertNotEqual(mutex.owner,threading.get_ident(),'UPLOAD_CALLER_EVENT_LOCK_HELD')
        with patch.object(self.store,'transaction',transaction), patch.object(runtime,'_event_mutex',mutex):
            yield assert_unlocked

    def test_zero_timeout_upload_probe_misclassifies_an_unrelated_writer_as_upload_failure(self):
        results,_,mid=self.ready_video_upload()
        entered=threading.Event();errors=[];calls=[]
        def upload(source,name):
            calls.append(name)
            with self.unrelated_writer():
                try:
                    # Exact old probe: this attempts a second SQLite writer;
                    # it cannot establish which thread owns the existing one.
                    with self.store.transaction(timeout_ms=0):pass
                except sqlite3.OperationalError as error:
                    errors.append(error)
                    raise
            entered.set()
            return 'file_should_not_be_returned'
        self.upload_video=upload
        results.upload_once(self)
        self.assertEqual(len(errors),1)
        self.assertEqual(errors[0].sqlite_errorcode,sqlite3.SQLITE_BUSY)
        self.assertEqual(str(errors[0]),'database is locked')
        self.assertFalse(entered.is_set())
        row=self.f.row('SELECT state,error_code FROM daily_video_results')
        self.assertEqual(row,{'state':'UNKNOWN','error_code':'DAILY_VIDEO_UPLOAD_UNCERTAIN'})
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'UNKNOWN')
        results.upload_once(self)
        self.assertEqual(len(calls),1)
        print('CONTROLLED_UPLOAD_PROBE:',json.dumps({'exception_type':type(errors[0]).__name__,
              'exception':str(errors[0]),'sqlite_errorcode':errors[0].sqlite_errorcode,
              'entered':entered.is_set(),'upload_calls':len(calls),**row}),flush=True)

    def test_upload_caller_probe_allows_unrelated_sqlite_and_event_lock_owners(self):
        results,_,mid=self.ready_video_upload();runtime=self.runtime();uploads=[]
        with self.upload_lock_probe(runtime) as assert_unlocked:
            def upload(source,name):
                with self.unrelated_writer(runtime._event_mutex):
                    assert_unlocked()
                    uploads.append(source.read(8192))
                return 'file_unrelated_writer'
            self.upload_video=upload
            results.upload_once(self)
        self.assertEqual(uploads,[b'abc'])
        self.assertEqual(self.f.row('SELECT state,file_key FROM daily_video_results'),
                         {'state':'STAGED','file_key':'file_unrelated_writer'})
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'PENDING')

    def reject_upload_with_caller_lock(self,kind):
        results,_,mid=self.ready_video_upload();runtime=self.runtime();errors=[];uploads=[]
        original_open=results._open
        with self.upload_lock_probe(runtime) as assert_unlocked:
            def upload(source,name):
                try:assert_unlocked()
                except AssertionError as error:errors.append(str(error));raise
                uploads.append(source.read(8192))
                return 'file_should_not_be_returned'
            @contextmanager
            def invalid_io_boundary(row):
                # Deliberate negative control: hold a real lock on the actual
                # caller around the external-upload boundary, then release it
                # before production records the unconfirmed upload.
                guard=self.store.transaction() if kind=='database' else runtime._event_mutex
                with original_open(row) as source, guard:yield source
            self.upload_video=upload
            with patch.object(results,'_open',invalid_io_boundary):results.upload_once(self)
        expected='UPLOAD_CALLER_DATABASE_TRANSACTION_HELD' if kind=='database' else 'UPLOAD_CALLER_EVENT_LOCK_HELD'
        self.assertEqual(len(errors),1);self.assertIn(expected,errors[0])
        self.assertEqual(uploads,[])
        self.assertEqual(self.f.row('SELECT state,error_code FROM daily_video_results'),
                         {'state':'UNKNOWN','error_code':'DAILY_VIDEO_UPLOAD_UNCERTAIN'})
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'UNKNOWN')

    def test_upload_caller_probe_rejects_real_database_transaction_held_during_io(self):
        self.reject_upload_with_caller_lock('database')

    def test_upload_caller_probe_rejects_real_event_lock_held_during_io(self):
        self.reject_upload_with_caller_lock('event')

    def test_video_upload_drains_before_unlock_and_restart_sends_saved_key_once(self):
        _,topic,mid=self.ready_video_upload()
        entered,release=threading.Event(),threading.Event();uploads=[]
        runtime=self.runtime()
        with self.upload_lock_probe(runtime) as assert_unlocked:
            def upload(source,name):
                assert_unlocked()
                uploads.append(source.read(8192));entered.set();release.wait(5)
                return 'file_runtime_result'
            self.upload_video=upload
            with patch.object(self,'runtime',return_value=runtime):session=self.connected()
            try:
                self.assertTrue(entered.wait(5))
                with self.assertRaisesRegex(BridgeError,'DAILY_SERVICE_BUSY'):request_stop(self.store)
                self.assertFalse(session.close(.05));self.lock_busy()
            finally:release.set()
            self.settled(session)
            self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'PENDING')
            again=self.connected()
            self.until(lambda:self.f.row('SELECT state FROM daily_video_results')['state']=='CLEANED',8)
            self.assertEqual(uploads,[b'abc'])
            replies=[item for item in self.sent if item['msg_type']=='file']
            self.assertEqual(len(replies),1)
            self.assertEqual((replies[0]['chat_id'],replies[0]['thread_id']),(topic['chat_id'],topic['thread_id']))
            self.assertEqual(json.loads(replies[0]['content']),{'file_key':'file_runtime_result'})
            self.settled(again)
