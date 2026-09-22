"""Offline data contracts only; no fabricated successful video observations."""
from dataclasses import FrozenInstanceError, replace
import unittest

from bridge.domain import BridgeError, Scope
from bridge import poe_video_result as video


class VideoReferenceTests(unittest.TestCase):
    def setUp(self):
        self.context = video.FrozenVideoContext(
            task_id='1' * 32, bot_id=video.OMNI_BOT,
            scope=Scope('synthetic_app', 'synthetic_tenant', 'synthetic_owner', 'synthetic_chat'),
            session_id='2' * 32, tab_id=17, document_id='synthetic-document-1',
            source_message_id='om_synthetic_prompt', snapshot_sha256='3' * 64)
        self.url = 'https://poe.com/chat/SyntheticChat01'
        self.observation = video.PageLocationObservation(
            self.context, self.url, video.LocationSource.BROWSER_LOCATION)

    def bind(self, context=None, observation=None, **kwargs):
        return video.bind_page_reference(
            self.context if context is None else context,
            self.observation if observation is None else observation, **kwargs)

    def test_location_reference_retains_frozen_identity_and_does_not_claim_completion(self):
        reference = self.bind()
        self.assertEqual(reference.context, self.context)
        self.assertEqual(reference.page_url, self.url)
        self.assertEqual(len(reference.binding_sha256), 64)
        text = video.render_page_reference(self.context, reference)
        self.assertIn(self.url, text)
        self.assertIn('仅供核对，视频结果尚未核验', text)
        self.assertIn('原已登录 Poe 的 Chrome', text)
        self.assertIn('未向飞书上传视频文件', text)
        with self.assertRaisesRegex(BridgeError, 'COMPLETION_PROFILE_UNVERIFIED'):
            video.require_verified_completion(self.context, reference)

    def test_chat_identifier_boundaries_match_existing_supported_format(self):
        for length in (8, 64):
            with self.subTest(length=length):
                url = 'https://poe.com/chat/' + 'a' * length
                self.assertEqual(self.bind(observation=replace(self.observation, url=url)).page_url, url)

    def test_url_allowlist_rejects_shares_entries_cdn_secrets_and_normalization(self):
        invalid = [
            'https://poe.com/' + video.OMNI_BOT, 'https://poe.com/s/SyntheticChat01',
            'https://poe.com/share/SyntheticChat01', 'https://pfst.cf2.poecdn.net/video.mp4',
            self.url + '?token=synthetic', self.url + '#video', self.url + '/', self.url + '\n',
            ' ' + self.url, self.url + ' ', self.url.replace('https:', 'http:'),
            self.url.replace('https:', 'HTTPS:'), self.url.replace('poe.com', 'poe.com.evil.invalid'),
            self.url.replace('poe.com', 'poe.com:443'), self.url.replace('poe.com', 'owner@poe.com'),
            self.url.replace('/chat/', '/chat/%53'), 'https://poe.com/chat/中文引用123456',
            'https://poe.com/chat/' + 'a' * 7, 'https://poe.com/chat/' + 'a' * 65,
            'https://poe.com/chat/abc_defg', 'javascript:alert(1)', '//poe.com/chat/SyntheticChat01',
            None, True, {'url': self.url},
        ]
        for url in invalid:
            with self.subTest(url=url), self.assertRaisesRegex(BridgeError, 'PAGE_URL_REJECTED'):
                self.bind(observation=replace(self.observation, url=url))

    def test_legal_body_url_is_rejected_instead_of_promoted_to_location(self):
        for source in (video.LocationSource.MESSAGE_BODY, 'browser_location', True, None):
            with self.subTest(source=source), self.assertRaisesRegex(BridgeError, 'LOCATION_SOURCE_REJECTED'):
                self.bind(observation=replace(self.observation, source=source))

    def test_self_described_dicts_and_booleans_are_not_contexts_or_observations(self):
        for context in (True, {'task_id': self.context.task_id}, self.context.scope):
            with self.subTest(context=context), self.assertRaisesRegex(BridgeError, 'CONTEXT_REQUIRED'):
                self.bind(context=context)
        for observation in (True, {'url': self.url, 'source': 'browser_location', 'complete': True}):
            with self.subTest(observation=observation), self.assertRaisesRegex(BridgeError, 'LOCATION_REQUIRED'):
                self.bind(observation=observation)

    def test_every_frozen_task_reference_is_checked_against_observation(self):
        changes = {'task_id': '4' * 32, 'session_id': '5' * 32, 'tab_id': 18,
                   'document_id': 'another-document', 'source_message_id': 'om_other_prompt',
                   'snapshot_sha256': '6' * 64, 'poe_user_message_id': 'message-99'}
        for name, value in changes.items():
            with self.subTest(name=name), self.assertRaisesRegex(BridgeError, 'CONTEXT_MISMATCH'):
                self.bind(observation=replace(self.observation, context=replace(self.context, **{name: value})))

    def test_app_tenant_user_and_chat_cannot_redirect_reference(self):
        for name in ('app_id', 'tenant_key', 'user_id', 'chat_id'):
            changed = replace(self.context, scope=replace(self.context.scope, **{name: 'other_identity'}))
            with self.subTest(name=name), self.assertRaisesRegex(BridgeError, 'CONTEXT_MISMATCH'):
                self.bind(observation=replace(self.observation, context=changed))

    def test_wrong_bot_and_malformed_contexts_are_rejected(self):
        changes = [('bot_id', 'GPT-5.4-Nano'), ('bot_id', video.OMNI_BOT.lower()),
                   ('task_id', 'a' * 31), ('session_id', True), ('tab_id', True), ('tab_id', 0),
                   ('tab_id', 17.0), ('document_id', 'doc\n'), ('source_message_id', '<a href="bad">'),
                   ('snapshot_sha256', 'A' * 64), ('poe_user_message_id', 'message-0')]
        for name, value in changes:
            with self.subTest(name=name, value=value), self.assertRaisesRegex(BridgeError, 'CONTEXT_INVALID'):
                self.bind(context=replace(self.context, **{name: value}))
        with self.assertRaisesRegex(BridgeError, 'SCOPE_INVALID'):
            self.bind(context=replace(self.context, scope=replace(self.context.scope, chat_id='chat\n')))

    def test_existing_page_binding_cannot_move_to_another_legal_chat(self):
        self.assertEqual(self.bind(bound_page_url=self.url), self.bind())
        with self.assertRaisesRegex(BridgeError, 'PAGE_BINDING_CHANGED'):
            self.bind(bound_page_url='https://poe.com/chat/AnotherChat01')
        with self.assertRaisesRegex(BridgeError, 'PAGE_URL_REJECTED'):
            self.bind(bound_page_url='https://poe.com/share/AnotherChat01')

    def test_reference_hash_detects_url_or_context_tampering(self):
        original = self.bind()
        tampered = [replace(original, page_url='https://poe.com/chat/AnotherChat01'),
                    replace(original, binding_sha256='0' * 64)]
        for reference in tampered:
            with self.subTest(reference=reference), self.assertRaisesRegex(BridgeError, 'REFERENCE_CHANGED'):
                video.render_page_reference(self.context, reference)
        changed = replace(original, context=replace(self.context, tab_id=18))
        with self.assertRaisesRegex(BridgeError, 'CONTEXT_MISMATCH'):
            video.render_page_reference(self.context, changed)

    def test_reference_binding_hash_changes_with_each_owner_and_task_context(self):
        original_hash = self.bind().binding_sha256
        for context in (replace(self.context, task_id='7' * 32),
                        replace(self.context, scope=replace(self.context.scope, user_id='other_owner')),
                        replace(self.context, session_id='8' * 32)):
            bound = self.bind(context=context, observation=replace(self.observation, context=context))
            self.assertNotEqual(bound.binding_sha256, original_hash)

    def test_context_and_reference_are_immutable_value_objects(self):
        with self.assertRaises(FrozenInstanceError):
            self.context.task_id = '7' * 32
        reference = self.bind()
        with self.assertRaises(FrozenInstanceError):
            reference.page_url = 'https://poe.com/chat/AnotherChat01'

    def test_completion_never_accepts_a_flag_or_self_reported_dictionary(self):
        for value in (True, False, {'complete': True, 'data_complete': True, 'url': self.url}):
            with self.subTest(value=value), self.assertRaisesRegex(BridgeError, 'REFERENCE_REQUIRED'):
                video.require_verified_completion(self.context, value)


