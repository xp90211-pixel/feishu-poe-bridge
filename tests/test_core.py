from concurrent.futures import ThreadPoolExecutor
import io
import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import time
import unittest
from bridge.domain import BridgeError, Catalog, Incoming, Scope
from bridge.store import Store
from bridge.service import Service, work_once
from bridge.attachments import FileInput, inspect_file, inspect_batch
from bridge.native_protocol import MAX_FRAME, read_message, write_message, respond
from bridge.feishu import normalize
from bridge.lock import ProcessLock

ROOT = Path(__file__).resolve().parent.parent

class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = Store(Path(self.tmp.name)/'state.sqlite3')
        self.catalog = Catalog(json.loads((ROOT/'config/bots.example.json').read_text(encoding='utf-8')))
        self.allowed = [{'app_id':a,'tenant_key':t,'user_id':u} for a,t,u in
                        [('app','tenant','alice'),('app','tenant','bob'),('app2','tenant','alice'),('app','tenant2','alice')]]
        self.service = Service(self.store,self.catalog,self.allowed)
        self.alice = Scope('app','tenant','alice','chat-a')
        self.bob = Scope('app','tenant','bob','chat-b')
        self.counter = 0
    def tearDown(self):
        self.tmp.cleanup()
    def send(self, who, text, mid=None, kind='text'):
        self.counter += 1
        return self.service.handle(Incoming(who,mid or str(self.counter),text,kind))
    def snapshot(self, receipt):
        return json.loads(self.store.task(receipt['task_id'])['snapshot'])
    def test_empty_allowlist_denies(self):
        with self.assertRaisesRegex(BridgeError,'ACCESS_DENIED'):
            Service(self.store,self.catalog,[]).handle(Incoming(self.alice,'x','hello'))
    def test_unlisted_user_denied(self):
        with self.assertRaisesRegex(BridgeError,'ACCESS_DENIED'):
            self.send(Scope('app','tenant','mallory','c'),'hello')
    def test_scope_is_tenant_app_user_chat_specific(self):
        scopes = [self.alice,self.bob,Scope('app2','tenant','alice','chat-a'),
                  Scope('app','tenant2','alice','chat-a'),Scope('app','tenant','alice','chat-other')]
        self.assertEqual(len({s.key() for s in scopes}),5)
    def test_bad_scope_rejected(self):
        with self.assertRaisesRegex(BridgeError,'INVALID_SCOPE'):
            Scope('app','','alice','chat').key()
    def test_message_deduplicated(self):
        a = self.send(self.alice,'hello','same')
        b = self.send(self.alice,'hello','same')
        self.assertFalse(a['duplicate']); self.assertTrue(b['duplicate'])
        self.assertEqual(a['task_id'],b['task_id'])
    def test_cross_scope_message_id_rejected(self):
        self.send(self.alice,'hello','same')
        with self.assertRaisesRegex(BridgeError,'MESSAGE_SCOPE_CONFLICT'):
            self.send(self.bob,'hello','same')
    def test_message_ids_are_app_scoped(self):
        a = self.send(self.alice,'hello','same')
        b = self.send(Scope('app2','tenant','alice','c'),'hello','same')
        self.assertNotEqual(a['task_id'],b['task_id'])
    def test_duplicate_command_does_not_rotate_session(self):
        self.send(self.alice,'/new','n')
        before = self.send(self.alice,'one')
        self.send(self.alice,'/new','n')
        after = self.send(self.alice,'two')
        self.assertEqual(self.snapshot(before)['session_id'],self.snapshot(after)['session_id'])
    def test_model_settings_isolated_and_snapshot_immutable(self):
        self.send(self.alice,'/set response_style "short"')
        a = self.send(self.alice,'alice')
        self.send(self.alice,'/bot mock-b')
        self.send(self.alice,'/set response_style "detailed"')
        b = self.send(self.bob,'bob')
        snap = self.snapshot(a)
        self.assertEqual(snap['bot']['id'],'mock-a')
        self.assertEqual(snap['settings']['response_style'],'short')
        self.assertEqual(self.snapshot(b)['settings'],{})
        self.assertEqual(self.snapshot(b)['reply_chat_id'],'chat-b')
    def test_bot_switch_creates_new_session(self):
        a = self.send(self.alice,'one')
        self.send(self.alice,'/bot mock-b')
        b = self.send(self.alice,'two')
        self.assertNotEqual(self.snapshot(a)['session_id'],self.snapshot(b)['session_id'])
    def test_unknown_bot_rejected(self):
        self.assertEqual(self.send(self.alice,'/bot invented')['code'],'BOT_UNAVAILABLE')
    def test_live_adapter_cannot_be_enabled_by_flag(self):
        c=Catalog([{'id':'live','enabled':True,'adapter':'poe-dom'}])
        with self.assertRaisesRegex(BridgeError,'LIVE_ADAPTER_NOT_IMPLEMENTED'):
            c.get('live')
    def test_unsupported_parameter_rejected(self):
        self.assertEqual(self.send(self.alice,'/set temperature 0.2')['code'],'PARAMETER_NOT_SUPPORTED')
    def test_parameter_type_rejected(self):
        self.assertEqual(self.send(self.alice,'/set response_style 42')['code'],'INVALID_PARAMETER_VALUE')
    def test_parameter_invalid_json_rejected(self):
        self.assertEqual(self.send(self.alice,'/set response_style NaN')['code'],'INVALID_JSON_VALUE')
    def test_parameter_enum_rejected(self):
        self.assertEqual(self.send(self.alice,'/set response_style "other"')['code'],'INVALID_PARAMETER_VALUE')
    def test_saved_not_applied(self):
        settings=json.loads(self.send(self.alice,'/settings')['text'])
        self.assertFalse(settings['applied_on_poe'])
    def test_file_not_silently_dropped(self):
        r=self.send(self.alice,'',kind='file')
        self.assertEqual(r['code'],'ATTACHMENTS_NOT_IMPLEMENTED')
        self.assertNotIn('task_id',r)
    def test_user_cannot_cancel_other_user_task(self):
        task=self.send(self.alice,'hello')
        self.assertFalse(self.send(self.bob,'/cancel '+task['task_id'])['ok'])
        self.assertEqual(self.store.task(task['task_id'])['state'],'QUEUED')
    def test_owner_can_cancel_only_queued(self):
        a=self.send(self.alice,'hello')
        self.assertTrue(self.send(self.alice,'/cancel '+a['task_id'])['ok'])
        b=self.send(self.alice,'hello again'); self.store.claim()
        self.assertFalse(self.send(self.alice,'/cancel '+b['task_id'])['ok'])
    def test_status_never_contains_another_user_task(self):
        task=self.send(self.alice,'hello')
        self.assertNotIn(task['task_id'],self.send(self.bob,'/status')['text'])
    def test_pending_quota_across_chats(self):
        for i in range(3):
            self.send(Scope('app','tenant','alice','chat-'+str(i)),'hello')
        self.assertEqual(self.send(self.alice,'one more')['code'],'USER_QUOTA_EXCEEDED')
    def test_quota_not_shared_between_users(self):
        for i in range(3): self.send(self.alice,'hello')
        self.assertIn('task_id',self.send(self.bob,'hello'))
    def test_single_worker_claim_across_connections(self):
        self.send(self.alice,'a'); self.send(self.bob,'b')
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda _:self.store.claim(),range(2)))
        self.assertEqual(sum(x is not None for x in results),1)
    def test_expired_task_requires_review_and_blocks_execution(self):
        a=self.send(self.alice,'a'); self.send(self.bob,'b'); self.store.claim()
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET lease_until=0 WHERE id=?',(a['task_id'],))
        self.assertIsNone(self.store.claim())
        self.assertEqual(self.store.task(a['task_id'])['state'],'NEEDS_REVIEW')
    def test_stale_executor_cannot_finish(self):
        self.send(self.alice,'a'); task=self.store.claim()
        with self.assertRaisesRegex(BridgeError,'STALE_EXECUTOR'):
            self.store.finish(task['id'],'wrong','bad')
    def test_expired_executor_cannot_finish(self):
        self.send(self.alice,'a'); task=self.store.claim()
        with self.store.transaction() as c: c.execute('UPDATE tasks SET lease_until=0')
        with self.assertRaisesRegex(BridgeError,'EXPIRED_EXECUTOR'):
            self.store.finish(task['id'],task['lease'],'late')
    def test_duplicate_finish_rejected(self):
        self.send(self.alice,'a'); task=self.store.claim()
        self.store.finish(task['id'],task['lease'],'ok')
        with self.assertRaisesRegex(BridgeError,'STALE_EXECUTOR'):
            self.store.finish(task['id'],task['lease'],'again')
    def test_results_route_to_original_chat(self):
        a=self.send(self.alice,'alpha'); b=self.send(self.bob,'beta')
        while work_once(self.store): pass
        for task,chat in ((a,'chat-a'),(b,'chat-b')):
            self.assertEqual(self.store.task(task['task_id'])['state'],'SUCCEEDED')
            self.assertEqual(self.snapshot(task)['reply_chat_id'],chat)
        with self.store.transaction() as c:
            rows=c.execute("SELECT chat_id,content FROM outbox WHERE content LIKE '[MOCK%'").fetchall()
        self.assertEqual(len(rows),2)
        self.assertTrue(all(('alpha' in r['content']) == (r['chat_id']=='chat-a') for r in rows))
    def test_outbox_dedup_and_unknown_delivery(self):
        self.send(self.alice,'/help','same'); self.send(self.alice,'/help','same')
        item=self.store.claim_delivery(); self.assertIsNone(self.store.claim_delivery())
        self.store.delivered(item['id'],False,'TIMEOUT')
        self.assertIsNone(self.store.claim_delivery())
    def test_outbox_restart_is_not_blind_retry(self):
        self.send(self.alice,'/help'); item=self.store.claim_delivery(); self.store.recover_delivery()
        with self.store.transaction() as c:
            self.assertEqual(c.execute('SELECT state FROM outbox WHERE id=?',(item['id'],)).fetchone()[0],'DELIVERY_UNKNOWN')
    def test_restart_keeps_queued_snapshot(self):
        a=self.send(self.alice,'persist')
        other=Store(self.store.path)
        self.assertEqual(other.claim()['snapshot']['question'],'persist')
    def test_long_text_rejected(self):
        with self.assertRaisesRegex(BridgeError,'MESSAGE_TOO_LONG'):
            self.send(self.alice,'x'*8001)
    def test_process_lock_blocks_duplicate_gateway(self):
        path=Path(self.tmp.name)/'lock'
        with ProcessLock(path):
            with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
                with ProcessLock(path): pass

