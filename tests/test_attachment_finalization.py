from contextlib import contextmanager
import copy
import json
from pathlib import Path
import sqlite3
from unittest.mock import patch

from bridge.attachment_finalization import AUDIT_TYPE, STATE
from bridge.attachment_completion import AUDIT_TYPE as ANSWER_AUDIT
from bridge.attachment_transfer import canonical,sha256
from bridge.domain import BridgeError
from test_attachment_completion import CompletionFixture


class AttachmentFinalizationTests(CompletionFixture):
    def finalized(self):
        self.succeeded()
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        files=[row for row in self.rows('attachment_files') if row['draft_id']==self.draft_id]
        grant=next(row for row in self.rows('attachment_upload_grants') if row['consumed_task_id']==self.task_id)
        self.assertEqual(draft['state'],STATE);self.assertIsNotNone(draft['manifest']);self.assertTrue(draft['question'])
        self.assertTrue(all(row['state']==STATE and row['file_key'] is None for row in files))
        self.assertEqual(grant['revoked'],1)
        records=self.audits(AUDIT_TYPE);self.assertEqual(len(records),1)
        record=json.loads(records[0]['decision']);completion=json.loads(self.audits(ANSWER_AUDIT)[0]['decision'])
        self.assertEqual(record['completion_id'],completion['completion_id'])
        self.assertEqual(record['completion_sha256'],sha256(canonical(completion)))
        self.assertFalse(record['quota_restored']);self.assertFalse(record['poe_resubmitted'])
        self.assertFalse(record['cache_deletion_verified']);self.assertFalse(record['server_deletion_verified'])
        return draft,files,grant,record

    def test_answer_and_finalized_metadata_commit_together_without_erasing_frozen_evidence(self):
        host=self.start_complete();before={row['id']:copy.deepcopy(row) for row in self.rows('attachment_drafts')}
        original_files={row['id']:copy.deepcopy(row) for row in self.rows('attachment_files')};used=self.used()
        host.complete_answer(self.complete);draft,files,_,_=self.finalized()
        self.assertEqual(draft,{**before[self.draft_id],'state':'COMPLETED'})
        for file in files:self.assertEqual(file,{**original_files[file['id']],'state':'COMPLETED','file_key':None})
        self.assertEqual(self.used(),used)
        self.assertTrue(all(self.drafts._path(file['id']).is_file() for file in files))

    def test_first_new_topic_after_completion_is_allowed_and_keeps_the_old_answer(self):
        host=self.start_complete();self.assertFalse(self.send('/new')['ok'])
        host.complete_answer(self.complete);self.finalized()
        result=self.send('/new');self.assertTrue(result['ok'],result)
        current=next(row for row in self.rows('poe_text_current') if row['scope']==self.scope.key())
        self.assertNotEqual(current['session_id'],self.original_session);self.finalized()

    def test_next_draft_is_not_blocked_by_the_completed_batch(self):
        host=self.start_complete();host.complete_answer(self.complete);self.finalized()
        result=self.send('/files new');self.assertTrue(result['ok'],result)
        self.assertNotEqual(result['draft_id'],self.draft_id)
        self.assertEqual(next(row['state'] for row in self.rows('attachment_drafts') if row['id']==self.draft_id),'COMPLETED')

    def test_existing_sweep_removes_completed_cache_but_retains_answer_history_and_outbox(self):
        host=self.start_complete();host.complete_answer(self.complete);_,files,_,_=self.finalized()
        before={table:self.rows(table) for table in ('tasks','outbox','poe_execution','poe_text_sessions','review_audit')}
        self.drafts.sweep()
        self.assertTrue(all(not self.drafts._path(file['id']).exists() for file in files))
        self.assertEqual(before,{table:self.rows(table) for table in before});self.finalized()

    def test_locked_cache_deletion_stays_pending_and_does_not_reopen_a_question(self):
        host=self.start_complete();host.complete_answer(self.complete);_,files,_,_=self.finalized()
        path=self.drafts._path(files[0]['id']);original=Path.unlink
        def locked(target,*args,**kwargs):
            if target==path:raise PermissionError('synthetic locked file')
            return original(target,*args,**kwargs)
        with patch.object(Path,'unlink',locked):self.drafts.sweep()
        self.assertTrue(path.exists());self.finalized()
        self.drafts.sweep();self.assertFalse(path.exists());self.finalized()
        self.assertEqual(len(self.result_rows()),1)

    def test_unknown_outbox_does_not_require_attachment_retention_or_reinvoke_poe(self):
        host=self.start_complete();host.complete_answer(self.complete)
        self.assertTrue(self.gateway.poll_once());self.transport.fail=True
        with self.assertLogs('bridge',level='ERROR'):self.assertTrue(self.gateway.poll_once())
        self.assertEqual(self.result_rows()[0]['state'],'DELIVERY_UNKNOWN')
        self.drafts.sweep();self.finalized();self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.result_rows()),1)

    def test_success_survives_lost_commit_ack_with_batch_already_finalized(self):
        host=self.start_complete();original=self.store.transaction;once=[True]
        @contextmanager
        def lost():
            with original() as c:yield c
            if once[0]:once[0]=False;raise OSError('synthetic commit acknowledgement lost')
        with host._mutex,patch.object(self.store,'transaction',lost):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_COMPLETION_FAILED'):host.complete_answer(self.complete)
        self.finalized();self.reopen_service();self.drafts.sweep();self.finalized()
        self.assertTrue(self.gateway.poll_once());self.assertTrue(self.gateway.poll_once());self.assertFalse(self.gateway.poll_once())
        self.assertEqual(sum(row['content']=='[Poe / GPT-5.4-Nano]\n海星73' for row in self.transport.items),1)

    def test_unknown_question_keeps_ready_files_and_active_batch_for_review(self):
        host=self.start_complete();host.close();self.no_result();self.drafts.sweep()
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        self.assertEqual(draft['state'],'SEALED');self.assertEqual(self.audits(AUDIT_TYPE),[])
        files=[row for row in self.rows('attachment_files') if row['draft_id']==self.draft_id]
        self.assertTrue(all(row['state']=='READY' and self.drafts._path(row['id']).is_file() for row in files))

    def test_duplicate_completion_does_not_recreate_batch_audit_or_cache(self):
        host=self.start_complete();host.complete_answer(self.complete);self.drafts.sweep();before=self.rows('review_audit')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_COMPLETION_ALREADY_CLOSED'):host.complete_answer(self.complete)
        self.assertEqual(self.rows('review_audit'),before);self.finalized()
        self.assertEqual(list(self.drafts.directory.iterdir()),[])

    def test_preexisting_finalization_record_cannot_be_repaired_by_resubmission(self):
        host=self.start_complete()
        with host._mutex,self.store.transaction() as c:
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                (AUDIT_TYPE,self.task_id,'SEALED','{}',1))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_FINALIZATION_ALREADY_RECORDED'):host.complete_answer(self.complete)
        self.no_result();self.assertEqual(len(self.audits(AUDIT_TYPE)),1)
        self.assertEqual(next(row['state'] for row in self.rows('attachment_drafts') if row['id']==self.draft_id),'SEALED')


