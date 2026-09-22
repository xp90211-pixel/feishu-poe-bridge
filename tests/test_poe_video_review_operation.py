"""One original sample, synthetic reports/readings, and no browser or SDK I/O."""
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
import io
import json
import subprocess
import sys
import unittest
from unittest.mock import patch
import uuid

from bridge.attachment_store import AttachmentStore7
from bridge.extension_debug import check_commands, source_hashes
from bridge.lock import ProcessLock
from bridge.poe_video_completion import review_completion
from bridge.poe_video_records import canonical, digest
from bridge.poe_video_result import LocationSource, PageLocationObservation
from bridge import poe_video_review_operation as operation
import test_poe_video_first_sample as fixture


class OriginalVideoReviewOperationTests(unittest.TestCase):
    for _name in ('rows','values','initialize','event','accept','state','synthetic_cost','preparation','draft',
                  'posted_observation','progress','claimed','prepared','intent','posted','synthetic_completion',
                  'register_sample','pending_sample','queued','sample'):
        locals()[_name]=getattr(fixture.FirstVideoSampleTests,_name)

    def setUp(self):
        fixture.FirstVideoSampleTests.setUp(self)
        self.root.joinpath('package.json').write_text(json.dumps({'scripts':{'test':'node --test tests/test_synthetic.mjs'}}),encoding='utf-8')
        self.purpose=replace(self.purpose,source_sha256=digest(source_hashes(self.root)))
        self.sample()
        # These are synthetic prior-delivery fixtures, not Feishu confirmation.
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='SENT'")
        self.expected=review_completion(self.host,self.task_id)['snapshot_sha256']
        self.plan_sha=self.values('intake')[0]['plan_sha256']
        self.executor.__exit__(None,None,None);self.gateway_lock.__exit__(None,None,None)
        self.now=250;self.mono=30;self.reads=[]
        self.run_id=str(uuid.uuid4());self.directory=self.root/'.local/extension-debug-runs'/self.run_id
        self.directory.mkdir(parents=True)
        report=dict(ok=True,checks_passed=True,full_regression=True,mode='check',code='DEBUG_CHECKS_PASSED',
            native_commands=[],automatic_retry=False,expected_version='0.6.46',source_sha256=source_hashes(self.root),steps=[])
        for name,argv in check_commands(self.root,full=True):
            path=self.directory/(name+'.log')
            text=('Ran 1 tests in 0.001s\n\nOK\n' if name=='python' else
                  '# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n' if name=='javascript'
                  else 'Inert synthetic check only.\n')
            path.write_text(text,encoding='utf-8')
            report['steps'].append(dict(name=name,argv=argv,log=str(path),state='PASSED',exit_code=0))
        self.directory.joinpath('report.json').write_text(json.dumps(report),encoding='utf-8')

    def reading(self,root,request):
        self.assertEqual(root.resolve(),self.root.resolve());self.reads.append(request)
        self.assertEqual(request.context.task_id,self.task_id);self.assertEqual(request.context.document_id,'synthetic-document')
        self.assertEqual(request.page_url,'https://poe.com/chat/SyntheticOmni01')
        self.assertEqual(request.snapshot_sha256,self.expected);self.assertEqual(request.deadline_ms-request.started_at_ms,30000)
        return operation.OriginalReviewReading(request.review_id,request.source_sha256,self.progress(video_count=1,completion=True))

    def call(self,**changes):
        options=dict(intake_id=self.plan['id'],plan_sha256=self.plan_sha,task_id=self.task_id,
            expected_snapshot_sha256=self.expected,regression_run=self.run_id,reason='核对同一原合成样本，保留已用次数。',
            clock=lambda:self.now,monotonic=lambda:self.mono)
        options.update(changes);return operation.run(self.root,**options)

    def no_new_completion(self,before):
        self.assertEqual(self.state(),before);self.assertEqual(self.values('completion'),[])
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_default_reader_stops_before_mutation_credentials_or_new_runtime(self):
        before=self.state()
        with patch('bridge.config.load_config') as config,patch('bridge.poe_video_runtime.VideoGatewayRuntime') as runtime:
            result=self.call()
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'POE_VIDEO_ORIGINAL_PAGE_REVIEW_UNAVAILABLE')
        self.assertFalse(result['completion_attempted']);config.assert_not_called();runtime.assert_not_called();self.no_new_completion(before)

    def test_typed_reading_cannot_unlock_default_completion_profile(self):
        before=self.state()
        with patch.object(operation,'read_original_page',side_effect=self.reading):result=self.call()
        self.assertEqual(result['code'],'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED');self.no_new_completion(before)
        self.assertTrue(result['completion_attempted']);self.assertIsNone(result['completion_written'])

    def test_one_verified_fixture_completes_original_after_expiry_without_sending(self):
        grant=self.values('grant')[0];sample=self.values('first_sample')[0];count=len(self.rows('outbox'))
        with patch.object(operation,'read_original_page',side_effect=self.reading),self.synthetic_completion(), \
                patch('bridge.poe_video_service.require_video_cost_bound') as cost:
            result=self.call()
        self.assertTrue(result['ok'],result);self.assertTrue(result['completion_written']);self.assertFalse(result['receipt_sent'])
        cost.assert_not_called();self.assertEqual(len(self.reads),1);self.assertEqual(self.values('grant'),[grant])
        self.assertEqual(self.values('first_sample'),[sample]);self.assertEqual(len(self.rows('outbox')),count+1)
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED');self.assertEqual(self.values('completion')[0]['previous_snapshot_sha256'],self.expected)
        self.assertEqual(next(r for r in self.rows('outbox') if r['id']==result['outbox_id'])['state'],'PENDING')

    def test_duplicate_confirmed_result_is_read_without_another_page_or_full_check(self):
        with patch.object(operation,'read_original_page',side_effect=self.reading),self.synthetic_completion():first=self.call()
        self.assertTrue(first['ok'],first);before=self.state()
        with patch.object(operation,'read_original_page') as page,patch.object(operation,'regression') as full:second=self.call()
        self.assertTrue(second['ok']);self.assertTrue(second['already_committed']);self.assertFalse(second['completion_attempted'])
        page.assert_not_called();full.assert_not_called();self.assertEqual(self.state(),before)

    def test_stale_snapshot_or_another_intake_plan_or_task_never_reads_page(self):
        before=self.state()
        for changes in ({'expected_snapshot_sha256':'0'*64},{'intake_id':'0'*32},{'plan_sha256':'0'*64},{'task_id':'0'*32}):
            with patch.object(operation,'read_original_page') as page:
                self.assertFalse(self.call(**changes)['ok']);page.assert_not_called()
        self.no_new_completion(before)

    def test_pending_unknown_or_closed_prior_notice_is_never_skipped(self):
        row=self.rows('outbox')[0]
        for state in ('PENDING','SENDING','DELIVERY_UNKNOWN','CLOSED_UNCONFIRMED'):
            with self.store.transaction() as c:c.execute('UPDATE outbox SET state=? WHERE id=?',(state,row['id']))
            before=self.state()
            with patch.object(operation,'read_original_page') as page:result=self.call()
            self.assertEqual(result['code'],'POE_VIDEO_PRIOR_NOTICE_UNCONFIRMED');page.assert_not_called();self.no_new_completion(before)

    def test_boolean_foreign_request_or_source_readings_never_call_profile(self):
        for change in ('boolean','request','source'):
            def invalid(root,request):
                valid=self.reading(root,request)
                return True if change=='boolean' else replace(valid,**({'review_id':'0'*32} if change=='request' else {'source_sha256':'0'*64}))
            before=self.state()
            with patch.object(operation,'read_original_page',side_effect=invalid),self.synthetic_completion() as profile:result=self.call()
            self.assertFalse(result['ok']);profile.assert_not_called();self.no_new_completion(before)

    def test_changed_document_question_location_or_blocked_page_never_completes(self):
        observation=self.progress(video_count=1,completion=True)
        cases=[replace(observation,context=replace(observation.context,document_id='other')),
            replace(observation,question='other'),replace(observation,blocked=True),replace(observation,completion_marker_visible=False),
            replace(observation,location=PageLocationObservation(observation.context,'https://poe.com/chat/OtherChat01',LocationSource.BROWSER_LOCATION))]
        for changed in cases:
            before=self.state()
            def reader(root,request):return replace(self.reading(root,request),observation=changed)
            with patch.object(operation,'read_original_page',side_effect=reader),self.synthetic_completion() as profile:result=self.call()
            self.assertFalse(result['ok']);profile.assert_not_called();self.no_new_completion(before)

    def test_reading_before_this_request_or_after_its_deadline_is_rejected(self):
        for mode in ('old','late','regressed'):
            self.now=250;self.mono=30;before=self.state()
            def reader(root,request):
                valid=self.reading(root,request)
                if mode=='old':return replace(valid,observation=replace(valid.observation,observed_at_ms=249000))
                if mode=='late':self.mono+=31
                else:self.now-=1
                return valid
            with patch.object(operation,'read_original_page',side_effect=reader),self.synthetic_completion() as profile:result=self.call()
            self.assertFalse(result['ok']);profile.assert_not_called();self.no_new_completion(before)

    def test_source_change_during_page_read_stops_before_completion(self):
        before=self.state()
        def reader(root,request):
            value=self.reading(root,request);self.root.joinpath('extension/background.js').write_text('# changed inert source',encoding='utf-8');return value
        with patch.object(operation,'read_original_page',side_effect=reader),self.synthetic_completion() as profile:result=self.call()
        self.assertFalse(result['ok']);profile.assert_not_called();self.no_new_completion(before)

    def test_source_change_during_profile_verification_rolls_back_completion(self):
        before=self.state()
        def profile(*args):
            self.root.joinpath('extension/background.js').write_text('# changed inside synthetic profile',encoding='utf-8')
            return {'profile_id':'synthetic-profile','evidence_sha256':'a'*64}
        with patch.object(operation,'read_original_page',side_effect=self.reading), \
                patch('bridge.poe_video_completion.verify_completion',side_effect=profile):result=self.call()
        self.assertEqual(result['code'],'POE_VIDEO_REVIEW_SOURCE_CHANGED');self.no_new_completion(before)

    def test_source_change_after_receipt_insert_still_rolls_back_before_commit(self):
        before=self.state();record_type=type(self.records);original=record_type.insert
        def insert(records,connection,kind,value):
            result=original(records,connection,kind,value)
            if kind=='completion':self.root.joinpath('extension/background.js').write_text('# source changed during receipt insertion',encoding='utf-8')
            return result
        with patch.object(operation,'read_original_page',side_effect=self.reading),self.synthetic_completion(), \
                patch.object(record_type,'insert',new=insert):result=self.call()
        self.assertEqual(result['code'],'POE_VIDEO_REVIEW_SOURCE_CHANGED');self.no_new_completion(before)

    def test_prior_notice_change_inside_completion_transaction_rolls_back(self):
        before=self.state();active={};original=AttachmentStore7.transaction
        @contextmanager
        def transaction(store):
            with original(store) as connection:
                active['connection']=connection;yield connection
        def profile(*args):
            active['connection'].execute("UPDATE outbox SET state='DELIVERY_UNKNOWN'")
            return {'profile_id':'synthetic-profile','evidence_sha256':'a'*64}
        with patch.object(operation,'read_original_page',side_effect=self.reading), \
                patch.object(AttachmentStore7,'transaction',transaction),patch('bridge.poe_video_completion.verify_completion',side_effect=profile):
            result=self.call()
        self.assertEqual(result['code'],'POE_VIDEO_PRIOR_NOTICE_UNCONFIRMED');self.no_new_completion(before)

    def test_closed_unconfirmed_original_cannot_be_reopened(self):
        with self.store.transaction() as c:
            original={'job':self.records.require_job(c,self.task_id),'execution':self.records.find(c,'execution',task_id=self.task_id),
                      'grant':self.records.find(c,'grant',id=self.grant_id)}
            self.records.close_without_retry(c,self.task_id,operator=self.owner,reason='关闭原未确认合成样本，不重试。',
                expected_snapshot_sha256=digest(original),now=250)
        before=self.state()
        with patch.object(operation,'read_original_page') as page:result=self.call()
        self.assertFalse(result['ok']);page.assert_not_called();self.no_new_completion(before)

    def test_lost_commit_return_preserves_one_completion_and_requires_original_readback(self):
        original=operation.complete_video
        def lost(*args,**kwargs):original(*args,**kwargs);raise RuntimeError('synthetic completion return lost')
        with patch.object(operation,'read_original_page',side_effect=self.reading),self.synthetic_completion(), \
                patch.object(operation,'complete_video',side_effect=lost) as complete:result=self.call()
        self.assertFalse(result['ok']);self.assertTrue(result['completion_attempted']);self.assertIsNone(result['completion_written'])
        self.assertEqual(complete.call_count,1);self.assertEqual(len(self.values('completion')),1)
        before=self.state()
        with patch.object(operation,'read_original_page') as page,patch.object(operation,'complete_video') as complete:verified=self.call()
        self.assertTrue(verified['already_committed']);page.assert_not_called();complete.assert_not_called();self.assertEqual(self.state(),before)

    def test_unknown_reader_exception_is_sanitized_without_completion_attempt(self):
        before=self.state()
        with patch.object(operation,'read_original_page',side_effect=RuntimeError('synthetic private reader output')):result=self.call()
        self.assertFalse(result['completion_attempted']);self.assertNotIn('private',json.dumps(result));self.no_new_completion(before)

    def test_busy_gateway_and_invalid_reason_stop_before_page_read(self):
        before=self.state()
        with ProcessLock(self.root/'.local/gateway.lock'),patch.object(operation,'read_original_page') as page:
            self.assertFalse(self.call()['ok']);page.assert_not_called()
        for reason in ('',None,'x'*1001):
            with patch.object(operation,'read_original_page') as page:self.assertFalse(self.call(reason=reason)['ok']);page.assert_not_called()
        self.no_new_completion(before)

    def test_cli_has_no_observation_url_or_permission_override(self):
        args=['--root',str(self.root),'--intake-id',self.plan['id'],'--plan-sha256',self.plan_sha,'--task-id',self.task_id,
            '--expected-snapshot-sha256',self.expected,'--regression-run',self.run_id,'--reason','核对原合成任务。']
        for flag in ('--observation','--url','--operator','--skip-preflight','--completion-profile-verified','--script'):
            with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):operation.main([*args,flag])
        before=self.state()
        run=subprocess.run([sys.executable,'-X','utf8','-m','bridge.poe_video_review_operation',*args],capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(run.returncode,1,run.stderr);self.assertEqual(json.loads(run.stdout)['code'],'POE_VIDEO_ORIGINAL_PAGE_REVIEW_UNAVAILABLE')
        self.no_new_completion(before)


if __name__=='__main__':unittest.main()