class VideoStatusTests(unittest.TestCase):
    setUp = VideoReferenceTests.setUp
    bind = VideoReferenceTests.bind

    def transition(self, previous, status, **kwargs):
        return video.notification_for_transition(
            self.context, previous, status,
            submission_phase=kwargs.pop('submission_phase', video.SubmissionPhase.NOT_SUBMITTED), **kwargs)

    def submitted_context(self):
        return replace(self.context, poe_user_message_id='message-101')

    def test_cost_unconfirmed_notice_routes_only_to_frozen_original_chat(self):
        notice = self.transition(None, video.VideoStatus.COST_UNCONFIRMED)
        self.assertEqual((notice.task_id, notice.scope_key, notice.chat_id, notice.source_message_id),
                         (self.context.task_id, self.context.scope.key(), self.context.scope.chat_id,
                          self.context.source_message_id))
        self.assertIsNone(notice.previous_status)
        self.assertIs(notice.status, video.VideoStatus.COST_UNCONFIRMED)
        self.assertIn('单次总费用上限未确认', notice.content)
        self.assertIn('尚未提交', notice.content)
        self.assertIn('自动生成保持不可用', notice.content)
        self.assertIn('不向飞书上传视频文件', notice.content)
        self.assertFalse(notice.submission_allowed)
        self.assertFalse(notice.completion_verified)
        self.assertEqual(len(notice.outbox_id), 40)

    def test_not_submitted_status_never_claims_generation_has_started(self):
        notice = self.transition(None, video.VideoStatus.NOT_SUBMITTED)
        self.assertIn('当前未开放自动视频生成', notice.content)
        self.assertNotIn('生成中', notice.content)
        self.assertNotIn('生成成功', notice.content)
        self.assertFalse(notice.submission_allowed)

    def test_intent_without_receipt_is_reviewable_without_inventing_a_page(self):
        notice = self.transition(None, video.VideoStatus.NEEDS_REVIEW,
                                 submission_phase=video.SubmissionPhase.SUBMIT_INTENT)
        self.assertIn('提交或生成结果待核对', notice.content)
        self.assertNotIn('https://', notice.content)
        self.assertFalse(notice.completion_verified)

    def test_submitted_review_link_is_explicitly_unverified_and_never_a_video_file(self):
        context = self.submitted_context()
        reference = self.bind(context=context, observation=replace(self.observation, context=context))
        notice = video.notification_for_transition(context, None, video.VideoStatus.NEEDS_REVIEW,
                    submission_phase=video.SubmissionPhase.SUBMITTED, reference=reference)
        self.assertIn('不会自动再次生成', notice.content)
        self.assertIn('视频结果尚未核验', notice.content)
        self.assertIn('未向飞书上传视频文件', notice.content)
        self.assertEqual(notice.content.count(self.url), 1)
        self.assertFalse(notice.submission_allowed)
        with self.assertRaisesRegex(BridgeError, 'COMPLETION_PROFILE_UNVERIFIED'):
            video.require_verified_completion(context, reference)

    def test_duplicate_transition_returns_no_new_notice(self):
        for status, phase, context in (
                (video.VideoStatus.NOT_SUBMITTED, video.SubmissionPhase.NOT_SUBMITTED, self.context),
                (video.VideoStatus.COST_UNCONFIRMED, video.SubmissionPhase.NOT_SUBMITTED, self.context),
                (video.VideoStatus.NEEDS_REVIEW, video.SubmissionPhase.SUBMIT_INTENT, self.context),
                (video.VideoStatus.CLOSED_UNCONFIRMED, video.SubmissionPhase.SUBMITTED, self.submitted_context())):
            with self.subTest(status=status):
                self.assertIsNone(video.notification_for_transition(context, status, status, submission_phase=phase))

    def test_same_transition_keeps_one_notice_key_and_never_grants_reexecution(self):
        first = self.transition(None, video.VideoStatus.COST_UNCONFIRMED)
        same = self.transition(None, video.VideoStatus.COST_UNCONFIRMED)
        self.assertEqual(first, same)
        self.assertEqual(first.outbox_id, same.outbox_id)
        changed_previous = self.transition(video.VideoStatus.NOT_SUBMITTED, video.VideoStatus.COST_UNCONFIRMED)
        self.assertEqual(first.key, changed_previous.key)
        self.assertFalse(same.submission_allowed)
        with self.assertRaises(FrozenInstanceError):
            first.content = '已完成'

    def test_each_task_and_status_has_a_distinct_event_key(self):
        queued = self.transition(None, video.VideoStatus.NOT_SUBMITTED)
        cost = self.transition(video.VideoStatus.NOT_SUBMITTED, video.VideoStatus.COST_UNCONFIRMED)
        other = video.notification_for_transition(replace(self.context, task_id='4' * 32), None,
                     video.VideoStatus.COST_UNCONFIRMED, submission_phase=video.SubmissionPhase.NOT_SUBMITTED)
        self.assertEqual(len({queued.key, cost.key, other.key}), 3)
        self.assertEqual(len({queued.outbox_id, cost.outbox_id, other.outbox_id}), 3)

    def test_verified_submission_cannot_be_rendered_as_not_submitted_or_cost_blocked(self):
        context = self.submitted_context()
        for status in (video.VideoStatus.NOT_SUBMITTED, video.VideoStatus.COST_UNCONFIRMED):
            with self.subTest(status=status), self.assertRaisesRegex(BridgeError, 'STATUS_PHASE_MISMATCH'):
                video.render_status(context, status, submission_phase=video.SubmissionPhase.SUBMITTED)
        with self.assertRaisesRegex(BridgeError, 'STATUS_PHASE_MISMATCH'):
            self.transition(None, video.VideoStatus.COST_UNCONFIRMED,
                            submission_phase=video.SubmissionPhase.SUBMIT_INTENT)

    def test_submitted_message_reference_and_persisted_phase_must_agree(self):
        invalid = [(self.context, video.SubmissionPhase.SUBMITTED),
                   (self.submitted_context(), video.SubmissionPhase.SUBMIT_INTENT),
                   (self.submitted_context(), video.SubmissionPhase.NOT_SUBMITTED)]
        for context, phase in invalid:
            with self.subTest(phase=phase), self.assertRaisesRegex(BridgeError, 'MESSAGE_PHASE_MISMATCH'):
                video.render_status(context, video.VideoStatus.NEEDS_REVIEW, submission_phase=phase)

    def test_unsubmitted_status_cannot_attach_a_conversation_link(self):
        with self.assertRaisesRegex(BridgeError, 'UNSUBMITTED_LINK_REJECTED'):
            self.transition(None, video.VideoStatus.COST_UNCONFIRMED, reference=self.bind())

    def test_unsubmitted_record_cannot_be_declared_unknown_or_closed_unconfirmed(self):
        for status in (video.VideoStatus.NEEDS_REVIEW, video.VideoStatus.CLOSED_UNCONFIRMED):
            with self.subTest(status=status), self.assertRaisesRegex(BridgeError, 'STATUS_PHASE_MISMATCH'):
                video.render_status(self.context, status, submission_phase=video.SubmissionPhase.NOT_SUBMITTED)

    def test_review_closure_retains_uncertainty_and_cannot_reopen_or_skip_review(self):
        closed = self.transition(video.VideoStatus.NEEDS_REVIEW, video.VideoStatus.CLOSED_UNCONFIRMED,
                                 submission_phase=video.SubmissionPhase.SUBMIT_INTENT)
        self.assertIn('已关闭为未确认', closed.content)
        self.assertIn('不声称生成成功', closed.content)
        self.assertIn('不会重试或恢复已用次数', closed.content)
        for previous, status in (
                (None, video.VideoStatus.CLOSED_UNCONFIRMED),
                (video.VideoStatus.NOT_SUBMITTED, video.VideoStatus.CLOSED_UNCONFIRMED),
                (video.VideoStatus.CLOSED_UNCONFIRMED, video.VideoStatus.NEEDS_REVIEW)):
            with self.subTest(previous=previous), self.assertRaisesRegex(BridgeError, 'STATUS_TRANSITION_REJECTED'):
                self.transition(previous, status, submission_phase=video.SubmissionPhase.SUBMIT_INTENT)
        with self.assertRaisesRegex(BridgeError, 'STATUS_TRANSITION_REJECTED'):
            self.transition(video.VideoStatus.COST_UNCONFIRMED, video.VideoStatus.NOT_SUBMITTED)

    def test_generating_success_and_self_declared_statuses_are_not_supported(self):
        for status in ('GENERATING', 'SUCCEEDED', 'COMPLETED', True, {'complete': True}):
            with self.subTest(status=status), self.assertRaisesRegex(BridgeError, 'STATUS_UNSUPPORTED'):
                self.transition(None, status)
        for phase in ('NOT_SUBMITTED', True, {'submitted': False}):
            with self.subTest(phase=phase), self.assertRaisesRegex(BridgeError, 'SUBMISSION_PHASE_REQUIRED'):
                self.transition(None, video.VideoStatus.COST_UNCONFIRMED, submission_phase=phase)

    def test_status_render_cannot_accept_a_page_for_a_different_task(self):
        with self.assertRaisesRegex(BridgeError, 'CONTEXT_MISMATCH'):
            video.render_status(replace(self.context, task_id='4' * 32), video.VideoStatus.NEEDS_REVIEW,
                                submission_phase=video.SubmissionPhase.SUBMIT_INTENT, reference=self.bind())


if __name__ == '__main__':
    unittest.main()
