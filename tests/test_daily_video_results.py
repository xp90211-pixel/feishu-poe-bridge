"""Synthetic post-generation records only; no browser, SDK network or video generation."""
import base64
from contextlib import closing, contextmanager, redirect_stdout
import io
import json
import os
from pathlib import Path
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import test_daily_service as fixtures
from bridge.daily_execution import DailyExecution
from bridge.daily_service import DailyService
from bridge.daily_store import DailyStore, encoded, migrate
from bridge.daily_review import confirm_delivery
from bridge.daily_status import request_stop
from bridge.daily_video_results import (DailyVideoResults, MODEL, PROFILE, NATIVE_MAX_EXACT_INTEGER,
                                       migrate_video_results, retry_permission_rejected_upload)
from bridge.domain import BridgeError
from bridge.feishu_threads import ThreadTransport, ThreadReceipt, build_reply_request
from bridge.lock import ProcessLock
from bridge.store import Store


def promote_synthetic_record(f,job,topic):
    model={'id':MODEL,'url':'https://poe.com/'+MODEL,'profile':PROFILE,'enabled':True,'parameters':{}}
    with f.store.transaction() as c:
        snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(job['id'],)).fetchone()[0])
        snap['model']=model
        snap['parameters']={'task':'Auto','resolution':'360p','aspect_ratio':'16:9'}
        c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(encoded(snap),job['id']))
        c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                  (encoded(model),encoded(snap['parameters']),topic['id']))


def video_record(f, *, user='alice', chat='VideoChat1234'):
    """Create a *synthetic* already-submitted video record, never a send permit.

    Ordinary intent for Omni deliberately remains unavailable. The output half
    can be exercised without inventing a live completion DOM or generating.
    """
    topic = f.start(user)
    job = f.store.claim()
    execution = DailyExecution(f.store)
    execution.bind_page(job['id'],job['lease'],'doc-1',17,job['snapshot']['model']['url'])
    execution.prepared(job['id'],job['lease'],'doc-1',17,job['snapshot']['parameters'])
    permit = execution.intent(job['id'],job['lease'],'doc-1',17)
    execution.submitted(job['id'],job['lease'],'doc-1',17,permit,'https://poe.com/chat/'+chat,'message-101')
    promote_synthetic_record(f,job,topic)
    return job, topic, permit


