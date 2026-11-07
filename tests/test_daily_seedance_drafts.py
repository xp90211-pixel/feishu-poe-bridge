"""Synthetic exact-source draft finalization. No browser or external generation."""
from contextlib import closing
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

import test_daily_native as native_fixtures
from test_daily_parameters import form_values
from test_daily_seedance import seedance_entry
from bridge.daily_catalog import DailyCatalog
from bridge.daily_model_support import CAPABILITY as MODELS
from bridge.daily_native import DailyNativeHost
from bridge.daily_seedance_drafts import (QUESTION, assert_final_binding, configuration_matches,
    draft_offer, migrate_seedance_drafts, record_source, FORM_FIELD)
from bridge.daily_video_results import (CAPABILITY, REFERENCE_CAPABILITY, LINK_CAPABILITY,
                                        migrate_video_results)
from bridge.domain import BridgeError


class SeedanceDraftFixture:
    def __init__(self,test):
        self.n=native_fixtures.DailyNativeTests();self.n.setUp();test.addCleanup(self.n.doCleanups)
        self.n.host.close()
        migrate_video_results(self.n.root)
        self.backup=migrate_seedance_drafts(self.n.root)
        self.n.host=DailyNativeHost(self.n.root,'chrome-extension://'+'a'*32+'/')
        self.n.addCleanup(self.n.host.close);self.n.session=None
        self.n.health(models_capability=MODELS,video_capability=CAPABILITY,reference_capability=REFERENCE_CAPABILITY)
        self.n.call('hello',models_capability=MODELS,video_capability=CAPABILITY,
                    reference_capability=REFERENCE_CAPABILITY,link_capability=LINK_CAPABILITY)
        self.f=self.n.f
        self.model=seedance_entry('seedance-25-el-video-v2')
        self.f.service.catalog=DailyCatalog([self.model])
        self.values={**self.f.service.catalog.defaults(self.model['id']),'draft':'draft','seed':'123',
                     'negative':'不出现文字'}
        self.test=test

    def topic(self):
        return self.f.row('SELECT * FROM daily_sessions WHERE id=?',(self.sid,))

    def job(self,task_id):
        return self.f.row('SELECT t.*,j.session_id,j.batch_id,j.phase,j.document_id,j.tab_id,j.submission_id,'
            'j.question_id,j.answer_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',(task_id,))

    def submit_source(self,user='alice'):
        self.sid=self.f.message('synthetic draft',user=user)['session_id'];self.f.deliver()
        result=self.f.service.accept_card(self.f.callback(self.sid,operator=user,
            form=form_values(self.model,self.values)))
        self.test.assertEqual(result['toast']['type'],'success',result);self.f.deliver()
        self.n.job=self.n.call('poll',tab_id=17)['job']
        self.test.assertIsNotNone(self.n.job)
        self.source_task_id=self.n.job['task_id']
        self.n.bound={'task_id':self.source_task_id,'document_id':'draft-source-document','tab_id':17}
        self.n.call('bind',**self.n.bound,url=self.n.job['target_url'])
        self.n.call('prepared',**self.n.bound,parameters=self.n.job['parameters'])
        self.permit=self.n.call('intent',**self.n.bound)['permit']
        self.n.call('submitted',**self.n.bound,permit=self.permit,
                    chat_url='https://poe.com/chat/DraftSource1234',question_id='message-101')
        self.proof=dict(task_id=self.source_task_id,lease=self.job(self.source_task_id)['lease'],
                       document_id='draft-source-document',tab_id=17,permit=self.permit,
                       question_id='message-101',answer_id='message-102',draft_id='draft_synthetic_123')
        return self.job(self.source_task_id)

    def record(self,**changes):
        return record_source(self.f.store,**{**self.proof,**changes})

    def complete_source(self,*,deliver=True,clean=True):
        self.transfer=self.n.call('video_begin',**self.n.bound,permit=self.permit,
            question_id='message-101',answer_id='message-102',declared_size=None)['transfer_id']
        self.n.call('video_link',**self.n.bound,transfer_id=self.transfer,
            url='https://pfst.cf2.poecdn.net/base/video/synthetic_draft',checked_at_ms=int(time.time()*1000))
        if clean:self.n.call('cleaned',**self.n.bound,tab_closed=False)
        if deliver:self.f.deliver()
        return self.job(self.source_task_id)

    def ready_source(self):
        self.submit_source();self.record();self.complete_source()
        return self.job(self.source_task_id)

    def enqueue_final(self):
        result=self.f.service.accept_card(self.f.callback(self.sid,'seedance_final',form={FORM_FIELD:self.proof['draft_id']},
            source_task_id=self.source_task_id))
        self.test.assertEqual(result['toast']['type'],'success',result)
        self.final_task_id=self.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id']
        return self.job(self.final_task_id)

    def fail_final_before_intent(self,*,clean=True):
        self.f.deliver()
        request=self.n.call('poll',tab_id=17)['job']
        self.test.assertEqual(request['task_id'],self.final_task_id)
        self.final_bound={'task_id':self.final_task_id,'tab_id':17,'document_id':'final-prepare-failed'}
        self.n.call('bind',**self.final_bound,url=request['target_url'])
        result=self.n.call('fail',task_id=self.final_task_id,code='DAILY_PAGE_PARAMETERS_UNAVAILABLE')
        self.test.assertEqual(result['state'],'FAILED')
        if clean:self.n.call('cleaned',**self.final_bound,tab_closed=False)
        self.f.deliver()
        return self.job(self.final_task_id)


