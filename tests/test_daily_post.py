"""Synthetic ordinary post intake, ordered resources and explicit batches."""
import copy
from contextlib import contextmanager, closing, redirect_stdout
import io
import json
import sqlite3
import time
import unittest
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.feishu_threads import normalize_daily
from bridge.daily_files import DailyFileDownloads
from bridge.daily_store import DailyStore, DailyMaintenanceStore, migrate
import test_daily_service as fixtures
from test_m1 import event


def post(text='Read both synthetic files.', files=None, **fields):
    rows = [[{'tag': 'text', 'text': text, 'style': []}]] if text else []
    return {'title': '', 'content': rows, 'content_v2': copy.deepcopy(rows),
            'files': files if files is not None else [
                {'file_key': 'file_first', 'file_name': 'first.anything', 'is_folder': False},
                {'file_key': 'file_second', 'file_name': 'second.txt', 'is_folder': False}], **fields}


class DailyPostTests(unittest.TestCase):
    def setUp(self):
        self.f = fixtures.DailyServiceTests()
        self.f.setUp()
        self.addCleanup(self.f.tmp.cleanup)
        self.store, self.service = self.f.store, self.f.service
        self.sequence = 0

    def incoming(self, doc=None, *, mid=None, user='alice', **fields):
        self.sequence += 1
        payload = event('', user, mid or 'om_post_' + str(self.sequence))
        payload['event']['message'].update(message_type='post',
            content=json.dumps(doc if doc is not None else post()), **fields)
        return normalize_daily(payload, 'app', 'tenant')

    def rows(self, sql, args=()):
        with closing(self.store.connect()) as c:
            return [dict(x) for x in c.execute(sql, args)]

    def downloads(self, contents=None, *, fail=None):
        contents = contents or {'file_first': b'FIRST', 'file_second': b'SECOND'}
        calls = []

        class Source:
            @contextmanager
            def open(self, mid, key, *, resource_type='file'):
                calls.append((mid, key, resource_type))
                if key == fail:
                    raise BridgeError('FILE_DOWNLOAD_FAILED')
                data = contents[key]
                with io.BytesIO(data) as stream:
                    yield stream, len(data)

        return DailyFileDownloads(self.service, Source()), calls

    def start_saved(self, sid):
        self.f.deliver()
        self.assertEqual(self.service.accept_card(self.f.callback(sid))['toast']['type'], 'success')
        self.f.deliver()

    def test_observed_top_level_files_and_equal_v2_are_not_rejected(self):
        msg = self.incoming()
        self.assertIsNone(msg.input_error)
        self.assertEqual(msg.kind, 'post')
        self.assertEqual(msg.text, 'Read both synthetic files.')
        self.assertEqual([f.reference.file_key for f in msg.file_references], ['file_first', 'file_second'])

    def test_same_message_two_files_question_and_dedup_are_kept(self):
        first = self.service.handle(self.incoming(mid='om_same'))
        self.assertTrue(first['ok'], first)
        rows = self.rows('SELECT * FROM daily_files ORDER BY rowid')
        self.assertEqual([r['resource_key'] for r in rows], ['file_first', 'file_second'])
        self.assertEqual([r['source_message_id'] for r in rows], ['om_same', 'om_same'])
        self.assertEqual([r['source_index'] for r in rows], [0, 1])
        self.assertEqual(len({r['batch_id'] for r in rows}), 1)
        self.assertEqual(self.rows('SELECT question FROM daily_batches')[0]['question'], 'Read both synthetic files.')
        duplicate = self.service.handle(self.incoming(post('mutated text'), mid='om_same'))
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(self.rows('SELECT * FROM daily_files ORDER BY rowid'), rows)
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])

    def test_post_newlines_normalize_but_attachment_bytes_are_unchanged(self):
        self.service.handle(self.incoming(post('甲\r\n乙\r丙')))
        self.assertEqual(self.rows('SELECT question FROM daily_batches')[0]['question'],'甲\n乙\n丙')
        contents={'file_first':b'A\r\nB\x00C','file_second':b'D\rE'}
        downloads,_=self.downloads(contents)
        while downloads.poll_once():pass
        from bridge.daily_files import spool_root
        ref=json.loads(self.rows('SELECT spool_ref FROM daily_batches')[0]['spool_ref'])
        for row in self.rows('SELECT * FROM daily_files'):
            self.assertEqual((spool_root(self.store)/ref['storage_id']/(row['local_ref']+'.bin')).read_bytes(),contents[row['resource_key']])

    def test_invalid_post_control_does_not_partially_add_its_files(self):
        self.f.message('keep')
        result=self.service.handle(self.incoming(post('invalid\x01body')))
        self.assertEqual(result['code'],'FEISHU_POST_INVALID')
        self.assertEqual(self.rows('SELECT question FROM daily_batches')[0]['question'],'keep')
        self.assertEqual(self.rows('SELECT * FROM daily_files'),[])

    def test_unknown_node_rejects_whole_message_without_partial_files(self):
        doc = post()
        doc['content'][0].append({'tag': 'unknown', 'secret': 'do not drop me'})
        doc['content_v2'] = copy.deepcopy(doc['content'])
        result = self.service.handle(self.incoming(doc))
        self.assertFalse(result['ok'])
        self.assertEqual(self.rows('SELECT * FROM daily_files'), [])
        self.assertEqual(self.rows('SELECT * FROM daily_batches'), [])

    def test_real_source_downloads_finish_before_explicit_submission(self):
        saved = self.service.handle(self.incoming(mid='om_both'))
        sid = saved['session_id']
        downloads, calls = self.downloads()
        self.start_saved(sid)
        batch = self.rows('SELECT * FROM daily_batches')[0]
        self.assertEqual(self.service.accept_card(self.f.callback(sid, 'submit', batch_id=batch['id']))['toast']['type'], 'error')
        self.assertTrue(downloads.poll_once())
        self.f.deliver()
        self.assertEqual(self.service.accept_card(self.f.callback(sid, 'submit', batch_id=batch['id']))['toast']['type'], 'error')
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])
        self.assertTrue(downloads.poll_once())
        self.assertFalse(downloads.poll_once())
        self.assertEqual(calls, [('om_both', 'file_first', 'file'), ('om_both', 'file_second', 'file')])
        self.f.deliver()
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])
        callback = self.f.callback(sid, 'submit', batch_id=batch['id'])
        self.assertEqual(self.service.accept_card(callback)['toast']['type'], 'success')
        snapshot = json.loads(self.rows('SELECT snapshot FROM tasks')[0]['snapshot'])
        self.assertEqual(snapshot['question'], 'Read both synthetic files.')
        self.assertEqual([f['name'] for f in snapshot['files']], ['first.anything', 'second.txt'])
        self.assertEqual([f['size'] for f in snapshot['files']], [5, 6])
        self.assertEqual(self.service.accept_card(callback)['toast']['type'], 'error')
        self.assertEqual(len(self.rows('SELECT * FROM tasks')), 1)

    def test_download_failure_retains_other_file_and_question(self):
        saved = self.service.handle(self.incoming())
        downloads, _ = self.downloads(fail='file_second')
        self.assertTrue(downloads.poll_once()); self.assertTrue(downloads.poll_once())
        self.assertEqual([f['state'] for f in self.rows('SELECT * FROM daily_files ORDER BY rowid')], ['READY', 'FAILED'])
        self.start_saved(saved['session_id'])
        batch = self.rows('SELECT * FROM daily_batches')[0]
        rejected = self.service.accept_card(self.f.callback(saved['session_id'], 'submit', batch_id=batch['id']))
        self.assertIn('FILES_NOT_READY', rejected['toast']['content'])
        self.assertEqual(batch['question'], 'Read both synthetic files.')
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])

    def test_same_named_files_preserve_array_order_even_at_identical_time(self):
        files = [{'file_key':'file_'+str(i), 'file_name':'same.data', 'file_size':1} for i in range(5)]
        with patch('bridge.daily_service.time.time', return_value=12345):
            saved = self.service.handle(self.incoming(post(files=files)))
        self.assertTrue(saved['ok'])
        rows = self.rows('SELECT source_index,resource_key,name FROM daily_files ORDER BY rowid')
        self.assertEqual([x['resource_key'] for x in rows], ['file_'+str(i) for i in range(5)])
        self.assertEqual([x['source_index'] for x in rows], list(range(5)))

    def test_sixth_resource_reports_only_it_and_keeps_five(self):
        files = [{'file_key':'file_'+str(i),'file_name':str(i)+'.arbitrary','file_size':30_000_000} for i in range(6)]
        saved = self.service.handle(self.incoming(post(files=files)))
        self.assertEqual(saved['code'], 'POST_PARTIALLY_RECEIVED')
        self.assertEqual(len(saved['file_ids']), 5)
        self.assertEqual([(x['source_index'],x['code']) for x in saved['rejections']], [(5,'FILE_COUNT_REJECTED')])
        self.assertEqual(self.rows('SELECT question,requires_confirmation FROM daily_batches')[0],
                         {'question':'Read both synthetic files.','requires_confirmation':1})
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])

    def test_oversized_resource_does_not_discard_good_resource(self):
        doc = post()
        doc['files'][0]['file_size'] = 30_000_001
        saved = self.service.handle(self.incoming(doc))
        self.assertEqual(len(saved['file_ids']), 1)
        self.assertEqual(saved['rejections'][0]['code'], 'FILE_SIZE_REJECTED')
        self.assertEqual(self.rows('SELECT source_index,resource_key FROM daily_files'), [{'source_index':1,'resource_key':'file_second'}])

    def test_all_rejected_or_removed_cannot_auto_send_text(self):
        saved = self.service.handle(self.incoming(post(files=[{'file_key':'file_huge','file_name':'huge','file_size':30_000_001}])))
        sid = saved['session_id']; self.start_saved(sid)
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])
        topic = self.rows('SELECT * FROM daily_sessions')[0]
        self.f.message('more explanation', thread_id=topic['thread_id'])
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])
        self.f.deliver()
        batch = self.rows('SELECT * FROM daily_batches')[0]
        self.assertEqual(self.service.accept_card(self.f.callback(sid,'submit',batch_id=batch['id']))['toast']['type'], 'success')
        self.assertEqual(json.loads(self.rows('SELECT snapshot FROM tasks')[0]['snapshot'])['files'], [])

    def test_topic_followup_is_one_explicit_batch_not_immediate_question(self):
        topic = self.f.start()
        saved = self.service.handle(self.incoming(thread_id=topic['thread_id'], root_id=topic['root_id']))
        self.assertEqual(saved['session_id'], topic['id'])
        self.assertEqual(len(self.rows('SELECT * FROM tasks')), 1)
        self.assertEqual(len(self.rows('SELECT * FROM daily_files')), 2)

    def test_ownership_and_duplicate_message_are_not_substituted(self):
        a = self.service.handle(self.incoming(mid='om_alice'))
        b = self.service.handle(self.incoming(mid='om_bob', user='bob'))
        self.assertNotEqual(a['session_id'], b['session_id'])
        with self.assertRaisesRegex(BridgeError,'MESSAGE_SCOPE_MISMATCH'):
            self.service.handle(self.incoming(mid='om_alice',user='bob'))
        self.assertEqual(len(self.rows('SELECT * FROM daily_files')), 4)
        rejected = self.service.handle(self.incoming(user='bob', parent_id='om_alice'))
        self.assertEqual(rejected['code'], 'TOPIC_ACCESS_DENIED')
        self.assertEqual(len(self.rows('SELECT * FROM daily_files')), 4)

    def test_file_only_then_text_waits_for_explicit_confirmation(self):
        saved = self.service.handle(self.incoming(post(text='')))
        self.assertTrue(saved['ok'])
        self.start_saved(saved['session_id'])
        topic = self.rows('SELECT * FROM daily_sessions')[0]
        self.f.message('Read the saved files.',thread_id=topic['thread_id'])
        self.assertEqual(self.rows('SELECT * FROM tasks'), [])
        self.assertEqual(self.rows('SELECT question FROM daily_batches')[0]['question'], 'Read the saved files.')

    def test_inline_images_and_top_files_count_once_across_equal_v2(self):
        doc = post(files=[{'file_key':'file_doc','file_name':'report.unknown'}])
        doc['content'].append([{'tag':'img','image_key':'img_demo','width':10,'height':10}])
        doc['content_v2'] = copy.deepcopy(doc['content'])
        saved = self.service.handle(self.incoming(doc))
        self.assertTrue(saved['ok'])
        self.assertEqual([(x['resource_type'],x['resource_key']) for x in self.rows('SELECT * FROM daily_files ORDER BY rowid')],
                         [('image','img_demo'),('file','file_doc')])

    def test_alternate_or_cross_representation_ambiguity_fails_closed(self):
        for scenario in ('text','resource','overlap'):
            with self.subTest(scenario=scenario):
                doc = post()
                if scenario == 'text':doc['content_v2'][0][0]['text'] = 'different question'
                elif scenario == 'resource':doc['content_v2'].append([{'tag':'img','image_key':'img_hidden'}])
                else:
                    doc['content'].append([{'tag':'file','file_key':'file_first','file_name':'first.anything'}])
                    doc['content_v2'] = copy.deepcopy(doc['content'])
                self.assertFalse(self.service.handle(self.incoming(doc))['ok'])
        self.assertEqual(self.rows('SELECT * FROM daily_files'), [])

    def test_invalid_metadata_duplicate_keys_and_formatted_commands(self):
        for size in (True, '1'):
            doc=post();doc['files'][0]['file_size']=size
            self.assertIsNotNone(self.incoming(doc).input_error)
        for field,value in [('file_key','https://unexpected/'),('is_folder','false'),('file_name','')]:
            doc=post();doc['files'][0][field]=value
            self.assertIsNotNone(self.incoming(doc).input_error)
        payload=event('', 'alice','om_duplicate_json')
        payload['event']['message'].update(message_type='post',content='{"content":[],"content":[],"files":[]}')
        self.assertEqual(normalize_daily(payload,'app','tenant').input_error,'FEISHU_POST_INVALID')
        self.assertEqual(self.service.handle(self.incoming(post('/new')))['code'],'DAILY_POST_COMMAND_UNSUPPORTED')
        self.assertEqual(self.rows('SELECT * FROM daily_sessions'), [])

    def test_old_failed_message_is_never_replayed_after_parser_fix(self):
        msg=self.incoming(mid='om_old')
        with self.store.transaction() as c:
            c.execute('INSERT INTO inbound VALUES(?,?,?,?)',('app','om_old',msg.scope.key(),json.dumps({'ok':False,'code':'FEISHU_POST_UNSUPPORTED'})))
        result=self.service.handle(msg)
        self.assertTrue(result['duplicate'])
        self.assertEqual(result['code'],'FEISHU_POST_UNSUPPORTED')
        self.assertEqual(self.rows('SELECT * FROM daily_files'), [])

    def legacy_schema(self):
        self.f.message(message_type='file',content=json.dumps({'file_key':'file_legacy','file_name':'legacy.data'}))
        downloads,_=self.downloads({'file_legacy':b'keep-me'})
        self.assertTrue(downloads.poll_once())
        self.f.deliver()
        columns='id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,declared_size,size,state,local_ref,error_code,created'
        with closing(sqlite3.connect(self.store.path)) as c:
            c.execute('ALTER TABLE daily_files RENAME TO files_new')
            c.execute('CREATE TABLE daily_files (id TEXT PRIMARY KEY,batch_id TEXT NOT NULL REFERENCES daily_batches(id),app_id TEXT NOT NULL,source_message_id TEXT NOT NULL,resource_key TEXT NOT NULL,resource_type TEXT NOT NULL,name TEXT NOT NULL,mime TEXT NOT NULL,declared_size INTEGER,size INTEGER,state TEXT NOT NULL,local_ref TEXT,error_code TEXT,created REAL NOT NULL,UNIQUE(app_id,source_message_id))')
            c.execute(f'INSERT INTO daily_files({columns}) SELECT {columns} FROM files_new')
            c.execute('DROP TABLE files_new')
            c.execute('ALTER TABLE daily_batches DROP COLUMN requires_confirmation')
            c.execute('ALTER TABLE daily_batches DROP COLUMN intake_errors')
            c.execute("UPDATE meta SET value='1' WHERE key='daily_schema'")
            c.commit()
        return self.rows('SELECT * FROM daily_files'), self.rows('SELECT * FROM daily_batches')

    def test_v1_migration_backups_preserves_file_and_spool_and_is_idempotent(self):
        old_files,old_batches=self.legacy_schema()
        with self.assertRaisesRegex(BridgeError,'DAILY_MIGRATION_REQUIRED'):
            DailyStore(self.store.path)
        backup=migrate(self.store.path)
        self.assertTrue(backup.is_file())
        with closing(sqlite3.connect(backup)) as c:
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()[0],'1')
            self.assertNotIn('source_index',[x[1] for x in c.execute('PRAGMA table_info(daily_files)')])
        current=self.rows('SELECT * FROM daily_files')
        self.assertEqual([{k:v for k,v in x.items() if k!='source_index'} for x in current],old_files)
        self.assertEqual(current[0]['source_index'],0)
        new_batch=self.rows('SELECT * FROM daily_batches')[0]
        self.assertEqual({k:new_batch[k] for k in old_batches[0]},old_batches[0])
        self.assertEqual(new_batch['requires_confirmation'],1)
        self.assertIsNone(migrate(self.store.path))
        self.assertTrue(self.service.handle(self.incoming())['ok'])

    def test_v1_migration_failure_rolls_back_original_tables(self):
        old_files,old_batches=self.legacy_schema()
        connect=sqlite3.connect

        class FailAtMarker(sqlite3.Connection):
            def execute(self, sql, *args):
                if sql == "UPDATE meta SET value='2' WHERE key='daily_schema'":
                    raise sqlite3.OperationalError('synthetic migration failure')
                return super().execute(sql,*args)

        def factory(path,*args,**kw):
            if str(path)==self.store.path:kw['factory']=FailAtMarker
            return connect(path,*args,**kw)

        with patch('bridge.daily_store.sqlite3.connect',side_effect=factory):
            with self.assertRaisesRegex(sqlite3.OperationalError,'synthetic migration failure'):
                migrate(self.store.path)
        self.assertEqual(self.rows('SELECT * FROM daily_files'),old_files)
        self.assertEqual(self.rows('SELECT * FROM daily_batches'),old_batches)
        self.assertEqual(self.rows("SELECT value FROM meta WHERE key='daily_schema'")[0]['value'],'1')

    def legacy_cli(self):
        from pathlib import Path
        self.legacy_schema()
        root=Path(self.f.tmp.name)
        directory=root/'.local';directory.mkdir()
        path=directory/'state.sqlite3'
        Path(self.store.path).replace(path)
        self.store.path=str(path)
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",(json.dumps({
                'mode':'daily','state':'RUNNING','heartbeat':time.time(),'connected':True,'run_id':'old-running'}),))
        return root

    def test_standard_legacy_status_stop_migrate_and_new_run_gate(self):
        from bridge import daily_entry
        root=self.legacy_cli()
        maintenance=DailyMaintenanceStore(self.store.path)
        self.assertFalse(hasattr(maintenance,'queue'));self.assertFalse(hasattr(maintenance,'claim'))
        with patch.object(daily_entry,'__file__',str(root/'bridge/daily_entry.py')), \
             patch.object(daily_entry,'load_daily_config'), patch.object(daily_entry,'read_secret',return_value='synthetic'), \
             patch.object(daily_entry,'run_daily') as run, redirect_stdout(io.StringIO()) as output:
            self.assertEqual(daily_entry.main(['status']),0)
            self.assertIn('RUNNING',output.getvalue())
            self.assertEqual(daily_entry.main(['run','--non-interactive']),2)
            run.assert_not_called()
            # The old runtime receives this exact standard stop flag; it owns
            # the close/lock release covered by existing runtime lifecycle tests.
            self.assertEqual(daily_entry.main(['stop','--wait','0']),2)
            stop=json.loads(self.rows("SELECT value FROM runtime_health WHERE key='daily_stop'")[0]['value'])
            self.assertEqual(stop,{'requested':True,'run_id':'old-running'})
            with self.store.transaction() as c:
                c.execute("UPDATE runtime_health SET value=? WHERE key='daily_gateway'",(json.dumps({
                    'mode':'daily','state':'CLOSED','heartbeat':time.time(),'run_id':'old-running'}),))
            self.assertEqual(daily_entry.main(['migrate']),0)
            self.assertEqual(daily_entry.main(['run','--non-interactive']),0)
            run.assert_called_once_with(root.resolve(),'synthetic')

    def test_legacy_maintenance_stop_keeps_busy_download_block(self):
        from bridge import daily_entry
        root=self.legacy_cli()
        with self.store.transaction() as c:
            c.execute("UPDATE daily_files SET state='DOWNLOADING'")
        with patch.object(daily_entry,'__file__',str(root/'bridge/daily_entry.py')),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(daily_entry.main(['stop','--wait','0']),2)
            self.assertIn('DAILY_SERVICE_BUSY',output.getvalue())
        self.assertEqual(self.rows("SELECT value FROM runtime_health WHERE key='daily_stop'"),[])


if __name__ == '__main__':
    unittest.main()
