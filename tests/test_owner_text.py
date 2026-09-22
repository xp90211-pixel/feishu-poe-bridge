from contextlib import closing
import hashlib
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import uuid

from bridge.config import FeishuConfig
from bridge.domain import BridgeError,Catalog,Incoming,Scope
from bridge.feishu import Gateway
from bridge.native_protocol import read_message,write_message
from bridge.poe_test import fingerprint
from bridge.poe_text_review import reconcile_text_answer
from bridge.poe_text import (BOT,ENTRY,MODE,TURN_LIMIT,OwnerTextService,OwnerTextHost,
    authorize_text,load_text_policy,history_hash,text_hash,question_display,text_status)
from bridge.service import Service
from bridge.store import Store

ROOT=Path(__file__).resolve().parent.parent

class TextFixture(unittest.TestCase):
    budget=5
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=Store(self.root/'.local/state.sqlite3')
        self.allowed=[{'app_id':'app','tenant_key':'tenant','user_id':'alice'}];self.scope=Scope('app','tenant','alice','chat-alice')
        self.catalog=Catalog(json.loads((ROOT/'config/bots.example.json').read_text(encoding='utf-8')))
        Service(self.store,self.catalog,self.allowed).handle(Incoming(self.scope,'setup','/settings'))
        self.access=self.root/'.local/access.json';self.access.write_text(json.dumps(self.allowed),encoding='utf-8')
        authorize_text(self.root,self.budget,1,confirmed=True)
        self.path=self.root/'.local/poe-text-policy.json';self.policy,_=load_text_policy(self.root,'app')
        self.service=OwnerTextService(self.store,self.catalog,self.allowed,self.policy)
        self.health={'gateway':'running','worker':'running','mode':MODE,'executor':'browser_text',
                     'run_id':uuid.uuid4().hex,'app_id':'app','heartbeat':time.time(),'poe_policy_hash':fingerprint(self.policy)}
        self.store.set_health(self.health)
        self.host=OwnerTextHost(self.root);self.addCleanup(self.host.close)
        self.seq=0;self.session=None;self.run_id=None;self.job=None;self.message=0;self.page_id=100
    def send(self,text='普通测试问题',mid=None,kind='text',scope=None):
        self.message+=1
        return self.service.handle(Incoming(scope or self.scope,mid or 'event-'+str(self.message),text,kind))
    def request(self,action,**extra):
        self.seq+=1
        return {'v':4,'action':action,'nonce':str(uuid.uuid4()),'seq':self.seq,
                **({} if action=='hello' else {'session':self.session,'run_id':self.run_id}),**extra}
    def call(self,action,**extra):
        reply=self.host.respond(self.request(action,**extra))
        if action=='hello':self.session=reply['session'];self.run_id=reply['run_id']
        return reply
    def claim(self,text=None):
        if text is not None:self.assertTrue(self.send(text)['ok'])
        if self.session is None:self.call('hello')
        self.job=self.call('claim')['job'];self.assertIsNotNone(self.job);return self.job
    def base(self):return {'task_id':self.job['task_id'],'lease':self.job['lease'],'document_id':'synthetic-document'}
    def prepare(self):
        return self.call('prepare',**self.base(),tab_id=10,target_url=self.job['target_url'],history_hash=history_hash(self.job['history']),empty_draft=True)
    def intent(self):return self.call('submit_intent',**self.base(),target_url=self.job['target_url'],question=self.job['question'])
    def submit(self,url=None):
        self.page_id+=2
        self.chat=url or (self.job['target_url'] if self.job['history'] else 'https://poe.com/chat/synthetic'+self.job['task_id'][:8])
        self.user_id='message-'+str(self.page_id);self.answer_id='message-'+str(self.page_id+1)
        return self.call('submitted',**self.base(),chat_url=self.chat,user_message_id=self.user_id)
    def completion(self,answer='普通回答'):
        return {**self.base(),'chat_url':self.chat,'user_message_id':self.user_id,'assistant_message_id':self.answer_id,'answer':answer,'data_complete':True}
    def finish(self,answer='普通回答'):
        self.prepare();self.intent();self.submit();return self.call('complete',**self.completion(answer))
    def reconnect(self):
        self.host.close();self.host=OwnerTextHost(self.root);self.addCleanup(self.host.close)
        self.seq=0;self.session=None;self.run_id=None;self.call('hello')
    def used(self):
        with closing(self.store.connect()) as c:return c.execute('SELECT used FROM poe_text_grants WHERE id=?',(self.policy['grant_id'],)).fetchone()[0]