class AttachmentTests(unittest.TestCase):
    def test_pdf_precheck(self):
        self.assertEqual(inspect_file(FileInput('a.pdf',b'%PDF-1.7\n%%EOF','application/pdf'),{'application/pdf'}),'application/pdf')
    def test_renamed_executable_rejected(self):
        with self.assertRaisesRegex(BridgeError,'CONTENT_FORMAT_MISMATCH'):
            inspect_file(FileInput('a.pdf',b'MZexe','application/pdf'),{'application/pdf'})
    def test_mime_mismatch_rejected(self):
        with self.assertRaisesRegex(BridgeError,'MIME_MISMATCH'):
            inspect_file(FileInput('a.txt',b'text','application/pdf'),{'text/plain'})
    def test_unsafe_paths_rejected(self):
        for name in ('../a.txt','x\\a.txt','C:a.txt','NUL.txt','a.txt:evil','a\n.txt','a.txt '):
            with self.subTest(name=name),self.assertRaisesRegex(BridgeError,'UNSAFE_FILENAME'):
                inspect_file(FileInput(name,b'text','text/plain'),{'text/plain'})
    def test_unknown_type_rejected(self):
        with self.assertRaisesRegex(BridgeError,'FILE_TYPE_REJECTED'):
            inspect_file(FileInput('a.zip',b'PK','application/zip'),{'application/zip'})
    def test_oversized_file_rejected(self):
        with self.assertRaisesRegex(BridgeError,'FILE_SIZE_REJECTED'):
            inspect_file(FileInput('a.txt',b'12345','text/plain'),{'text/plain'},max_bytes=4)
    def test_bot_local_policy_intersection(self):
        with self.assertRaisesRegex(BridgeError,'FILE_TYPE_REJECTED'):
            inspect_batch([FileInput('a.txt',b'text','text/plain')],set(),{'text/plain'})
    def test_max_count_and_total_size(self):
        f=FileInput('a.txt',b'text','text/plain')
        for kwargs in ({'max_count':1},{'max_total':7}):
            with self.subTest(kwargs=kwargs),self.assertRaisesRegex(BridgeError,'BATCH_SIZE_REJECTED'):
                inspect_batch([f,f],{'text/plain'},{'text/plain'},**kwargs)
    def test_binary_text_rejected(self):
        with self.assertRaisesRegex(BridgeError,'CONTENT_FORMAT_MISMATCH'):
            inspect_file(FileInput('a.txt',b'abc\x00','text/plain'),{'text/plain'})