class SeedanceDraftTests(unittest.TestCase):
    def setUp(self):self.x=SeedanceDraftFixture(self)

    def test_migration_is_backed_up_idempotent_and_preserves_existing_schema(self):
        with closing(sqlite3.connect(self.x.backup)) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='daily_seedance_drafts'").fetchone())
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()[0],'2')
        with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
            migrate_seedance_drafts(self.x.n.root)
        self.x.n.host.close()
        self.assertIsNone(migrate_seedance_drafts(self.x.n.root))
        self.assertEqual(self.x.f.row("SELECT value FROM meta WHERE key='daily_schema'")['value'],'2')

    def test_source_proof_is_idempotent_and_bound_to_original_submission(self):
        x=self.x;x.submit_source();first=x.record();again=x.record()
        self.assertEqual(first,again)
        for change in ({'lease':'f'*32},{'document_id':'other'},{'tab_id':18},{'permit':'e'*32},
                       {'question_id':'message-103'},{'answer_id':'message-101'},
                       {'draft_id':'another_id'},{'draft_id':''},{'draft_id':'space bad'}):
            with self.subTest(change=change),self.assertRaises(BridgeError):x.record(**change)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM daily_seedance_drafts')['n'],1)
        self.assertEqual(x.f.row('SELECT draft_id FROM daily_seedance_drafts')['draft_id'],'draft_synthetic_123')

    def test_source_rejects_non_draft_or_changed_topic_config_and_expired_lease(self):
        x=self.x;x.submit_source()
        with self.assertRaisesRegex(BridgeError,'LEASE_EXPIRED'):
            x.record(clock=lambda:time.time()+10000)
        with x.f.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET parameters=? WHERE id=?',
                      (json.dumps({**x.values,'draft':'off'}),x.sid))
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):x.record()
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM daily_seedance_drafts')['n'],0)

    def test_offer_needs_completed_source_exact_receipt_and_cleaned_page(self):
        x=self.x;x.submit_source();x.record()
        with closing(x.f.store.connect()) as c:self.assertIsNone(draft_offer(c,x.topic()))
        x.complete_source(deliver=False,clean=False)
        with closing(x.f.store.connect()) as c:self.assertIsNone(draft_offer(c,x.topic()))
        x.f.deliver()
        with closing(x.f.store.connect()) as c:self.assertIsNone(draft_offer(c,x.topic()))
        x.n.call('cleaned',**x.n.bound,tab_closed=False)
        with closing(x.f.store.connect()) as c:self.assertEqual(draft_offer(c,x.topic())['source_task_id'],x.source_task_id)

    def test_offer_rejects_unknown_receipt_new_tail_and_pending_batch(self):
        x=self.x;x.ready_source()
        with x.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id IN (SELECT id FROM daily_outbox WHERE purpose='video_link')")
            self.assertIsNone(draft_offer(c,x.topic()))
            c.execute("UPDATE outbox SET state='SENT' WHERE id IN (SELECT id FROM daily_outbox WHERE purpose='video_link')")
            topic=x.f.store.topic(c,x.sid,x.topic()['scope'])
            self.assertIsNone(draft_offer(c,{**topic,'last_answer_id':'message-999'}))
            x.f.store.batch(c,topic,topic['root_id'])
            self.assertIsNone(draft_offer(c,topic))

    def test_final_button_uses_exact_source_preserves_topic_and_has_no_files(self):
        x=self.x;x.ready_source();before=x.topic()
        result=x.f.service.accept_card(x.f.callback(x.sid,'status'))
        actions=[a for e in result['card']['data']['elements'] if e['tag'] in ('action','form')
                 for a in e.get('actions',e.get('elements',[]))]
        button=next(a for a in actions if a.get('value',{}).get('action')=='seedance_final')
        self.assertEqual(button['value']['source_task_id'],x.source_task_id)
        self.assertEqual(button['action_type'],'form_submit')
        form=next(e for e in result['card']['data']['elements'] if e['tag']=='form')
        field=next(e for e in form['elements'] if e.get('name')==FORM_FIELD)
        self.assertEqual(field['default_value'],x.proof['draft_id'])
        job=x.enqueue_final();snapshot=json.loads(job['snapshot'])
        self.assertEqual(snapshot['parameters'],{**x.values,'draft':'final','resolution':'1080p'})
        self.assertEqual(snapshot['seedance_draft'],{k:x.proof[k] for k in ('question_id','answer_id','draft_id')}
                         | {'source_task_id':x.source_task_id})
        self.assertEqual(snapshot['question'],QUESTION);self.assertEqual(snapshot['files'],[])
        self.assertEqual(x.topic()['model'],before['model']);self.assertEqual(x.topic()['parameters'],before['parameters'])
        with closing(x.f.store.connect()) as c:assert_final_binding(c,job,x.topic())
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM daily_files')['n'],0)

    def test_source_and_operator_forgery_cannot_create_a_final(self):
        x=self.x;x.ready_source()
        for operator,source in [('bob',x.source_task_id),('alice','a'*32)]:
            result=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},operator=operator,source_task_id=source))
            self.assertEqual(result['toast']['type'],'error',result)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        self.assertIsNone(x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'])

    def test_legacy_frozen_final_without_separate_context_keeps_original_source_anchor(self):
        x=self.x;x.ready_source();job=x.enqueue_final();snapshot=json.loads(job['snapshot'])
        snapshot.pop('seedance_context')
        with x.f.store.transaction() as c:
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snapshot),job['id']))
        x.f.deliver();request=x.n.call('poll',tab_id=17)['job']
        self.assertNotIn('seedance_context',request)
        self.assertEqual((request['last_question_id'],request['last_answer_id']),('message-101','message-102'))
        self.assertEqual(request['seedance_draft']['draft_id'],x.proof['draft_id'])

    def test_duplicate_and_cancelled_final_are_not_recreated(self):
        x=self.x;x.ready_source();job=x.enqueue_final()
        again=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id))
        self.assertEqual(again['toast']['type'],'error')
        cancelled=x.f.service.accept_card(x.f.callback(x.sid,'cancel_task',task_id=job['id']))
        self.assertEqual(cancelled['toast']['type'],'success')
        self.assertEqual(x.job(job['id'])['state'],'CANCELLED')
        with closing(x.f.store.connect()) as c:self.assertIsNone(draft_offer(c,x.topic()))
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'],job['id'])

    def test_queue_rejects_forged_reference_or_plain_final_topic(self):
        x=self.x;x.ready_source();topic=x.topic()
        with x.f.store.transaction() as c:
            batch=x.f.store.batch(c,topic,topic['root_id'])
            c.execute('UPDATE daily_batches SET question=? WHERE id=?',(QUESTION,batch['id']))
            batch={**batch,'question':QUESTION}
            bad={'source_task_id':x.source_task_id,'question_id':'message-101','answer_id':'message-102','draft_id':'wrong'}
            with self.assertRaisesRegex(BridgeError,'BINDING_INVALID'):x.f.store.queue(c,topic,batch,seedance_draft=bad)
            with self.assertRaisesRegex(BridgeError,'BINDING_INVALID'):
                x.f.store.queue(c,{**topic,'parameters':json.dumps({**x.values,'draft':'final'})},batch)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)

    def test_pre_send_and_recovery_validate_different_exact_tail_states(self):
        x=self.x;x.ready_source();job=x.enqueue_final();snapshot=json.loads(job['snapshot'])
        with x.f.store.transaction() as c:
            self.assertTrue(configuration_matches(c,job,x.topic(),snapshot))
            changed={**x.topic(),'last_question_id':'message-201','last_answer_id':'message-202','state':'REVIEW'}
            with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):assert_final_binding(c,job,changed)
            completed={**job,'state':'SUCCEEDED','phase':'DONE','question_id':'message-201','answer_id':'message-202'}
            self.assertFalse(configuration_matches(c,completed,changed,snapshot))
            c.execute("UPDATE tasks SET state='SUCCEEDED' WHERE id=?",(job['id'],))
            c.execute("UPDATE daily_jobs SET phase='DONE',question_id='message-201',answer_id='message-202' WHERE task_id=?",(job['id'],))
            self.assertTrue(configuration_matches(c,completed,changed,snapshot))
            self.assertFalse(configuration_matches(c,completed,{**changed,'last_answer_id':'message-999'},snapshot))
            self.assertFalse(configuration_matches(c,completed,changed,{**snapshot,'parameters':{**snapshot['parameters'],'seed':'7'}}))

    def test_source_record_or_snapshot_mutation_blocks_queued_final(self):
        x=self.x;x.ready_source();job=x.enqueue_final()
        with x.f.store.transaction() as c:
            c.execute('UPDATE daily_seedance_drafts SET draft_id=? WHERE source_task_id=?',('changed',x.source_task_id))
            with self.assertRaisesRegex(BridgeError,'BINDING_INVALID'):assert_final_binding(c,job,x.topic())

    def test_native_claim_carries_exact_draft_and_intent_rechecks_source_tail(self):
        x=self.x;x.ready_source();job=x.enqueue_final();x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job']
        self.assertEqual(request['task_id'],job['id'])
        self.assertEqual(request['seedance_draft'],json.loads(job['snapshot'])['seedance_draft'])
        self.assertEqual(request['target_url'],x.topic()['poe_url'])
        self.assertEqual((request['last_question_id'],request['last_answer_id']),('message-101','message-102'))
        bound={'task_id':job['id'],'tab_id':17,'document_id':'final-document'}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        with x.f.store.transaction() as c:
            c.execute("UPDATE daily_sessions SET last_answer_id='message-999' WHERE id=?",(x.sid,))
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):x.n.call('intent',**bound)
        self.assertEqual(x.job(job['id'])['phase'],'PREPARED')
        self.assertIsNone(x.job(job['id'])['submission_id'])