def rollback(table,action,condition):
    def test(self):
        host=self.start_complete();original=self.store.transaction;first=[True]
        @contextmanager
        def injected():
            with original() as c:
                if first[0]:
                    first[0]=False
                    c.execute(f'CREATE TEMP TRIGGER batch_fail BEFORE {action} ON {table} WHEN {condition} '
                        "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with host._mutex,patch.object(self.store,'transaction',injected):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_COMPLETION_FAILED'):host.complete_answer(self.complete)
        self.no_result();self.assertEqual(self.audits(AUDIT_TYPE),[])
        self.assertEqual(next(row['state'] for row in self.rows('attachment_drafts') if row['id']==self.draft_id),'SEALED')
        files=[row for row in self.rows('attachment_files') if row['draft_id']==self.draft_id]
        self.assertTrue(all(row['state']=='READY' and self.drafts._path(row['id']).is_file() for row in files))
    return test

for table,action,condition in (
    ('review_audit','INSERT',"NEW.object_type='attachment_batch_completed'"),
    ('attachment_drafts','UPDATE',"NEW.state='COMPLETED'"),
    ('attachment_files','UPDATE',"NEW.state='COMPLETED'"),
    ('attachment_upload_grants','UPDATE',"NEW.revoked=1"),
):setattr(AttachmentFinalizationTests,'test_rollback_at_'+table,rollback(table,action,condition))