class NativeTests(unittest.TestCase):
    def test_unicode_roundtrip(self):
        b=io.BytesIO(); write_message(b,{'text':'中文'}); b.seek(0)
        self.assertEqual(read_message(b),{'text':'中文'})
    def test_eof(self):
        self.assertIsNone(read_message(io.BytesIO()))
    def test_truncated_header(self):
        with self.assertRaisesRegex(BridgeError,'TRUNCATED_NATIVE_FRAME'): read_message(io.BytesIO(b'\x01'))
    def test_truncated_body(self):
        with self.assertRaisesRegex(BridgeError,'TRUNCATED_NATIVE_FRAME'): read_message(io.BytesIO(struct.pack('=I',4)+b'{}'))
    def test_oversized_header(self):
        with self.assertRaisesRegex(BridgeError,'NATIVE_FRAME_TOO_LARGE'):
            read_message(io.BytesIO(struct.pack('=I',MAX_FRAME+1)))
    def test_nonobject_json_rejected(self):
        with self.assertRaisesRegex(BridgeError,'INVALID_NATIVE_MESSAGE'):
            read_message(io.BytesIO(struct.pack('=I',2)+b'[]'))
    def test_only_ping_allowed(self):
        with self.assertRaisesRegex(BridgeError,'NATIVE_ACTION_NOT_IMPLEMENTED'):
            respond({'v':1,'action':'send','nonce':'n'})
    def test_no_hidden_extra_payloads(self):
        with self.assertRaisesRegex(BridgeError,'INVALID_NATIVE_MESSAGE'):
            respond({'v':1,'action':'ping','nonce':'n','code':'unsafe'})
    def test_subprocess_host_smoke(self):
        inp=io.BytesIO();write_message(inp,{'v':1,'action':'ping','nonce':'integration-test'})
        proc=subprocess.run([sys.executable,'-m','bridge.native_host'],input=inp.getvalue(),
                            stdout=subprocess.PIPE,stderr=subprocess.PIPE,cwd=ROOT,timeout=10)
        self.assertEqual(proc.returncode,0,proc.stderr)
        self.assertEqual(proc.stderr,b'')
        out=read_message(io.BytesIO(proc.stdout))
        self.assertEqual(out['nonce'],'integration-test');self.assertFalse(out['poe_send_enabled'])

