"""Multi-field saves in isolated schema7 stores; no real gateway or messages."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import copy
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch

from bridge import card_form
from bridge.card_delivery_preview import build_card_request
from bridge.card_settings_preview import normalize_card
from test_card_gateway import CardGatewayFixture
from test_card_settings_preview import callback, HAS_SDK
from test_m1 import event


VALUES = {'web_search': 'false', 'verbosity': 'high', 'reasoning_effort': 'low'}
SAVED = {**VALUES, 'web_search': False}


def form_callback(token, *, values=None, message_id='synthetic-card-1', event_id='form-event'):
    result = callback(token, message_id=message_id, event_id=event_id)
    result['event']['action'].update(name=card_form.SUBMIT,
                                  form_value=copy.deepcopy(VALUES if values is None else values))
    return result


class FormFixture(CardGatewayFixture):
    def setUp(self):
        super().setUp()
        self.ready()

    def request_form(self, *, mid='form-request', gateway=None):
        return (gateway or self.gateway).accept(event(card_form.COMMAND, message_id=mid))

    def form(self, *, mid='form-request', values=None):
        request = self.request_form(mid=mid)
        self.assertTrue(request['ok'], request)
        self.gateway.delivery.send_once(request['send_id'], self.transport)
        card = json.loads(self.cards[-1].content)
        token = card['elements'][1]['elements'][-1]['value']
        return request, form_callback(token, values=values, message_id='synthetic-card-'+str(len(self.cards)))

    def unchanged(self):
        return {name: self.rows(name) for name in ('meta', 'poe_text_settings', 'outbox', 'tasks', 'poe_text_grants')}


class FormTransactionTests(FormFixture):
    def test_creation_and_send_do_not_save_or_consume_poe_quota(self):
        before = self.settings(); quota = self.rows('poe_text_grants')
        self.form()
        self.assertEqual(self.settings(), before)
        self.assertEqual(self.rows('poe_text_grants'), quota)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.records('action')[0]['name'], card_form.NAME)
        self.assertEqual(json.loads(self.records('action')[0]['value']), card_form.specification())

    def test_candidate_policy_is_rejected_before_form_creation(self):
        from bridge.card_gateway import CardSettingsController7
        from bridge.domain import BridgeError
        with self.assertRaisesRegex(BridgeError, 'POE_MULTI_TEXT_CARDS_UNAVAILABLE'):
            CardSettingsController7(self.store, self.owner, {**self.policy, 'v':2})
        self.assertEqual(self.records('action'), [])

    def test_all_three_changes_commit_one_version_and_one_notice(self):
        _, payload = self.form(); version, original = self.settings()
        self.assertTrue(all(original[k] != SAVED[k] for k in SAVED))
        quota = self.rows('poe_text_grants')
        result = self.gateway.controller.accept(payload)
        self.assertTrue(result['ok'], result)
        self.assertEqual(self.settings(), (version+1, SAVED))
        self.assertEqual(result['version'], version+1)
        self.assertEqual(sum('网页参数已保存' in r['content'] for r in self.rows('outbox')), 1)
        self.assertEqual(self.rows('poe_text_grants'), quota)
        self.assertEqual(self.rows('tasks'), [])

    def test_repeated_same_event_is_read_only_and_changed_values_conflict(self):
        _, payload = self.form()
        self.assertTrue(self.gateway.controller.accept(payload)['ok']); before = self.unchanged()
        self.assertTrue(self.gateway.controller.accept(payload)['duplicate'])
        changed = copy.deepcopy(payload); changed['event']['action']['form_value']['verbosity'] = 'low'
        self.assertEqual(self.gateway.controller.accept(changed)['code'], 'CARD_EVENT_CONFLICT')
        self.assertEqual(self.unchanged(), before)

    def test_new_event_same_values_keeps_receipt_but_new_values_never_claim_success(self):
        _, payload = self.form()
        self.assertTrue(self.gateway.controller.accept(payload)['ok'])
        payload['header']['event_id'] = 'second-event'
        self.assertTrue(self.gateway.controller.accept(payload)['duplicate'])
        before = self.unchanged()
        payload['header']['event_id'] = 'changed-submit'
        payload['event']['action']['form_value']['verbosity'] = 'low'
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_EVENT_CONFLICT')
        self.assertEqual(self.unchanged(), before)

    def test_parallel_same_submissions_apply_once(self):
        _, payload = self.form(); events = [copy.deepcopy(payload) for _ in range(4)]
        for n, p in enumerate(events): p['header']['event_id'] = 'parallel-'+str(n)
        local = threading.local()
        transaction = self.gateway.controller.transaction

        @contextmanager
        def observed_transaction():
            try:
                with transaction() as c:
                    yield c
            except (sqlite3.Error, OSError) as exc:
                local.errors.append({'type': type(exc).__name__,
                                     'sqlite_errorcode': getattr(exc, 'sqlite_errorcode', None)})
                raise

        def accept(data):
            local.errors = []
            result = self.gateway.controller.accept(data)
            return {'event_id': data['header']['event_id'], 'result': result, 'errors': local.errors}

        with patch.object(self.gateway.controller, 'transaction', observed_transaction), \
             ThreadPoolExecutor(max_workers=4) as pool:
            observations = list(pool.map(accept, events))
        successful = []
        for observation in observations:
            result = observation['result']
            if result['ok']:
                self.assertEqual(observation['errors'], [], observation)
                successful.append(observation)
            else:
                # A bounded callback may refuse a real lock conflict. Other
                # errors sharing this public code must still fail this check.
                self.assertEqual(result['code'], 'CARD_STORAGE_UNAVAILABLE', observation)
                self.assertIsNone(result['version'], observation)
                self.assertEqual(observation['errors'], [
                    {'type': 'OperationalError', 'sqlite_errorcode': sqlite3.SQLITE_BUSY}], observation)
        self.assertEqual(sum(not item['result']['duplicate'] for item in successful), 1, observations)
        self.assertEqual(self.settings(), (2, SAVED))
        self.assertEqual(sum('网页参数已保存' in row['content'] for row in self.rows('outbox')), 1)
        self.assertEqual({row['event_id'] for row in self.records('event')},
                         {item['event_id'] for item in successful})

    def test_two_forms_from_same_version_cannot_overwrite_each_other(self):
        _, first = self.form(mid='one')
        _, second = self.form(mid='two', values={**VALUES, 'verbosity': 'low'})
        second['header']['event_id'] = 'second-form'
        self.assertTrue(self.gateway.controller.accept(first)['ok'])
        self.assertEqual(self.gateway.controller.accept(second)['code'], 'CARD_VERSION_CONFLICT')
        self.assertEqual(self.settings(), (2, SAVED))

    def test_noop_and_version_ceiling_are_atomic(self):
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_settings SET version=?,settings=?', (2147483647, json.dumps(SAVED)))
        _, same = self.form(mid='same')
        self.assertTrue(self.gateway.controller.accept(same)['ok'])
        _, changed = self.form(mid='change', values={**VALUES, 'verbosity': 'low'})
        changed['header']['event_id'] = 'changed-at-limit'
        self.assertEqual(self.gateway.controller.accept(changed)['code'], 'CARD_VERSION_LIMIT')
        self.assertEqual(self.settings(), (2147483647, SAVED))

    def test_any_missing_extra_wrong_type_or_unverified_value_saves_nothing(self):
        _, payload = self.form(); before = self.unchanged()
        variants = [None, {}, [], {**VALUES, 'temperature': '1'}]
        variants += [{k:v for k,v in VALUES.items() if k != key} for key in VALUES]
        variants += [{**VALUES, key:value} for key, bad in {
            'web_search': (False, 0, 'true', 'FALSE', ' false'),
            'verbosity': ('medium', None, ['low'], {'value':'low'}, 'low\n'),
            'reasoning_effort': ('none', 'high', True, 'low '*1000)}.items() for value in bad]
        for values in variants:
            with self.subTest(values=values):
                bad = copy.deepcopy(payload); bad['event']['action']['form_value'] = values
                result = self.gateway.controller.accept(bad)
                self.assertFalse(result['ok'])
                self.assertEqual(result['code'], 'CARD_FORM_VALUES_INVALID')
                self.assertEqual(self.unchanged(), before)

    def test_every_identity_nonce_message_and_submit_name_is_checked(self):
        _, payload = self.form(); before = self.unchanged()
        paths = [('header','app_id'), ('header','tenant_key'), ('event','operator','open_id'),
                 ('event','context','open_chat_id'), ('event','context','open_message_id'),
                 ('event','action','value','nonce'), ('event','action','name')]
        for path in paths:
            with self.subTest(path=path):
                bad = copy.deepcopy(payload); branch = bad
                for key in path[:-1]: branch = branch[key]
                branch[path[-1]] = 'different'
                self.assertFalse(self.gateway.controller.accept(bad)['ok'])
                self.assertEqual(self.unchanged(), before)

    def test_plain_and_form_tokens_cannot_be_substituted(self):
        _, form = self.form(); before = self.settings()
        bad = copy.deepcopy(form); bad['event']['action']['value']['v'] = 1
        del bad['event']['action']['form_value']
        self.assertEqual(self.gateway.controller.accept(bad)['code'], 'CARD_ACTION_MISMATCH')
        result = self.request(mid='single'); self.gateway.delivery.send_once(result['send_id'], self.transport)
        token = json.loads(self.cards[-1].content)['elements'][1]['actions'][0]['value']; token['v'] = 2
        bad = form_callback(token, message_id='synthetic-card-2')
        self.assertEqual(self.gateway.controller.accept(bad)['code'], 'CARD_ACTION_MISMATCH')
        self.assertEqual(self.settings(), before)

    def test_single_field_legacy_callback_still_rejects_form_values(self):
        result = self.request(); self.gateway.delivery.send_once(result['send_id'], self.transport)
        token = json.loads(self.cards[-1].content)['elements'][1]['actions'][0]['value']
        self.assertEqual(self.gateway.controller.accept(form_callback(token))['code'], 'CARD_EVENT_INVALID')
        self.assertTrue(self.gateway.controller.accept(callback(token))['ok'])

    def test_expiry_and_owner_revocation_do_not_apply(self):
        _, payload = self.form(); before = self.settings()
        self.permitted = False
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ACCESS_DENIED')
        self.permitted = True; self.now += 300
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_ACTION_EXPIRED')
        self.assertEqual(self.settings(), before)

    def test_new_topic_rejects_form(self):
        _, payload = self.form()
        self.gateway.accept(event('/new', message_id='new-topic'))
        before = self.settings()
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_SESSION_CHANGED')
        self.assertEqual(self.settings(), before)

    def test_text_setting_after_creation_rejects_whole_form(self):
        _, payload = self.form()
        self.gateway.accept(event('/set web_search false', message_id='text-set'))
        before = self.settings()
        self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_VERSION_CONFLICT')
        self.assertEqual(self.settings(), before)

    def test_outbox_failure_rolls_back_all_fields_action_and_event(self):
        _, payload = self.form(); before = self.unchanged()
        with patch('bridge.card_settings_preview.Store.emit', side_effect=sqlite3.OperationalError('synthetic')):
            self.assertEqual(self.gateway.controller.accept(payload)['code'], 'CARD_STORAGE_UNAVAILABLE')
        self.assertEqual(self.unchanged(), before)

    def test_queued_question_keeps_frozen_settings_and_later_question_gets_whole_form(self):
        first = self.gateway.accept(event('synthetic first question', message_id='first-question'))
        task = copy.deepcopy(dict(self.store.task(first['task_id'])))
        _, payload = self.form(); usage = self.rows('poe_text_grants')
        self.assertTrue(self.gateway.controller.accept(payload)['ok'])
        self.assertEqual(dict(self.store.task(first['task_id'])), task)
        self.assertEqual(self.rows('poe_text_grants'), usage)
        second = self.gateway.accept(event('synthetic second question', message_id='second-question'))
        snapshot = json.loads(self.store.task(second['task_id'])['snapshot'])
        self.assertEqual(snapshot['config_version'], 2)
        self.assertEqual(snapshot['settings'], SAVED)

    def test_restart_keeps_form_delivery_and_callback_idempotence(self):
        requested = self.request_form()
        reopened = self.make_gateway()
        self.assertTrue(self.request_form(gateway=reopened)['duplicate'])
        reopened.delivery.send_once(requested['send_id'], self.transport)
        token = json.loads(self.cards[-1].content)['elements'][1]['elements'][-1]['value']
        payload = form_callback(token)
        self.assertTrue(reopened.controller.accept(payload)['ok']); before = self.unchanged()
        self.assertTrue(self.make_gateway().controller.accept(payload)['duplicate'])
        self.assertEqual(self.unchanged(), before)
        self.assertEqual(len(self.cards), 1)

    def test_unknown_form_delivery_remains_unbound_and_never_resends(self):
        requested = self.request_form(); envelopes = []
        def unknown(envelope): envelopes.append(envelope); return None
        result = self.gateway.delivery.send_once(requested['send_id'], unknown)
        self.assertEqual(result['state'], 'UNKNOWN'); before = self.unchanged()
        reopened = self.make_gateway()
        self.assertEqual(reopened.delivery.send_once(requested['send_id'], unknown)['state'], 'UNKNOWN')
        token = json.loads(envelopes[0].content)['elements'][1]['elements'][-1]['value']
        self.assertEqual(reopened.controller.accept(form_callback(token))['code'], 'CARD_ACTION_NOT_BOUND')
        self.assertEqual(self.unchanged(), before); self.assertEqual(len(envelopes), 1)

    def test_form_definition_tampering_invalidates_delivery_before_save(self):
        _, payload = self.form(); before = self.settings()
        with self.store.transaction() as c:
            ctl = self.gateway.controller; row = ctl.records.find(c, 'action', id=payload['event']['action']['value']['action_id'])
            expanded = card_form.specification(); expanded['fields']['web_search'].append('true')
            ctl.records.update(c, 'action', row, value=json.dumps(expanded))
        self.assertFalse(self.gateway.controller.accept(payload)['ok'])
        self.assertEqual(self.settings(), before)

    def test_disabled_cards_and_malformed_command_do_not_create_forms(self):
        self.assertFalse(self.request_form(gateway=self.make_gateway(enabled=False))['ok'])
        self.assertFalse(self.gateway.accept(event('/settings-form verbosity low', message_id='bad-form'))['ok'])
        self.assertEqual(self.records('action'), [])
        self.assertEqual(self.cards, [])

    def test_normalized_form_is_immutable_and_field_order_does_not_change_fingerprint(self):
        _, payload = self.form(); first = normalize_card(payload, 'app', 'tenant')
        payload['event']['action']['form_value'] = dict(reversed(list(VALUES.items())))
        second = normalize_card(payload, 'app', 'tenant')
        self.assertEqual(first.fingerprint(), second.fingerprint())
        payload['event']['action']['form_value']['verbosity'] = 'low'
        self.assertEqual(dict(first.form_values), VALUES)


@unittest.skipUnless(HAS_SDK, 'optional official Feishu SDK is not installed')
class FormSdkTests(FormFixture):
    def setUp(self):
        super().setUp()
        loop = asyncio.new_event_loop(); asyncio.set_event_loop(loop)
        self.addCleanup(asyncio.set_event_loop, None); self.addCleanup(loop.close)

    def response(self, payload):
        from lark_oapi import JSON
        from lark_oapi.event.callback.model.p2_card_action_trigger import P2CardActionTrigger
        data = P2CardActionTrigger(payload)
        self.assertEqual(data.event.action.form_value, payload['event']['action']['form_value'])
        return json.loads(JSON.marshal(self.gateway.on_sdk_card(data)))

    def test_official_builder_keeps_legacy_form_and_only_frozen_opaque_token(self):
        self.form(); request = build_card_request(self.cards[0]); content = json.loads(request.body.content)
        self.assertNotIn('schema', content)
        form = content['elements'][1]
        self.assertEqual(form['tag'], 'form')
        self.assertEqual([i['name'] for i in form['elements'][:-1]], list(card_form.FIELDS))
        self.assertEqual(form['elements'][-1]['action_type'], 'form_submit')
        token = form['elements'][-1]['value']
        self.assertEqual(set(token), {'v','nonce','action_id'}); self.assertEqual(token['v'], 2)
        self.assertNotIn('alice', self.cards[0].content)
        self.assertNotIn('temperature', self.cards[0].content)

    def test_official_callback_preserves_all_fields_and_returns_green_saved_card(self):
        _, payload = self.form(); response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'success')
        self.assertEqual(response['card']['type'], 'raw')
        self.assertEqual(response['card']['data']['header']['template'], 'green')
        text = json.dumps(response['card']['data'], ensure_ascii=False)
        self.assertIn('V2', text); self.assertNotIn('"form"', text); self.assertNotIn('"button"', text)
        self.assertEqual(self.settings(), (2, SAVED))
        self.assertEqual(self.response(payload), response)

    def test_official_callback_invalid_field_has_error_and_no_success_card(self):
        _, payload = self.form(values={**VALUES, 'verbosity':'medium'}); before = self.unchanged()
        response = self.response(payload)
        self.assertEqual(response['toast']['type'], 'error'); self.assertNotIn('card', response)
        self.assertIn('全部三项', response['toast']['content'])
        self.assertIn('low 或 high', response['toast']['content'])
        self.assertEqual(self.unchanged(), before)
