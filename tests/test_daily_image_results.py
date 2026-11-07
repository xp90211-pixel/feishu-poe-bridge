"""Synthetic image completion/delivery; never a Poe generation or network call."""
from contextlib import closing
from http.client import IncompleteRead
import io
import json
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from urllib.error import HTTPError

import test_daily_service as fixtures
from test_daily_video_results import video_record
from bridge.daily_catalog import DailyCatalog
from bridge.daily_execution import DailyExecution
from bridge.daily_image_results import DailyImageResults, migrate_image_results, wants_original
from bridge.daily_model_support import IMAGE_MODEL, CAPABILITY, require_ready
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore, migrate, encoded
from bridge.domain import BridgeError
from bridge.store import Store


def image_source(index=1):
    return 'https://pfst.cf2.poecdn.net/base/image/' + format(index, '064x') + '?w=1024&h=1024&pmaid=123456'


def image_item(index=1):
    return {'source_url': image_source(index), 'width': 1024, 'height': 1024}


class Response(io.BytesIO):
    def __init__(self, source, data=b'opaque original image bytes', mime='image/png', status=200, declared=None):
        super().__init__(data)
        self.source, self.status = source, status
        self.headers = {'Content-Type': mime, 'Content-Length': str(len(data) if declared is None else declared)}
        self.read_sizes = []

    def geturl(self):
        return self.source

    def read(self, size):
        self.read_sizes.append(size)
        return super().read(size)