class FeishuNormalizeTests(unittest.TestCase):
    def payload(self):
        return {'header':{'app_id':'app','tenant_key':'tenant','event_type':'im.message.receive_v1'},
                'event':{'sender':{'sender_type':'user','tenant_key':'tenant','sender_id':{'open_id':'alice'}},
                         'message':{'chat_type':'p2p','chat_id':'c','message_id':'m','message_type':'text','content':'{"text":"hello"}'}}}
    def test_text_normalized(self):
        self.assertEqual(normalize(self.payload(),'app').text,'hello')
    def test_other_app_rejected(self):
        self.assertIsNone(normalize(self.payload(),'other'))
    def test_bot_loop_rejected(self):
        p=self.payload();p['event']['sender']['sender_type']='app'
        self.assertIsNone(normalize(p,'app'))
    def test_group_disabled(self):
        p=self.payload();p['event']['message']['chat_type']='group'
        self.assertIsNone(normalize(p,'app'))
    def test_cross_tenant_disabled(self):
        p=self.payload();p['event']['sender']['tenant_key']='external'
        self.assertIsNone(normalize(p,'app'))
    def test_file_preserved_as_unsupported_kind(self):
        p=self.payload();p['event']['message']['message_type']='file'
        self.assertEqual(normalize(p,'app').kind,'file')
    def test_malformed_json_rejected(self):
        p=self.payload();p['event']['message']['content']='not json'
        self.assertIsNone(normalize(p,'app'))

if __name__=='__main__':
    unittest.main()
