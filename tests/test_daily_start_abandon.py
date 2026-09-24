"""Explicit topic-start abandonment; no external messages or browser."""
import json
import unittest

import test_daily_post as posts
import test_daily_service as fixture
from bridge.domain import BridgeError
from bridge.feishu_threads import ThreadReceipt


class StartAbandonTests(unittest.TestCase):
    def setUp(self):
        self.f=fixture.DailyServiceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)

    def start_pending(self):
        sid=self.f.message('preserve original')['session_id'];self.f.deliver()
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid))['toast']['type'],'success')
        return sid

    def stop(self,sid):
        callback=self.f.callback(sid,'abandon_start')
        result=self.f.service.accept_card(callback)
        self.assertEqual(result['toast']['type'],'success',result)
        return callback,result

    def test_pending_start_is_cancelled_before_transport_and_new_draft_is_independent(self):
        sid=self.start_pending();callback,result=self.stop(sid)
        self.assertEqual(self.f.row('SELECT state FROM daily_sessions')['state'],'START_CANCELLED')
        self.assertEqual(self.f.row('SELECT state FROM outbox o JOIN daily_outbox d USING(id) WHERE purpose=?',('start_topic',))['state'],'CANCELLED')
        self.assertIsNone(self.f.row('SELECT * FROM daily_pending_drafts'))
        self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'error')
        self.assertIn('已保留的原问题',json.dumps(result,ensure_ascii=False))
        new=self.f.message('independent new question')['session_id']
        self.assertNotEqual(new,sid);self.f.deliver()
        self.assertIsNone(self.f.row('SELECT * FROM tasks'))
        self.assertEqual(self.f.row('SELECT question FROM daily_batches WHERE session_id=?',(sid,))['question'],'preserve original')

    def test_unknown_start_is_kept_unknown_and_cannot_be_replayed_by_late_receipt(self):
        sid=self.start_pending();item=self.f.store.claim_delivery()
        self.f.store.delivery_failed(item,'FEISHU_DELIVERY_UNCERTAIN')
        before=self.f.row('SELECT * FROM outbox WHERE id=?',(item['id'],))
        self.stop(sid)
        self.assertEqual(before,self.f.row('SELECT * FROM outbox WHERE id=?',(item['id'],)))
        with self.assertRaisesRegex(BridgeError,'DELIVERY_STATE_INVALID'):
            self.f.service.delivered_receipt(item,ThreadReceipt('om_late','chat-alice','omt_late',item['reply_to'],item['reply_to']))
        self.assertIsNone(self.f.row('SELECT * FROM tasks'))
        self.assertEqual(self.f.row("SELECT count(*) n FROM review_audit WHERE object_type='topic_start'")['n'],1)

    def test_inflight_late_receipt_records_real_thread_without_activating_or_stealing_new_draft(self):
        sid=self.start_pending();item=self.f.store.claim_delivery();self.stop(sid)
        new=self.f.message('new stays new')['session_id']
        self.f.service.delivered_receipt(item,ThreadReceipt('om_late','chat-alice','omt_late',item['reply_to'],item['reply_to']))
        old=self.f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        self.assertEqual(old['state'],'START_CANCELLED');self.assertEqual(old['thread_id'],'omt_late')
        self.assertEqual(self.f.row('SELECT state FROM outbox WHERE id=?',(item['id'],))['state'],'SENT')
        self.assertEqual(self.f.row('SELECT session_id FROM daily_pending_drafts')['session_id'],new)
        self.assertIsNone(self.f.row('SELECT * FROM tasks'))
        denied=self.f.message('old reply must not execute',thread_id='omt_late',root_id=item['reply_to'])
        self.assertEqual(denied['code'],'TOPIC_PAUSED_REVIEW_REQUIRED')

    def test_cross_user_stale_and_already_active_stops_are_rejected(self):
        sid=self.start_pending();callback=self.f.callback(sid,'abandon_start')
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid,'abandon_start',operator='bob'))['toast']['type'],'error')
        self.f.deliver()  # The receipt wins the race and queues exactly once.
        self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'error')
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid,'abandon_start'))['toast']['type'],'error')
        self.assertEqual(self.f.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_retained_files_are_not_downloaded_deleted_or_moved_to_new_topic(self):
        p=posts.DailyPostTests();p.setUp();self.addCleanup(p.doCleanups)
        sid=p.service.handle(p.incoming())['session_id'];downloads,_=p.downloads()
        while downloads.poll_once():pass
        files=p.rows('SELECT * FROM daily_files');p.f.deliver()
        p.service.accept_card(p.f.callback(sid))
        result=p.service.accept_card(p.f.callback(sid,'abandon_start'))
        self.assertEqual(result['toast']['type'],'success')
        self.assertEqual(p.rows('SELECT state FROM daily_batches')[0]['state'],'RETAINED')
        self.assertFalse(downloads.poll_once());self.assertEqual(downloads.cleanup_expired()['deleted_files'],0)
        self.assertEqual(files,p.rows('SELECT * FROM daily_files'))
        self.assertNotIn('"action": "remove"',json.dumps(result))
        new=p.service.accept_card(p.f.callback(sid,'new'))
        self.assertEqual(new['toast']['type'],'success')
        self.assertEqual(p.rows('SELECT * FROM tasks'),[])
        self.assertEqual(files,p.rows('SELECT * FROM daily_files'))
        batch=p.rows('SELECT id FROM daily_batches WHERE session_id=?',(sid,))[0]['id']
        other=p.service.accept_card(p.f.callback(sid,'discard_retained',operator='bob',batch_id=batch))
        self.assertEqual(other['toast']['type'],'error')
        callback=p.f.callback(sid,'discard_retained',batch_id=batch)
        self.assertEqual(p.service.accept_card(callback)['toast']['type'],'success')
        self.assertEqual(p.service.accept_card(callback)['toast']['type'],'error')
        self.assertEqual(downloads.cleanup_expired()['deleted_files'],2)
        self.assertEqual(p.rows('SELECT state FROM daily_sessions WHERE id=?',(sid,))[0]['state'],'START_CANCELLED')

    def test_downloading_file_blocks_abandonment_until_its_local_write_is_finished(self):
        sid=self.start_pending()
        with self.f.store.transaction() as c:
            batch=c.execute('SELECT id FROM daily_batches').fetchone()[0]
            c.execute("INSERT INTO daily_files(id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,state,created) "
                      "VALUES('file-id',?,'app','om_file','resource','file','sample.bin','application/octet-stream','DOWNLOADING',1)",(batch,))
        result=self.f.service.accept_card(self.f.callback(sid,'abandon_start'))
        self.assertIn('FILE_DOWNLOAD_IN_PROGRESS',result['toast']['content'])
        self.assertEqual(self.f.row('SELECT state FROM daily_sessions')['state'],'STARTING')
