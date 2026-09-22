from contextlib import closing
import copy
import json
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import uuid

import test_daily_service as fixtures
from bridge.daily_review import close_task_without_retry, confirm_delivery, review_status
from bridge.domain import BridgeError


class Crash(BaseException):
    pass


class DailyReviewTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DailyServiceTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.store, self.service = self.f.store, self.f.service

    def row(self, sql, args=()):
        return self.f.row(sql, args)

    def item(self, outbox_id):
        row = self.row('SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose,'
                       'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?', (outbox_id,))
        row['reply_in_thread'] = bool(row['reply_in_thread'])
        return row

    def mark_unknown(self, outbox_id):
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN',error_code='DELIVERY_INTERRUPTED' WHERE id=?", (outbox_id,))
        return self.item(outbox_id)

    def unknown(self, topic=None, *, purpose='notice', text='private answer sentinel', msg_type='text'):
        topic = topic or self.f.start()
        self.f.deliver()
        with self.store.transaction() as c:
            outbox_id = self.store.emit_daily(c, 'synthetic:' + uuid.uuid4().hex, topic, text,
                                              purpose=purpose, msg_type=msg_type)
        return self.mark_unknown(outbox_id)

    def response(self, item, *, message_id=None):
        """SDK GetMessageResponse shape, using its actual Message/Sender fields."""
        topic = self.row('SELECT * FROM daily_sessions WHERE id=?', (item['session_id'],))
        mid = message_id or 'om_verified_' + item['id']
        thread = item['thread_id']
        root = topic['root_id'] if item['reply_in_thread'] else None
        parent = item['reply_to'] or None
        if item['purpose'] == 'start_topic':
            thread, root, parent = 'omt_verified_' + topic['id'], item['reply_to'], item['reply_to']
        msg = NS(message_id=mid, chat_id=item['chat_id'], msg_type=item['msg_type'], deleted=False, updated=False,
                 thread_id=thread, root_id=root, parent_id=parent, upper_message_id=None,
                 sender=NS(id=topic['app_id'], id_type='app_id', sender_type='app', tenant_key=topic['tenant_key']),
                 body=NS(content=item['content']))
        return NS(code=0, success=lambda: True, data=NS(items=[msg]))

    def confirm(self, item, response=None, *, receipt_handler=None):
        response = response or self.response(item)
        mid = response.data.items[0].message_id
        return confirm_delivery(self.store, item['id'], mid, fetch_message=lambda _: response,
                                receipt_handler=receipt_handler)

    def start_unknown(self):
        first = self.f.message('saved first question sentinel')
        sid = first['session_id']
        self.f.deliver()
        result = self.service.accept_card(self.f.callback(sid))
        self.assertEqual(result['toast']['type'], 'success', result)
        row = self.row("SELECT d.id FROM daily_outbox d JOIN outbox o ON o.id=d.id "
                       "WHERE d.session_id=? AND d.purpose='start_topic'", (sid,))
        return self.mark_unknown(row['id'])

    def needs_review(self, topic):
        task = self.row('SELECT t.* FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                        'WHERE j.session_id=? ORDER BY t.rowid LIMIT 1', (topic['id'],))
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (task['id'],))
            c.execute("UPDATE daily_jobs SET phase='SUBMITTED',submission_id='original-intent' WHERE task_id=?", (task['id'],))
            c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (topic['id'],))
            c.execute('UPDATE daily_executor SET task_id=?,tab_id=17,document_id=?,clean=0 WHERE id=1',
                      (task['id'], 'a' * 32))
        return task

    def test_status_only_reports_daily_ids_states_and_no_private_body(self):
        topic = self.f.start(text='secret first question sentinel')
        task = self.needs_review(topic)
        item = self.unknown(topic, text='secret answer and attachment name sentinel')
        legacy = '1' * 32
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'NEEDS_REVIEW','{}',0)",
                      (legacy, topic['scope']))
            c.execute("INSERT INTO outbox(id,scope,chat_id,content,state,created) VALUES(?,?,?,'secret legacy','UNKNOWN',0)",
                      ('2' * 32, topic['scope'], topic['chat_id']))
        report = review_status(self.store)
        self.assertEqual([x['id'] for x in report['review_tasks']], [task['id']])
        self.assertEqual([x['id'] for x in report['unknown_outbox']], [item['id']])
        self.assertEqual(report['dirty_executor']['task_id'], task['id'])
        self.assertEqual(report['review_topics'], [{'id': topic['id'], 'state': 'REVIEW'}])
        text = json.dumps(report)
        for private in ('secret', 'attachment', 'content', 'snapshot', 'alice', 'chat-alice'):
            self.assertNotIn(private, text)

    def test_status_is_bounded_and_does_not_change_queue(self):
        topic = self.f.start()
        self.unknown(topic)
        self.unknown(topic)
        before = self.row('SELECT COUNT(*) AS n FROM outbox')['n']
        report = review_status(self.store, limit=1)
        self.assertEqual(len(report['unknown_outbox']), 1)
        self.assertTrue(report['truncated']['unknown_outbox'])
        self.assertIsNone(report['dirty_executor'])
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM outbox')['n'], before)

    def test_close_cancels_only_same_topic_future_tasks_preserves_dirty_and_intent(self):
        topic = self.f.start(text='original question')
        future = self.f.message('later question', thread_id=topic['thread_id'], root_id=topic['root_id'])
        other = self.f.start(user='bob', text='other question')
        other_task = self.row('SELECT task_id FROM daily_jobs WHERE session_id=?', (other['id'],))['task_id']
        task = self.needs_review(topic)
        dirty = self.row('SELECT * FROM daily_executor')
        checkpoint = self.row('SELECT * FROM daily_jobs WHERE task_id=?', (task['id'],))
        result = close_task_without_retry(self.store, task['id'])
        self.assertEqual((result['state'], result['cancelled_queued']), ('CLOSED_UNCONFIRMED', 1))
        self.assertFalse(result['resubmitted'])
        self.assertEqual(self.row('SELECT state FROM tasks WHERE id=?', (future['task_id'],))['state'], 'CANCELLED')
        self.assertEqual(self.row('SELECT state FROM tasks WHERE id=?', (other_task,))['state'], 'QUEUED')
        self.assertEqual(self.row('SELECT * FROM daily_executor'), dirty)
        self.assertEqual(self.row('SELECT * FROM daily_jobs WHERE task_id=?', (task['id'],)), checkpoint)
        self.assertEqual(self.row('SELECT snapshot FROM tasks WHERE id=?', (task['id'],))['snapshot'], task['snapshot'])
        notice = self.item(result['notice_id'])
        self.assertEqual((notice['chat_id'], notice['thread_id'], notice['reply_to']),
                         (topic['chat_id'], topic['thread_id'], topic['root_id']))
        again = close_task_without_retry(self.store, task['id'])
        self.assertTrue(again['already_closed'])
        self.assertEqual(self.row("SELECT COUNT(*) AS n FROM daily_outbox WHERE purpose='review_close'")['n'], 1)
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM review_audit WHERE object_id=?', (task['id'],))['n'], 1)

    def test_close_requires_needs_review_and_verified_original_route(self):
        topic = self.f.start()
        task = self.row('SELECT id FROM tasks')['id']
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_STATE_CONFLICT'):
            close_task_without_retry(self.store, task)
        self.needs_review(topic)
        with self.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET root_id=NULL WHERE id=?', (topic['id'],))
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_ROUTE_UNVERIFIED'):
            close_task_without_retry(self.store, task)
        self.assertEqual(self.row('SELECT state FROM tasks WHERE id=?', (task,))['state'], 'NEEDS_REVIEW')

    def test_close_rolls_back_every_change_if_notice_persistence_fails(self):
        topic = self.f.start()
        task = self.needs_review(topic)
        with patch.object(self.store, 'emit_daily', side_effect=RuntimeError('synthetic transaction failure')):
            with self.assertRaises(RuntimeError):
                close_task_without_retry(self.store, task['id'])
        self.assertEqual(self.row('SELECT state FROM tasks WHERE id=?', (task['id'],))['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM review_audit')['n'], 0)

    def test_text_confirmation_uses_get_evidence_without_send_or_poe(self):
        item = self.unknown()
        response = self.response(item)
        fetched = Mock(return_value=response)
        result = confirm_delivery(self.store, item['id'], response.data.items[0].message_id, fetch_message=fetched)
        self.assertTrue(result['ok'], result)
        self.assertFalse(result['resent'])
        fetched.assert_called_once_with(response.data.items[0].message_id)
        self.assertEqual(self.item(item['id'])['state'], 'SENT')
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'], 1)
        self.assertEqual(self.row('SELECT decision FROM review_audit')['decision'], 'confirmed-sent')

    def test_route_message_and_type_mismatch_keep_unknown(self):
        item = self.unknown()
        for field, wrong in [('chat_id', 'other-chat'), ('thread_id', 'omt_other'), ('root_id', 'om_other'),
                             ('parent_id', 'om_other'), ('message_id', 'om_wrong'), ('msg_type', 'interactive'),
                             ('deleted', True), ('upper_message_id', 'om_forwarded')]:
            response = self.response(item)
            setattr(response.data.items[0], field, wrong)
            mid = 'om_verified_' + item['id']
            with self.subTest(field=field):
                result = confirm_delivery(self.store, item['id'], mid, fetch_message=lambda _: response)
                self.assertFalse(result['ok'])
                self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')

    def test_sender_open_id_cannot_be_guessed_as_app_identity(self):
        item = self.unknown()
        for field, wrong in [('id_type', 'open_id'), ('id', 'another-app'), ('sender_type', 'user'),
                             ('tenant_key', 'another-enterprise')]:
            response = self.response(item)
            setattr(response.data.items[0].sender, field, wrong)
            with self.subTest(field=field):
                result = self.confirm(item, response)
                self.assertEqual(result['code'], 'DAILY_REVIEW_SENDER_UNVERIFIED')
                self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')

    def test_entire_json_content_checked_type_sensitively_without_content_hash(self):
        item = self.unknown()
        for wrong in ('{"text":"different"}', '{"text":"private answer sentinel","extra":true}',
                      '{"text":"private answer sentinel","text":"private answer sentinel"}', '{"text":NaN}'):
            response = self.response(item)
            response.data.items[0].body.content = wrong
            result = self.confirm(item, response)
            self.assertFalse(result['ok'])
            self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')
        response = self.response(item)
        response.data.items[0].body.content = json.dumps(json.loads(item['content']), indent=2)
        self.assertTrue(self.confirm(item, response)['ok'])

    def test_fetch_errors_empty_or_ambiguous_results_never_change_unknown(self):
        item = self.unknown()
        response = self.response(item)
        cases = []
        wrong = copy.deepcopy(response)
        wrong.code = 999
        cases.append(wrong)
        wrong = copy.deepcopy(response)
        wrong.data.items = []
        cases.append(wrong)
        wrong = copy.deepcopy(response)
        wrong.data.items *= 2
        cases.append(wrong)
        for value in cases:
            result = confirm_delivery(self.store, item['id'], response.data.items[0].message_id,
                                      fetch_message=lambda _: value)
            self.assertFalse(result['ok'])
        result = confirm_delivery(self.store, item['id'], response.data.items[0].message_id,
                                  fetch_message=Mock(side_effect=OSError('synthetic failure')))
        self.assertEqual(result['code'], 'DAILY_REVIEW_FETCH_FAILED')
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')

    def test_start_confirmation_reuses_original_atomic_handler_and_queues_first_once(self):
        item = self.start_unknown()
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        response = self.response(item)
        result = self.confirm(item, response, receipt_handler=self.service.delivered_receipt)
        self.assertTrue(result['ok'], result)
        topic = self.row('SELECT * FROM daily_sessions WHERE id=?', (item['session_id'],))
        self.assertEqual(topic['state'], 'ACTIVE')
        self.assertEqual(topic['thread_id'], response.data.items[0].thread_id)
        task = self.row('SELECT * FROM tasks')
        self.assertEqual(json.loads(task['snapshot'])['question'], 'saved first question sentinel')
        fetched = Mock(side_effect=AssertionError('must not fetch/requeue on confirmed receipt'))
        again = confirm_delivery(self.store, item['id'], response.data.items[0].message_id, fetch_message=fetched,
                                 receipt_handler=self.service.delivered_receipt)
        self.assertTrue(again['already_confirmed'])
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'], 1)
        fetched.assert_not_called()

    def test_start_without_original_service_handler_is_explicitly_rejected(self):
        item = self.start_unknown()
        with self.assertRaisesRegex(BridgeError, 'DAILY_START_RECEIPT_HANDLER_REQUIRED'):
            self.confirm(item)
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_HANDLER_UNVERIFIED'):
            self.confirm(item, receipt_handler=lambda *args: None)
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')
        self.assertIsNone(self.row('SELECT * FROM tasks'))

    def test_start_queue_then_handler_failure_rolls_back_and_preserves_unknown(self):
        item = self.start_unknown()
        original = self.service._topic_started
        def fail_after_queue(c, topic):
            original(c, topic)
            raise RuntimeError('synthetic failure after first question queue')
        with patch.object(self.service, '_topic_started', side_effect=fail_after_queue):
            result = self.confirm(item, receipt_handler=self.service.delivered_receipt)
        self.assertFalse(result['ok'])
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'], 'STARTING')
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        self.assertTrue(self.confirm(item, receipt_handler=self.service.delivered_receipt)['ok'])
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'], 1)

    def test_crash_in_receipt_handler_recovers_to_unknown_never_pending(self):
        item = self.start_unknown()
        original = self.service._topic_started
        def crash_after_queue(c, topic):
            original(c, topic)
            raise Crash('synthetic process interruption')
        with patch.object(self.service, '_topic_started', side_effect=crash_after_queue):
            with self.assertRaises(Crash):
                self.confirm(item, receipt_handler=self.service.delivered_receipt)
        self.assertEqual(self.item(item['id'])['state'], 'SENDING')
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        self.store.recover_delivery()
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')
        self.assertTrue(self.confirm(item, receipt_handler=self.service.delivered_receipt)['ok'])
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'], 1)

    def test_exception_after_successful_commit_does_not_revert_or_requeue(self):
        item = self.start_unknown()
        original = self.store.delivered_receipt
        def fail_after_commit(*args, **kwargs):
            original(*args, **kwargs)
            raise RuntimeError('synthetic post-commit failure')
        with patch.object(self.store, 'delivered_receipt', side_effect=fail_after_commit):
            result = self.confirm(item, receipt_handler=self.service.delivered_receipt)
        self.assertTrue(result['ok'])
        self.assertEqual(self.item(item['id'])['state'], 'SENT')
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'], 1)

    def test_root_card_exact_content_confirmation_preserves_original_mapping_logic(self):
        draft = self.f.message('initial question')
        outbox = self.row('SELECT id FROM daily_outbox WHERE session_id=?', (draft['session_id'],))
        item = self.mark_unknown(outbox['id'])
        response = self.response(item)
        result = self.confirm(item, response)
        self.assertTrue(result['ok'], result)
        message_id = response.data.items[0].message_id
        self.assertEqual(self.row('SELECT root_id FROM daily_sessions')['root_id'], message_id)
        self.assertEqual(self.row('SELECT message_id FROM daily_cards')['message_id'], message_id)
        self.assertIsNone(self.row('SELECT * FROM tasks'))

    def test_card_rendered_excerpt_and_update_purpose_remain_unknown(self):
        draft = self.f.message('initial question')
        item = self.mark_unknown(self.row('SELECT id FROM daily_outbox')['id'])
        response = self.response(item)
        response.data.items[0].body.content = '{"text":"rendered card title only"}'
        self.assertFalse(self.confirm(item, response)['ok'])
        self.assertIsNone(self.row('SELECT root_id FROM daily_sessions')['root_id'])
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')
        # Even complete payload equality cannot stand in for unverified update
        # routing semantics of a root card after the native thread was created.
        with self.store.transaction() as c:
            c.execute("UPDATE daily_outbox SET purpose='update_card:synthetic' WHERE id=?", (item['id'],))
        item = self.item(item['id'])
        result = self.confirm(item)
        self.assertEqual(result['code'], 'DAILY_REVIEW_PURPOSE_UNSUPPORTED')
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')

    def test_same_platform_message_cannot_confirm_two_different_outbox_rows(self):
        topic = self.f.start()
        first = self.unknown(topic)
        response = self.response(first)
        self.assertTrue(self.confirm(first, response)['ok'])
        second = self.unknown(topic)
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_MESSAGE_ALREADY_BOUND'):
            confirm_delivery(self.store, second['id'], response.data.items[0].message_id,
                             fetch_message=lambda _: response)
        self.assertEqual(self.item(second['id'])['state'], 'UNKNOWN')

    def test_changed_outbox_during_get_cannot_use_stale_matching_evidence(self):
        item = self.unknown()
        response = self.response(item)
        def fetch(mid):
            with self.store.transaction() as c:
                c.execute('UPDATE outbox SET content=? WHERE id=?', ('{"text":"new"}', item['id']))
            return response
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_STATE_CONFLICT'):
            confirm_delivery(self.store, item['id'], response.data.items[0].message_id, fetch_message=fetch)
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')

    def test_sessionless_delivery_requires_additional_route_evidence(self):
        item = self.unknown()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_outbox SET session_id=NULL WHERE id=?', (item['id'],))
        fetched = Mock()
        with self.assertRaisesRegex(BridgeError, 'DAILY_REVIEW_ROUTE_UNVERIFIED'):
            confirm_delivery(self.store, item['id'], 'om_any', fetch_message=fetched)
        fetched.assert_not_called()
        self.assertEqual(self.item(item['id'])['state'], 'UNKNOWN')


if __name__ == '__main__':
    unittest.main()
