from contextlib import closing, ExitStack
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from bridge.attachment_host_session import AttachmentHostSession
from bridge.domain import BridgeError, Incoming
from bridge.owner_mixed import MODE, MixedTextHost7, retire_running
from bridge.owner_mixed_entry import mixed_status
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from bridge.owner_text_entry7 import owner_text_native_host
from bridge.poe_parameters import CAPABILITY
from bridge.poe_text import OwnerTextService, history_hash
from test_attachment_acceptance_gateway import AcceptanceRuntimeFixture
from test_m1 import event
import test_attachment_acceptance_native as acceptance_native


class MixedFixture(AcceptanceRuntimeFixture):
    def setUp(self):
        super().setUp()
        self.store=OwnerTextGatewayStore7(self.store.path)

    def ready(self, **kwargs):
        runtime=super().ready(owner_mixed=True, **kwargs)
        self.service=runtime._gateway.service
        return runtime

    def text_host(self):
        self.host=owner_text_native_host(self.root)
        self.assertIsInstance(self.host,MixedTextHost7)
        self.addCleanup(self.host.close)
        self.seq=0;self.session=None;self.run_id=None
        self.call('hello',capabilities=[CAPABILITY])

    def prepare(self):
        result=super().prepare()
        if 'parameters' in self.job:
            self.call('parameters_checked',**self.base(),parameters=self.job['parameters'],parameter_version=self.job['parameter_version'])
        return result

    def intent(self):
        if 'parameters' not in self.job:return super().intent()
        return self.call('submit_intent',**self.base(),target_url=self.job['target_url'],question=self.job['question'],
            parameters=self.job['parameters'],parameter_version=self.job['parameter_version'])

    def enqueue_attachment(self,runtime):
        token=self.batch(runtime)
        confirmation=self.command(runtime,'/files confirm '+token)
        self.assertTrue(confirmation['ok'],confirmation)
        result=self.command(runtime,'/files send '+confirmation['upload_grant_id'])
        self.assertTrue(result['ok'],result)
        return result['task_id']


