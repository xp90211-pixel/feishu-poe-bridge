from contextlib import closing
import hashlib
import io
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
from bridge.poe_test import BOT,ENTRY,QUESTION,MODE,PoeTestService,PoeTextHost,load_policy,fingerprint
from bridge.service import Service
from bridge.store import Store

ROOT=Path(__file__).resolve().parent.parent

class PoeFixture(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.store=Store(self.root/'.local/state.sqlite3')
        self.allowed=[{'app_id':'app','tenant_key':'tenant','user_id':'alice'}]
        self.scope=Scope('app','tenant','alice','chat-alice')
        self.catalog=Catalog(json.loads((ROOT/'config/bots.example.json').read_text(encoding='utf-8')))
        Service(self.store,self.catalog,self.allowed).handle(Incoming(self.scope,'setup','/settings'))
        self.access=self.root/'.local/access.json';self.access.write_text(json.dumps(self.allowed),encoding='utf-8')
        self.policy={'v':1,'grant_id':uuid.uuid4().hex,'scope':self.scope.key(),'bot_id':BOT,'entry_url':ENTRY,
                     'question':QUESTION,'max_tasks':1,'expires_at':time.time()+3600,
                     'access_sha256':hashlib.sha256(self.access.read_bytes()).hexdigest()}
        self.policy_path=self.root/'.local/poe-test-policy.json';self.write_policy()
        self.service=PoeTestService(self.store,self.catalog,self.allowed,self.policy)
        self.health={'gateway':'running','worker':'running','mode':MODE,'executor':'browser_poe',
                     'run_id':uuid.uuid4().hex,'app_id':'app','heartbeat':time.time(),'poe_policy_hash':fingerprint(self.policy)}
        self.store.set_health(self.health)
        self.host=PoeTextHost(self.root);self.addCleanup(self.host.close)
        self.seq=0;self.session=None;self.run_id=None;self.job=None

    def write_policy(self):
        self.policy_path.write_text(json.dumps(self.policy),encoding='utf-8')
    def send(self,text=QUESTION,mid='question'):
        return self.service.handle(Incoming(self.scope,mid,text))
    def request(self,action,**extra):
        self.seq+=1
        return {'v':3,'action':action,'nonce':str(uuid.uuid4()),'seq':self.seq,
                **({} if action=='hello' else {'session':self.session,'run_id':self.run_id}),**extra}
    def call(self,action,**extra):
        r=self.host.respond(self.request(action,**extra))
        if action=='hello':self.session=r['session'];self.run_id=r['run_id']
        return r
    def claim(self):
        self.send();self.call('hello');self.job=self.call('claim')['job'];return self.job
    def base(self):return {'task_id':self.job['task_id'],'lease':self.job['lease'],'document_id':'synthetic-document'}
    def prepare(self):return self.call('prepare',**self.base(),tab_id=10,entry_url=ENTRY,empty_chat=True,empty_draft=True)
    def intent(self):return self.call('submit_intent',**self.base(),entry_url=ENTRY,question=QUESTION)
    def submitted(self):return self.call('submitted',**self.base(),chat_url='https://poe.com/chat/synthetic1234',user_message_id='message-101')
    def complete_fields(self):return {**self.base(),'chat_url':'https://poe.com/chat/synthetic1234','user_message_id':'message-101',
                                    'assistant_message_id':'message-102','answer':'八','data_complete':True}
    def phase(self):
        with closing(self.store.connect()) as c:
            row=c.execute('SELECT phase FROM poe_execution WHERE task_id=?',(self.job['task_id'],)).fetchone()
            return row[0] if row else None
    def reconnect(self):
        self.host.close();self.host=PoeTextHost(self.root);self.addCleanup(self.host.close)
        self.seq=0;self.session=None;self.run_id=None;self.call('hello')

class PoePolicyTests(PoeFixture):
    def test_only_one_exact_question_and_dedup_without_changing_saved_settings(self):
        with closing(self.store.connect()) as c:before=dict(c.execute('SELECT * FROM principals').fetchone())
        for value in ('hello','/bot mock-b','/set response_style "short"','/new'):
            self.assertFalse(self.send(value,'reject-'+value)['ok'])
        first=self.send();duplicate=self.send();self.assertEqual(first['task_id'],duplicate['task_id'])
        self.assertTrue(duplicate['duplicate']);self.assertEqual(self.send(mid='again')['code'],'POE_TEST_GRANT_ALREADY_USED')
        with closing(self.store.connect()) as c:
            self.assertEqual(before,dict(c.execute('SELECT * FROM principals').fetchone()))
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],1)
    def test_other_owner_or_chat_cannot_use_grant(self):
        for scope in (Scope('app','tenant','alice','other-chat'),Scope('app','tenant','bob','chat-alice')):
            with self.assertRaises(BridgeError):self.service.handle(Incoming(scope,'other',QUESTION))
    def test_cancel_and_service_restart_do_not_restore_budget(self):
        first=self.send();self.send('/cancel '+first['task_id'],'cancel')
        self.service=PoeTestService(self.store,self.catalog,self.allowed,self.policy)
        self.assertEqual(self.send(mid='again')['code'],'POE_TEST_GRANT_ALREADY_USED')
    def test_expiry_and_target_or_scope_policy_changes_fail_closed(self):
        original=dict(self.policy)
        for change in ({'expires_at':time.time()-1},{'bot_id':'Other'},{'entry_url':'https://evil.test/'},{'question':'unapproved'},
                       {'max_tasks':2},{'max_tasks':True},{'scope':'bad'},{'extra':True},{'expires_at':float('nan')}):
            self.policy={**original,**change};self.write_policy()
            with self.assertRaises(BridgeError):load_policy(self.root,'app')
        self.policy=original;self.write_policy();self.assertEqual(load_policy(self.root,'app')[0],original)
    def test_grant_file_cannot_be_changed_to_reset_used_count(self):
        self.send();changed={**self.policy,'expires_at':self.policy['expires_at']+1}
        with self.assertRaisesRegex(BridgeError,'POE_TEST_GRANT_CHANGED'):
            PoeTestService(self.store,self.catalog,self.allowed,changed)
    def test_gateway_needs_explicit_policy_and_advertises_separate_mode(self):
        config=FeishuConfig('app','synthetic-not-real','tenant',self.allowed)
        with self.assertRaisesRegex(BridgeError,'POE_TEST_POLICY_REQUIRED'):
            Gateway(self.store,self.catalog,config,None,executor='browser_poe')
        g=Gateway(self.store,self.catalog,config,None,executor='browser_poe',poe_policy=self.policy);g.save_health()
        with closing(self.store.connect()) as c:h=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
        self.assertEqual(h['mode'],MODE);self.assertEqual(h['poe_policy_hash'],fingerprint(self.policy))

