"""Typed Host transaction checks with synthetic server-side cost fixtures only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import time
import unittest
import uuid
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_host import VideoHost
from bridge.poe_video_observations import VideoDraft, VideoPosted, VideoPreparation, VideoProgress
from bridge.poe_video_records import canonical, check_record, record_key
from bridge.poe_video_request import ENTRY_URL
from bridge.poe_video_result import (LocationSource, PageLocationObservation, context_from_request)
from bridge.poe_video_service import GENERATION
import test_poe_video_service as service_fixture


class VideoHostTests(unittest.TestCase):
    rows = service_fixture.VideoServiceTests.rows
    values = service_fixture.VideoServiceTests.values
    initialize = service_fixture.VideoServiceTests.initialize
    request_for = service_fixture.VideoServiceTests.request_for
    state = service_fixture.VideoServiceTests.state
    synthetic_cost = service_fixture.VideoServiceTests.synthetic_cost
    enqueue = service_fixture.VideoServiceTests.enqueue

    def setUp(self):
        service_fixture.VideoServiceTests.setUp(self)
        self.executor = ProcessLock(self.root / '.local/browser-executor.lock').__enter__()
        self.addCleanup(self.executor.__exit__, None, None, None)
        self.host = VideoHost(self.store, self.owner, executor_lock=self.executor, clock=lambda: self.now)
        self.context = context_from_request(self.request, tab_id=17, document_id='synthetic-document')

    def preparation(self):
        return VideoPreparation(self.context, ENTRY_URL, dict(GENERATION), True, 0, 0, False, int(self.now*1000))

    def draft(self):
        return VideoDraft(self.context, ENTRY_URL, dict(GENERATION), self.message.text, 0, 0, False, int(self.now*1000))

    def posted_observation(self):
        context = replace(self.context, poe_user_message_id='message-501')
        location = PageLocationObservation(context, 'https://poe.com/chat/SyntheticOmni01', LocationSource.BROWSER_LOCATION)
        return VideoPosted(context, location, self.message.text, False, int(self.now*1000))

    def progress(self, *, video_count=0, completion=False):
        posted = self.posted_observation()
        return VideoProgress(posted.context, posted.location, self.message.text, video_count,
                             completion, False, int(self.now*1000))

    def queued(self):
        with self.synthetic_cost(): return self.enqueue()

    def claimed(self):
        self.queued(); self.now = 151
        with self.synthetic_cost(): result = self.host.claim(self.task_id)
        self.lease = result['job']['lease']
        return result

    def prepared(self):
        self.claimed(); self.now = 155
        with self.synthetic_cost(): return self.host.prepare(self.task_id, self.lease, self.preparation())

    def intent(self):
        self.prepared(); self.now = 160
        with self.synthetic_cost(): result = self.host.submit_intent(self.task_id, self.lease, self.draft())
        self.permit = result['permit']
        return result

    def posted(self):
        self.intent(); self.now = 165
        return self.host.submitted(self.task_id, self.lease, self.permit, self.posted_observation())

    def test_default_cost_verifier_blocks_claim_without_a_lease_or_execution(self):
        self.queued(); before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.host.claim(self.task_id)
        self.assertEqual(self.state(), before); self.assertEqual(self.values('execution'), [])

    def test_claim_freezes_deadline_and_never_reissues_the_active_lease(self):
        result = self.claimed(); before = self.state()
        self.assertEqual(result['job']['deadline_ms'], 200000)
        self.assertFalse(result['video_submission_allowed'])
        self.assertEqual(self.values('execution')[0]['phase'], 'CLAIMED')
        self.assertIsNone(self.values('execution')[0]['document_id'])
        self.assertTrue(self.host.claim(self.task_id)['blocked'])
        self.assertEqual(self.state(), before)

    def test_fifo_head_or_foreign_running_task_cannot_be_skipped_or_recovered(self):
        self.queued()
        with self.store.transaction() as c:
            c.execute('INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,?,?,?)',
                      ('1'*32, self.owner.key(), 'QUEUED', '{}', 90))
        with self.assertRaisesRegex(BridgeError, 'FIFO_HEAD_MISMATCH'): self.host.claim(self.task_id)
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='RUNNING',lease='foreign',lease_until=1 WHERE id=?", ('1'*32,))
        before = self.state()
        self.assertTrue(self.host.claim(self.task_id)['blocked'])
        self.assertEqual(self.host.recover_owned()['recovered'], 0)
        self.assertEqual(self.state(), before)

    def test_prepare_requires_typed_fresh_empty_page_and_frozen_controls(self):
        self.claimed(); self.now = 155; before = self.state(); observation = self.preparation()
        cases = [({'ready':True}, 'TYPE_REQUIRED'), (replace(observation, empty_draft=False), 'DRAFT_NOT_EMPTY'),
            (replace(observation, generation={**GENERATION,'resolution':'4K'}), 'PARAMETERS_MISMATCH'),
            (replace(observation, attachment_count=1), 'BLANK_PAGE_REQUIRED'),
            (replace(observation, message_count=True), 'BLANK_PAGE_REQUIRED'),
            (replace(observation, blocked=True), 'PAGE_BLOCKED'),
            (replace(observation, observed_at_ms=140000), 'OBSERVATION_STALE')]
        with self.synthetic_cost():
            for value, code in cases:
                with self.subTest(code=code), self.assertRaisesRegex(BridgeError, code):
                    self.host.prepare(self.task_id, self.lease, value)
        self.assertEqual(self.state(), before)

    def test_prepare_persists_original_document_before_any_submit_permit(self):
        self.assertTrue(self.prepared()['prepared'])
        execution = self.values('execution')[0]
        self.assertEqual((execution['phase'], execution['tab_id'], execution['document_id']),
                         ('PREPARED',17,'synthetic-document'))
        self.assertIsNone(execution['permit_sha256'])
        self.assertEqual(self.values('job')[0]['phase'], 'PREPARED')

    def test_restored_default_cost_gate_blocks_intent_after_synthetic_preparation(self):
        self.prepared(); self.now = 160; before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'):
            self.host.submit_intent(self.task_id, self.lease, self.draft())
        self.assertEqual(self.state(), before)

    def test_intent_rejects_changed_question_document_and_page(self):
        self.prepared(); self.now = 160; before = self.state(); observation = self.draft()
        with self.synthetic_cost():
            for value, code in [(replace(observation, question='changed'), 'QUESTION_CHANGED'),
                (replace(observation, context=replace(self.context, document_id='other-document')), 'DOCUMENT_CHANGED'),
                (replace(observation, url='https://poe.com/chat/OtherChat01'), 'BLANK_PAGE_REQUIRED')]:
                with self.subTest(code=code), self.assertRaisesRegex(BridgeError, code):
                    self.host.submit_intent(self.task_id, self.lease, value)
        self.assertEqual(self.state(), before)

    def test_one_committed_intent_returns_one_permit_and_cannot_be_replayed(self):
        result = self.intent(); before = self.state()
        self.assertEqual(self.values('execution')[0]['permit_sha256'], hashlib.sha256(result['permit'].encode()).hexdigest())
        self.assertFalse(result['automatic_retry'])
        with self.assertRaisesRegex(BridgeError, 'EXECUTION_CHANGED'):
            self.host.submit_intent(self.task_id, self.lease, self.draft())
        self.assertEqual(self.state(), before)

    def test_concurrent_intent_calls_cannot_issue_two_permits(self):
        self.prepared(); self.now = 160
        def send(_):
            try: return self.host.submit_intent(self.task_id, self.lease, self.draft())
            except BridgeError as error: return error.code
        with self.synthetic_cost(), ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(send, range(2)))
        self.assertEqual(sum(type(row) is dict for row in results), 1)
        self.assertIn('POE_VIDEO_EXECUTION_CHANGED', results)
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_commit_with_lost_permit_reply_retains_intent_and_recovers_to_review(self):
        self.prepared(); self.now = 160
        original = self.store.transaction
        @contextmanager
        def drop_after_commit():
            with original() as c: yield c
            raise RuntimeError('synthetic reply lost after commit')
        with self.synthetic_cost(), patch.object(self.store, 'transaction', drop_after_commit):
            with self.assertRaisesRegex(RuntimeError, 'reply lost'):
                self.host.submit_intent(self.task_id, self.lease, self.draft())
        execution = self.values('execution')[0]
        self.assertEqual(execution['phase'], 'SUBMIT_INTENT')
        self.now = 165
        result = self.host.recover_owned()
        self.assertEqual(result['results'][0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0], execution)
        self.assertEqual(self.values('grant')[0]['used'], 1)
        self.assertFalse(result['automatic_resume'])

    def test_failure_before_intent_commit_rolls_back_proof_without_refunding_enqueue(self):
        self.prepared(); self.now = 160; before = self.state(); update = self.host.records.update
        def fail_job(c, kind, original, **changes):
            if kind == 'job' and changes.get('phase') == 'SUBMIT_INTENT': raise RuntimeError('synthetic intent transaction failure')
            return update(c, kind, original, **changes)
        with self.synthetic_cost(), patch.object(self.host.records, 'update', side_effect=fail_job):
            with self.assertRaisesRegex(RuntimeError, 'intent transaction failure'):
                self.host.submit_intent(self.task_id, self.lease, self.draft())
        self.assertEqual(self.state(), before); self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_posted_question_is_persisted_and_notified_before_video_completion(self):
        result = self.posted()
        self.assertEqual(result['state'], 'SUBMITTED'); self.assertFalse(result['video_completion_verified'])
        execution = self.values('execution')[0]
        self.assertEqual(execution['user_message_id'], 'message-501')
        self.assertEqual(self.values('notice')[0]['status'], 'SUBMITTED')
        self.assertIn('正在等待页面结果', self.values('notice')[0]['content'])
        self.assertIsNone(self.rows('tasks')[0]['result'])
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')

    def test_posted_callback_requires_permit_and_trusted_original_location(self):
        self.intent(); self.now = 165; before = self.state(); observation = self.posted_observation()
        with self.assertRaisesRegex(BridgeError, 'PERMIT_MISMATCH'):
            self.host.submitted(self.task_id, self.lease, '0'*32, observation)
        body = replace(observation, location=replace(observation.location, source=LocationSource.MESSAGE_BODY))
        with self.assertRaisesRegex(BridgeError, 'LOCATION_SOURCE_REJECTED'):
            self.host.submitted(self.task_id, self.lease, self.permit, body)
        self.assertEqual(self.state(), before)

    def test_late_posted_evidence_is_kept_but_does_not_resume_observation(self):
        self.intent(); self.now = 201
        result = self.host.submitted(self.task_id, self.lease, self.permit, self.posted_observation())
        self.assertEqual(result['state'], 'NEEDS_REVIEW')
        self.assertEqual(result['code'], 'POE_VIDEO_OBSERVATION_EXPIRED')
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMITTED')
        self.assertEqual(self.values('execution')[0]['user_message_id'], 'message-501')
        self.assertEqual(len(self.values('notice')), 2)
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_pending_observation_is_rate_limited_and_never_extends_deadline(self):
        self.posted(); self.now = 169; before = self.state()
        with self.assertRaisesRegex(BridgeError, 'OBSERVATION_TOO_SOON'):
            self.host.observe(self.task_id, self.lease, self.progress())
        self.assertEqual(self.state(), before)
        self.now = 170
        result = self.host.observe(self.task_id, self.lease, self.progress())
        self.assertEqual(result['remaining_observations'], 179)
        self.assertEqual(result['deadline_ms'], 200000)
        self.assertEqual(self.values('execution')[0]['observation_count'], 1)
        self.assertEqual(self.rows('tasks')[0]['lease_until'], 200)

    def test_visible_video_or_completion_flag_without_profile_stops_for_review(self):
        self.posted(); self.now = 170
        result = self.host.observe(self.task_id, self.lease, self.progress(video_count=1, completion=True))
        self.assertEqual(result['state'], 'NEEDS_REVIEW')
        self.assertEqual(result['code'], 'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
        self.assertFalse(result['video_completion_verified'])
        self.assertIsNone(self.rows('tasks')[0]['result'])
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMITTED')
        self.assertTrue(any(row['status']=='NEEDS_REVIEW' for row in self.values('notice')))

    def test_document_change_after_submission_preserves_original_proof_and_stops(self):
        self.posted(); self.now = 170; before = self.values('execution')[0]
        observation = self.progress()
        changed = replace(observation, context=replace(observation.context, document_id='other-document'))
        result = self.host.observe(self.task_id, self.lease, changed)
        self.assertEqual(result['state'], 'NEEDS_REVIEW')
        self.assertEqual(result['code'], 'POE_VIDEO_DOCUMENT_CHANGED')
        self.assertEqual(self.values('execution')[0], before)

    def test_deadline_expiry_stops_without_reissuing_permission_or_refunding(self):
        self.posted(); self.now = 200
        result = self.host.observe(self.task_id, self.lease, self.progress())
        self.assertEqual(result['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('grant')[0]['used'], 1)
        self.assertTrue(self.host.claim(self.task_id)['blocked'])

    def test_observation_count_limit_and_counter_reset_are_enforced(self):
        self.posted(); self.now = 170
        with patch('bridge.poe_video_host.MAX_OBSERVATIONS', 1):
            self.host.observe(self.task_id, self.lease, self.progress())
            self.now = 175
            result = self.host.observe(self.task_id, self.lease, self.progress())
        self.assertEqual(result['state'], 'NEEDS_REVIEW')
        with self.store.transaction() as c:
            execution = self.records.find(c, 'execution', task_id=self.task_id)
            with self.assertRaises(BridgeError): self.records.update(c, 'execution', execution, observation_count=0, updated=180)
            with self.assertRaises(BridgeError): check_record('execution', {**execution,'observation_count':181}, self.owner)

    def test_restart_before_intent_cancels_local_work_without_issuing_a_permit(self):
        self.claimed(); self.now = 155
        result = self.host.recover_owned()
        self.assertEqual(result['results'][0]['state'], 'CANCELLED')
        self.assertFalse(result['results'][0]['server_cancellation_verified'])
        self.assertIsNone(self.values('execution')[0]['permit_sha256'])
        self.assertEqual(self.values('grant')[0]['used'], 1)
        before = self.state()
        self.assertEqual(self.host.recover_owned()['recovered'], 0)
        self.assertEqual(self.state(), before)

    def test_wrong_lease_or_corrupt_recovery_binding_cannot_modify_an_execution(self):
        self.intent(); before = self.state()
        with self.assertRaisesRegex(BridgeError, 'EXECUTION_CHANGED'):
            self.host.fail(self.task_id, '0'*32, 'POE_VIDEO_PROCESS_RESTART')
        self.assertEqual(self.state(), before)
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET lease=? WHERE id=?', ('2'*32,self.task_id))
        corrupted = self.state()
        with self.assertRaisesRegex(BridgeError, 'EXECUTION_CHANGED'): self.host.recover_owned()
        self.assertEqual(self.state(), corrupted)

    def test_status_outbox_failure_cannot_drop_the_committed_submit_intent(self):
        self.intent(); self.now = 165; before = self.state()
        with patch.object(self.store, 'emit', side_effect=RuntimeError('synthetic posted notice failure')):
            with self.assertRaisesRegex(RuntimeError, 'posted notice failure'):
                self.host.submitted(self.task_id, self.lease, self.permit, self.posted_observation())
        self.assertEqual(self.state(), before)
        self.now = 170
        self.assertEqual(self.host.recover_owned()['results'][0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMIT_INTENT')

    def _terminate_at_intent_boundary(self, stage):
        self.prepared()
        self.executor.__exit__(None, None, None)
        self.lock.__exit__(None, None, None)
        token = uuid.uuid4().hex
        marker = {'kind':'synthetic_video_intent_fault_v1', 'root':str(self.root.resolve()), 'token':token,
                  'stage':stage, 'task_id':self.task_id, 'lease':self.lease}
        (self.root/'.synthetic-video-process.json').write_text(json.dumps(marker), encoding='utf-8')
        command = [sys.executable, '-X', 'utf8', str(Path(__file__).with_name('poe_video_host_process.py')),
                   '--root', str(self.root), '--token', token, '--stage', stage]
        child = subprocess.Popen(command, cwd=Path(__file__).resolve().parents[1], stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT, creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        try:
            signal = self.root/'.synthetic-video-process-stage.json'
            deadline = time.monotonic()+15
            while not signal.exists() and child.poll() is None and time.monotonic()<deadline:
                time.sleep(.02)
            if not signal.exists():
                if child.poll() is None: child.terminate()
                output = child.communicate(timeout=5)[0]
                self.fail('owned synthetic child missed fault boundary: '+output.decode('utf-8', errors='replace'))
            observed = json.loads(signal.read_text(encoding='utf-8'))
            self.assertEqual(observed, {'stage':stage,'token':token,'synthetic_only':True})
            child.terminate()
            output = child.communicate(timeout=5)[0]
            self.assertNotEqual(child.returncode, 0)
            self.assertEqual(output, b'')
        finally:
            if child.poll() is None:
                child.kill(); child.communicate(timeout=5)
            if child.stdout is not None: child.stdout.close()
        self.executor = ProcessLock(self.root/'.local/browser-executor.lock').__enter__()
        self.addCleanup(self.executor.__exit__, None, None, None)
        self.host = VideoHost(self.store, self.owner, executor_lock=self.executor, clock=lambda:165)

    def test_owned_process_termination_before_commit_rolls_back_intent(self):
        self._terminate_at_intent_boundary('before_commit')
        execution = self.values('execution')[0]
        self.assertEqual(execution['phase'], 'PREPARED')
        self.assertIsNone(execution['permit_sha256'])
        self.assertEqual(self.host.recover_owned()['results'][0]['state'], 'CANCELLED')
        self.assertEqual(self.values('grant')[0]['used'], 1)

    def test_owned_process_termination_after_commit_preserves_intent_without_reissuing(self):
        self._terminate_at_intent_boundary('after_commit')
        execution = self.values('execution')[0]
        self.assertEqual(execution['phase'], 'SUBMIT_INTENT')
        self.assertIsNotNone(execution['permit_sha256'])
        self.assertEqual(self.host.recover_owned()['results'][0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0], execution)
        self.assertEqual(self.values('grant')[0]['used'], 1)
        self.assertTrue(self.host.claim(self.task_id)['blocked'])


if __name__ == '__main__':
    unittest.main()
