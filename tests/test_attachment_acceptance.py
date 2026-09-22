from contextlib import contextmanager
import copy
import json
import time
from unittest.mock import patch

from bridge.attachment_acceptance import AttachmentAcceptanceRepository,AUDIT_TYPE,FORMAT,load_case
from bridge.attachment_repository import AttachmentJobRepository
from bridge.attachment_transfer import canonical,sha256
from bridge.domain import BridgeError,Incoming
from bridge.poe_test import BOT,ENTRY,fingerprint
from test_attachment_repository import RepositoryFixture


class AcceptanceFixture(RepositoryFixture):
    def setUp(self):
        super().setUp()
        self.base_repo=self.repo
        self.case_path=self.root/'.local/attachment-acceptance.json'
        manifest=json.loads(self.rows('attachment_drafts')[0]['manifest'])
        self.case={'format':FORMAT,'case_id':'d'*32,'scope':self.policy['scope'],
            'grant_id':self.policy['grant_id'],'policy_sha256':fingerprint(self.policy),
            'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),'expires_at':min(time.time()+600,self.policy['expires_at']),
            'max_questions':1,'purpose':'synthetic admission regression','question':manifest['question'],
            'files':[{k:file[k] for k in ('name','size','sha256','mime')} for file in manifest['files']],
            'synthetic':True,'stop_on_unknown':True}
        self.write_case()
        self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
        self.preview_health={**self.preview_health,'attachment_acceptance_case':self.repo.case_sha256}
        self.store.set_health(self.preview_health)

    def write_case(self):self.case_path.write_bytes(canonical(self.case))
    def case_records(self):return [row for row in self.rows('review_audit') if row['object_type']==AUDIT_TYPE]
    def session_id(self):return self.rows('attachment_drafts')[0]['session_id']
    def assert_unused(self):
        self.assertEqual(self.used(),0);self.assertEqual(self.rows('tasks'),[])
        self.assertEqual(self.rows('attachment_upload_jobs'),[]);self.assertEqual(self.case_records(),[])


