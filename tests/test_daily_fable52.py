"""Synthetic ordinary-entry and executor contracts; no external generation."""
import json
import unittest

import test_daily_native as fixtures
from bridge.daily_catalog import DailyCatalog
from bridge.daily_model_support import CAPABILITY, PREVIOUS_CAPABILITY
from bridge.daily_native import DailyNativeHost


class Fable52Tests(unittest.TestCase):
    def setUp(self):
        self.n = fixtures.DailyNativeTests()
        self.n.setUp()
        self.addCleanup(self.n.doCleanups)
        self.n.f.use_current_catalog()
        self.entries = self.n.f.catalog.entries
        self.n.f.service.catalog = DailyCatalog([self.entries['Claude-Fable-5.2']])
        self.n.health(models_capability=CAPABILITY)
        self.reconnect(CAPABILITY)

    def reconnect(self, capability):
        n = self.n
        n.host.close()
        n.host = DailyNativeHost(n.root, 'chrome-extension://' + 'a'*32 + '/')
        self.addCleanup(n.host.close)
        n.session = None
        n.call('hello', models_capability=capability)

    def test_old_worker_cannot_claim_new_model_and_current_worker_can(self):
        n = self.n
        topic = n.f.start()
        original = n.f.row('SELECT * FROM tasks')
        self.reconnect(PREVIOUS_CAPABILITY)
        self.assertIsNone(n.call('poll', tab_id=17)['job'])
        self.assertEqual(n.f.row('SELECT * FROM tasks'), original)
        self.reconnect(CAPABILITY)
        job = n.call('poll', tab_id=17)['job']
        self.assertEqual(job['session_id'], topic['id'])
        self.assertEqual(job['target_url'], 'https://poe.com/Claude-Fable-5.2')
        self.assertEqual(job['model']['profile'], 'claude-fable-52-v1')

    def test_frozen_parameters_and_unique_answer_return_to_original_topic(self):
        n = self.n
        topic = n.claim()
        self.assertEqual(n.job['parameters'], {
            'web_search': False, 'reasoning_effort': 'low', 'show_reasoning': False})
        permit = n.submitted(url='https://poe.com/chat/Fable52Synthetic')
        n.call('complete', **n.bound, permit=permit, question_id='message-101',
               answer_id='message-102', answer='42')
        n.call('cleaned', **n.bound, tab_closed=False)
        n.f.deliver()
        receipt = n.f.row("SELECT d.session_id,d.thread_id,o.state FROM daily_outbox d "
                         "JOIN outbox o ON o.id=d.id WHERE d.purpose='answer'")
        self.assertEqual(receipt, {'session_id': topic['id'], 'thread_id': topic['thread_id'], 'state': 'SENT'})
        self.assertEqual(n.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='answer'")['n'], 1)
        n.f.message('continue', thread_id=topic['thread_id'])
        followup = n.call('poll', tab_id=17)['job']
        self.assertEqual(followup['target_url'], 'https://poe.com/chat/Fable52Synthetic')
        self.assertEqual(followup['model'], n.job['model'])
        self.assertEqual(followup['parameters'], n.job['parameters'])

    def test_retired_51_keeps_queued_snapshot_frozen_true_and_poe_binding(self):
        f = self.n.f
        old = json.loads(json.dumps(self.entries['Claude-Fable-5.1']))
        old['enabled'] = True
        old['parameters']['show_reasoning'] = {'options': [False, True], 'default': True}
        f.service.catalog = DailyCatalog([old])
        topic = f.start()
        original = f.row('SELECT * FROM tasks')
        frozen = json.loads(original['snapshot'])
        self.assertIs(frozen['parameters']['show_reasoning'], True)
        url = 'https://poe.com/chat/HistoricalFable51'
        with f.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?', (url, topic['id']))
        f.use_current_catalog()
        self.assertFalse(f.catalog.entries['Claude-Fable-5.1']['enabled'])
        self.assertEqual(f.service.accept_card(f.callback(topic['id'], 'default'))['toast']['type'], 'error')
        f.message('continue old Fable', thread_id=topic['thread_id'])
        self.assertEqual(f.row('SELECT * FROM tasks WHERE id=?', (original['id'],)), original)
        followup = json.loads(f.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot'])
        self.assertEqual(followup['model'], frozen['model'])
        self.assertEqual(followup['parameters'], frozen['parameters'])
        self.assertEqual(f.row('SELECT poe_url FROM daily_sessions WHERE id=?', (topic['id'],))['poe_url'], url)