class SeedanceDraftRetryTests(unittest.TestCase):
    def setUp(self):self.x=SeedanceDraftFixture(self)

    def failed_final(self,*,clean=True):
        x=self.x;x.ready_source()
        self.original_callback=x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id)
        result=x.f.service.accept_card(self.original_callback)
        self.assertEqual(result['toast']['type'],'success',result)
        x.final_task_id=x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id']
        return x.fail_final_before_intent(clean=clean)

    def test_manual_retry_creates_one_new_task_and_preserves_failed_attempt(self):
        x=self.x;failed=self.failed_final()
        task_before=x.f.row('SELECT * FROM tasks WHERE id=?',(failed['id'],))
        job_before=x.f.row('SELECT * FROM daily_jobs WHERE task_id=?',(failed['id'],))
        batch_before=x.f.row('SELECT * FROM daily_batches WHERE id=?',(failed['batch_id'],))
        topic_before=x.topic()
        with closing(x.f.store.connect()) as c:
            for _ in range(2):
                self.assertEqual(draft_offer(c,x.topic())['source_task_id'],x.source_task_id)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(x.f.service.accept_card(self.original_callback)['toast']['type'],'error')
        retry=x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id)
        self.assertEqual(x.f.service.accept_card(retry)['toast']['type'],'success')
        new_id=x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id']
        self.assertNotEqual(new_id,failed['id'])
        self.assertEqual(x.f.service.accept_card(retry)['toast']['type'],'error')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],3)
        self.assertEqual(x.f.row('SELECT * FROM tasks WHERE id=?',(failed['id'],)),task_before)
        self.assertEqual(x.f.row('SELECT * FROM daily_jobs WHERE task_id=?',(failed['id'],)),job_before)
        self.assertEqual(x.f.row('SELECT * FROM daily_batches WHERE id=?',(failed['batch_id'],)),batch_before)
        self.assertEqual(x.topic()['parameters'],topic_before['parameters'])
        self.assertEqual(x.topic()['poe_url'],topic_before['poe_url'])
        audit=x.f.row("SELECT * FROM review_audit WHERE object_type='seedance_final_retry'")
        self.assertEqual((audit['object_id'],audit['previous_state']),(failed['id'],'FAILED'))
        self.assertEqual(json.loads(audit['decision']),{'action':'manual-retry-before-submit',
            'source_task_id':x.source_task_id,'new_task_id':new_id})
        self.assertEqual(x.f.row("SELECT COUNT(*) n FROM review_audit WHERE object_type='seedance_final_retry'")['n'],1)
        x.f.deliver();request=x.n.call('poll',tab_id=17)['job']
        self.assertEqual(request['task_id'],new_id)
        self.assertEqual(request['seedance_draft'],json.loads(failed['snapshot'])['seedance_draft'])
        self.assertEqual(request['target_url'],topic_before['poe_url'])
        bound={'task_id':new_id,'tab_id':17,'document_id':'new-final-document'}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        self.assertTrue(x.n.call('intent',**bound)['permit'])

    def test_retry_requires_cleanup_and_rejects_submission_unknown_cancel_or_wait(self):
        x=self.x;failed=self.failed_final(clean=False)
        with closing(x.f.store.connect()) as c:self.assertIsNone(draft_offer(c,x.topic()))
        blocked=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id))
        self.assertEqual(blocked['toast']['type'],'error')
        x.n.call('cleaned',**x.final_bound,tab_closed=False)
        changes=[
            ("UPDATE tasks SET state=? WHERE id=?",('CANCELLED',failed['id'])),
            ("UPDATE tasks SET state=? WHERE id=?",('NEEDS_REVIEW',failed['id'])),
            ("UPDATE daily_jobs SET phase=? WHERE task_id=?",('INTENT',failed['id'])),
            ("UPDATE daily_jobs SET submission_id=? WHERE task_id=?",('e'*32,failed['id'])),
            ("UPDATE daily_jobs SET question_id=? WHERE task_id=?",('message-201',failed['id'])),
            ("UPDATE daily_jobs SET answer_id=? WHERE task_id=?",('message-202',failed['id'])),
            ("UPDATE tasks SET result=? WHERE id=?",('{}',failed['id'])),
            ("UPDATE tasks SET finished=NULL WHERE id=?",(failed['id'],)),
            ("UPDATE daily_batches SET state=? WHERE id=?",('CANCELLED',failed['batch_id'])),
            ("INSERT INTO runtime_health(key,value) VALUES(?,?)",('daily_answer_wait:'+failed['id'],'{}')),
        ]
        with x.f.store.transaction() as c:
            for sql,args in changes:
                with self.subTest(sql=sql,args=args):
                    c.execute('SAVEPOINT retry_check')
                    c.execute(sql,args)
                    self.assertIsNone(draft_offer(c,x.f.store.topic(c,x.sid,x.topic()['scope'])))
                    c.execute('ROLLBACK TO retry_check');c.execute('RELEASE retry_check')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'],failed['id'])

    def test_retry_requires_same_person_topic_tail_and_unchanged_failed_snapshot(self):
        x=self.x;failed=self.failed_final()
        result=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},operator='bob',source_task_id=x.source_task_id))
        self.assertEqual(result['toast']['type'],'error')
        with x.f.store.transaction() as c:
            topic=x.f.store.topic(c,x.sid,x.topic()['scope'])
            self.assertIsNone(draft_offer(c,{**topic,'last_answer_id':'message-999'}))
            self.assertIsNone(draft_offer(c,{**topic,'scope':'other-scope'}))
            snapshot=json.loads(failed['snapshot']);snapshot['seedance_draft']['draft_id']='wrong-draft'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snapshot),failed['id']))
            self.assertIsNone(draft_offer(c,topic))
        result=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id))
        self.assertEqual(result['toast']['type'],'error')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'],failed['id'])

    def test_failed_retry_transaction_preserves_original_pointer_and_creates_no_audit(self):
        x=self.x;failed=self.failed_final();before=x.topic()
        from bridge.daily_seedance_drafts import reserve_final
        def reject_after_reservation(c,reference,task_id):
            reserve_final(c,reference,task_id)
            raise BridgeError('SYNTHETIC_RETRY_ROLLBACK')
        with patch('bridge.daily_seedance_drafts.reserve_final',side_effect=reject_after_reservation):
            result=x.f.service.accept_card(x.f.callback(x.sid,'seedance_final',form={FORM_FIELD:x.proof['draft_id']},source_task_id=x.source_task_id))
        self.assertIn('SYNTHETIC_RETRY_ROLLBACK',result['toast']['content'])
        self.assertEqual(x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id'],failed['id'])
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM daily_batches')['n'],2)
        self.assertEqual(x.f.row("SELECT COUNT(*) n FROM review_audit WHERE object_type='seedance_final_retry'")['n'],0)
        self.assertEqual(x.topic(),before)
        self.assertEqual(x.job(failed['id']),failed)


if __name__=='__main__':unittest.main()
