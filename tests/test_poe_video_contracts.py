"""Cross-module routing boundaries; synthetic data, no database or browser."""
from copy import deepcopy
from dataclasses import replace
import unittest

from bridge.domain import BridgeError, Scope
from bridge.poe_video_request import (MAX_SAFE_INTEGER, build_video_request,
                                      preflight_video_request)
from bridge.poe_video_result import (LocationSource, PageLocationObservation,
    SubmissionPhase, VideoStatus, bind_page_reference, context_from_request,
    notification_for_transition, require_verified_completion)


class VideoContractIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.scope = Scope('app_synthetic', 'tenant_synthetic', 'owner_synthetic', 'chat_synthetic')
        self.reference = {
            'app_id': self.scope.app_id, 'tenant_key': self.scope.tenant_key,
            'user_id': self.scope.user_id, 'reply_chat_id': self.scope.chat_id,
            'source_message_id': 'om_synthetic_prompt', 'scope': self.scope.key(),
            'task_id': 'a' * 32, 'session_id': 'b' * 32, 'snapshot_sha256': 'c' * 64}
        self.request = build_video_request(self.reference, '合成林间溪流视频。')

    def context(self, request=None, **kwargs):
        return context_from_request(self.request if request is None else request,
                                    tab_id=kwargs.pop('tab_id', 17),
                                    document_id=kwargs.pop('document_id', 'synthetic-document'), **kwargs)

    def test_request_to_notice_keeps_every_frozen_owner_and_task_reference(self):
        context = self.context()
        self.assertEqual(context.scope, self.scope)
        for name in ('task_id', 'session_id', 'source_message_id', 'snapshot_sha256'):
            self.assertEqual(getattr(context, name), self.reference[name])
        notice = notification_for_transition(context, None, VideoStatus.COST_UNCONFIRMED,
                                            submission_phase=SubmissionPhase.NOT_SUBMITTED)
        self.assertEqual((notice.scope_key, notice.chat_id, notice.source_message_id),
                         (self.reference['scope'], self.reference['reply_chat_id'],
                          self.reference['source_message_id']))
        self.assertFalse(notice.submission_allowed)
        self.assertFalse(notice.completion_verified)
        self.reference['reply_chat_id'] = 'other_chat'
        self.request['payload']['reference']['reply_chat_id'] = 'other_chat'
        self.assertEqual(context.scope.chat_id, 'chat_synthetic')

    def test_identifier_domain_is_shared_with_sdk_and_result_at_128_characters(self):
        fields = ('app_id', 'tenant_key', 'user_id', 'reply_chat_id', 'source_message_id')
        def scoped_reference(field, value):
            reference = {**self.reference, field: value}
            reference['scope'] = Scope(reference['app_id'], reference['tenant_key'],
                reference['user_id'], reference['reply_chat_id']).key()
            return reference
        for field in fields:
            with self.subTest(field=field, valid=True):
                request = build_video_request(scoped_reference(field, 'A_-' + 'x' * 125), 'synthetic')
                self.context(request)
            for value in ('x' * 129, 'owner with space', '中文', 'id?', True):
                with self.subTest(field=field, value=value):
                    reference = {**self.reference, field: value}
                    if type(value) is str:
                        reference = scoped_reference(field, value)
                    with self.assertRaisesRegex(BridgeError, 'POE_VIDEO_REFERENCE_INVALID'):
                        build_video_request(reference, 'synthetic')

    def test_context_conversion_rejects_changed_request_instead_of_rebinding_it(self):
        for name, value in (('question', 'changed prompt'), ('reference', {**self.reference, 'task_id': 'f' * 32})):
            changed = deepcopy(self.request)
            changed['payload'][name] = value
            with self.subTest(field=name), self.assertRaisesRegex(BridgeError, 'POE_VIDEO_REQUEST_INVALID'):
                self.context(changed)

    def test_browser_context_rejects_boolean_unsafe_integer_and_invalid_document(self):
        for value in (True, 17.0, 0, -1, MAX_SAFE_INTEGER + 1, '17'):
            with self.subTest(tab_id=value), self.assertRaisesRegex(BridgeError, 'POE_VIDEO_CONTEXT_INVALID'):
                self.context(tab_id=value)
        for value in ('doc/script', '', 'x' * 81, 'doc\n'):
            with self.subTest(document=value), self.assertRaisesRegex(BridgeError, 'POE_VIDEO_CONTEXT_INVALID'):
                self.context(document_id=value)

    def test_another_valid_video_request_cannot_redirect_original_page_reference(self):
        original = self.context()
        changed = build_video_request({**self.reference, 'task_id': 'f' * 32}, 'other synthetic')
        observed = PageLocationObservation(self.context(changed), 'https://poe.com/chat/SyntheticVideo01',
                                           LocationSource.BROWSER_LOCATION)
        with self.assertRaisesRegex(BridgeError, 'POE_VIDEO_CONTEXT_MISMATCH'):
            bind_page_reference(original, observed)
        with self.assertRaisesRegex(BridgeError, 'POE_VIDEO_LOCATION_SOURCE_REJECTED'):
            bind_page_reference(original, replace(observed, context=original, source=LocationSource.MESSAGE_BODY))

    def test_checked_request_and_legal_page_link_still_cannot_confirm_video_completion(self):
        self.assertFalse(preflight_video_request(self.request)['ready'])
        context = self.context(poe_user_message_id='message-101')
        observation = PageLocationObservation(context, 'https://poe.com/chat/SyntheticVideo01',
                                             LocationSource.BROWSER_LOCATION)
        reference = bind_page_reference(context, observation)
        with self.assertRaisesRegex(BridgeError, 'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED'):
            require_verified_completion(context, reference)
        notice = notification_for_transition(context, None, VideoStatus.NEEDS_REVIEW,
                                            submission_phase=SubmissionPhase.SUBMITTED, reference=reference)
        self.assertIn('视频结果尚未核验', notice.content)
        self.assertFalse(notice.completion_verified)
        self.assertFalse(notice.submission_allowed)


if __name__ == '__main__':
    unittest.main()
