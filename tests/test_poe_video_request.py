"""Synthetic pure-data checks; no page access, grants or business databases."""
from copy import deepcopy
import hashlib
import json
import unittest

from bridge.domain import BridgeError, Scope
from bridge.poe_video_request import (BOT_ID, CAPABILITY, ENTRY_URL, MAX_QUESTION_CHARS,
    MAX_SAFE_INTEGER, OBSERVATION_FORMAT, REQUEST_FORMAT, build_video_request,
    preflight_video_request, validate_video_request)


def reference():
    return {'app_id': 'synthetic-app', 'tenant_key': 'synthetic-tenant',
        'user_id': 'synthetic-owner', 'reply_chat_id': 'synthetic-chat',
        'source_message_id': 'synthetic-message',
        'scope': Scope('synthetic-app', 'synthetic-tenant', 'synthetic-owner', 'synthetic-chat').key(),
        'task_id': 'a' * 32, 'session_id': 'b' * 32, 'snapshot_sha256': 'c' * 64}


def observation():
    # Synthetic representation of the reported labels/rates, not a live proof.
    return {'format': OBSERVATION_FORMAT, 'bot_id': BOT_ID, 'entry_url': ENTRY_URL,
        'tab_id': 17, 'document_id': 'synthetic-document', 'observed_at_ms': 1000,
        'evidence_sha256': 'd' * 64, 'page_readable': True,
        'controls': {'task': 'Auto', 'resolution': '1080p', 'aspect_ratio': '16:9'},
        'rates': {'basis': 'points_per_1000_tokens', 'input': 50, 'text_output': 300, 'video_output': 584},
        'message_budget_evidence': None, 'completion_evidence': None}


def evidence(*, budget=False):
    result = {'kind': 'poe_per_message_budget' if budget else 'poe_video_completion',
              'page_evidence_sha256': 'd' * 64, 'evidence_sha256': 'e' * 64}
    if budget:
        result['observed_points'] = 1000
        result['budget_scope'] = 'current_chat'
    return result