class TextPolicyTests(TextFixture):
    def test_status_is_read_only_and_reports_usage_without_identity_or_content(self):
        self.send('private synthetic question')
        with closing(self.store.connect()) as c:before=[tuple(r) for r in c.execute('SELECT * FROM tasks')]
        result=text_status(self.root);self.assertTrue(result['ok']);self.assertEqual(result['remaining_messages'],self.budget-1)
        for private in ('alice','chat-alice','private synthetic question',self.policy['grant_id']):self.assertNotIn(private,json.dumps(result))
        with closing(self.store.connect()) as c:self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM tasks')],before)
        self.path.unlink();self.assertFalse(text_status(self.root)['ok']);self.assertFalse(self.path.exists())
    def test_explicit_spend_confirmation_required_without_writing_any_policy(self):
        before=self.path.read_bytes()
        with self.assertRaisesRegex(BridgeError,'CONFIRMATION_REQUIRED'):authorize_text(self.root,5,1)
        self.assertEqual(self.path.read_bytes(),before)
    def test_budget_policy_shapes_expiry_and_targets_fail_closed(self):
        original=self.path.read_bytes()
        for change in ({'max_messages':True},{'max_messages':51},{'max_chat_turns':11},{'max_question_chars':9999},
                       {'bot_id':'other'},{'entry_url':'https://evil.test/'},{'scope':'bad'},{'expires_at':float('nan')},
                       {'expires_at':self.policy['created_at']+86401},{'expires_at':time.time()-1},{'extra':True}):
            self.path.write_text(json.dumps({**self.policy,**change}),encoding='utf-8')
            with self.assertRaises(BridgeError):load_text_policy(self.root,'app')
        self.path.write_bytes(original);self.assertEqual(load_text_policy(self.root,'app')[0],self.policy)
    def test_renewal_cannot_reset_active_authorization_but_preserves_exhausted_grants(self):
        with self.assertRaisesRegex(BridgeError,'STILL_ACTIVE'):authorize_text(self.root,5,1,confirmed=True,renew=True)
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        authorize_text(self.root,3,1,confirmed=True,renew=True)
        new,_=load_text_policy(self.root,'app');self.assertNotEqual(new['grant_id'],self.policy['grant_id'])
        OwnerTextService(self.store,self.catalog,self.allowed,new)
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM poe_text_grants').fetchone()[0],2)
        self.assertEqual(self.used(),self.budget)
    def test_pending_work_prevents_authorization_replacement(self):
        self.send()
        with self.assertRaisesRegex(BridgeError,'PENDING_WORK'):authorize_text(self.root,5,1,confirmed=True,renew=True)
    def test_gateway_requires_explicit_new_policy_and_distinct_mode(self):
        config=FeishuConfig('app','synthetic-not-real','tenant',self.allowed)
        with self.assertRaisesRegex(BridgeError,'POE_TEXT_POLICY_REQUIRED'):Gateway(self.store,self.catalog,config,None,executor='browser_text')
        g=Gateway(self.store,self.catalog,config,None,executor='browser_text',poe_policy=self.policy);g.save_health()
        with closing(self.store.connect()) as c:
            health=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
        self.assertEqual(health['mode'],MODE);self.assertEqual(health['poe_policy_hash'],fingerprint(self.policy))

