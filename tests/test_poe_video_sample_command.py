"""Fixed command prerequisites and one disposable SDK/Native sample workflow."""
from contextlib import contextmanager, redirect_stderr
from copy import deepcopy
from dataclasses import replace
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
import unittest
from unittest.mock import patch
import uuid

from bridge.domain import BridgeError
from bridge.extension_debug import check_commands, source_hashes
from bridge.lock import ProcessLock
from bridge.poe_video_native import VideoNativeSession
from bridge.poe_video_records import digest
from bridge.poe_video_request import CAPABILITY, ENTRY_URL
from bridge.poe_video_runtime import VideoGatewayRuntime
from bridge.poe_video_service import GENERATION, MODE
from bridge import poe_video_sample_command as command
from bridge import poe_video_sample_gate as gate
import test_poe_video_intake as intake_fixture
import test_poe_video_sample_preflight as fixture


class FirstSampleCommandTests(unittest.TestCase):
    rows = fixture.FirstSamplePreflightTests.rows
    values = fixture.FirstSamplePreflightTests.values
    poll = fixture.FirstSamplePreflightTests.poll
    write_spec = fixture.FirstSamplePreflightTests.write_spec
    files_state = fixture.FirstSamplePreflightTests.files_state
    event = intake_fixture.VideoIntakeTests.event

    def setUp(self):
        fixture.FirstSamplePreflightTests.setUp(self)
        self.root.joinpath('package.json').write_text(json.dumps({'scripts':{'test':'node --test tests/test_synthetic.mjs'}}),encoding='utf-8')
        self.spec['source_sha256']=digest(source_hashes(self.root));self.write_spec();self.plan=self.spec['intake']
        self.root.joinpath('.local/access.json').write_text(json.dumps([{k:getattr(self.owner,k) for k in ('app_id','tenant_key','user_id')}]),encoding='utf-8')
        self.run_id=str(uuid.uuid4());self.run_dir=self.root/'.local/extension-debug-runs'/self.run_id
        self.run_dir.mkdir(parents=True);self.mono=20;self.sent=[];self.sessions=[];self.native_calls=0
        self.full_report=dict(ok=True,checks_passed=True,full_regression=True,mode='check',code='DEBUG_CHECKS_PASSED',
            native_commands=[],automatic_retry=False,expected_version='0.6.46',source_sha256=source_hashes(self.root),steps=[])
        for name,argv in check_commands(self.root,full=True):
            log=self.run_dir/(name+'.log')
            text=('Ran 1 tests in 0.001s\n\nOK\n' if name=='python' else
                  '# tests 1\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n' if name=='javascript'
                  else 'Inert synthetic check report, never an actual full regression.\n')
            log.write_text(text,encoding='utf-8')
            self.full_report['steps'].append(dict(name=name,argv=argv,log=str(log),state='PASSED',exit_code=0))
        self.write_report()
        self.emit_source=True;self.after_start=self.capture_sample;self.wait_hook=lambda count:None;self.delay_send=None
        self.delay_notice_id=None;self.delay_entered=threading.Event()
        self.enterContext(patch.dict(os.environ,{'FEISHU_APP_SECRET':'synthetic-no-live-secret'}))

    def write_report(self):
        self.run_dir.joinpath('report.json').write_text(json.dumps(self.full_report),encoding='utf-8')

    def page(self,root,case,*,now):
        self.assertEqual(root.resolve(),self.root.resolve());self.assertEqual(case,self.spec)
        return gate.FirstSamplePage(case['intake']['case_sha256'],case['source_sha256'],self.instance,
            self.boot,'a'*32,17,'synthetic-document',ENTRY_URL,int(now*1000))

    def regression(self):
        return gate.regression(self.root,self.run_id,self.spec['source_sha256'],'0.6.46')

    @contextmanager
    def costs(self):
        with patch('bridge.poe_video_sample_command.require_intake_cost_bound'), \
                patch('bridge.poe_video_intake.require_intake_cost_bound'), \
                patch('bridge.poe_video_service.require_video_cost_bound'):
            yield

    @contextmanager
    def local_runtime(self):
        test=self
        class Transport:
            def send(_,item):
                test.sent.append(dict(item))
                if test.delay_send is not None and item['id']==test.delay_notice_id:
                    test.delay_entered.set()
                    if not test.delay_send.wait(5):raise TimeoutError('synthetic send not released')
                return True,''
        @contextmanager
        def transport(config):
            test.assertEqual(config.app_id,test.owner.app_id);yield Transport()
        class Sdk:
            def __init__(self,runtime):
                self.runtime=runtime;self.barrier=threading.Event();runtime._bind_sdk(self.barrier)
                self.performed=False;self.wait_count=0;test.sessions.append(self)
                test.addCleanup(self.close,5)
            def __enter__(self):
                self.runtime.__enter__();self.runtime.activate();self.runtime.sdk_connection('connected')
                if test.emit_source:self.runtime.accept(test.event())
                return self
            def wait_closed(self,seconds):
                self.wait_count+=1;test.wait_hook(self.wait_count)
                if self.runtime._target is not None and not self.performed:
                    self.performed=True;test.after_start(self.runtime)
                if self.runtime._stop.is_set():self.barrier.set()
                return self.runtime.wait_closed(seconds)
            def close(self,seconds):
                if test.delay_send is not None:test.delay_send.set()
                self.runtime.close(0);self.barrier.set()
                return self.runtime.wait_closed(seconds)
        def heartbeat(lease,*args):
            lease.check();test.now+=.01;test.poll()
            return {'boot_id':test.boot}
        with self.costs(),patch.object(gate,'original_page',side_effect=self.page), \
                patch.object(command,'_open_transport',side_effect=transport), \
                patch.object(command,'AttachmentSdkSession',Sdk),patch.object(command,'wait_for_heartbeat',side_effect=heartbeat):
            yield

    def call(self,**changes):
        options=dict(spec_path=self.path,regression_run=self.run_id,clock=lambda:self.now,monotonic=lambda:self.mono)
        options.update(changes)
        return command.run(self.root,**options)

    def commands(self):
        with self.control.db() as c:return [dict(row) for row in c.execute('SELECT * FROM commands ORDER BY id')]

    def free_locks(self):
        with ProcessLock(self.root/'.local/gateway.lock'),ProcessLock(self.root/'.local/browser-executor.lock'):pass

    def capture_sample(self,runtime):
        target=runtime._target;self.native_calls+=1
        native=VideoNativeSession(self.store,self.owner,target,'chrome-extension://'+'a'*32+'/',
            clock=lambda:self.now,monotonic=lambda:self.mono)
        self.addCleanup(native.close);permit=None
        try:
            for action in ('hello','prepare','submit_intent','submitted','observe'):
                with runtime._health_mutex,native._mutex:
                    self.now+=5 if action=='observe' else 1;self.mono+=5 if action=='observe' else 1
                    runtime._write_health('RUNNING')
                    observed=dict(tab_id=17,document_id='synthetic-document',blocked=False,observed_at_ms=int(self.now*1000))
                    if action in ('prepare','submit_intent'):
                        observed.update(url=ENTRY_URL,generation=dict(GENERATION),attachment_count=0,message_count=0)
                        observed.update(empty_draft=True) if action=='prepare' else observed.update(question=self.plan['question'])
                    else:
                        observed.update(location_url='https://poe.com/chat/SyntheticOmni01',location_source='browser_location',
                            poe_user_message_id='message-501',question=self.plan['question'])
                        if action=='observe':observed.update(video_count=1,completion_marker_visible=False)
                    payload={} if action=='hello' else {'observation':observed}
                    if action=='submitted':payload['permit']=permit
                    frame=dict(v=14,mode=MODE,capability=CAPABILITY,action=action,nonce=str(uuid.uuid4()),seq=native._seq,
                        native_session=native.native_session,run_id=target.run_id,command_id=target.command_id,
                        browser_instance=target.browser_instance,task_id=self.task_id,request_sha256=target.request_sha256,payload=payload)
                    response=native.respond(frame)
                    if action=='submit_intent':permit=response['result']['permit']
            self.assertEqual(response['result']['code'],'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        finally:native.close()

    def test_default_cost_denies_before_credentials_attempt_or_sdk(self):
        before=self.files_state()
        with patch.object(command,'_open_transport') as transport,patch.object(command,'load_config') as config, \
                patch.object(command,'AttachmentSdkSession') as sdk:
            result=self.call(prompt_secret=True)
        self.assertEqual(result['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        transport.assert_not_called();config.assert_not_called();sdk.assert_not_called()
        self.assertEqual(self.files_state(),before);self.assertEqual(self.commands(),[])

    def test_default_page_denies_even_with_synthetic_cost_and_full_report(self):
        before=self.files_state()
        with self.costs(),patch.object(command,'load_config') as config:
            result=self.call()
        self.assertEqual(result['code'],'POE_VIDEO_FIRST_SAMPLE_PAGE_UNVERIFIED');config.assert_not_called()
        self.assertEqual(self.files_state(),before)

    def test_full_regression_uses_exact_source_commands_and_four_logs(self):
        proof=self.regression();self.assertEqual(proof[0],self.run_id);self.assertEqual(len(proof[3]),4)
        self.full_report['extra_local_metadata']='x'*70000;self.write_report()
        self.assertEqual(self.regression()[0],self.run_id)

    def test_partial_failed_unknown_or_different_command_report_is_rejected(self):
        original=deepcopy(self.full_report)
        for key,value in (('full_regression',False),('ok',False),('native_commands',['unrelated']),('mode','reload'),('expected_version','0.6.45')):
            self.full_report=deepcopy(original);self.full_report[key]=value;self.write_report()
            with self.assertRaises(BridgeError):self.regression()
        for field,value in (('state','RUNNING'),('exit_code',None),('exit_code',True),('argv',['python','filtered.py'])):
            self.full_report=deepcopy(original);self.full_report['steps'][1][field]=value;self.write_report()
            with self.assertRaises(BridgeError):self.regression()

    def test_old_source_report_cannot_unlock_new_code(self):
        self.root.joinpath('bridge/native_host.py').write_text('# changed inert fixture',encoding='utf-8')
        with self.assertRaisesRegex(BridgeError,'REGRESSION_SOURCE_CHANGED'):self.regression()

    def test_missing_or_changed_test_logs_do_not_count_as_passed(self):
        for name,text in (('python','Ran 1 tests in 0.01s\nOK (skipped=1)\n'),('javascript','# tests 1\n# fail 1\n'),
                          ('demo','ResourceWarning: synthetic')):
            path=self.run_dir/(name+'.log');old=path.read_bytes();path.write_text(text,encoding='utf-8')
            with self.assertRaises(BridgeError):self.regression()
            path.write_bytes(old)

    def test_report_duplicate_json_and_outside_log_are_rejected(self):
        path=self.run_dir/'report.json';path.write_text('{"ok":true,"ok":true}',encoding='utf-8')
        with self.assertRaises(BridgeError):self.regression()
        self.full_report['steps'][0]['log']=str(self.path);self.write_report()
        with self.assertRaises(BridgeError):self.regression()

    def test_regression_id_cannot_be_a_path_or_boolean(self):
        for value in ('../other',str(self.run_dir),True):
            with self.assertRaises(BridgeError):gate.regression(self.root,value,self.spec['source_sha256'],'0.6.46')

    def test_caller_page_boolean_wrong_document_or_stale_observation_rejected(self):
        page=self.page(self.root,self.spec,now=self.now)
        for value in (True,replace(page,tab_id=True),replace(page,document_id='other'),replace(page,entry_url='https://poe.com/GPT-5.4-Nano'),
                      replace(page,observed_at_ms=0),replace(page,observed_at_ms=151000)):
            with self.costs(),patch.object(gate,'original_page',return_value=value),patch.object(command,'load_config') as config:
                self.assertFalse(self.call()['ok']);config.assert_not_called()

    def test_no_sdk_or_registration_while_original_gateway_is_owned_elsewhere(self):
        with self.costs(),patch.object(gate,'original_page',side_effect=self.page), \
                ProcessLock(self.root/'.local/gateway.lock'),patch.object(command,'load_config') as config:
            self.assertFalse(self.call()['ok']);config.assert_not_called()
        self.assertFalse(command._attempt_path(self.root,self.plan['id']).exists())

    def test_one_original_intake_command_sample_notice_and_closed_runtime(self):
        with self.local_runtime():result=self.call()
        self.assertTrue(result['ok'],result);self.assertEqual(result['code'],'POE_VIDEO_FIRST_SAMPLE_RECORDED')
        self.assertEqual(result['used_messages'],1);self.assertTrue(result['original_status_sent'])
        self.assertFalse(result['video_completion_verified']);self.assertFalse(result['automatic_retry'])
        self.assertEqual(len(self.commands()),1);self.assertEqual(self.native_calls,1)
        self.assertEqual(len(self.values('first_sample')),1);self.assertEqual(self.values('completion'),[])
        self.assertEqual(self.values('grant')[0]['used'],1);self.assertTrue(result['sdk_cleanup_confirmed'])
        self.assertTrue(result['control_cleanup_confirmed']);self.free_locks()

    def test_original_attempt_file_blocks_a_second_start_without_credentials(self):
        with self.local_runtime():first=self.call()
        self.assertTrue(first['ok'],first);before=self.files_state()
        with patch.object(command,'load_config') as config:second=self.call()
        self.assertEqual(second['code'],'POE_VIDEO_SAMPLE_START_ALREADY_ATTEMPTED');config.assert_not_called()
        self.assertEqual(self.files_state(),before);self.assertEqual(len(self.commands()),1)

    def test_recorded_notice_finishes_after_generation_expiry_without_reopening(self):
        self.delay_send=threading.Event();self.addCleanup(self.delay_send.set)
        self.delay_notice_id=hashlib.sha256(('poe-video-status-v1:'+self.task_id+':NEEDS_REVIEW').encode()).hexdigest()[:40]
        def expire(runtime):
            # Delay the recorded terminal notice, not the earlier queued reply.
            # Advancing on an observed send avoids depending on SDK poll count
            # or how long the synchronous Native capture happens to take.
            self.capture_sample(runtime)
            self.assertTrue(self.delay_entered.wait(5),'recorded notice was not offered for delivery')
            with runtime._health_mutex:
                notice=runtime._terminal_delivery()
                self.assertEqual(notice['outbox_id'],self.delay_notice_id)
                self.assertFalse(notice['delivered'])
                self.assertEqual(self.values('first_sample')[0]['verified'],False)
                self.now=250;self.mono+=100
            self.delay_send.set()
        self.after_start=expire
        with self.local_runtime():result=self.call()
        self.assertTrue(result['ok'],result);self.assertTrue(result['original_status_sent'])
        self.assertEqual(self.values('grant')[0]['expires'],200);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(len(self.commands()),1);self.assertEqual(self.native_calls,1)
        self.assertEqual(len(self.sent),3);self.assertEqual(len({item['id'] for item in self.sent}),3)
        self.free_locks()

    def test_no_sdk_source_before_expiry_closes_pending_intake_without_grant(self):
        self.emit_source=False
        self.wait_hook=lambda count:setattr(self,'now',250)
        with self.local_runtime():result=self.call()
        self.assertFalse(result['ok']);self.assertFalse(result['native_start_attempted'])
        self.assertEqual(self.values('grant'),[]);self.assertEqual(self.commands(),[])
        self.assertEqual(self.values('intake')[0]['state'],'EXPIRED');self.free_locks()

    def test_changed_frozen_case_between_checks_never_loads_credentials(self):
        count=0
        def changed(root,case,*,now):
            nonlocal count
            count+=1;page=self.page(root,case,now=now)
            if count==3:self.path.write_text('{}',encoding='utf-8')
            return page
        with self.costs(),patch.object(gate,'original_page',side_effect=changed),patch.object(command,'load_config') as config:
            result=self.call()
        self.assertFalse(result['ok']);config.assert_not_called();self.assertFalse(result['start_intent_attempted'])

    def test_missing_heartbeat_keeps_one_local_attempt_without_intake_or_sdk(self):
        with self.local_runtime(),patch.object(command,'wait_for_heartbeat',side_effect=BridgeError('DEBUG_NATIVE_HEARTBEAT_TIMEOUT')):
            result=self.call()
        self.assertEqual(result['code'],'DEBUG_NATIVE_HEARTBEAT_TIMEOUT');self.assertTrue(result['start_intent_recorded'])
        self.assertFalse(result['registration_attempted']);self.assertEqual(self.sessions,[])
        self.assertTrue(result['control_cleanup_confirmed']);self.assertEqual(self.commands(),[]);self.free_locks()

    def test_another_owner_access_file_stops_before_start_intent(self):
        self.root.joinpath('.local/access.json').write_text('[]',encoding='utf-8')
        with self.local_runtime():result=self.call()
        self.assertFalse(result['ok']);self.assertFalse(result['start_intent_attempted'])
        self.assertEqual(self.sessions,[]);self.assertEqual(self.commands(),[]);self.free_locks()

    def test_lost_command_return_preserves_one_command_and_used_count(self):
        original=VideoGatewayRuntime.start_native
        def lost(runtime,**kwargs):original(runtime,**kwargs);raise RuntimeError('synthetic lost result')
        with self.local_runtime(),patch.object(VideoGatewayRuntime,'start_native',new=lost):result=self.call()
        self.assertFalse(result['ok']);self.assertTrue(result['native_start_attempted'])
        self.assertIsNone(result['command_registered']);self.assertEqual(result['command_id'],self.commands()[0]['id'])
        self.assertEqual(len(self.commands()),1);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertTrue(command._attempt_path(self.root,self.plan['id']).exists());self.assertEqual(self.native_calls,0)
        self.assertTrue(result['sdk_cleanup_confirmed']);self.free_locks()

    def test_lost_registration_return_keeps_original_pending_intake_and_attempt(self):
        original=command.VideoIntakeService.register
        def lost(service,*args,**kwargs):original(service,*args,**kwargs);raise RuntimeError('synthetic register return lost')
        with self.local_runtime(),patch.object(command.VideoIntakeService,'register',new=lost):result=self.call()
        self.assertFalse(result['ok']);self.assertTrue(result['registration_attempted']);self.assertIsNone(result['intake_registered'])
        self.assertEqual(len(self.values('intake')),1);self.assertEqual(self.values('intake')[0]['state'],'PENDING')
        self.assertEqual(self.values('grant'),[]);self.assertEqual(self.sessions,[]);self.assertEqual(self.commands(),[])
        self.assertTrue(command._attempt_path(self.root,self.plan['id']).exists());self.free_locks()

    def test_lost_control_session_return_closes_only_its_recorded_expiry(self):
        original=command.ControlLease.acquire
        def lost(lease):original(lease);raise RuntimeError('synthetic control return lost')
        with self.local_runtime(),patch.object(command.ControlLease,'acquire',new=lost):result=self.call()
        self.assertFalse(result['ok']);self.assertTrue(result['control_cleanup_confirmed'])
        self.assertFalse(result['registration_attempted']);self.assertEqual(self.sessions,[]);self.assertEqual(self.commands(),[])
        with self.control.db() as c:self.assertLessEqual(c.execute('SELECT expires FROM sessions').fetchone()[0],self.now)
        self.assertTrue(result['start_intent_recorded']);self.free_locks()

    def test_lost_attempt_file_return_is_reported_unknown_and_cannot_repeat(self):
        original=command._record_attempt
        def lost(*args,**kwargs):original(*args,**kwargs);raise RuntimeError('synthetic attempt return lost')
        with self.local_runtime(),patch.object(command,'_record_attempt',side_effect=lost):result=self.call()
        self.assertFalse(result['ok']);self.assertTrue(result['start_intent_attempted']);self.assertIsNone(result['start_intent_recorded'])
        self.assertFalse(result['registration_attempted']);self.assertEqual(self.sessions,[]);self.assertEqual(self.commands(),[])
        self.assertEqual(self.call()['code'],'POE_VIDEO_SAMPLE_START_ALREADY_ATTEMPTED');self.free_locks()

    def test_unknown_status_send_never_retries_or_writes_completion(self):
        def unknown(runtime):
            runtime._gateway.transport.transport.send=lambda item:(self.sent.append(dict(item)) or (False,'SYNTHETIC_UNKNOWN'))
            self.capture_sample(runtime)
        self.after_start=unknown
        with self.local_runtime():result=self.call()
        self.assertFalse(result['ok']);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(self.values('completion'),[]);self.assertTrue(result['sdk_cleanup_confirmed']);self.free_locks()

    def test_flags_cannot_supply_events_scripts_or_skip_preflight(self):
        for flag in ('--skip-preflight','--script','--event-json','--cost-bound-verified','--completion-profile-verified'):
            with redirect_stderr(io.StringIO()),self.assertRaises(SystemExit):
                command.main(['--root',str(self.root),'--spec',str(self.path),'--regression-run',self.run_id,flag])

    def test_default_cli_in_disposable_project_does_not_read_secret_or_write_intake(self):
        self.now=time.time();self.spec['intake'].update(created=self.now-1,expires=self.now+60);self.write_spec();self.poll()
        before=self.files_state()
        run=subprocess.run([sys.executable,'-X','utf8','-m','bridge.poe_video_sample_command','--root',str(self.root),
            '--spec',str(self.path),'--regression-run',self.run_id],capture_output=True,text=True,encoding='utf-8',timeout=20)
        self.assertEqual(run.returncode,1,run.stderr);value=json.loads(run.stdout)
        self.assertEqual(value['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE');self.assertNotIn('synthetic-no-live-secret',run.stdout+run.stderr)
        self.assertEqual(self.files_state(),before)


if __name__=='__main__':unittest.main()
