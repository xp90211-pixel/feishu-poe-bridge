"""Expiry presentation follows a durable rejection; never saves or resends."""
import asyncio
import copy
import json
import unittest
from unittest.mock import patch

from bridge.card_delivery_preview import render_expired_card
from bridge.domain import BridgeError
from test_card_form import FormFixture, VALUES
from test_card_settings_preview import HAS_SDK, callback
from test_m1 import event


class ExpiryCardPayloadTests(unittest.TestCase):
    def test_historical_rejection_has_no_action_or_success_claim(self):
        card = render_expired_card(9)
        self.assertTrue(card['config']['update_multi'])
        self.assertNotEqual(card['header'].get('template'), 'green')
        text = json.dumps(card, ensure_ascii=False)
        self.assertIn('已过期', text)
        self.assertIn('本次输入未保存', text)
        self.assertIn('拒绝时的配置版本：V9', text)
        self.assertIn('/settings-form', text)
        self.assertNotIn('"button"', text)
        self.assertNotIn('"form"', text)
        self.assertNotIn('nonce', text)
        self.assertLess(len(text.encode('utf-8')), 8192)

    def test_invalid_versions_cannot_be_rendered_as_receipts(self):
        for value in (None, True, False, 0, -1, 2147483648, 1.0, '9'):
            with self.subTest(value=value), self.assertRaises(BridgeError):
                render_expired_card(value)


@unittest.skipUnless(HAS_SDK, 'optional official Feishu SDK is not installed')
class ExpiryCallbackTests(FormFixture):
    def setUp(self):
        super().setUp()
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        self.addCleanup(asyncio.set_event_loop, None); self.addCleanup(loop.close)

    def response(self, payload):
        from lark_oapi import JSON
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTrigger
        return json.loads(JSON.marshal(self.gateway.on_sdk_card(P2CardActionTrigger(payload))))

    def expired(self, response):
        self.assertEqual(response['toast'], {'type': 'error', 'content': '卡片已过期，未修改参数。请重新获取设置卡片。'})
        self.assertEqual(response['card']['type'], 'raw')
        self.assertEqual(response['card']['data'], render_expired_card(1))

    def test_expired_form_is_readonly_and_repeat_keeps_historical_version(self):
        _, payload = self.form(); before = self.unchanged()
        self.now += 301
        result = self.response(payload); self.expired(result)
        after = self.unchanged()
        for name in ('poe_text_settings', 'tasks', 'poe_text_grants'):
            self.assertEqual(after[name], before[name])
        prior_ids = {r['id'] for r in before['outbox']}
        added = [r for r in after['outbox'] if r['id'] not in prior_ids]
        self.assertEqual(len(added), 1)
        self.assertEqual(added[0]['content'], '卡片未修改参数：CARD_ACTION_EXPIRED。')
        self.assertEqual(self.records('action')[0]['state'], 'REJECTED')
        self.assertEqual(self.response(payload), result)
        self.assertEqual(self.unchanged(), after)
        self.assertTrue(self.gateway.accept(event('/set verbosity "high"', message_id='later-parameter-change'))['ok'])
        later = self.unchanged()
        self.assertEqual(self.settings()[0], 2)
        self.assertEqual(self.response(payload), result)
        self.assertEqual(self.unchanged(), later)

    def test_legacy_expired_card_uses_the_same_committed_rejection_view(self):
        request = self.request()
        self.gateway.delivery.send_once(request['send_id'], self.transport)
        token = json.loads(self.cards[-1].content)['elements'][1]['actions'][0]['value']
        payload = callback(token, message_id='synthetic-card-1')
        before = self.settings(); self.now += 301
        self.expired(self.response(payload))
        self.assertEqual(self.settings(), before)

    def test_invalid_values_and_wrong_owner_do_not_replace_the_card(self):
        _, payload = self.form(); before = self.unchanged(); self.now += 301
        invalid = copy.deepcopy(payload)
        invalid['event']['action']['form_value'] = {**VALUES, 'verbosity': 'med'}
        wrong_owner = copy.deepcopy(payload)
        wrong_owner['event']['operator']['open_id'] = 'other-user'
        for value in (invalid, wrong_owner):
            result = self.response(value)
            self.assertEqual(result['toast']['type'], 'error')
            self.assertNotIn('card', result)
            self.assertEqual(self.unchanged(), before)

    def test_display_failure_cannot_undo_the_committed_rejection(self):
        _, payload = self.form(); self.now += 301
        with patch('bridge.card_gateway.render_expired_card', side_effect=ValueError('synthetic display failure')):
            response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'error')
        self.assertNotIn('card', response)
        self.assertEqual(self.records('action')[0]['state'], 'REJECTED')
        before = self.unchanged()
        self.expired(self.response(payload))
        self.assertEqual(self.unchanged(), before)