class PoeProtocolTests(PoeFixture):
    def test_explicit_resume_rotates_lease_without_requeue_new_task_or_restored_grant(self):
        old=self.claim();self.reconnect()
        self.assertIsNone(self.call('claim')['job'])
        message=self.request('resume_unsubmitted');reply=self.host.respond(message)
        self.assertEqual(self.host.respond(message),reply)
        self.job=reply['job'];self.assertEqual(self.job['task_id'],old['task_id'])
        self.assertNotEqual(self.job['lease'],old['lease']);self.assertEqual(self.phase(),'CLAIMED')
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT used FROM poe_grants').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit').fetchone()[0],1)
            self.assertEqual(c.execute('SELECT decision FROM review_audit').fetchone()[0],'resume_unsubmitted_before_prepare')
        self.prepare();self.intent();self.submitted();self.call('complete',**self.complete_fields())
        self.assertEqual(self.store.task(old['task_id'])['state'],'SUCCEEDED')

    def test_resume_rejects_every_later_phase_and_any_persisted_submission_field(self):
        old=self.claim();self.reconnect()
        for phase in ('PREPARED','SUBMIT_INTENT','SUBMITTED','COMPLETED'):
            with self.store.transaction() as c:c.execute('UPDATE poe_execution SET phase=?',(phase,))
            with self.assertRaisesRegex(BridgeError,'POE_RESUME_NOT_PROVEN_UNSUBMITTED'):self.call('resume_unsubmitted')
            self.seq-=1
        with self.store.transaction() as c:c.execute("UPDATE poe_execution SET phase='CLAIMED'")
        for field in ('document_id','tab_id','permit','chat_url','user_message_id','assistant_message_id','answer_hash'):
            with self.store.transaction() as c:c.execute('UPDATE poe_execution SET '+field+'=?',('synthetic',))
            with self.assertRaisesRegex(BridgeError,'POE_RESUME_NOT_PROVEN_UNSUBMITTED'):self.call('resume_unsubmitted')
            self.seq-=1
            with self.store.transaction() as c:c.execute('UPDATE poe_execution SET '+field+'=NULL')
        self.assertEqual(self.store.task(old['task_id'])['state'],'NEEDS_REVIEW')
        self.assertEqual(self.store.task(old['task_id'])['lease'],old['lease'])
        with closing(self.store.connect()) as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM review_audit').fetchone()[0],0)

    def test_resume_requires_held_task_and_original_authorized_snapshot(self):
        self.send();self.call('hello')
        with self.assertRaisesRegex(BridgeError,'POE_RESUME_NOT_AVAILABLE'):self.call('resume_unsubmitted')
        self.seq-=1;self.job=self.call('claim')['job']
        with self.assertRaisesRegex(BridgeError,'POE_TASK_IN_PROGRESS'):self.call('resume_unsubmitted')
        self.reconnect()
        with self.store.transaction() as c:
            snap=json.loads(c.execute('SELECT snapshot FROM tasks').fetchone()[0]);snap['question']='changed'
            c.execute('UPDATE tasks SET snapshot=?',(json.dumps(snap),))
        with self.assertRaisesRegex(BridgeError,'POE_TASK_REJECTED'):self.call('resume_unsubmitted')
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')

    def test_complete_roundtrip_persists_real_answer_with_original_route_once(self):
        job=self.claim();self.prepare();self.intent();self.submitted()
        msg=self.request('complete',**self.complete_fields());r=self.host.respond(msg)
        self.assertTrue(r['completed']);self.assertEqual(self.host.respond(msg),r)
        self.assertEqual(self.phase(),'COMPLETED')
        row=self.store.task(job['task_id']);self.assertEqual(row['state'],'SUCCEEDED')
        self.assertEqual(row['result'],f'[Poe / {BOT}]\n八')
        with closing(self.store.connect()) as c:
            replies=c.execute('SELECT * FROM outbox WHERE content=?',(row['result'],)).fetchall()
            self.assertEqual(len(replies),1);self.assertEqual(replies[0]['chat_id'],self.scope.chat_id)
            self.assertEqual(replies[0]['id'],hashlib.sha256(('result:'+job['task_id']).encode()).hexdigest()[:40])
        for forbidden in ('app_id','tenant_key','user_id','reply_chat_id','scope'):self.assertNotIn(forbidden,job)
    def test_stages_cannot_be_skipped(self):
        self.claim()
        for action,extra in [('submit_intent',{'entry_url':ENTRY,'question':QUESTION}),
                             ('submitted',{'chat_url':'https://poe.com/chat/synthetic1234','user_message_id':'message-101'})]:
            with self.assertRaises(BridgeError):self.host.respond(self.request(action,**self.base(),**extra))
            self.seq-=1
        self.assertEqual(self.phase(),'CLAIMED')
    def test_nonempty_page_and_foreign_document_are_refused_before_intent(self):
        self.claim()
        with self.assertRaises(BridgeError):self.call('prepare',**self.base(),tab_id=10,entry_url=ENTRY,empty_chat=False,empty_draft=True)
        self.seq-=1;self.prepare()
        with self.assertRaises(BridgeError):self.call('submit_intent',**{**self.base(),'document_id':'other-document'},entry_url=ENTRY,question=QUESTION)
        self.assertEqual(self.phase(),'PREPARED')
    def test_intent_replay_returns_same_permit_and_old_requests_cannot_advance(self):
        self.claim();self.prepare();msg=self.request('submit_intent',**self.base(),entry_url=ENTRY,question=QUESTION)
        first=self.host.respond(msg);self.assertEqual(first,self.host.respond(msg));self.assertEqual(self.phase(),'SUBMIT_INTENT')
        self.submitted()
        with self.assertRaisesRegex(BridgeError,'OUT_OF_ORDER'):self.host.respond(msg)
    def test_complete_requires_matching_question_chat_document_and_explicit_completion(self):
        self.claim();self.prepare();self.intent();self.submitted()
        for changes in ({'user_message_id':'message-999'},{'chat_url':'https://poe.com/chat/other12345'},
                        {'document_id':'changed'},{'assistant_message_id':'message-101'},{'data_complete':False},
                        {'answer':''},{'answer':'x'*4501},{'reply_chat_id':'other'}):
            with self.assertRaises(BridgeError):self.call('complete',**{**self.complete_fields(),**changes})
            self.seq-=1
        self.assertEqual(self.phase(),'SUBMITTED');self.assertEqual(self.store.task(self.job['task_id'])['state'],'RUNNING')
    def test_bad_submission_url_and_message_id_are_not_evidence(self):
        self.claim();self.prepare();self.intent()
        for chat,mid in [('https://evil.test/chat/synthetic1234','message-101'),('https://poe.com/chat/synthetic1234?q=1','message-101'),
                         ('https://poe.com/chat/synthetic1234','message-0')]:
            with self.assertRaises(BridgeError):self.call('submitted',**self.base(),chat_url=chat,user_message_id=mid)
            self.seq-=1
        self.assertEqual(self.phase(),'SUBMIT_INTENT')
    def test_expired_lease_after_intent_cannot_complete_and_disconnect_holds_task(self):
        self.claim();self.prepare();self.intent();self.submitted()
        with self.store.transaction() as c:c.execute('UPDATE tasks SET lease_until=? WHERE id=?',(time.time()-1,self.job['task_id']))
        with self.assertRaises(BridgeError):self.call('complete',**self.complete_fields())
        self.host.close();self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
        self.assertIsNone(self.store.claim())
    def test_gateway_change_after_intent_prevents_further_progress(self):
        self.claim();self.prepare();self.intent()
        self.store.set_health({**self.health,'run_id':uuid.uuid4().hex})
        with self.assertRaisesRegex(BridgeError,'POE_GATEWAY_CHANGED'):self.submitted()
        self.host.close();self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
    def test_changed_access_or_stale_health_cannot_connect(self):
        self.access.write_text(json.dumps([self.allowed[0],{**self.allowed[0],'user_id':'bob'}]),encoding='utf-8')
        with self.assertRaises(BridgeError):self.call('hello')
        self.access.write_text(json.dumps(self.allowed),encoding='utf-8');self.seq=0
        self.store.set_health({**self.health,'heartbeat':time.time()-20})
        with self.assertRaises(BridgeError):self.call('hello')
    def test_second_port_and_protocol_versions_are_rejected(self):
        self.call('hello');other=PoeTextHost(self.root);self.addCleanup(other.close)
        with self.assertRaises(BridgeError):other.respond({'v':3,'action':'hello','nonce':str(uuid.uuid4()),'seq':1})
        with self.assertRaises(BridgeError):self.host.respond({'v':2,'action':'hello','nonce':str(uuid.uuid4()),'seq':2})
    def test_restart_holds_submit_intent_and_never_restores_grant(self):
        self.claim();self.prepare();self.intent();self.store.recover_execution()
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'NEEDS_REVIEW')
        self.assertEqual(self.phase(),'SUBMIT_INTENT');self.assertIsNone(self.store.claim())
        self.assertEqual(self.send(mid='repeat-after-restart')['code'],'POE_TEST_GRANT_ALREADY_USED')
    def _native_roundtrip(self, claim_action):
        if claim_action == 'claim':
            self.send()
        else:
            self.claim();self.host.close();self.seq=0;self.session=None;self.run_id=None
        command=[sys.executable,'-c','import sys; from pathlib import Path; from bridge.native_host import main; raise SystemExit(main(Path(sys.argv[1])))',str(self.root)]
        process=subprocess.Popen(command,cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
                                 creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        messages=queue.Queue()
        def reader():
            try:
                while True:
                    value=read_message(process.stdout)
                    if value is None:return
                    messages.put(value)
            except Exception:messages.put({'reader_failed':True})
        thread=threading.Thread(target=reader,daemon=True);thread.start()
        def exchange(action,**extra):
            write_message(process.stdin,self.request(action,**extra));return messages.get(timeout=10)
        try:
            r=exchange('hello');self.assertTrue(r['ok']);self.session=r['session'];self.run_id=r['run_id']
            self.job=exchange(claim_action)['job']
            self.assertTrue(exchange('prepare',**self.base(),tab_id=10,entry_url=ENTRY,empty_chat=True,empty_draft=True)['prepared'])
            self.assertIn('permit',exchange('submit_intent',**self.base(),entry_url=ENTRY,question=QUESTION))
            self.assertTrue(exchange('submitted',**self.base(),chat_url='https://poe.com/chat/synthetic1234',user_message_id='message-101')['submitted'])
            self.assertTrue(exchange('complete',**self.complete_fields())['completed'])
            write_message(process.stdin,{'v':1,'action':'ping','nonce':'test'})
            self.assertFalse(messages.get(timeout=10)['ok']);self.assertEqual(process.wait(timeout=10),2)
            self.assertEqual(process.stderr.read(),b'')
        finally:
            if process.poll() is None:process.kill();process.wait(timeout=10)
            process.stdin.close();thread.join(timeout=2);process.stdout.close();process.stderr.close()
        self.assertEqual(self.store.task(self.job['task_id'])['state'],'SUCCEEDED')
    def test_actual_native_pipe_v3_roundtrip_and_version_mix_shutdown(self):
        self._native_roundtrip('claim')
    def test_actual_native_pipe_resumes_held_unsubmitted_task_and_completes(self):
        self._native_roundtrip('resume_unsubmitted')

if __name__=='__main__':unittest.main()
