"""Enqueue the last paid question between an empty claim and idle readback."""
from contextlib import closing
from unittest.mock import patch

from test_owner_text import TextFixture
from test_owner_text_runtime7 import TextRuntime7Fixture


class IdleClaimRaceChecks:
    def check_last_slot_arrival(self):
        claim = self.host.store.claim
        accepted = []

        def empty_then_enqueue(*args, **kwargs):
            result = claim(*args, **kwargs)
            self.assertIsNone(result)
            accepted.append(self.send('last paid question')['task_id'])
            return result

        with patch.object(self.host.store, 'claim', side_effect=empty_then_enqueue):
            idle = self.call('claim')
        self.assertIsNone(idle['job'])
        self.assertFalse(idle['blocked'])
        self.assertTrue(idle['available'], 'The newly queued last slot must keep the client polling.')
        self.assertEqual(self.used(), self.budget)
        self.job = self.call('claim')['job']
        self.assertEqual(self.job['task_id'], accepted[0])
        self.finish('one answer')
        self.assertIsNone(self.call('claim')['job'])
        self.assertFalse(self.call('claim')['available'])
        self.assertEqual(self.used(), self.budget)
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT count(*) FROM outbox WHERE content=?',
                ('[Poe / GPT-5.4-Nano]\none answer',)).fetchone()[0], 1)

    def check_unclaimed_cancellation_does_not_reopen_budget(self):
        task = self.send('cancel before execution')['task_id']
        self.assertTrue(self.send('/cancel '+task)['ok'])
        idle = self.call('claim')
        self.assertIsNone(idle['job'])
        self.assertFalse(idle['available'])
        self.assertEqual(self.used(), self.budget)


class LegacyIdleClaimTests(IdleClaimRaceChecks, TextFixture):
    budget = 1

    def test_last_slot_arriving_between_transactions_is_claimed_once(self):
        self.call('hello')
        self.check_last_slot_arrival()

    def test_cancelled_last_slot_does_not_reopen_budget(self):
        self.call('hello')
        self.check_unclaimed_cancellation_does_not_reopen_budget()


class Schema7IdleClaimTests(IdleClaimRaceChecks, TextRuntime7Fixture):
    # The migration fixture has already used one question before this test.
    budget = 2

    def test_last_slot_arriving_between_transactions_is_claimed_once(self):
        self.ready(); self.addCleanup(self.host.close); self.connect()
        self.check_last_slot_arrival()

    def test_cancelled_last_slot_does_not_reopen_budget(self):
        self.ready(); self.addCleanup(self.host.close); self.connect()
        self.check_unclaimed_cancellation_does_not_reopen_budget()
