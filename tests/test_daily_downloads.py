from contextlib import closing, contextmanager
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge.attachment_stream import CHUNK_BYTES
from bridge.daily_catalog import DailyCatalog
from bridge.daily_files import DailyFileDownloads, restore_batch, spool_root
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore, migrate
from bridge.domain import BridgeError
from bridge.feishu_threads import normalize_daily
from bridge.store import Store
from test_m1 import event


class Crash(BaseException):
    pass


class SyntheticStream:
    def __init__(self, size, *, mime='made-up/arbitrary', fail_after=None, failure=OSError):
        self.remaining, self.calls, self.max_read = size, 0, 0
        self.headers = {'Content-Type': mime}
        self.fail_after, self.failure = fail_after, failure

    def read(self, limit):
        if not 0 < limit <= CHUNK_BYTES:
            raise AssertionError('unbounded download read')
        self.calls += 1
        self.max_read = max(self.max_read, limit)
        if self.fail_after is not None and self.calls > self.fail_after:
            raise self.failure('synthetic source interruption')
        size = min(limit, self.remaining)
        self.remaining -= size
        return b'\x93' * size


class SyntheticSource:
    def __init__(self):
        self.entries, self.calls, self.before_open = {}, [], None

    @contextmanager
    def open(self, message_id, resource_key, *, resource_type):
        self.calls.append((message_id, resource_key, resource_type))
        if self.before_open:
            self.before_open(message_id)
        stream, length, close_error = self.entries[message_id]
        yield stream, length
        if close_error:
            raise OSError('synthetic source completion failure')


class DailyDownloadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bridge-daily-downloads-')
        self.addCleanup(self.temp.cleanup)
        self.path = Path(self.temp.name) / 'state.sqlite3'
        Store(self.path)
        migrate(self.path)
        self.store = DailyStore(self.path)
        self.catalog = DailyCatalog(json.loads((Path(__file__).resolve().parents[1]/'config/models.example.json').read_text()))
        self.service = DailyService(self.store, self.catalog, app_id='app', tenant_key='tenant')
        self.source = SyntheticSource()
        self.downloads = DailyFileDownloads(self.service, self.source)
        self.sequence = 0

    def row(self, sql, args=()):
        with closing(self.store.connect()) as c:
            row = c.execute(sql, args).fetchone()
            return dict(row) if row else None

    def file(self, file_id):
        return self.row('SELECT * FROM daily_files WHERE id=?', (file_id,))

    def batch(self, file_id):
        return self.row('SELECT * FROM daily_batches WHERE id=?', (self.file(file_id)['batch_id'],))

    def topic(self, batch):
        return self.row('SELECT * FROM daily_sessions WHERE id=?', (batch['session_id'],))

    def accept(self, size=9, *, name='same.unknown', kind='file', user='alice',
               declared='actual', length='actual', mime='made-up/arbitrary', fail_after=None,
               failure=OSError, close_error=False, service=None):
        self.sequence += 1
        mid = 'om_daily_file_' + str(self.sequence)
        payload = event('', user, mid)
        data = {'file_name': name, ('image_key' if kind == 'image' else 'file_key'): 'resource_' + str(self.sequence)}
        if declared == 'actual':
            data['file_size'] = size
        elif declared is not None:
            data['file_size'] = declared
        payload['event']['message'].update(message_type=kind, content=json.dumps(data))
        service = service or self.service
        payload['header'].update(app_id=service.app_id, tenant_key=service.tenant_key)
        payload['event']['sender']['tenant_key'] = service.tenant_key
        result = service.handle(normalize_daily(payload, service.app_id, service.tenant_key))
        stream = SyntheticStream(size, mime=mime, fail_after=fail_after, failure=failure)
        self.source.entries[mid] = (stream, size if length == 'actual' else length, close_error)
        return result, stream

    def ready(self, **fields):
        result, stream = self.accept(**fields)
        self.assertTrue(result['ok'], result)
        self.assertTrue(self.downloads.poll_once())
        self.assertEqual(self.file(result['file_id'])['state'], 'READY')
        return result['file_id']

    def disk_path(self, file_id):
        row, batch = self.file(file_id), self.batch(file_id)
        return spool_root(self.store) / json.loads(batch['spool_ref'])['storage_id'] / (row['local_ref'] + '.bin')

    def mark_removed(self, file_id):
        with self.store.transaction() as c:
            c.execute("UPDATE daily_files SET state='REMOVED' WHERE id=?", (file_id,))

    def queue(self, file_id):
        with self.store.transaction() as c:
            batch = self.batch(file_id)
            c.execute("UPDATE daily_sessions SET state='ACTIVE',thread_id=?,root_id=? WHERE id=?",
                      ('omt_' + batch['session_id'], 'om_root_' + batch['session_id'], batch['session_id']))
            c.execute("UPDATE daily_batches SET question='synthetic question' WHERE id=?", (batch['id'],))
            topic = self.store.topic(c, batch['session_id'], batch['scope'])
            batch = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (batch['id'],)).fetchone())
            return self.store.queue(c, topic, batch)

    def terminal(self, file_id, state='SUCCEEDED', *, phase='DONE', batch_state='DONE', clean=1):
        task_id = self.queue(file_id)
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET state=? WHERE id=?', (state, task_id))
            c.execute('UPDATE daily_jobs SET phase=? WHERE task_id=?', (phase, task_id))
            c.execute('UPDATE daily_batches SET state=? WHERE task_id=?', (batch_state, task_id))
            c.execute('UPDATE daily_executor SET task_id=?,clean=? WHERE id=1', (task_id, clean))
        return task_id

    def test_registration_committed_before_source_opens_and_ready_survives_restart(self):
        result, stream = self.accept(size=CHUNK_BYTES + 7)
        file_id = result['file_id']
        def before_open(mid):
            row = self.file(file_id)
            self.assertEqual(row['state'], 'DOWNLOADING')
            self.assertRegex(row['local_ref'], '^[0-9a-f]{32}$')
            self.assertEqual(json.loads(self.batch(file_id)['spool_ref'])['files'], [])
            self.assertFalse(self.disk_path(file_id).exists())
        self.source.before_open = before_open
        self.assertTrue(self.downloads.poll_once())
        batch = self.batch(file_id)
        spool = restore_batch(DailyStore(self.path), self.topic(batch), batch)
        self.assertEqual(spool.state, 'OPEN')
        self.assertEqual(spool.files[0].actual_size, CHUNK_BYTES + 7)
        self.assertEqual(stream.max_read, CHUNK_BYTES)
        self.assertEqual(self.downloads.recover()['interrupted'], 0)
        self.assertFalse(self.downloads.poll_once())
        self.assertEqual(len(self.source.calls), 1)

    def test_zero_unknown_mime_duplicate_names_and_media_resource_routes(self):
        ids = []
        for kind, mime in [('file', ''), ('image', 'image/x-new'), ('audio', 'audio/custom'),
                           ('media', 'video/not-known'), ('file', 'application/x-unlisted')]:
            result, stream = self.accept(size=0, kind=kind, name='../same.any', declared=None,
                                         length=None, mime=mime)
            self.assertTrue(result['ok'], result)
            self.assertTrue(self.downloads.poll_once())
            row = self.file(result['file_id'])
            self.assertEqual((row['state'], row['size'], row['mime']), ('READY', 0, mime))
            self.assertEqual(self.source.calls[-1][2], 'image' if kind == 'image' else 'file')
            ids.append(row['local_ref'])
        self.assertEqual(len(set(ids)), 5)
        rejected, unused = self.accept(size=1)
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['code'], 'FILE_COUNT_REJECTED')
        self.assertFalse(self.downloads.poll_once())
        self.assertEqual(len(self.source.calls), 5)

    def test_declared_or_header_oversize_rejected_without_payload_read(self):
        rejected, stream = self.accept(size=0, declared=30_000_001)
        self.assertFalse(rejected['ok'])
        self.assertEqual(rejected['code'], 'FILE_SIZE_REJECTED')
        result, stream = self.accept(size=0, declared=None, length=30_000_001)
        self.assertTrue(self.downloads.poll_once())
        self.assertEqual(self.file(result['file_id'])['error_code'], 'FILE_SIZE_REJECTED')
        self.assertEqual(stream.calls, 0)

    def test_header_declared_mismatch_and_short_source_preserve_previous_ready(self):
        ready = self.ready(size=7)
        path = self.disk_path(ready)
        for actual, declared, length in ((4, 4, 5), (4, 5, None)):
            result, stream = self.accept(size=actual, declared=declared, length=length)
            self.assertTrue(self.downloads.poll_once())
            self.assertEqual(self.file(result['file_id'])['state'], 'FAILED')
            self.assertIsNone(self.file(result['file_id'])['local_ref'])
            self.assertEqual(path.stat().st_size, 7)
            self.assertEqual(self.file(ready)['state'], 'READY')
            self.mark_removed(result['file_id'])
        spool = restore_batch(self.store, self.topic(self.batch(ready)), self.batch(ready))
        self.assertEqual(len(spool.files), 1)

    def test_source_context_completion_error_does_not_mark_file_ready(self):
        result, unused = self.accept(size=12, close_error=True)
        self.assertTrue(self.downloads.poll_once())
        row = self.file(result['file_id'])
        self.assertEqual(row['state'], 'FAILED')
        self.assertEqual(row['error_code'], 'FILE_DOWNLOAD_FAILED')
        self.assertIsNone(row['local_ref'])
        self.assertEqual(json.loads(self.batch(result['file_id'])['spool_ref'])['files'], [])

    def test_stopping_mid_download_is_failed_once_and_does_not_redownload(self):
        result, stream = self.accept(size=CHUNK_BYTES * 2)
        stopped = [False]
        original = stream.read
        def read(limit):
            part = original(limit)
            stopped[0] = True
            return part
        stream.read = read
        self.downloads.stopped = lambda: stopped[0]
        self.assertTrue(self.downloads.poll_once())
        self.assertEqual(self.file(result['file_id'])['error_code'], 'FILE_DOWNLOAD_INTERRUPTED')
        stopped[0] = False
        self.assertFalse(self.downloads.poll_once())
        self.assertEqual(len(self.source.calls), 1)

    def test_crash_during_download_recovers_exact_registered_partial_not_ready_peer(self):
        ready = self.ready(size=8)
        ready_path = self.disk_path(ready)
        result, unused = self.accept(size=CHUNK_BYTES * 2, fail_after=1, failure=Crash)
        with self.assertRaises(Crash):
            self.downloads.poll_once()
        interrupted = result['file_id']
        partial = self.disk_path(interrupted)
        self.assertEqual(partial.stat().st_size, CHUNK_BYTES)
        report = self.downloads.recover()
        self.assertEqual((report['interrupted'], report['deleted_files']), (1, 1))
        self.assertFalse(partial.exists())
        self.assertEqual(ready_path.stat().st_size, 8)
        self.assertEqual(self.file(ready)['state'], 'READY')
        self.assertEqual(self.file(interrupted)['state'], 'FAILED')
        self.assertFalse(self.downloads.poll_once())
        self.assertEqual(len(self.source.calls), 2)

    def test_fsync_to_database_crash_has_registered_file_and_fixed_failure_recovery(self):
        ready = self.ready(size=6)
        ready_path = self.disk_path(ready)
        result, unused = self.accept(size=25)
        with patch.object(self.service, 'issue_card', side_effect=Crash('before result transaction commit')):
            with self.assertRaises(Crash):
                self.downloads.poll_once()
        interrupted = result['file_id']
        row = self.file(interrupted)
        self.assertEqual(row['state'], 'DOWNLOADING')
        completed_path = self.disk_path(interrupted)
        self.assertEqual(completed_path.stat().st_size, 25)
        self.assertNotIn(row['local_ref'], [f['file_id'] for f in json.loads(self.batch(interrupted)['spool_ref'])['files']])
        report = self.downloads.recover()
        self.assertEqual(report['deleted_files'], 1)
        self.assertFalse(completed_path.exists())
        self.assertTrue(ready_path.exists())
        self.assertFalse(self.downloads.poll_once())

    def test_remove_transaction_rollback_keeps_original_reference_and_both_files(self):
        first, second = self.ready(size=5), self.ready(size=7)
        paths = [self.disk_path(first), self.disk_path(second)]
        batch = self.batch(first)
        before = batch['spool_ref']
        with self.assertRaises(Crash):
            with self.store.transaction() as c:
                self.downloads.remove(c, self.topic(batch), batch, [first])
                raise Crash('before removal commit')
        self.assertEqual(self.batch(first)['spool_ref'], before)
        self.assertEqual(self.file(first)['state'], 'READY')
        self.assertTrue(all(path.exists() for path in paths))

    def test_remove_commit_detaches_before_unlink_and_keeps_peer_ready(self):
        first, second = self.ready(size=5), self.ready(size=7)
        first_path, second_path = self.disk_path(first), self.disk_path(second)
        local_ref = self.file(first)['local_ref']
        self.mark_removed(first)
        from bridge.daily_files import _unlink_registered
        def observe(store, reference, file_id):
            durable = json.loads(self.batch(first)['spool_ref'])
            self.assertNotIn(file_id, [f['file_id'] for f in durable['files']])
            self.assertEqual(self.file(first)['state'], 'REMOVED')
            return _unlink_registered(store, reference, file_id)
        with patch('bridge.daily_files._unlink_registered', side_effect=observe):
            report = self.downloads.cleanup_expired()
        self.assertEqual(report['deleted_files'], 1)
        self.assertFalse(first_path.exists())
        self.assertEqual(second_path.stat().st_size, 7)
        self.assertIsNone(self.file(first)['local_ref'])
        self.assertNotIn(local_ref, [f['file_id'] for f in json.loads(self.batch(second)['spool_ref'])['files']])

    def test_crash_after_detachment_before_unlink_is_resumable(self):
        first, second = self.ready(size=5), self.ready(size=7)
        first_path = self.disk_path(first)
        self.mark_removed(first)
        with patch('bridge.daily_files._unlink_registered', side_effect=Crash('after detachment')):
            with self.assertRaises(Crash):
                self.downloads.cleanup_expired()
        self.assertTrue(first_path.exists())
        self.assertIsNotNone(self.file(first)['local_ref'])
        spool = restore_batch(self.store, self.topic(self.batch(second)), self.batch(second))
        self.assertEqual(len(spool.files), 1)
        self.downloads.cleanup_expired()
        self.assertFalse(first_path.exists())
        self.assertEqual(self.file(second)['state'], 'READY')

    def test_crash_after_unlink_before_registry_commit_keeps_live_reference_valid(self):
        first, second = self.ready(size=5), self.ready(size=7)
        first_path = self.disk_path(first)
        self.mark_removed(first)
        from bridge.daily_files import _unlink_registered
        def unlink_then_crash(*args):
            _unlink_registered(*args)
            raise Crash('before clearing local_ref')
        with patch('bridge.daily_files._unlink_registered', side_effect=unlink_then_crash):
            with self.assertRaises(Crash):
                self.downloads.cleanup_expired()
        self.assertFalse(first_path.exists())
        self.assertIsNotNone(self.file(first)['local_ref'])
        spool = restore_batch(self.store, self.topic(self.batch(second)), self.batch(second))
        self.assertEqual(len(spool.files), 1)
        self.downloads.cleanup_expired()
        self.assertIsNone(self.file(first)['local_ref'])

    def test_freeze_rollback_never_deletes_removed_file_or_changes_draft_binding(self):
        first, second = self.ready(size=5), self.ready(size=7)
        first_path, second_path = self.disk_path(first), self.disk_path(second)
        self.mark_removed(first)
        before = self.batch(first)['spool_ref']
        batch = self.batch(first)
        with self.assertRaises(Crash):
            with self.store.transaction() as c:
                c.execute("UPDATE daily_sessions SET state='ACTIVE',thread_id='omt_test',root_id='om_root' WHERE id=?",
                          (batch['session_id'],))
                c.execute("UPDATE daily_batches SET question='question' WHERE id=?", (batch['id'],))
                current = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (batch['id'],)).fetchone())
                self.store.queue(c, self.store.topic(c, batch['session_id'], batch['scope']), current)
                raise Crash('before queue commit')
        self.assertEqual(self.batch(first)['spool_ref'], before)
        self.assertTrue(first_path.exists() and second_path.exists())
        self.assertEqual(self.topic(self.batch(first))['state'], 'DRAFT')

    def test_draft_to_active_freezes_original_scope_and_excludes_removed_file(self):
        first, second = self.ready(size=5), self.ready(size=7)
        self.mark_removed(first)
        task_id = self.queue(second)
        batch = self.batch(second)
        ref = json.loads(batch['spool_ref'])
        self.assertEqual(ref['binding']['conversation_kind'], 'draft')
        self.assertEqual(ref['binding']['task_id'], task_id)
        self.assertEqual([f['file_id'] for f in ref['files']], [self.file(second)['local_ref']])
        restored = restore_batch(self.store, self.topic(batch), batch, task_id=task_id)
        self.assertEqual(restored.state, 'FROZEN')
        with self.assertRaisesRegex(BridgeError, 'FILE_TASK_MISMATCH'):
            restore_batch(self.store, self.topic(batch), batch, task_id='different-task')

    def test_restore_refuses_intent_submitted_and_unknown(self):
        file_id = self.ready()
        task_id = self.queue(file_id)
        for state, phase in [('RUNNING', 'INTENT'), ('RUNNING', 'SUBMITTED'), ('NEEDS_REVIEW', 'NEEDS_REVIEW')]:
            with self.store.transaction() as c:
                c.execute('UPDATE tasks SET state=? WHERE id=?', (state, task_id))
                c.execute('UPDATE daily_jobs SET phase=? WHERE task_id=?', (phase, task_id))
            batch = self.batch(file_id)
            with self.subTest(state=state, phase=phase), self.assertRaisesRegex(BridgeError, 'FILE_SUBMISSION_NOT_SAFE'):
                restore_batch(self.store, self.topic(batch), batch, task_id=task_id)

    def test_restore_refuses_stale_open_reference_after_queue_freezes_batch(self):
        file_id = self.ready()
        stale = self.batch(file_id)
        topic = self.topic(stale)
        self.queue(file_id)
        with self.assertRaisesRegex(BridgeError, 'FILE_BATCH_CHANGED'):
            restore_batch(self.store, topic, stale)

    def test_cleanup_preserves_queued_running_unknown_even_with_cancelled_batch(self):
        for state, phase in [('QUEUED', 'QUEUED'), ('RUNNING', 'PREPARING'), ('NEEDS_REVIEW', 'NEEDS_REVIEW'),
                             ('CLOSED_UNCONFIRMED', 'UNKNOWN')]:
            file_id = self.ready(user='user_' + state)
            path = self.disk_path(file_id)
            self.terminal(file_id, state, phase=phase, batch_state='CANCELLED')
            before = self.batch(file_id)['spool_ref']
            self.downloads.cleanup_expired()
            self.assertTrue(path.exists())
            self.assertEqual(self.batch(file_id)['spool_ref'], before)

    def test_terminal_task_waits_for_actual_browser_release(self):
        file_id = self.ready()
        path = self.disk_path(file_id)
        task_id = self.terminal(file_id, 'FAILED', phase='FAILED', batch_state='FAILED', clean=0)
        report = self.downloads.cleanup_expired()
        self.assertEqual(report['cleaned_batches'], 0)
        self.assertTrue(path.exists())
        with self.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=1 WHERE task_id=?', (task_id,))
        report = self.downloads.cleanup_expired()
        self.assertEqual(report['cleaned_batches'], 1)
        self.assertFalse(path.exists())
        self.assertEqual(self.batch(file_id)['state'], 'CLEANED')

    def test_cleanup_explicit_expiry_and_completion_but_no_implicit_draft_ttl(self):
        draft = self.ready(user='draft')
        draft_path = self.disk_path(draft)
        with self.store.transaction() as c:
            c.execute('UPDATE daily_batches SET created=0 WHERE id=?', (self.batch(draft)['id'],))
        self.downloads.cleanup_expired()
        self.assertTrue(draft_path.exists())
        self.assertEqual(self.batch(draft)['state'], 'OPEN')
        with self.store.transaction() as c:
            c.execute("UPDATE daily_batches SET state='EXPIRED' WHERE id=?", (self.batch(draft)['id'],))
        self.assertEqual(self.downloads.cleanup_expired()['cleaned_batches'], 1)
        completed = self.ready(user='completed')
        completed_path = self.disk_path(completed)
        self.terminal(completed)
        self.assertEqual(self.downloads.cleanup_expired()['cleaned_batches'], 1)
        self.assertFalse(completed_path.exists())

    def test_cleanup_unknown_files_are_retained_not_claimed_cleaned(self):
        file_id = self.ready()
        path = self.disk_path(file_id)
        extra = path.parent / 'unregistered.bin'
        extra.write_bytes(b'synthetic unrelated content')
        self.terminal(file_id)
        report = self.downloads.cleanup_expired()
        self.assertFalse(path.exists())
        self.assertTrue(extra.exists())
        self.assertEqual(self.batch(file_id)['state'], 'CLEANING')
        self.assertEqual(report['cleaned_batches'], 0)
        self.assertIn('FILE_CLEANUP_UNREGISTERED_CONTENT_RETAINED', report['retained'])

    def test_bounded_cleanup_ignores_idle_open_drafts_and_dirty_tasks(self):
        draft = self.ready(user='older-open-draft')
        dirty = self.ready(user='older-dirty-task')
        self.terminal(dirty, clean=0)
        target = self.ready(user='later-expired-draft')
        target_path = self.disk_path(target)
        with self.store.transaction() as c:
            c.execute("UPDATE daily_batches SET state='EXPIRED' WHERE id=?", (self.batch(target)['id'],))
        report = self.downloads.cleanup_expired(limit=1)
        self.assertEqual(report['cleaned_batches'], 1)
        self.assertFalse(target_path.exists())
        self.assertTrue(self.disk_path(draft).exists())
        self.assertTrue(self.disk_path(dirty).exists())

    def test_cleanup_crash_after_rmdir_can_finish_registry_on_restart(self):
        file_id = self.ready()
        path = self.disk_path(file_id)
        self.terminal(file_id)
        original = Path.rmdir
        def remove_then_crash(directory):
            original(directory)
            raise Crash('after empty directory removal')
        with patch.object(Path, 'rmdir', remove_then_crash):
            with self.assertRaises(Crash):
                self.downloads.cleanup_expired()
        self.assertFalse(path.parent.exists())
        self.assertEqual(self.batch(file_id)['state'], 'CLEANING')
        self.assertEqual(self.downloads.cleanup_expired()['cleaned_batches'], 1)
        self.assertEqual(self.batch(file_id)['state'], 'CLEANED')

    def test_download_recovery_and_cleanup_do_not_touch_other_application(self):
        other = DailyService(self.store, self.catalog, app_id='other-app', tenant_key='tenant')
        result, unused = self.accept(service=other)
        other_downloads = DailyFileDownloads(other, self.source)
        self.assertFalse(self.downloads.poll_once())
        self.assertTrue(other_downloads.poll_once())
        file_id = result['file_id']
        path = self.disk_path(file_id)
        with self.store.transaction() as c:
            c.execute("UPDATE daily_batches SET state='EXPIRED' WHERE id=?", (self.batch(file_id)['id'],))
            c.execute("UPDATE daily_files SET state='DOWNLOADING' WHERE id=?", (file_id,))
        self.assertEqual(self.downloads.recover()['interrupted'], 0)
        self.downloads.cleanup_expired()
        self.assertEqual(self.file(file_id)['state'], 'DOWNLOADING')
        self.assertTrue(path.exists())


if __name__ == '__main__':
    unittest.main()
