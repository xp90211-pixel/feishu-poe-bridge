"""Authenticated Draft ID lookup and explicit original-topic completion only."""
from contextlib import closing
import json
import time
import unittest
import uuid

from bridge.daily_seedance_drafts import FORM_FIELD,LOOKUP_PREFIX,lookup_selection,record_source
from test_daily_parameters import form_values
from test_daily_seedance_drafts import SeedanceDraftFixture


def all_buttons(value):
    if isinstance(value,dict):
        if value.get('tag')=='button':yield value
        for child in value.values():yield from all_buttons(child)
    elif isinstance(value,list):
        for child in value:yield from all_buttons(child)


class SeedanceLookupTests(unittest.TestCase):
    def setUp(self):
        self.x=SeedanceDraftFixture(self);self.x.ready_source()
        self.source_id=self.x.sid
        self.values={**self.x.f.service.catalog.defaults(self.x.model['id']),
                     'draft':'draft','seed':'999','negative':'keep my current settings','custom':False}

    def topic(self,sid):return self.x.f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))

    def current(self,*,user='alice',file=False):
        f=self.x.f
        sid=f.message('keep this unrelated question',user=user)['session_id']
        if file:f.message(user=user,message_type='file',content=json.dumps({'file_key':'kept-file','file_name':'keep.bin'}))
        f.deliver()
        saved=f.service.accept_card(f.callback(sid,'save_parameters',operator=user,
            form=form_values(self.x.model,self.values)))
        self.assertEqual(saved['toast']['type'],'success',saved);f.deliver()
        return sid

    def raw(self,sid,draft_id,values=None):
        raw=(form_values(self.x.model,values or self.values) if self.topic(sid)['state']=='DRAFT' else {})
        return {**raw,FORM_FIELD:draft_id}

    def lookup(self,sid,draft_id=None,*,user='alice',values=None):
        return self.x.f.service.accept_card(self.x.f.callback(sid,'seedance_lookup',operator=user,
            form=self.raw(sid,self.x.proof['draft_id'] if draft_id is None else draft_id,values)))

    def confirmation(self,sid,result,*,draft_id=None,values=None):
        selected=next(b for b in all_buttons(result) if b.get('value',{}).get('action')=='seedance_selected_final')
        payload=self.x.f.callback(sid,'seedance_selected_final',
            form=self.raw(sid,self.x.proof['draft_id'] if draft_id is None else draft_id,values))
        payload['event']['action']['value']=dict(selected['value'])
        return payload

    def lookup_state(self,sid):
        card=self.x.f.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC LIMIT 1',(sid,))
        return json.loads(self.x.f.row('SELECT value FROM runtime_health WHERE key=?',(LOOKUP_PREFIX+card['id'],))['value'])

    def second_draft(self):
        x=self.x;topic=self.topic(self.source_id)
        result=x.f.message('second synthetic draft',thread_id=topic['thread_id'],root_id=topic['root_id'])
        self.assertTrue(result['ok'],result);x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job']
        bound={'task_id':request['task_id'],'document_id':'second-draft-document','tab_id':17}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('submitted',**bound,permit=permit,chat_url=topic['poe_url'],question_id='message-301')
        proof={**bound,'lease':x.job(request['task_id'])['lease'],'permit':permit,
               'question_id':'message-301','answer_id':'message-302','draft_id':'second_draft_456'}
        record_source(x.f.store,**proof)
        transfer=x.n.call('video_begin',**bound,permit=permit,
            question_id='message-301',answer_id='message-302',declared_size=None)['transfer_id']
        x.n.call('video_link',**bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/second_draft',checked_at_ms=int(time.time()*1000))
        x.n.call('cleaned',**bound,tab_closed=False);x.f.deliver()
        return request['task_id']

    def test_selected_older_id_hides_unrelated_latest_draft_completion(self):
        self.second_draft();result=self.lookup(self.source_id)
        self.assertIn('可完成为1080p',json.dumps(result,ensure_ascii=False))
        self.assertNotIn('seedance_final',{b.get('value',{}).get('action') for b in all_buttons(result)})
        self.assertIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(result)})

    def test_older_draft_final_uses_selected_id_and_freezes_current_context_through_delivery(self):
        x=self.x;second=self.second_draft();found=self.lookup(self.source_id)
        callback=self.confirmation(self.source_id,found)
        result=x.f.service.accept_card(callback);self.assertEqual(result['toast']['type'],'success',result)
        final_id=x.f.row('SELECT final_task_id FROM daily_seedance_drafts WHERE source_task_id=?',
                         (x.source_task_id,))['final_task_id']
        self.assertIsNone(x.f.row('SELECT final_task_id FROM daily_seedance_drafts WHERE source_task_id=?',
                                 (second,))['final_task_id'])
        snap=json.loads(x.job(final_id)['snapshot'])
        self.assertEqual(snap['seedance_draft']['draft_id'],x.proof['draft_id'])
        self.assertEqual(snap['seedance_context'],{'task_id':second,'question_id':'message-301','answer_id':'message-302'})
        self.assertEqual(x.f.service.accept_card(callback)['toast']['type'],'error')
        x.f.deliver();request=x.n.call('poll',tab_id=17)['job']
        self.assertEqual(request['seedance_draft'],snap['seedance_draft'])
        self.assertEqual(request['seedance_context'],snap['seedance_context'])
        self.assertEqual((request['last_question_id'],request['last_answer_id']),('message-301','message-302'))
        bound={'task_id':final_id,'document_id':'historical-final-document','tab_id':17}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('submitted',**bound,permit=permit,chat_url=x.topic()['poe_url'],question_id='message-401')
        transfer=x.n.call('video_begin',**bound,permit=permit,question_id='message-401',answer_id='message-402',declared_size=None)['transfer_id']
        x.n.call('video_link',**bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/historical_final',checked_at_ms=int(time.time()*1000))
        x.n.call('cleaned',**bound,tab_closed=False);x.f.deliver()
        self.assertEqual(x.job(final_id)['state'],'SUCCEEDED')
        mid=uuid.uuid5(uuid.NAMESPACE_URL,'poe-bridge-daily:answer:'+final_id+':0').hex
        delivered=x.f.row("SELECT o.state,o.content,d.session_id FROM outbox o JOIN daily_outbox d ON d.id=o.id "
                         "WHERE o.id=? AND d.purpose='video_link'",(mid,))
        self.assertEqual((delivered['state'],delivered['session_id']),('SENT',self.source_id))
        self.assertIn('本次完成的 Draft ID: '+x.proof['draft_id'],delivered['content'])
        readonly=x.n.host._request(x.job(final_id),read_only=True)
        self.assertEqual(readonly['last_answer_id'],'message-302')
        self.assertEqual(readonly['seedance_draft']['draft_id'],x.proof['draft_id'])
        again=self.lookup(self.source_id)
        self.assertNotIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(again)})
        remaining=self.lookup(self.source_id,'second_draft_456')
        self.assertIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(remaining)})
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],3)

    def test_historical_final_rechecks_frozen_context_before_intent(self):
        from bridge.domain import BridgeError
        x=self.x;self.second_draft();found=self.lookup(self.source_id)
        self.assertEqual(x.f.service.accept_card(self.confirmation(self.source_id,found))['toast']['type'],'success')
        x.f.deliver();request=x.n.call('poll',tab_id=17)['job']
        bound={'task_id':request['task_id'],'document_id':'historical-prepare','tab_id':17}
        x.n.call('bind',**bound,url=request['target_url']);x.n.call('prepared',**bound,parameters=request['parameters'])
        with x.f.store.transaction() as c:
            c.execute("UPDATE daily_sessions SET last_question_id='message-101',last_answer_id='message-102' WHERE id=?",(self.source_id,))
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):x.n.call('intent',**bound)
        self.assertIsNone(x.job(request['task_id'])['submission_id'])

    def test_legacy_button_cannot_complete_latest_after_another_id_is_selected(self):
        x=self.x;second=self.second_draft();self.lookup(self.source_id)
        response=x.f.service.accept_card(x.f.callback(self.source_id,'seedance_final',source_task_id=second))
        self.assertEqual(response['toast']['type'],'error',response)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertIsNone(x.f.row('SELECT final_task_id FROM daily_seedance_drafts WHERE source_task_id=?',(second,))['final_task_id'])

    def test_submitted_current_id_cannot_override_saved_other_selection(self):
        x=self.x;second=self.second_draft();self.lookup(self.source_id)
        response=x.f.service.accept_card(x.f.callback(self.source_id,'seedance_final',source_task_id=second,
            form={FORM_FIELD:'second_draft_456'}))
        self.assertEqual(response['toast']['type'],'error',response)
        self.assertEqual(self.lookup_state(self.source_id)['draft_id'],x.proof['draft_id'])
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)

    def test_unsearched_input_is_preserved_without_completing_current_draft(self):
        x=self.x
        response=x.f.service.accept_card(x.f.callback(self.source_id,'seedance_final',source_task_id=x.source_task_id,
            form={FORM_FIELD:'typed_different_draft'}))
        self.assertEqual(response['toast']['type'],'error',response)
        self.assertEqual(self.lookup_state(self.source_id)['draft_id'],'typed_different_draft')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        self.assertNotIn('seedance_final',{b.get('value',{}).get('action') for b in all_buttons(response)})

    def test_legacy_completion_without_form_refreshes_instead_of_queuing(self):
        x=self.x
        response=x.f.service.accept_card(x.f.callback(self.source_id,'seedance_final',source_task_id=x.source_task_id))
        self.assertEqual(response['toast']['type'],'error',response)
        self.assertIn('编号',response['toast']['content'])
        self.assertIn('card',response)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)

    def test_last_completed_id_is_shown_separately_from_current_selection(self):
        x=self.x;second=self.second_draft()
        result=x.f.service.accept_card(x.f.callback(self.source_id,'seedance_final',source_task_id=second,
            form={FORM_FIELD:'second_draft_456'}))
        self.assertEqual(result['toast']['type'],'success',result);x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job']
        bound={'task_id':request['task_id'],'document_id':'second-draft-final','tab_id':17}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('submitted',**bound,permit=permit,chat_url=self.topic(self.source_id)['poe_url'],question_id='message-401')
        transfer=x.n.call('video_begin',**bound,permit=permit,question_id='message-401',answer_id='message-402',
            declared_size=None)['transfer_id']
        x.n.call('video_link',**bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/second_draft_final',checked_at_ms=int(time.time()*1000))
        x.n.call('cleaned',**bound,tab_closed=False);x.f.deliver()
        result=self.lookup(self.source_id)
        text=json.dumps(result,ensure_ascii=False)
        self.assertIn('选中Draft ID：'+x.proof['draft_id'],text)
        self.assertIn('上一完成任务',text)
        self.assertIn('本次完成的 Draft ID: second_draft_456',text)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],3)

    def test_draft_mode_fields_and_lookup_preserve_current_form_question_and_files_without_queue(self):
        x=self.x;sid=self.current(file=True)
        batch=x.f.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        file=x.f.row('SELECT * FROM daily_files WHERE batch_id=?',(batch['id'],))
        initial=x.f.service.accept_card(x.f.callback(sid,'status'))
        form=next(e for e in initial['card']['data']['elements'] if e['tag']=='form')
        self.assertIn(FORM_FIELD,{e.get('name') for e in form['elements']})
        self.assertIn('seedance_lookup',{b.get('value',{}).get('action') for b in all_buttons(initial)})
        result=self.lookup(sid)
        self.assertEqual(result['toast']['type'],'success',result)
        self.assertEqual(self.topic(sid)['state'],'DRAFT')
        self.assertEqual(json.loads(self.topic(sid)['parameters']),self.values)
        self.assertEqual(x.f.row('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)),batch)
        self.assertEqual(x.f.row('SELECT * FROM daily_files WHERE id=?',(file['id'],)),file)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        text='\n'.join(e['text']['content'] for e in result['card']['data']['elements'] if e['tag']=='div')
        self.assertIn('选中Draft ID：'+x.proof['draft_id'],text)
        self.assertIn('种子：123',text)
        self.assertIn('原草稿问题（预览）：\nsynthetic draft',text)
        self.assertIn('完成选中草稿（1080p，回原话题）',{b['text']['content'] for b in all_buttons(result)})

    def test_explicit_cross_topic_confirmation_uses_original_scope_config_route_and_no_current_files(self):
        x=self.x;sid=self.current(file=True)
        current_batch=x.f.row('SELECT * FROM daily_batches WHERE session_id=?',(sid,))
        source=self.topic(self.source_id)
        result=self.lookup(sid);callback=self.confirmation(sid,result)
        response=x.f.service.accept_card(callback)
        self.assertEqual(response['toast']['type'],'success',response)
        final_id=x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id']
        job=x.job(final_id);snapshot=json.loads(job['snapshot'])
        self.assertEqual(job['session_id'],self.source_id)
        self.assertEqual(snapshot['parameters'],{**x.values,'draft':'final','resolution':'1080p'})
        self.assertEqual(snapshot['files'],[])
        self.assertEqual((snapshot['reply_chat_id'],snapshot['thread_id'],snapshot['root_id']),
                         (source['chat_id'],source['thread_id'],source['root_id']))
        self.assertEqual(snapshot['seedance_draft']['draft_id'],x.proof['draft_id'])
        self.assertEqual(self.topic(sid)['state'],'DRAFT')
        self.assertEqual(json.loads(self.topic(sid)['parameters']),self.values)
        self.assertEqual(x.f.row('SELECT * FROM daily_batches WHERE id=?',(current_batch['id'],)),current_batch)
        self.assertEqual(self.topic(self.source_id)['parameters'],source['parameters'])
        self.assertEqual(self.topic(self.source_id)['revision'],source['revision']+1)
        self.assertIsNotNone(x.f.row("SELECT 1 FROM outbox o JOIN daily_outbox d ON d.id=o.id "
            "WHERE d.session_id=? AND d.purpose LIKE 'update_card:%' AND o.state='PENDING'",(self.source_id,)))
        self.assertEqual(x.f.service.accept_card(callback)['toast']['type'],'error')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        x.f.deliver();request=x.n.call('poll',tab_id=17)['job']
        self.assertEqual(request['task_id'],final_id)
        self.assertEqual(request['target_url'],source['poe_url'])
        self.assertEqual((request['last_question_id'],request['last_answer_id']),('message-101','message-102'))

    def test_other_person_and_nonexistent_id_return_same_error_without_source_information(self):
        x=self.x;alice=self.current();bob=self.current(user='bob')
        missing=self.lookup(alice,'not_owned_or_missing')
        foreign=self.lookup(bob,user='bob')
        self.assertEqual(missing['toast'],foreign['toast'])
        self.assertEqual(foreign['toast'],{'type':'error','content':'未找到本人已确认的草稿。'})
        foreign_text=json.dumps(foreign,ensure_ascii=False)
        self.assertNotIn('原草稿配置',foreign_text)
        self.assertNotIn('synthetic draft',foreign_text)
        self.assertEqual(json.loads(self.topic(bob)['parameters']),self.values)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)

    def test_new_lookup_retires_old_confirmation_and_changed_input_is_preserved_without_queue(self):
        x=self.x;sid=self.current();result=self.lookup(sid)
        old=self.confirmation(sid,result)
        self.lookup(sid,'another_missing_id')
        self.assertEqual(x.f.service.accept_card(old)['toast']['type'],'error')
        result=self.lookup(sid)
        changed_values={**self.values,'seed':'0007','negative':'new unsent settings'}
        changed=self.confirmation(sid,result,draft_id='typed_but_not_searched',values=changed_values)
        response=x.f.service.accept_card(changed)
        self.assertEqual(response['toast']['type'],'error')
        self.assertIn('新输入已保留',response['toast']['content'])
        saved=self.lookup_state(sid)
        self.assertEqual((saved['state'],saved['draft_id']),('INPUT','typed_but_not_searched'))
        self.assertEqual(json.loads(self.topic(sid)['parameters']),changed_values)
        self.assertNotIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(response)})
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        self.assertEqual(x.f.service.accept_card(changed)['toast']['type'],'error')

    def test_changed_source_tail_is_readable_but_cannot_be_confirmed(self):
        x=self.x;sid=self.current();found=self.lookup(sid);callback=self.confirmation(sid,found)
        with x.f.store.transaction() as c:
            c.execute("UPDATE daily_sessions SET last_answer_id='message-999' WHERE id=?",(self.source_id,))
        rejected=x.f.service.accept_card(callback)
        self.assertEqual(rejected['toast']['type'],'error')
        self.assertIn('SELECTION_UNAVAILABLE',rejected['toast']['content'])
        refreshed=x.f.service.accept_card(x.f.callback(sid,'status'))
        self.assertIn('选中Draft ID',json.dumps(refreshed,ensure_ascii=False))
        self.assertIn('当前问答归属或回传尚未核实',json.dumps(refreshed,ensure_ascii=False))
        self.assertNotIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(refreshed)})
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)

    def test_nonempty_start_saves_form_and_guides_lookup_while_empty_id_starts_normally(self):
        x=self.x;sid=self.current()
        response=x.f.service.accept_card(x.f.callback(sid,form=self.raw(sid,x.proof['draft_id'])))
        self.assertEqual(response['toast']['type'],'error')
        self.assertIn('先点击“查找我的草稿”',response['toast']['content'])
        self.assertEqual(self.topic(sid)['state'],'DRAFT')
        self.assertEqual(json.loads(self.topic(sid)['parameters']),self.values)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)
        self.assertEqual(self.lookup_state(sid)['state'],'INPUT')
        started=x.f.service.accept_card(x.f.callback(sid,form=self.raw(sid,'')))
        self.assertEqual(started['toast']['type'],'success',started)
        x.f.deliver()
        self.assertEqual(self.topic(sid)['state'],'ACTIVE')
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(self.lookup_state(sid)['draft_id'],'')

    def test_active_card_has_lookup_only_form_and_rejects_parameter_edits(self):
        x=self.x;topic=self.topic(self.source_id)
        result=self.lookup(self.source_id)
        self.assertEqual(result['toast']['type'],'success',result)
        form=next(e for e in result['card']['data']['elements'] if e['tag']=='form')
        self.assertEqual({e['name'] for e in form['elements'] if e['tag']=='input'},{FORM_FIELD})
        invalid=x.f.callback(self.source_id,'seedance_lookup',form={FORM_FIELD:x.proof['draft_id'],'seed':'999'})
        self.assertEqual(x.f.service.accept_card(invalid)['toast']['type'],'error')
        self.assertEqual(self.topic(self.source_id),topic)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)

    def test_completed_draft_remains_readable_without_repeat_button(self):
        x=self.x;job=x.enqueue_final();x.f.deliver()
        request=x.n.call('poll',tab_id=17)['job']
        bound={'task_id':job['id'],'document_id':'completed-final','tab_id':17}
        x.n.call('bind',**bound,url=request['target_url'])
        x.n.call('prepared',**bound,parameters=request['parameters'])
        permit=x.n.call('intent',**bound)['permit']
        x.n.call('submitted',**bound,permit=permit,chat_url=x.topic()['poe_url'],question_id='message-201')
        transfer=x.n.call('video_begin',**bound,permit=permit,
            question_id='message-201',answer_id='message-202',declared_size=None)['transfer_id']
        x.n.call('video_link',**bound,transfer_id=transfer,
            url='https://pfst.cf2.poecdn.net/base/video/synthetic_final',checked_at_ms=int(time.time()*1000))
        x.n.call('cleaned',**bound,tab_closed=False);x.f.deliver()
        sid=self.current();found=self.lookup(sid)
        self.assertEqual(found['toast']['type'],'success',found)
        self.assertIn('已完成1080p',json.dumps(found,ensure_ascii=False))
        self.assertNotIn('seedance_selected_final',{b.get('value',{}).get('action') for b in all_buttons(found)})
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)

    def test_lookup_can_select_cleared_pre_submit_failure_without_rewriting_old_task(self):
        x=self.x;x.enqueue_final();failed=x.fail_final_before_intent();sid=self.current()
        found=self.lookup(sid);confirmed=x.f.service.accept_card(self.confirmation(sid,found))
        self.assertEqual(confirmed['toast']['type'],'success',confirmed)
        self.assertEqual(x.job(failed['id']),failed)
        new_id=x.f.row('SELECT final_task_id FROM daily_seedance_drafts')['final_task_id']
        self.assertNotEqual(new_id,failed['id'])
        self.assertEqual(x.job(new_id)['session_id'],self.source_id)
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],3)

    def test_selection_storage_scope_and_source_proof_are_rechecked_on_render(self):
        x=self.x;sid=self.current();found=self.lookup(sid);callback=self.confirmation(sid,found)
        card=x.f.row('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC LIMIT 1',(sid,))
        with x.f.store.transaction() as c:
            saved=self.lookup_state(sid);saved['scope']='someone-else'
            c.execute('UPDATE runtime_health SET value=? WHERE key=?',(json.dumps(saved),LOOKUP_PREFIX+card['id']))
            self.assertIsNone(lookup_selection(c,self.topic(sid),card))
        self.assertEqual(x.f.service.accept_card(callback)['toast']['type'],'error')
        self.lookup(sid)
        with x.f.store.transaction() as c:
            c.execute("UPDATE daily_seedance_drafts SET draft_id='different_original_id' WHERE source_task_id=?",(x.source_task_id,))
        result=x.f.service.accept_card(x.f.callback(sid,'status'))
        self.assertIn('未找到本人已确认的草稿',json.dumps(result,ensure_ascii=False))
        self.assertNotIn('原草稿配置',json.dumps(result,ensure_ascii=False))
        self.assertEqual(x.f.row('SELECT COUNT(*) n FROM tasks')['n'],1)


if __name__=='__main__':unittest.main()