class MixedGatewayTests(MixedFixture):
    def test_readonly_preflight_requires_registered_case_without_spending_or_migration(self):
        before=self.snapshot();status=mixed_status(self.root)
        self.assertTrue(status['ok'],status);self.assertEqual(status['used_messages'],1)
        self.assertFalse(status['poe_send_enabled']);self.assertEqual(self.snapshot(),before)
        self.case_path.unlink();self.assertFalse(mixed_status(self.root)['ok']);self.assertEqual(self.snapshot(),before)

    def test_same_gateway_accepts_text_then_exact_attachment_and_preserves_parameter_history(self):
        runtime=self.ready();run_id=self.health_value()['run_id']
        self.assertTrue(self.command(runtime,'/files clear')['ok'])
        self.text_host();self.claim('synthetic mixed text')
        self.finish('synthetic mixed answer');self.host.close()
        task=self.enqueue_attachment(runtime)
        self.assertEqual(self.health_value()['mode'],MODE);self.assertEqual(self.health_value()['run_id'],run_id)
        self.assertEqual(self.used(),3)
        self.assertTrue(self.command(runtime,'/cancel '+task)['ok'])
        self.until(lambda:all(r['state']=='SENT' for r in self.rows('outbox')))
        self.assertTrue(runtime.close(5));self.stopped(runtime)

    def test_plain_input_and_topic_changes_cannot_bypass_an_active_file_draft(self):
        runtime=self.ready();before=self.used()
        for text in ('synthetic question','/new'):
            result=self.command(runtime,text);self.assertFalse(result['ok'],result)
            self.assertEqual(result['code'],'FILE_DRAFT_ACTIVE')
        self.assertEqual(self.used(),before)
        self.assertTrue(self.command(runtime,'/files clear')['ok'])
        first=self.command(runtime,'queued synthetic text');self.assertTrue(first['ok'],first)
        result=self.command(runtime,'/files new');self.assertFalse(result['ok'],result)
        self.assertEqual(result['code'],'FILE_DRAFT_PENDING_TEXT_TASK')

    def test_duplicate_text_cancel_and_new_never_reset_shared_budget(self):
        runtime=self.ready();self.command(runtime,'/files clear')
        payload=event('mixed duplicate','alice','mixed-duplicate')
        first=runtime.accept(payload);again=runtime.accept(payload)
        self.assertTrue(again['duplicate']);self.assertEqual(again['task_id'],first['task_id'])
        cancel=event('/cancel '+first['task_id'],'alice','mixed-cancel')
        self.assertTrue(runtime.accept(cancel)['ok']);self.assertTrue(runtime.accept(cancel)['duplicate'])
        self.assertEqual(self.used(),2);self.assertTrue(self.command(runtime,'/new')['ok'])
        self.assertEqual(self.store.task(first['task_id'])['state'],'CANCELLED')

    def test_text_host_does_not_skip_attachment_at_fifo_head(self):
        runtime=self.ready();task=self.enqueue_attachment(runtime)
        before=self.store.task(task)
        self.text_host();self.assertIsNone(self.call('claim')['job']);self.host.close()
        self.assertEqual(self.store.task(task),before);self.assertEqual(self.used(),2)
        with AttachmentHostSession(self.repo,poll_interval=.02) as host:
            offer=host.start_transfer(task,tab_id=12,document_id='synthetic-document',
                target_url=self.case['entry_url'],observed_history_sha256=history_hash([]))
            self.assertTrue(offer)
        self.assertEqual(self.store.task(task)['state'],'NEEDS_REVIEW')

    def test_attachment_candidate_cannot_skip_older_text_in_a_frozen_mixed_queue(self):
        runtime=self.ready();attachment=self.enqueue_attachment(runtime)
        # Fixture-only direct service creates an otherwise blocked mixed set;
        # production admission keeps an active file draft exclusive.
        plain=OwnerTextService(self.store,self.catalog,self.allowed,self.policy,parameters_enabled=True)
        text=plain.handle(Incoming(self.scope,'fixture-text','fixture pending text'))
        self.assertTrue(text['ok'])
        with self.store.transaction() as c:
            c.execute('UPDATE tasks SET created=? WHERE id=?',(time.time()-60,text['task_id']))
            with self.assertRaisesRegex(BridgeError,'MIXED_FIFO_HEAD_REQUIRED'):self.repo._job(c,attachment)
        self.assertEqual(self.store.task(attachment)['state'],'QUEUED');self.assertEqual(self.used(),3)

    def test_unknown_queued_type_prevents_partial_recovery(self):
        runtime=self.ready();self.command(runtime,'/files clear');self.text_host();self.claim('to be reviewed')
        task=self.job['task_id'];self.host.active=None;self.host.close()
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'QUEUED',?,?)",
                ('d'*32,self.scope.key(),json.dumps({'mode':'unrecognized'}),time.time()))
            before=c.total_changes
            with self.assertRaises(BridgeError):retire_running(self.store,c)
            self.assertEqual(c.total_changes,before)
            self.assertEqual(c.execute('SELECT state FROM tasks WHERE id=?',(task,)).fetchone()[0],'RUNNING')
            c.execute('DELETE FROM tasks WHERE id=?',('d'*32,))
        self.assertTrue(runtime.close(5));self.assertEqual(self.store.task(task)['state'],'NEEDS_REVIEW')
        self.assertEqual(self.used(),2)

    def test_shutdown_retires_text_once_and_keeps_original_route_and_usage(self):
        first=self.ready();self.command(first,'/files clear');self.text_host();self.claim('orphan text')
        task=self.job['task_id'];self.host.active=None;self.host.close()
        self.assertTrue(first.close(5));self.assertEqual(self.store.task(task)['state'],'NEEDS_REVIEW')
        second=self.ready();self.assertTrue(second.close(5))
        notices=[r for r in self.rows('outbox') if 'MIXED_PROCESS_STOPPED' in r['content']]
        self.assertEqual(len(notices),1);self.assertEqual(notices[0]['chat_id'],'chat-alice');self.assertEqual(self.used(),2)

    def test_case_change_withdraws_both_capabilities_and_does_not_renew(self):
        runtime=self.ready();before=self.rows('poe_text_grants')
        self.case_path.write_text(json.dumps({**self.case,'purpose':'changed'}),encoding='utf-8')
        self.assertTrue(runtime.wait_closed(5))
        health=self.health_value()
        self.assertFalse(health['poe_send_enabled']);self.assertFalse(health['owner_text_enabled'])
        self.assertFalse(health['poe_attachment_upload_support']);self.assertEqual(self.rows('poe_text_grants'),before)

    def test_expiry_still_retires_unconfirmed_text_once_without_refund(self):
        runtime=self.ready();self.command(runtime,'/files clear')
        self.text_host();self.claim('unconfirmed synthetic text')
        task=self.job['task_id'];self.host.active=None;self.host.close()
        before=self.rows('poe_text_grants')
        with ExitStack() as stack:
            for module in ('bridge.owner_mixed','bridge.poe_text','bridge.attachment_acceptance'):
                stack.enter_context(patch(module+'.time',SimpleNamespace(time=lambda:self.policy['expires_at'])))
            self.assertTrue(runtime.wait_closed(5));self.stopped(runtime)
        self.assertEqual(runtime.status['code'],'MIXED_AUTHORIZATION_EXPIRED')
        self.assertEqual(self.store.task(task)['state'],'NEEDS_REVIEW')
        notices=[r for r in self.rows('outbox') if 'MIXED_PROCESS_STOPPED' in r['content']]
        self.assertEqual(len(notices),1);self.assertEqual(notices[0]['chat_id'],'chat-alice')
        self.assertEqual(self.rows('poe_text_grants'),before)

    def test_legacy_modes_and_missing_flags_cannot_activate_mixed_host(self):
        runtime=self.ready();self.command(runtime,'/files clear')
        self.text_host();self.host.close()
        health=self.health_value();self.assertTrue(runtime.close(5))
        for key in ('schema7_owner_mixed','owner_text_enabled','poe_send_enabled','attachment_acceptance_enabled','poe_attachment_upload_support'):
            changed={**health,key:False};self.store.set_health(changed)
            host=MixedTextHost7(self.root)
            try:
                with self.assertRaises(BridgeError):host.respond({'v':4,'action':'hello','nonce':str(uuid.uuid4()),'seq':1,'capabilities':[CAPABILITY]})
            finally:host.close()
        self.assertEqual(self.used(),1)

    def test_expired_text_is_held_once_and_never_skipped_for_newer_work(self):
        runtime=self.ready();self.command(runtime,'/files clear');self.text_host();self.claim('expired text')
        task=self.job['task_id'];self.host.active=None
        with self.store.transaction() as c:c.execute('UPDATE tasks SET lease_until=? WHERE id=?',(time.time()-1,task))
        self.assertIsNone(self.call('claim')['job']);self.assertIsNone(self.call('claim')['job'])
        self.assertEqual(self.store.task(task)['state'],'NEEDS_REVIEW')
        self.assertEqual(sum('MIXED_EXECUTION_EXPIRED' in r['content'] for r in self.rows('outbox')),1)
        self.assertEqual(self.used(),2);self.host.close()

    def test_native_executor_lock_is_shared_by_both_channels(self):
        runtime=self.ready();self.command(runtime,'/files clear');self.text_host()
        with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
            with AttachmentHostSession(self.repo):pass
        self.host.close()
        with AttachmentHostSession(self.repo):pass
        self.assertEqual(self.used(),1)

    @unittest.skipUnless(shutil.which('node'),'Node required')
    def test_one_runtime_completes_text_attachment_then_new_text_via_registered_native(self):
        runtime=self.ready();run_id=self.health_value()['run_id']
        self.command(runtime,'/files clear');self.text_host();self.claim('synthetic first text')
        self.finish('synthetic first answer');self.host.close()
        attachment=self.enqueue_attachment(runtime)
        (self.root/'.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        root=Path(__file__).resolve().parents[1]
        process=subprocess.run(['node','tests/attachment_completion_browser_process_client.mjs'],cwd=root,
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':'success','acceptance':True,
                'file_profile':getattr(self,'attachment_profile','txt_v1'),
                'answer':getattr(self,'attachment_answer','海星73')})+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(process.returncode,0,process.stderr[:5000]);value=json.loads(process.stdout)
        self.assertEqual(value['code'],'ATTACHMENT_PAGE_CLIENT_RECORDED',value)
        self.assertEqual(value['counts'],{'intent':1,'selection_permit':1,'selection_result':1,'question_submit':1,'answer_complete':1})
        self.assertFalse(value['real_poe_used']);self.assertFalse(value['real_feishu_used'])
        self.assertEqual(self.store.task(attachment)['state'],'SUCCEEDED')
        self.assertEqual(self.command(runtime,'do not read file history as text')['code'],'POE_TEXT_ATTACHMENT_TOPIC_USE_NEW')
        self.assertEqual(self.used(),3)
        self.assertTrue(self.command(runtime,'/new')['ok']);self.text_host();self.claim('synthetic final text')
        self.assertEqual(self.job['history'],[]);self.finish('synthetic final answer');self.host.close()
        self.assertEqual(self.health_value()['run_id'],run_id);self.assertEqual(self.used(),4)
        self.until(lambda:len([r for r in self.transport.items if r['content'].startswith('[Poe /')])==3)
        self.assertTrue(all(r['chat_id']=='chat-alice' for r in self.transport.items))
        self.assertTrue(runtime.close(5));self.stopped(runtime)


class MixedRegisteredNativeTests(acceptance_native.AcceptanceNativeTests):
    def enqueue(self):
        result=super().enqueue()
        from bridge.owner_mixed import EXECUTOR, MixedAttachmentRepository
        self.preview_health={**self.preview_health,'mode':MODE,'executor':EXECUTOR,'schema7_owner_mixed':True,
            'poe_send_enabled':True,'owner_text_enabled':True,'attachment_acceptance_enabled':True,
            'poe_attachment_upload_support':True}
        self.store.set_health(self.preview_health)
        self.repo=MixedAttachmentRepository(self.store,self.drafts)
        return result


if __name__=='__main__':unittest.main()
