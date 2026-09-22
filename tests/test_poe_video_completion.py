"""Synthetic transaction fixtures only; no real video/profile is fabricated."""
from contextlib import contextmanager
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict, replace
import sqlite3
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.poe_video_completion import complete_video, review_completion
from bridge.poe_video_records import digest
from bridge.poe_video_result import LocationSource, PageLocationObservation
import test_poe_video_host as fixture


class VideoCompletionTests(unittest.TestCase):
    rows = fixture.VideoHostTests.rows
    values = fixture.VideoHostTests.values
    initialize = fixture.VideoHostTests.initialize
    request_for = fixture.VideoHostTests.request_for
    state = fixture.VideoHostTests.state
    synthetic_cost = fixture.VideoHostTests.synthetic_cost
    enqueue = fixture.VideoHostTests.enqueue
    setUp = fixture.VideoHostTests.setUp
    preparation = fixture.VideoHostTests.preparation
    draft = fixture.VideoHostTests.draft
    posted_observation = fixture.VideoHostTests.posted_observation
    progress = fixture.VideoHostTests.progress
    queued = fixture.VideoHostTests.queued
    claimed = fixture.VideoHostTests.claimed
    prepared = fixture.VideoHostTests.prepared
    intent = fixture.VideoHostTests.intent
    posted = fixture.VideoHostTests.posted

    def observed(self):
        return self.progress(video_count=1, completion=True)

    def synthetic_completion(self):
        def verified(context, reference, observation):
            self.assertEqual(context, self.posted_observation().context)
            self.assertEqual(reference.page_url, 'https://poe.com/chat/SyntheticOmni01')
            self.assertEqual(observation.video_count, 1)
            self.assertTrue(observation.completion_marker_visible)
            return {'profile_id':'synthetic-transaction-only', 'evidence_sha256':digest({
                'context':asdict(context), 'page_url':reference.page_url, 'question':observation.question,
                'observed_at_ms':observation.observed_at_ms, 'video_count':1, 'completion_marker_visible':True})}
        return patch('bridge.poe_video_completion.verify_completion', side_effect=verified)

    def completed(self):
        self.posted(); self.now = 170
        with self.synthetic_completion():
            return complete_video(self.host,self.task_id,self.lease,self.observed())

    def paused(self):
        self.posted(); self.now = 170
        self.host.fail(self.task_id,self.lease,'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
        return self.review()

    def review(self):
        before = self.state()
        result = review_completion(self.host,self.task_id)
        self.assertEqual(before,self.state())
        self.assertTrue(result['read_only'])
        self.assertFalse(result['generation_allowed'])
        self.assertFalse(result['usage_restored'])
        return {'operator':self.owner.key(),'reason':'核对原合成任务，不重发。','snapshot_sha256':result['snapshot_sha256']}

    def test_visible_video_and_completion_flags_cannot_unlock_default_verifier(self):
        self.posted(); self.now = 170; before = self.state()
        with self.assertRaisesRegex(BridgeError,'COMPLETION_PROFILE_UNVERIFIED'):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state()); self.assertEqual(self.values('completion'),[])
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_patching_old_reference_verifier_alone_is_not_a_completion_profile(self):
        self.posted(); self.now = 170; before = self.state()
        with patch('bridge.poe_video_completion.require_verified_completion'), \
                self.assertRaisesRegex(BridgeError,'COMPLETION_PROFILE_UNVERIFIED'):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_verified_fixture_commits_one_bound_result_and_one_original_chat_receipt(self):
        result = self.completed()
        self.assertEqual(result['state'],'COMPLETED'); self.assertFalse(result['already_committed'])
        value = self.values('completion')[0]; task = self.rows('tasks')[0]
        self.assertEqual(task['state'],'SUCCEEDED'); self.assertEqual(task['finished'],170)
        self.assertEqual(task['result'],value['content'])
        self.assertEqual(self.values('job')[0]['phase'],'COMPLETED')
        self.assertEqual(self.values('job')[0]['notice_status'],'SUBMITTED')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMITTED')
        receipts = [row for row in self.rows('outbox') if row['id']==value['outbox_id']]
        self.assertEqual(len(receipts),1); self.assertEqual(receipts[0]['content'],value['content'])
        self.assertEqual(receipts[0]['chat_id'],self.owner.chat_id)
        self.assertIn('https://poe.com/chat/SyntheticOmni01',value['content'])
        self.assertIn('未向飞书上传视频文件',value['content'])
        self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(self.rows('poe_text_grants')[0]['used'],2)

    def test_completed_task_cannot_reenter_host_observation_or_receive_another_permit(self):
        self.completed(); before=self.state()
        for action in (lambda:self.host.observe(self.task_id,self.lease,self.observed()),
                       lambda:self.host.submit_intent(self.task_id,self.lease,self.draft())):
            with self.assertRaises(BridgeError): action()
        self.assertEqual(before,self.state())
        self.assertEqual(self.host.recover_owned()['recovered'],0)

    def test_invalid_lease_question_document_location_or_flags_do_not_call_profile(self):
        self.posted(); self.now=170; valid=self.observed()
        cases=[replace(valid,question='different'),replace(valid,context=replace(valid.context,document_id='other')),
               replace(valid,blocked=True),replace(valid,observed_at_ms=164000),replace(valid,observed_at_ms=171000),
               replace(valid,video_count=0),replace(valid,video_count=2),replace(valid,completion_marker_visible=False),
               replace(valid,location=PageLocationObservation(valid.context,valid.location.url,LocationSource.MESSAGE_BODY)),
               replace(valid,location=PageLocationObservation(valid.context,'https://poe.com/chat/OtherChat01',LocationSource.BROWSER_LOCATION))]
        before=self.state()
        with self.synthetic_completion() as profile:
            for observation in cases:
                with self.subTest(observation=observation),self.assertRaises(BridgeError):
                    complete_video(self.host,self.task_id,self.lease,observation)
            with self.assertRaises(BridgeError):complete_video(self.host,self.task_id,'0'*32,valid)
        profile.assert_not_called();self.assertEqual(before,self.state())

    def test_deadline_and_grant_expiry_cannot_be_extended_by_completion(self):
        self.posted(); self.now=201; before=self.state()
        with self.synthetic_completion() as profile,self.assertRaises(BridgeError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        profile.assert_not_called();self.assertEqual(before,self.state())

    def test_profile_return_is_strict_data_and_not_a_boolean(self):
        self.posted();self.now=170;before=self.state()
        for value in (None,True,{}, {'profile_id':'fake','evidence_sha256':'x'},
                      {'profile_id':'fake','evidence_sha256':'a'*64,'url':'https://example.com'}):
            with patch('bridge.poe_video_completion.verify_completion',return_value=value),self.assertRaises(BridgeError):
                complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_proof_that_settles_late_rolls_back_without_closing_or_resending(self):
        self.posted();self.now=170;observation=self.observed();before=self.state()
        def slow(*_):
            self.now=176
            return {'profile_id':'synthetic','evidence_sha256':'a'*64}
        with patch('bridge.poe_video_completion.verify_completion',side_effect=slow),self.assertRaisesRegex(BridgeError,'OBSERVATION_STALE'):
            complete_video(self.host,self.task_id,self.lease,observation)
        self.assertEqual(before,self.state())

    def test_failure_after_completion_row_insert_rolls_back_all_business_rows(self):
        self.posted();self.now=170;before=self.state();original=self.host.records.insert
        def interrupted(c,kind,value):
            result=original(c,kind,value)
            if kind=='completion':raise RuntimeError('synthetic interruption after receipt record')
            return result
        with self.synthetic_completion(),patch.object(self.host.records,'insert',side_effect=interrupted),self.assertRaises(RuntimeError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_failure_after_outbox_insert_rolls_back_completion_and_task(self):
        self.posted();self.now=170;before=self.state();original=self.store.emit
        def interrupted(*args):
            original(*args);raise RuntimeError('synthetic interruption after outbox')
        with self.synthetic_completion(),patch.object(self.store,'emit',side_effect=interrupted),self.assertRaises(RuntimeError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_failed_task_update_rolls_back_receipt_and_completion_record(self):
        self.posted();self.now=170
        # Deny the intended write on the same disposable connection, without
        # adding a temp database that violates the store's identity checks.
        original=self.store.transaction
        @contextmanager
        def fault():
            with original() as c:
                c.set_authorizer(lambda action,table,column,*_: sqlite3.SQLITE_DENY
                                 if action==sqlite3.SQLITE_UPDATE and table=='tasks' and column=='state'
                                 else sqlite3.SQLITE_OK)
                yield c
        before=self.state()
        with self.synthetic_completion(),patch.object(self.store,'transaction',fault),self.assertRaises(sqlite3.DatabaseError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_concurrent_completion_returns_one_frozen_receipt(self):
        self.posted();self.now=170
        with self.synthetic_completion() as profile,ThreadPoolExecutor(max_workers=2) as pool:
            pending=[pool.submit(complete_video,self.host,self.task_id,self.lease,self.observed()) for _ in range(2)]
            results=[item.result() for item in pending]
        self.assertEqual(profile.call_count,1)
        self.assertEqual(sorted(item['already_committed'] for item in results),[False,True])
        self.assertEqual(results[0]['outbox_id'],results[1]['outbox_id'])
        self.assertEqual(len(self.values('completion')),1)

    def test_failure_after_job_update_rolls_back_success_and_receipt(self):
        self.posted();self.now=170;before=self.state();original=self.host.records.update
        def interrupted(c,kind,value,**changes):
            result=original(c,kind,value,**changes)
            if kind=='job' and changes.get('phase')=='COMPLETED':raise RuntimeError('synthetic interruption after job')
            return result
        with self.synthetic_completion(),patch.object(self.host.records,'update',side_effect=interrupted),self.assertRaises(RuntimeError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        self.assertEqual(before,self.state())

    def test_lost_commit_reply_keeps_result_and_duplicate_reads_without_reverification(self):
        self.posted();self.now=170;original=self.store.transaction
        @contextmanager
        def lost_reply():
            with original() as c:yield c
            raise RuntimeError('synthetic lost return after commit')
        with self.synthetic_completion(),patch.object(self.store,'transaction',lost_reply),self.assertRaises(RuntimeError):
            complete_video(self.host,self.task_id,self.lease,self.observed())
        before=self.state();self.now=250
        with patch('bridge.poe_video_completion.verify_completion',side_effect=AssertionError('must not verify or regenerate')):
            result=complete_video(self.host,self.task_id,self.lease,None)
        self.assertTrue(result['already_committed']);self.assertEqual(before,self.state())

    def test_unknown_delivery_keeps_same_result_and_original_outbox_without_new_send(self):
        result=self.completed()
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE id=?",(result['outbox_id'],))
        before=self.state();self.now=260
        duplicate=complete_video(self.host,self.task_id,self.lease,None)
        self.assertEqual(duplicate['outbox_id'],result['outbox_id']);self.assertEqual(before,self.state())
        self.assertEqual(len(self.values('completion')),1)

    def test_receipt_and_completed_job_are_immutable(self):
        self.completed();before=self.state()
        with self.store.transaction() as c:
            value=self.host.records.find(c,'completion',task_id=self.task_id)
            with self.assertRaisesRegex(BridgeError,'IMMUTABLE'):
                self.host.records.update(c,'completion',value,content='different')
            job=self.host.records.require_job(c,self.task_id)
            with self.assertRaisesRegex(BridgeError,'IMMUTABLE'):
                self.host.records.update(c,'job',job,updated=171)
        self.assertEqual(before,self.state())

    def test_missing_success_record_or_outbox_is_not_recreated(self):
        self.completed();value=self.values('completion')[0]
        with self.store.transaction() as c:c.execute('DELETE FROM outbox WHERE id=?',(value['outbox_id'],))
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'OUTBOX_MISMATCH'):
            complete_video(self.host,self.task_id,self.lease,None)
        self.assertEqual(before,self.state())

    def test_changed_result_text_is_not_accepted_as_original_completion(self):
        self.completed()
        with self.store.transaction() as c:c.execute("UPDATE tasks SET result='changed' WHERE id=?",(self.task_id,))
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'COMPLETION_TASK_CHANGED'):
            complete_video(self.host,self.task_id,self.lease,None)
        self.assertEqual(before,self.state())

    def test_paused_original_task_requires_exact_read_only_review_and_real_profile(self):
        review=self.paused();self.now=250;before=self.state()
        with self.assertRaisesRegex(BridgeError,'COMPLETION_PROFILE_UNVERIFIED'):
            complete_video(self.host,self.task_id,self.lease,self.observed(),review=review)
        self.assertEqual(before,self.state())
        with self.synthetic_completion():
            result=complete_video(self.host,self.task_id,self.lease,self.observed(),review=review)
        self.assertEqual(result['state'],'COMPLETED')
        self.assertEqual(self.values('grant')[0]['expires'],200)
        self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(self.values('execution')[0]['observe_until'],200)
        self.assertEqual(self.values('job')[0]['first_error'],'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
        self.assertEqual(self.values('completion')[0]['previous_phase'],'NEEDS_REVIEW')
        self.assertEqual(self.values('completion')[0]['previous_snapshot_sha256'],review['snapshot_sha256'])

    def test_review_cannot_rebind_owner_document_or_original_chat(self):
        review=self.paused();self.now=250;before=self.state()
        with self.synthetic_completion() as profile:
            for changes in ({'operator':'a'*64},{'snapshot_sha256':'b'*64},{'reason':''}):
                with self.assertRaises(BridgeError):
                    complete_video(self.host,self.task_id,self.lease,self.observed(),review={**review,**changes})
            with self.assertRaises(BridgeError):
                complete_video(self.host,self.task_id,self.lease,self.observed())
        profile.assert_not_called();self.assertEqual(before,self.state())

    def test_review_snapshot_change_is_detected_without_refunding_or_reopening(self):
        review=self.paused();self.now=250
        with self.store.transaction() as c:
            grant=self.host.records.find(c,'grant',id=self.grant_id)
            self.host.records.update(c,'grant',grant,revoked=True)
        before=self.state()
        with self.synthetic_completion() as profile,self.assertRaisesRegex(BridgeError,'REVIEW_STALE'):
            complete_video(self.host,self.task_id,self.lease,self.observed(),review=review)
        profile.assert_not_called();self.assertEqual(before,self.state())

    def test_unknown_submit_intent_cannot_be_promoted_to_completed_by_review(self):
        self.intent();self.now=170;self.host.fail(self.task_id,self.lease,'POE_VIDEO_CONNECTION_LOST')
        before=self.state()
        with self.assertRaisesRegex(BridgeError,'POSTED_REQUIRED'):review_completion(self.host,self.task_id)
        self.assertEqual(before,self.state())

    def test_closed_unconfirmed_cannot_be_reopened_even_with_new_observation(self):
        self.paused()
        with self.store.transaction() as c:
            old={kind:self.host.records.find(c,kind,**({'id':self.grant_id} if kind=='grant' else {'task_id':self.task_id}))
                 for kind in ('job','execution','grant')}
            self.host.records.close_without_retry(c,self.task_id,operator=self.owner,reason='保留未知，不重发。',
                                                  expected_snapshot_sha256=digest(old),now=175)
        self.now=250;before=self.state()
        with self.synthetic_completion() as profile,self.assertRaises(BridgeError):
            complete_video(self.host,self.task_id,self.lease,self.observed(),
                           review={'operator':self.owner.key(),'reason':'no reopen','snapshot_sha256':'a'*64})
        profile.assert_not_called();self.assertEqual(before,self.state())


if __name__=='__main__':unittest.main()
