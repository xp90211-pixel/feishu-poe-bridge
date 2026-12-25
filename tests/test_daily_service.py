from contextlib import closing
import copy
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError, Scope
from bridge.daily_catalog import DailyCatalog
from bridge.daily_store import DailyStore, migrate
from bridge.daily_service import DailyService
from bridge.feishu_threads import normalize_daily, ThreadReceipt
from bridge.store import Store
from test_m1 import event


class DailyServiceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / 'state.sqlite3'
        Store(self.path)
        self.backup = migrate(self.path)
        self.store = DailyStore(self.path)
        self.catalog = DailyCatalog([
            {'id':'GPT-5.4-Nano','url':'https://poe.com/GPT-5.4-Nano','profile':'nano','enabled':True,
             'parameters':{'web_search':{'options':[False],'default':False},
                           'verbosity':{'options':['low','high'],'default':'low'},
                           'reasoning_effort':{'options':['low'],'default':'low'}}},
            {'id':'Another-Bot','url':'https://poe.com/Another-Bot','profile':'candidate','enabled':True,'parameters':{}}])
        self.service = DailyService(self.store, self.catalog, app_id='app', tenant_key='tenant')
        self.sequence = 0

    def message(self, text='hello', user='alice', mid=None, **fields):
        self.sequence += 1
        payload = event(text, user, mid or 'om_' + str(self.sequence))
        payload['event']['message'].update(fields)
        msg = normalize_daily(payload, 'app', 'tenant')
        return self.service.handle(msg)

    def row(self, sql, args=()):
        with closing(self.store.connect()) as c:
            result = c.execute(sql,args).fetchone()
            return dict(result) if result else None

    def deliver(self):
        while item := self.store.claim_delivery():
            thread = 'omt_' + item['session_id'] if item['purpose']=='start_topic' else item['thread_id']
            message_id=item['reply_to'] if item['purpose'].startswith('update_card:') else 'om_out_'+item['id']
            receipt = ThreadReceipt(message_id, item['chat_id'], thread,
                                    item['reply_to'] if item['reply_in_thread'] else None, item['reply_to'] or None)
            self.service.delivered_receipt(item, receipt)

    def callback(self, sid, action='start', operator='alice', form=None, **values):
        card = self.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC LIMIT 1',(sid,))
        topic = self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        payload = {'schema':'2.0','header':{'event_type':'card.action.trigger','app_id':'app','tenant_key':'tenant','event_id':'ev_card'},
            'event':{'host':'im_message','operator':{'open_id':operator,'tenant_key':'tenant'},
              'context':{'open_chat_id':topic['chat_id'],'open_message_id':card['message_id']},
              'action':{'tag':'button','value':{'daily_v':1,'card_id':card['id'],'nonce':card['nonce'],'action':action,**values}}}}
        if form is None and action=='start':
            form = {k:json.dumps(v) for k,v in json.loads(topic['parameters']).items()}
        if form is not None:
            payload['event']['action']['form_value'] = form
        return payload

    def start(self, user='alice', text='first'):
        first = self.message(text, user)
        self.assertTrue(first['ok'], first)
        sid = first['session_id']
        self.deliver()
        result = self.service.accept_card(self.callback(sid, operator=user))
        self.assertEqual(result['toast']['type'], 'success', result)
        self.deliver()
        return self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))

    def test_backup_migration_preserves_legacy_and_blocks_old_executor(self):
        self.assertTrue(self.backup.is_file())
        with closing(__import__('sqlite3').connect(self.backup)) as c:
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '6')
        self.assertIsNone(migrate(self.path))
        with self.assertRaisesRegex(BridgeError,'SCHEMA_VERSION_MISMATCH'):
            Store(self.path)

    def test_first_question_saved_then_native_thread_receipt_before_queue(self):
        first = self.message('do not lose this question')
        sid = first['session_id']
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        self.deliver()
        root = self.row('SELECT * FROM daily_sessions')['root_id']
        self.service.accept_card(self.callback(sid))
        self.assertEqual(self.row('SELECT * FROM daily_sessions')['state'],'STARTING')
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        item = self.store.claim_delivery()
        self.assertEqual(item['reply_to'],root)
        self.service.delivered_receipt(item,ThreadReceipt('om_start','chat-alice','omt_new',root,root))
        task = self.row('SELECT * FROM tasks')
        self.assertEqual(json.loads(task['snapshot'])['question'],'do not lose this question')
        self.assertEqual(json.loads(task['snapshot'])['thread_id'],'omt_new')

    def test_start_receipt_failure_rolls_back_first_queue_and_binding(self):
        first = self.message('saved across a failed receipt transaction')
        self.deliver()
        self.service.accept_card(self.callback(first['session_id']))
        item = self.store.claim_delivery()
        receipt = ThreadReceipt('om_start','chat-alice','omt_new',item['reply_to'],item['reply_to'])
        original = self.service._topic_started
        def after_queue(c, topic):
            original(c, topic)
            raise RuntimeError('simulated process failure before commit')
        with patch.object(self.service,'_topic_started',side_effect=after_queue):
            with self.assertRaises(RuntimeError):
                self.service.delivered_receipt(item,receipt)
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'STARTING')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(item['id'],))['state'],'SENDING')
        # An already obtained receipt can be persisted; no transport resending.
        self.service.delivered_receipt(item,receipt)
        reopened = DailyStore(self.path)
        with closing(reopened.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT state FROM daily_batches').fetchone()[0],'FROZEN')

    def test_wrong_native_root_receipt_does_not_start_or_queue(self):
        first = self.message()
        self.deliver()
        self.service.accept_card(self.callback(first['session_id']))
        item = self.store.claim_delivery()
        with self.assertRaisesRegex(BridgeError,'FEISHU_REPLY_ROOT_MISMATCH'):
            self.service.delivered_receipt(item,ThreadReceipt('om_other','chat-alice','omt_other','om_other_root','om_other_root'))
        self.assertIsNone(self.row('SELECT * FROM tasks'))

    def test_two_users_do_not_impersonate_owner(self):
        a, b = self.start(), self.start('bob')
        self.assertNotEqual(a['scope'],b['scope'])
        with closing(self.store.connect()) as c:
            snapshots = [json.loads(r[0]) for r in c.execute('SELECT snapshot FROM tasks ORDER BY rowid')]
        self.assertEqual([x['user_id'] for x in snapshots],['alice','bob'])
        self.assertEqual([x['reply_chat_id'] for x in snapshots],['chat-alice','chat-bob'])

    def test_windows_question_newlines_are_canonical_for_first_question_and_followup(self):
        topic=self.start(text='甲\r\n乙\r丙\n丁\t😀')
        self.assertEqual(json.loads(self.row('SELECT snapshot FROM tasks')['snapshot'])['question'],'甲\n乙\n丙\n丁\t😀')
        result=self.message('一\r\n二\r三',thread_id=topic['thread_id'])
        self.assertEqual(json.loads(self.store.task(result['task_id'])['snapshot'])['question'],'一\n二\n三')

    def test_unsupported_controls_reject_whole_message_and_preserve_existing_draft(self):
        self.message('retained');self.message(message_type='file',content=json.dumps({'file_key':'fkey','file_name':'data.any'}))
        for control in ('\x00','\x01','\x08','\x0b','\x0c','\x1b','\x1f'):
            result=self.message(control+'/new')
            self.assertEqual(result['code'],'QUESTION_CONTROL_UNSUPPORTED')
            self.assertEqual(self.row('SELECT question FROM daily_batches')['question'],'retained')
            self.assertEqual(self.row('SELECT count(*) n FROM daily_files')['n'],1)
        self.assertIsNone(self.row('SELECT * FROM tasks'))
        self.assertEqual(self.row('SELECT count(*) n FROM daily_sessions')['n'],1)

    def test_question_unicode_limit_counts_codepoints_after_newline_normalization(self):
        from bridge.daily_question import normalize_question
        text='😀'*19998+'\r\n甲'
        self.assertEqual(len(normalize_question(text)),20000)
        with self.assertRaisesRegex(BridgeError,'QUESTION_TOO_LONG'):normalize_question(text+'乙')

    def test_queue_revalidates_older_draft_without_altering_files(self):
        topic=self.start()
        with self.store.transaction() as c:
            batch=self.store.batch(c,topic,'synthetic-old-draft')
            batch['question']='old\r\nquestion';c.execute('UPDATE daily_batches SET question=? WHERE id=?',(batch['question'],batch['id']))
            tid=self.store.queue(c,topic,batch)
        self.assertEqual(json.loads(self.store.task(tid)['snapshot'])['question'],'old\nquestion')
        with self.store.transaction() as c:
            batch=self.store.batch(c,topic,'synthetic-invalid-draft');batch['question']='old\x01question'
            with self.assertRaisesRegex(BridgeError,'QUESTION_CONTROL_UNSUPPORTED'):self.store.queue(c,topic,batch)

    def test_no_latest_topic_fallback_after_start(self):
        original = self.start()
        result = self.message('main chat new draft')
        self.assertNotEqual(result['session_id'],original['id'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions WHERE id=?',(result['session_id'],))['state'],'DRAFT')

    def test_same_model_two_topics_and_interleaved_explicit_routing(self):
        a, b = self.start(text='A'), self.start(text='B')
        for t in (a,b,a):
            result = self.message('followup',thread_id=t['thread_id'],root_id=t['root_id'])
            self.assertTrue(result['ok'],result)
            snap = json.loads(self.store.task(result['task_id'])['snapshot'])
            self.assertEqual(snap['session_id'],t['id'])
        self.assertEqual(a['model'],b['model'])
        self.assertNotEqual(a['thread_id'],b['thread_id'])

    def test_reply_to_known_answer_uses_persisted_mapping(self):
        topic = self.start()
        mid = self.row("SELECT message_id FROM daily_messages WHERE direction='OUT' AND session_id=? ORDER BY rowid DESC",(topic['id'],))['message_id']
        self.message('another draft')
        result = self.message('explicit followup',parent_id=mid)
        self.assertEqual(result['session_id'],topic['id'])

    def test_unknown_or_foreign_thread_and_root_do_not_enter_open_draft(self):
        topic = self.start('bob')
        draft = self.message('alice draft')
        for fields in ({'thread_id':topic['thread_id']}, {'parent_id':'om_unknown'}, {'root_id':'om_unknown'}):
            self.assertFalse(self.message('should not append',**fields)['ok'])
        batch = self.row('SELECT question FROM daily_batches WHERE session_id=?',(draft['session_id'],))
        self.assertEqual(batch['question'],'alice draft')

    def test_start_freezes_configuration_and_replayed_callback_cannot_change_it(self):
        result = self.message('first')
        self.deliver()
        payload = self.callback(result['session_id'],form={'web_search':'false','verbosity':'"high"','reasoning_effort':'"low"'})
        self.assertEqual(self.service.accept_card(payload)['toast']['type'],'success')
        self.deliver()
        payload['event']['action']['form_value']['verbosity']='"low"'
        self.assertEqual(self.service.accept_card(payload)['toast']['type'],'error')
        self.assertEqual(json.loads(self.row('SELECT parameters FROM daily_sessions')['parameters']),
                         {'web_search':False,'verbosity':'high','reasoning_effort':'low'})
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'],1)

        with closing(self.store.connect()) as c:
            topic=dict(c.execute('SELECT * FROM daily_sessions').fetchone())
            card=dict(c.execute('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC',(topic['id'],)).fetchone())
            view=json.dumps(self.service.render(c,topic,card),ensure_ascii=False)
        self.assertNotIn('使用新配置开始新话题',view)
        self.assertIn('回到机器人主聊天发送',view)

    def test_other_card_operator_and_wrong_chat_rejected(self):
        result = self.message('private')
        self.deliver()
        payload = self.callback(result['session_id'],operator='bob')
        self.assertIn('CARD_ACCESS_DENIED',self.service.accept_card(payload)['toast']['content'])
        payload = self.callback(result['session_id'])
        payload['event']['context']['open_chat_id']='chat-bob'
        self.assertEqual(self.service.accept_card(payload)['toast']['type'],'error')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'DRAFT')

    def test_duplicate_inbound_does_not_append_twice(self):
        one = self.message('unique',mid='om_dup')
        two = self.message('unique',mid='om_dup')
        self.assertTrue(two['duplicate'])
        self.assertEqual(one['session_id'],two['session_id'])
        self.assertEqual(self.row('SELECT question FROM daily_batches')['question'],'unique')

    def test_bot_route_rejection_preserves_attachment_draft_and_original_question(self):
        first=self.message('keep this question');sid=first['session_id']
        file=self.message(message_type='file',content=json.dumps({'file_key':'fkey','file_name':'data.csv'}))
        self.assertTrue(file['ok'])
        result=self.message('please @Another-Bot answer',mid='om_route')
        self.assertEqual(result['code'],'POE_BOT_MENTION_UNSUPPORTED')
        self.assertTrue(self.message('please @Another-Bot answer',mid='om_route')['duplicate'])
        self.assertEqual(self.row('SELECT question FROM daily_batches')['question'],'keep this question')
        self.assertEqual(self.row('SELECT COUNT(*) n FROM daily_files')['n'],1)
        self.assertIsNone(self.row('SELECT id FROM tasks'))
        self.assertEqual(self.row('SELECT id FROM daily_sessions')['id'],sid)

    def test_bot_route_syntax_boundaries_do_not_rewrite_ordinary_emails(self):
        from bridge.daily_store import has_bot_route
        for text in ('@GPT-5.4-Nano answer','请@Another-Bot','`@Video-Bot`','x @@Bot',
                     '@a@example.com','a@example.com@Bot','mail@example.com @Bot','@_user_1'):
            self.assertTrue(has_bot_route(text),text)
        for text in ('mail@example.com','联系 a+b.c@example.co.uk。','mail@example.com.',
                     '解释 @ 符号','全角＠Bot','[提及：Test Bot] question'):
            self.assertFalse(has_bot_route(text),text)
        original='Contact mail@example.com; explain @ and ＠Bot.'
        self.start(text=original)
        self.assertEqual(json.loads(self.row('SELECT snapshot FROM tasks')['snapshot'])['question'],original)

    def test_queue_rechecks_routing_before_freezing_persisted_draft(self):
        topic=self.start();count=self.row('SELECT COUNT(*) n FROM tasks')['n']
        with self.store.transaction() as c:
            batch=self.store.batch(c,topic,'om_later')
            batch['question']='@Another-Bot answer'
            with self.assertRaisesRegex(BridgeError,'POE_BOT_MENTION_UNSUPPORTED'):
                self.store.queue(c,topic,batch)
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],count)

    def test_new_from_old_thread_creates_main_chat_card(self):
        first = self.start()
        new = self.message('/new',thread_id=first['thread_id'],root_id=first['root_id'])
        self.assertTrue(new['ok'],new)
        item = self.store.claim_delivery()
        self.assertEqual(item['reply_to'],'')
        self.assertFalse(item['reply_in_thread'])

    def test_five_files_and_sixth_failure_keep_original_batch(self):
        for i in range(5):
            result = self.message(message_type='file',content=json.dumps({'file_key':f'file_{i}','file_name':'same.unknown','file_size':30_000_000}))
            self.assertTrue(result['ok'],result)
        rejected = self.message(message_type='file',content=json.dumps({'file_key':'file_6','file_name':'six.bin','file_size':1}))
        self.assertEqual(rejected['code'],'FILE_COUNT_REJECTED')
        self.assertEqual(self.row("SELECT COUNT(*) AS n FROM daily_files WHERE state='PENDING'")['n'],5)
        self.assertEqual(self.row('SELECT SUM(declared_size) AS n FROM daily_files')['n'],150_000_000)

    def test_pending_download_blocks_question_queue(self):
        topic = self.start()
        self.message(message_type='file',content=json.dumps({'file_key':'file_a','file_name':'x.bin'}),thread_id=topic['thread_id'])
        q = self.message('analyze file',thread_id=topic['thread_id'])
        self.assertEqual(q['code'],'DRAFT_SAVED')
        batch = self.row("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'",(topic['id'],))
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'FILES_NOT_READY'):
                self.store.queue(c,topic,batch)

    def test_no_daily_turn_or_pending_quota_and_fifo_ties(self):
        topic = self.start()
        with patch('bridge.daily_store.time.time',return_value=12345):
            for i in range(55):
                result = self.message('turn ' + str(i),thread_id=topic['thread_id'])
                self.assertTrue(result['ok'],result)
        task = self.store.claim()
        self.assertEqual(task['snapshot']['question'],'first')
        self.assertEqual(self.row('SELECT COUNT(*) AS n FROM tasks')['n'],56)

    def test_restart_preserves_topic_and_frozen_snapshot(self):
        topic = self.start()
        self.store = DailyStore(self.path)
        self.service = DailyService(self.store,self.catalog,app_id='app',tenant_key='tenant')
        result = self.message('after restart',thread_id=topic['thread_id'],root_id=topic['root_id'])
        self.assertEqual(result['session_id'],topic['id'])

    def test_unknown_submission_pauses_only_topic_without_resubmit(self):
        alice, bob = self.start(), self.start('bob')
        first = self.store.claim()
        with self.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET phase='INTENT' WHERE task_id=?",(first['id'],))
        self.store.recover_execution()
        self.assertEqual(self.store.task(first['id'])['state'],'NEEDS_REVIEW')
        other = self.store.claim()
        self.assertEqual(other['snapshot']['user_id'],'bob')
        self.assertFalse(self.message('do not resend',thread_id=alice['thread_id'])['ok'])

    def test_cancel_cannot_touch_other_user_or_unknown_submission(self):
        a = self.start()
        job = self.store.claim()
        with self.assertRaisesRegex(BridgeError,'TASK_ACCESS_DENIED'):
            self.store.cancel(Scope('app','tenant','bob','chat-bob'),job['id'])
        with self.assertRaisesRegex(BridgeError,'TASK_ALREADY_STARTED'):
            self.store.cancel(Scope('app','tenant','alice','chat-alice'),job['id'])

    def test_existing_draft_blocks_new_from_another_started_topic(self):
        topic=self.start();draft=self.message('new unsent question')
        rejected=self.message('/new',thread_id=topic['thread_id'])
        self.assertEqual(rejected['code'],'FINISH_OR_CANCEL_DRAFT_FIRST')
        self.assertEqual(self.row('SELECT session_id FROM daily_pending_drafts')['session_id'],draft['session_id'])

    def test_removing_all_files_keeps_question_until_explicit_confirmation(self):
        topic=self.start()
        self.message(message_type='file',content=json.dumps({'file_key':'f','file_name':'x.bin'}),thread_id=topic['thread_id'])
        self.message('keep this question',thread_id=topic['thread_id']);self.deliver()
        batch=self.row("SELECT * FROM daily_batches WHERE state='OPEN'")
        reply=self.service.accept_card(self.callback(topic['id'],'clear',batch_id=batch['id']))
        self.assertEqual(reply['toast']['type'],'success')
        self.assertIn('仅提交已保存问题',json.dumps(reply,ensure_ascii=False))
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        reply=self.service.accept_card(self.callback(topic['id'],'submit',batch_id=batch['id']))
        self.assertEqual(reply['toast']['type'],'success')
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],2)

    def test_personal_default_changes_only_future_drafts(self):
        first=self.start();new=self.message('choose high');self.deliver()
        sid=new['session_id']
        self.service.accept_card(self.callback(sid,form={'web_search':'false','verbosity':'"high"','reasoning_effort':'"low"'}))
        self.deliver();self.service.accept_card(self.callback(sid,'default'))
        later=self.message('third topic')
        self.assertEqual(json.loads(self.row('SELECT parameters FROM daily_sessions WHERE id=?',(later['session_id'],))['parameters'])['verbosity'],'high')
        self.assertEqual(json.loads(self.row('SELECT parameters FROM daily_sessions WHERE id=?',(first['id'],))['parameters'])['verbosity'],'low')

    def test_cancel_button_cannot_cancel_another_topic(self):
        first=self.start();second=self.start(text='other');self.deliver()
        task=self.row('SELECT task_id FROM daily_jobs WHERE session_id=?',(second['id'],))['task_id']
        reply=self.service.accept_card(self.callback(first['id'],'cancel_task',task_id=task))
        self.assertEqual(reply['toast']['type'],'error')
        self.assertEqual(self.store.task(task)['state'],'QUEUED')
        reply=self.service.accept_card(self.callback(second['id'],'cancel_task',task_id=task))
        self.assertEqual(reply['toast']['type'],'success')
        self.assertEqual(self.store.task(task)['state'],'CANCELLED')

    def test_pending_card_coalesces_draft_updates_without_losing_question(self):
        first=self.message('part one');self.message('part two')
        self.assertEqual(self.row('SELECT COUNT(*) n FROM daily_cards')['n'],1)
        item=self.store.claim_delivery();self.assertIn('part one\\npart two',item['content'])
        self.assertEqual(item['session_id'],first['session_id'])

    def test_delivered_card_updates_same_message_and_invalidates_previous_nonce(self):
        first=self.message('initial');self.deliver()
        old=self.callback(first['session_id']);oldmid=old['event']['context']['open_message_id']
        self.message('extra');item=self.store.claim_delivery()
        self.assertTrue(item['purpose'].startswith('update_card:'))
        self.assertEqual(item['reply_to'],oldmid)
        self.assertEqual(self.service.accept_card(old)['toast']['type'],'error')

    def test_late_patch_receipt_queues_current_view_after_newer_callback(self):
        first=self.message('initial');self.deliver();self.message('extra')
        patch_item=self.store.claim_delivery()
        change=self.callback(first['session_id'],'model');change['event']['action']['option']='Another-Bot'
        self.assertEqual(self.service.accept_card(change)['toast']['type'],'success')
        self.service.delivered_receipt(patch_item,ThreadReceipt(patch_item['reply_to'],'chat-alice',None,None,None))
        current=self.store.claim_delivery()
        self.assertTrue(current['purpose'].startswith('update_card:'))
        self.assertEqual(json.loads(current['content'])['elements'][0]['text']['content'],'模型：Another-Bot')

    def test_inflight_first_card_replaced_with_readonly_view(self):
        first=self.message('initial');inflight=self.store.claim_delivery();self.message('extra')
        self.service.delivered_receipt(inflight,ThreadReceipt('om_old','chat-alice',None,None,None))
        self.assertEqual(self.row('SELECT state FROM daily_cards ORDER BY rowid LIMIT 1')['state'],'SUPERSEDED')
        self.assertIsNone(self.row('SELECT root_id FROM daily_sessions')['root_id'])
        self.deliver()
        self.assertNotEqual(self.row('SELECT root_id FROM daily_sessions')['root_id'],'om_old')
        old=self.row("SELECT o.content FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE d.reply_to='om_old'")
        self.assertNotIn('button',old['content'])

    def test_recovery_emits_one_original_topic_notice_without_requeue(self):
        self.start();task=self.store.claim()
        with self.store.transaction() as c:c.execute("UPDATE daily_jobs SET phase='INTENT' WHERE task_id=?",(task['id'],))
        self.store.recover_execution();self.store.recover_execution()
        self.assertEqual(self.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'],1)
        self.assertEqual(self.store.task(task['id'])['state'],'NEEDS_REVIEW')

    def test_paused_card_can_open_new_draft_without_resuming_old_task(self):
        topic=self.start();task=self.store.claim()
        with self.store.transaction() as c:c.execute("UPDATE daily_jobs SET phase='INTENT' WHERE task_id=?",(task['id'],))
        self.store.recover_execution()
        self.message('/settings',thread_id=topic['thread_id']);self.deliver()
        callback=self.callback(topic['id'],'new')
        with closing(self.store.connect()) as c:
            paused=self.store.topic(c,topic['id'],topic['scope'])
            card=dict(c.execute('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC',(topic['id'],)).fetchone())
            view=json.dumps(self.service.render(c,paused,card),ensure_ascii=False)
        self.assertIn('开始独立新话题',view)
        self.assertEqual(self.service.accept_card(callback)['toast']['type'],'success')
        self.assertEqual(self.store.task(task['id'])['state'],'NEEDS_REVIEW')
        self.assertEqual(self.row("SELECT COUNT(*) n FROM daily_sessions WHERE state='DRAFT'")['n'],1)

    def test_removed_personal_default_requires_new_configuration(self):
        scope=Scope('app','tenant','alice','chat-alice').key()
        with self.store.transaction() as c:
            c.execute('INSERT INTO daily_defaults(scope,model,parameters) VALUES(?,?,?)',(scope,'Removed-Bot','{}'))
        new=self.message('new topic')
        model=json.loads(self.row('SELECT model FROM daily_sessions WHERE id=?',(new['session_id'],))['model'])
        self.assertEqual(model['id'],'GPT-5.4-Nano')
        self.assertIn('重新选择',model['configuration_notice'])

    def use_current_catalog(self):
        self.catalog = DailyCatalog(json.loads((Path(__file__).resolve().parents[1] / 'config/models.example.json').read_text()))
        self.service = DailyService(self.store, self.catalog, app_id='app', tenant_key='tenant')

    def select_model(self, sid, mid):
        payload = self.callback(sid, 'model')
        payload['event']['action']['option'] = mid
        result = self.service.accept_card(payload)
        self.assertEqual(result['toast']['type'], 'success', result)
        return result

    def test_new_model_card_parameters_freeze_per_topic_and_followup(self):
        self.use_current_catalog()
        for mid in ('Claude-Fable-5.2', 'Claude-Opus-5.5', 'Gemini-4-Neon', 'Muse-Wonder-1.0'):
            with self.subTest(mid=mid):
                sid = self.message('synthetic question')['session_id']; self.deliver()
                card = self.select_model(sid, mid)
                expected = self.catalog.defaults(mid)
                if mid.startswith('Claude-'): expected.update(show_reasoning=False, reasoning_effort='max')
                if mid == 'Gemini-4-Neon':
                    self.assertIn('极高', json.dumps(card, ensure_ascii=False))
                    expected['thinking_level'] = 'xhigh'
                if mid == 'Muse-Wonder-1.0': self.assertIn('最低', json.dumps(card, ensure_ascii=False))
                fields = []
                for element in card['card']['data']['elements']:
                    if element['tag'] == 'form': fields = element['elements'][:-1]
                visible = {k for k,spec in self.catalog.get(mid)['parameters'].items() if not spec.get('hidden')}
                self.assertEqual({x['name'] for x in fields}, visible)
                if mid.startswith('Claude-'):
                    self.assertNotIn('显示思考', json.dumps(card, ensure_ascii=False))
                start = self.callback(sid, form={k:json.dumps(v) for k,v in expected.items() if k in visible})
                frozen = self.service.accept_card(start)
                self.assertEqual(frozen['toast']['type'], 'success'); self.deliver()
                snapshot = json.loads(self.row('SELECT snapshot FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=?', (sid,))['snapshot'])
                self.assertEqual(snapshot['parameters'], expected)
                self.assertNotIn('select_static', json.dumps(frozen))
                self.assertEqual(self.service.accept_card(start)['toast']['type'], 'error')
                self.assertEqual(self.service.accept_card(self.callback(sid, 'refresh_model'))['toast']['type'], 'error')
                topic = self.row('SELECT * FROM daily_sessions WHERE id=?', (sid,))
                self.message('next question', thread_id=topic['thread_id']); self.deliver()
                second = json.loads(self.row('SELECT snapshot FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? ORDER BY t.rowid DESC LIMIT 1', (sid,))['snapshot'])
                self.assertEqual(second['model'], snapshot['model']); self.assertEqual(second['parameters'], expected)

    def test_upgraded_old_draft_requires_explicit_refresh_preserving_batch_and_rejecting_old_nonce(self):
        mid = 'Grok-4.7'
        old = {'id':mid,'url':'https://poe.com/'+mid,'profile':'candidate','enabled':True,'parameters':{}}
        self.catalog = DailyCatalog([old]); self.service.catalog = self.catalog
        sid = self.message('keep this question')['session_id']
        self.message(message_type='file',content=json.dumps({'file_key':'resource','file_name':'keep.bin'})); self.deliver()
        before_topic = self.row('SELECT * FROM daily_sessions WHERE id=?', (sid,))
        before_batch = self.row('SELECT * FROM daily_batches WHERE session_id=?', (sid,))
        before_file = self.row('SELECT * FROM daily_files WHERE batch_id=?', (before_batch['id'],))
        old_start = self.callback(sid)
        self.use_current_catalog()
        reply = self.service.accept_card(old_start)
        self.assertEqual(reply['toast']['type'], 'error')
        self.assertIn('刷新本模型设置', json.dumps(reply, ensure_ascii=False))
        self.assertNotIn('开始话题', json.dumps(reply['card']['data'], ensure_ascii=False).replace('配置在“开始话题”后冻结。', ''))
        self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?', (sid,)), before_topic)
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'], 0)
        old_refresh = self.callback(sid, 'refresh_model')
        reply = self.service.accept_card(old_refresh)
        self.assertEqual(reply['toast']['type'], 'success')
        current = self.row('SELECT * FROM daily_sessions WHERE id=?', (sid,))
        self.assertEqual(current['state'], 'DRAFT'); self.assertEqual(current['revision'], before_topic['revision']+1)
        self.assertEqual(json.loads(current['model'])['profile'], 'grok-47-v1')
        self.assertEqual(self.row('SELECT * FROM daily_batches WHERE session_id=?', (sid,)), before_batch)
        self.assertEqual(self.row('SELECT * FROM daily_files WHERE id=?', (before_file['id'],)), before_file)
        for payload in (old_start, old_refresh): self.assertEqual(self.service.accept_card(payload)['toast']['type'], 'error')

    def test_old_active_candidate_and_queued_snapshot_are_not_upgraded(self):
        mid = 'Grok-4.6'
        self.catalog = DailyCatalog([{'id':mid,'url':'https://poe.com/'+mid,'profile':'candidate','enabled':True,'parameters':{}}])
        self.service.catalog = self.catalog
        topic = self.start(); original = self.row('SELECT * FROM tasks')
        self.use_current_catalog()
        reply = self.service.accept_card(self.callback(topic['id'], 'default'))
        self.assertEqual(reply['toast']['type'], 'error'); self.assertIn('新话题', reply['toast']['content'])
        self.message('old topic followup', thread_id=topic['thread_id'])
        self.assertEqual(self.row('SELECT * FROM tasks WHERE id=?', (original['id'],)), original)
        followup = self.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')
        self.assertEqual(json.loads(followup['snapshot'])['parameters'], {})
        self.assertEqual(json.loads(followup['snapshot'])['model']['profile'], 'candidate')

    def test_retired_drafts_keep_question_and_files_but_cannot_start_or_refresh(self):
        entries=json.loads((Path(__file__).resolve().parents[1]/'config/models.example.json').read_text())
        for i,mid in enumerate(('Gemini-3.8-Flash','Grok-4.6','muse-spark-1-1','GPT-Image-2.5-Sunburst',
                                'Gemini-Omni-1.1-Flash','Claude-Sonnet-5.5','Claude-Fable-5.1','Gemini-4-Argon','Gemini-4-Carbon')):
            user='retired-'+str(i)
            with self.subTest(mid=mid):
                old=dict(next(m for m in entries if m['id']==mid),enabled=True)
                self.catalog=DailyCatalog([old]);self.service.catalog=self.catalog
                sid=self.message('keep retired draft',user=user)['session_id']
                self.message(user=user,message_type='file',content=json.dumps({'file_key':'resource','file_name':'keep.bin'}));self.deliver()
                topic=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
                batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
                file=self.row('SELECT * FROM daily_files WHERE batch_id=?',(batch['id'],))
                self.use_current_catalog()
                reply=self.service.accept_card(self.callback(sid,operator=user))
                self.assertEqual(reply['toast']['type'],'error');self.assertIn('已下架',reply['toast']['content'])
                data=reply['card']['data']
                selector=next(a for e in data['elements'] if e['tag']=='action' for a in e['actions'] if a['tag']=='select_static')
                self.assertNotIn('initial_option',selector)
                self.assertNotIn(mid,[o['value'] for o in selector['options']])
                self.assertNotIn('刷新本模型设置',json.dumps(data,ensure_ascii=False))
                self.assertEqual(self.service.accept_card(self.callback(sid,'refresh_model',operator=user))['toast']['type'],'error')
                self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,)),topic)
                self.assertEqual(self.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
                self.assertEqual(self.row('SELECT * FROM daily_files WHERE id=?',(file['id'],)),file)
                self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
                choose=self.callback(sid,'model',operator=user);choose['event']['action']['option']='Gemini-4-Neon'
                self.assertEqual(self.service.accept_card(choose)['toast']['type'],'success')
                self.assertEqual(self.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
                self.assertEqual(self.row('SELECT * FROM daily_files WHERE id=?',(file['id'],)),file)

    def test_retired_personal_default_requires_explicit_review_and_stale_selection_is_rejected(self):
        self.use_current_catalog()
        for i,mid in enumerate(('Gemini-3.8-Flash','Grok-4.6','muse-spark-1-1','GPT-Image-2.5-Sunburst',
                                'Gemini-Omni-1.1-Flash','Claude-Sonnet-5.5','Claude-Fable-5.1','Gemini-4-Argon','Gemini-4-Carbon')):
            user='retired-'+str(i)
            scope=Scope('app','tenant',user,'chat-'+user).key()
            with self.store.transaction() as c:
                c.execute('INSERT INTO daily_defaults(scope,model,parameters) VALUES(?,?,?)',(scope,mid,'{}'))
            sid=self.message('do not silently substitute',user=user)['session_id'];self.deliver()
            topic=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
            self.assertIn('重新选择',json.loads(topic['model'])['configuration_notice'])
            self.assertEqual(self.service.accept_card(self.callback(sid,operator=user))['toast']['type'],'error')
            choose=self.callback(sid,'model',operator=user);choose['event']['action']['option']=mid
            self.assertEqual(self.service.accept_card(choose)['toast']['type'],'error')
            self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
            self.assertEqual(self.row('SELECT model FROM daily_defaults WHERE scope=?',(scope,))['model'],mid)

    def test_retired_muse_topic_preserves_parameters_and_queued_snapshot(self):
        self.use_current_catalog()
        model=dict(self.catalog.entries['muse-spark-1-1'],enabled=True)
        self.catalog=DailyCatalog([model]); self.service.catalog=self.catalog
        topic=self.start()
        original=self.row('SELECT * FROM tasks')
        snapshot=json.loads(original['snapshot'])
        self.use_current_catalog()
        self.assertEqual(self.service.accept_card(self.callback(topic['id'],'default'))['toast']['type'],'error')
        self.message('continue original Muse topic',thread_id=topic['thread_id'])
        self.assertEqual(self.row('SELECT * FROM tasks WHERE id=?',(original['id'],)),original)
        followup=json.loads(self.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot'])
        self.assertEqual(followup['model'],snapshot['model'])
        self.assertEqual(followup['parameters'],snapshot['parameters'])
        self.assertEqual(followup['model']['id'],'muse-spark-1-1')
        self.assertEqual(followup['model']['profile'],'muse-v1')

    def test_obsolete_personal_default_keeps_model_but_requires_review(self):
        self.use_current_catalog()
        scope = Scope('app','tenant','alice','chat-alice').key()
        with self.store.transaction() as c:
            c.execute('INSERT INTO daily_defaults(scope,model,parameters) VALUES(?,?,?)', (scope, 'Claude-Fable-5.2', '{}'))
        sid = self.message('do not silently start')['session_id']; self.deliver()
        topic = self.row('SELECT * FROM daily_sessions WHERE id=?', (sid,))
        self.assertEqual(json.loads(topic['model'])['id'], 'Claude-Fable-5.2')
        reply = self.service.accept_card(self.callback(sid))
        self.assertEqual(reply['toast']['type'], 'error'); self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'], 0)
        reply = self.service.accept_card(self.callback(sid, 'refresh_model'))
        self.assertEqual(reply['toast']['type'], 'success')
        self.assertNotIn('显示思考', json.dumps(reply, ensure_ascii=False))
        self.assertEqual(self.row('SELECT parameters FROM daily_defaults WHERE scope=?', (scope,))['parameters'], '{}')

    def test_hidden_reasoning_rejects_old_form_and_refresh_preserves_other_settings(self):
        self.use_current_catalog()
        for mid in ('Claude-Fable-5.2', 'Claude-Opus-5.5'):
            with self.subTest(mid=mid):
                sid = self.message('keep question')['session_id']; self.deliver()
                self.select_model(sid, mid)
                old_model = self.catalog.get(mid)
                old_model['parameters']['show_reasoning'] = {'options':[False,True],'default':False}
                previous = {'web_search':True,'reasoning_effort':'max','show_reasoning':True}
                with self.store.transaction() as c:
                    c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                              (json.dumps(old_model),json.dumps(previous),sid))
                rejected = self.service.accept_card(self.callback(sid,form={k:json.dumps(v) for k,v in previous.items()}))
                self.assertIn('刷新本模型设置',rejected['toast']['content'])
                reply = self.service.accept_card(self.callback(sid,'refresh_model'))
                self.assertNotIn('显示思考',json.dumps(reply,ensure_ascii=False))
                changed = json.loads(self.row('SELECT parameters FROM daily_sessions WHERE id=?',(sid,))['parameters'])
                self.assertEqual(changed,{**previous,'show_reasoning':False})
                rejected = self.service.accept_card(self.callback(sid,form={k:json.dumps(v) for k,v in previous.items()}))
                self.assertIn('MODEL_PARAMETERS_INVALID',rejected['toast']['content'])
                self.assertEqual(self.row('SELECT question FROM daily_batches WHERE session_id=?',(sid,))['question'],'keep question')
                self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
                self.service.accept_card(self.callback(sid,'cancel_draft'))

    def test_hidden_reasoning_does_not_rewrite_frozen_true_or_personal_defaults(self):
        self.use_current_catalog()
        for mid in ('Claude-Fable-5.2', 'Claude-Opus-5.5'):
            with self.subTest(mid=mid):
                current = self.catalog.get(mid)
                old_model = json.loads(json.dumps(current))
                old_model['parameters']['show_reasoning'] = {'options':[False,True],'default':False}
                self.service.catalog = DailyCatalog([old_model])
                sid = self.message('old question')['session_id']; self.deliver()
                self.select_model(sid,mid)
                values = {'web_search':True,'reasoning_effort':'max','show_reasoning':True}
                self.service.accept_card(self.callback(sid,form={k:json.dumps(v) for k,v in values.items()})); self.deliver()
                self.service.accept_card(self.callback(sid,'default'))
                before = self.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot']
                self.service.catalog = DailyCatalog([current])
                card = self.service.accept_card(self.callback(sid,'status'))
                self.assertNotIn('显示思考',json.dumps(card,ensure_ascii=False))
                topic = self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
                self.message('old topic followup',thread_id=topic['thread_id']); self.deliver()
                followup = json.loads(self.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot'])
                self.assertEqual(followup['parameters'],values)
                self.assertEqual(followup['model'],json.loads(before)['model'])
                future = self.message('new question')['session_id']; self.deliver()
                self.service.accept_card(self.callback(future,'refresh_model'))
                self.assertIs(json.loads(self.row('SELECT parameters FROM daily_sessions WHERE id=?',(future,))['parameters'])['show_reasoning'],False)
                self.assertIs(json.loads(self.row('SELECT parameters FROM daily_defaults')['parameters'])['show_reasoning'],True)
                self.service.accept_card(self.callback(future,'cancel_draft'))

    def test_live_migration_missing_source_creates_no_empty_database(self):
        from bridge.daily_store import migrate_live
        root=Path(self.tmp.name)/'missing'
        with self.assertRaisesRegex(BridgeError,'SOURCE_MISSING'):migrate_live(root)
        self.assertFalse((root/'.local/state.sqlite3').exists())

    def test_admin_enabled_omni_and_old_candidate_start_preserve_draft_without_external_topic(self):
        from test_daily_catalog import omni_entry
        for legacy in (False, True):
            with self.subTest(legacy=legacy):
                model=omni_entry()
                if legacy:model.update(profile='candidate',parameters={})
                self.service.catalog=DailyCatalog([model])
                user='legacy' if legacy else 'new'
                sid=self.message('preserve the video prompt',user=user)['session_id'];self.deliver()
                topic=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
                batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
                payload=self.callback(sid,operator=user)
                for _ in range(2):
                    result=self.service.accept_card(payload)
                    self.assertIn('DAILY_VIDEO_PROFILE_UNSUPPORTED' if legacy else 'DAILY_VIDEO_MIGRATION_REQUIRED',result['toast']['content'])
                    self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,)),topic)
                    self.assertEqual(self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,)),batch)
                self.assertEqual(topic['state'],'DRAFT')
                self.assertEqual(self.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='start_topic'")['n'],0)
                self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
                card=self.service.accept_card(self.callback(sid,'status',operator=user))['card']['data']
                self.assertIn('共享Poe点数',json.dumps(card,ensure_ascii=False))
                if not legacy:
                    form=next(e for e in card['elements'] if e['tag']=='form')
                    fields={e['name']:e for e in form['elements'] if e['tag']=='select_static'}
                    self.assertEqual(set(fields),{'task','resolution','aspect_ratio'})
                    self.assertEqual(json.loads(fields['task']['initial_option']),'Auto')
                    self.assertEqual(json.loads(fields['resolution']['initial_option']),'360p')
                    self.assertEqual(json.loads(fields['aspect_ratio']['initial_option']),'16:9')

    def test_omni_reference_start_requires_migration_and_preserves_remove_clear(self):
        from test_daily_catalog import omni_entry
        self.service.catalog=DailyCatalog([omni_entry()])
        sid=self.message('preserve prompt and attachment')['session_id']
        self.message(message_type='file',content=json.dumps({'file_key':'ref','file_name':'original.bin'}));self.deliver()
        batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        original=self.row('SELECT * FROM daily_files WHERE batch_id=?',(batch['id'],))
        result=self.service.accept_card(self.callback(sid))
        self.assertEqual(result['toast']['type'],'error')
        self.assertIn('DAILY_VIDEO_MIGRATION_REQUIRED',result['toast']['content'])
        self.assertEqual(self.row('SELECT * FROM daily_files WHERE id=?',(original['id'],)),original)
        self.assertEqual(self.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='start_topic'")['n'],0)
        result=self.service.accept_card(self.callback(sid,'remove',batch_id=batch['id'],file_id=original['id']))
        self.assertEqual(result['toast']['type'],'success')
        self.assertEqual(self.row('SELECT state FROM daily_files WHERE id=?',(original['id'],))['state'],'REMOVED')
        self.assertIn('DAILY_VIDEO_MIGRATION_REQUIRED',self.service.accept_card(self.callback(sid))['toast']['content'])

    def test_missing_reference_saves_valid_draft_form_without_start_or_rebinding(self):
        from test_daily_catalog import omni_entry
        self.service.catalog=DailyCatalog([omni_entry(reference=True)])
        sid=self.message('keep this question')['session_id']
        self.deliver()
        # A later preview must not become a topic root merely by saving a blocked form.
        with self.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET root_id=?,anchor_id=? WHERE id=?',('om_earlier','om_earlier',sid))
        before=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        outbox_count=self.row('SELECT COUNT(*) n FROM outbox')['n']
        values={'task':'Use references','resolution':'4K','aspect_ratio':'9:16'}
        callback=self.callback(sid,form={k:json.dumps(v) for k,v in values.items()})
        result=self.service.accept_card(callback)
        self.assertEqual(result['toast']['type'],'error',result)
        self.assertIn('需要本题附件',result['toast']['content'])
        self.assertIn('参数已保存',result['toast']['content'])
        saved=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        self.assertEqual(json.loads(saved['parameters']),values)
        self.assertEqual(saved['revision'],before['revision']+1)
        for key in set(before)-{'parameters','revision'}:self.assertEqual(saved[key],before[key],key)
        self.assertEqual(self.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
        self.assertEqual(self.row('SELECT COUNT(*) n FROM outbox')['n'],outbox_count)
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
        self.assertEqual(self.row('SELECT COUNT(*) n FROM daily_jobs')['n'],0)
        self.assertEqual(self.service.accept_card(callback)['toast']['type'],'error')
        self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,)),saved)
        for action in ('status','clear','status'):
            result=self.service.accept_card(self.callback(sid,action,batch_id=batch['id']))
            self.assertEqual(result['toast']['type'],'success',result)
            form=next(e for e in result['card']['data']['elements'] if e['tag']=='form')
            self.assertEqual({e['name']:json.loads(e['initial_option']) for e in form['elements']
                              if e['tag']=='select_static'},values)
        self.assertEqual(self.row('SELECT question FROM daily_batches WHERE id=?',(batch['id'],))['question'],batch['question'])

    def test_omni_reference_notice_precedes_start_and_counts_only_retained_current_files(self):
        from test_daily_catalog import omni_entry
        self.service.catalog=DailyCatalog([omni_entry()])
        old=self.message('old draft')['session_id']
        self.message(message_type='file',content=json.dumps({'file_key':'old','file_name':'old.bin'}));self.deliver()
        self.service.accept_card(self.callback(old,'cancel_draft'))
        sid=self.message('current draft')['session_id']
        self.message(message_type='file',content=json.dumps({'file_key':'current','file_name':'current.bin'}));self.deliver()
        bob=self.message('another member',user='bob')['session_id']
        self.message(user='bob',message_type='image',content=json.dumps({'image_key':'bob_image'}));self.deliver()
        result=self.service.accept_card(self.callback(sid,'status'))
        elements=result['card']['data']['elements']
        warning=next(i for i,e in enumerate(elements) if '此草稿有1份参考附件' in json.dumps(e,ensure_ascii=False))
        start=next(i for i,e in enumerate(elements) if e['tag']=='form')
        self.assertLess(warning,start)
        self.assertIn('清空本题文件',json.dumps(elements[warning],ensure_ascii=False))
        batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        self.service.accept_card(self.callback(sid,'clear',batch_id=batch['id']))
        cleared=self.service.accept_card(self.callback(sid,'status'))
        self.assertNotIn('份参考附件',json.dumps(cleared,ensure_ascii=False))
        with patch('bridge.daily_video_results.require_generation_ready') as ready:
            result=self.service.accept_card(self.callback(sid))
            self.assertEqual(result['toast']['type'],'success',result)
            ready.assert_called_once()
        self.assertEqual(self.row('SELECT state FROM daily_sessions WHERE id=?',(sid,))['state'],'STARTING')
        self.assertEqual(self.row('SELECT state FROM daily_sessions WHERE id=?',(bob,))['state'],'DRAFT')

    def test_omni_reference_rejection_never_saves_invalid_or_unauthenticated_form(self):
        from test_daily_catalog import omni_entry
        self.service.catalog=DailyCatalog([omni_entry()])
        sid=self.message('private draft')['session_id']
        self.message(message_type='file',content=json.dumps({'file_key':'ref','file_name':'keep.bin'}));self.deliver()
        before=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        valid={'task':'"Auto"','resolution':'"4K"','aspect_ratio':'"16:9"'}
        invalid=[self.callback(sid,form={**valid,'resolution':'"8K"'}),
                 self.callback(sid,form={**valid,'resolution':'not-json'}),
                 self.callback(sid,form={'resolution':'"4K"'}),
                 self.callback(sid,operator='bob',form=valid)]
        wrong_nonce=self.callback(sid,form=valid)
        wrong_nonce['event']['action']['value']['nonce']='wrong'
        invalid.append(wrong_nonce)
        for payload in invalid:
            with self.subTest(action=payload['event']['action']):
                reply=self.service.accept_card(payload)
                self.assertEqual(reply['toast']['type'],'error')
                self.assertNotIn('card',reply)
                self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,)),before)
        stale=self.callback(sid,form=valid)
        self.message('additional text');self.deliver()
        current=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        self.assertEqual(self.service.accept_card(stale)['toast']['type'],'error')
        self.assertEqual(self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,)),current)
        self.assertEqual(self.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='start_topic'")['n'],0)

    def test_omni_catalog_refresh_preserves_saved_parameters_and_image_then_freezes_on_start(self):
        from test_daily_catalog import omni_entry
        self.service.catalog=DailyCatalog([omni_entry()])
        sid=self.message('keep actual request')['session_id']
        self.message(message_type='image',content=json.dumps({'image_key':'img_reference'}));self.deliver()
        values={'task':'Auto','resolution':'4K','aspect_ratio':'9:16'}
        with self.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET parameters=? WHERE id=?',(json.dumps(values),sid))
        batch=self.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        image=self.row('SELECT * FROM daily_files WHERE batch_id=?',(batch['id'],))
        self.service.catalog=DailyCatalog([omni_entry(reference=True)])
        blocked=self.service.accept_card(self.callback(sid))
        self.assertEqual(blocked['toast']['type'],'error')
        self.assertEqual(self.row('SELECT state FROM daily_sessions WHERE id=?',(sid,))['state'],'DRAFT')
        refreshed=self.service.accept_card(self.callback(sid,'refresh_model'))
        self.assertEqual(refreshed['toast']['type'],'success')
        self.assertEqual(json.loads(self.row('SELECT parameters FROM daily_sessions WHERE id=?',(sid,))['parameters']),values)
        self.assertEqual(self.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
        self.assertEqual(self.row('SELECT * FROM daily_files WHERE id=?',(image['id'],)),image)
        with patch('bridge.daily_video_results.require_generation_ready'):
            result=self.service.accept_card(self.callback(sid))
        self.assertEqual(result['toast']['type'],'success',result)
        self.assertEqual(self.row('SELECT state FROM daily_sessions WHERE id=?',(sid,))['state'],'STARTING')
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
        self.assertIn('FROZEN',self.service.accept_card(self.callback(sid,'refresh_model'))['toast']['content'])

    def test_old_dispatched_omni_topic_receipt_is_known_but_generation_stays_paused(self):
        from test_daily_catalog import omni_entry
        sid=self.message('do not generate')['session_id'];self.deliver()
        result=self.service.accept_card(self.callback(sid));self.assertEqual(result['toast']['type'],'success')
        item=self.store.claim_delivery();self.assertEqual(item['purpose'],'start_topic')
        # Simulate a persisted old start which was already dispatched. Its exact
        # receipt must not roll back to UNKNOWN merely because queueing is gated.
        model=omni_entry()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                (json.dumps(model),json.dumps({k:v['default'] for k,v in model['parameters'].items()}),sid))
        self.service.delivered_receipt(item,ThreadReceipt('om_known',item['chat_id'],'omt_known',item['reply_to'],item['reply_to']))
        topic=self.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))
        self.assertEqual(topic['state'],'REVIEW');self.assertEqual(topic['thread_id'],'omt_known')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(item['id'],))['state'],'SENT')
        self.assertEqual(self.row('SELECT state,question FROM daily_batches WHERE session_id=?',(sid,)),
                         {'state':'OPEN','question':'do not generate'})
        self.assertEqual(self.row('SELECT COUNT(*) n FROM tasks')['n'],0)