def replace_payload(request, key, value):
    changed = deepcopy(request)
    changed['payload'][key] = value
    material = {'format': REQUEST_FORMAT, 'payload': changed['payload']}
    changed['request_sha256'] = hashlib.sha256(json.dumps(material, ensure_ascii=False,
        sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')).hexdigest()
    return changed


class VideoRequestTests(unittest.TestCase):
    def setUp(self):
        self.request = build_video_request(reference(), '合成测试：一段林间溪流视频。')

    def test_exact_omni_single_video_link_request_preserves_references(self):
        payload = validate_video_request(self.request)['payload']
        self.assertEqual(payload['reference'], reference())
        self.assertEqual((payload['bot_id'], payload['entry_url'], payload['capability']),
            ('Gemini-Omni-1.1-Flash', ENTRY_URL, CAPABILITY))
        self.assertEqual((payload['input_kind'], payload['output_kind'], payload['output_count'],
            payload['delivery_kind']), ('text', 'video', 1, 'original_poe_page_link'))
        self.assertNotIn('grant_id', payload)
        self.assertNotIn('deadline_ms', payload)

    def test_changed_contract_rejected_even_with_recomputed_digest(self):
        for key, value in (('bot_id', 'Gemini-3.8-Flash'), ('bot_id', BOT_ID.lower()),
                ('entry_url', ENTRY_URL + '?x=1'), ('capability', 'poe_multi_text_v1'),
                ('input_kind', 'image'), ('output_kind', 'text'), ('output_count', 2),
                ('output_count', True), ('output_count', 1.0), ('delivery_kind', 'file')):
            with self.subTest(key=key, value=value), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                validate_video_request(replace_payload(self.request, key, value))

    def test_changed_route_with_original_scope_is_rejected(self):
        for key in ('app_id', 'tenant_key', 'user_id', 'reply_chat_id'):
            wrong = reference(); wrong[key] = 'different'
            with self.subTest(key=key), self.assertRaisesRegex(BridgeError, 'REFERENCE_INVALID'):
                build_video_request(wrong, 'synthetic')

    def test_reference_ids_and_hashes_are_bounded_and_exact(self):
        for key, value in (('task_id', 'A' * 32), ('session_id', 'a' * 31),
                ('snapshot_sha256', '0' * 63), ('source_message_id', True),
                ('source_message_id', 'x' * 257), ('source_message_id', 'id\ncommand'),
                ('tenant_key', ''), ('user_id', '\ud800')):
            wrong = reference(); wrong[key] = value
            with self.subTest(key=key, value=repr(value)), self.assertRaisesRegex(BridgeError, 'REFERENCE_INVALID'):
                build_video_request(wrong, 'synthetic')

    def test_request_digest_detects_later_question_or_reference_change(self):
        for change in ('question', 'snapshot'):
            wrong = deepcopy(self.request)
            if change == 'question':
                wrong['payload']['question'] = 'different synthetic question'
            else:
                wrong['payload']['reference']['snapshot_sha256'] = 'f' * 64
            with self.subTest(change=change), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                validate_video_request(wrong)

    def test_builder_and_validator_do_not_share_caller_mutable_data(self):
        original = reference(); request = build_video_request(original, 'synthetic')
        original['task_id'] = 'f' * 32
        detached = validate_video_request(request)
        detached['payload']['reference']['task_id'] = 'e' * 32
        self.assertEqual(request['payload']['reference']['task_id'], 'a' * 32)

    def test_unicode_question_boundary_and_literal_data_are_preserved(self):
        question = '🌲' * MAX_QUESTION_CHARS
        self.assertEqual(build_video_request(reference(), question)['payload']['question'], question)
        literal = 'synthetic\n$(do-not-execute)\t`literal`'
        self.assertEqual(build_video_request(reference(), literal)['payload']['question'], literal)

    def test_bad_or_oversized_questions_are_rejected(self):
        for bad in ('', ' \n\t', True, ['text'], 'a' * (MAX_QUESTION_CHARS + 1),
                    'a\x00b', 'a\x7fb', 'a\ud800b', 'a\rb'):
            with self.subTest(value=repr(bad)), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                build_video_request(reference(), bad)

    def test_declared_budgets_reject_bool_nonfinite_negative_and_unsafe_values(self):
        for bad in (True, '100', -1, float('nan'), float('inf'), -float('inf'),
                    MAX_SAFE_INTEGER + 1, 10**500):
            with self.subTest(value=repr(bad)), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                build_video_request(reference(), 'synthetic', declared_budget_points=bad)

    def test_unknown_request_fields_do_not_create_execution_options(self):
        for field in ('skip_cost_check', 'max_cost_verified', 'native_action', 'attachments'):
            with self.subTest(field=field), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                validate_video_request(replace_payload(self.request, field, True))

    def test_invalid_request_envelope_is_rejected(self):
        for wrong in (None, [], {}, {**self.request, 'ready': True},
                      {**self.request, 'format': 'poe_owner_text_v1'}):
            with self.subTest(value=repr(wrong)), self.assertRaisesRegex(BridgeError, 'REQUEST_INVALID'):
                validate_video_request(wrong)


class VideoReadinessTests(unittest.TestCase):
    def setUp(self):
        self.request = build_video_request(reference(), 'synthetic stream video')

    def test_current_unit_rates_do_not_establish_single_message_cost(self):
        result = preflight_video_request(self.request, observation())
        self.assertEqual(result['code'], 'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertTrue(result['page_readable']); self.assertTrue(result['rates_visible'])
        self.assertFalse(result['single_message_cost_confirmed'])
        self.assertEqual(result['completion_evidence_state'], 'not_observed')
        self.assertFalse(result['completion_evidence_verified'])
        self.assertFalse(result['ready']); self.assertFalse(result['poe_send_enabled'])

    def test_low_resolution_and_caller_budget_never_unlock_generation(self):
        for resolution in ('360p', '720p', '1080p', '4K'):
            for amount in (0, 1, 1000.5, MAX_SAFE_INTEGER):
                page = observation(); page['controls']['resolution'] = resolution
                request = build_video_request(reference(), 'synthetic', declared_budget_points=amount)
                with self.subTest(resolution=resolution, amount=amount):
                    result = preflight_video_request(request, page)
                    self.assertTrue(result['declared_budget_present'])
                    self.assertFalse(result['single_message_cost_confirmed'])
                    self.assertEqual(result['code'], 'POE_VIDEO_COST_BOUND_UNAVAILABLE')
                    self.assertFalse(result['ready']); self.assertFalse(result['poe_send_enabled'])

    def test_poe_budget_reference_stays_pending_until_a_verified_profile_exists(self):
        page = observation(); page['message_budget_evidence'] = evidence(budget=True)
        result = preflight_video_request(self.request, page)
        self.assertEqual(result['message_budget_evidence_state'], 'pending_profile_verification')
        self.assertFalse(result['single_message_cost_confirmed'])
        self.assertEqual(result['code'], 'POE_VIDEO_COST_BOUND_UNAVAILABLE')

    def test_global_maximum_value_is_not_an_accepted_omni_cost_boundary(self):
        page = observation()
        page['message_budget_evidence'] = {**evidence(budget=True),
            'budget_scope': 'account_default', 'observed_points': 2147483647}
        result = preflight_video_request(self.request, page)
        self.assertEqual(result['message_budget_evidence_scope'], 'account_default')
        self.assertEqual(result['message_budget_evidence_state'], 'pending_profile_verification')
        self.assertFalse(result['declared_budget_present'])
        self.assertFalse(result['single_message_cost_confirmed'])
        self.assertEqual(result['code'], 'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertFalse(result['ready']); self.assertFalse(result['poe_send_enabled'])

    def test_completion_reference_does_not_claim_observed_video_success(self):
        page = observation(); page['completion_evidence'] = evidence()
        page['message_budget_evidence'] = evidence(budget=True)
        result = preflight_video_request(self.request, page)
        self.assertEqual(result['completion_evidence_state'], 'pending_profile_verification')
        self.assertFalse(result['completion_evidence_verified'])
        self.assertFalse(result['ready']); self.assertFalse(result['poe_send_enabled'])

    def test_missing_unreadable_and_rates_unavailable_are_separate_states(self):
        absent = preflight_video_request(self.request)
        self.assertEqual((absent['page_state'], absent['code']), ('not_observed', 'POE_VIDEO_PAGE_UNAVAILABLE'))
        page = observation(); page.update(page_readable=False, controls=None, rates=None)
        unreadable = preflight_video_request(self.request, page)
        self.assertEqual(unreadable['page_state'], 'unavailable')
        page['page_readable'] = True
        no_rates = preflight_video_request(self.request, page)
        self.assertTrue(no_rates['page_readable']); self.assertFalse(no_rates['rates_visible'])
        self.assertEqual(no_rates['code'], 'POE_VIDEO_RATES_UNAVAILABLE')

    def test_rate_and_budget_reference_numbers_reject_nonfinite_bool_and_unsafe(self):
        for bad in (True, '584', -1, float('nan'), float('inf'), MAX_SAFE_INTEGER + 1, 10**500):
            for location in ('rate', 'budget'):
                page = observation()
                if location == 'rate':
                    page['rates']['video_output'] = bad
                else:
                    page['message_budget_evidence'] = {**evidence(budget=True), 'observed_points': bad}
                with self.subTest(location=location, value=repr(bad)), self.assertRaisesRegex(BridgeError, 'OBSERVATION_INVALID'):
                    preflight_video_request(self.request, page)

    def test_references_must_have_exact_type_and_match_the_observed_page(self):
        for key in ('message_budget_evidence', 'completion_evidence'):
            for wrong in (True, {}, {'complete': True},
                    {**evidence(budget=key == 'message_budget_evidence'), 'page_evidence_sha256': 'f' * 64}):
                page = observation(); page[key] = wrong
                with self.subTest(key=key, value=wrong), self.assertRaisesRegex(BridgeError, 'OBSERVATION_INVALID'):
                    preflight_video_request(self.request, page)

    def test_page_identity_and_numeric_bounds_are_checked(self):
        for key, bad in (('bot_id', 'Gemini-3.8-Flash'), ('entry_url', ENTRY_URL + '/'),
                ('document_id', 'x' * 81), ('document_id', 'doc/script'),
                ('evidence_sha256', 'x' * 64), ('tab_id', True), ('tab_id', 0),
                ('observed_at_ms', float('inf')), ('observed_at_ms', MAX_SAFE_INTEGER + 1),
                ('page_readable', 1)):
            page = observation(); page[key] = bad
            with self.subTest(key=key, value=bad), self.assertRaisesRegex(BridgeError, 'OBSERVATION_INVALID'):
                preflight_video_request(self.request, page)

    def test_unreadable_page_cannot_claim_visible_rates_or_controls(self):
        page = observation(); page['page_readable'] = False
        with self.assertRaisesRegex(BridgeError, 'OBSERVATION_INVALID'):
            preflight_video_request(self.request, page)

    def test_unknown_observation_flags_and_untyped_controls_are_rejected(self):
        for page in ({**observation(), 'cost_verified': True},
                {**observation(), 'auto_recharge': False},
                {**observation(), 'message_budget_evidence': {**evidence(budget=True), 'budget_scope': True}},
                {**observation(), 'controls': {'task': 'Auto', 'resolution': '360p', 'aspect_ratio': True}},
                {**observation(), 'rates': {'basis': 'points_per_message', 'input': 50, 'text_output': 300, 'video_output': 584}}):
            with self.subTest(page=page), self.assertRaisesRegex(BridgeError, 'OBSERVATION_INVALID'):
                preflight_video_request(self.request, page)

    def test_preflight_does_not_mutate_data_or_echo_prompt_and_owner(self):
        page = observation(); before = deepcopy((self.request, page))
        result = preflight_video_request(self.request, page)
        self.assertEqual((self.request, page), before)
        encoded = json.dumps(result)
        for private in ('synthetic-owner', 'synthetic-chat', 'synthetic stream video'):
            self.assertNotIn(private, encoded)


if __name__ == '__main__':
    unittest.main()
