"""Gemini queue, receipt and historical topic contracts; no external generation."""
import json
import unittest

import test_daily_native as fixtures
from bridge.daily_catalog import DailyCatalog
from bridge.daily_model_support import CAPABILITY, PREVIOUS_CAPABILITY
from bridge.daily_native import DailyNativeHost


class GeminiReplacementTests(unittest.TestCase):
    def setUp(self):
        self.n = fixtures.DailyNativeTests()
        self.n.setUp()
        self.addCleanup(self.n.doCleanups)
        self.n.f.use_current_catalog()
        self.entries = self.n.f.catalog.entries
        self.n.f.service.catalog = DailyCatalog([self.entries['Gemini-4-Neon']])
        self.n.health(models_capability=CAPABILITY)
        self.reconnect(CAPABILITY)

    def reconnect(self, capability):
        n = self.n
        n.host.close()
        n.host = DailyNativeHost(n.root, 'chrome-extension://' + 'a'*32 + '/')
        self.addCleanup(n.host.close)
        n.session = None
        n.call('hello', models_capability=capability)

    def test_carbon_worker_waits_without_altering_task_then_current_worker_claims_neon(self):
        n = self.n
        topic = n.f.start()
        original = n.f.row('SELECT * FROM tasks')
        self.reconnect(PREVIOUS_CAPABILITY)
        self.assertIsNone(n.call('poll', tab_id=17)['job'])
        self.assertEqual(n.f.row('SELECT * FROM tasks'), original)
        self.reconnect(CAPABILITY)
        job = n.call('poll', tab_id=17)['job']
        self.assertEqual(job['session_id'], topic['id'])
        self.assertEqual(job['target_url'], 'https://poe.com/Gemini-4-Neon')
        self.assertEqual(job['model']['profile'], 'gemini-neon-v1')

    def test_parameters_and_unique_reply_stay_on_original_topic_and_followup(self):
        n = self.n
        topic = n.claim()
        self.assertEqual(n.job['parameters'], {'web_search': False, 'thinking_level': 'low'})
        permit = n.submitted(url='https://poe.com/chat/NeonSynthetic')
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
        self.assertEqual(followup['target_url'], 'https://poe.com/chat/NeonSynthetic')
        self.assertEqual(followup['model'], n.job['model'])
        self.assertEqual(followup['parameters'], n.job['parameters'])

    def test_frozen_argon_keeps_its_configuration_queue_and_conversation(self):
        self.verify_frozen_topic('Gemini-4-Argon', 'https://poe.com/chat/HistoricalArgon')

    def test_frozen_carbon_keeps_its_configuration_queue_and_conversation(self):
        self.verify_frozen_topic('Gemini-4-Carbon', 'https://poe.com/chat/HistoricalCarbon')

    def verify_frozen_topic(self, model, url):
        f = self.n.f
        old = json.loads(json.dumps(self.entries[model]))
        old['enabled'] = True
        old['parameters']['web_search']['default'] = True
        old['parameters']['thinking_level']['default'] = 'high'
        f.service.catalog = DailyCatalog([old])
        topic = f.start()
        original = f.row('SELECT * FROM tasks')
        frozen = json.loads(original['snapshot'])
        self.assertEqual(frozen['parameters'], {'web_search': True, 'thinking_level': 'high'})
        with f.store.transaction() as c:
            c.execute('UPDATE daily_sessions SET poe_url=? WHERE id=?', (url, topic['id']))
        f.use_current_catalog()
        self.assertFalse(f.catalog.entries[model]['enabled'])
        self.assertEqual(f.service.accept_card(f.callback(topic['id'], 'default'))['toast']['type'], 'error')
        f.message('continue original topic', thread_id=topic['thread_id'])
        self.assertEqual(f.row('SELECT * FROM tasks WHERE id=?', (original['id'],)), original)
        followup = json.loads(f.row('SELECT snapshot FROM tasks ORDER BY rowid DESC LIMIT 1')['snapshot'])
        self.assertEqual(followup['model'], frozen['model'])
        self.assertEqual(followup['parameters'], frozen['parameters'])
        self.assertEqual(f.row('SELECT poe_url FROM daily_sessions WHERE id=?', (topic['id'],))['poe_url'], url)
