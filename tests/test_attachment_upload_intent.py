from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
import sqlite3
import threading
import time
from unittest.mock import patch

from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_commands import AttachmentCommandRouter
from bridge.attachment_lifecycle import AttachmentLifecycle
from bridge.attachment_startup import AttachmentStartupRecovery
from bridge.attachment_transfer import canonical, sha256
from bridge.attachment_upload_intent import AttachmentUploadIntentSession, AUDIT_TYPE
from bridge.domain import BridgeError, Incoming
from bridge.lock import ProcessLock
from bridge.poe_text import OwnerTextService
from test_attachment_schema7 import Schema7Fixture


def request_for(job, offer, manifest):
    return {'format':'attachment_upload_intent_request_v1','request_id':'c'*32,
        'transfer_id':offer['transfer_id'],'context_id':offer['context_id'],'manifest_sha256':offer['manifest_sha256'],
        'prepared_state':'FILES_READY','prepared_files':len(manifest['files']),'prepared_bytes':manifest['total_bytes'],
        **{k:job[k] for k in ('tab_id','document_id','target_url','history_sha256')},
        'ui':{'mode':'poe_attachment_ui_inspection','poe_send_enabled':False,'upload_verified':False,
            'file_bytes_verified':False,'context_verified':False,'ok':True,'code':'POE_ATTACHMENT_UI_EMPTY',
            'draft_state':'empty','visible_files':0,'exact_metadata_match':True,'send_control_enabled':False}}


class IntentFixture(Schema7Fixture):
    def setUp(self):
        super().setUp(); self.enqueue()

    def start(self, *, complete=True, **kwargs):
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        host = AttachmentUploadIntentSession(self.repo,poll_interval=1,**kwargs)
        host.__enter__(); self.addCleanup(host.close)
        offer = host.start_transfer(self.task_id,tab_id=self.job['tab_id'],document_id=self.job['document_id'],
            target_url=self.job['target_url'],observed_history_sha256=self.job['history_sha256'])
        frames = []
        if complete:
            for seq in range(20):
                frame = host.request({'transfer_id':offer['transfer_id'],'context_id':offer['context_id'],
                    'tab_id':self.job['tab_id'],'document_id':self.job['document_id'],'seq':seq})
                frames.append(frame)
                if frame['kind'] == 'end': break
            self.assertEqual(frames[-1]['kind'],'end')
        self.host,self.offer,self.frames = host,offer,frames
        self.request = request_for(self.job,offer,frames[0]['manifest']) if frames else None
        return host

    def intent_audits(self):
        return [row for row in self.rows('review_audit') if row['object_type'] == AUDIT_TYPE]

    def proof(self):
        return next(row for row in self.rows('poe_execution') if row['task_id'] == self.task_id)

    def reviewed(self, *, journal=True):
        self.assert_preserved('NEEDS_REVIEW'); self.assert_review_notice()
        self.assertEqual(len(self.intent_audits()),int(journal))
        self.assertEqual(len([r for r in self.rows('review_audit') if r['object_id'] == self.task_id
            and r['object_type'] == 'attachment_transfer']),1)
        with ProcessLock(self.root/'.local/browser-executor.lock'): pass


