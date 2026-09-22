import json
import re
import time

from bridge.attachment_acceptance import FORMAT,AUDIT_TYPE
from bridge.attachment_transfer import canonical
from bridge.domain import BridgeError
from bridge.poe_test import BOT,ENTRY,fingerprint
from test_attachment_runtime import RuntimeFixture
from test_m1 import event


class AcceptanceRuntimeFixture(RuntimeFixture):
    fresh_attachment_topic=True
    def setUp(self):
        super().setUp()
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        manifest=json.loads(draft['manifest'])
        self.case={'format':getattr(self,'case_format',FORMAT),'case_id':'c'*32,'scope':self.policy['scope'],'grant_id':self.policy['grant_id'],
            'policy_sha256':fingerprint(self.policy),'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),
            'expires_at':min(time.time()+600,self.policy['expires_at']),'max_questions':1,
            'purpose':'synthetic gateway admission','question':manifest['question'],
            'files':[{k:file[k] for k in ('name','size','sha256','mime')} for file in manifest['files']],
            'synthetic':True,'stop_on_unknown':True}
        self.case_path=self.root/'.local/attachment-acceptance.json';self.case_path.write_bytes(canonical(self.case))
        self.message_number=0
    def command(self,runtime,text):
        self.message_number+=1
        return runtime.accept(event(text,'alice','acceptance-command-'+str(self.message_number)))
    def batch(self,runtime,*,question=None):
        self.assertTrue(self.command(runtime,'/files clear')['ok'])
        self.assertTrue(self.command(runtime,'/new')['ok'])
        result=self.command(runtime,'/files new');self.assertTrue(result['ok'],result)
        self.draft_id=result['draft_id'];anchor='acceptance-command-'+str(self.message_number)
        for i,(name,data) in enumerate(self.contents):
            key='acceptance-file-'+str(i);self.source.files[key]=(data,len(data))
            payload=event('','alice',key)
            payload['event']['message'].update(message_type='file',parent_id=anchor,
                content=json.dumps({'file_key':key,'file_name':name}))
            self.assertTrue(runtime.accept(payload)['ok'])
        self.wait_for_batch_files(runtime)
        self.assertTrue(self.command(runtime,'/files question '+(question or self.case['question']))['ok'])
        result=self.command(runtime,'/files review');self.assertTrue(result['ok'],result)
        return re.search(r'/files confirm ([0-9a-f]{12})',result['text']).group(1)

    def wait_for_batch_files(self,runtime):
        # This fixture checks admission, not download performance. The real
        # file worker allows 20 seconds per serial download; the generic
        # four-second condition wait can expire before that contract does.
        expected=len(self.contents)
        latest={}
        def complete():
            rows=[row for row in self.rows('attachment_files') if row['draft_id']==self.draft_id]
            status=runtime.status
            latest.update(runtime={key:status.get(key) for key in ('state','code','workers_alive')},
                expected_files=expected,files=[{key:row.get(key) for key in ('state','error')} for row in rows])
            self.assertEqual(status['state'],'RUNNING','Attachment fixture runtime stopped')
            self.assertTrue(all(row['state'] in ('QUEUED','DOWNLOADING','READY') for row in rows),
                'Attachment fixture file failed or was cancelled')
            return len(rows)==expected and all(row['state']=='READY' for row in rows)
        try:
            self.until(complete,timeout=20*expected+2)
        except AssertionError as error:
            raise self.failureException(str(error)+'; '+json.dumps(latest,sort_keys=True)) from error


class AcceptanceGatewayTests(AcceptanceRuntimeFixture):
    def test_runtime_uses_case_health_and_ordinary_text_stays_disabled(self):
        runtime=self.ready(acceptance=True)
        self.assertTrue(runtime.status['poe_send_enabled'])
        health=self.health_value();self.assertTrue(health['attachment_acceptance_enabled'])
        self.assertEqual(health['attachment_acceptance_case'],self.repo.case_sha256)
        help=self.command(runtime,'/help');self.assertIn('合成附件',help['text'])
        result=self.command(runtime,'ordinary synthetic text')
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_PREVIEW_TEXT_DISABLED')
        runtime.close();self.stopped(runtime)
        self.assertFalse(self.health_value()['poe_send_enabled'])

    def test_confirm_seals_and_approves_exact_case_in_one_transaction_then_send_consumes_once(self):
        runtime=self.ready(acceptance=True);token=self.batch(runtime)
        result=self.command(runtime,'/files confirm '+token);self.assertTrue(result['ok'],result)
        grant=result['upload_grant_id'];self.assertIn('/files send '+grant,result['text'])
        self.assertEqual(self.used(),1)  # Only the old text task so far.
        result=self.command(runtime,'/files send '+grant);self.assertTrue(result['ok'],result)
        self.assertEqual(self.used(),2)
        self.assertEqual(len([row for row in self.rows('review_audit') if row['object_type']==AUDIT_TYPE]),1)
        self.assertEqual(next(row['state'] for row in self.rows('tasks') if row['id']==result['task_id']),'QUEUED')
        runtime.close();self.stopped(runtime)

    def test_nonmatching_case_rolls_back_sealing_and_emits_only_failure_receipt(self):
        runtime=self.ready(acceptance=True);token=self.batch(runtime,question='wrong synthetic question')
        grants=len(self.rows('attachment_upload_grants'))
        result=self.command(runtime,'/files confirm '+token)
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_SYNTHETIC_CASE_MISMATCH')
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        self.assertEqual(draft['state'],'OPEN');self.assertIsNotNone(draft['confirm_hash'])
        self.assertEqual(len(self.rows('attachment_upload_grants')),grants);self.assertEqual(self.used(),1)
        runtime.close();self.stopped(runtime)

    def test_new_draft_in_an_existing_topic_is_rejected_before_file_or_quota_work(self):
        runtime=self.ready(acceptance=True)
        self.assertTrue(self.command(runtime,'/files clear')['ok'])
        with self.store.transaction() as c:
            c.execute("UPDATE poe_text_sessions SET chat_url='https://poe.com/chat/synthetic1234' WHERE id IN "
                '(SELECT session_id FROM poe_text_current WHERE scope=?)',(self.policy['scope'],))
        result=self.command(runtime,'/files new')
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_FIRST_TURN_REQUIRED')
        self.assertEqual(self.used(),1);runtime.close();self.stopped(runtime)

    def test_changed_case_stops_workers_and_withdraws_health_without_holding_locks_forever(self):
        runtime=self.ready(acceptance=True)
        self.case['purpose']='changed after startup';self.case_path.write_bytes(canonical(self.case))
        self.until(lambda:runtime.wait_closed(0),timeout=5)
        self.assertEqual(runtime.status['state'],'FAILED');self.locks_free()
        self.assertFalse(self.health_value()['poe_send_enabled'])

    def test_expired_case_does_not_prevent_explicit_shutdown_and_terminal_health(self):
        runtime=self.ready(acceptance=True)
        self.case['expires_at']=time.time()-1;self.case_path.write_bytes(canonical(self.case))
        self.assertTrue(runtime.close());self.assertTrue(runtime.wait_closed(5));self.locks_free()
        self.assertFalse(self.health_value()['poe_send_enabled'])
