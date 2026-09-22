"""One synthetic SDK/Runtime/SQLite/real Windows Native+Node composition."""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch

from bridge.native_protocol import write_message
from bridge.attachment_gateway import AttachmentPreviewGateway
from attachment_reply_gate import ReplyPollGate
import test_attachment_schema7 as native_helpers
import test_attachment_sdk_session as sdk_helpers
from test_attachment_native_preview import bound, hello, message
from test_m1 import event

ROOT=Path(__file__).resolve().parents[1]
NOTICE='附件任务已暂停并进入核对；不会自动重试，次数不恢复。'
tearDownModule=sdk_helpers.tearDownModule


@unittest.skipUnless(os.name=='nt' and shutil.which('node') and importlib.util.find_spec('lark_oapi'),
                     'Windows, Node and optional SDK required')
class AttachmentCompositionTests(sdk_helpers.SdkSessionFixture):
    child=native_helpers.Schema7ProcessTests.child
    read=native_helpers.Schema7ProcessTests.read

    def submit_sdk(self, session):
        previous=len(self.sockets[-1].acks); self.inbound(session,self.payload)
        self.until(lambda: len(self.sockets[-1].acks)>previous)
        self.assertEqual(self.sockets[-1].acks[-1]['code'],200)
        self.bind_job(self.rows('attachment_upload_jobs')[0]['task_id'])
        self.until(lambda: all(row['state']=='SENT' for row in self.rows('outbox')))
        self.assert_preserved('QUEUED')

    def native_start(self):
        proc=self.child(); write_message(proc.stdin,hello()); connection=bound(self.read(proc))
        write_message(proc.stdin,message('start',2,**connection,**self.job))
        reply=self.read(proc); self.assertTrue(reply['ok']); offer=reply['offer']
        write_message(proc.stdin,message('frame',3,**connection,task_id=self.task_id,
            transfer_id=offer['transfer_id'],context_id=offer['context_id'],tab_id=12,
            document_id='synthetic-document',frame_seq=0))
        self.assertEqual(self.read(proc)['frame']['kind'],'begin')
        return proc

    def notice_rows(self):
        return [row for row in self.rows('outbox') if row['content']==NOTICE]

    def single_review(self, state=None):
        self.assert_preserved('NEEDS_REVIEW')
        notices=self.notice_rows(); self.assertEqual(len(notices),1)
        self.assert_review_notice(state or notices[0]['state'])
        audits=[row for row in self.rows('review_audit') if row['object_id']==self.task_id
                and row['object_type'] in ('attachment_lifecycle','attachment_transfer')]
        self.assertEqual(len(audits),1)

    def test_sdk_to_node_native_full_batch_preserves_bytes_and_delivers_one_eof_notice(self):
        session=self.connected(); self.submit_sdk(session)
        proc=subprocess.run([shutil.which('node'),str(ROOT/'tests/attachment_client_pipe.mjs'),
            sys.executable,str(self.root),json.dumps(self.job),'schema7'],cwd=ROOT,capture_output=True,timeout=15)
        self.assertEqual(proc.returncode,0,'Synthetic composed Node/Native transfer failed')
        self.assertEqual(proc.stderr,b''); result=json.loads(proc.stdout)
        expected=[{'name':name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in self.contents]
        self.assertEqual(result,{'state':'READY','poe_send_enabled':False,'files':expected,'requests':9,
            'disconnects':1,'host_exit_code':0,'listeners':0})
        self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='SENT')
        self.single_review('SENT'); self.assertEqual(len(self.transport.items),2)
        self.assertEqual(session.status['state'],'CONNECTED')
        self.assertTrue(session.close()); self.settled(session)

    def test_sdk_shutdown_stops_active_native_and_next_session_delivers_one_pending_notice(self):
        gate=ReplyPollGate()
        with patch.object(AttachmentPreviewGateway,'poll_once',gate.wrap(AttachmentPreviewGateway.poll_once)):
            session=self.connected(); self.submit_sdk(session)
            gate.pause(); native=self.native_start()
            self.assertTrue(session.close(6)); self.settled(session)
            native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
            self.assertEqual(self.read(native)['code'],'NATIVE_PREVIEW_IO_STOPPED'); self.single_review('PENDING')
        second=self.connected(); self.until(lambda: self.notice_rows()[0]['state']=='SENT')
        self.inbound(second,self.payload); self.until(lambda: len(self.sockets[-1].acks)==1)
        self.assertTrue(second.close()); self.settled(second); self.single_review('SENT')
        self.assertEqual(len([item for item in self.transport.items if item['content']==NOTICE]),1)

    def test_in_flight_poll_can_deliver_native_notice_while_close_drains_workers(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start()
        entered,release=threading.Event(),threading.Event(); self.addCleanup(release.set)
        original=session.runtime._gateway.poll_once; closed=[]
        def held_poll():
            entered.set()
            if not release.wait(8): raise AssertionError('SYNTHETIC_POLL_RELEASE_TIMEOUT')
            return original()
        with patch.object(session.runtime._gateway,'poll_once',side_effect=held_poll):
            self.assertTrue(entered.wait(3))
            thread=threading.Thread(target=lambda: closed.append(session.close(8))); thread.start()
            try:
                self.until(lambda: self.notice_rows()); self.single_review('PENDING')
                self.assertFalse(closed)
            finally:
                release.set(); thread.join(10)
            self.assertFalse(thread.is_alive()); self.assertEqual(closed,[True])
        self.settled(session)
        native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
        self.assertEqual(self.read(native)['code'],'NATIVE_PREVIEW_IO_STOPPED'); self.single_review('SENT')
        second=self.connected(); self.inbound(second,self.payload)
        self.until(lambda: len(self.sockets[-1].acks)==1)
        self.assertTrue(second.close()); self.settled(second); self.single_review('SENT')
        self.assertEqual(len([item for item in self.transport.items if item['content']==NOTICE]),1)

    def test_sdk_ack_failure_during_native_transfer_holds_once_and_keeps_status_receipt(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start()
        self.sockets[0].write_failure=True
        status=event('/files task '+self.task_id,'alice','composed-status')
        self.inbound(session,status); self.settled(session,'ATTACHMENT_SDK_WRITE_FAILED')
        native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
        self.single_review(); before=next(row['receipt'] for row in self.rows('inbound') if row['message_id']=='composed-status')
        second=self.connected(); self.inbound(second,status)
        self.until(lambda: len(self.sockets[-1].acks)==1 and self.notice_rows()[0]['state']=='SENT')
        after=next(row['receipt'] for row in self.rows('inbound') if row['message_id']=='composed-status')
        self.assertEqual(after,before); self.single_review('SENT')
        self.assertTrue(second.close()); self.settled(second)

    def test_killed_native_is_recovered_by_new_native_while_same_sdk_session_stays_connected(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start()
        native.kill(); native.wait(timeout=6); self.assert_preserved('RUNNING')
        replacement=self.child(); write_message(replacement.stdin,hello()); self.assertTrue(self.read(replacement)['ok'])
        replacement.stdin.close(); replacement.wait(timeout=6)
        self.assertEqual(replacement.returncode,0); self.assertEqual(replacement.stderr.read(),b'')
        self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='SENT')
        self.single_review('SENT'); self.assertEqual(session.status['state'],'CONNECTED')
        self.assertTrue(session.close()); self.settled(session); self.single_review('SENT')

    def test_sdk_close_and_native_eof_race_share_one_persisted_review_transition(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start(); barrier=threading.Barrier(2)
        result=[]
        def close(): barrier.wait(); result.append(session.close(6))
        thread=threading.Thread(target=close); thread.start(); barrier.wait(); native.stdin.close()
        thread.join(8); self.assertFalse(thread.is_alive()); self.assertEqual(result,[True]); self.settled(session)
        native.wait(timeout=6); self.assertIn(native.returncode,(0,2)); self.assertEqual(native.stderr.read(),b'')
        self.single_review(); self.assertIn(self.notice_rows()[0]['state'],('PENDING','SENT'))

    def test_upload_revocation_stops_native_and_notifies_without_stopping_healthy_sdk(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start()
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
        self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='SENT')
        self.single_review('SENT'); self.assertEqual(session.status['state'],'CONNECTED')
        self.assertTrue(session.close()); self.settled(session)

    def test_missing_current_policy_stops_native_and_uses_persisted_original_notice_route(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start(); policy=self.path.read_bytes()
        self.path.unlink()
        try:
            native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
            self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='SENT')
            self.assertEqual(self.notice_rows()[0]['chat_id'],'chat-alice')
            self.assertEqual(session.status['state'],'CONNECTED')
        finally: self.path.write_bytes(policy)
        self.single_review('SENT'); self.assertTrue(session.close()); self.settled(session)

    def test_unknown_pause_delivery_stays_unknown_after_sdk_restart_and_duplicate_submit(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start(); self.transport.fail=True
        with self.assertLogs('bridge',level='ERROR'):
            native.stdin.close(); native.wait(timeout=6)
            self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='DELIVERY_UNKNOWN')
        self.assertEqual(native.returncode,0); self.assertEqual(native.stderr.read(),b''); self.single_review('DELIVERY_UNKNOWN')
        self.transport.fail=False; self.assertTrue(session.close()); self.settled(session)
        second=self.connected(); self.inbound(second,self.payload); self.until(lambda: len(self.sockets[-1].acks)==1)
        self.assertTrue(second.close()); self.settled(second); self.single_review('DELIVERY_UNKNOWN')
        self.assertEqual(len([item for item in self.transport.items if item['content']==NOTICE]),1)

    def test_late_runtime_retirement_failure_is_not_reported_as_successful_sdk_close(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start()
        native.kill(); native.wait(timeout=6); self.assert_preserved('RUNNING')
        original=self.store.emit
        def emit(c,key,scope,chat_id,content):
            if content==NOTICE: raise RuntimeError('synthetic retirement persistence failure')
            return original(c,key,scope,chat_id,content)
        with patch.object(self.store,'emit',side_effect=emit):
            self.assertTrue(session.close(6))
            self.settled(session,'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertFalse(session.runtime.status['review_saved']); self.assert_preserved('RUNNING')
        self.assertEqual(self.notice_rows(),[])
        second=self.connected(); self.until(lambda: self.notice_rows() and self.notice_rows()[0]['state']=='SENT')
        self.single_review('SENT'); self.assertTrue(second.close()); self.settled(second)

    def test_unwritable_shutdown_health_waits_for_native_staleness_and_reports_failure(self):
        session=self.connected(); self.submit_sdk(session); native=self.native_start(); write=self.store.set_health
        with patch.object(self.store,'set_health',side_effect=RuntimeError('synthetic unavailable health write')):
            self.assertFalse(session.close(.1)); self.lock_busy()
            stale=self.health_value(); stale['heartbeat']=time.time()-20
            write(stale)  # Synthetic clock evidence; no live database change.
            self.settled(session,'ATTACHMENT_SDK_RUNTIME_FAILED')
            self.assertFalse(session.runtime.status['health_saved'])
        native.wait(timeout=6); self.assertEqual(native.returncode,2); self.assertEqual(native.stderr.read(),b'')
        self.single_review('PENDING')
        second=self.connected(); self.until(lambda: self.notice_rows()[0]['state']=='SENT')
        self.single_review('SENT')
        # A short close returning False means pending, not failed. Hold the
        # synthetic socket so this path always exercises that distinction,
        # then retain the existing terminal thread/loop/lock assertions.
        connection=self.sockets[-1]; connection.close_release=threading.Event()
        self.addCleanup(connection.close_release.set)
        try:
            self.assertFalse(second.close(0))
            self.assertTrue(connection.close_started.wait(3))
            self.assertFalse(second.wait_closed(0)); self.lock_busy()
        finally: connection.close_release.set()
        self.settled(second); self.single_review('SENT')


if __name__=='__main__': unittest.main()
