"""Every answer segment needs a real receipt before its topic can continue."""
import json
import unittest

import test_daily_native as native
from bridge.daily_delivery import receipt_state,text_receipt_state
from bridge.feishu_threads import ThreadReceipt


class TextDeliveryTests(unittest.TestCase):
    def setUp(self):
        self.f=native.DailyNativeTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.topic=self.f.claim();self.permit=self.f.submitted()
        self.task=self.f.job['task_id']
        self.f.call('complete',**self.f.bound,permit=self.permit,question_id='message-101',answer_id='message-102',answer='😀'*8000)
        self.f.call('cleaned',**self.f.bound,tab_closed=False)
        with self.f.f.store.connect() as c:
            self.parts=[dict(row) for row in c.execute("SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose "
                              "FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE purpose='answer' ORDER BY o.rowid")]
        self.assertEqual(len(self.parts),3)

    def state(self):
        with self.f.f.store.connect() as c:return text_receipt_state(c,self.task)

    def send_part(self,index):
        item=self.parts[index]
        with self.f.f.store.transaction() as c:c.execute("UPDATE outbox SET state='SENDING' WHERE id=? AND state='PENDING'",(item['id'],))
        self.f.f.service.delivered_receipt(item,ThreadReceipt('om_part_'+str(index),item['chat_id'],item['thread_id'],item['reply_to'],item['reply_to']))

    def card(self):
        with self.f.f.store.connect() as c:
            topic=self.f.f.store.topic(c,self.topic['id'],self.topic['scope'])
            card=dict(c.execute("SELECT * FROM daily_cards WHERE session_id=? AND state='OPEN'",(topic['id'],)).fetchone())
            return json.dumps(self.f.f.service.render(c,topic,card),ensure_ascii=False)

    def followup(self):
        return self.f.f.message('followup waits',thread_id=self.topic['thread_id'])['task_id']

    def test_partial_segments_show_pending_and_only_all_real_receipts_unblock(self):
        followup=self.followup()
        self.assertEqual(self.state(),'PENDING');self.assertIn('正在回传',self.card())
        self.send_part(0);self.send_part(1)
        self.assertEqual(self.state(),'PENDING')
        self.assertIsNone(self.f.call('poll',tab_id=17)['job'])
        self.send_part(2)
        self.assertEqual(self.state(),'SENT');self.assertIn('全部回复已送达',self.card())
        self.assertEqual(self.f.call('poll',tab_id=17)['job']['task_id'],followup)

    def test_unknown_receipt_blocks_only_its_topic_without_repeating_answer(self):
        followup=self.followup();self.send_part(0)
        item=self.parts[1]
        with self.f.f.store.transaction() as c:c.execute("UPDATE outbox SET state='SENDING' WHERE id=?",(item['id'],))
        self.f.f.store.delivery_failed(item,'FEISHU_DELIVERY_UNCERTAIN')
        # Independent topic creation without running the synthetic sender.
        self.f.f.message('/new',thread_id=self.topic['thread_id'])
        new=self.f.f.message('independent question')['session_id']
        self.f.f.deliver()  # Pending part 3 can deliver; UNKNOWN part 2 cannot.
        self.f.f.service.accept_card(self.f.f.callback(new));self.f.f.deliver()
        self.assertEqual(self.state(),'UNCONFIRMED');self.assertIn('回传尚未确认',self.card())
        job=self.f.call('poll',tab_id=17)['job'];self.assertEqual(job['session_id'],new)
        self.assertEqual(self.f.f.store.task(followup)['state'],'QUEUED')
        self.assertEqual(self.f.f.row("SELECT count(*) n FROM daily_outbox WHERE purpose='answer'")['n'],3)
        self.assertEqual(self.f.f.row('SELECT state FROM outbox WHERE id=?',(item['id'],))['state'],'UNKNOWN')

    def test_missing_segment_or_sent_without_platform_receipt_never_counts_as_delivered(self):
        followup=self.followup()
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id IN (SELECT id FROM daily_outbox WHERE purpose='answer')")
        self.assertEqual(self.state(),'UNCONFIRMED');self.assertIsNone(self.f.call('poll',tab_id=17)['job'])
        with self.f.f.store.transaction() as c:
            c.execute("UPDATE daily_outbox SET platform_message_id='real-receipt' WHERE purpose='answer'")
            c.execute('DELETE FROM daily_outbox WHERE id=?',(self.parts[2]['id'],))
        self.assertEqual(self.state(),'UNCONFIRMED');self.assertIsNone(self.f.call('poll',tab_id=17)['job'])
        self.assertEqual(self.f.f.store.task(followup)['state'],'QUEUED')

    def test_aggregate_invalid_or_duplicate_ids_never_confirm_delivery(self):
        with self.f.f.store.connect() as c:
            for ids in (None,[],[{}],[self.parts[0]['id']]*2):
                self.assertEqual(receipt_state(c,ids),'UNCONFIRMED')
