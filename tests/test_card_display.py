"""Displayed save receipts follow the durable result, never another save."""
import asyncio
import copy
import json
import sqlite3
import unittest
from unittest.mock import patch

from test_card_gateway import CardGatewayFixture
from test_card_settings_preview import HAS_SDK


@unittest.skipUnless(HAS_SDK, 'optional official Feishu SDK is not installed')
class CardDisplayTests(CardGatewayFixture):
    def setUp(self):
        super().setUp()
        # SDK 1.7.3 captures a loop at import; this offline fixture owns it.
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self.addCleanup(asyncio.set_event_loop, None)
        self.addCleanup(loop.close)

    def response(self, payload):
        from lark_oapi import JSON
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTrigger
        return json.loads(JSON.marshal(self.gateway.on_sdk_card(P2CardActionTrigger(payload))))

    def test_success_replaces_editable_card_with_durable_save_version(self):
        _, payload = self.delivered_card()
        response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'success')
        card = response.get('card')
        self.assertIsNotNone(card, 'A toast alone leaves the old version and save button visible')
        self.assertEqual(card['type'], 'raw')
        display = card['data']
        self.assertTrue(display['config']['update_multi'])
        self.assertNotIn('schema', display)
        text = json.dumps(display, ensure_ascii=False)
        self.assertIn('已保存', text)
        self.assertIn('V' + str(self.settings()[0]), text)
        self.assertIn('本次保存', text)
        self.assertIn('/settings', text)
        self.assertNotIn('"button"', text)
        self.assertNotIn('nonce', text)
        self.assertNotIn('action_id', text)
        self.assertIn('下一条问题发送前', text)
        self.assertEqual(len(self.cards), 1)
        self.assertEqual(self.rows('tasks'), [])

    def test_new_card_is_shared_for_persistent_save_display(self):
        self.delivered_card()
        content = json.loads(self.cards[0].content)
        self.assertTrue(content['config'].get('update_multi'))
        self.assertIn('保存回执', json.dumps(content, ensure_ascii=False))

    def test_repeated_official_callback_has_same_display_and_no_extra_write(self):
        _, payload = self.delivered_card()
        first = self.response(payload)
        before = {name: self.rows(name) for name in ('meta', 'outbox', 'poe_text_settings', 'poe_text_grants')}
        again = self.response(copy.deepcopy(payload))
        self.assertEqual(first, again)
        self.assertIn('card', again)
        self.assertEqual(before, {name: self.rows(name) for name in before})
        self.assertEqual(len(self.cards), 1)

    def test_unauthorized_callback_never_replaces_card(self):
        _, payload = self.delivered_card()
        before = self.settings()
        payload['event']['operator']['open_id'] = 'other-user'
        response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'error')
        self.assertNotIn('card', response)
        self.assertEqual(self.settings(), before)

    def test_storage_rollback_never_displays_saved_card(self):
        _, payload = self.delivered_card()
        before = self.settings()
        with patch('bridge.card_settings_preview.Store.emit', side_effect=sqlite3.OperationalError('fixture')):
            response = self.response(payload)
        self.assertEqual(response['toast']['content'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertNotIn('card', response)
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.records('action')[0]['state'], 'BOUND')

    def test_expired_unsaved_action_never_displays_a_success_card(self):
        _, payload = self.delivered_card()
        before = self.settings()
        self.now += 301
        response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'error')
        self.assertEqual(response['toast']['content'], '卡片已过期，未修改参数。请重新获取设置卡片。')
        self.assertEqual(response['card']['type'], 'raw')
        card = response['card']['data']
        self.assertNotEqual(card['header'].get('template'), 'green')
        self.assertIn('已过期', card['header']['title']['content'])
        self.assertNotIn('"button"', json.dumps(card))
        self.assertNotIn('"form"', json.dumps(card))
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.records('action')[0]['state'], 'REJECTED')

    def test_presentation_error_does_not_reverse_committed_save_receipt(self):
        _, payload = self.delivered_card()
        with patch.object(self.gateway.controller, 'callback_card', side_effect=ValueError('fixture'), create=True):
            response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'success')
        self.assertNotIn('card', response)
        self.assertEqual(self.records('action')[0]['state'], 'APPLIED')


if __name__ == '__main__':
    unittest.main()
