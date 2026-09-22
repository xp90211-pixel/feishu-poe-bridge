"""Typed video link results with real store/outbox, no network or generation."""
import json
import time
import unittest
from unittest.mock import patch

import test_daily_video_results as fixture
from bridge.daily_execution import DailyExecution
from bridge.daily_store import encoded
from bridge.daily_video_links import validate_link, schedule_link, pending_link, begin_link, complete_link, fail_link
from bridge.domain import BridgeError
from bridge.lock import ProcessLock

URL='https://pfst.cf2.poecdn.net/base/video/synthetic-result'


class VideoLinkTests(unittest.TestCase):
    def setUp(self):
        self.v=fixture.DailyVideoResultsTests();self.v.setUp();self.addCleanup(self.v.doCleanups)
        self.store=self.v.f.store;self.tid=self.v.job['id']
        with self.store.transaction() as c:
            snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.tid,)).fetchone()[0])
            c.execute('UPDATE daily_jobs SET parameters_readback=? WHERE task_id=?',(encoded(snap['parameters']),self.tid))

    def finish_link(self,**change):
        args=dict(task_id=self.tid,lease=self.v.job['lease'],document_id='doc-1',tab_id=17,
                  transfer_id=self.v.transfer,url=URL,checked_at_ms=int(time.time()*1000))
        return self.v.results.finish_link(**(args|change))

    def upload_unknown(self):
        self.v.ready()
        with patch.object(self.v,'upload_video',side_effect=OSError('uncertain upload')):
            self.v.results.upload_once(self.v)
        self.v.f.deliver()
        self.old=self.v.result()
        self.file=self.v.results._path(self.old['local_ref'])

    def start_link(self):
        schedule_link(self.store,self.tid,apply=True)
        with self.store.connect() as c:saved=pending_link(self.store,c)
        self.transfer=saved['transfer_id']
        begin_link(self.store,self.tid,'doc-1',17,self.transfer)

    def test_link_result_same_deterministic_answer_and_no_upload(self):
        self.v.begin();mid=self.finish_link()
        self.assertEqual(self.v.result()['state'],'LINK_STAGED')
        self.assertEqual(self.v.result()['size'],0);self.assertIsNone(self.v.result()['file_key'])
        self.assertEqual(self.v.row('SELECT msg_type,purpose FROM daily_outbox WHERE id=?',(mid,)),{'msg_type':'text','purpose':'video_link'})
        self.assertEqual(json.loads(self.v.row('SELECT result FROM tasks WHERE id=?',(self.tid,))['result'])['kind'],'video_download_link')
        self.v.results.upload_once(self.v);self.assertEqual(self.v.uploads,[])
        with self.assertRaises(BridgeError):self.v.append()
        with self.assertRaises(BridgeError):self.finish_link()
        self.v.f.deliver();DailyExecution(self.store).cleaned(self.tid,tab_id=17,document_id='doc-1')
        self.v.results.cleanup();self.assertEqual(self.v.result()['state'],'CLEANED')
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'SENT')
        self.assertIn('视频原下载链接已回传',self.v.card_text())

    def test_link_cannot_switch_after_bytes_or_send_foreign_source_document_or_stale_proof(self):
        self.v.begin()
        for changed in [{'url':'https://example.com/video'}, {'url':URL+'?auth=secret'},
                        {'url':URL+'#fragment'}, {'checked_at_ms':True}, {'checked_at_ms':0},
                        {'document_id':'other'}, {'transfer_id':'f'*32}]:
            with self.subTest(changed=changed), self.assertRaises(BridgeError):self.finish_link(**changed)
        self.v.append()
        with self.assertRaises(BridgeError):self.finish_link()
        self.assertEqual(self.v.result()['state'],'RECEIVING')

    def test_link_delivery_unknown_pauses_original_topic_without_file_fallback(self):
        self.v.f.deliver();self.v.begin();mid=self.finish_link()
        self.assertIn('正在回传原下载链接',self.v.card_text())
        item=self.store.claim_delivery();self.assertEqual(item['id'],mid)
        self.assertIn('正在回传原下载链接',self.v.card_text())
        self.store.delivery_failed(item,'DELIVERY_INTERRUPTED')
        self.store.recover_delivery();self.v.results.recover();self.v.results.upload_once(self.v)
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'UNKNOWN')
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.v.result()['delivery_paused'],1)
        self.assertEqual(self.v.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.v.uploads,[]);self.assertIsNone(self.store.claim())
        self.assertEqual(self.v.row("SELECT COUNT(*) n FROM daily_outbox WHERE msg_type='file'")['n'],0)
        self.assertIn('视频链接回传未确认',self.v.card_text())

    def test_explicit_review_retains_old_unknown_original_file_and_topic_pause(self):
        self.upload_unknown();self.start_link()
        mid=complete_link(self.store,self.tid,'doc-1',17,self.transfer,URL,int(time.time()*1000))
        self.assertNotEqual(mid,self.old['outbox_id']);self.v.f.deliver()
        self.assertEqual(self.v.result(),self.old);self.assertTrue(self.file.is_file())
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(self.old['outbox_id'],))['state'],'UNKNOWN')
        self.assertEqual(self.v.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'SENT')
        self.assertEqual(self.v.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertIn('视频原下载链接已回传',self.v.card_text())
        self.assertIn('此前文件上传仍待核对',self.v.card_text())
        with self.assertRaises(BridgeError):complete_link(self.store,self.tid,'doc-1',17,self.transfer,URL,int(time.time()*1000))
        with self.assertRaises(BridgeError):schedule_link(self.store,self.tid,apply=True)
        self.v.results.upload_once(self.v);self.v.results.cleanup();self.assertTrue(self.file.is_file())
        self.assertEqual(self.v.uploads,[])

    def test_review_needs_locks_no_prior_send_and_exact_original_frozen_binding(self):
        self.upload_unknown()
        for name in ('gateway.lock','browser-executor.lock'):
            with ProcessLock(self.v.root/'.local'/name),self.assertRaises(BridgeError):schedule_link(self.store,self.tid,apply=True)
        from bridge.daily_video_links import _context
        for sql in ["UPDATE daily_video_results SET file_key='already-uploaded'",
                    "UPDATE daily_outbox SET platform_message_id='already-sent' WHERE msg_type='file'",
                    "UPDATE outbox SET error_code='DELIVERY_INTERRUPTED' WHERE state='UNKNOWN'",
                    "UPDATE daily_sessions SET thread_id='foreign'", "UPDATE daily_jobs SET answer_id='message-999'",
                    "UPDATE daily_executor SET document_id='other'", "UPDATE daily_jobs SET parameters_readback='{}'"]:
            with self.store.connect() as c:
                c.execute('BEGIN');c.execute(sql)
                with self.assertRaises(BridgeError):_context(self.store,c,self.tid)
                c.rollback()

    def test_failed_or_interrupted_link_review_is_terminal_and_does_not_read_file(self):
        self.upload_unknown();self.start_link();self.v.results.recover()
        with self.store.connect() as c:self.assertIsNone(pending_link(self.store,c))
        self.assertEqual(self.v.row("SELECT COUNT(*) n FROM review_audit WHERE object_type='video_link' AND decision='link-failed'")['n'],1)
        with self.assertRaises(BridgeError):begin_link(self.store,self.tid,'doc-1',17,self.transfer)
        with self.assertRaises(BridgeError):complete_link(self.store,self.tid,'doc-1',17,self.transfer,URL,int(time.time()*1000))
        self.assertEqual(self.v.result(),self.old);self.assertTrue(self.file.is_file())

    def test_no_preflight_repreparation_for_a_task_without_the_affected_metadata(self):
        self.upload_unknown();self.start_link();fail_link(self.store,self.tid,'DAILY_PAGE_FILES_INVALID')
        with self.assertRaises(BridgeError):schedule_link(self.store,self.tid,apply=True)
        with self.assertRaises(BridgeError):schedule_link(self.store,self.tid,apply=True,after_input_preflight_failure=True)
        self.assertEqual(self.v.result(),self.old)

    def test_no_repreparation_for_unknown_head_or_delivery(self):
        self.upload_unknown();self.start_link();fail_link(self.store,self.tid,'DAILY_NATIVE_INTERRUPTED')
        with self.assertRaises(BridgeError):schedule_link(self.store,self.tid,apply=True,after_input_preflight_failure=True)


if __name__=='__main__':unittest.main()
