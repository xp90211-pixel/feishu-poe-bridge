"""The isolated probe cannot act as a generic Native host or replay a partial run."""
import base64
import http.client
import io
import json
import os
from pathlib import Path
import struct
import tempfile
import time
import unittest
from unittest.mock import patch,Mock
from urllib.parse import urlsplit

from tools.headless_lab.native_host import Probe,FILES,read_message,origin_valid,MAX_MESSAGE


class NativeProbeTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name)
        self.config={'run_id':'synthetic-run','expires_at':time.time()+60}
        self.probe=Probe(self.config,self.root);self.addCleanup(self.probe.close)

    def request(self,op,**extra):return self.probe.handle({'id':1,'run_id':'synthetic-run','op':op,**extra})

    def test_native_frame_size_short_body_and_wrong_shape(self):
        for data in (b'abc',struct.pack('<I',MAX_MESSAGE+1),struct.pack('<I',5)+b'{}',struct.pack('<I',2)+b'[]'):
            with self.subTest(data=data[:4]),self.assertRaises(ValueError):read_message(io.BytesIO(data))
        self.assertIsNone(read_message(io.BytesIO()))
        self.assertEqual(read_message(io.BytesIO(struct.pack('<I',2)+b'{}')), {})

    def test_origin_and_parent_handle_never_authorize_another_extension(self):
        target='a'*32;origin='chrome-extension://'+target+'/'
        self.assertTrue(origin_valid([origin],target))
        self.assertTrue(origin_valid([origin,'--parent-window=0'],target))
        for args in ([origin+'evil'],[origin,'--parent-window=bad'],[origin,'--other=0'],['chrome-extension://'+'b'*32+'/']):
            self.assertFalse(origin_valid(args,target))

    def test_roundtrip_native_chunks_and_actual_local_upload_lengths(self):
        hello=self.request('hello');url=urlsplit(hello['url'])
        for index,(_,payload) in enumerate(FILES):
            received=bytearray();offset=0
            while offset<len(payload):
                item=self.request('chunk',file=index,offset=offset)
                chunk=base64.b64decode(item['data'],validate=True)
                self.assertEqual(len(chunk),item['bytes']);self.assertLessEqual(len(chunk),16384)
                received.extend(chunk);offset+=len(chunk)
            self.assertEqual(len(received),len(payload))
            connection=http.client.HTTPConnection(url.hostname,url.port,timeout=5)
            try:
                connection.request('POST',url.path.replace('page.html','upload/'+str(index)),body=received)
                response=connection.getresponse();self.assertEqual(response.status,200)
                self.assertEqual(json.load(response),{'ok':True,'slot':index,'bytes':len(payload)})
            finally:connection.close()
        self.assertTrue(self.request('finish',report={'ok':True})['ok'])
        self.assertTrue(json.loads((self.root/'native-result.json').read_text())['ok'])
        with self.assertRaisesRegex(ValueError,'PROBE_NOT_ACTIVE'):self.request('chunk',file=0,offset=0)

    def test_no_arbitrary_path_out_of_order_chunk_duplicate_run_or_missing_upload_success(self):
        self.request('hello')
        with self.assertRaises(ValueError):self.request('chunk',file=0,offset=1)
        with self.assertRaises(ValueError):self.request('read-file',path='C:/private')
        with self.assertRaises(ValueError):self.request('hello')
        self.assertFalse(self.request('finish',report={'ok':True})['ok'])
        another=Probe(self.config,self.root);self.addCleanup(another.close)
        with self.assertRaises(FileExistsError):another.handle({'id':1,'run_id':'synthetic-run','op':'hello'})

    def test_expired_or_wrong_run_rejected_before_intent(self):
        with self.assertRaises(ValueError):self.probe.handle({'id':1,'run_id':'wrong','op':'hello'})
        self.config['expires_at']=0
        with self.assertRaisesRegex(ValueError,'PROBE_EXPIRED'):self.request('hello')
        self.assertFalse((self.root/'native-intent.json').exists())