class AttachmentAcceptanceTests(AcceptanceFixture):
    def test_exact_frozen_case_enqueues_and_claims_one_original_first_turn(self):
        result=self.enqueue();claim=self.claim_upload(result['task_id'])
        self.assertEqual(self.used(),1);self.assertEqual(claim['task_id'],result['task_id'])
        records=self.case_records();self.assertEqual(len(records),1)
        record=json.loads(records[0]['decision']);self.assertEqual(record['task_id'],result['task_id'])
        self.assertEqual(record['case_sha256'],sha256(canonical(self.case)))

    def test_nonempty_history_is_rejected_before_upload_grant_or_quota(self):
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_sessions SET history=? WHERE id=?',('[{"synthetic":"history"}]',self.session_id()))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_FIRST_TURN_REQUIRED'):self.approve()
        self.assertEqual(self.rows('attachment_upload_grants'),[]);self.assert_unused()

    def test_chat_url_without_history_is_still_not_an_empty_topic(self):
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_sessions SET chat_url=? WHERE id=?',('https://poe.com/chat/synthetic1234',self.session_id()))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_FIRST_TURN_REQUIRED'):self.approve()
        self.assert_unused()

    def test_topic_changed_after_approval_is_rechecked_before_charge(self):
        grant=self.approve()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_sessions SET chat_url=? WHERE id=?',('https://poe.com/chat/synthetic1234',self.session_id()))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_FIRST_TURN_REQUIRED'):self.enqueue(grant)
        self.assert_unused();self.assertIsNone(self.rows('attachment_upload_grants')[0]['consumed_task_id'])

    def test_any_different_question_or_file_metadata_is_rejected_before_charge(self):
        original=copy.deepcopy(self.case)
        for kind in ('question','name','size','sha256'):
            with self.subTest(kind=kind):
                self.case=copy.deepcopy(original)
                if kind=='question':self.case['question']='another synthetic question'
                else:self.case['files'][0][kind]={'name':'different.txt','size':24,'sha256':'0'*64}[kind]
                self.write_case();self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
                self.store.set_health({**self.preview_health,'attachment_acceptance_case':self.repo.case_sha256})
                with self.assertRaisesRegex(BridgeError,'ATTACHMENT_SYNTHETIC_CASE_MISMATCH'):self.approve()
                self.assert_unused()

    def test_default_preview_heartbeat_cannot_activate_acceptance(self):
        health={k:v for k,v in self.preview_health.items() if k!='attachment_acceptance_case'}
        self.store.set_health(health)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_GATEWAY_REQUIRED'):self.approve()
        self.assert_unused()

    def test_changed_case_file_stops_original_repository_without_adopting_new_scope(self):
        self.case['purpose']='changed synthetic case';self.write_case()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_CHANGED'):self.approve()
        self.assert_unused()

    def test_expired_or_wrong_policy_case_is_rejected_without_renewal(self):
        self.case['expires_at']=time.time()-1;self.write_case()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_EXPIRED'):load_case(self.root)
        self.assert_unused()
        self.case['expires_at']=time.time()+600;self.case['policy_sha256']='0'*64;self.write_case()
        self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
        self.store.set_health({**self.preview_health,'attachment_acceptance_case':self.repo.case_sha256})
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED'):self.approve()
        self.assert_unused()

    def test_expiry_inspection_keeps_validation_and_never_enables_admission(self):
        self.case.update(created_at=time.time()-120,expires_at=time.time()-60);self.write_case()
        case,digest=load_case(self.root,allow_expired=True)
        self.assertEqual(case,self.case);self.assertEqual(digest,sha256(canonical(self.case)))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_EXPIRED'):load_case(self.root)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_EXPIRED'):self.approve()
        self.case['files'][0]['sha256']='invalid';self.write_case()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_INVALID'):load_case(self.root,allow_expired=True)
        self.assert_unused()

    def test_case_cannot_extend_a_shorter_existing_policy(self):
        self.policy['expires_at']=time.time()+30
        self.path.write_text(json.dumps(self.policy),encoding='utf-8')
        policy_hash=fingerprint(self.policy)
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_grants SET policy_hash=? WHERE id=?',(policy_hash,self.policy['grant_id']))
        self.case['policy_sha256']=policy_hash;self.case['expires_at']=time.time()+60;self.write_case()
        self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
        self.store.set_health({**self.preview_health,'poe_policy_hash':policy_hash,'attachment_acceptance_case':self.repo.case_sha256})
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED'):self.approve()
        self.assert_unused()

    def test_original_duplicate_receipt_does_not_charge_a_second_time(self):
        grant=self.approve();first=self.enqueue(grant)
        second=self.enqueue(grant)
        self.assertTrue(second['duplicate']);self.assertEqual(first['task_id'],second['task_id'])
        self.assertEqual(self.used(),1);self.assertEqual(len(self.case_records()),1)

    def test_new_source_message_cannot_reuse_consumed_case(self):
        grant=self.approve();self.enqueue(grant)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED'):
            self.enqueue(grant,mid='another-source')
        self.assertEqual(self.used(),1);self.assertEqual(len(self.rows('tasks')),1)

    def test_case_audit_failure_rolls_back_task_budget_and_consumption(self):
        grant=self.approve();transaction=self.store.transaction
        @contextmanager
        def fail():
            with transaction() as c:
                c.execute("CREATE TEMP TRIGGER no_case BEFORE INSERT ON review_audit WHEN NEW.object_type='attachment_synthetic_case' "
                    "BEGIN SELECT RAISE(ABORT,'synthetic'); END")
                yield c
        with patch.object(self.store,'transaction',fail):
            with self.assertRaises(Exception):self.enqueue(grant)
        self.assert_unused();self.assertIsNone(self.rows('attachment_upload_grants')[0]['consumed_task_id'])

    def test_case_audit_is_not_invented_for_a_task_created_through_the_old_entry(self):
        grant=self.approve()
        message=Incoming(self.scope,'upload-command','/files send '+grant)
        original=self.base_repo.enqueue(message,grant)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_RECORD_REQUIRED'):self.enqueue(grant)
        self.assertEqual(self.used(),1);self.assertEqual(self.case_records(),[])
        self.assertEqual(self.rows('tasks')[0]['id'],original['task_id'])

    def test_native_claim_requires_the_same_case_audit_as_the_queued_task(self):
        result=self.enqueue()
        with self.store.transaction() as c:
            c.execute('DELETE FROM review_audit WHERE object_type=?',(AUDIT_TYPE,))
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED'):self.claim_upload(result['task_id'])
        self.assertEqual(self.rows('tasks')[0]['state'],'QUEUED');self.assertEqual(self.used(),1)

    def test_duplicate_json_keys_unknown_fields_and_extra_question_budget_are_rejected(self):
        original=copy.deepcopy(self.case)
        for key,value in (('max_questions',2),('synthetic',False),('stop_on_unknown',False),('unexpected','x')):
            with self.subTest(key=key):
                self.case={**original,key:value};self.write_case()
                with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_INVALID'):load_case(self.root)
        raw=canonical(original).decode();self.case_path.write_text(raw[:-1]+',"max_questions":1}',encoding='utf-8')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_INVALID'):load_case(self.root)
        self.assert_unused()