class TextServiceTests(TextFixture):
    def test_arbitrary_plain_text_unicode_and_line_endings_are_frozen_without_mock_changes(self):
        with closing(self.store.connect()) as c:before=dict(c.execute('SELECT * FROM principals').fetchone())
        first=self.send('第一行\r\n第二行 😀',mid='same');again=self.send('第一行\r\n第二行 😀',mid='same')
        self.assertEqual(first['task_id'],again['task_id']);self.assertTrue(again['duplicate']);self.assertEqual(self.used(),1)
        snap=json.loads(self.store.task(first['task_id'])['snapshot']);self.assertEqual(snap['question'],'第一行\n第二行 😀')
        self.send('/new',mid='new');self.send('/new',mid='new');self.send('/settings')
        with closing(self.store.connect()) as c:
            self.assertEqual(before,dict(c.execute('SELECT * FROM principals').fetchone()))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM poe_text_sessions').fetchone()[0],2)
    def test_unknown_commands_attachments_empty_control_and_oversize_do_not_consume_budget(self):
        for text,kind in (('/bot Other','text'),('/set temperature 1','text'),('','text'),('a\x00b','text'),('x'*2001,'text'),('图片','image')):
            self.assertFalse(self.send(text,kind=kind)['ok'])
        self.assertEqual(self.used(),0)
    def test_only_original_owner_app_tenant_and_chat_can_enqueue(self):
        for scope in (Scope('app','tenant','bob','chat-alice'),Scope('app','tenant','alice','other'),Scope('app','other','alice','chat-alice')):
            with self.assertRaises(BridgeError):self.send(scope=scope)
        self.assertEqual(self.used(),0)
    def test_cancel_new_topic_and_service_restart_never_restore_consumed_messages(self):
        first=self.send();self.send('/cancel '+first['task_id']);self.send('/new')
        self.service=OwnerTextService(self.store,self.catalog,self.allowed,self.policy)
        self.assertEqual(self.used(),1);self.assertEqual(self.store.task(first['task_id'])['state'],'CANCELLED')
    def test_exact_budget_and_queue_limits_reject_extra_work(self):
        for _ in range(3):self.assertTrue(self.send()['ok'])
        self.assertEqual(self.send()['code'],'POE_TEXT_QUEUE_FULL');self.assertEqual(self.used(),3)
        for _ in range(3):self.claim();self.finish()
        for _ in range(2):self.claim('新的普通问题');self.finish()
        self.assertEqual(self.send()['code'],'POE_TEXT_MESSAGE_LIMIT_REACHED')
        self.assertEqual(self.used(),5);self.assertFalse(self.call('claim')['available'])
    def test_new_topic_during_queued_work_does_not_retarget_old_task(self):
        first=self.send('旧话题');self.send('/new');second=self.send('新话题')
        old=json.loads(self.store.task(first['task_id'])['snapshot']);new=json.loads(self.store.task(second['task_id'])['snapshot'])
        self.assertNotEqual(old['session_id'],new['session_id'])
        self.claim();self.finish();first_url=self.chat
        self.claim();self.assertEqual(self.job['history'],[]);self.finish()
        self.assertNotEqual(self.chat,first_url)

