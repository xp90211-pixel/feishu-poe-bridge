import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import unittest

from bridge.attachment_host_session import AttachmentHostSession
from bridge.native_protocol import read_message, write_message
from test_attachment_upload_intent import IntentFixture, request_for

ROOT=Path(__file__).resolve().parents[1]


class AttachmentUploadIntentProcessTests(IntentFixture):
    def spawn(self, command, *, text=False):
        proc=subprocess.Popen(command,cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,
            text=text,encoding='utf-8' if text else None,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        def cleanup():
            if proc.poll() is None: proc.kill()
            proc.wait(timeout=8)
            for stream in (proc.stdin,proc.stdout,proc.stderr):
                if stream and not stream.closed: stream.close()
        self.addCleanup(cleanup);return proc

    def read(self, proc, *, text=False):
        result=queue.Queue()
        def receive():
            try:
                if text:
                    line=proc.stdout.readline()
                    if not line:
                        proc.wait(timeout=8)
                        raise RuntimeError('Synthetic Node stdout closed: '+proc.stderr.read()[:3000])
                    result.put(json.loads(line))
                else: result.put(read_message(proc.stdout))
            except Exception as exc: result.put(exc)
        worker=threading.Thread(target=receive,daemon=True);worker.start()
        try: value=result.get(timeout=12)
        except queue.Empty:
            proc.kill();proc.wait(timeout=8);raise
        finally: worker.join(timeout=2)
        if isinstance(value,Exception): raise value
        return value

    def child(self, *, marked=True):
        if marked: (self.root/'.local/attachment-upload-intent-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_UPLOAD_INTENT_ROOT\n')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        return self.spawn([sys.executable,'-X','utf8','-W','error::ResourceWarning',
            str(ROOT/'tests/attachment_upload_intent_process.py'),str(self.root)])

    def transferred_child(self):
        proc=self.child();self.assertEqual(self.read(proc),{'ok':True,'state':'OPEN'})
        write_message(proc.stdin,{'action':'start','job':self.job});offer=self.read(proc)['offer'];frames=[]
        for seq in range(20):
            request={'transfer_id':offer['transfer_id'],'context_id':offer['context_id'],'tab_id':self.job['tab_id'],
                'document_id':self.job['document_id'],'seq':seq}
            write_message(proc.stdin,{'action':'frame','request':request});frame=self.read(proc)['frame'];frames.append(frame)
            if frame['kind']=='end':break
        self.assertEqual(frames[-1]['kind'],'end')
        return proc,offer,frames,request_for(self.job,offer,frames[0]['manifest'])

    def stop_at_commit(self, fault):
        proc,_,_,request=self.transferred_child()
        write_message(proc.stdin,{'action':'intent','request':request,'fault':fault})
        self.assertEqual(self.read(proc),{'checkpoint':fault.upper()})
        # Only this owned synthetic child is terminated. A before-commit kill
        # rolls SQLite back; after-commit kill preserves the selection intent.
        proc.kill();proc.wait(timeout=8);self.assertFalse(proc.stderr.read())
        self.assert_preserved('RUNNING')
        self.assertEqual(len(self.intent_audits()),int(fault=='after_commit'))
        self.assertEqual(self.proof()['phase'],'ATTACHMENT_UPLOAD_INTENT' if fault=='after_commit' else 'ATTACHMENT_BYTES_TRANSFERRED')
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'],1)
        self.reviewed(journal=fault=='after_commit')
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'],0)
        self.assert_review_notice()

    def test_windows_kill_before_commit_rolls_back_intent_and_restart_never_reuploads(self):
        self.stop_at_commit('before_commit')

    def test_windows_kill_after_commit_preserves_intent_and_restart_notifies_once(self):
        self.stop_at_commit('after_commit')

    def test_missing_marker_refuses_child_and_preserves_queued_task(self):
        proc=self.child(marked=False);out,err=proc.communicate(timeout=8)
        self.assertEqual(proc.returncode,2);self.assertEqual(out,b'');self.assertEqual(err,b'')
        self.assert_preserved('QUEUED');self.assertEqual(self.intent_audits(),[])

    @unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
    def test_real_native_frames_node_files_and_dom_feed_committed_intent_then_eof(self):
        proc,offer,frames,_=self.transferred_child()
        node=self.spawn(['node',str(ROOT/'tests/attachment_upload_intent_client.mjs')],text=True)
        node.stdin.write(json.dumps({'offer':offer,'frames':frames,'job':self.job},ensure_ascii=False)+'\n');node.stdin.flush()
        result=self.read(node,text=True)
        self.assertEqual(result['request']['prepared_files'],3);self.assertEqual(result['request']['prepared_bytes'],39814)
        self.assertEqual(result['request']['ui']['code'],'POE_ATTACHMENT_UI_EMPTY')
        write_message(proc.stdin,{'action':'intent','request':result['request'],'fault':'none'})
        receipt=self.read(proc);self.assertEqual(receipt['code'],'ATTACHMENT_UPLOAD_INTENT_RECORDED')
        node.stdin.write(json.dumps(receipt)+'\n');node.stdin.flush()
        self.assertEqual(self.read(node,text=True),{'ok':True,'prepared_files_after_close':0,'buffered_bytes':0,'uploaded':False})
        node.stdin.close();node.wait(timeout=8);self.assertEqual(node.returncode,0);self.assertEqual(node.stderr.read(),'')
        proc.stdin.close();proc.wait(timeout=8);self.assertEqual(proc.returncode,0);self.assertFalse(proc.stderr.read())
        self.reviewed();self.assertEqual(self.proof()['permit'],receipt['intent_id'])

    def browser_lifecycle(self, scenario):
        proc,offer,frames,_=self.transferred_child()
        node=self.spawn(['node',str(ROOT/'tests/attachment_intent_lifecycle_client.mjs')],text=True)
        def send(value):
            node.stdin.write(json.dumps(value,ensure_ascii=False)+'\n');node.stdin.flush()
        send({'offer':offer,'frames':frames,'job':self.job})
        request=self.read(node,text=True)
        self.assertEqual(request['event'],'intent');self.assertEqual(request['prepared_files'],3)
        self.assertEqual(request['request']['prepared_bytes'],39814)
        self.assertEqual(request['request']['ui']['code'],'POE_ATTACHMENT_UI_EMPTY')
        receipt=None
        if scenario!='disconnect_before_commit':
            write_message(proc.stdin,{'action':'intent','request':request['request'],'fault':'none'})
            receipt=self.read(proc);self.assertEqual(receipt['code'],'ATTACHMENT_UPLOAD_INTENT_RECORDED')
        if scenario in ('disconnect_before_commit','lost_committed_receipt'):
            send({'event':'disconnect'})
        else:
            sent=dict(receipt)
            if scenario=='wrong_receipt':sent['context_id']='0'*64
            send({'event':'receipt','receipt':sent})
        result=self.read(node,text=True)
        self.assertEqual(result['event'],'done');self.assertEqual(result['requests'],1)
        self.assertEqual(result['disconnects'],1);self.assertEqual(result['prepared_files_after_close'],0)
        self.assertEqual(result['buffered_bytes'],0);self.assertFalse(result['uploaded'])
        self.assertEqual(result['state'],'RECORDED' if scenario=='success' else 'FAILED')
        self.assertEqual(result['intent_state'],'RECORDED' if scenario=='success' else 'UNKNOWN')
        self.assertEqual(result['code'],{'success':'ATTACHMENT_INTENT_RECORDED_SELECTION_DISABLED',
            'wrong_receipt':'ATTACHMENT_INTENT_RECEIPT_INVALID'}.get(scenario,'ATTACHMENT_INTENT_DISCONNECTED'))
        node.stdin.close();node.wait(timeout=8);self.assertEqual(node.returncode,0);self.assertEqual(node.stderr.read(),'')
        proc.stdin.close();proc.wait(timeout=8);self.assertEqual(proc.returncode,0);self.assertEqual(proc.stderr.read(),b'')
        self.reviewed(journal=receipt is not None)
        if receipt:self.assertEqual(self.proof()['permit'],receipt['intent_id'])
        with AttachmentHostSession(self.repo) as replacement:
            self.assertEqual(replacement.status['recovered_tasks'],0)
        self.assert_review_notice()

    @unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
    def test_browser_coordinator_consumes_actual_committed_receipt_and_releases_files(self):
        self.browser_lifecycle('success')

    @unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
    def test_browser_disconnect_before_intent_commit_leaves_no_journal_or_replay(self):
        self.browser_lifecycle('disconnect_before_commit')

    @unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
    def test_browser_lost_committed_receipt_preserves_unknown_outcome_and_original_notice(self):
        self.browser_lifecycle('lost_committed_receipt')

    @unittest.skipUnless(shutil.which('node') and (ROOT/'node_modules/linkedom').exists(),'Node/linkedom not installed')
    def test_browser_foreign_receipt_rejects_without_releasing_another_intent(self):
        self.browser_lifecycle('wrong_receipt')
