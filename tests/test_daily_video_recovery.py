"""Real storage/locks, synthetic completed video: never browse or generate."""
import json
import time
import unittest

import test_daily_video_results as results_fixture
from bridge.daily_execution import DailyExecution
from bridge.daily_status import request_stop
from bridge.daily_store import encoded
from bridge.daily_video_recovery import schedule_read, begin_read, fail_read
from bridge.domain import BridgeError
from bridge.lock import ProcessLock


class VideoRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.v=results_fixture.DailyVideoResultsTests();self.v.setUp();self.addCleanup(self.v.doCleanups)
        v=self.v;self.store=v.f.store;self.tid=v.job['id']
        # The fixture promotes a synthetic text checkpoint to video; correct
        # its readback to the same frozen video parameters for this case.
        with self.store.transaction() as c:
            snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.tid,)).fetchone()[0])
            c.execute('UPDATE daily_jobs SET parameters_readback=? WHERE task_id=?',(encoded(snap['parameters']),self.tid))
        v.begin();v.append(b'old fragment')
        DailyExecution(self.store).fail(self.tid,v.job['lease'],'DAILY_PAGE_USER_INTERVENTION')
        v.f.deliver();v.results.cleanup()
        self.old=v.result()

    def start(self):
        result=schedule_read(self.store,self.tid,apply=True)
        self.assertTrue(result['applied']);self.assertFalse(result['poe_submission'])
        job,transfer=begin_read(self.v.results,self.tid,'doc-1',17)
        self.v.transfer=transfer
        return job,transfer

    def test_one_original_result_read_keeps_failure_audit_and_unique_reply(self):
        self.assertEqual(schedule_read(self.store,self.tid)['code'],'DAILY_VIDEO_RECOVERY_ELIGIBLE')
        job,transfer=self.start()
        self.assertNotEqual(transfer,self.old['transfer_id'])
        self.assertEqual(self.v.row('SELECT state FROM tasks WHERE id=?',(self.tid,))['state'],'NEEDS_REVIEW')
        self.assertEqual(self.v.result()['state'],'RECOVERY_RECEIVING')
        with self.assertRaises(BridgeError):begin_read(self.v.results,self.tid,'doc-1',17)
        with self.assertRaises(BridgeError):DailyExecution(self.store).intent(self.tid,job['lease'],'doc-1',17)
        self.v.results.cleanup() # Must not delete the new live transfer.
        size=self.v.append(b'whole original video')
        self.assertEqual(size,20)
        mid=self.v.finish(size)
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'WAITING_FILE')
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        audit=self.v.row("SELECT previous_state FROM review_audit WHERE decision='read-generated-video-once'")
        saved=json.loads(audit['previous_state'])
        self.assertEqual(saved['result'],self.old)
        self.assertEqual(saved['binding']['job']['job_error'],'DAILY_PAGE_USER_INTERVENTION')
        self.v.results.upload_once(self.v)
        self.v.f.deliver()
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'SENT')
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        DailyExecution(self.store).cleaned(self.tid,tab_id=17,document_id='doc-1')
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        with self.assertRaises(BridgeError):schedule_read(self.store,self.tid,apply=True)
        with self.assertRaises(BridgeError):self.v.finish(size)
        self.assertEqual(self.v.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],1)
        self.assertEqual(len(self.v.uploads),1)

    def test_schedule_needs_process_locks_and_original_cleaned_fragment(self):
        for name in ('gateway.lock','browser-executor.lock'):
            with ProcessLock(self.v.root/'.local'/name), self.assertRaises(BridgeError):
                schedule_read(self.store,self.tid,apply=True)
        with self.store.transaction() as c:
            c.execute("UPDATE daily_video_results SET file_key='unconfirmed-upload'")
        with self.assertRaises(BridgeError):schedule_read(self.store,self.tid,apply=True)
        self.assertEqual(self.v.row('SELECT COUNT(*) n FROM review_audit')['n'],0)

    def test_read_is_bound_to_original_document_and_frozen_parameters(self):
        schedule_read(self.store,self.tid,apply=True)
        with self.assertRaises(BridgeError):begin_read(self.v.results,self.tid,'other-document',17)
        self.assertEqual(self.v.result()['state'],'RECOVERY_SCHEDULED')
        _,self.v.transfer=begin_read(self.v.results,self.tid,'doc-1',17)
        with self.assertRaises(BridgeError):self.v.append(document_id='other-document')
        with self.assertRaises(BridgeError):self.v.append(transfer_id=self.old['transfer_id'])
        with self.assertRaises(BridgeError):self.v.append(offset=1)
        with self.store.transaction() as c:
            c.execute('UPDATE daily_jobs SET parameters_readback=?',(encoded({'task':'Auto','resolution':'4K','aspect_ratio':'16:9'}),))
        with self.assertRaises(BridgeError):self.v.append()

    def test_restart_or_disconnect_never_restarts_recovery(self):
        self.start();self.v.append()
        self.v.results.recover()
        self.assertEqual(self.v.result()['state'],'RECOVERY_FAILED')
        self.v.results.cleanup()
        self.assertIsNotNone(self.v.result()['local_ref'])
        with self.assertRaises(BridgeError):self.v.append(offset=self.v.result()['size'])
        with self.assertRaises(BridgeError):schedule_read(self.store,self.tid,apply=True)
        fail_read(self.store,self.tid,'DAILY_NATIVE_INTERRUPTED')
        self.assertEqual(self.v.row("SELECT COUNT(*) n FROM review_audit WHERE decision='read-failed'")['n'],1)

    def test_wrong_topic_input_or_incomplete_generation_cannot_schedule(self):
        cases=[("UPDATE daily_jobs SET answer_id=NULL",()),
               ("UPDATE daily_sessions SET thread_id='foreign-thread'",()),
               ("UPDATE daily_batches SET state='DONE'",()),
               ("UPDATE daily_executor SET document_id='foreign-document'",())]
        for sql,args in cases:
            with self.store.connect() as c:
                c.execute('BEGIN');c.execute(sql,args)
                from bridge.daily_video_recovery import context
                with self.assertRaises(BridgeError):context(self.store,c,self.tid)
                c.rollback()

    def test_maintenance_stop_preserves_only_exact_generated_review_binding(self):
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",(encoded({
                'mode':'daily','state':'RUNNING','run_id':'a'*32,'heartbeat':time.time()}),))
        with self.assertRaisesRegex(BridgeError,'DAILY_SERVICE_BUSY'):request_stop(self.store)
        with self.assertRaises(BridgeError):request_stop(self.store,review_task_id='b'*32)
        result=request_stop(self.store,review_task_id=self.tid)
        self.assertEqual(result['code'],'DAILY_SERVICE_STOP_REQUESTED')
        self.assertEqual(self.v.row('SELECT clean FROM daily_executor')['clean'],0)
        self.assertEqual(self.v.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')
        self.assertEqual(self.v.result(),self.old)

    def test_old_sent_file_and_new_status_card_do_not_interrupt_original_read(self):
        with self.store.transaction() as c:
            topic=self.store.topic(c,self.v.topic['id'],self.v.topic['scope'])
            old=self.store.emit_daily(c,'previous-video-file',topic,{'file_key':'already-sent'},msg_type='file',purpose='answer')
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?",(old,))
        self.start();size=self.v.append(b'original')
        with self.store.transaction() as c:
            topic=self.store.topic(c,self.v.topic['id'],self.v.topic['scope'])
            card=self.store.emit_daily(c,'status-during-video-recovery',topic,{},msg_type='interactive',purpose='card')
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(card,))['state'],'PENDING')
        size=self.v.append(b' video',offset=size);mid=self.v.finish(size)
        self.assertNotEqual(mid,old)
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(old,))['state'],'SENT')


if __name__=='__main__':unittest.main()