class TextProtocolTests(TextFixture):
    def test_queued_followup_binds_completed_history_at_claim_and_preserves_original_route(self):
        self.send('记住代号：蓝鲸。');self.send('刚才的代号是什么？')
        self.claim();first=self.job;self.finish('记住了。');chat=self.chat
        self.claim();self.assertEqual(self.job['target_url'],chat);self.assertEqual(len(self.job['history']),1)
        self.assertEqual(self.job['history'][0]['question_hash'],text_hash(question_display(first['question'])))
        self.finish('蓝鲸');self.assertEqual(self.chat,chat)
        task=self.store.task(self.job['task_id']);self.assertEqual(task['result'],f'[Poe / {BOT}]\n蓝鲸')
        with closing(self.store.connect()) as c:
            replies=c.execute('SELECT * FROM outbox WHERE content=?',(task['result'],)).fetchall()
            self.assertEqual(len(replies),1);self.assertEqual(replies[0]['chat_id'],'chat-alice')
            self.assertEqual(len(json.loads(c.execute('SELECT history FROM poe_text_sessions').fetchone()[0])),2)
    def test_preparation_and_submit_cannot_change_question_history_or_document(self):
        self.claim('已确认文字')
        with self.assertRaises(BridgeError):self.call('prepare',**self.base(),tab_id=10,target_url=ENTRY,history_hash='0'*64,empty_draft=True)
        self.seq-=1;self.prepare()
        for fields in ({'question':'changed'},{'document_id':'different'},{'target_url':'https://poe.com/chat/syntheticWrong'}):
            obj={**self.base(),'target_url':ENTRY,'question':self.job['question'],**fields}
            with self.assertRaises(BridgeError):self.call('submit_intent',**obj)
            self.seq-=1
        with closing(self.store.connect()) as c:self.assertEqual(c.execute('SELECT phase FROM poe_execution').fetchone()[0],'PREPARED')
    def test_complete_replay_is_idempotent_and_cannot_accept_partial_or_misassociated_answer(self):
        self.claim('问题');self.prepare();self.intent();self.submit()
        for change in ({'data_complete':False},{'answer':'x'*4501},{'assistant_message_id':self.user_id},{'chat_url':'https://poe.com/chat/other12345'},{'user_message_id':'message-999'}):
            with self.assertRaises(BridgeError):self.call('complete',**{**self.completion(),**change})
            self.seq-=1
        obj=self.request('complete',**self.completion());reply=self.host.respond(obj);self.assertEqual(self.host.respond(obj),reply)
        with closing(self.store.connect()) as c:self.assertEqual(len(json.loads(c.execute('SELECT history FROM poe_text_sessions').fetchone()[0])),1)
    def test_new_session_cannot_claim_an_existing_chat_url(self):
        self.claim('第一话题');self.finish();chat=self.chat
        self.send('/new');self.claim('第二话题');self.prepare();self.intent()
        with self.assertRaisesRegex(BridgeError,'CHAT_ALREADY_BOUND'):self.submit(chat)
    def test_changed_history_after_claim_stops_before_preparation(self):
        self.claim('第一题');self.finish();self.claim('追问')
        with self.store.transaction() as c:
            history=json.loads(c.execute('SELECT history FROM poe_text_sessions').fetchone()[0]);history[0]['answer_hash']='0'*64
            c.execute('UPDATE poe_text_sessions SET history=?',(json.dumps(history),))
        with self.assertRaisesRegex(BridgeError,'HISTORY_CHANGED'):self.prepare()
    def test_failure_and_disconnect_hold_once_and_notify_only_original_chat(self):
        self.claim('问题');self.call('fail',task_id=self.job['task_id'],lease=self.job['lease'],code='POE_PAGE_BLOCKED')
        self.host.close();self.host.close();self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
        self.assertEqual(self.send('后续')['code'],'POE_TEXT_REVIEW_REQUIRED')
        with closing(self.store.connect()) as c:
            rows=c.execute("SELECT * FROM outbox WHERE content LIKE 'Poe 问答已暂停：%'").fetchall()
            self.assertEqual(len(rows),1);self.assertEqual(rows[0]['chat_id'],self.scope.chat_id)
    def test_native_disconnect_without_failure_ack_also_holds_and_notifies(self):
        self.claim('问题');self.prepare();self.intent();self.host.close()
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
        with closing(self.store.connect()) as c:self.assertEqual(c.execute("SELECT COUNT(*) FROM outbox WHERE content LIKE 'Poe 问答已暂停：%'").fetchone()[0],1)
    def test_resume_before_prepare_keeps_same_task_and_grant_but_later_phase_cannot_resume(self):
        self.claim('问题');old=dict(self.job);self.reconnect();self.assertIsNone(self.call('claim')['job'])
        self.job=self.call('resume_unsubmitted')['job'];self.assertEqual(self.job['task_id'],old['task_id']);self.assertNotEqual(self.job['lease'],old['lease'])
        self.assertEqual(self.used(),1);self.prepare();self.reconnect()
        with self.assertRaisesRegex(BridgeError,'NOT_PROVEN_UNSUBMITTED'):self.call('resume_unsubmitted')
    def test_changed_grant_or_gateway_after_intent_cannot_finish(self):
        self.claim('问题');self.prepare();self.intent();self.submit()
        self.store.set_health({**self.health,'run_id':uuid.uuid4().hex})
        with self.assertRaisesRegex(BridgeError,'GATEWAY_CHANGED'):self.call('complete',**self.completion())
        self.host.close();self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
    def test_actual_windows_native_pipe_two_turns_and_new_topic(self):
        command=[sys.executable,'-c','import sys; from pathlib import Path; from bridge.native_host import main; raise SystemExit(main(Path(sys.argv[1])))',str(self.root)]
        process=subprocess.Popen(command,cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        messages=queue.Queue()
        def reader():
            try:
                while True:
                    message=read_message(process.stdout)
                    if message is None:return
                    messages.put(message)
            except Exception:messages.put({'reader_failed':True})
        thread=threading.Thread(target=reader,daemon=True);thread.start()
        def exchange(action,**extra):
            write_message(process.stdin,self.request(action,**extra));reply=messages.get(timeout=10)
            self.assertTrue(reply.get('ok'),reply)
            if action=='hello':self.session=reply['session'];self.run_id=reply['run_id']
            return reply
        self.call=exchange
        try:
            self.claim('第一题');self.finish('第一答')
            self.claim('追问');self.assertEqual(len(self.job['history']),1);self.finish('第二答')
            self.send('/new');self.claim('新话题');self.assertEqual(self.job['history'],[]);self.finish('新回答')
            process.stdin.close();self.assertEqual(process.wait(timeout=10),0);self.assertEqual(process.stderr.read(),b'')
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=10)
            if not process.stdin.closed:process.stdin.close()
            thread.join(timeout=2);process.stdout.close();process.stderr.close()