class DailyImageResultsTests(unittest.TestCase):
    image_model_id = IMAGE_MODEL

    def setUp(self):
        self.f = fixtures.DailyServiceTests(); self.f.setUp(); self.addCleanup(self.f.doCleanups)
        self.root = Path(self.f.tmp.name)
        self.f.path = self.root / '.local/state.sqlite3'
        Store(self.f.path); migrate(self.f.path)
        self.f.store = DailyStore(self.f.path)
        self.f.service = DailyService(self.f.store, self.f.catalog, app_id='app', tenant_key='tenant')
        self.backup = migrate_image_results(self.root)
        self.job, self.topic, self.permit = video_record(self.f)
        self.model = next(x for x in json.loads(Path('config/models.example.json').read_text()) if x['id'] == self.image_model_id)
        self.model['enabled'] = True
        with self.f.store.transaction() as c:
            snapshot = json.loads(self.f.store.task(self.job['id'])['snapshot'])
            snapshot.update(model=self.model, parameters=DailyCatalog([self.model]).defaults(self.image_model_id), image_delivery='link')
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (encoded(snapshot), self.job['id']))
            c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?', (encoded(self.model), encoded(snapshot['parameters']), self.topic['id']))
        self.now = 1000
        self.reads, self.uploads = [], []
        self.results = DailyImageResults(self.f.store, clock=lambda: self.now, opener=self.open)
        self.transport = SimpleNamespace(upload_image=self.upload)

    def open(self, url, method):
        with self.f.store.transaction(timeout_ms=0): pass
        self.reads.append((url, method))
        return Response(url)

    def upload(self, source, name):
        with self.f.store.transaction(timeout_ms=0): pass
        data = source.read()
        self.uploads.append((name, data))
        return 'file_image_' + str(len(self.uploads))

    def complete(self, count=1):
        # The stored lease uses the real fixture clock, not the download clock.
        self.results.execution.clock = __import__('time').time
        mids = self.results.complete(self.job['id'], self.job['lease'], 'doc-1', 17, self.permit,
                                     'message-101', 'message-102', [image_item(i+1) for i in range(count)])
        DailyExecution(self.f.store).cleaned(self.job['id'], tab_id=17, document_id='doc-1')
        self.f.deliver()
        return mids

    def row(self, sql, args=()): return self.f.row(sql, args)

    def original(self, mid=None, **changes):
        receipt = self.row("SELECT platform_message_id FROM daily_outbox WHERE id=?", (mid or self.mids[0],))
        fields = dict(thread_id=self.topic['thread_id'], root_id=self.topic['root_id'], parent_id=receipt['platform_message_id'])
        fields.update(changes)
        return self.f.message('发送原图', **fields)

    def referenced_original(self, source=None, **changes):
        fields = dict(thread_id=self.topic['thread_id'], root_id=self.topic['root_id'], parent_id=self.topic['root_id'])
        fields.update(changes)
        return self.f.message('发送原图 ' + (image_source() if source is None else source), **fields)

    def drain_files(self, count):
        for _ in range(count*2): self.results.poll_once(self.transport)
        self.f.deliver(); self.results.cleanup()

    def test_additive_backup_and_idempotent_migration(self):
        with closing(sqlite3.connect(self.backup)) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='daily_image_results'").fetchone())
        self.assertIsNone(migrate_image_results(self.root))
        self.assertEqual(self.row("SELECT value FROM meta WHERE key='daily_schema'")['value'], '2')

    def test_upgrade_existing_image_schema_adds_batch_choice_without_changing_results(self):
        self.mids=self.complete();self.results.poll_once(self.transport);self.f.deliver()
        original=self.row('SELECT * FROM daily_image_results')
        with self.f.store.transaction() as c:
            c.execute('ALTER TABLE daily_batches DROP COLUMN image_delivery')
            c.execute("DELETE FROM meta WHERE key='daily_image_delivery_schema'")
        backup=migrate_image_results(self.root)
        self.assertTrue(backup.is_file())
        self.assertEqual(self.row('SELECT * FROM daily_image_results'),original)
        self.assertIsNone(self.row('SELECT image_delivery FROM daily_batches')['image_delivery'])
        self.assertIsNone(migrate_image_results(self.root))

    def test_links_then_bound_originals_deliver_all_without_new_generation(self):
        self.mids = self.complete(2)
        for _ in range(2): self.results.poll_once(self.transport)
        self.f.deliver()
        link = json.loads(self.row('SELECT content FROM outbox WHERE id=?',(self.mids[0],))['content'])['text']
        self.assertTrue(link.startswith(f'[Poe / {self.image_model_id}] 第1张原图\n'))
        self.assertTrue(self.original()['ok'])
        self.assertTrue(self.original()['ok'])
        self.drain_files(2)
        self.assertEqual(len(self.uploads), 2)
        self.assertEqual([x[1] for x in self.uploads], [b'opaque original image bytes']*2)
        self.assertTrue(all(x[0].endswith('.png') for x in self.uploads))
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_outbox WHERE purpose='image_file'")['n'], 2)
        self.assertEqual(self.row('SELECT count(*) n FROM daily_image_results WHERE local_ref IS NOT NULL')['n'], 0)
        self.assertEqual(self.original()['code'], 'DAILY_IMAGE_ORIGINAL_REQUESTED')
        self.results.poll_once(self.transport)
        self.assertEqual(len(self.uploads), 2)

    def test_first_link_reply_interleaves_with_second_link_unavailable(self):
        self.mids = self.complete(2)
        self.results.poll_once(self.transport); self.f.deliver()
        self.assertTrue(self.original()['ok'])
        def response(url, method):
            if url == image_source(2) and method == 'HEAD':
                raise HTTPError(url, 405, 'HEAD unavailable', {}, None)
            return self.open(url, method)
        self.results.opener = response
        self.results.poll_once(self.transport)
        self.drain_files(2)
        self.assertEqual(len(self.uploads), 2)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 2)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries i JOIN outbox o ON o.id=i.outbox_id WHERE o.state!='SENT'")['n'], 0)
        from bridge.daily_image_results import status_text
        with closing(self.f.store.connect()) as c:
            self.assertEqual(status_text(c, self.job['id']), '本次生成2张图片；链接已回传1条，原文件已回传2份。')

    def test_head_405_without_original_request_falls_back_once(self):
        self.mids = self.complete()
        def response(url, method):
            if method == 'HEAD': raise HTTPError(url, 405, 'unavailable', {}, None)
            return self.open(url, method)
        self.results.opener = response
        self.results.poll_once(self.transport); self.drain_files(1)
        self.assertEqual(self.row('SELECT kind FROM daily_image_deliveries')['kind'], 'file')
        self.assertEqual(len(self.uploads), 1)
        self.assertTrue(self.original()['ok']); self.results.poll_once(self.transport)
        self.assertEqual(len(self.uploads), 1)

    def test_head_access_denial_is_known_unsent_and_does_not_retry(self):
        self.mids = self.complete()
        reads = []
        def denied(url, method):
            reads.append((url, method))
            raise HTTPError(url, 403, 'Forbidden', {}, None)
        self.results.opener = denied
        self.results.poll_once(self.transport)
        self.results.recover(); self.results.poll_once(self.transport)
        self.assertEqual(reads, [(image_source(), 'HEAD')])
        self.assertEqual(self.row('SELECT state,error_code FROM outbox WHERE id=?', (self.mids[0],)),
                         {'state':'FAILED','error_code':'DAILY_IMAGE_SOURCE_ACCESS_DENIED'})
        self.assertIsNone(self.row('SELECT platform_message_id FROM daily_outbox WHERE id=?', (self.mids[0],))['platform_message_id'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'], 'REVIEW')
        self.assertFalse(self.uploads)
        from bridge.daily_image_results import status_text
        with closing(self.f.store.connect()) as c:
            self.assertIn('1项原资源读取失败，尚未向飞书发送', status_text(c, self.job['id']))
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)

    def test_get_access_denial_does_not_become_upload_unknown(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver(); self.original()
        self.results.opener = lambda url, method: (_ for _ in ()).throw(HTTPError(url, 401, 'Unauthorized', {}, None))
        self.results.poll_once(self.transport)
        self.results.recover(); self.results.poll_once(self.transport)
        row = self.row("SELECT o.state,i.state delivery_state FROM outbox o JOIN daily_image_deliveries i ON i.outbox_id=o.id WHERE i.kind='file'")
        self.assertEqual(row, {'state':'FAILED','delivery_state':'FAILED'})
        self.assertFalse(self.uploads)

    def test_legacy_read_failure_status_does_not_rewrite_unknown_record(self):
        self.mids = self.complete()
        self.results.opener = lambda url, method: (_ for _ in ()).throw(HTTPError(url, 403, 'Forbidden', {}, None))
        self.results.poll_once(self.transport)
        with self.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?", (self.mids[0],))
        before = self.row('SELECT * FROM outbox WHERE id=?', (self.mids[0],))
        from bridge.daily_image_results import status_text
        with closing(self.f.store.connect()) as c:
            text = status_text(c, self.job['id'])
        self.assertIn('1项原资源读取失败，尚未向飞书发送', text)
        self.assertNotIn('回执未知', text)
        self.assertEqual(self.row('SELECT * FROM outbox WHERE id=?', (self.mids[0],)), before)

    def test_temporary_head_failure_waits_beyond_1800_without_file_fallback(self):
        self.mids = self.complete()
        self.results.opener = lambda url, method: (_ for _ in ()).throw(TimeoutError())
        for _ in range(80):
            self.results.poll_once(self.transport); self.now += 60
        self.assertEqual(self.row('SELECT kind,state FROM daily_image_deliveries'), {'kind':'link','state':'WAIT_CHECK'})
        self.assertEqual(len(self.uploads), 0)
        self.results.opener = self.open; self.results.poll_once(self.transport); self.f.deliver()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?', (self.mids[0],))['state'], 'SENT')

    def test_partial_read_restarts_only_public_get_then_preserves_original_bytes(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver(); self.original()
        self.results.opener = lambda url, method: Response(url, b'short', declared=40)
        self.results.poll_once(self.transport)
        self.assertEqual(self.row("SELECT state FROM daily_image_deliveries WHERE kind='file'")['state'], 'WAIT_READ')
        self.now += 4000
        self.results.opener = self.open; self.drain_files(1)
        self.assertEqual(self.uploads[0][1], b'opaque original image bytes')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)

    def test_chunked_incomplete_read_is_not_an_upload_or_generation_retry(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver(); self.original()
        class Broken(Response):
            def read(self, size): raise IncompleteRead(b'partial')
        self.results.opener = lambda url, method: Broken(url)
        self.results.poll_once(self.transport)
        self.assertEqual(self.row("SELECT state FROM daily_image_deliveries WHERE kind='file'")['state'], 'WAIT_READ')
        self.assertFalse(self.uploads)

    def test_unknown_link_receipt_blocks_original_request_and_other_topic_work_is_eligible(self):
        self.mids = self.complete(); self.results.poll_once(self.transport)
        item = self.f.store.claim_delivery()
        self.assertEqual(item['purpose'], 'image_link')
        self.f.store.delivery_failed(item, 'SYNTHETIC_UNKNOWN')
        self.assertEqual(self.original()['code'], 'DAILY_IMAGE_REPLY_REQUIRED')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'], 'REVIEW')
        self.assertFalse(self.uploads)
        other = self.f.start('bob')
        claimed = self.f.store.claim()
        self.assertEqual(claimed['snapshot']['session_id'], other['id'])

    def test_original_request_must_reply_to_exact_result_and_owner(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        for changes in ({'parent_id':self.topic['root_id']}, {'user':'bob'}, {'thread_id':'foreign'}):
            self.assertFalse(self.original(**changes)['ok'])
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)

    def test_explicit_received_link_resolves_root_reply_and_repeated_files_without_generation(self):
        self.mids = self.complete(2)
        for _ in range(2): self.results.poll_once(self.transport)
        self.f.deliver()
        reference = self.row('SELECT platform_message_id FROM daily_outbox WHERE id=?', (self.mids[1],))
        request = self.referenced_original(image_source(2), mid='om_explicit_original')
        self.assertEqual(request['code'], 'DAILY_IMAGE_ORIGINAL_REQUESTED')
        self.assertEqual(request['reference_message_id'], reference['platform_message_id'])
        self.assertEqual(request['reference_kind'], 'image_url')
        self.assertEqual(request['task_id'], self.job['id'])
        self.assertFalse(request['generation_requested'])
        duplicate = self.referenced_original(image_source(2), mid='om_explicit_original')
        self.assertTrue(duplicate['duplicate'])
        self.assertTrue(self.referenced_original(image_source(2))['ok'])
        self.drain_files(2)
        self.assertTrue(self.referenced_original(image_source(2))['ok'])
        self.results.poll_once(self.transport)
        self.assertEqual(len(self.uploads), 2)
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 2)

    def test_root_only_rejection_explains_explicit_link_without_creating_files(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        self.assertEqual(self.original(parent_id=self.topic['root_id'])['code'], 'DAILY_IMAGE_REPLY_REQUIRED')
        notice = json.loads(self.row("SELECT content FROM outbox ORDER BY rowid DESC LIMIT 1")['content'])['text']
        self.assertIn('完整原图链接', notice)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)

    def test_explicit_reference_rejects_invalid_urls_and_extra_text_before_generation(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        for source in ('https://example.com/image.png', image_source()+'#fragment', image_source()+'&other=1',
                       image_source()+'\n'+image_source(2), image_source()+' extra', image_source().replace('https:', 'http:'),
                       image_source().replace('w=1024&h=1024', 'h=1024&w=1024'), 'not-a-link',
                       image_source().replace('pfst.cf2.poecdn.net', 'pfst.cf2.poecdn.net@evil.invalid')):
            with self.subTest(source=source):
                self.assertEqual(self.referenced_original(source)['code'], 'DAILY_IMAGE_REFERENCE_INVALID')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)
        self.assertFalse(self.uploads)

    def test_explicit_reference_requires_same_scope_topic_and_known_sent_asset(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        self.assertEqual(self.referenced_original(image_source(99))['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        for fields in ({'user':'bob'}, {'chat_id':'oc_foreign'}, {'thread_id':'omt_foreign'},
                       {'root_id':'om_foreign'}, {'thread_id':None}):
            with self.subTest(fields=fields): self.assertFalse(self.referenced_original(**fields)['ok'])
        other = self.f.start(text='another topic')
        self.assertEqual(self.referenced_original(thread_id=other['thread_id'], root_id=other['root_id'],
                         parent_id=other['root_id'])['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)

    def test_explicit_reference_does_not_accept_pending_unknown_or_missing_receipt(self):
        self.mids = self.complete(); self.results.poll_once(self.transport)
        self.assertEqual(self.referenced_original()['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        with self.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?", (self.mids[0],))
        self.assertEqual(self.referenced_original()['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        with self.f.store.transaction() as c:
            c.execute("UPDATE outbox SET state='SENT' WHERE id=?", (self.mids[0],))
        self.assertEqual(self.referenced_original()['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)

    def test_explicit_reference_cannot_override_a_different_precise_reply(self):
        self.mids = self.complete(2)
        for _ in range(2): self.results.poll_once(self.transport)
        self.f.deliver()
        second = self.row('SELECT platform_message_id FROM daily_outbox WHERE id=?', (self.mids[1],))
        self.assertEqual(self.referenced_original(parent_id=second['platform_message_id'])['code'],
                         'DAILY_IMAGE_REFERENCE_MISMATCH')
        self.assertTrue(self.referenced_original(image_source(2), parent_id=second['platform_message_id'])['ok'])

    def test_explicit_reference_rejects_shared_url_from_two_tasks(self):
        from bridge.daily_image_results import _new_delivery, image_link_text
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        second = self.f.message('second synthetic image', thread_id=self.topic['thread_id'],
                                root_id=self.topic['root_id'], parent_id=self.topic['root_id'])
        self.assertEqual(second['code'], 'QUEUED')
        with self.f.store.transaction() as c:
            c.execute("UPDATE tasks SET state='SUCCEEDED' WHERE id=?", (second['task_id'],))
            c.execute('INSERT INTO daily_image_results(task_id,position,source_url,width,height) VALUES(?,0,?,1024,1024)',
                      (second['task_id'], image_source()))
            mid = _new_delivery(c, self.topic, second['task_id'], 0, 'link', self.now)
            c.execute("UPDATE outbox SET state='PENDING',content=? WHERE id=?",
                      (encoded({'text':image_link_text(0, image_source(), self.model['id'])}), mid))
            c.execute("UPDATE daily_image_deliveries SET state='STAGED' WHERE outbox_id=?", (mid,))
        self.f.deliver()
        self.assertEqual(self.referenced_original()['code'], 'DAILY_IMAGE_REFERENCE_AMBIGUOUS')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 2)

    def test_explicit_reference_requires_the_url_in_the_sent_receipt_body(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        with self.f.store.transaction() as c:
            c.execute('UPDATE outbox SET content=? WHERE id=?', (encoded({'text':'not the original URL'}),self.mids[0]))
        self.assertEqual(self.referenced_original()['code'], 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)

    def test_explicit_post_link_requires_matching_label_and_href_and_no_attachments(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        fields = dict(message_type='post', thread_id=self.topic['thread_id'], root_id=self.topic['root_id'],
                      parent_id=self.topic['root_id'])
        def body(label, href, extra=None):
            row = [{'tag':'text','text':'发送原图 '}, {'tag':'a','text':label,'href':href}]
            if extra: row.append(extra)
            return encoded({'title':'','content':[row]})
        self.assertEqual(self.f.message('', content=body(image_source(),image_source(2)), **fields)['code'],
                         'FEISHU_POST_LINK_MISMATCH')
        self.assertEqual(self.f.message('', content=body(image_source(),image_source(),
                         {'tag':'file','file_key':'file_extra','file_name':'extra.txt'}), **fields)['code'],
                         'DAILY_IMAGE_COMMAND_ATTACHMENTS_REJECTED')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'], 0)
        self.assertEqual(self.f.message('', content=body(image_source(),image_source()), **fields)['code'],
                         'DAILY_IMAGE_ORIGINAL_REQUESTED')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'], 1)

    def test_explicit_reference_is_not_a_generation_instruction_or_general_post_link_parser(self):
        from bridge.daily_image_results import original_reply_reference
        from bridge.daily_post import parse_daily_post
        for text in ('生成一张绿色圆形，并发送原图 ' + image_source(), '不要发送原图 ' + image_source(),
                     '解释这条链接 ' + image_source()):
            self.assertIsNone(original_reply_reference(text))
        with self.assertRaisesRegex(BridgeError, 'FEISHU_POST_UNSUPPORTED'):
            parse_daily_post(encoded({'content':[[{'tag':'text','text':'解释这条链接 '},
                {'tag':'a','text':image_source(),'href':image_source()}]]}))

    def test_rich_text_original_request_does_not_queue_a_generation(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        receipt = self.row('SELECT platform_message_id FROM daily_outbox WHERE id=?', (self.mids[0],))
        result = self.f.message('', message_type='post', content=encoded({'zh_cn':{'title':'','content':[[{'tag':'text','text':'发送原图'}]]}}),
            thread_id=self.topic['thread_id'],root_id=self.topic['root_id'],parent_id=receipt['platform_message_id'])
        self.assertEqual(result['code'],'DAILY_IMAGE_ORIGINAL_REQUESTED')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_rich_original_command_with_attachment_is_not_silently_generated_or_discarded(self):
        from dataclasses import replace
        from test_m1 import event
        from bridge.feishu_threads import normalize_daily
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver()
        payload=event('发送原图','alice','om_post_original_with_file')
        payload['event']['message'].update(thread_id=self.topic['thread_id'],root_id=self.topic['root_id'],
            parent_id=self.row('SELECT platform_message_id FROM daily_outbox WHERE id=?',(self.mids[0],))['platform_message_id'])
        msg=replace(normalize_daily(payload,'app','tenant'),kind='post',file_references=(object(),))
        result=self.f.service.handle(msg)
        self.assertEqual(result['code'],'DAILY_IMAGE_COMMAND_ATTACHMENTS_REJECTED')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_unknown_upload_stays_paused_and_retains_file_across_restart(self):
        self.mids = self.complete(); self.results.poll_once(self.transport); self.f.deliver(); self.original()
        self.results.poll_once(self.transport)
        def lose(source, name):
            self.upload(source, name)
            raise TimeoutError()
        self.results.poll_once(SimpleNamespace(upload_image=lose))
        self.results.recover(); self.results.cleanup(); self.results.poll_once(self.transport)
        self.assertEqual(len(self.uploads), 1)
        self.assertEqual(self.row("SELECT state FROM daily_image_deliveries WHERE kind='file'")['state'], 'UNKNOWN')
        self.assertEqual(self.row("SELECT o.state FROM outbox o JOIN daily_image_deliveries i ON i.outbox_id=o.id WHERE i.kind='file'")['state'], 'UNKNOWN')
        self.assertIsNotNone(self.row('SELECT local_ref FROM daily_image_results')['local_ref'])

    def test_unsupported_source_or_wrong_document_never_creates_delivery(self):
        for images in ([{**image_item(), 'source_url':'https://example.com/unbound.png'}],
                       [image_item(),image_item()], [{**image_item(),'width':512}]):
            with self.assertRaises(BridgeError):
                self.results.complete(self.job['id'],self.job['lease'],'doc-1',17,self.permit,'message-101','message-102',images)
        with self.assertRaises(BridgeError):
            self.results.complete(self.job['id'],self.job['lease'],'wrong-doc',17,self.permit,'message-101','message-102',[image_item()])
        self.assertEqual(self.row('SELECT count(*) n FROM daily_image_results')['n'],0)

    def test_long_original_is_streamed_without_output_quota(self):
        self.mids=self.complete(); self.results.poll_once(self.transport); self.f.deliver(); self.original()
        payload=b'x'*(30_000_000+1)
        response=Response(image_source(),payload,mime='image/webp')
        self.results.opener=lambda url,method:response
        self.drain_files(1)
        self.assertEqual(self.uploads[0][1],payload)
        self.assertTrue(self.uploads[0][0].endswith('.webp'))
        self.assertEqual(set(response.read_sizes),{65536})

    def test_text_completion_cannot_disguise_generated_image(self):
        with self.assertRaisesRegex(BridgeError, 'DAILY_IMAGE_RESULT_REQUIRED'):
            DailyExecution(self.f.store).complete(self.job['id'],self.job['lease'],'doc-1',17,self.permit,
                                                 'message-101','message-102','a fabricated image URL')

    def test_delivery_preference_requires_affirmative_request(self):
        from bridge.daily_image_results import original_reply_command
        for text in ('不要原图','不需要原图','只要链接，不要图片文件','请不要发送原图','画一个蓝色方块','请不要发送原图文件','请生成图片','把图片改成蓝色','不要发送图片'):
            self.assertFalse(wants_original(text), text)
            self.assertFalse(original_reply_command(text), text)
        for text in ('发送原图','请回传图片文件','画一张图，并发送原图。','只要原图','请直接发送原图文件','请回传原图文件','请回传图片'):
            self.assertTrue(wants_original(text), text)
        for text in ('请直接发送原图文件','请回传原图文件','发送全部原图','发送图片','请回传图片','把图片发给我'):
            self.assertTrue(original_reply_command(text), text)

    def test_live_capability_needs_fresh_matching_worker_and_gateway(self):
        with self.f.store.transaction() as c:
            for worker in (None,'wrong',CAPABILITY):
                common={'state':'RUNNING','connected':True,'poe_send_enabled':True,'run_id':'run','heartbeat':self.now,'models_capability':CAPABILITY}
                c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",(encoded(common),))
                c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_native',?)",(encoded({'state':'CONNECTED','gateway_run_id':'run',
                    'heartbeat':self.now,'models_capability':worker}),))
                if worker==CAPABILITY:require_ready(c,self.model,live=True,now=self.now)
                else:
                    with self.assertRaisesRegex(BridgeError,'DAILY_MODEL_CAPABILITY_NOT_READY'):require_ready(c,self.model,live=True,now=self.now)
            with self.assertRaises(BridgeError):require_ready(c,self.model,live=True,now=self.now+9)

    def test_maintenance_waits_for_images_and_graceful_stop_blocks_upload_only(self):
        import time
        from bridge.daily_headless_setup import idle
        from bridge.daily_status import request_stop
        self.mids = self.complete()
        with self.f.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError, 'CUTOVER_BUSY'): idle(c)
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",
                      (encoded({'mode':'daily','state':'RUNNING','run_id':'image-run','heartbeat':time.time()}),))
            c.execute("UPDATE daily_image_deliveries SET state='UPLOADING'")
        with self.assertRaisesRegex(BridgeError, 'DAILY_SERVICE_BUSY'): request_stop(self.f.store)
        with self.f.store.transaction() as c:
            c.execute("UPDATE daily_image_deliveries SET state='READING'")
        self.assertEqual(request_stop(self.f.store)['code'], 'DAILY_SERVICE_STOP_REQUESTED')

    def test_sdk_original_image_file_preserves_handle_and_filename(self):
        from bridge.feishu_threads import ThreadTransport
        source = io.BytesIO(b'unchanged original')
        requests = []
        def create(request):
            requests.append(request)
            self.assertIs(request.request_body.file, source)
            self.assertEqual(request.request_body.file_type, 'stream')
            self.assertEqual(request.request_body.file_name, 'Poe-'+'a'*12+'-2.webp')
            return SimpleNamespace(code=0,success=lambda:True,data=SimpleNamespace(file_key='file_original'))
        transport=ThreadTransport(SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=SimpleNamespace(create=create)))))
        self.assertEqual(transport.upload_image(source, 'Poe-'+'a'*12+'-2.webp'), 'file_original')
        with self.assertRaisesRegex(BridgeError, 'FEISHU_FILE_NAME_INVALID'):
            transport.upload_image(source, '../other.png')
        self.assertEqual(len(requests), 1)


class LegacyImageCompatibilityTests(unittest.TestCase):
    def test_retired25_originals_keep_their_model_label_and_do_not_generate_again(self):
        f=DailyImageResultsTests();f.image_model_id='GPT-Image-2.5-Sunburst'
        f.setUp();self.addCleanup(f.doCleanups)
        f.test_links_then_bound_originals_deliver_all_without_new_generation()


class DailyImageInputCardTests(unittest.TestCase):
    def setUp(self):
        import copy
        self.f=fixtures.DailyServiceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.root=Path(self.f.tmp.name);self.f.path=self.root/'.local/state.sqlite3'
        Store(self.f.path);migrate(self.f.path);self.f.store=DailyStore(self.f.path)
        migrate_image_results(self.root)
        model=next(x for x in json.loads(Path('config/models.example.json').read_text()) if x['id']==IMAGE_MODEL)
        model['enabled']=True
        self.f.catalog=DailyCatalog([self.f.catalog.get('GPT-5.4-Nano'),model])
        self.f.service=DailyService(self.f.store,self.f.catalog,app_id='app',tenant_key='tenant')
        self.copy=copy.deepcopy

    def draft(self,text='生成一个蓝色方块'):
        sid=self.f.message(text)['session_id'];self.f.deliver()
        self.f.select_model(sid,IMAGE_MODEL)
        return sid

    def batch(self,sid):
        return self.f.row("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'",(sid,))

    def choose(self,sid,delivery,**changes):
        topic=self.f.row('SELECT state,parameters FROM daily_sessions WHERE id=?',(sid,))
        form=({k:json.dumps(v) for k,v in json.loads(topic['parameters']).items()} if topic['state']=='DRAFT' else None)
        return self.f.callback(sid,'image_delivery',batch_id=self.batch(sid)['id'],delivery=delivery,form=form,**changes)

    def start(self,sid):
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid))['toast']['type'],'success')
        self.f.deliver()
        return self.f.row('SELECT * FROM daily_sessions WHERE id=?',(sid,))

    def test_choice_changes_only_open_batch_and_freezes_on_start_next_text_defaults_link(self):
        sid=self.draft();before=self.f.row('SELECT model,parameters FROM daily_sessions WHERE id=?',(sid,))
        self.assertIsNone(self.batch(sid)['image_delivery'])
        selected=self.choose(sid,'file')
        response=self.f.service.accept_card(selected)
        self.assertEqual(response['toast']['type'],'success')
        self.assertIn('本次改回链接',encoded(response['card']))
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],0)
        self.assertEqual(self.f.row('SELECT model,parameters FROM daily_sessions WHERE id=?',(sid,)),before)
        self.assertEqual(self.f.service.accept_card(selected)['toast']['type'],'error')
        batch=self.batch(sid);topic=self.start(sid)
        first=self.f.row('SELECT id,snapshot FROM tasks ORDER BY rowid LIMIT 1')
        self.assertEqual(json.loads(first['snapshot'])['image_delivery'],'file')
        self.assertNotIn('image_delivery',json.loads(first['snapshot'])['parameters'])
        stale=self.f.callback(sid,'image_delivery',batch_id=batch['id'],delivery='link')
        self.assertEqual(self.f.service.accept_card(stale)['toast']['type'],'error')
        self.assertEqual(self.f.row('SELECT snapshot FROM tasks WHERE id=?',(first['id'],))['snapshot'],first['snapshot'])
        result=self.f.message('再画一个绿色方块',thread_id=topic['thread_id'],root_id=topic['root_id'])
        self.assertEqual(result['code'],'QUEUED')
        second=self.f.row('SELECT snapshot FROM tasks WHERE id=?',(result['task_id'],))
        self.assertEqual(json.loads(second['snapshot'])['image_delivery'],'link')

    def test_retiring25_preserves_its_active_topic_and_frozen_queue(self):
        old=dict(next(x for x in json.loads(Path('config/models.example.json').read_text()) if x['id']=='GPT-Image-2.5-Sunburst'),enabled=True)
        current=self.f.catalog
        self.f.catalog=DailyCatalog([old]);self.f.service.catalog=self.f.catalog
        topic=self.f.start(text='old image topic');original=self.f.row('SELECT * FROM tasks')
        before=self.f.row('SELECT model,parameters,poe_url FROM daily_sessions WHERE id=?',(topic['id'],))
        self.f.catalog=current;self.f.service.catalog=current
        self.assertEqual(self.f.service.accept_card(self.f.callback(topic['id'],'default'))['toast']['type'],'error')
        result=self.f.message('continue original image',thread_id=topic['thread_id'])
        self.assertEqual(result['code'],'QUEUED')
        snap=json.loads(self.f.row('SELECT snapshot FROM tasks WHERE id=?',(result['task_id'],))['snapshot'])
        self.assertEqual(snap['model'],json.loads(before['model']))
        self.assertEqual(snap['parameters'],json.loads(before['parameters']))
        self.assertNotIn('complexity',snap['parameters'])
        self.assertEqual(self.f.row('SELECT * FROM tasks WHERE id=?',(original['id'],)),original)
        self.assertEqual(self.f.row('SELECT model,parameters,poe_url FROM daily_sessions WHERE id=?',(topic['id'],)),before)

    def test_explicit_link_button_overrides_text_request_and_render_agrees(self):
        sid=self.draft('画一张图，请发送原图。')
        first=self.f.service.accept_card(self.f.callback(sid,'status'))
        self.assertIn('本次改回链接',encoded(first['card']))
        result=self.f.service.accept_card(self.choose(sid,'link'))
        self.assertIn('本题图片交付：原图链接',encoded(result['card']))
        self.start(sid)
        self.assertEqual(json.loads(self.f.row('SELECT snapshot FROM tasks')['snapshot'])['image_delivery'],'link')

    def test_foreign_operator_nonce_batch_or_mode_cannot_change_choice(self):
        sid=self.draft();valid=self.choose(sid,'file')
        variants=[]
        for field,value in [('nonce','wrong'),('batch_id','f'*32),('delivery','automatic')]:
            item=self.copy(valid);item['event']['action']['value'][field]=value;variants.append(item)
        wrong=self.copy(valid);wrong['event']['operator']['open_id']='bob';variants.append(wrong)
        for item in variants:
            self.assertEqual(self.f.service.accept_card(item)['toast']['type'],'error')
            self.assertIsNone(self.batch(sid)['image_delivery'])
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],0)

    def test_empty_draft_has_its_own_choice_without_setting_topic_default(self):
        sid=self.draft('/new')
        self.assertEqual(self.batch(sid)['question'],'')
        self.assertEqual(self.f.service.accept_card(self.choose(sid,'file'))['toast']['type'],'success')
        self.assertEqual(self.f.row('SELECT count(*) n FROM daily_defaults')['n'],0)
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],0)
        self.f.message('画一个蓝色方块');self.f.deliver();self.start(sid)
        self.assertEqual(json.loads(self.f.row('SELECT snapshot FROM tasks')['snapshot'])['image_delivery'],'file')

    def test_active_attachment_card_choice_does_not_submit_pending_files(self):
        sid=self.draft();topic=self.start(sid)
        result=self.f.message('',message_type='file',content=encoded({'file_key':'synthetic-image-ref','file_name':'arbitrary.bin'}),
                              thread_id=topic['thread_id'],root_id=topic['root_id'])
        self.assertEqual(result['code'],'FILE_RECEIVED');self.f.deliver()
        batch=self.batch(sid)
        response=self.f.service.accept_card(self.choose(sid,'file'))
        self.assertEqual(response['toast']['type'],'success')
        self.assertEqual(self.batch(sid)['image_delivery'],'file')
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],1)
        self.assertEqual(self.f.row('SELECT state FROM daily_files')['state'],'PENDING')
        self.assertEqual(self.f.service.accept_card(self.f.callback(sid,'submit',batch_id=batch['id']))['toast']['type'],'error')

    def test_draft_toggle_submits_current_unsaved_parameters_but_does_not_start(self):
        sid=self.draft()
        saved=self.f.service.accept_card(self.f.callback(sid,'status'))['card']['data']
        form=next(e for e in saved['elements'] if e['tag']=='form')
        choice=next(e for e in form['elements'] if e.get('value',{}).get('action')=='image_delivery')
        self.assertEqual(choice['action_type'],'form_submit')
        selected={'aspect_ratio':'1536x1024','quality':'medium','complexity':'medium'}
        callback=self.choose(sid,'file')
        callback['event']['action']['form_value']={k:json.dumps(v) for k,v in selected.items()}
        result=self.f.service.accept_card(callback)
        self.assertEqual(result['toast']['type'],'success')
        self.assertEqual(json.loads(self.f.row('SELECT parameters FROM daily_sessions WHERE id=?',(sid,))['parameters']),selected)
        self.assertEqual(self.f.row('SELECT count(*) n FROM tasks')['n'],0)
        rerender=next(e for e in result['card']['data']['elements'] if e['tag']=='form')
        self.assertEqual({e['name']:json.loads(e['initial_option']) for e in rerender['elements'] if e['tag']=='select_static'},selected)
        self.start(sid)
        snap=json.loads(self.f.row('SELECT snapshot FROM tasks')['snapshot'])
        self.assertEqual(snap['parameters'],selected);self.assertEqual(snap['image_delivery'],'file')

    def test_invalid_or_missing_draft_form_does_not_save_delivery(self):
        sid=self.draft()
        for raw in (None,{'quality':'"unverified"','aspect_ratio':'"1024x1024"'},{'quality':'"low"'}):
            callback=self.choose(sid,'file');callback['event']['action']['form_value']=raw
            self.assertEqual(self.f.service.accept_card(callback)['toast']['type'],'error')
            self.assertIsNone(self.batch(sid)['image_delivery'])