class LoginCheckTests(unittest.TestCase):
    def setUp(self):
        from tools.headless_lab.login_host import LoginCheck
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.lab=Path(self.tmp.name);self.plan={'run_id':'login-only','expires_at':time.time()+60,'worker_revision':'headless-login-2'}
        self.check=LoginCheck(self.plan,self.lab)
        self.report={'ok':True,'code':'HEADLESS_LOGIN_UI_READY','read_only':True,'poe_send_enabled':False,
            'file_selection_enabled':False,'poe_visited':True,'window_closed':True,'document_id':'actual-document',
            'observations':2,'signed_in_ui_verified':True,'ui_locale':'en','visibility':'visible','initial_visibility':'visible'}

    def request(self,op,**extra):
        if op=='hello':extra={'worker_revision':'headless-login-2',**extra}
        return self.check.handle({'id':1,'run_id':'login-only','op':op,**extra})

    def test_single_observation_protocol_cannot_replay_or_access_files(self):
        self.request('hello')
        with self.assertRaises(ValueError):self.request('chunk',file=0,offset=0)
        self.assertTrue(self.request('finish',report=self.report)['recorded'])
        with self.assertRaises(ValueError):self.request('finish',report=self.report)
        from tools.headless_lab.login_host import LoginCheck
        another=LoginCheck(self.plan,self.lab)
        with self.assertRaises(FileExistsError):another.handle({'id':1,'run_id':'login-only','op':'hello','worker_revision':'headless-login-2'})

    def test_bad_ready_evidence_and_arbitrary_report_fields_are_rejected(self):
        self.request('hello')
        for patch in ({'poe_send_enabled':True},{'window_closed':False},{'observations':1},
                      {'document_id':None},{'account_name':'private'},{'read_only':False},
                      {'visibility':'private'},{'cleanup_code':'raw exception text'},{'ui_locale':'arbitrary'}):
            with self.subTest(patch=patch),self.assertRaises(ValueError):self.request('finish',report={**self.report,**patch})
        self.assertFalse((self.lab/'login-result.json').exists())

    def test_failed_login_is_recorded_as_paused_without_a_success(self):
        self.request('hello')
        report={**self.report,'ok':False,'code':'HEADLESS_LOGIN_REQUIRED','observations':1}
        self.request('finish',report=report)
        result=json.loads((self.lab/'login-result.json').read_text())
        self.assertFalse(result['report']['ok']);self.assertFalse(result['business_queue_connected'])

    def test_expired_check_does_not_create_an_intent(self):
        self.plan['expires_at']=0
        with self.assertRaisesRegex(ValueError,'HEADLESS_LOGIN_CHECK_EXPIRED'):self.request('hello')
        self.assertFalse((self.lab/'login-intent.json').exists())

    def test_wrong_loaded_worker_revision_cannot_begin_reading_poe(self):
        with self.assertRaisesRegex(ValueError,'HEADLESS_LOGIN_WORKER_CHANGED'):
            self.request('hello',worker_revision='older-worker')
        self.assertFalse((self.lab/'login-intent.json').exists())


@unittest.skipUnless(os.name=='nt','Windows isolated lab archive')
class LoginAttemptArchiveTests(unittest.TestCase):
    def fixture(self):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup);lab=Path(tmp.name)
        plan={'run_id':'a'*32,'worker_revision':'headless-login-1','manifest_version':'1.0.24.1'}
        values={'login-plan.json':plan,'login-check-launch.json':{'run_id':plan['run_id'],'pid':123},
            'login-intent.json':{'run_id':plan['run_id']},
            'login-process-result.json':{'pid':123,'exit_code':0,'normal_exit':True,'remaining_owned_processes':[]},
            'login-result.json':{'run_id':plan['run_id'],'worker_revision':plan['worker_revision'],
                'business_queue_connected':False,'browser_context':{'browser_pid':123,'profile_verified':True,'headless_command_verified':True},
                'report':{'ok':False,'code':'HEADLESS_LOGIN_TIMED_OUT','read_only':True,'poe_send_enabled':False,
                          'file_selection_enabled':False,'window_closed':True}}}
        return lab,plan,values

    def write(self,lab,values):
        for name,value in values.items():(lab/name).write_text(json.dumps(value),encoding='utf-8')

    def test_revised_reader_preserves_every_exact_record_without_replaying_old_attempt(self):
        from tools.headless_lab import control
        lab,plan,values=self.fixture();self.write(lab,values)
        with patch.object(control,'LAB',lab):self.assertTrue(control.archive_login_attempt(plan))
        for name in values:
            self.assertEqual((lab/name).read_bytes(),(lab/(name[:-5]+'-'+plan['run_id']+'.json')).read_bytes())
        with patch.object(control,'LAB',lab),self.assertRaisesRegex(ValueError,'HEADLESS_LOGIN_ATTEMPT_ALREADY_ARCHIVED'):
            control.archive_login_attempt(plan)

    def test_same_revision_success_unknown_or_unclosed_attempt_cannot_be_retired(self):
        from tools.headless_lab import control
        changes=[lambda p,v:p.update(worker_revision=control.LOGIN_REVISION),
            lambda p,v:v['login-result.json']['report'].update(ok=True),
            lambda p,v:v.pop('login-result.json'),
            lambda p,v:v['login-result.json']['report'].update(code='HEADLESS_LOGIN_CHALLENGE'),
            lambda p,v:v['login-result.json']['report'].update(window_closed=False),
            lambda p,v:v['login-result.json']['report'].update(poe_send_enabled=True),
            lambda p,v:v['login-result.json']['report'].update(cleanup_code='HEADLESS_LOGIN_CLEANUP_UNCONFIRMED'),
            lambda p,v:v['login-process-result.json'].update(remaining_owned_processes=[123]),
            lambda p,v:v['login-process-result.json'].update(pid=999),
            lambda p,v:v['login-check-launch.json'].update(run_id='b'*32)]
        for change in changes:
            lab,plan,values=self.fixture();change(plan,values);self.write(lab,values)
            before={p.name:p.read_bytes() for p in lab.iterdir()}
            with patch.object(control,'LAB',lab),self.assertRaises(ValueError):control.archive_login_attempt(plan)
            self.assertEqual({p.name:p.read_bytes() for p in lab.iterdir()},before)


