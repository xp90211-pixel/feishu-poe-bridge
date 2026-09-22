import copy
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch
import uuid

from bridge.domain import BridgeError
from bridge.extension_dev import DevControlHost, validate_params
from bridge.lock import ProcessLock
from bridge import poe_video_page_probe as probe


class VideoPageProbeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name).resolve();self.now=1000.
        self.instance,self.boot=str(uuid.uuid4()),str(uuid.uuid4());self.extension='a'*32
        self.report=dict(manifest_version=probe.VERSION,background_version=probe.VERSION,control_version=7,
            poe_permission=True,business_busy=False,owner_state='stopped',owner_code='NOT_CONNECTED')
        self.host=DevControlHost(self.root,'chrome-extension://'+self.extension+'/',lambda:self.now)
        self.p=dict(inspection_id=str(uuid.uuid4()),browser_instance=self.instance,boot_id=self.boot,extension_id=self.extension,
            source_sha256='a'*64,source_version=probe.VERSION,regression_run_id=str(uuid.uuid4()),tab_id=17,
            url=probe.ENTRY_URL,phase='blank',document_id=None)
        self.poll();self.host.store.session(self.instance,1)
        self.check=patch.object(probe,'regression',return_value=('synthetic-full',)).start()
        self.addCleanup(patch.stopall)
        # No business database exists even after the fixed diagnostic command.
        self.assertFalse((self.root/'.local/state.sqlite3').exists())

    def poll(self):
        return self.host.respond(dict(v=10,action='poll',nonce=str(uuid.uuid4()),client_id=self.instance,
            boot_id=self.boot,report=self.report.copy()))

    def enqueue(self):
        return self.host.store.enqueue(self.instance,probe.ACTION,self.p)

    def dispatch(self):
        command=self.enqueue();self.assertEqual(self.poll()['command']['id'],command);return command

    def result(self):
        observation={k:self.p[k] for k in probe.ECHO}
        observation.update(document_id=self.p['document_id'] or 'synthetic-document',observed_at_ms=int(self.now*1000),
            login_ui_verified=True,native_file_count=0,empty_draft=True,attachment_count=0,message_count=0,
            generation=None if self.p['phase']=='blank' else dict(task='Auto',resolution='1080p',aspect_ratio='16:9'),
            read_only=True,parameters_applied=False,cost_bound_verified=False,video_submission_allowed=False,video_completion_verified=False)
        return dict(ok=True,code=probe.OK,observation=observation)

    def ack(self,result):
        return self.host.respond(dict(v=10,action='ack',nonce=str(uuid.uuid4()),client_id=self.instance,
            boot_id=self.boot,command_id=self.p['inspection_id'],result=result))

    def test_fixed_diagnostic_result_is_durable_without_business_namespace(self):
        command=self.dispatch();value=self.result();self.ack(value)
        read=self.host.store.result(command)
        self.assertEqual(read['state'],'DONE');self.assertEqual(read['result'],value)
        self.assertFalse((self.root/'.local/state.sqlite3').exists())
        self.assertEqual(self.check.call_count,3)
        self.check.assert_called_with(self.root,self.p['regression_run_id'],self.p['source_sha256'],probe.VERSION)

    def test_bound_result_phase_does_not_require_or_create_a_business_job(self):
        self.p.pop('source_sha256');self.p.pop('regression_run_id')
        self.p.update(phase='result',url='https://poe.com/chat/synthetic1234',
            question_id='message-101',answer_id='message-102',question='synthetic existing video')
        command=self.dispatch()
        observation=dict(inspection_id=command,document_id='synthetic-document',question_id='message-101',
            answer_id='message-102',observed_at_ms=int(self.now*1000),read_only=True,
            video_submission_allowed=False,bytes=40000,chunks=3,declared_size=40000,
            width=640,height=360,duration=3.008,mime='video/mp4',byob=True,complete=True)
        result=dict(ok=True,code=probe.OK,observation=observation)
        with_stages=copy.deepcopy(result)
        with_stages['observation'].update(loading_stages=['file_preview','player_mounting','placeholder','media_loading','ready'],reveal_count=1)
        probe.validate_result(with_stages,self.p,deadline=self.now+60,now=self.now)
        for stages,reveals in [([],1),(['ready','placeholder'],1),(['ready'],True),(['ready'],2),
                              (['placeholder','placeholder','ready'],1),([{},'ready'],0)]:
            bad=copy.deepcopy(with_stages);bad['observation'].update(loading_stages=stages,reveal_count=reveals)
            with self.assertRaises(BridgeError):probe.validate_result(bad,self.p,deadline=self.now+60,now=self.now)
        for key,value in [('question_id','message-103'),('byob',False),('complete',False),('declared_size',True),('bytes',True)]:
            bad=copy.deepcopy(result);bad['observation'][key]=value
            with self.assertRaises(BridgeError):self.ack(bad)
        self.ack(result)
        self.assertEqual(self.host.store.result(command)['result'],result)
        self.check.assert_not_called()
        self.assertFalse((self.root/'.local/state.sqlite3').exists())
        self.p['fetch_url']='https://example.invalid/'
        with self.assertRaises(BridgeError):self.enqueue()

    def test_existing_control_and_opt_in_session_required(self):
        with tempfile.TemporaryDirectory() as other:
            with self.assertRaises(sqlite3.OperationalError):probe.enqueue(Path(other),self.instance,self.p)
            self.assertFalse((Path(other)/'.local').exists())
        self.host.store.session(self.instance,0)
        with self.assertRaisesRegex(BridgeError,'DEV_SESSION_REQUIRED'):self.enqueue()

    def test_native_typed_result_without_registered_command_is_rejected(self):
        with self.assertRaisesRegex(BridgeError,'DEV_RECEIPT_MISMATCH'):self.ack(self.result())

    def test_same_identifier_cannot_be_registered_or_acknowledged_twice(self):
        self.dispatch();self.ack(self.result())
        with self.assertRaisesRegex(BridgeError,'ALREADY_CONSUMED'):self.enqueue()
        with self.assertRaisesRegex(BridgeError,'DEV_RECEIPT_MISMATCH'):self.ack(self.result())

    def test_lost_dispatch_does_not_replay_and_keeps_unknown(self):
        command=self.dispatch();self.assertIsNone(self.poll()['command'])
        self.now+=61
        self.assertEqual(self.host.store.result(command)['state'],'UNKNOWN')
        with self.assertRaises(BridgeError):self.ack(self.result())

    def test_old_version_cannot_claim_new_read_only_command(self):
        for change in ({'manifest_version':'0.6.46'},{'background_version':'0.6.46'},{'control_version':5}):
            with self.subTest(change=change):
                old=self.report.copy();self.report.update(change);self.poll()
                with self.assertRaisesRegex(BridgeError,'UPGRADE_REQUIRED'):self.enqueue()
                self.report=old

    def test_business_busy_permission_and_owner_state_are_checked(self):
        for change in ({'poe_permission':False},{'business_busy':True},{'owner_state':'ready'}):
            with self.subTest(change=change):
                old=self.report.copy();self.report.update(change);self.poll()
                with self.assertRaises(BridgeError):self.enqueue()
                self.report=old

    def test_exact_instance_boot_and_extension_are_required(self):
        for key,value in (('browser_instance',str(uuid.uuid4())),('boot_id',str(uuid.uuid4())),('extension_id','b'*32)):
            with self.subTest(key=key):
                old=self.p[key];self.p[key]=value
                with self.assertRaisesRegex(BridgeError,'CLIENT_CHANGED'):self.enqueue()
                self.p[key]=old

    def test_forbidden_target_or_caller_proof_flags_are_rejected(self):
        for change in ({'task_id':'a'*32},{'script':'forbidden'},{'full_passed':True},{'source_version':'0.6.46'},
            {'url':'https://poe.com/GPT-5.4-Nano'},{'phase':'parameters','document_id':None},{'document_id':'x\n'},
            {'tab_id':True},{'tab_id':2147483648}):
            with self.subTest(change=change):
                with self.assertRaises(BridgeError):validate_params(probe.ACTION,{**self.p,**change})

    def test_original_document_parameter_read_has_no_application_claim(self):
        self.p.update(phase='parameters',document_id='synthetic-document');self.dispatch()
        result=self.result();self.ack(result)
        self.assertFalse(result['observation']['parameters_applied'])
        self.assertFalse(result['observation']['cost_bound_verified'])

    def test_invalid_generation_or_document_never_persists_a_success(self):
        self.p.update(phase='parameters',document_id='synthetic-document');self.dispatch()
        for change in ({'document_id':'other'},{'generation':{'task':'Auto','resolution':'unknown','aspect_ratio':'16:9'}},
                       {'generation':None},{'native_file_count':False}):
            result=self.result();result['observation'].update(change)
            with self.subTest(change=change):
                with self.assertRaises(BridgeError):self.ack(result)
        self.assertEqual(self.host.store.result(self.p['inspection_id'])['state'],'DISPATCHED')

    def test_receipt_rejects_stale_future_identity_or_write_capability(self):
        self.dispatch()
        for change in ({'observed_at_ms':int(self.now*1000)-5001},{'observed_at_ms':int(self.now*1000)+1},
            {'inspection_id':str(uuid.uuid4())},{'source_sha256':'b'*64},{'login_ui_verified':False},{'empty_draft':False},
            {'video_submission_allowed':True},{'video_completion_verified':True},{'cost_bound_verified':True},
            {'extra':'forbidden'}):
            result=self.result();result['observation'].update(change)
            with self.subTest(change=change):
                with self.assertRaises(BridgeError):self.ack(result)

    def test_source_change_before_dispatch_closes_without_dispatch(self):
        command=self.enqueue();self.check.side_effect=BridgeError('POE_VIDEO_SAMPLE_REGRESSION_SOURCE_CHANGED')
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.host.store.result(command)['result'],dict(ok=False,code='POE_VIDEO_SAMPLE_REGRESSION_SOURCE_CHANGED'))
        self.assertIsNone(self.poll()['command'])

    def test_missing_full_log_is_a_fixed_failure_not_repeatable_dispatch(self):
        command=self.enqueue();self.check.side_effect=FileNotFoundError('synthetic missing report')
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.host.store.result(command)['result']['code'],'POE_VIDEO_PAGE_PROBE_SOURCE_UNAVAILABLE')

    def test_source_change_at_ack_retains_original_dispatched_intent(self):
        command=self.dispatch();self.check.side_effect=BridgeError('POE_VIDEO_SAMPLE_REGRESSION_SOURCE_CHANGED')
        with self.assertRaises(BridgeError):self.ack(self.result())
        self.assertEqual(self.host.store.result(command)['state'],'DISPATCHED')

    def test_either_process_lock_blocks_before_registration(self):
        for name in ('gateway.lock','browser-executor.lock'):
            with self.subTest(name=name),ProcessLock(self.root/'.local'/name):
                with self.assertRaises(BridgeError):self.enqueue()
        with self.host.store.db() as c:self.assertEqual(c.execute('SELECT COUNT(*) FROM commands').fetchone()[0],0)

    def test_no_regression_report_still_denies_without_mocked_proof(self):
        from bridge.poe_video_sample_gate import regression
        with patch.object(probe,'regression',regression):
            with self.assertRaises(BridgeError):self.enqueue()
        self.assertFalse((self.root/'.local/state.sqlite3').exists())

    def test_failure_receipt_cannot_carry_data_or_use_success_code(self):
        self.dispatch()
        for result in (dict(ok=False,code=probe.OK),dict(ok=False,code='FAILED',observation={})):
            with self.assertRaises(BridgeError):self.ack(result)
        self.ack(dict(ok=False,code='POE_VIDEO_LOGIN_OR_NATIVE_FILES_UNVERIFIED'))
        self.assertEqual(self.host.store.result(self.p['inspection_id'])['state'],'DONE')

    def test_other_v10_commands_still_reject_extra_data(self):
        command=self.host.store.enqueue(self.instance,'probe',{});self.poll()
        with self.assertRaises(BridgeError):
            self.host.store.ack(self.instance,self.boot,self.extension,command,dict(ok=True,code='DEV_PROBE_OK',observation={}))

    def test_new_boot_after_enqueue_never_retargets_the_observation(self):
        command=self.enqueue();self.boot=str(uuid.uuid4())
        self.host=DevControlHost(self.root,'chrome-extension://'+self.extension+'/',lambda:self.now)
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.host.store.result(command)['result']['code'],'DEV_WORKER_CHANGED')

    def test_old_native_connection_cannot_ack_after_a_new_worker_heartbeat(self):
        command=self.dispatch()
        replacement=DevControlHost(self.root,'chrome-extension://'+self.extension+'/',lambda:self.now)
        replacement.respond(dict(v=10,action='poll',nonce=str(uuid.uuid4()),client_id=self.instance,
            boot_id=str(uuid.uuid4()),report=self.report.copy()))
        with self.assertRaisesRegex(BridgeError,'CLIENT_CHANGED'):self.ack(self.result())
        self.assertEqual(self.host.store.result(command)['state'],'DISPATCHED')

    def test_explicit_sixty_second_limit(self):
        for ttl in (True,0,61):
            with self.assertRaises(BridgeError):probe.enqueue(self.root,self.instance,self.p,ttl=ttl,clock=lambda:self.now)


if __name__=='__main__':unittest.main()
