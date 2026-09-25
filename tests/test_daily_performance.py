"""Actual daily-store hot paths, synthetic records only; no platform access."""
from contextlib import closing, contextmanager
import sqlite3
import unittest
import uuid
from unittest.mock import patch

from bridge.daily_delivery import topic_text_delivered
from bridge.daily_execution import answer_parts
from bridge.daily_store import HOT_INDEXES, migrate
import test_daily_service as daily


class DailyPerformanceTests(unittest.TestCase):
    def setUp(self):
        self.f = daily.DailyServiceTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.store = self.f.store

    def seed_history(self, count):
        topic = self.f.start()
        with self.store.transaction() as c:
            job = c.execute('SELECT * FROM daily_jobs WHERE session_id=?', (topic['id'],)).fetchone()
            original = c.execute('SELECT * FROM tasks WHERE id=?', (job['task_id'],)).fetchone()
            for i in range(count):
                tid = f'perf-history-{i}'
                c.execute("INSERT INTO tasks(id,scope,state,snapshot,result,created) VALUES(?,?,'SUCCEEDED',?,?,?)",
                          (tid, original['scope'], original['snapshot'], '中' * 6000, i))
                c.execute("INSERT INTO daily_jobs(task_id,session_id,batch_id,phase) VALUES(?,?,?,'COMPLETE')",
                          (tid, topic['id'], job['batch_id']))
                for part in range(2):
                    mid = uuid.uuid5(uuid.NAMESPACE_URL, f'poe-bridge-daily:answer:{tid}:{part}').hex
                    c.execute("INSERT INTO outbox(id,scope,chat_id,content,state,created) VALUES(?,?,?,'{}','SENT',?)",
                              (mid, topic['scope'], topic['chat_id'], i))
                    c.execute("INSERT INTO daily_outbox VALUES(?,?,?,?,1,'text','answer',?)",
                              (mid, topic['id'], topic['anchor_id'], topic['thread_id'], f'om_{i}_{part}'))
        return topic

    def test_history_checks_batch_queries_and_recheck_missing_changed_receipts(self):
        for count in (10, 100, 1000):
            with self.subTest(rounds=count):
                topic = self.seed_history(count)
                statements = []
                with closing(self.store.connect()) as c:
                    c.set_trace_callback(statements.append)
                    self.assertTrue(topic_text_delivered(c, topic['id']))
                selects = [s for s in statements if s.startswith('SELECT')]
                self.assertEqual(len(selects), 1 + (count + 127) // 128)
                mid = uuid.uuid5(uuid.NAMESPACE_URL, f'poe-bridge-daily:answer:perf-history-{count//2}:1').hex
                with self.store.transaction() as c:
                    c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?", (mid,))
                    self.assertFalse(topic_text_delivered(c, topic['id']))
                    c.execute("UPDATE outbox SET state='SENT' WHERE id=?", (mid,))
                    self.assertTrue(topic_text_delivered(c, topic['id']))
                    c.execute('DELETE FROM daily_outbox WHERE id=?', (mid,))
                    self.assertFalse(topic_text_delivered(c, topic['id']))
                    # Remove only synthetic history so the next size is independent.
                    c.execute("DELETE FROM daily_outbox WHERE id IN (SELECT id FROM outbox WHERE content='{}')")
                    c.execute("DELETE FROM outbox WHERE content='{}'")
                    c.execute("DELETE FROM daily_jobs WHERE task_id LIKE 'perf-history-%'")
                    c.execute("DELETE FROM tasks WHERE id LIKE 'perf-history-%'")

    def test_utf8_split_matches_original_partition_without_changing_part_ids(self):
        def original(text, limit):
            result, part, size = [], [], 0
            for char in text:
                n = len(char.encode('utf-8'))
                if size + n > limit:
                    result.append(''.join(part)); part, size = [], 0
                part.append(char); size += n
            if part: result.append(''.join(part))
            return result
        for text in ('', '中'*6000, '😀'*8000, ('aé中😀\n' * 4000)):
            for limit in (4, 7, 12000):
                self.assertEqual(list(answer_parts(text, limit)), original(text, limit))

    def test_index_upgrade_backs_up_preserves_rows_and_uses_search_plans(self):
        self.f.start()
        with self.store.transaction() as c:
            before = list(c.execute('SELECT * FROM tasks'))
            for name in HOT_INDEXES: c.execute(f'DROP INDEX {name}')
        backup = migrate(self.f.path)
        self.assertTrue(backup.is_file())
        with closing(sqlite3.connect(backup)) as c:
            self.assertFalse(c.execute("SELECT 1 FROM sqlite_master WHERE name='daily_outbox_state'").fetchone())
        with closing(self.store.connect()) as c:
            self.assertEqual(before, list(c.execute('SELECT * FROM tasks')))
            probes = [
                ("SELECT o.id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.state='PENDING' ORDER BY o.rowid LIMIT 1", (), 'daily_outbox_state'),
                ('SELECT task_id FROM daily_jobs WHERE session_id=?', ('scope',), 'daily_jobs_session'),
                ("SELECT id FROM daily_files WHERE batch_id=? AND state='DOWNLOADING'", ('batch',), 'daily_files_batch_state'),
            ]
            for sql, args, index in probes:
                plan = ' '.join(row[3] for row in c.execute('EXPLAIN QUERY PLAN ' + sql, args))
                self.assertIn(index, plan)
                self.assertNotIn('SCAN ', plan)
        self.assertIsNone(migrate(self.f.path))

    def test_idle_delivery_does_not_request_a_write_transaction(self):
        with patch.object(self.store, 'transaction', side_effect=AssertionError('idle writer')):
            self.assertIsNone(self.store.claim_delivery())

    def test_idle_file_image_and_video_pollers_do_not_request_write_locks(self):
        from bridge.daily_files import DailyFileDownloads
        from bridge.daily_image_results import SCHEMA as IMAGE_SCHEMA, DailyImageResults
        from bridge.daily_video_results import SCHEMA as VIDEO_SCHEMA, DailyVideoResults
        with self.store.transaction() as c:
            c.executescript(IMAGE_SCHEMA + VIDEO_SCHEMA)
        files=DailyFileDownloads(self.f.service,None)
        images=DailyImageResults(self.store);videos=DailyVideoResults(self.store)
        self.assertTrue(images.enabled);self.assertTrue(videos.enabled)
        with patch.object(self.store,'transaction',side_effect=AssertionError('idle writer')):
            self.assertFalse(files.poll_once())
            self.assertIsNone(images.poll_once(None))
            self.assertIsNone(videos.upload_once(None))

    def test_delivery_probe_does_not_claim_a_row_consumed_before_transaction(self):
        self.f.message('one')
        real = self.store.transaction
        @contextmanager
        def raced():
            with real() as c:
                c.execute("UPDATE outbox SET state='SENDING' WHERE state='PENDING'")
            with real() as c: yield c
        with patch.object(self.store, 'transaction', raced):
            self.assertIsNone(self.store.claim_delivery())


if __name__ == '__main__':
    unittest.main()
