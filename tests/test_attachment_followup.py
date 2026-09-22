from contextlib import closing
import copy
import json
from types import SimpleNamespace
from unittest.mock import patch

from bridge.attachment_followup import configure, confirmed_origin, page_evidence, PATH
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError, Incoming, Scope
from bridge.owner_mixed_entry import mixed_status
from bridge.poe_text import history_hash
from attachment_followup_fixture import FollowupFixture


class AttachmentFollowupTests(FollowupFixture):
    def test_default_off_and_explicit_opt_in_is_read_only_to_quota(self):
        before = self.used()
        self.assertEqual(self.command(self.runtime, 'ordinary question')['code'], 'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')
        self.assertFalse(mixed_status(self.root)['attachment_topic_text_followup'])
        self.enable()
        self.assertTrue(mixed_status(self.root)['attachment_topic_text_followup'])
        self.assertEqual(self.used(), before)
        with self.assertRaisesRegex(BridgeError, 'OPT_IN_EXISTS'): configure(self.root, self.origin_id)

    def test_first_and_multiple_followups_keep_original_files_and_no_upload(self):
        self.enable()
        original_uploads = self.rows('attachment_upload_jobs')
        original_files = self.rows('attachment_files')
        for index in range(2):
            self.claim('synthetic continuation '+str(index))
            self.assertEqual(len(self.job['history']), index+1)
            self.assertEqual(self.job['target_url'], self.original['chat_url'])
            self.assertEqual(self.job['attachment_followup']['origin_task_id'], self.origin_id)
            self.finish('synthetic answer '+str(index))
        self.assertEqual(self.rows('attachment_upload_jobs'), original_uploads)
        self.assertEqual(self.rows('attachment_files'), original_files)
        self.assertEqual(self.used(), 4)
        self.assertEqual(len([r for r in self.rows('review_audit') if r['object_type']=='attachment_followup_submit_intent']), 2)

    def test_duplicate_new_source_is_one_task_one_quota(self):
        self.enable(); first = self.send('new question', mid='followup-duplicate')
        repeated = self.send('new question', mid='followup-duplicate')
        self.assertEqual(first['task_id'], repeated['task_id']); self.assertTrue(repeated['duplicate'])
        self.assertEqual(self.used(), 3)

    def test_new_detaches_future_questions_but_keeps_queued_snapshot(self):
        self.enable(); first = self.send('in flight continuation')
        frozen = self.store.task(first['task_id'])['snapshot']
        self.assertTrue(self.send('/new')['ok'])
        self.assertEqual(self.store.task(first['task_id'])['snapshot'], frozen)
        self.claim(); self.finish('old session answer')
        second = self.send('new topic question')
        snap = json.loads(self.store.task(second['task_id'])['snapshot'])
        self.assertNotIn('attachment_followup', snap)
        self.assertNotEqual(snap['session_id'], self.origin_snapshot['session_id'])

    def test_other_scope_and_session_cannot_borrow_origin(self):
        self.enable(); before = self.used()
        for scope in (Scope('app','tenant','alice','other-chat'), Scope('app','tenant','bob','chat-alice'),
                      Scope('other','tenant','alice','chat-alice'), Scope('app','other','alice','chat-alice')):
            with self.assertRaises(BridgeError): self.send('foreign question', scope=scope)
        gate=json.loads((self.root/PATH).read_text(encoding='utf-8'));gate['session_id']='f'*32
        (self.root/PATH).write_bytes(canonical(gate))
        self.assertFalse(self.send('foreign session')['ok'])
        self.assertEqual(self.used(), before)

    def test_frozen_parameters_survive_settings_changed_before_and_after_queue(self):
        self.enable(); self.assertTrue(self.send('/set verbosity "high"')['ok'])
        self.claim('original attachment settings')
        self.assertEqual(self.job['parameters'], self.origin_snapshot['settings'])
        self.assertEqual(self.job['parameter_version'], self.origin_snapshot['config_version'])
        self.assertTrue(self.send('/set reasoning_effort "high"')['ok'])
        self.finish('same parameters')

    def test_unknown_origin_is_never_enabled(self):
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (self.origin_id,))
        with self.assertRaisesRegex(BridgeError, 'ORIGIN_UNCONFIRMED'): configure(self.root, self.origin_id)
        self.assertEqual(self.used(), 2)

    def test_missing_or_changed_retained_files_block_admission(self):
        self.enable()
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_files SET sha256=? WHERE draft_id=?", ('f'*64,self.origin_snapshot['draft_id']))
        result = self.send('do not ignore changed file')
        self.assertFalse(result['ok']); self.assertEqual(self.used(), 2)

    def test_missing_completion_journal_blocks_admission(self):
        self.enable()
        with self.store.transaction() as c:
            c.execute("DELETE FROM review_audit WHERE object_type='attachment_answer_complete' AND object_id=?", (self.origin_id,))
        self.assertFalse(self.send('no proof')['ok']); self.assertEqual(self.used(), 2)

    def test_changed_original_answer_or_history_blocks_claim(self):
        self.enable(); self.assertTrue(self.send('frozen pending')['ok'])
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET result='wrong answer' WHERE id=?", (self.origin_id,))
        with self.assertRaises(BridgeError): self.call('claim')
        self.assertEqual(self.used(), 3)

    def test_no_followup_can_skip_unknown_prior_submission(self):
        self.enable(); self.claim('unknown followup'); self.prepare(); self.intent()
        task_id = self.job['task_id']; self.host.close()
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
        self.assertFalse(self.send('cannot continue')['ok']); self.assertEqual(self.used(), 3)
        self.assertEqual(sum(r['phase']=='SUBMIT_INTENT' for r in self.rows('poe_execution')),1)

    def test_fresh_connection_cannot_resume_unknown_followup(self):
        self.enable(); self.claim('unknown followup'); self.prepare(); self.intent(); self.host.close()
        self.text_host(); self.assertTrue(self.call('claim')['blocked'])
        self.assertEqual(self.used(), 3)

    def test_missing_page_proof_cannot_prepare(self):
        self.enable(); self.claim('requires attachment page evidence')
        with self.assertRaisesRegex(BridgeError, 'PAGE_EVIDENCE_REQUIRED'):
            self.call('prepare', **self.base(), tab_id=self.original['tab_id'], target_url=self.job['target_url'],
                history_hash=history_hash(self.job['history']), empty_draft=True)
        self.assertEqual(next(r for r in self.rows('poe_execution') if r['task_id']==self.job['task_id'])['phase'],'CLAIMED')

    def test_changed_document_and_foreign_tab_are_rejected(self):
        self.enable(); self.claim('same document required')
        request = self.request('prepare', **{**self.base(),'document_id':'reloaded-document'},
            tab_id=self.original['tab_id'], target_url=self.job['target_url'], history_hash=history_hash(self.job['history']),
            empty_draft=True, attachment_evidence=page_evidence(self.job['attachment_followup']))
        with self.assertRaisesRegex(BridgeError, 'DOCUMENT_CHANGED'): self.host.respond(request)
        request['document_id']=self.original['document_id']; request['tab_id']+=1
        with self.assertRaisesRegex(BridgeError, 'DOCUMENT_CHANGED'): self.host.respond(request)

    def test_replayed_prepare_cannot_replace_evidence(self):
        self.enable(); self.claim('unchanged request')
        request=self.request('prepare', **self.base(), tab_id=self.original['tab_id'], target_url=self.job['target_url'],
            history_hash=history_hash(self.job['history']), empty_draft=True,
            attachment_evidence=page_evidence(self.job['attachment_followup']))
        first=self.host.respond(request); self.assertEqual(self.host.respond(request),first)
        request['attachment_evidence']['ui']['answer']='changed'
        with self.assertRaisesRegex(BridgeError, 'NONCE_REUSED'): self.host.respond(request)

    def test_intent_requires_second_attachment_page_proof(self):
        self.enable(); self.claim('recheck before send'); self.prepare()
        with self.assertRaisesRegex(BridgeError, 'PAGE_EVIDENCE_REQUIRED'):
            self.call('submit_intent', **self.base(), target_url=self.job['target_url'], question=self.job['question'],
                parameters=self.job['parameters'], parameter_version=self.job['parameter_version'])
        self.assertFalse(any(r['phase']=='SUBMIT_INTENT' for r in self.rows('poe_execution')))

    def test_expiry_and_budget_never_renew_or_refund(self):
        self.enable(); before=self.rows('poe_text_grants')
        with patch('bridge.attachment_followup.time',SimpleNamespace(time=lambda:self.case['expires_at'])):
            result=self.send('expired followup')
        self.assertEqual(result['code'],'ATTACHMENT_FOLLOWUP_EXPIRED')
        self.assertEqual(self.rows('poe_text_grants'),before)
        with self.store.transaction() as c: c.execute('UPDATE poe_text_grants SET used=max_messages')
        self.assertEqual(self.send('exhausted followup')['code'],'POE_TEXT_MESSAGE_LIMIT_REACHED')

    def test_failed_outbox_does_not_repeat_poe_or_reset_completed_history(self):
        self.enable(); self.claim('one answer'); task_id=self.job['task_id']; self.finish('durable answer')
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE content=?",('[Poe / GPT-5.4-Nano]\ndurable answer',))
        self.assertIsNone(self.call('claim')['job']); self.host.close(); self.text_host()
        self.assertIsNone(self.call('claim')['job'])
        self.assertEqual(self.store.task(task_id)['state'],'SUCCEEDED'); self.assertEqual(self.used(),3)

    def test_gate_removed_after_queue_cannot_be_silently_downgraded(self):
        self.enable(); self.send('bound pending'); (self.root/PATH).unlink()
        with self.assertRaisesRegex(BridgeError,'USE_NEW'): self.call('claim')
        self.assertEqual(self.used(),3)

    def test_second_pending_followup_is_refused_until_first_is_confirmed(self):
        self.enable(); self.assertTrue(self.send('first')['ok'])
        self.assertEqual(self.send('second')['code'],'ATTACHMENT_FOLLOWUP_PENDING_WORK')
        self.assertEqual(self.used(),3)

    def test_closed_unknown_submission_cannot_reopen_attachment_history(self):
        self.enable();self.claim('unknown then explicitly closed');self.prepare();self.intent();self.host.close()
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='CLOSED_UNCONFIRMED' WHERE id=?",(self.job['task_id'],))
        self.assertEqual(self.send('cannot erase unknown history')['code'],'ATTACHMENT_FOLLOWUP_HISTORY_UNCONFIRMED')
        self.assertEqual(self.used(),3)
