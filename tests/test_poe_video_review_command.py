"""The operator command reads only synthetic original tasks, without a gateway."""
from contextlib import redirect_stderr,redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.lock import ProcessLock
from bridge.poe_video_completion import review_completion
from bridge.poe_video_host import VideoHost
from bridge.poe_video_records import digest
from bridge.poe_video_result import context_from_request
from bridge.poe_video_result_delivery import CompletedVideoReply
from bridge.poe_video_review_command import inspect,main
import test_poe_video_gateway as gateway_fixture
from test_poe_video_completion_delivery import CompleteOriginal


class OriginalVideoReviewCommandTests(CompleteOriginal,unittest.TestCase):
    rows=gateway_fixture.VideoGatewayTests.rows
    values=gateway_fixture.VideoGatewayTests.values
    initialize=gateway_fixture.VideoGatewayTests.initialize
    event=gateway_fixture.VideoGatewayTests.event
    register=gateway_fixture.VideoGatewayTests.register
    pending=gateway_fixture.VideoGatewayTests.pending
    synthetic_cost=gateway_fixture.VideoGatewayTests.synthetic_cost
    state=gateway_fixture.VideoGatewayTests.state
    setUp=gateway_fixture.VideoGatewayTests.setUp
    gateway=gateway_fixture.VideoGatewayTests.gateway
    consume=gateway_fixture.VideoGatewayTests.consume
    retire=gateway_fixture.VideoGatewayTests.retire

    def original(self,phase='paused'):
        with self.synthetic_cost():
            gateway=self.gateway();self.consume(gateway)
            if phase=='completed':
                done=self.complete_host();self.reply_id=done['outbox_id']
                while True:
                    pending=sorted((r for r in self.rows('outbox') if r['state']=='PENDING'),key=lambda r:(r['created'],r['id']))
                    if pending[0]['id']==self.reply_id:break
                    self.assertTrue(gateway.poll_once())
                self.retire(gateway)
            else:
                self.context=context_from_request(self.values('job')[0]['request'],tab_id=17,document_id='synthetic-document')
                self.message=SimpleNamespace(text=self.plan['question'])
                with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
                    host=VideoHost(self.store,self.owner,executor_lock=executor,clock=lambda:self.now)
                    self.now=151;self.lease=host.claim(self.task_id)['job']['lease']
                    self.now=155;host.prepare(self.task_id,self.lease,self.preparation())
                    self.now=160;permit=host.submit_intent(self.task_id,self.lease,self.draft())['permit']
                    if phase!='intent':
                        self.now=165;host.submitted(self.task_id,self.lease,permit,self.posted_observation())
                    self.now=170;host.fail(self.task_id,self.lease,'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
                    if phase!='intent':self.expected=review_completion(host,self.task_id)
                    if phase=='closed':
                        with self.store.transaction() as c:
                            old={kind:host.records.find(c,kind,**({'id':self.grant_id} if kind=='grant' else {'task_id':self.task_id}))
                                 for kind in ('job','execution','grant')}
                            host.records.close_without_retry(c,self.task_id,operator=self.owner,reason='原合成任务未确认，保留用量。',
                                expected_snapshot_sha256=digest(old),now=175)
        self.gateway_lock.__exit__(None,None,None);self.sent.clear();self.now=250

    def inspect(self,**changes):
        options=dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,task_id=self.task_id)
        options.update(changes);return inspect(self.root,**options)

    def argv(self):
        return ['--root',str(self.root),'--intake-id',self.plan['id'],'--plan-sha256',self.plan_sha,'--task-id',self.task_id]

    def test_paused_original_summary_matches_transaction_review_without_mutating_expired_usage(self):
        self.original();before=self.state();result=self.inspect()
        self.assertTrue(result['ok']);self.assertEqual(result['state'],'NEEDS_REVIEW')
        self.assertEqual(result['snapshot_sha256'],self.expected['snapshot_sha256'])
        self.assertEqual(result['original_document_id'],'synthetic-document')
        self.assertEqual(result['used_messages'],1);self.assertEqual(result['expires_at'],200)
        self.assertNotIn('snapshot',result);self.assertNotIn(self.plan['question'],json.dumps(result,ensure_ascii=False))
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_explicit_snapshot_is_exact_original_review_and_cannot_certify_the_browser(self):
        self.original();before=self.state();result=self.inspect(include_snapshot=True)
        self.assertTrue(result['ok']);self.assertEqual(result['snapshot'],self.expected['snapshot'])
        for key in ('poe_send_enabled','receipt_send_enabled','file_selection_enabled','completion_written',
                    'quota_changed','task_reopened','browser_verified','automatic_retry'):self.assertIs(result[key],False)
        self.assertEqual(before,self.state())

    def test_read_only_path_does_not_construct_host_open_write_connection_load_secret_or_send(self):
        self.original();before=self.state()
        with patch.object(VideoHost,'__init__',side_effect=AssertionError('Host construction')), \
             patch('bridge.attachment_store.AttachmentStore7.connect',side_effect=AssertionError('write connection')), \
             patch('bridge.config.load_config',side_effect=AssertionError('secret read')), \
             patch.object(CompletedVideoReply,'send_once',side_effect=AssertionError('receipt send')):
            self.assertTrue(self.inspect()['ok'])
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_wrong_intake_task_or_plan_cannot_select_another_record(self):
        self.original();before=self.state()
        for change in ({'intake_id':'9'*32},{'task_id':'9'*32},{'plan_sha256':'9'*64}):
            with self.subTest(change=change):self.assertFalse(self.inspect(**change)['ok'])
        self.assertEqual(before,self.state())

    def test_unknown_submit_intent_is_not_a_submitted_result_for_review(self):
        self.original('intent');before=self.state();result=self.inspect()
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_COMPLETION_POSTED_REQUIRED')
        self.assertEqual(before,self.state());self.assertEqual(self.values('grant')[0]['used'],1)

    def test_closed_unconfirmed_original_is_not_reopened(self):
        self.original('closed');before=self.state();result=self.inspect()
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_REVIEW_REQUIRED')
        self.assertEqual(before,self.state());self.assertEqual(self.values('grant')[0]['used'],1)

    def test_completed_task_requires_delivery_mode_instead_of_pause_review(self):
        self.original('completed');before=self.state();result=self.inspect()
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_REVIEW_REQUIRED')
        self.assertEqual(before,self.state())

    def test_delivery_mode_reads_exact_completed_reply_without_calling_transport(self):
        self.original('completed');before=self.state();result=self.inspect(mode='delivery',include_snapshot=True)
        self.assertTrue(result['ok']);self.assertEqual(result['state'],'PENDING');self.assertTrue(result['local_delivery_eligible'])
        self.assertFalse(result['receipt_send_enabled']);self.assertFalse(result['delivery_confirmed'])
        with ProcessLock(self.root/'.local/gateway.lock') as gateway,ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            original=CompletedVideoReply(self.store,self.owner,intake_id=self.plan['id'],plan_sha256=self.plan_sha,
                task_id=self.task_id,gateway_lock=gateway,executor_lock=executor).inspect()
        self.assertEqual(result['snapshot_sha256'],original['snapshot_sha256']);self.assertEqual(result['snapshot'],original['snapshot'])
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_unknown_completion_delivery_stays_read_only_and_ineligible(self):
        self.original('completed')
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='DELIVERY_UNKNOWN' WHERE id=?",(self.reply_id,))
        before=self.state();result=self.inspect(mode='delivery')
        self.assertTrue(result['ok']);self.assertEqual(result['state'],'DELIVERY_UNKNOWN')
        self.assertFalse(result['local_delivery_eligible']);self.assertFalse(result['receipt_send_enabled'])
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_existing_gateway_or_executor_lock_is_not_stolen(self):
        self.original();before=self.state()
        for name in ('gateway.lock','browser-executor.lock'):
            with self.subTest(name=name),ProcessLock(self.root/'.local'/name):
                result=self.inspect();self.assertFalse(result['ok']);self.assertEqual(result['code'],'GATEWAY_ALREADY_RUNNING')
        self.assertEqual(before,self.state())

    def test_missing_project_has_no_database_or_lock_directories_created(self):
        empty=self.root/'not-initialized'
        result=inspect(empty,intake_id='a'*32,plan_sha256='b'*64,task_id='c'*32)
        self.assertFalse(result['ok']);self.assertFalse(empty.exists())

    def test_equivalent_original_root_spelling_uses_verified_database_lock_identity(self):
        self.original();before=self.state()
        result=inspect(self.root/'.local'/'..',intake_id=self.plan['id'],plan_sha256=self.plan_sha,task_id=self.task_id)
        self.assertTrue(result['ok']);self.assertEqual(result['snapshot_sha256'],self.expected['snapshot_sha256'])
        self.assertEqual(before,self.state())

    def test_invalid_modes_and_identifiers_never_fall_back_to_business_actions(self):
        self.original();before=self.state()
        for change in ({'mode':'send'},{'include_snapshot':'yes'},{'task_id':'../state.sqlite3'}):
            with self.subTest(change=change):self.assertFalse(self.inspect(**change)['ok'])
        self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_cli_prints_one_summary_json_and_rejects_send_argument(self):
        self.original();before=self.state();output=StringIO()
        with redirect_stdout(output):code=main(self.argv())
        self.assertEqual(code,0);result=json.loads(output.getvalue());self.assertTrue(result['ok']);self.assertNotIn('snapshot',result)
        with redirect_stderr(StringIO()),self.assertRaises(SystemExit) as rejected:main(self.argv()+['--send'])
        self.assertEqual(rejected.exception.code,2);self.assertEqual(before,self.state());self.assertEqual(self.sent,[])

    def test_unpatched_module_process_reads_original_without_credentials_or_state_mutation(self):
        self.original();before=self.state()
        process=subprocess.run([sys.executable,'-X','utf8','-m','bridge.poe_video_review_command',*self.argv()],
            cwd=Path(__file__).resolve().parents[1],capture_output=True,text=True,encoding='utf-8',timeout=10)
        self.assertEqual(process.returncode,0,process.stderr);result=json.loads(process.stdout)
        self.assertEqual(result['snapshot_sha256'],self.expected['snapshot_sha256'])
        self.assertNotIn('synthetic-secret',process.stdout+process.stderr);self.assertEqual(before,self.state())
