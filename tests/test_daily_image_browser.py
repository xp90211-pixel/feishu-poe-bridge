"""Synthetic ordinary browser-output protocol, no browser or paid calls."""
import base64
from contextlib import closing
import json
import io
import unittest

import test_daily_image_results as image_fixtures
from test_daily_image_results import image_item
from bridge.daily_image_browser import BrowserImageReads, SCHEMA, CAPABILITY
from bridge.daily_image_results import DailyImageResults
from bridge.daily_image_review import schedule_original, close_unregistered_reader, recover_closed_reader, recovered_read_failures, resume_removed_link
from bridge.daily_store import encoded
from bridge.domain import BridgeError


class BrowserImageTests(unittest.TestCase):
    def test_negotiated_image_chunk_has_no_legacy_size_leak_or_offset_replay(self):
        self.start(mode='file')
        self.browser.begin(self.transfer,self.reader,image_item(),'image/webp',65536)
        data=base64.b64encode(b'i'*65536).decode()
        with self.assertRaisesRegex(BridgeError,'CHUNK_INVALID'):
            self.browser.append(self.transfer,self.reader,0,data)
        self.assertEqual(self.browser.append(self.transfer,self.reader,0,data,chunk_bytes=65536),65536)
        with self.assertRaisesRegex(BridgeError,'OFFSET_CHANGED'):
            self.browser.append(self.transfer,self.reader,0,data,chunk_bytes=65536)
        self.browser.finish(self.transfer,self.reader,65536)

    def setUp(self):
        self.f=image_fixtures.DailyImageResultsTests()
        self.f.image_model_id=getattr(self,'image_model_id',self.f.image_model_id)
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.store=self.f.f.store
        with closing(self.store.connect()) as c:c.executescript(SCHEMA)
        self.now=1000
        self.results=DailyImageResults(self.store,clock=lambda:self.now,opener=self.f.open)
        self.f.results=self.results
        self.browser=BrowserImageReads(self.results,clock=lambda:self.now)
        self.reader=dict(window_id=22,tab_id=23,document_id='original-result-doc')

    def start(self,*,mode='link',count=1):
        if mode=='file':
            with self.store.transaction() as c:
                snap=json.loads(c.execute('SELECT snapshot FROM tasks').fetchone()[0]);snap['image_delivery']='file'
                c.execute('UPDATE tasks SET snapshot=?',(encoded(snap),))
                c.execute("UPDATE daily_batches SET image_delivery='file'")
        self.mids=self.f.complete(count)
        self.results.poll_once(self.f.transport)
        with self.store.transaction() as c:self.offer=self.browser.claim(c)
        self.transfer=self.offer['transfer_id']
        self.browser.bind_reader(self.transfer,'created',{**self.reader,'document_id':None})
        self.browser.bind_reader(self.transfer,'bound',self.reader)
        return self.offer

    def unavailable(self):
        return self.browser.link(self.transfer,self.reader,{'available':False,'code':'DAILY_IMAGE_PUBLIC_LINK_UNAVAILABLE'})

    def data(self,data=b'original bytes'):
        self.browser.begin(self.transfer,self.reader,image_item(),'image/webp',len(data))
        for offset in range(0,len(data),16384):
            self.browser.append(self.transfer,self.reader,offset,base64.b64encode(data[offset:offset+16384]).decode())
        self.browser.finish(self.transfer,self.reader,len(data))

    def row(self,sql,args=()):return self.f.row(sql,args)

    def test_default_browser_head_success_sends_only_link_after_page_close(self):
        self.start()
        decision=self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.assertFalse(decision['read_file']);self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'WAITING_FILE')
        self.browser.release(self.transfer,self.reader,closed=True)
        self.f.f.deliver()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'SENT')
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'CLOSED')
        text=json.loads(self.row('SELECT content FROM outbox WHERE id=?',(self.mids[0],))['content'])['text']
        self.assertTrue(text.startswith(f'[Poe / {self.f.image_model_id}] 第1张原图\n'))

    def test_retired25_browser_delivery_keeps_its_original_model(self):
        f=BrowserImageTests();f.image_model_id='GPT-Image-2.5-Sunburst'
        f.setUp();self.addCleanup(f.doCleanups)
        f.test_default_browser_head_success_sends_only_link_after_page_close()

    def test_additive_browser_migration_has_backup_is_idempotent_and_preserves_records(self):
        import sqlite3
        from bridge.daily_image_browser import migrate_browser_images
        self.start()
        self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.browser.release(self.transfer,self.reader,closed=True);self.f.f.deliver()
        before=self.row('SELECT * FROM tasks')
        with self.store.transaction() as c:
            c.execute('DROP TABLE daily_image_reads');c.execute("DELETE FROM meta WHERE key='daily_image_browser_schema'")
        backup=migrate_browser_images(self.f.root)
        with sqlite3.connect(backup) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='daily_image_reads'").fetchone())
        self.assertIsNone(migrate_browser_images(self.f.root))
        self.assertEqual(self.row('SELECT * FROM tasks'),before)

    def test_unavailable_link_streams_original_once_then_unique_upload_and_cleanup(self):
        self.start();self.assertTrue(self.unavailable()['read_file'])
        data=bytes(range(256))*260
        self.data(data)
        self.results.poll_once(self.f.transport);self.assertFalse(self.f.uploads)
        self.browser.release(self.transfer,self.reader,closed=True)
        self.results.poll_once(self.f.transport);self.f.f.deliver();self.results.cleanup()
        self.assertEqual([item[1] for item in self.f.uploads],[data])
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'SENT')
        self.assertIsNone(self.row('SELECT local_ref FROM daily_image_results')['local_ref'])
        self.results.recover();self.results.poll_once(self.f.transport)
        self.assertEqual(len(self.f.uploads),1);self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_explicit_file_skips_public_head_and_all_images_are_serial(self):
        self.start(mode='file',count=2)
        self.assertEqual(self.offer['delivery'],'file')
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'READER_CONFLICT'):self.browser.claim(c)
        self.data();self.browser.release(self.transfer,self.reader,closed=True)
        with self.store.transaction() as c:second=self.browser.claim(c)
        self.assertEqual(second['position'],1)
        self.assertFalse(self.f.reads)

    def test_changed_reader_source_chunk_offset_and_truncation_cannot_stage(self):
        self.start(mode='file')
        for reader,image in [({**self.reader,'document_id':'foreign'},image_item()),(self.reader,image_item(2))]:
            with self.assertRaises(BridgeError):self.browser.begin(self.transfer,reader,image,'image/webp',3)
        self.browser.begin(self.transfer,self.reader,image_item(),'image/webp',3)
        for offset,data in [(1,'YWJj'),(False,'YWJj'),(0,'===='),(0,base64.b64encode(b'x'*16385).decode())]:
            with self.assertRaises(BridgeError):self.browser.append(self.transfer,self.reader,offset,data)
        with self.assertRaises(BridgeError):self.browser.finish(self.transfer,self.reader,3)
        self.assertFalse(self.f.uploads)

    def test_read_failure_is_known_unsent_and_retains_reader_until_cleanup(self):
        self.start(mode='file');self.browser.fail(self.transfer,'DAILY_IMAGE_DOWNLOAD_RESPONSE_UNVERIFIED')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'FAILED')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'READER_CONFLICT'):self.browser.claim(c)
        self.browser.release(self.transfer,self.reader,closed=True)
        with self.store.transaction() as c:self.assertIsNone(self.browser.claim(c))

    def failed_unregistered(self,legacy=False):
        import time
        self.mids=self.f.complete()
        if legacy:
            self.results._failed(self.row('SELECT * FROM daily_image_deliveries'),'DAILY_IMAGE_SOURCE_ACCESS_DENIED');self.f.f.deliver()
            with self.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(self.mids[0],))
            self.review_mid=schedule_original(self.store,self.f.job['id'],0,source_url=image_item()['source_url'],
                question_id='message-101',answer_id='message-102',apply=True)['outbox_id']
        with self.store.transaction() as c:self.offer=self.browser.claim(c)
        self.transfer=self.offer['transfer_id']
        self.browser.fail(self.transfer,'DAILY_WAIT_READER_CHANGED');self.f.f.deliver()
        launch='c'*32
        (self.f.root/'.local/daily-headless-launch.json').write_text(encoded({'state':'STARTED','launch_id':launch}))
        with self.store.transaction() as c:
            for key,value in [('daily_headless',dict(state='DISCONNECTED',launch_id=launch)),
                              ('daily_gateway',dict(state='CLOSED')),('daily_native',dict(state='CLOSED'))]:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',(key,encoded(value)))
        return dict(mode='operator-observed-unregistered-reader-close',launch_id=launch,tab_id=23,
                    binding=self.offer['binding'],source_url=self.offer['image']['source_url'],
                    draft_empty=True,send_disabled=True,closed=True,only_bootstrap_remaining=True,observed_at=time.time())

    def test_operator_closed_unregistered_read_releases_only_the_lock_and_keeps_failure(self):
        proof=self.failed_unregistered()
        before={t:self.row('SELECT * FROM '+t) for t in ('tasks','daily_jobs','daily_sessions','daily_image_deliveries')}
        read=self.row('SELECT * FROM daily_image_reads')
        preview=close_unregistered_reader(self.store,self.transfer,proof)
        self.assertFalse(preview['applied']);self.assertEqual(self.row('SELECT * FROM daily_image_reads'),read)
        result=close_unregistered_reader(self.store,self.transfer,proof,apply=True)
        self.assertTrue(result['applied']);self.assertFalse(result['will_retry'])
        self.assertEqual(self.row('SELECT state,error_code FROM daily_image_reads'),
                         dict(state='CLOSED',error_code='DAILY_WAIT_READER_CHANGED'))
        for table,saved in before.items():self.assertEqual(self.row('SELECT * FROM '+table),saved)
        audit=self.row("SELECT * FROM review_audit WHERE object_type='image-reader-close'")
        self.assertEqual(json.loads(audit['previous_state'])['read'],read)
        with self.store.transaction() as c:self.assertIsNone(self.browser.claim(c))
        with self.assertRaises(BridgeError):close_unregistered_reader(self.store,self.transfer,proof,apply=True)
        self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)

    def test_unregistered_close_rejects_wrong_binding_stale_observation_and_incomplete_close(self):
        proof=self.failed_unregistered()
        for changes in ({'launch_id':'d'*32},{'binding':{**proof['binding'],'answer_id':'message-999'}},
                        {'source_url':image_item(2)['source_url']},{'closed':False},{'draft_empty':False},
                        {'only_bootstrap_remaining':False},{'observed_at':0},{'tab_id':True}):
            with self.assertRaises(BridgeError):
                close_unregistered_reader(self.store,self.transfer,{**proof,**changes},apply=True)
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'FAILED')

    def test_unregistered_close_never_reinterprets_a_write_or_registered_reader(self):
        proof=self.failed_unregistered()
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(self.mids[0],))
        with self.assertRaises(BridgeError):close_unregistered_reader(self.store,self.transfer,proof,apply=True)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='FAILED' WHERE id=?",(self.mids[0],))
            c.execute('UPDATE daily_image_reads SET reader=?',(encoded(self.reader),))
        with self.assertRaises(BridgeError):close_unregistered_reader(self.store,self.transfer,proof,apply=True)
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'FAILED')

    def test_unregistered_close_refuses_connected_native(self):
        proof=self.failed_unregistered()
        with self.store.transaction() as c:
            c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'",(encoded({'state':'CONNECTED'}),))
        with self.assertRaisesRegex(BridgeError,'SERVICE_ACTIVE'):
            close_unregistered_reader(self.store,self.transfer,proof,apply=True)

    def closed_review(self):
        import time
        proof=self.failed_unregistered(legacy=True)
        close_unregistered_reader(self.store,self.transfer,proof,apply=True)
        with self.store.transaction() as c:
            for key,run in [('daily_gateway',dict(run_id='d'*32)),('daily_native',dict(gateway_run_id='d'*32))]:
                c.execute('UPDATE runtime_health SET value=? WHERE key=?',
                          (encoded(dict(state='CLOSED',image_capability=CAPABILITY,heartbeat=time.time(),**run)),key))
        return self.review_mid

    def removed_link(self):
        import time
        self.start()
        self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.browser.fail(self.transfer,'DAILY_WAIT_CLOSE_UNVERIFIED');self.f.f.deliver()
        launch='c'*32
        (self.f.root/'.local/daily-headless-launch.json').write_text(encoded(dict(state='STARTED',launch_id=launch)))
        with self.store.transaction() as c:
            for key,value in [('daily_headless',dict(state='DISCONNECTED',launch_id=launch)),
                              ('daily_gateway',dict(state='CLOSED',run_id='d'*32,image_capability='daily-image-browser-v2')),
                              ('daily_native',dict(state='CLOSED',gateway_run_id='d'*32,image_capability='daily-image-browser-v2'))]:
                c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',(key,encoded(value)))
        return dict(mode='operator-observed-removed-reader-close',launch_id=launch,reader=self.reader,
                    binding=self.offer['binding'],source_url=image_item()['source_url'],closed=True,
                    only_bootstrap_remaining=True,observed_at=time.time())

    def test_observed_removed_link_resumes_same_outbox_without_another_read_or_generation(self):
        proof=self.removed_link();mid=self.mids[0]
        before={t:self.row('SELECT * FROM '+t) for t in ('tasks','daily_jobs','daily_sessions','daily_image_results')}
        failed=self.row('SELECT * FROM daily_image_reads')
        self.assertFalse(resume_removed_link(self.store,mid,proof)['applied'])
        self.assertEqual(self.row('SELECT * FROM daily_image_reads'),failed)
        self.assertTrue(resume_removed_link(self.store,mid,proof,apply=True)['applied'])
        self.assertEqual(self.row('SELECT state,error_code FROM daily_image_reads'),dict(state='CLOSED',error_code='DAILY_WAIT_CLOSE_UNVERIFIED'))
        audit=self.row("SELECT * FROM review_audit WHERE object_type='image-close-release'")
        self.assertEqual(json.loads(audit['previous_state'])['read'],failed)
        for table,row in before.items():self.assertEqual(self.row('SELECT * FROM '+table),row)
        self.assertEqual(self.row('SELECT count(*) n FROM daily_image_deliveries')['n'],1)
        self.f.f.deliver();self.f.f.deliver()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(mid,))['state'],'SENT')
        self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)
        with self.assertRaises(BridgeError):resume_removed_link(self.store,mid,proof,apply=True)

    def test_removed_legacy_link_caption_is_verified_without_rewriting_its_content(self):
        from bridge.daily_model_support import IMAGE_MODEL
        proof=self.removed_link();mid=self.mids[0]
        old=(f"[Poe / {IMAGE_MODEL}] 第1张原图\n{image_item()['source_url']}\n"
             '请及时保存，链接有效期由Poe决定。\n直接回复本条“发送原图”可获取本次生成的全部原文件，不会重新生成。')
        content=encoded({'text':old})
        with self.store.transaction() as c:c.execute('UPDATE outbox SET content=? WHERE id=?',(content,mid))
        self.assertFalse(resume_removed_link(self.store,mid,proof)['applied'])
        self.assertTrue(resume_removed_link(self.store,mid,proof,apply=True)['applied'])
        self.assertEqual(self.row('SELECT content FROM outbox WHERE id=?',(mid,))['content'],content)
        self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)

    def test_removed_link_requires_exact_observation_and_known_unsent_verified_content(self):
        proof=self.removed_link();mid=self.mids[0]
        for change in ({'reader':{**self.reader,'tab_id':999}},{'binding':{**proof['binding'],'answer_id':'message-999'}},
                       {'closed':False},{'only_bootstrap_remaining':False},{'observed_at':0},{'launch_id':'e'*32}):
            with self.assertRaises(BridgeError):resume_removed_link(self.store,mid,{**proof,**change},apply=True)
        for table,column,value in [('outbox','state','UNKNOWN'),('outbox','content','{}'),
                                   ('daily_image_deliveries','file_key','unknown-upload'),
                                   ('daily_image_reads','size',1),('daily_image_reads','mime','text/html')]:
            key='id' if table=='outbox' else 'outbox_id'
            old=self.row('SELECT '+column+' FROM '+table+' WHERE '+key+'=?',(mid,))[column]
            with self.store.transaction() as c:c.execute('UPDATE '+table+' SET '+column+'=? WHERE '+key+'=?',(value,mid))
            with self.assertRaises(BridgeError):resume_removed_link(self.store,mid,proof,apply=True)
            with self.store.transaction() as c:c.execute('UPDATE '+table+' SET '+column+'=? WHERE '+key+'=?',(old,mid))
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'FAILED')
        self.assertEqual(self.row("SELECT count(*) n FROM review_audit WHERE object_type='image-close-release'")['n'],0)

    def test_completed_reads_and_closing_keep_results_across_disconnect_without_a_second_read(self):
        for mode in ('link','file'):
            with self.subTest(mode=mode):
                f=BrowserImageTests();f.setUp();self.addCleanup(f.doCleanups);f.start(mode=mode)
                if mode=='link':
                    f.browser.link(f.transfer,f.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
                else:f.data(b'preserved original bytes')
                before=f.row('SELECT * FROM daily_image_reads')
                f.browser.defer(f.transfer,'DAILY_IMAGE_READ_INTERRUPTED')
                self.assertEqual(f.row('SELECT * FROM daily_image_reads'),before)
                f.browser.closing(f.transfer,f.reader)
                pending=f.row('SELECT * FROM daily_image_reads')
                self.assertEqual(pending['state'],'CLOSING_LINK' if mode=='link' else 'CLOSING_FILE')
                f.browser.defer(f.transfer,'DAILY_IMAGE_READ_INTERRUPTED');f.browser.fail(f.transfer,'DAILY_WAIT_CLOSE_UNVERIFIED')
                self.assertEqual(f.row('SELECT * FROM daily_image_reads'),pending)
                with closing(f.store.connect()) as c:
                    self.assertEqual(f.browser.offer(c,f.browser.active(c))['state'],pending['state'])
                with self.assertRaises(BridgeError):f.browser.release(f.transfer,{**f.reader,'tab_id':999},closed=True)
                f.browser.release(f.transfer,f.reader,closed=True)
                f.results.poll_once(f.f.transport);f.f.f.deliver();f.results.cleanup()
                self.assertEqual(f.row('SELECT state FROM outbox WHERE id=?',(f.mids[0],))['state'],'SENT')
                self.assertEqual(len(f.f.uploads),1 if mode=='file' else 0)
                self.assertEqual(f.row('SELECT count(*) n FROM daily_image_reads')['n'],1)

    def test_closing_requires_completed_read_exact_document_and_owned_reader(self):
        self.start()
        with self.assertRaises(BridgeError):self.browser.closing(self.transfer,self.reader)
        self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        with self.assertRaises(BridgeError):self.browser.closing(self.transfer,{**self.reader,'document_id':'changed'})
        self.browser.closing(self.transfer,self.reader)
        with self.assertRaises(BridgeError):self.browser.closing(self.transfer,self.reader)

    def successful_successor(self,*,file=False):
        mid=self.closed_review()
        with closing(self.store.connect()) as c:
            before={table:[dict(r) for r in c.execute('SELECT * FROM '+table)]
                    for table in ('outbox','daily_outbox','daily_image_deliveries','daily_image_reads','review_audit')}
        self.assertFalse(recover_closed_reader(self.store,mid)['applied'])
        created=recover_closed_reader(self.store,mid,apply=True)
        with self.assertRaises(BridgeError):recover_closed_reader(self.store,mid,apply=True)
        with self.store.transaction() as c:offer=self.browser.claim(c)
        self.assertEqual(offer['delivery'],'link');self.transfer=offer['transfer_id']
        self.browser.bind_reader(self.transfer,'created',{**self.reader,'document_id':None})
        self.browser.bind_reader(self.transfer,'bound',self.reader)
        if file:self.unavailable();self.data(b'original result')
        else:self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.browser.release(self.transfer,self.reader,closed=True)
        self.results.poll_once(self.f.transport);self.f.f.deliver();self.results.cleanup()
        with closing(self.store.connect()) as c:
            for table,rows in before.items():
                key='outbox_id' if table in ('daily_image_deliveries','daily_image_reads') else 'id'
                for row in rows:self.assertEqual(dict(c.execute('SELECT * FROM '+table+' WHERE '+key+'=?',(row[key],)).fetchone()),row)
            self.assertEqual(recovered_read_failures(c,self.f.job['id']),{self.mids[0],mid})
        self.assertTrue(self.f.original(mid=created['outbox_id'])['ok'])
        self.assertTrue(self.f.original(mid=created['outbox_id'])['ok'])
        self.assertFalse(self.f.original(mid=created['outbox_id'],parent_id='foreign-receipt')['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'],1)
        return created['outbox_id']

    def test_closed_read_has_one_link_successor_and_exact_original_reply_without_rewriting_failures(self):
        self.successful_successor()

    def test_closed_read_file_fallback_has_one_upload_and_preserves_both_failed_attempts(self):
        self.successful_successor(file=True)
        self.assertEqual([x[1] for x in self.f.uploads],[b'original result'])

    def test_closed_read_preview_does_not_consume_and_apply_requires_actual_new_worker(self):
        mid=self.closed_review()
        health=json.loads(self.row("SELECT value FROM runtime_health WHERE key='daily_native'")['value'])
        for change in (dict(image_capability='daily-image-browser-v1'),dict(image_capability='daily-image-browser-v2'),
                       dict(heartbeat=0),dict(gateway_run_id='x')):
            with self.store.transaction() as c:
                c.execute("UPDATE runtime_health SET value=? WHERE key='daily_native'",(encoded({**health,**change}),))
            self.assertFalse(recover_closed_reader(self.store,mid)['worker_verified'])
            with self.assertRaisesRegex(BridgeError,'WORKER_NOT_VERIFIED'):recover_closed_reader(self.store,mid,apply=True)
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='reader_review_link'")['n'],0)

    def test_closed_read_rejects_changed_close_audit_and_unknown_write(self):
        mid=self.closed_review()
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(mid,))
        with self.assertRaises(BridgeError):recover_closed_reader(self.store,mid,apply=True)
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET state='FAILED' WHERE id=?",(mid,))
            c.execute("UPDATE daily_image_reads SET size=1")
        with self.assertRaises(BridgeError):recover_closed_reader(self.store,mid,apply=True)

    def test_changed_successor_receipt_does_not_cover_old_failures(self):
        mid=self.successful_successor()
        with self.store.transaction() as c:
            c.execute('UPDATE daily_outbox SET thread_id=? WHERE id=?',('foreign-thread',mid))
            self.assertEqual(recovered_read_failures(c,self.f.job['id']),set())
        self.assertFalse(self.f.original(mid=mid)['ok'])

    def test_borrowed_wait_reader_cannot_be_closed_by_output_transfer(self):
        self.mids=self.f.complete()
        with self.store.transaction() as c:
            _,_,job,binding=self.browser.context(c,self.mids[0])
            c.execute('INSERT INTO runtime_health VALUES(?,?)',('daily_answer_wait:'+self.f.job['id'],
                encoded({'reader':self.reader,'job':job,'binding':binding})))
            self.offer=self.browser.claim(c,task=self.f.job['id'],reader=self.reader)
        self.transfer=self.offer['transfer_id'];self.unavailable();self.data()
        with self.assertRaisesRegex(BridgeError,'CLEANUP_UNVERIFIED'):
            self.browser.release(self.transfer,self.reader,closed=True)
        self.browser.release(self.transfer,self.reader,closed=False)

    def test_audited_known_unsent_legacy_read_preserves_unknown_and_prefers_link(self):
        self.mids=self.f.complete()
        old=self.row('SELECT * FROM daily_image_deliveries')
        self.results._failed(old,'DAILY_IMAGE_SOURCE_ACCESS_DENIED');self.f.f.deliver()
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(self.mids[0],))
        before=self.row('SELECT * FROM outbox WHERE id=?',(self.mids[0],))
        args=dict(source_url=image_item()['source_url'],question_id='message-101',answer_id='message-102')
        self.assertFalse(schedule_original(self.store,self.f.job['id'],0,**args)['applied'])
        scheduled=schedule_original(self.store,self.f.job['id'],0,**args,apply=True)
        self.assertTrue(scheduled['applied'])
        with self.store.transaction() as c:offer=self.browser.claim(c)
        self.assertEqual(offer['delivery'],'link')
        self.assertEqual(self.row('SELECT * FROM outbox WHERE id=?',(self.mids[0],)),before)
        with self.assertRaises(BridgeError):schedule_original(self.store,self.f.job['id'],0,**args,apply=True)
        transfer=offer['transfer_id']
        self.browser.bind_reader(transfer,'created',{**self.reader,'document_id':None})
        self.browser.bind_reader(transfer,'bound',self.reader)
        self.browser.link(transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.browser.release(transfer,self.reader,closed=True);self.f.f.deliver();self.results.cleanup()
        self.assertTrue(self.f.original(mid=scheduled['outbox_id'])['ok'])
        self.assertEqual(self.row('SELECT * FROM outbox WHERE id=?',(self.mids[0],)),before)
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'],1)
        self.assertTrue(self.f.original(mid=scheduled['outbox_id'])['ok'])
        self.assertEqual(self.row("SELECT count(*) n FROM daily_image_deliveries WHERE kind='file'")['n'],1)
        self.assertFalse(self.f.original(mid=scheduled['outbox_id'],parent_id='foreign-receipt')['ok'])
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_unknown_upload_is_not_eligible_for_original_review(self):
        self.mids=self.f.complete();old=self.row('SELECT * FROM daily_image_deliveries')
        self.results._failed(old,'DAILY_IMAGE_UPLOAD_UNCERTAIN',unknown=True);self.f.f.deliver()
        with self.assertRaises(BridgeError):schedule_original(self.store,self.f.job['id'],0,
            source_url=image_item()['source_url'],question_id='message-101',answer_id='message-102',apply=True)

    def test_input_files_are_actually_cleaned_before_later_original_request(self):
        from bridge.attachment_stream import AttachmentSpool
        from bridge.daily_files import binding_for,DailyFileDownloads,spool_root
        topic=self.row('SELECT * FROM daily_sessions');batch=self.row('SELECT * FROM daily_batches')
        spool=AttachmentSpool(spool_root(self.store),binding_for(topic,batch))
        entry=spool.receive(io.BytesIO(b'original reference'),name='reference.webp',mime='image/webp',declared_size=18)
        spool.freeze(task_id=self.f.job['id'])
        with self.store.transaction() as c:
            c.execute("INSERT INTO daily_files(id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,declared_size,state,local_ref,size,created) "
                      "VALUES(?,?,?,?,?,'image',?,?,?,'READY',?,?,0)",
                      ('f'*32,batch['id'],'app','image-input','key',entry.name,entry.mime,18,entry.file_id,18))
            snap=json.loads(c.execute('SELECT snapshot FROM tasks').fetchone()[0])
            snap['files']=[dict(id='f'*32,name=entry.name,mime=entry.mime,size=18,local_ref=entry.file_id)]
            c.execute('UPDATE tasks SET snapshot=?',(encoded(snap),))
            c.execute('UPDATE daily_batches SET spool_ref=?',(encoded(spool.reference()),))
        self.start()
        self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.browser.release(self.transfer,self.reader,closed=True);self.f.f.deliver()
        cleanup=DailyFileDownloads(self.f.f.service,None).cleanup_expired()
        self.assertEqual(cleanup['cleaned_batches'],1,cleanup)
        self.assertEqual(self.row('SELECT state,spool_ref FROM daily_batches'),{'state':'CLEANED','spool_ref':None})
        self.assertTrue(self.f.original(mid=self.mids[0])['ok'])
        with self.store.transaction() as c:offer=self.browser.claim(c)
        self.assertEqual(offer['job']['files'][0]['file_id'],entry.file_id)
        self.assertEqual(offer['job']['files'][0]['actual_size'],18)
        self.assertEqual(offer['job']['files'][0]['name'],'reference.webp')
        self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def native(self,capability=CAPABILITY):
        from bridge.daily_native import DailyNativeHost
        (self.f.root/'.local/daily-service.json').write_text(encoded(
            dict(app_id='app',tenant_key='tenant',extension_id='a'*32,enabled=True)))
        with self.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_gateway',?)",(encoded(dict(mode='daily',state='RUNNING',
                run_id='b'*32,heartbeat=self.now,connected=True,poe_send_enabled=True,app_id='app',tenant_key='tenant',
                extension_id='a'*32,image_capability=CAPABILITY)),))
        self.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',clock=lambda:self.now)
        self.addCleanup(self.host.close)
        self.session=None
        result=self.call('hello',image_capability=capability)
        self.session=result['session'];return result

    def call(self,action,**fields):
        return self.host.respond(dict(v=15,seq=self.host.seq+1,session=self.session,action=action,**fields))

    def test_previous_worker_connects_but_cannot_claim_an_image(self):
        self.mids=self.f.complete()
        for version in ('daily-image-browser-v1','daily-image-browser-v2'):
            self.assertFalse(self.native(capability=version)['image_browser_available'])
            self.assertEqual(self.call('ping')['ok'],True)
            with self.assertRaisesRegex(BridgeError,'CAPABILITY_UNSUPPORTED'):
                self.call('image_poll',task_id=None,reader=None)
            self.host.close()
        self.assertEqual(self.row('SELECT count(*) n FROM daily_image_reads')['n'],0)

    def test_native_reconnect_keeps_the_same_closing_link_and_releases_it_only_once(self):
        self.mids=self.f.complete();self.native()
        transfer=self.call('image_poll',task_id=None,reader=None)['image_read']['transfer_id']
        self.call('image_reader',transfer_id=transfer,event='created',reader={**self.reader,'document_id':None})
        self.call('image_reader',transfer_id=transfer,event='bound',reader=self.reader)
        self.call('image_link',transfer_id=transfer,reader=self.reader,proof=dict(available=True,
            source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.call('image_closing',transfer_id=transfer,reader=self.reader);self.host.close()
        self.now+=3601
        hello=self.native();self.assertEqual(hello['image_read']['state'],'CLOSING_LINK')
        self.assertEqual(hello['image_read']['transfer_id'],transfer)
        with self.assertRaises(BridgeError):self.call('poll',tab_id=45)
        self.call('image_release',transfer_id=transfer,reader=self.reader,closed=True)
        with self.assertRaises(BridgeError):self.call('image_release',transfer_id=transfer,reader=self.reader,closed=True)
        self.f.f.deliver();self.f.f.deliver()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'SENT')
        self.assertEqual(self.row('SELECT count(*) n FROM daily_image_reads')['n'],1)
        self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)

    def test_failed_loading_reader_can_only_bind_for_cleanup_not_restart_its_read(self):
        self.mids=self.f.complete()
        with self.store.transaction() as c:offer=self.browser.claim(c)
        transfer=offer['transfer_id']
        self.browser.bind_reader(transfer,'created',{**self.reader,'document_id':None})
        self.browser.fail(transfer,'DAILY_WAIT_READER_CHANGED')
        self.browser.bind_reader(transfer,'bound',self.reader)
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'FAILED')
        with self.assertRaises(BridgeError):
            self.browser.link(transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        with self.assertRaises(BridgeError):
            self.browser.bind_reader(transfer,'bound',{**self.reader,'document_id':'changed-doc'})
        self.browser.release(transfer,self.reader,closed=True)
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'FAILED')
        self.assertFalse(self.f.reads);self.assertFalse(self.f.uploads)

    def test_native_serial_protocol_keeps_generation_unavailable_during_result_read(self):
        self.mids=self.f.complete();hello=self.native();self.assertTrue(hello['image_browser_available'])
        offer=self.call('image_poll',task_id=None,reader=None)['image_read'];transfer=offer['transfer_id']
        with self.assertRaisesRegex(BridgeError,'IMAGE_READ_ONLY'):self.call('poll',tab_id=45)
        with self.assertRaisesRegex(BridgeError,'FRAME_INVALID'):
            self.call('image_reader',transfer_id=transfer,event='created',reader=self.reader,script='untrusted')
        self.call('image_reader',transfer_id=transfer,event='created',reader={**self.reader,'document_id':None})
        self.call('image_reader',transfer_id=transfer,event='bound',reader=self.reader)
        self.call('image_link',transfer_id=transfer,reader=self.reader,proof=dict(available=True,
            source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=1000000))
        self.call('image_release',transfer_id=transfer,reader=self.reader,closed=True)
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'PENDING')
        self.assertIsNone(self.call('image_poll',task_id=None,reader=None)['image_read'])

    def test_native_disconnect_preserves_reader_and_does_not_retry_upload(self):
        self.mids=self.f.complete();self.native()
        offer=self.call('image_poll',task_id=None,reader=None)['image_read'];transfer=offer['transfer_id']
        self.call('image_reader',transfer_id=transfer,event='created',reader={**self.reader,'document_id':None})
        self.call('image_reader',transfer_id=transfer,event='bound',reader=self.reader)
        self.call('image_link',transfer_id=transfer,reader=self.reader,proof={'available':False,'code':'DAILY_IMAGE_PUBLIC_LINK_UNAVAILABLE'})
        self.call('image_begin',transfer_id=transfer,reader=self.reader,image=image_item(),mime='image/webp',declared_size=3)
        self.call('image_chunk',transfer_id=transfer,reader=self.reader,offset=0,data='YQ==')
        self.host.close()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'WAITING_FILE')
        hello=self.native();self.assertEqual(hello['image_read']['reader'],self.reader)
        self.assertEqual(hello['image_read']['state'],'RETRYING');self.assertFalse(self.f.uploads)
        self.call('image_release',transfer_id=transfer,reader=self.reader,closed=True)
        self.assertEqual(self.row('SELECT state FROM daily_image_reads')['state'],'WAIT_RETRY')
        self.now+=3
        resumed=self.call('image_poll',task_id=None,reader=None)['image_read'];transfer=resumed['transfer_id']
        self.call('image_reader',transfer_id=transfer,event='created',reader={**self.reader,'document_id':None})
        self.call('image_reader',transfer_id=transfer,event='bound',reader=self.reader)
        self.call('image_begin',transfer_id=transfer,reader=self.reader,image=image_item(),mime='image/webp',declared_size=3)
        self.call('image_chunk',transfer_id=transfer,reader=self.reader,offset=0,data='YWJj')
        self.call('image_end',transfer_id=transfer,reader=self.reader,size=3)
        self.call('image_release',transfer_id=transfer,reader=self.reader,closed=True)
        self.results.poll_once(self.f.transport);self.f.f.deliver();self.results.cleanup();self.results.poll_once(self.f.transport)
        self.assertEqual([item[1] for item in self.f.uploads],[b'abc'])

    def test_interrupted_bytes_close_then_read_after_1800_seconds_upload_only_once(self):
        self.start(mode='file')
        self.browser.begin(self.transfer,self.reader,image_item(),'image/webp',16)
        self.browser.append(self.transfer,self.reader,0,base64.b64encode(b'part').decode())
        self.browser.defer(self.transfer,'DAILY_IMAGE_DOWNLOAD_IDLE_TIMEOUT')
        self.browser.release(self.transfer,self.reader,closed=True)
        with self.store.transaction() as c:self.assertIsNone(self.browser.claim(c))
        self.now+=3601
        with self.store.transaction() as c:offer=self.browser.claim(c)
        self.assertTrue(offer['retry']);self.assertNotEqual(offer['transfer_id'],self.transfer)
        self.transfer=offer['transfer_id']
        self.browser.bind_reader(self.transfer,'created',{**self.reader,'document_id':None})
        self.browser.bind_reader(self.transfer,'bound',self.reader)
        self.data(b'partial original');self.browser.release(self.transfer,self.reader,closed=True)
        self.results.poll_once(self.f.transport);self.f.f.deliver();self.results.cleanup();self.results.poll_once(self.f.transport)
        self.assertEqual(len(self.f.uploads),1);self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')

    def test_temporary_public_head_does_not_change_to_file(self):
        self.start();self.browser.defer(self.transfer,'DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT')
        self.browser.release(self.transfer,self.reader,closed=True)
        self.assertEqual(self.row('SELECT kind,state FROM daily_image_deliveries'),{'kind':'link','state':'WAIT_BROWSER'})
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mids[0],))['state'],'WAITING_FILE')
        self.assertFalse(self.f.uploads)

    def test_successful_head_after_transient_failure_counts_the_one_delivered_link(self):
        from bridge.daily_image_results import status_text
        self.start();self.browser.defer(self.transfer,'DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT')
        self.browser.release(self.transfer,self.reader,closed=True);self.now+=60
        with self.store.transaction() as c:offer=self.browser.claim(c)
        self.transfer=offer['transfer_id']
        self.browser.bind_reader(self.transfer,'created',{**self.reader,'document_id':None})
        self.browser.bind_reader(self.transfer,'bound',self.reader)
        self.browser.link(self.transfer,self.reader,dict(available=True,source_url=image_item()['source_url'],mime='image/webp',checked_at_ms=int(self.now*1000)))
        self.browser.release(self.transfer,self.reader,closed=True);self.f.f.deliver()
        self.assertIsNone(self.row('SELECT error_code FROM daily_image_deliveries')['error_code'])
        with self.store.connect() as c:self.assertIn('链接已回传1条',status_text(c,self.f.job['id']))
        self.assertFalse(self.f.uploads);self.assertEqual(self.row('SELECT count(*) n FROM tasks')['n'],1)

    def test_unavailable_link_notice_is_not_counted_as_a_delivered_usable_link(self):
        from bridge.daily_image_results import status_text,_new_delivery
        self.start()
        # Synthetic existing original-file delivery makes the link path send a
        # notice rather than staging a second file. Its unavailable code stays.
        with self.store.transaction() as c:
            topic=dict(c.execute('SELECT * FROM daily_sessions').fetchone())
            _new_delivery(c,topic,self.f.job['id'],0,'file',self.now)
        self.assertFalse(self.unavailable()['read_file'])
        self.browser.release(self.transfer,self.reader,closed=True);self.f.f.deliver()
        self.assertEqual(self.row('SELECT error_code FROM daily_image_deliveries WHERE outbox_id=?',(self.mids[0],))['error_code'],
                         'DAILY_IMAGE_LINK_UNAVAILABLE_ORIGINAL_QUEUED')
        with self.store.connect() as c:self.assertIn('链接已回传0条',status_text(c,self.f.job['id']))


if __name__=='__main__':unittest.main()