class DailyVideoResultsTests(unittest.TestCase):
    def test_negotiated_64k_preserves_fsync_ack_and_rejects_legacy_or_duplicate_offsets(self):
        self.begin(declared_size=65537)
        with self.assertRaisesRegex(BridgeError,'CHUNK_INVALID'):self.append(b'v'*65536)
        with patch('bridge.daily_video_results.os.fsync',wraps=os.fsync) as sync:
            self.assertEqual(self.append(b'v'*65536,chunk_bytes=65536),65536)
            self.assertEqual(sync.call_count,1)
        self.assertEqual(self.result()['size'],65536)
        with self.assertRaisesRegex(BridgeError,'OFFSET_CHANGED'):
            self.append(b'v'*65536,chunk_bytes=65536)
        with self.assertRaisesRegex(BridgeError,'CHUNK_INVALID'):
            self.append(b'v'*65537,offset=65536,chunk_bytes=65536)
        self.assertEqual(self.append(b'v',offset=65536,chunk_bytes=65536),65537)
        self.finish(65537)

    def setUp(self):
        self.f=fixtures.DailyServiceTests();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.root=Path(self.f.tmp.name)
        self.f.path=self.root/'.local/state.sqlite3'
        Store(self.f.path);migrate(self.f.path)
        self.f.store=DailyStore(self.f.path)
        self.f.service=DailyService(self.f.store,self.f.catalog,app_id='app',tenant_key='tenant')
        self.backup=migrate_video_results(self.root)
        self.results=DailyVideoResults(self.f.store)
        self.job,self.topic,self.permit=video_record(self.f)
        self.uploads=[]

    def row(self,sql,args=()):return self.f.row(sql,args)

    def result(self):return self.row('SELECT * FROM daily_video_results WHERE task_id=?',(self.job['id'],))

    def card_text(self):
        with closing(self.f.store.connect()) as c:
            topic=self.f.store.topic(c,self.topic['id'],self.topic['scope'])
            card=dict(c.execute('SELECT * FROM daily_cards WHERE session_id=? ORDER BY rowid DESC LIMIT 1',
                                (topic['id'],)).fetchone())
            return encoded(self.f.service.render(c,topic,card))

    def begin(self,declared_size=None,**changes):
        fields=dict(task_id=self.job['id'],lease=self.job['lease'],document_id='doc-1',tab_id=17,
                    permit=self.permit,question_id='message-101',answer_id='message-102',declared_size=declared_size)
        fields.update(changes)
        self.transfer=self.results.begin(**fields)
        return self.transfer

    def append(self,payload=b'synthetic video result',offset=0,**changes):
        fields=dict(task_id=self.job['id'],lease=self.job['lease'],document_id='doc-1',tab_id=17,
                    transfer_id=self.transfer,offset=offset,data=base64.b64encode(payload).decode('ascii'))
        fields.update(changes)
        return self.results.append(**fields)

    def finish(self,size):
        return self.results.finish(self.job['id'],self.job['lease'],'doc-1',17,self.transfer,size)

    def ready(self):
        self.begin();size=self.append();self.mid=self.finish(size)
        DailyExecution(self.f.store).cleaned(self.job['id'],tab_id=17,document_id='doc-1')
        return self.mid

    def upload_video(self,source,name):
        # This independent connection can acquire a write transaction during
        # upload: the network call must not hold the SQLite transaction.
        with self.f.store.transaction(timeout_ms=0):pass
        chunks=[]
        while part:=source.read(8192):chunks.append(part)
        self.uploads.append((name,b''.join(chunks)))
        return 'file_synthetic_video'

    def test_backup_additive_migration_preserves_daily2_and_is_idempotent(self):
        with closing(sqlite3.connect(self.backup)) as c:
            self.assertIsNone(c.execute("SELECT 1 FROM sqlite_master WHERE name='daily_video_results'").fetchone())
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='daily_schema'").fetchone()[0],'2')
        self.assertIsNone(migrate_video_results(self.root))
        self.assertEqual(self.row("SELECT value FROM meta WHERE key='daily_schema'")['value'],'2')

    def test_migration_rejects_gateway_or_browser_ownership(self):
        for name in ('gateway','browser-executor'):
            with ProcessLock(self.root/('.local/'+name+'.lock')):
                with self.assertRaises(BridgeError):migrate_video_results(self.root)

    def test_record_precedes_file_creation_and_survives_creation_failure(self):
        with patch.object(self.results,'_path',side_effect=OSError('synthetic disk failure')):
            with self.assertRaises(OSError):self.begin()
        self.assertEqual(self.row('SELECT phase,answer_id FROM daily_jobs')['phase'],'GENERATED')
        self.assertEqual(self.row('SELECT phase,answer_id FROM daily_jobs')['answer_id'],'message-102')
        self.f.store.recover_execution()
        self.results.recover()
        self.assertEqual(self.row('SELECT state FROM tasks')['state'],'NEEDS_REVIEW')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertIsNone(self.f.store.claim())
        self.results.cleanup()
        self.assertEqual(self.result()['state'],'CLEANED')

    def test_binding_lease_document_permit_and_answer_must_match(self):
        for fields in ({'lease':'e'*32},{'task_id':'e'*32},{'document_id':'different'},
                       {'tab_id':18},{'permit':'e'*32},{'question_id':'message-999'},
                       {'answer_id':'message-101'},{'declared_size':True}):
            with self.subTest(fields=fields),self.assertRaises(BridgeError):self.begin(**fields)
        self.assertIsNone(self.result())

    def test_plain_model_and_unbound_reference_inputs_cannot_enter_video_result(self):
        original=json.loads(self.row('SELECT snapshot FROM tasks')['snapshot'])
        for modified in ({**original,'model':{'id':'GPT-5.4-Nano'}},{**original,'files':[{'name':'ref'}]}):
            with self.f.store.transaction() as c:c.execute('UPDATE tasks SET snapshot=?',(encoded(modified),))
            with self.assertRaisesRegex(BridgeError,'DAILY_VIDEO_TASK_REQUIRED'):self.begin()

    def test_empty_incomplete_invalid_size_or_repeated_chunks_do_not_finish(self):
        for invalid in (0,-1,True,3.0,'3',NATIVE_MAX_EXACT_INTEGER+1):
            with self.assertRaises(BridgeError):self.begin(invalid)
        self.begin(5)
        with self.assertRaises(BridgeError):self.finish(0)
        self.append(b'ab')
        for value in (1,3):
            with self.assertRaises(BridgeError):self.append(b'c',offset=value)
        with self.assertRaises(BridgeError):self.append(b'x'*16385,offset=2)
        with self.assertRaises(BridgeError):self.append(b'',offset=2,data='!')
        with self.assertRaises(BridgeError):self.finish(2)
        with self.assertRaises(BridgeError):self.append(b'1234',offset=2)
        self.append(b'cde',offset=2)
        self.finish(5)
        with self.assertRaises(BridgeError):self.finish(5)

    def test_large_output_without_declared_length_streams_past_old_limit_and_uploads_once(self):
        self.begin()
        block=b'v'*16384
        target=30_000_017
        size=0
        # Actual sequential disk writes, no sparse file and no content digest.
        while size < target:size=self.append(block[:min(len(block),target-size)],offset=size)
        self.assertEqual(self.results._path(self.transfer).stat().st_size,target)
        self.mid=self.finish(size)
        calls=[]
        class Stream:
            def upload_video(_,source,name):
                count=0
                while chunk:=source.read(8192):count+=len(chunk)
                calls.append((count,name));return 'file_large_result'
        self.results.upload_once(Stream());self.results.upload_once(Stream())
        self.assertEqual(calls,[(target,'Poe-'+self.job['id'][:12]+'.mp4')])
        self.assertEqual(self.result()['state'],'STAGED')
        self.assertEqual(json.loads(self.row('SELECT result FROM tasks')['result'])['bytes'],target)

    def test_large_declared_length_keeps_length_requirement_across_reopen(self):
        self.begin(30_000_017)
        self.append(b'abc')
        with self.assertRaisesRegex(BridgeError,'INCOMPLETE'):self.finish(3)
        # A new object reopens the unchanged schema and preserves this record.
        reopened=DailyVideoResults(self.f.store)
        self.assertTrue(reopened.enabled)
        self.assertEqual(self.result()['declared_size'],30_000_017)
        self.assertEqual(self.result()['size'],3)

    def test_partial_disk_write_cannot_finish_or_repeat_the_same_bytes(self):
        self.begin()
        original=self.results._open
        @contextmanager
        def short_write(row,**kwargs):
            with original(row,**kwargs) as stream:
                class Partial:
                    def write(_,chunk):return stream.write(chunk[:1])
                yield Partial()
        with patch.object(self.results,'_open',short_write):
            with self.assertRaisesRegex(BridgeError,'WRITE_INCOMPLETE'):self.append(b'abc')
        self.assertEqual(self.result()['size'],0)
        self.assertEqual(self.results._path(self.transfer).stat().st_size,1)
        with self.assertRaisesRegex(BridgeError,'SIZE_CHANGED'):self.append(b'abc')
        with self.assertRaisesRegex(BridgeError,'INCOMPLETE'):self.finish(1)

    def test_post_write_storage_failure_does_not_append_or_truncate_again(self):
        self.begin()
        original=self.f.store.transaction
        @contextmanager
        def lost_commit(*args,**kwargs):
            with original(*args,**kwargs) as c:
                yield c
                raise RuntimeError('synthetic commit failure')
        with patch.object(self.f.store,'transaction',lost_commit):
            with self.assertRaises(RuntimeError):self.append(b'abc')
        self.assertEqual(self.result()['size'],0)
        with self.assertRaisesRegex(BridgeError,'SIZE_CHANGED'):self.append(b'abc')
        self.assertEqual(self.results._path(self.transfer).read_bytes(),b'abc')

    def test_reparse_and_hardlinked_result_are_rejected(self):
        self.begin()
        with patch('bridge.daily_video_results._linked',return_value=True):
            with self.assertRaisesRegex(BridgeError,'STORAGE_INVALID'):self.append(b'a')
        alias=self.root/'hardlink.bin'
        os.link(self.results._path(self.transfer),alias)
        with self.assertRaisesRegex(BridgeError,'STORAGE_INVALID'):self.append(b'a')

    def test_ready_result_unique_file_reply_routing_and_cleanup(self):
        self.ready();self.f.deliver()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'WAITING_FILE')
        self.results.upload_once(self);self.results.upload_once(self)
        self.assertEqual(len(self.uploads),1)
        row=self.row('SELECT * FROM daily_outbox WHERE id=?',(self.mid,))
        self.assertEqual((row['thread_id'],row['reply_to']),(self.topic['thread_id'],self.topic['root_id']))
        self.assertEqual(row['msg_type'],'file')
        self.results.cleanup()
        self.assertTrue(self.results._path(self.transfer).is_file())
        self.f.deliver();self.results.cleanup();self.results.cleanup()
        self.assertEqual(self.result()['state'],'CLEANED')
        self.assertIsNone(self.result()['local_ref'])
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'SENT')
        self.assertFalse(self.results._path(self.transfer).exists())

    def test_file_pending_blocks_only_same_topic_and_other_member_can_continue(self):
        self.ready()
        # Use an existing queued snapshot to model a follow-up frozen before
        # this result completed; new Omni intake remains deliberately closed.
        with self.f.store.transaction() as c:
            old=self.f.store.task(self.job['id'])
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES('later',?,'QUEUED',?,0)",
                      (old['scope'],old['snapshot']))
            c.execute("INSERT INTO daily_jobs(task_id,session_id,batch_id,phase) VALUES('later',?,?,'QUEUED')",
                      (self.topic['id'],self.row('SELECT batch_id FROM daily_jobs')['batch_id']))
        self.assertIsNone(self.f.store.claim())
        bob=self.f.start('bob')
        claimed=self.f.store.claim()
        self.assertEqual(claimed['snapshot']['user_id'],'bob')
        self.assertEqual(claimed['snapshot']['session_id'],bob['id'])

    def test_upload_uncertainty_preserves_generation_and_no_reupload(self):
        self.ready()
        class Failed:
            def upload_video(_,source,name):raise TimeoutError('synthetic upload response lost')
        self.results.upload_once(Failed());self.results.upload_once(self)
        self.assertEqual(self.result()['state'],'UNKNOWN')
        self.assertEqual(self.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.uploads,[])
        self.results.cleanup();self.assertTrue(self.results._path(self.transfer).is_file())
        self.assertIn('视频文件回传待核对',self.card_text())
        self.assertNotIn('飞书上传接口已拒收',self.card_text())

    def check_platform_rejection(self,code):
        self.ready()
        calls=[]
        def create(request):
            calls.append(request)
            return SimpleNamespace(code=code,success=lambda:False,data=None)
        client=SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=SimpleNamespace(create=create))))
        self.results.upload_once(ThreadTransport(client));self.results.upload_once(ThreadTransport(client))
        self.results.recover()
        self.results.cleanup()
        self.assertEqual(len(calls),1)
        self.assertEqual(self.result()['state'],'REJECTED')
        self.assertEqual(self.result()['error_code'],'FEISHU_FILE_UPLOAD_FAILED_'+str(code))
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'UNKNOWN')
        self.assertTrue(self.results._path(self.transfer).is_file())
        message=self.row("SELECT content FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE d.purpose='execution_error'")['content']
        card=self.card_text()
        self.assertIn('原文件已保留',card);self.assertIn('文件未回传',card)
        self.assertIn('FEISHU_FILE_UPLOAD_FAILED_'+str(code),card)
        for misleading in ('上一题已完成','正在准备文件回传','视频文件回传待核对'):
            self.assertNotIn(misleading,card)
        return message,card

    def test_platform_size_rejection_is_explicit_and_keeps_file_without_retry(self):
        message,card=self.check_platform_rejection(234006)
        self.assertIn('飞书上传接口拒收文件',message);self.assertIn('30MB',message)
        self.assertIn('30MB',card)
        self.assertNotIn('FEISHU_FILE_UPLOAD_FAILED_234006',self.row('SELECT result FROM tasks')['result'])

    def test_other_platform_rejection_is_distinct_from_unknown_delivery(self):
        message,card=self.check_platform_rejection(234005)
        self.assertIn('飞书已拒绝文件上传',message)
        self.assertIn('飞书上传接口已拒收',card)
        self.assertNotIn('30MB',card)

    def permission_rejection(self):
        self.check_platform_rejection(99991672)
        self.f.deliver()

    def test_permission_recovery_check_is_read_only_then_one_original_file_resumes_after_receipt(self):
        self.permission_rejection()
        before_task=self.row('SELECT * FROM tasks');before_job=self.row('SELECT * FROM daily_jobs')
        before_result=self.result();before_outbox=self.row('SELECT * FROM outbox WHERE id=?',(self.mid,))
        before_backups=list((self.root/'.local/backups').iterdir())
        for _ in range(2):
            check=retry_permission_rejected_upload(self.f.store,self.job['id'])
            self.assertFalse(check['applied']);self.assertFalse(check['poe_submission'])
            self.assertEqual(check['bytes'],len(b'synthetic video result'))
        self.assertEqual(self.result(),before_result)
        self.assertEqual(self.row('SELECT * FROM outbox WHERE id=?',(self.mid,)),before_outbox)
        self.assertEqual(list((self.root/'.local/backups').iterdir()),before_backups)
        self.assertIsNone(self.row("SELECT * FROM review_audit WHERE object_type='video_upload'"))
        result=retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        self.assertTrue(result['applied']);self.assertTrue(Path(result['backup']).is_file())
        with sqlite3.connect(result['backup']) as c:
            self.assertEqual(c.execute('SELECT state FROM daily_video_results').fetchone()[0],'REJECTED')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        audit=self.row("SELECT * FROM review_audit WHERE object_type='video_upload'")
        self.assertEqual(audit['previous_state'],'REJECTED:FEISHU_FILE_UPLOAD_FAILED_99991672')
        with self.assertRaises(BridgeError):retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        self.results.upload_once(self);self.results.upload_once(self);self.f.deliver();self.results.cleanup()
        self.assertEqual(self.result()['state'],'CLEANED');self.assertEqual(len(self.uploads),1)
        self.assertEqual(self.uploads[0][1],b'synthetic video result')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'SENT')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.assertEqual(self.row('SELECT * FROM tasks'),before_task);self.assertEqual(self.row('SELECT * FROM daily_jobs'),before_job)
        self.assertIsNone(self.f.store.claim())
        with self.assertRaises(BridgeError):retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)

    def test_recovery_refuses_uncertain_uploads_keys_routes_states_and_changed_files(self):
        self.permission_rejection()
        changes=[('daily_video_results','state','UNKNOWN'),('daily_video_results','error_code','FEISHU_FILE_UPLOAD_FAILED_234006'),
            ('daily_video_results','file_key','file_already_uploaded'),('daily_video_results','size',1),
            ('daily_video_results','declared_size',1),('daily_video_results','local_ref','a'*32),
            ('daily_video_results','outbox_id',None),('tasks','state','NEEDS_REVIEW'),('tasks','snapshot','broken'),
            ('tasks','result','{}'),('daily_jobs','phase','SUBMITTED'),('daily_jobs','question_id','message-999'),
            ('daily_jobs','answer_id','message-999'),('daily_jobs','submission_id',None),
            ('daily_sessions','state','ACTIVE'),('daily_sessions','parameters','{}'),('daily_sessions','user_id','bob'),('daily_sessions','root_id','other'),
            ('daily_outbox','thread_id','other'),('daily_outbox','reply_to','other'),('daily_outbox','reply_in_thread',0),
            ('daily_outbox','platform_message_id','om_existing'),('daily_outbox','msg_type','text'),
            ('outbox','state','SENDING'),('outbox','error_code','FEISHU_DELIVERY_UNCERTAIN'),
            ('outbox','content','{"file_key":"file_exists"}'),('daily_executor','clean',0)]
        for table,column,value in changes:
            key='task_id' if table in ('daily_video_results','daily_jobs') else 'id'
            record_id=self.job['id'] if table in ('tasks','daily_video_results','daily_jobs') else self.topic['id'] if table=='daily_sessions' else 1 if table=='daily_executor' else self.mid
            sql='SELECT '+column+' FROM '+table+' WHERE '+key+'=?'
            original=self.row(sql,(record_id,))[column]
            with self.f.store.transaction() as c:c.execute('UPDATE '+table+' SET '+column+'=? WHERE '+key+'=?',(value,record_id))
            try:
                with self.subTest(table=table,column=column),self.assertRaises(BridgeError):
                    retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
            finally:
                with self.f.store.transaction() as c:c.execute('UPDATE '+table+' SET '+column+'=? WHERE '+key+'=?',(original,record_id))
        path=self.results._path(self.transfer);data=path.read_bytes();path.unlink()
        with self.assertRaises(FileNotFoundError):retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        path.write_bytes(data)
        self.assertEqual(self.result()['state'],'REJECTED')
        self.assertIsNone(self.row("SELECT * FROM review_audit WHERE object_type='video_upload'"))

    def test_permission_recovery_requires_both_idle_locks_and_no_other_unknown_in_topic(self):
        self.permission_rejection()
        for name in ('gateway','browser-executor'):
            with ProcessLock(self.root/('.local/'+name+'.lock')):
                with self.assertRaises(BridgeError):retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        with self.f.store.transaction() as c:
            other=self.f.store.emit_daily(c,'unrelated-review',self.topic,'unconfirmed receipt')
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(other,))
        with self.assertRaisesRegex(BridgeError,'DAILY_VIDEO_RETRY_TOPIC_UNRESOLVED'):
            retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)

    def test_recovery_failure_rolls_back_audit_and_rearm_together(self):
        self.permission_rejection()
        with self.f.store.transaction() as c:
            c.execute("CREATE TRIGGER fail_rearm BEFORE UPDATE OF state ON outbox WHEN NEW.state='WAITING_FILE' "
                      "BEGIN SELECT RAISE(ABORT,'simulated commit failure'); END")
        with self.assertRaises(sqlite3.IntegrityError):retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        self.assertEqual(self.result()['state'],'REJECTED')
        self.assertIsNone(self.row("SELECT * FROM review_audit WHERE object_type='video_upload'"))
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'UNKNOWN')

    def test_second_permission_rejection_does_not_enable_a_third_upload(self):
        self.permission_rejection();retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        calls=[]
        def rejected(source,name):calls.append(name);raise BridgeError('FEISHU_FILE_UPLOAD_FAILED_99991672')
        transport=SimpleNamespace(upload_video=rejected)
        self.results.upload_once(transport);self.results.upload_once(transport);self.results.recover();self.results.cleanup()
        self.f.deliver()
        with self.assertRaisesRegex(BridgeError,'DAILY_VIDEO_RETRY_ALREADY_USED'):
            retry_permission_rejected_upload(self.f.store,self.job['id'],apply=True)
        self.assertEqual(len(calls),1);self.assertTrue(self.results._path(self.transfer).is_file())

    def test_recovery_cli_defaults_to_check_and_requires_explicit_apply(self):
        from bridge.daily_entry import main
        self.permission_rejection()
        command=['review','retry-video-upload','--task-id',self.job['id']]
        with patch('bridge.daily_entry.DailyStore',return_value=self.f.store):
            with redirect_stdout(io.StringIO()) as out:self.assertEqual(main(command),0)
            self.assertFalse(json.loads(out.getvalue())['applied'])
            self.assertEqual(self.result()['state'],'REJECTED')
            with redirect_stdout(io.StringIO()) as out:self.assertEqual(main(command+['--apply']),0)
            self.assertTrue(json.loads(out.getvalue())['applied'])
            self.assertEqual(self.result()['state'],'READY')

    def test_file_key_and_outbox_commit_together_and_crash_never_reuploads(self):
        self.ready()
        original=self.f.store.transaction
        @contextmanager
        def lost_commit(*args,**kwargs):
            with original(*args,**kwargs) as c:
                yield c
                if c.execute("SELECT 1 FROM daily_video_results WHERE state='STAGED'").fetchone():
                    raise RuntimeError('synthetic crash after file_key response')
        with patch.object(self.f.store,'transaction',lost_commit):
            with self.assertRaises(RuntimeError):self.results.upload_once(self)
        self.assertEqual(len(self.uploads),1)
        self.assertEqual(self.result()['state'],'UPLOADING')
        self.assertIsNone(self.result()['file_key'])
        reopened=DailyVideoResults(self.f.store);reopened.recover();reopened.upload_once(self)
        self.assertEqual(len(self.uploads),1)
        self.assertEqual(self.result()['state'],'UNKNOWN')
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'UNKNOWN')

    def test_receipt_failure_is_not_another_upload_or_generation(self):
        self.ready();self.f.deliver();self.results.upload_once(self)
        item=self.f.store.claim_delivery()
        self.assertEqual(item['id'],self.mid)
        self.f.store.delivery_failed(item,'FEISHU_DELIVERY_UNCERTAIN')
        self.f.store.recover_execution();self.results.recover();self.results.upload_once(self)
        self.assertEqual(len(self.uploads),1)
        self.assertIsNone(self.f.store.claim_delivery())
        self.assertEqual(self.row('SELECT state FROM tasks')['state'],'SUCCEEDED')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')

    def test_interrupted_send_is_unknown_and_original_topic_is_paused(self):
        self.ready();self.f.deliver();self.results.upload_once(self)
        self.f.store.claim_delivery();self.f.store.recover_delivery()
        self.assertEqual(self.row('SELECT state FROM outbox WHERE id=?',(self.mid,))['state'],'UNKNOWN')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.results.upload_once(self);self.assertEqual(len(self.uploads),1)

    def uncertain_reply(self):
        self.ready();self.f.deliver();self.results.upload_once(self)
        item=self.f.store.claim_delivery()
        self.f.store.delivery_failed(item,'FEISHU_DELIVERY_UNCERTAIN')
        msg=SimpleNamespace(message_id='om_verified_file',chat_id=item['chat_id'],msg_type='file',deleted=False,
            thread_id=item['thread_id'],root_id=self.topic['root_id'],parent_id=item['reply_to'],upper_message_id=None,
            sender=SimpleNamespace(sender_type='app',id_type='app_id',id='app',tenant_key='tenant'),
            body=SimpleNamespace(content=item['content']))
        return item, SimpleNamespace(code=0,success=lambda:True,data=SimpleNamespace(items=[msg]))

    def confirm(self,item,response):
        return confirm_delivery(self.f.store,item['id'],'om_verified_file',fetch_message=lambda _:response,
                                receipt_handler=self.f.service.delivered_receipt)

    def test_exact_confirmed_file_receipt_resumes_only_delivery_pause(self):
        item,response=self.uncertain_reply()
        self.assertTrue(self.confirm(item,response)['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.assertTrue(self.confirm(item,response)['already_confirmed'])
        self.results.cleanup();self.assertEqual(self.result()['state'],'CLEANED')
        self.assertEqual(len(self.uploads),1)

    def test_confirmed_file_cannot_unlock_a_topic_with_unknown_submission(self):
        item,response=self.uncertain_reply()
        with self.f.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES('uncertain',?,'NEEDS_REVIEW','{}',0)",
                      (self.topic['scope'],))
            c.execute("INSERT INTO daily_jobs(task_id,session_id,batch_id,phase) VALUES('uncertain',?,?,'INTENT')",
                      (self.topic['id'],self.row('SELECT batch_id FROM daily_jobs')['batch_id']))
        self.assertTrue(self.confirm(item,response)['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')

    def test_receipt_before_page_cleanup_resumes_after_safe_cleanup_even_if_file_removed(self):
        item,response=self.uncertain_reply()
        with self.f.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=0')
        self.assertTrue(self.confirm(item,response)['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        self.results.cleanup();self.assertEqual(self.result()['state'],'CLEANED')
        DailyExecution(self.f.store).cleaned(self.job['id'],tab_id=17,document_id='doc-1')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.assertEqual(self.result()['delivery_paused'],0)
        self.assertTrue(self.confirm(item,response)['already_confirmed'])
        self.assertEqual(len(self.uploads),1)

    def test_late_page_cleanup_does_not_resume_with_another_unknown_outbox(self):
        item,response=self.uncertain_reply()
        with self.f.store.transaction() as c:
            c.execute('UPDATE daily_executor SET clean=0')
            notice=self.f.store.emit_daily(c,'independent-unknown',self.topic,'synthetic')
            c.execute("UPDATE outbox SET state='UNKNOWN' WHERE id=?",(notice,))
        self.assertTrue(self.confirm(item,response)['ok'])
        DailyExecution(self.f.store).cleaned(self.job['id'],tab_id=17,document_id='doc-1')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')

    def test_page_cleanup_interleaved_with_file_cleanup_resumes_once(self):
        item,response=self.uncertain_reply()
        with self.f.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=0')
        self.assertTrue(self.confirm(item,response)['ok'])
        # Gateway committed CLEANING, but unlink/CLEANED have not happened yet.
        with self.f.store.transaction() as c:c.execute("UPDATE daily_video_results SET state='CLEANING'")
        DailyExecution(self.f.store).cleaned(self.job['id'],tab_id=17,document_id='doc-1')
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.results.cleanup()
        DailyExecution(self.f.store).cleaned(self.job['id'],tab_id=17,document_id='doc-1')
        self.assertEqual(self.result()['state'],'CLEANED')
        self.assertEqual(self.result()['delivery_paused'],0)
        self.assertEqual(len(self.uploads),1)

    def test_get_message_file_name_is_normalized_but_other_fields_remain_unknown(self):
        item,response=self.uncertain_reply()
        response.data.items[0].body.content=encoded({'file_key':'file_synthetic_video','file_name':'Poe-result.mp4','url':'https://example.invalid'})
        self.assertFalse(self.confirm(item,response)['ok'])
        response.data.items[0].body.content=encoded({'file_key':'other','file_name':'Poe-result.mp4'})
        self.assertFalse(self.confirm(item,response)['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'REVIEW')
        response.data.items[0].body.content=encoded({'file_key':'file_synthetic_video','file_name':'Poe-result.mp4'})
        result=self.confirm(item,response)
        self.assertTrue(result['ok'])
        self.assertEqual(self.row('SELECT state FROM daily_sessions')['state'],'ACTIVE')
        self.assertEqual(len(self.uploads),1)

    def test_idle_stop_refuses_in_progress_upload_and_blocks_new_upload_start(self):
        import time
        self.ready()
        with self.f.store.transaction() as c:
            c.execute("INSERT INTO runtime_health VALUES('daily_gateway',?)",(encoded(
                {'mode':'daily','state':'RUNNING','heartbeat':time.time(),'run_id':'a'*32}),))
            c.execute("UPDATE daily_video_results SET state='UPLOADING'")
        with self.assertRaisesRegex(BridgeError,'DAILY_SERVICE_BUSY'):request_stop(self.f.store)
        with self.f.store.transaction() as c:c.execute("UPDATE daily_video_results SET state='READY'")
        self.assertEqual(request_stop(self.f.store)['code'],'DAILY_SERVICE_STOP_REQUESTED')
        self.results.upload_once(self)
        self.assertEqual(self.uploads,[])
        self.assertEqual(self.result()['state'],'READY')

    def test_card_does_not_claim_file_delivered_before_actual_receipt(self):
        self.ready()
        self.assertIn('视频已生成，正在准备文件回传。',self.card_text())
        self.assertNotIn('上一题已完成。',self.card_text())

    def test_text_answer_cannot_complete_a_video_task(self):
        with self.assertRaisesRegex(BridgeError,'FILE_RESULT_REQUIRED'):
            DailyExecution(self.f.store).complete(self.job['id'],self.job['lease'],'doc-1',17,self.permit,
                                                 'message-101','message-102','a link is not the file')

    def test_queue_waits_for_reference_download_and_preserves_question_and_draft(self):
        with self.f.store.transaction() as c:
            topic=self.f.store.topic(c,self.topic['id'],self.topic['scope'])
            batch=dict(c.execute('SELECT * FROM daily_batches').fetchone())
            c.execute("UPDATE daily_batches SET state='OPEN',task_id=NULL WHERE id=?",(batch['id'],))
            c.execute("INSERT INTO daily_files(id,batch_id,app_id,source_message_id,resource_key,resource_type,name,mime,state,created) "
                      "VALUES('ref',?,'app','om_ref','file_ref','file','original.bin','', 'PENDING',0)",(batch['id'],))
            batch=dict(c.execute('SELECT * FROM daily_batches WHERE id=?',(batch['id'],)).fetchone())
            with self.assertRaisesRegex(BridgeError,'FILES_NOT_READY'):
                self.f.store.queue(c,topic,batch)
            self.assertEqual(c.execute('SELECT question FROM daily_batches').fetchone()[0],'first')
            self.assertEqual(c.execute('SELECT state FROM daily_files').fetchone()[0],'PENDING')
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0],1)

    def test_generation_remains_blocked_before_intent_and_preserves_existing_record(self):
        with self.f.store.transaction() as c:
            c.execute("UPDATE daily_jobs SET phase='PREPARED',submission_id=NULL")
        with self.assertRaisesRegex(BridgeError,'VIDEO_CAPABILITY_NOT_READY'):
            DailyExecution(self.f.store).intent(self.job['id'],self.job['lease'],'doc-1',17)
        self.assertIsNone(self.row('SELECT submission_id FROM daily_jobs')['submission_id'])

    def test_sdk_streams_handle_and_file_reply_requires_native_topic(self):
        requests=[]
        def create(req):
            requests.append(req)
            self.assertIs(req.request_body.file,source)
            self.assertEqual(req.request_body.file_type,'stream')
            return SimpleNamespace(code=0,success=lambda:True,data=SimpleNamespace(file_key='file_synthetic'))
        client=SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=SimpleNamespace(create=create))))
        source=io.BytesIO(b'synthetic')
        self.assertEqual(ThreadTransport(client).upload_video(source,'Poe-'+'a'*12+'.mp4'),'file_synthetic')
        item={'id':'unique','reply_to':'om_root','reply_in_thread':True,'msg_type':'file','content':'{"file_key":"file_synthetic"}'}
        request=build_reply_request(item)
        self.assertTrue(request.request_body.reply_in_thread)
        self.assertEqual(request.request_body.uuid,'unique')
        for invalid in ({}, {'file_key':'file_key','url':'https://example.com'}, {'file_key':'../path'}):
            with self.assertRaises(BridgeError):build_reply_request({**item,'content':json.dumps(invalid)})
        with self.assertRaises(BridgeError):build_reply_request({**item,'reply_in_thread':False})

    def test_real_sdk_multipart_reads_disk_in_bounded_chunks(self):
        from lark_oapi.api.im.v1.resource.file import File
        class Bounded(io.BufferedReader):
            def read(source,n=-1):
                self.assertGreater(n,0)
                self.assertLessEqual(n,8192)
                reads.append(n)
                return super(Bounded,source).read(n)
        path=self.root/'synthetic-output.bin';path.write_bytes(b'v'*65536)
        reads=[]
        def execute(config,request,option):
            count=0
            while data:=request.body.read(4096):count+=len(data)
            self.assertGreater(count,65536)
            return SimpleNamespace(content=b'{"code":0,"data":{"file_key":"file_sdk_result"}}')
        client=SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=File(None))))
        with Bounded(io.FileIO(path,'r')) as source, patch('lark_oapi.api.im.v1.resource.file.verify'), \
                patch('lark_oapi.api.im.v1.resource.file.Transport.execute',side_effect=execute):
            self.assertEqual(ThreadTransport(client).upload_video(source,'Poe-'+'a'*12+'.mp4'),'file_sdk_result')
        self.assertGreater(len(reads),5)

    def test_sdk_never_exposes_unbounded_or_untyped_platform_error(self):
        for code in (True,'234006',-1,10**9,'secret\n'*10000):
            client=SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=SimpleNamespace(
                create=lambda request:SimpleNamespace(code=code,success=lambda:False,data=None)))))
            with self.assertRaises(BridgeError) as raised:
                ThreadTransport(client).upload_video(io.BytesIO(b'x'),'Poe-'+'a'*12+'.mp4')
            self.assertEqual(raised.exception.code,'FEISHU_FILE_UPLOAD_FAILED')


if __name__=='__main__':unittest.main()
