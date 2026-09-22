"""First-sample boundaries on disposable databases and inert source files."""
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_video_completion import complete_video, review_completion
from bridge.poe_video_first_sample import FirstSamplePurpose, freeze_first_sample
from bridge.poe_video_host import VideoHost
from bridge.poe_video_intake_records import build_intake_record
from bridge.poe_video_records import canonical, check_record, digest, record_key
from bridge.poe_video_result import LocationSource, PageLocationObservation
from bridge.poe_video_result import context_from_request
from bridge.poe_video_start import SOURCE_FILES, source_state
import test_poe_video_intake as intake_fixture
import test_poe_video_host as host_fixture
import test_poe_video_completion as completion_fixture


class FirstVideoSampleTests(unittest.TestCase):
    rows = intake_fixture.VideoIntakeTests.rows
    values = intake_fixture.VideoIntakeTests.values
    initialize = intake_fixture.VideoIntakeTests.initialize
    event = intake_fixture.VideoIntakeTests.event
    accept = intake_fixture.VideoIntakeTests.accept
    state = intake_fixture.VideoIntakeTests.state
    synthetic_cost = intake_fixture.VideoIntakeTests.synthetic_cost
    preparation = host_fixture.VideoHostTests.preparation
    draft = host_fixture.VideoHostTests.draft
    posted_observation = host_fixture.VideoHostTests.posted_observation
    progress = host_fixture.VideoHostTests.progress
    claimed = host_fixture.VideoHostTests.claimed
    prepared = host_fixture.VideoHostTests.prepared
    intent = host_fixture.VideoHostTests.intent
    posted = host_fixture.VideoHostTests.posted
    synthetic_completion = completion_fixture.VideoCompletionTests.synthetic_completion

    def setUp(self):
        intake_fixture.VideoIntakeTests.setUp(self)
        # These files are never executed or loaded into a browser.
        for name in SOURCE_FILES:
            path = self.root/name; path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({'version':'0.6.46'}) if name.endswith('manifest.json')
                            else '# Inert first-sample fixture.\n', encoding='utf-8')
        self.intake = build_intake_record(self.owner, self.plan)
        source, version = source_state(self.root)
        self.purpose = FirstSamplePurpose(self.plan['id'], self.task_id, self.intake['plan_sha256'], source, version)
        self.message = SimpleNamespace(text=self.plan['question'])

    def register_sample(self, purpose=None):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            return self.intakes.register(self.plan, executor_lock=executor,
                                        first_sample=self.purpose if purpose is None else purpose)

    def pending_sample(self):
        with self.synthetic_cost(): return self.register_sample()

    def queued(self):
        self.pending_sample()
        with self.synthetic_cost(): result = self.accept()
        self.request = self.values('job')[0]['request']
        self.context = context_from_request(self.request, tab_id=17, document_id='synthetic-document')
        self.executor = ProcessLock(self.root/'.local/browser-executor.lock').__enter__()
        self.addCleanup(self.executor.__exit__, None, None, None)
        self.host = VideoHost(self.store, self.owner, executor_lock=self.executor, clock=lambda:self.now)
        return result

    def sample(self, *, completion=False):
        self.posted(); self.now = 170
        return self.host.observe(self.task_id, self.lease, self.progress(video_count=1, completion=completion))

    def change_source(self):
        (self.root/'extension/background.js').write_text('# Different inert source fixture.\n', encoding='utf-8')

    def assert_paused_without_success(self, code):
        self.assertEqual(self.values('job')[0]['phase'], 'NEEDS_REVIEW')
        self.assertEqual(self.values('job')[0]['first_error'], code)
        self.assertEqual(self.values('execution')[0]['phase'], 'SUBMITTED')
        self.assertEqual(self.values('grant')[0]['used'], 1)
        self.assertEqual(self.values('completion'), [])
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertIsNone(self.rows('tasks')[0]['result'])

    def test_declared_purpose_cannot_bypass_default_cost_gate(self):
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.register_sample()
        self.assertEqual(self.state(), before)

    def test_pending_purpose_is_bound_but_is_not_a_grant_or_completion_profile(self):
        result = self.pending_sample(); plan = self.values('first_sample_plan')[0]
        self.assertFalse(result['video_submission_allowed']); self.assertFalse(result['grant_created'])
        self.assertEqual(plan['intake_id'], self.plan['id']); self.assertEqual(plan['case_sha256'], self.plan['case_sha256'])
        self.assertEqual(plan['source_sha256'], self.purpose.source_sha256)
        self.assertFalse(plan['completion_profile_verified']); self.assertEqual(plan['max_samples'], 1)
        self.assertEqual(self.values('grant'), []); self.assertEqual(self.values('first_sample'), [])

    def test_untyped_or_foreign_purposes_are_rejected_without_intake_write(self):
        before = self.state()
        cases = [True, {}, replace(self.purpose, intake_id='f'*32), replace(self.purpose, task_id='f'*32),
                 replace(self.purpose, plan_sha256='f'*64)]
        with self.synthetic_cost():
            for purpose in cases:
                with self.subTest(purpose=purpose), self.assertRaises(BridgeError): self.register_sample(purpose)
                self.assertEqual(self.state(), before)

    def test_frozen_source_and_version_must_match_before_registration(self):
        before = self.state()
        with self.synthetic_cost():
            for purpose in (replace(self.purpose, source_sha256='f'*64), replace(self.purpose, source_version='0.6.45')):
                with self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_SOURCE_CHANGED'): self.register_sample(purpose)
        self.assertEqual(self.state(), before)

    def test_late_cost_failure_rolls_back_both_purpose_and_intake(self):
        before = self.state()
        with patch('bridge.poe_video_intake.require_intake_cost_bound',
                   side_effect=[None, BridgeError('POE_VIDEO_COST_BOUND_UNAVAILABLE')]):
            with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.register_sample()
        self.assertEqual(self.state(), before)

    def test_purpose_cannot_be_added_to_a_consumed_normal_intake(self):
        purpose = freeze_first_sample(self.intake, self.purpose, self.owner, self.root, now=self.now)
        with self.synthetic_cost(), ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            self.intakes.register(self.plan, executor_lock=executor); self.accept()
        before = self.state()
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'INTAKE_ALREADY_CONSUMED'):
            self.records.insert(c, 'first_sample_plan', purpose)
        self.assertEqual(self.state(), before)

    def test_strict_purpose_rejects_expanded_limits_or_asserted_profile(self):
        self.pending_sample(); original = self.values('first_sample_plan')[0]
        for key, value in (('max_samples', 2), ('max_samples', True), ('max_submissions', 2),
                           ('completion_profile_verified', True), ('format', 'any-video')):
            changed = {**original, key:value}
            changed['sample_plan_sha256'] = digest({k:v for k,v in changed.items() if k!='sample_plan_sha256'})
            with self.subTest(key=key, value=value), self.assertRaises(BridgeError):
                check_record('first_sample_plan', changed, self.owner)

    def test_purpose_is_immutable_and_registration_is_not_repeatable(self):
        self.pending_sample(); before = self.state(); original = self.values('first_sample_plan')[0]
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'RECORD_IMMUTABLE'):
            self.records.update(c, 'first_sample_plan', original, expires=250)
        with self.synthetic_cost(), self.assertRaises(BridgeError): self.register_sample()
        self.assertEqual(self.state(), before)

    def test_source_change_before_intake_consumption_does_not_create_grant(self):
        self.pending_sample(); self.change_source(); before = self.state()
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_SOURCE_CHANGED'): self.accept()
        self.assertEqual(self.state(), before); self.assertEqual(self.values('grant'), [])

    def test_final_source_change_during_consumption_rolls_back_original_task(self):
        self.pending_sample(); before = self.state()
        calls = []
        def cost(intake, *, now):
            calls.append(now)
            if len(calls)==2: self.change_source()
        with self.synthetic_cost(), patch('bridge.poe_video_intake.require_intake_cost_bound', side_effect=cost):
            with self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_SOURCE_CHANGED'): self.accept()
        self.assertEqual(self.state(), before); self.assertEqual(len(calls), 2)

    def test_default_claim_still_needs_enforceable_cost_bound(self):
        self.queued(); before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COST_BOUND_UNAVAILABLE'): self.host.claim(self.task_id)
        self.assertEqual(self.state(), before)

    def test_source_change_before_claim_does_not_create_execution(self):
        self.queued(); self.change_source(); before = self.state()
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_SOURCE_CHANGED'):
            self.host.claim(self.task_id)
        self.assertEqual(self.state(), before); self.assertEqual(self.values('execution'), [])

    def test_source_change_after_preparation_never_returns_a_submit_permit(self):
        self.prepared(); self.change_source(); self.now = 160; before = self.state()
        with self.synthetic_cost(), self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_SOURCE_CHANGED'):
            self.host.submit_intent(self.task_id, self.lease, self.draft())
        self.assertEqual(self.state(), before); self.assertIsNone(self.values('execution')[0]['permit_sha256'])

    def test_one_video_stores_unverified_sample_and_pauses_atomically(self):
        result = self.sample(); sample = self.values('first_sample')[0]
        self.assertEqual(result['code'], 'POE_VIDEO_FIRST_SAMPLE_RECORDED'); self.assertFalse(result['automatic_retry'])
        self.assert_paused_without_success('POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertFalse(sample['verified']); self.assertEqual(sample['observation']['video_count'], 1)
        self.assertFalse(sample['observation']['completion_marker_visible'])
        self.assertEqual(sample['request_sha256'], self.request['request_sha256'])
        self.assertEqual(sample['chat_url'], self.posted_observation().location.url)
        self.assertEqual(self.values('execution')[0]['observation_count'], 1)
        self.assertEqual([n['status'] for n in self.values('notice')].count('NEEDS_REVIEW'), 1)

    def test_even_a_future_profile_cannot_auto_complete_first_sample(self):
        with self.synthetic_completion() as verifier: result = self.sample(completion=True)
        verifier.assert_not_called(); self.assertFalse(result['video_completion_verified'])
        self.assert_paused_without_success('POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertTrue(self.values('first_sample')[0]['observation']['completion_marker_visible'])

    def test_direct_active_completion_cannot_bypass_first_sample_review(self):
        self.posted(); self.now = 170; before = self.state()
        with self.synthetic_completion() as verifier, self.assertRaisesRegex(BridgeError, 'FIRST_SAMPLE_REVIEW_REQUIRED'):
            complete_video(self.host, self.task_id, self.lease, self.progress(video_count=1, completion=True))
        verifier.assert_not_called(); self.assertEqual(self.state(), before)

    def test_no_video_continues_only_bounded_observation_then_records_once(self):
        self.posted(); self.now = 170
        result = self.host.observe(self.task_id, self.lease, self.progress())
        self.assertEqual(result['next_action'], 'observe_only'); self.assertEqual(self.values('first_sample'), [])
        self.now = 175
        self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        self.assertEqual(self.values('execution')[0]['observation_count'], 2)
        self.assertEqual(len(self.values('first_sample')), 1)

    def test_duplicate_observation_restart_and_new_permit_cannot_repeat_sample(self):
        self.sample(); before = self.state()
        for action in (lambda:self.host.observe(self.task_id, self.lease, self.progress(video_count=1)),
                       lambda:self.host.submit_intent(self.task_id, self.lease, self.draft())):
            with self.assertRaises(BridgeError): action()
        self.assertEqual(self.host.recover_owned()['recovered'], 0)
        self.assertTrue(self.host.claim(self.task_id)['blocked']); self.assertEqual(self.state(), before)

    def test_sample_and_pause_roll_back_if_original_notice_write_fails(self):
        self.posted(); self.now = 170; before = self.state()
        with patch.object(self.host.records, 'emit_status', side_effect=RuntimeError('synthetic notice failure')):
            with self.assertRaisesRegex(RuntimeError, 'synthetic notice failure'):
                self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        self.assertEqual(self.state(), before); self.assertEqual(self.values('first_sample'), [])

    def test_lost_return_after_commit_preserves_one_sample_and_no_retry(self):
        self.posted(); self.now = 170; transaction = self.store.transaction
        @contextmanager
        def lost_return():
            with transaction() as c: yield c
            raise RuntimeError('synthetic committed response lost')
        with patch.object(self.store, 'transaction', lost_return), self.assertRaisesRegex(RuntimeError, 'response lost'):
            self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        before = self.state(); self.assertEqual(len(self.values('first_sample')), 1)
        with self.assertRaises(BridgeError): self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        self.assertEqual(self.state(), before); self.assert_paused_without_success('POE_VIDEO_FIRST_SAMPLE_RECORDED')

    def reject_observation(self, change, code):
        self.posted(); self.now = 170
        original = self.progress(video_count=1)
        result = self.host.observe(self.task_id, self.lease, change(original))
        self.assertEqual(result['code'], code); self.assertEqual(self.values('first_sample'), [])
        self.assert_paused_without_success(code)

    def test_multiple_videos_do_not_produce_sample(self):
        self.reject_observation(lambda o:replace(o, video_count=2), 'POE_VIDEO_COMPLETION_OBSERVATION_INVALID')

    def test_wrong_question_does_not_produce_sample(self):
        self.reject_observation(lambda o:replace(o, question='另一问题'), 'POE_VIDEO_QUESTION_CHANGED')

    def test_changed_document_does_not_produce_sample(self):
        self.reject_observation(lambda o:replace(o, context=replace(o.context, document_id='other-document')),
                                'POE_VIDEO_DOCUMENT_CHANGED')

    def test_changed_chat_does_not_produce_sample(self):
        self.posted(); self.now = 170; observation = self.progress(video_count=1)
        observation = replace(observation, location=PageLocationObservation(observation.context,
            'https://poe.com/chat/ForeignOmni01', LocationSource.BROWSER_LOCATION))
        result = self.host.observe(self.task_id, self.lease, observation)
        self.assertEqual(result['state'], 'NEEDS_REVIEW'); self.assertEqual(self.values('first_sample'), [])
        self.assertEqual(self.values('completion'), [])

    def test_blocked_page_does_not_produce_sample(self):
        self.reject_observation(lambda o:replace(o, blocked=True), 'POE_VIDEO_PAGE_BLOCKED')

    def test_stale_observation_does_not_produce_sample(self):
        self.reject_observation(lambda o:replace(o, observed_at_ms=164000), 'POE_VIDEO_OBSERVATION_STALE')

    def test_source_change_after_submission_preserves_original_intent_and_stops(self):
        self.posted(); self.change_source(); self.now = 170
        result = self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        self.assertEqual(result['code'], 'POE_VIDEO_FIRST_SAMPLE_SOURCE_CHANGED')
        self.assert_paused_without_success(result['code']); self.assertEqual(self.values('first_sample'), [])

    def test_old_expiry_cannot_be_extended_to_capture_sample(self):
        self.posted(); self.now = 200
        result = self.host.observe(self.task_id, self.lease, self.progress(video_count=1))
        self.assertEqual(result['code'], 'POE_VIDEO_OBSERVATION_EXPIRED'); self.assertEqual(self.values('first_sample'), [])
        self.assertEqual(self.values('execution')[0]['observe_until'], 200)
        self.assertEqual(self.values('grant')[0]['expires'], 200)

    def test_too_soon_keeps_original_state_without_sampling_or_completion(self):
        self.posted(); self.now = 169; before = self.state()
        with self.assertRaisesRegex(BridgeError, 'OBSERVATION_TOO_SOON'):
            self.host.observe(self.task_id, self.lease, self.progress(video_count=1, completion=True))
        self.assertEqual(self.state(), before)

    def test_recorded_sample_is_immutable_and_false_verification_cannot_be_flipped(self):
        self.sample(); original = self.values('first_sample')[0]; before = self.state()
        with self.store.transaction() as c, self.assertRaisesRegex(BridgeError, 'RECORD_IMMUTABLE'):
            self.records.update(c, 'first_sample', original, verified=True)
        changed = {**original, 'verified':True}
        changed['sample_sha256'] = digest({k:v for k,v in changed.items() if k!='sample_sha256'})
        with self.assertRaises(BridgeError): check_record('first_sample', changed, self.owner)
        self.assertEqual(self.state(), before)

    def test_original_review_after_expiry_and_source_update_still_needs_profile(self):
        self.sample(); self.change_source(); self.now = 250; before = self.state()
        view = review_completion(self.host, self.task_id)
        self.assertEqual(view['snapshot']['first_sample'], self.values('first_sample')[0])
        self.assertEqual(view['snapshot']['first_sample_plan'], self.values('first_sample_plan')[0])
        review = dict(operator=self.owner.key(), reason='核对同一原结果。', snapshot_sha256=view['snapshot_sha256'])
        with self.assertRaisesRegex(BridgeError, 'COMPLETION_PROFILE_UNVERIFIED'):
            complete_video(self.host, self.task_id, self.lease, self.progress(video_count=1, completion=True), review=review)
        self.assertEqual(self.state(), before)

    def test_future_verified_original_review_completes_without_refund_or_new_task(self):
        self.sample(); self.change_source(); self.now = 250
        plan = self.values('first_sample_plan')[0]; sample = self.values('first_sample')[0]
        grant = self.values('grant')[0]; execution = self.values('execution')[0]
        view = review_completion(self.host, self.task_id)
        review = dict(operator=self.owner.key(), reason='仅原提交结果的合成核对。', snapshot_sha256=view['snapshot_sha256'])
        with self.synthetic_completion():
            result = complete_video(self.host, self.task_id, self.lease, self.progress(video_count=1, completion=True), review=review)
        self.assertEqual(result['state'], 'COMPLETED'); self.assertEqual(len(self.rows('tasks')), 1)
        self.assertEqual(self.values('grant'), [grant]); self.assertEqual(self.values('execution'), [execution])
        self.assertEqual(self.values('first_sample_plan'), [plan]); self.assertEqual(self.values('first_sample'), [sample])
        self.assertEqual(self.values('completion')[0]['previous_phase'], 'NEEDS_REVIEW')

    def test_review_snapshot_covers_original_sample_fields(self):
        self.sample(); self.now = 250; view = review_completion(self.host, self.task_id)
        original = self.values('first_sample')[0]; changed = deepcopy(original)
        changed['observation']['completion_marker_visible'] = True
        changed['sample_sha256'] = digest({k:v for k,v in changed.items() if k!='sample_sha256'})
        # Simulate an external replacement, never an allowed ledger mutation.
        with self.store.transaction() as c:
            c.execute('UPDATE meta SET value=? WHERE key=?', (canonical(changed), record_key('first_sample', original)))
        before = self.state(); review = dict(operator=self.owner.key(), reason='原样本核对。', snapshot_sha256=view['snapshot_sha256'])
        with self.synthetic_completion() as verifier, self.assertRaisesRegex(BridgeError, 'REVIEW_STALE'):
            complete_video(self.host, self.task_id, self.lease, self.progress(video_count=1, completion=True), review=review)
        verifier.assert_not_called(); self.assertEqual(self.state(), before)

    def test_only_submit_intent_is_still_unknown_and_cannot_be_reviewed_as_posted(self):
        self.intent(); self.now = 170; self.host.fail(self.task_id, self.lease, 'SYNTHETIC_SUBMIT_UNKNOWN')
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'COMPLETION_POSTED_REQUIRED'): review_completion(self.host, self.task_id)
        self.assertEqual(self.state(), before); self.assertEqual(self.values('first_sample'), [])

    def test_duplicate_original_source_after_expiry_does_not_create_new_sample_or_grant(self):
        self.sample(); self.change_source(); self.now = 250; before = self.state()
        result = self.accept()
        self.assertTrue(result['duplicate']); self.assertEqual(self.state(), before)


if __name__ == '__main__': unittest.main()