class AttachmentUploadIntentTests(IntentFixture):
    def test_committed_intent_binds_original_frames_document_and_consumed_grant_without_selection(self):
        host = self.start(); before = copy.deepcopy(self.request)
        reply = host.record_upload_intent(self.request)
        self.assertEqual(self.request,before)
        self.assertEqual(reply['code'],'ATTACHMENT_UPLOAD_INTENT_RECORDED')
        self.assertFalse(reply['file_selection_enabled']); self.assertFalse(reply['poe_send_enabled'])
        self.assertFalse(reply['upload_verified']); self.assertEqual(reply['deadline_ms'],self.offer['deadline_ms'])
        self.assert_preserved('RUNNING')
        job = self.rows('attachment_upload_jobs')[0]; proof = self.proof()
        self.assertEqual(job['phase'],'UPLOAD_INTENT'); self.assertEqual(proof['phase'],'ATTACHMENT_UPLOAD_INTENT')
        self.assertEqual(proof['permit'],reply['intent_id']); self.assertIsNone(proof['user_message_id'])
        record = json.loads(self.intent_audits()[0]['decision'])
        self.assertEqual(record['offer'],self.offer); self.assertEqual(record['byte_manifest'],self.frames[0]['manifest'])
        self.assertEqual(record['request'],self.request); self.assertEqual(record['request_sha256'],sha256(canonical(self.request)))
        self.assertEqual(record['binding_sha256'],sha256(canonical(json.loads(job['binding']))))
        self.assertEqual(len(record['byte_manifest']['files']),3)
        self.assertEqual(record['byte_manifest']['total_bytes'],39814)
        self.assertEqual(host.check()['state'],'OPEN'); self.assertEqual(host.status['buffered_bytes'],0)
        host.close(); self.reviewed()
        self.assertEqual(self.proof()['permit'],reply['intent_id'])

    def test_before_end_cannot_record_an_intent(self):
        host = self.start(complete=False)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_NOT_READY'): host.record_upload_intent({})
        self.reviewed(journal=False)

    def test_second_request_never_returns_a_second_receipt_or_renews_deadline(self):
        host = self.start(); first = host.record_upload_intent(self.request)
        self.request['request_id']='d'*32
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_ALREADY_RECORDED'):
            host.record_upload_intent(self.request)
        self.reviewed(); self.assertEqual(self.proof()['permit'],first['intent_id'])
        self.assertEqual(json.loads(self.intent_audits()[0]['decision'])['offer']['deadline_ms'],self.offer['deadline_ms'])

    def test_concurrent_requests_issue_at_most_one_committed_receipt_then_hold(self):
        host = self.start(); barrier = threading.Barrier(2)
        def call():
            barrier.wait()
            try: return host.record_upload_intent(copy.deepcopy(self.request))
            except BridgeError as exc: return {'code':exc.code}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _:call(),range(2)))
        self.assertEqual(sum(r.get('ok') is True for r in results),1)
        self.assertEqual({r['code'] for r in results},{'ATTACHMENT_UPLOAD_INTENT_RECORDED','ATTACHMENT_UPLOAD_INTENT_ALREADY_RECORDED'})
        self.reviewed()

    def test_caller_mutations_cannot_change_captured_offer_or_byte_manifest(self):
        host = self.start(); original=copy.deepcopy(self.request)
        self.offer['deadline_ms']+=999999
        self.frames[0]['manifest']['files'][0]['name']='changed.txt'
        reply=host.record_upload_intent(original)
        record=json.loads(self.intent_audits()[0]['decision'])
        self.assertNotEqual(record['offer']['deadline_ms'],self.offer['deadline_ms'])
        self.assertNotEqual(record['byte_manifest']['files'][0]['name'],'changed.txt')
        reply['intent_id']='e'*32; self.assertEqual(host.check()['state'],'OPEN')

    def test_write_failure_rolls_back_journal_and_phase_before_persisting_review(self):
        host=self.start()
        # Fail only the intent transaction. The separate review write remains
        # available; testing total storage loss is a different case below.
        original=self.store.transaction; once=[True]
        @contextmanager
        def failing():
            with original() as c:
                if once[0]:
                    once[0]=False
                    c.execute("CREATE TEMP TRIGGER refuse_intent BEFORE UPDATE ON poe_execution "
                        "WHEN NEW.phase='ATTACHMENT_UPLOAD_INTENT' BEGIN SELECT RAISE(ABORT,'synthetic intent failure'); END")
                yield c
        with host._mutex, patch.object(self.store,'transaction',failing):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_FAILED'): host.record_upload_intent(self.request)
        self.reviewed(journal=False); self.assertEqual(self.proof()['phase'],'ATTACHMENT_BYTES_TRANSFERRED')
        self.assertIsNone(self.proof()['permit'])

    def test_unacknowledged_committed_transaction_is_retained_and_cannot_be_reissued(self):
        host=self.start(); original=self.store.transaction; once=[True]
        @contextmanager
        def lost_commit_reply():
            with original() as c: yield c
            if once[0]: once[0]=False; raise sqlite3.OperationalError('synthetic commit acknowledgement lost')
        with patch.object(self.store,'transaction',lost_commit_reply):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_FAILED'): host.record_upload_intent(self.request)
        self.reviewed(); self.assertEqual(self.proof()['phase'],'ATTACHMENT_UPLOAD_INTENT')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_NOT_READY'): host.record_upload_intent(self.request)

    def test_clock_expiry_after_commit_returns_no_receipt_and_retains_intent_for_review(self):
        elapsed=[1000]; host=self.start(monotonic=lambda:elapsed[0]); original=self.store.transaction; once=[True]
        @contextmanager
        def expires_after_commit():
            with original() as c: yield c
            if once[0]: once[0]=False; elapsed[0]+=31000
        with patch.object(self.store,'transaction',expires_after_commit):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_HOST_TRANSFER_EXPIRED'): host.record_upload_intent(self.request)
        self.reviewed()

    def test_slow_final_authority_read_cannot_return_an_expired_receipt(self):
        elapsed=[1000];host=self.start(monotonic=lambda:elapsed[0]);original=self.repo.check_claim
        def delayed(claim):
            original(claim);elapsed[0]+=31000
        with host._mutex, patch.object(self.repo,'check_claim',delayed):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_HOST_TRANSFER_EXPIRED'):
                host.record_upload_intent(self.request)
        self.reviewed()

    def test_revoked_grant_before_record_never_creates_upload_intent(self):
        host=self.start()
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_GRANT_INVALID'): host.record_upload_intent(self.request)
        self.reviewed(journal=False)

    def test_revocation_after_record_is_detected_without_another_request(self):
        host=self.start(); host.record_upload_intent(self.request)
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        self.assertTrue(host.wait_closed(3)); self.reviewed()

    def test_forged_intent_permit_or_journal_is_detected_by_watchdog(self):
        host=self.start(); host.record_upload_intent(self.request)
        with self.store.transaction() as c: c.execute('UPDATE poe_execution SET permit=? WHERE task_id=?',('f'*32,self.task_id))
        self.assertEqual(host.check()['code'],'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED'); self.reviewed()

    def test_reset_phase_cannot_hide_an_already_committed_upload_intent(self):
        host=self.start(); host.record_upload_intent(self.request)
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_upload_jobs SET phase='BYTES_TRANSFERRED'")
            c.execute("UPDATE poe_execution SET phase='ATTACHMENT_BYTES_TRANSFERRED',permit=NULL WHERE task_id=?",(self.task_id,))
        self.assertEqual(host.check()['code'],'ATTACHMENT_UPLOAD_INTENT_STATE_CONFLICT'); self.reviewed()

    def test_noncanonical_journal_is_not_accepted(self):
        host=self.start(); host.record_upload_intent(self.request)
        with self.store.transaction() as c:
            c.execute('UPDATE review_audit SET decision=decision||? WHERE object_type=?',(' ',AUDIT_TYPE))
        self.assertEqual(host.check()['code'],'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED'); self.reviewed()

    def test_duplicate_journal_cannot_be_ignored_by_choosing_the_latest_record(self):
        host=self.start();host.record_upload_intent(self.request)
        with self.store.transaction() as c:
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) '
                'SELECT object_type,object_id,previous_state,decision,created FROM review_audit WHERE object_type=?',(AUDIT_TYPE,))
        self.assertEqual(host.check()['code'],'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED')
        self.assert_preserved('NEEDS_REVIEW');self.assert_review_notice();self.assertEqual(len(self.intent_audits()),2)

    def test_replaced_consistent_record_is_caught_by_original_session_snapshot(self):
        host=self.start();host.record_upload_intent(self.request)
        row=self.intent_audits()[0];record=json.loads(row['decision']);record['request']['request_id']='d'*32
        record['request_sha256']=sha256(canonical(record['request']))
        with self.store.transaction() as c:
            c.execute('UPDATE review_audit SET decision=? WHERE id=?',(canonical(record).decode(),row['id']))
        self.assertEqual(host.check()['code'],'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED');self.reviewed()

    def test_recovery_after_failed_review_write_preserves_intent_and_notifies_once(self):
        host=self.start(); reply=host.record_upload_intent(self.request)
        with patch.object(self.repo,'hold',side_effect=sqlite3.OperationalError('synthetic unavailable')):
            host.close()
        self.assertEqual(host.status['code'],'ATTACHMENT_REVIEW_WRITE_FAILED'); self.assert_preserved('RUNNING')
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'],1)
        self.reviewed(); self.assertEqual(self.proof()['permit'],reply['intent_id'])
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'],0)
        self.assert_review_notice()

    def test_expired_missing_policy_startup_stops_intent_without_performing_new_work(self):
        host=self.start(); host.record_upload_intent(self.request)
        with patch.object(self.repo,'hold',side_effect=sqlite3.OperationalError('synthetic unavailable')): host.close()
        saved=self.path.read_bytes()
        try:
            self.path.unlink()
            with ProcessLock(self.root/'.local/gateway.lock') as gateway, ProcessLock(self.root/'.local/browser-executor.lock') as executor:
                recovery=AttachmentStartupRecovery(self.store)
                first=recovery.retire(gateway_lock=gateway,executor_lock=executor)
                second=recovery.retire(gateway_lock=gateway,executor_lock=executor)
                self.assertEqual(first['retired'],1); self.assertEqual(second['retired'],0)
                self.assertFalse(first['new_execution_allowed']); self.assertFalse(first['quota_restored'])
        finally: self.path.write_bytes(saved)
        self.assert_preserved('NEEDS_REVIEW'); self.assert_review_notice(); self.assertEqual(len(self.intent_audits()),1)

    def test_review_can_close_without_retry_and_retains_original_intent_evidence(self):
        host=self.start(); reply=host.record_upload_intent(self.request); host.close()
        lifecycle=AttachmentLifecycle(self.store)
        with ProcessLock(self.root/'.local/gateway.lock') as gateway, ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            result=lifecycle.close_review(self.task_id,confirmed=True,gateway_lock=gateway,executor_lock=executor)
            self.assertEqual(result['state'],'CLOSED_UNCONFIRMED'); self.assertFalse(result['quota_restored'])
        self.assert_preserved('CLOSED_UNCONFIRMED'); self.assertEqual(self.proof()['permit'],reply['intent_id'])
        self.assertEqual(len(self.intent_audits()),1)

    def test_status_shows_upload_intent_while_cancel_and_clear_cannot_erase_it(self):
        host=self.start();receipt=host.record_upload_intent(self.request)
        owner=OwnerTextService(self.store,self.catalog,self.allowed,self.policy,
            parameters_enabled=True,attachment_drafts=self.drafts)
        router=AttachmentCommandRouter(self.repo,owner)
        for index,text in enumerate(('/status','/files task '+self.task_id,'/files')):
            reply=router.handle(Incoming(self.scope,'intent-status-'+str(index),text))
            self.assertTrue(reply['ok'],reply);self.assertIn('UPLOAD_INTENT',reply['text'])
        for index,text in enumerate(('/cancel '+self.task_id,'/files clear')):
            reply=router.handle(Incoming(self.scope,'intent-cancel-'+str(index),text))
            self.assertFalse(reply['ok'])
            self.assertIn(reply['code'],('ATTACHMENT_TASK_NOT_CANCELLABLE','ATTACHMENT_ACTIVE_TASK_USE_CANCEL_OR_REVIEW'))
        self.assert_preserved('RUNNING');self.assertEqual(self.proof()['permit'],receipt['intent_id'])
        self.assertEqual(host.check()['state'],'OPEN')