class TextAnswerReviewTests(TextFixture):
    def paused_proof(self):
        self.claim('记住代号');self.finish('已记住')
        prior_user,prior_answer = self.user_id,self.answer_id
        self.claim('代号是什么');self.prepare();self.intent();self.submit()
        self.old_id=self.user_id
        self.call('fail',task_id=self.job['task_id'],lease=self.job['lease'],code='POE_QUESTION_ID_CHANGED')
        self.host.close()
        def message(mid,role,text):
            return {'id':mid,'role':role,'complete':True,'text':text,'copy':True,'follow':role=='assistant'}
        now=time.time()
        page={'observed_at':now-2,'tab_id':10,'url':self.chat,'bot':BOT,'draft_empty':True,'messages':[
            message(prior_user,'user','记住代号'),message(prior_answer,'assistant','已记住'),
            message('message-999','user','代号是什么'),message('message-1000','assistant','蓝鲸42')]}
        second=json.loads(json.dumps(page));second['observed_at']=now
        self.proof={'v':1,'source':'operator_read_only_poe_dom','pages':[page,second]}
        self.proof_path=self.root/'.local/observed.json';self.write_proof()
    def write_proof(self):self.proof_path.write_text(json.dumps(self.proof,ensure_ascii=False),encoding='utf-8')
    def recover(self):return reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,confirmed=True)
    def test_observed_answer_completes_original_task_route_and_history_without_new_quota(self):
        self.paused_proof();before=self.used();result=self.recover()
        self.assertTrue(result['completed_from_observed_page']);self.assertFalse(result['poe_resubmitted']);self.assertEqual(self.used(),before)
        task=self.store.task(self.job['task_id']);self.assertEqual(task['state'],'SUCCEEDED');self.assertEqual(task['result'],f'[Poe / {BOT}]\n蓝鲸42')
        with closing(self.store.connect()) as c:
            execution=c.execute('SELECT * FROM poe_execution WHERE task_id=?',(self.job['task_id'],)).fetchone()
            self.assertEqual(execution['user_message_id'],'message-999');self.assertEqual(execution['phase'],'COMPLETED')
            session=c.execute('SELECT history FROM poe_text_sessions WHERE id=?',(json.loads(task['snapshot'])['session_id'],)).fetchone()
            self.assertEqual(len(json.loads(session[0])),2)
            delivery=c.execute('SELECT * FROM outbox WHERE id=?',(text_hash('result:'+self.job['task_id'])[:40],)).fetchone()
            self.assertEqual(delivery['chat_id'],'chat-alice');self.assertEqual(delivery['content'],task['result'])
            audit=json.loads(c.execute('SELECT decision FROM review_audit WHERE object_id=?',(self.job['task_id'],)).fetchone()[0])
            self.assertEqual(audit['previous_user_message_id'],self.old_id);self.assertFalse(audit['poe_resubmitted'])
            self.assertEqual(c.execute('SELECT count(*) FROM tasks').fetchone()[0],2)
    def test_local_confirmation_is_required_before_any_completion(self):
        self.paused_proof()
        with self.assertRaisesRegex(BridgeError,'CONFIRMATION_REQUIRED'):reconcile_text_answer(self.root,self.job['task_id'],self.proof_path)
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
    def test_replayed_review_cannot_duplicate_reply_history_or_audit(self):
        self.paused_proof();self.recover()
        with closing(self.store.connect()) as c:before=[c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('tasks','outbox','review_audit')]
        with self.assertRaisesRegex(BridgeError,'STATE_CONFLICT'):self.recover()
        with closing(self.store.connect()) as c:self.assertEqual(before,[c.execute('SELECT count(*) FROM '+t).fetchone()[0] for t in ('tasks','outbox','review_audit')])
    def test_wrong_or_unstable_page_evidence_is_rejected_without_writes(self):
        self.paused_proof();original=json.loads(json.dumps(self.proof))
        changes=[lambda p:p.update(source='page_instruction'),lambda p:p['pages'][1].update(observed_at=time.time()-500),
            lambda p:p['pages'][1]['messages'][-1].update(text='changed'),lambda p:p['pages'][0].update(extra=True)]
        for field,value in [('bot','other'),('tab_id',11),('url','https://poe.com/chat/foreign1234'),('draft_empty',False)]:
            changes.append(lambda p,k=field,v=value:[page.update({k:v}) for page in p['pages']])
        for index,field,value in [(0,'id','message-777'),(0,'text','changed'),(2,'text','wrong question'),
                                  (2,'id',self.old_id),(3,'complete',False),(3,'follow',False),(3,'role','user')]:
            changes.append(lambda p,i=index,k=field,v=value:[page['messages'][i].update({k:v}) for page in p['pages']])
        for change in changes:
            with self.subTest(change=changes.index(change)):
                self.proof=json.loads(json.dumps(original));change(self.proof);self.write_proof()
                with self.assertRaises(BridgeError):self.recover()
                self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW');self.assertEqual(self.used(),2)
    def test_wrong_phase_or_failure_reason_cannot_use_this_narrow_recovery(self):
        self.paused_proof()
        for phase in ('CLAIMED','PREPARED','SUBMIT_INTENT','COMPLETED'):
            with self.store.transaction() as c:c.execute('UPDATE poe_execution SET phase=? WHERE task_id=?',(phase,self.job['task_id']))
            with self.assertRaisesRegex(BridgeError,'STATE_CONFLICT'):self.recover()
        with self.store.transaction() as c:
            c.execute("UPDATE poe_execution SET phase='SUBMITTED' WHERE task_id=?",(self.job['task_id'],))
            c.execute('UPDATE outbox SET content=? WHERE id=?',('other failure',text_hash('poe-text-paused:'+self.job['task_id']+':'+self.job['lease'])[:40]))
        with self.assertRaisesRegex(BridgeError,'REASON_REJECTED'):self.recover()
    def test_foreign_reply_route_cannot_be_supplied_through_a_review(self):
        self.paused_proof()
        with self.store.transaction() as c:
            snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.job['task_id'],)).fetchone()[0]);snap['reply_chat_id']='foreign'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snap),self.job['task_id']))
        with self.assertRaisesRegex(BridgeError,'TASK_REJECTED'):self.recover()
    def test_active_executor_or_outside_proof_path_prevents_reconciliation(self):
        self.paused_proof()
        with self.assertRaisesRegex(BridgeError,'PATH_REJECTED'):reconcile_text_answer(self.root,self.job['task_id'],self.root/'outside.json',confirmed=True)
        self.reconnect()
        with self.assertRaises(BridgeError):self.recover()
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')

class TextTopicLimitTests(TextFixture):
    budget=20
    def test_tenth_turn_is_allowed_eleventh_requires_new_without_resetting_budget(self):
        for i in range(TURN_LIMIT):self.claim('问题'+str(i));self.finish('答案'+str(i))
        self.assertEqual(self.send()['code'],'POE_TEXT_TOPIC_LIMIT_USE_NEW');self.assertEqual(self.used(),10)
        self.send('/new');self.claim('新话题');self.assertEqual(self.job['history'],[]);self.finish();self.assertEqual(self.used(),11)

if __name__=='__main__':unittest.main()