@unittest.skipUnless(os.name=='nt','Windows profile launch checks')
class ProfileProbeTests(unittest.TestCase):
    def profile_metadata(self,item_updates=None,profile_updates=None):
        tmp=tempfile.TemporaryDirectory();self.addCleanup(tmp.cleanup)
        root=Path(tmp.name);directory=root/'user-data/Default';directory.mkdir(parents=True)
        config={'profile':str(directory.parent),'extension_id':'a'*32,'extension_path':str(root/'extension')}
        item={'path':config['extension_path'],'location':4}
        if item_updates:item.update(item_updates)
        profile={'exit_type':'Normal'}
        if profile_updates:profile.update(profile_updates)
        (directory/'Secure Preferences').write_text(json.dumps({'extensions':{'settings':{config['extension_id']:item}}}),encoding='utf-8')
        (directory/'Preferences').write_text(json.dumps({'profile':profile}),encoding='utf-8')
        return config

    def test_current_chrome_metadata_does_not_require_removed_legacy_fields(self):
        from tools.headless_lab.control import validate_profile_metadata
        result=validate_profile_metadata(self.profile_metadata())
        self.assertEqual(result['disable_reasons'],'absent');self.assertFalse(result['legacy_state_present'])
        self.assertFalse(result['legacy_clean_exit_present'])
        self.assertEqual(validate_profile_metadata(self.profile_metadata({'disable_reasons':[]}))['disable_reasons'],'empty')

    def test_disabled_malformed_or_conflicting_extension_metadata_is_rejected(self):
        from tools.headless_lab.control import validate_profile_metadata
        for changes in ({'disable_reasons':[1]},{'disable_reasons':None},{'disable_reasons':0},
                        {'state':0},{'state':None},{'state':True},{'location':1},{'path':'C:/wrong'}):
            with self.subTest(changes=changes),self.assertRaises(ValueError):
                validate_profile_metadata(self.profile_metadata(changes))

    def test_clean_exit_requires_explicit_normal_and_rejects_legacy_conflict(self):
        from tools.headless_lab.control import validate_profile_metadata
        for changes in ({'exit_type':None},{'exit_type':'Crashed'},{'exit_type':'SessionEnded'},
                        {'exited_cleanly':False},{'exited_cleanly':None}):
            with self.subTest(changes=changes),self.assertRaisesRegex(ValueError,'HEADLESS_LAB_NORMAL_EXIT_REQUIRED'):
                validate_profile_metadata(self.profile_metadata(profile_updates=changes))

    def test_native_profile_and_headless_mode_are_checked_from_real_ancestor_command(self):
        from tools.headless_lab import native_host
        config={'chrome_exe':'C:/Program Files/Google/Chrome/Application/chrome.exe','profile':'C:/synthetic/专用/user-data'}
        prefix='"'+config['chrome_exe']+'" --profile-directory=Default '
        valid=prefix+'--headless --user-data-dir="'+config['profile']+'"'
        tree={100:(200,'python.exe'),200:(300,'cmd.exe'),300:(0,'chrome.exe')}
        with patch.object(native_host.os,'getpid',return_value=100),patch('tools.headless_lab.observation.processes',return_value=tree):
            for command,ok in [(valid,True),(valid.replace('--headless',''),False),(valid.replace(config['profile'],'C:/personal'),False)]:
                with self.subTest(command=command),patch.object(native_host.subprocess,'run',return_value=Mock(returncode=0,stdout=json.dumps({'ProcessId':300,'CommandLine':command}))):
                    if ok:self.assertTrue(native_host.verify_browser(config)['profile_verified'])
                    else:
                        with self.assertRaises(ValueError):native_host.verify_browser(config)

    def test_window_sampling_includes_native_and_console_descendants(self):
        from tools.headless_lab import observation
        process=Mock(pid=10);polls=iter([None,0]);process.poll.side_effect=lambda:next(polls,0)
        tree={10:(1,'chrome.exe'),20:(10,'cmd.exe'),30:(20,'python.exe'),40:(30,'conhost.exe'),99:(1,'chrome.exe')}
        with patch.object(observation,'processes',side_effect=[tree,{}]),patch.object(observation,'window_sample',return_value={'visible_count':0,'top_level_count':3,'owns_foreground':False}) as sample,patch.object(observation.time,'sleep'):
            result=observation.observe(process)
        self.assertEqual(sample.call_args.args[0],{10,20,30,40});self.assertTrue(result['normal_exit'])

    def test_personal_chrome_does_not_block_distinct_userdata(self):
        from tools.headless_lab.control import profile_processes
        profile=Path('C:/synthetic space/专用/user-data')
        rows=[{'ProcessId':111,'CommandLine':'"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --user-data-dir="C:\\personal"'},
              {'ProcessId':222,'CommandLine':'"C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe" --headless --user-data-dir="'+str(profile)+'"'}]
        with patch('tools.headless_lab.control.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(rows))):
            self.assertEqual(profile_processes(profile),[222])
        rows[1]['CommandLine']=None
        with patch('tools.headless_lab.control.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(rows))):
            with self.assertRaisesRegex(ValueError,'PROFILE_PROCESS_COMMAND_UNCONFIRMED'):profile_processes(profile)

    def test_launch_does_not_overwrite_busy_profile_or_retry_existing_native_intent(self):
        from tools.headless_lab import control
        with tempfile.TemporaryDirectory() as tmp,patch.object(control,'LAB',Path(tmp)),patch.object(control,'profile_processes') as active,patch.object(control.subprocess,'Popen') as launch:
            lab=Path(tmp);(lab/'config.json').write_text(json.dumps({'profile':str(lab/'user-data')}))
            active.return_value=[456]
            with self.assertRaisesRegex(ValueError,'HEADLESS_LAB_PROFILE_IN_USE'):control.launch('setup')
            active.return_value=[];(lab/'native-intent.json').write_text('{}')
            with self.assertRaisesRegex(ValueError,'HEADLESS_LAB_PROBE_ALREADY_STARTED'):control.launch('probe')
            launch.assert_not_called()

    def test_login_launch_waits_for_completed_baseline_and_never_changes_to_headless(self):
        from tools.headless_lab import control
        with tempfile.TemporaryDirectory() as tmp,patch.object(control,'LAB',Path(tmp)),patch.object(control,'profile_processes',return_value=[]),patch.object(control,'validate_profile_metadata',return_value={}),patch.object(control.subprocess,'Popen') as launch:
            lab=Path(tmp);config={'profile':str(lab/'user-data'),'chrome_exe':'C:/chrome.exe','run_id':'done'}
            (lab/'config.json').write_text(json.dumps(config))
            with self.assertRaisesRegex(ValueError,'HEADLESS_LAB_COMPLETED_BASELINE_REQUIRED'):control.launch('login')
            launch.assert_not_called()
            (lab/'native-intent.json').write_text('{"state":"STARTED"}')
            (lab/'native-result.json').write_text(json.dumps({'ok':True,'code':'HEADLESS_NATIVE_PROBE_COMPLETE','run_id':'done'}))
            (lab/'extension-process-result.json').write_text(json.dumps({'normal_exit':True,'remaining_owned_processes':[]}))
            launch.return_value.pid=888
            self.assertTrue(control.launch('login')['ok'])
            argv=launch.call_args.args[0]
            self.assertNotIn('--headless',argv)
            self.assertIn('--user-data-dir='+config['profile'],argv)
            self.assertEqual(argv[-2:],['--new-window','https://poe.com/GPT-5.4-Nano'])
            self.assertTrue((lab/'native-intent.json').exists())
            self.assertFalse((lab/'launch.json').exists())

    def test_login_does_not_start_over_a_failed_probe_or_remaining_process(self):
        from tools.headless_lab import control
        with tempfile.TemporaryDirectory() as tmp,patch.object(control,'LAB',Path(tmp)),patch.object(control,'profile_processes',return_value=[]),patch.object(control,'validate_profile_metadata',return_value={}),patch.object(control.subprocess,'Popen') as launch:
            lab=Path(tmp);(lab/'config.json').write_text(json.dumps({'profile':str(lab/'user-data'),'run_id':'done'}))
            for ok,remaining in [(False,[]),(True,[321])]:
                (lab/'native-result.json').write_text(json.dumps({'ok':ok,'code':'HEADLESS_NATIVE_PROBE_COMPLETE','run_id':'done'}))
                (lab/'extension-process-result.json').write_text(json.dumps({'normal_exit':True,'remaining_owned_processes':remaining}))
                with self.assertRaisesRegex(ValueError,'HEADLESS_LAB_COMPLETED_BASELINE_REQUIRED'):control.launch('login')
            launch.assert_not_called()

    def test_read_only_login_check_requires_actual_reload_is_one_launch_and_preserves_probe(self):
        from tools.headless_lab import control
        observed={'normal_exit':True,'remaining_owned_processes':[],'samples':[{'visible_count':0}]}
        with tempfile.TemporaryDirectory() as tmp,patch.object(control,'LAB',Path(tmp)),patch.object(control,'profile_processes',return_value=[]),patch.object(control,'validate_profile_metadata',return_value={}),patch.object(control.subprocess,'Popen') as launch,patch('tools.headless_lab.observation.observe',return_value=observed):
            lab=Path(tmp);extension=lab/'extension';extension.mkdir()
            config={'profile':str(lab/'user-data'),'chrome_exe':'C:/chrome.exe','run_id':'original','extension_path':str(extension),
                    'extension_key':'synthetic-key','extension_id':'a'*32}
            (lab/'config.json').write_text(json.dumps(config));(lab/'native-intent.json').write_text('original-intent')
            manifest={'key':config['extension_key'],'version':'1.0.24','background':{'service_worker':'headless-worker.mjs','type':'module'}}
            (extension/'manifest.json').write_text(json.dumps(manifest))
            directory=lab/'user-data/Default';directory.mkdir(parents=True)
            preferences={'extensions':{'settings':{config['extension_id']:{'service_worker_registration_info':{'version':'1.0.24'}}}}}
            (directory/'Secure Preferences').write_text(json.dumps(preferences))
            baseline=json.dumps({'ok':True,'code':'HEADLESS_NATIVE_PROBE_COMPLETE','run_id':'original'})
            (lab/'native-result.json').write_text(baseline)
            (lab/'extension-process-result.json').write_text(json.dumps({'normal_exit':True,'remaining_owned_processes':[]}))
            with self.assertRaisesRegex(ValueError,'HEADLESS_MANUAL_LOGIN_REQUIRED'):control.launch('check-login')
            (lab/'login-launch.json').write_text(json.dumps({'mode':'login','state':'START_REQUESTED'}))
            (lab/'run-host.cmd').write_text('original-wrapper')
            self.assertEqual(control.stage_login_check()['code'],'HEADLESS_LOGIN_RELOAD_REQUIRED')
            with self.assertRaisesRegex(ValueError,'HEADLESS_LOGIN_RELOAD_REQUIRED'):control.launch('check-login')
            launch.assert_not_called()
            preferences['extensions']['settings'][config['extension_id']]['service_worker_registration_info']['version']=control.LOGIN_VERSION
            (directory/'Secure Preferences').write_text(json.dumps(preferences))
            launch.return_value.pid=777
            self.assertTrue(control.launch('check-login')['ok'])
            self.assertIn('--headless',launch.call_args.args[0]);self.assertEqual(launch.call_args.args[0][-1],'about:blank')
            self.assertEqual((lab/'native-result.json').read_text(),baseline)
            self.assertEqual((lab/'run-probe-host.cmd').read_text(),'original-wrapper')
            self.assertNotEqual(json.loads((lab/'login-plan.json').read_text())['run_id'],'original')
            with self.assertRaisesRegex(ValueError,'HEADLESS_LOGIN_CHECK_ALREADY_STARTED'):control.launch('check-login')
            self.assertEqual(launch.call_count,1)


if __name__=='__main__':unittest.main()