def invalid_request_case(change):
    def case(self):
        host=self.start(); change(self.request)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_REQUEST_INVALID'):
            host.record_upload_intent(self.request)
        self.reviewed(journal=False)
    return case


for name,change in {
    'different_document':lambda r:r.update(document_id='other-document'),
    'different_tab':lambda r:r.update(tab_id=99),
    'different_history':lambda r:r.update(history_sha256='0'*64),
    'different_manifest':lambda r:r.update(manifest_sha256='0'*64),
    'different_transfer':lambda r:r.update(transfer_id='0'*32),
    'missing_file':lambda r:r.update(prepared_files=2),
    'changed_size':lambda r:r.update(prepared_bytes=1),
    'preparation_incomplete':lambda r:r.update(prepared_state='PREPARING_FILES'),
    'unknown_field':lambda r:r.update(upload_anyway=True),
    'nonempty_draft':lambda r:r['ui'].update(code='POE_ATTACHMENT_UI_MATCH',draft_state='matching_files',visible_files=1),
    'send_permission_forged':lambda r:r['ui'].update(poe_send_enabled=True),
    'false_replaced_by_number':lambda r:r['ui'].update(upload_verified=0),
}.items():
    setattr(AttachmentUploadIntentTests,'test_reject_'+name,invalid_request_case(change))
