"""Offline real-store checks for login-before-claim and dedicated lifecycle."""
import json
from pathlib import Path
import time
import unittest
from unittest.mock import Mock, patch

import test_daily_native as native_fixture
import test_daily_startup as startup_fixture
from bridge.daily_headless import HeadlessGate, admission, read_health, save_health
from bridge.daily_files import DailyFileDownloads
from bridge.daily_status import execution_notice
from test_daily_downloads import SyntheticSource, SyntheticStream
from bridge.daily_headless_lifecycle import HeadlessLifecycle
from bridge.daily_native import DailyNativeHost
from bridge.daily_startup import read_json, write_json, settings
from bridge.domain import BridgeError
from bridge.headless_chrome import owned_processes, verify_native_browser
from bridge.daily_headless_setup import cutover, quiesce, revise
from bridge.daily_store import DailyStore
from bridge.domain import Incoming, Scope


def report(**changes):
    return {'ok':True, 'code':'HEADLESS_LOGIN_UI_READY', 'read_only':True,
            'poe_send_enabled':False, 'file_selection_enabled':False, 'poe_visited':True,
            'window_closed':True, 'document_id':'real-document-1', 'observations':2,
            'signed_in_ui_verified':True, 'visibility':'visible', 'initial_visibility':'visible',
            'ui_locale':'zh-CN', **changes}


class GateTests(unittest.TestCase):
    def setUp(self):
        self.f = native_fixture.DailyNativeTests()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.host.close()
        self.config = {'binding_id':'1'*32, 'session_floor':1}
        self.context = {'browser_pid':123, 'launch_id':'2'*32}
        self.f.f.service.admission=admission(self.config)
        self.now = time.time()
        self.gate = HeadlessGate(self.config, self.context, clock=lambda:self.now)
        self.host = self.f.host = DailyNativeHost(self.f.root, 'chrome-extension://'+'a'*32+'/', headless_gate=self.gate)
        self.addCleanup(self.host.close)
        self.f.session = None
        self.f.call('hello', headless_capability='dedicated-headless-v1')

    def login(self, value=None):
        token = self.f.call('login_begin')['check_id']
        return self.f.call('login_report', check_id=token, report=value or report())

    def test_new_text_cold_peek_and_login_claim_do_not_require_image_tables(self):
        from bridge.daily_model_support import CAPABILITY
        self.f.f.use_current_catalog()
        sid=self.f.f.message('synthetic cold start')['session_id'];self.f.f.deliver()
        self.f.f.select_model(sid,'GPT-6-Astra')
        self.f.f.service.accept_card(self.f.f.callback(sid));self.f.f.deliver()
        from bridge.daily_browser_wake import DailyBrowserWake
        from bridge.daily_config import DailyConfig
        wake=DailyBrowserWake(self.f.f.store,self.f.f.catalog,DailyConfig('app','tenant','a'*32))
        with self.f.f.store.connect() as c:self.assertTrue(wake.demand(c))
        self.assertFalse(self.f.call('peek')['work_pending'])  # Old worker capability.
        self.host.close();self.f.health(models_capability=CAPABILITY)
        self.host=self.f.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',headless_gate=self.gate)
        self.addCleanup(self.host.close);self.f.session=None
        self.f.call('hello',headless_capability='dedicated-headless-v1',models_capability=CAPABILITY)
        self.assertFalse(self.host.image_results.enabled)
        self.assertTrue(self.f.call('peek')['work_pending'])
        with self.assertRaisesRegex(BridgeError,'LOGIN_PROOF_REQUIRED'):self.f.call('poll',tab_id=17)
        self.assertTrue(self.login()['login_ready'])
        self.assertEqual(self.f.call('poll',tab_id=17)['job']['model']['id'],'GPT-6-Astra')

    def test_queued_work_survives_missing_expired_and_replayed_login_proof(self):
        self.f.f.start()
        original = self.f.f.row('SELECT * FROM tasks')
        self.assertTrue(self.f.call('peek')['work_pending'])
        with self.assertRaisesRegex(BridgeError, 'LOGIN_PROOF_REQUIRED'):
            self.f.call('poll', tab_id=17)
        self.assertEqual(original, self.f.f.row('SELECT * FROM tasks'))
        self.assertTrue(self.login()['login_ready'])
        self.now += 10
        with self.assertRaisesRegex(BridgeError, 'LOGIN_PROOF_REQUIRED'):
            self.f.call('poll', tab_id=17)
        self.assertEqual(original, self.f.f.row('SELECT * FROM tasks'))
        self.login()
        job = self.f.call('poll', tab_id=17)['job']
        self.assertEqual(job['task_id'], original['id'])
        self.assertIsNone(self.gate.ready_at)
        self.f.call('bind', task_id=job['task_id'], tab_id=17, document_id='owned-doc', url=job['target_url'])
        self.f.call('fail', task_id=job['task_id'], code='SYNTHETIC_CHECK_END')
        self.f.call('cleaned', task_id=job['task_id'], tab_id=17, document_id='owned-doc', tab_closed=False)
        with self.assertRaisesRegex(BridgeError, 'LOGIN_PROOF_REQUIRED'):
            self.f.call('poll', tab_id=17)

    def test_login_required_pauses_intake_and_claim_without_failing_queued_tasks(self):
        topic = self.f.f.start()
        before = self.f.f.row('SELECT * FROM tasks')
        answer = self.login(report(ok=False, code='HEADLESS_LOGIN_REQUIRED', signed_in_ui_verified=False))
        self.assertFalse(answer['login_ready'])
        self.assertTrue(answer['shutdown_safe'])
        self.f.f.service.admission = admission(self.config)
        result = self.f.f.message('new question', thread_id=topic['thread_id'])
        self.assertEqual(result['code'], 'DAILY_POE_LOGIN_NOT_READY')
        self.assertEqual(before, self.f.f.row('SELECT * FROM tasks'))
        self.assertEqual(self.f.f.row("SELECT COUNT(*) n FROM daily_outbox WHERE purpose='execution_error'")['n'], 0)
        self.assertTrue(self.f.call('headless_shutdown')['shutdown_permitted'])
        self.assertTrue(self.host.closed)
        self.assertEqual(self.f.f.row("SELECT COUNT(*) n FROM tasks WHERE state='QUEUED'")['n'], 1)

    def test_unrecognized_layout_or_unclean_check_cannot_exit_automatically(self):
        for code, cleaned in [('HEADLESS_LOGIN_TIMED_OUT', True), ('HEADLESS_LOGIN_CHALLENGE', False)]:
            result = self.login(report(ok=False, code=code, window_closed=cleaned))
            self.assertFalse(result['login_ready'])
            self.assertFalse(result['shutdown_safe'])
            with self.assertRaisesRegex(BridgeError, 'SHUTDOWN_NOT_PERMITTED'):
                self.f.call('headless_shutdown')

    def test_report_is_bound_to_one_request_and_cannot_return_account_data(self):
        token = self.f.call('login_begin')['check_id']
        for check_id, value in [('f'*32, report()), (token, report(account='private')),
                                (token, report(window_closed=False)), (token, report(observations=1))]:
            with self.assertRaises(BridgeError):
                self.f.call('login_report', check_id=check_id, report=value)
        self.assertIsNone(self.gate.ready_at)
        self.f.call('login_report', check_id=token, report=report())
        with self.assertRaisesRegex(BridgeError, 'CHECK_CHANGED'):
            self.f.call('login_report', check_id=token, report=report())

    def test_browser_security_failure_preserves_diagnostics_without_claim_or_restart(self):
        self.f.f.start()
        before = self.f.f.row('SELECT * FROM tasks')
        value = report(ok=False, code='HEADLESS_LOGIN_BROWSER_SECURITY_PAGE',
                       signed_in_ui_verified=False, document_id=None, observations=0)
        result = self.login(value)
        self.assertFalse(result['login_ready'])
        self.assertFalse(result['shutdown_safe'])
        with self.f.f.store.connect() as c:
            state = read_health(c)
        self.assertEqual(state['state'], 'REVIEW_REQUIRED')
        self.assertEqual(state['check'], {'poe_visited': True, 'window_closed': True,
                                        'document_id': None, 'observations': 0})
        with self.assertRaisesRegex(BridgeError, 'LOGIN_PROOF_REQUIRED'):
            self.f.call('poll', tab_id=17)
        with self.assertRaisesRegex(BridgeError, 'SHUTDOWN_NOT_PERMITTED'):
            self.f.call('headless_shutdown')
        self.assertEqual(before, self.f.f.row('SELECT * FROM tasks'))
        self.host.close()
        with self.f.f.store.connect() as c:
            self.assertEqual(read_health(c), state)

    def test_failed_probe_keeps_cleanup_failure_separate_from_page_failure(self):
        self.login(report(ok=False, code='HEADLESS_LOGIN_PAGE_READ_FAILED', window_closed=False,
                          cleanup_code='HEADLESS_LOGIN_CLEANUP_UNCONFIRMED'))
        with self.f.f.store.connect() as c:
            state = read_health(c)
        self.assertEqual(state['code'], 'HEADLESS_LOGIN_PAGE_READ_FAILED')
        self.assertEqual(state['check']['cleanup_code'], 'HEADLESS_LOGIN_CLEANUP_UNCONFIRMED')
        self.assertFalse(state['check']['window_closed'])
        self.assertFalse(state['shutdown_safe'])

    def test_existing_topic_keeps_original_context_across_browser_change(self):
        topic=self.f.f.start()
        self.login()
        self.f.job=self.f.call('poll',tab_id=17)['job']
        self.f.bound={'task_id':self.f.job['task_id'],'tab_id':17,'document_id':'first-document'}
        self.f.call('bind',**self.f.bound,url=self.f.job['target_url'])
        permit=self.f.submitted()
        self.f.call('complete',**self.f.bound,permit=permit,question_id='message-101',answer_id='message-102',answer='42')
        self.f.call('cleaned',**self.f.bound,tab_closed=False)
        self.f.f.deliver()
        before=self.f.f.row('SELECT * FROM daily_sessions WHERE id=?',(topic['id'],))
        self.host.close()
        # A different browser/profile binding and later activation date do not
        # change an existing daily topic's URL, Q/A anchors or member identity.
        self.config.update(binding_id='4'*32,session_floor=time.time()+60)
        self.gate=HeadlessGate(self.config,{'browser_pid':456,'launch_id':'3'*32})
        self.host=self.f.host=DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',headless_gate=self.gate)
        self.addCleanup(self.host.close);self.f.session=None
        self.f.call('hello',headless_capability='dedicated-headless-v1')
        followup=self.f.f.message('add one to your previous answer',thread_id=topic['thread_id'])
        self.assertEqual(followup['code'],'QUEUED')
        other=self.f.f.message('wrong member',user='bob',thread_id=topic['thread_id'])
        self.assertFalse(other['ok'])
        with self.assertRaisesRegex(BridgeError,'LOGIN_PROOF_REQUIRED'):self.f.call('poll',tab_id=17)
        self.login()
        job=self.f.call('poll',tab_id=17)['job']
        self.assertEqual(job['task_id'],followup['task_id'])
        self.assertEqual(job['target_url'],before['poe_url'])
        self.assertEqual(job['last_question_id'],before['last_question_id'])
        self.assertEqual(job['last_answer_id'],before['last_answer_id'])
        self.assertEqual(job['parameters'],json.loads(before['parameters']))
        after=self.f.f.row('SELECT * FROM daily_sessions WHERE id=?',(topic['id'],))
        for key in ('poe_url','last_question_id','last_answer_id','scope','parameters','model','root_id','thread_id'):
            self.assertEqual(after[key],before[key],key)

    def test_reconnect_cannot_reuse_old_login_success(self):
        self.f.f.start()
        self.login()
        self.assertEqual(self.f.f.row('SELECT state FROM tasks')['state'], 'QUEUED')
        self.host.close()
        with self.f.f.store.transaction() as c:
            self.assertEqual(read_health(c)['state'], 'DISCONNECTED')
            replacement = HeadlessGate(self.config, {'browser_pid':456,'launch_id':'3'*32})
            replacement.connected(c)
            with self.assertRaisesRegex(BridgeError, 'LOGIN_PROOF_REQUIRED'):
                self.gate.claim(c,self.f.f.store,allow_video=False,allow_video_references=False)

    def test_second_native_consumer_cannot_claim_or_replace_login_state(self):
        second = DailyNativeHost(self.f.root,'chrome-extension://'+'a'*32+'/',headless_gate=self.gate)
        self.addCleanup(second.close)
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_ALREADY_RUNNING'):
            second.respond({'v':15,'seq':1,'session':None,'action':'hello','headless_capability':'dedicated-headless-v1'})
        self.assertFalse(second.owned)

    def test_explicit_idle_quiesce_needs_persisted_request_and_keeps_preference_enabled(self):
        self.login()
        with self.assertRaisesRegex(BridgeError,'SHUTDOWN_NOT_PERMITTED'):self.f.call('headless_quiesce')
        with self.f.f.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_headless_stop',?)",
                      (json.dumps({'binding_id':self.config['binding_id'],**self.context}),))
        self.assertTrue(self.f.call('ping')['headless_stop_requested'])
        self.assertTrue(self.f.call('headless_quiesce')['shutdown_permitted'])
        with self.f.f.store.transaction() as c:
            self.assertEqual(read_health(c)['state'],'STOP_REQUESTED')
            value=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='daily_browser_preference'").fetchone()[0])
            self.assertTrue(value['enabled'])

    def test_checking_preserves_interleaved_text_file_start_and_submit(self):
        alice=self.f.f.start()
        first=self.f.f.row('SELECT * FROM tasks')
        check_id=self.f.call('login_begin')['check_id']
        with self.f.f.store.transaction() as c:
            c.execute("INSERT OR REPLACE INTO runtime_health VALUES('daily_browser_binding',?)",
                      (json.dumps({'binding_id':self.config['binding_id']}),))
            self.assertIn('正常保存',execution_notice(c))
        received=self.f.f.message(user='bob',mid='om_bob_file',message_type='file',
            content=json.dumps({'file_key':'synthetic-file','file_name':'ordinary.data','file_size':3}))
        self.assertEqual(received['code'],'FILE_RECEIVED')
        question=self.f.f.message('read my attachment',user='bob')
        self.assertEqual(question['code'],'DRAFT_SAVED')
        self.assertEqual(question['session_id'],received['session_id'])
        source=SyntheticSource();source.entries['om_bob_file']=(SyntheticStream(3),3,False)
        self.assertTrue(DailyFileDownloads(self.f.f.service,source).poll_once())
        self.f.f.deliver()
        started=self.f.f.service.accept_card(self.f.f.callback(question['session_id'],operator='bob'))
        self.assertEqual(started['toast']['type'],'success',started)
        self.f.f.deliver()
        batch=self.f.f.row("SELECT * FROM daily_batches WHERE session_id=? AND state='OPEN'",(question['session_id'],))
        submitted=self.f.f.service.accept_card(self.f.f.callback(question['session_id'],action='submit',
            operator='bob',batch_id=batch['id']))
        self.assertEqual(submitted['toast']['type'],'success',submitted)
        self.assertEqual(self.f.f.row('SELECT COUNT(*) n FROM tasks')['n'],2)
        self.assertEqual(first,self.f.f.row('SELECT * FROM tasks WHERE id=?',(first['id'],)))
        duplicate=self.f.f.message(user='bob',mid='om_bob_file',message_type='file',
            content=json.dumps({'file_key':'synthetic-file','file_name':'ordinary.data','file_size':3}))
        self.assertTrue(duplicate['duplicate']);self.assertEqual(duplicate['code'],'FILE_RECEIVED')
        with self.assertRaisesRegex(BridgeError,'LOGIN_PROOF_REQUIRED'):self.f.call('poll',tab_id=17)
        self.f.call('login_report',check_id=check_id,report=report())
        self.assertEqual(self.f.call('poll',tab_id=17)['job']['task_id'],first['id'])
        self.assertEqual(self.f.f.row("SELECT COUNT(*) n FROM tasks WHERE state='QUEUED'")['n'],1)
        bob=self.f.f.row('SELECT * FROM tasks WHERE id!=?',(first['id'],))
        self.assertNotEqual(bob['scope'],alice['scope'])
        snapshot=json.loads(bob['snapshot'])
        self.assertEqual(snapshot['question'],'read my attachment')
        self.assertEqual(len(snapshot['files']),1)

    def test_interrupted_check_pauses_new_intake_but_preserves_existing_queue(self):
        self.f.f.start()
        before=self.f.f.row('SELECT * FROM tasks')
        self.f.call('login_begin')
        self.host.close()
        with self.f.f.store.transaction() as c:
            self.assertEqual(read_health(c)['state'],'REVIEW_REQUIRED')
        self.assertEqual(self.f.f.message('after check interruption',user='bob')['code'],'DAILY_POE_LOGIN_NOT_READY')
        self.assertEqual(before,self.f.f.row('SELECT * FROM tasks'))


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.f = startup_fixture.StartupFixture()
        self.f.setUp()
        self.addCleanup(self.f.doCleanups)
        self.f.health(connected=True)
        self.config = {**self.f.config,'v':2,'mode':'headless','binding_id':'a'*32,'session_floor':1,
                       'user_data_dir':str(self.f.root/'.local/headless-lab/user-data')}
        self.now = 1000
        self.owned = Mock(return_value=set())
        self.validate = Mock()
        self.launch = Mock(side_effect=[Mock(pid=100,poll=Mock(return_value=0)),Mock(pid=200,poll=Mock(return_value=0)),
                                        Mock(pid=300,poll=Mock(return_value=0))])
        self.runner = HeadlessLifecycle(self.f.root,self.f.store,clock=lambda:self.now,owned=self.owned,
                                        validate=self.validate,launch=self.launch,birth=lambda pid:str(pid)+'-birth',identity=lambda:'logon-1')

    def advance(self):
        self.now+=6
        self.f.health(connected=True,at=self.now)

    def test_v2_is_explicit_and_does_not_loosen_legacy_profile_binding(self):
        write_json(self.f.config_path,self.config)
        self.assertEqual(settings(self.f.root)['mode'],'headless')
        for change in ({'v':1},{'mode':'personal'},{'user_data_dir':'C:/arbitrary'},{'session_floor':float('nan')}):
            write_json(self.f.config_path,{**self.config,**change})
            with self.assertRaisesRegex(BridgeError,'CONFIG_INVALID'):settings(self.f.root)

    def test_single_dedicated_instance_safe_manual_login_then_new_headless_launch(self):
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_START_REQUESTED')
        first=read_json(self.runner.path)
        self.owned.return_value={100,101}
        self.advance()
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_WAITING')
        self.assertEqual(self.launch.call_count,1)
        with self.f.store.transaction() as c:
            save_health(c,{'binding_id':self.config['binding_id'],'launch_id':first['launch_id'],'browser_pid':100,
                           'state':'EXIT_REQUESTED','shutdown_safe':True})
        # A trailing owned child must not permit a second instance.
        self.owned.return_value={101}
        self.advance()
        with self.assertRaisesRegex(BridgeError,'PROFILE_BUSY'):self.runner.tick(self.config)
        self.owned.return_value=set()
        self.advance()
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_MANUAL_LOGIN_OPEN')
        self.owned.return_value={200}
        self.advance()
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_MANUAL_LOGIN_OPEN')
        self.assertEqual(self.launch.call_count,2)
        self.owned.return_value=set()
        self.advance()
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual([call.args[1] for call in self.launch.call_args_list],['headless','manual','headless'])
        self.assertEqual(read_json(self.runner.path)['previous']['mode'],'manual')

    def test_unknown_start_survives_gateway_restart_without_retry(self):
        self.launch.side_effect=OSError('not retained')
        with self.assertRaises(OSError):self.runner.tick(self.config)
        self.assertEqual(read_json(self.runner.path)['state'],'INTENT_RECORDED')
        self.advance()
        self.runner.process=None
        with self.assertRaisesRegex(BridgeError,'START_UNCONFIRMED'):self.runner.tick(self.config)
        self.launch.assert_called_once()

    def test_new_windows_login_needs_clean_native_release_and_normal_profile_exit(self):
        self.runner.tick(self.config)
        first=read_json(self.runner.path)
        with self.f.store.transaction() as c:
            save_health(c,{'binding_id':self.config['binding_id'],'launch_id':first['launch_id'],
                           'browser_pid':100,'state':'DISCONNECTED','clean_disconnect':True})
        self.advance()
        with self.assertRaisesRegex(BridgeError,'EXIT_UNCONFIRMED'):self.runner.tick(self.config)
        self.runner.identity=lambda:'logon-2'
        self.advance()
        self.validate.side_effect=BridgeError('DAILY_HEADLESS_NORMAL_EXIT_REQUIRED')
        with self.assertRaisesRegex(BridgeError,'NORMAL_EXIT_REQUIRED'):self.runner.tick(self.config)
        self.validate.side_effect=None
        self.advance()
        self.assertEqual(self.runner.tick(self.config),'DAILY_HEADLESS_START_REQUESTED')
        self.assertEqual(read_json(self.runner.path)['logon_id'],'logon-2')

    def test_unrequested_exit_crash_dirty_or_extra_profile_prevents_switch(self):
        self.runner.tick(self.config)
        self.advance()
        with self.assertRaisesRegex(BridgeError,'EXIT_UNCONFIRMED'):self.runner.tick(self.config)
        self.assertEqual(self.launch.call_count,1)
        self.advance()
        self.owned.return_value={999}
        with self.assertRaisesRegex(BridgeError,'PROFILE_BUSY'):self.runner.tick(self.config)
        self.owned.return_value=set()
        self.advance()
        with self.f.store.transaction() as c:c.execute('UPDATE daily_executor SET clean=0')
        with self.assertRaisesRegex(BridgeError,'CLEANUP_REQUIRED'):self.runner.tick(self.config)
        self.assertEqual(self.launch.call_count,1)


class ProcessBindingTests(unittest.TestCase):
    def test_personal_chrome_is_not_a_profile_conflict_but_owned_children_are(self):
        config={'user_data_dir':'C:/dedicated'}
        rows={10:{'Name':'chrome.exe','CommandLine':'personal','ParentProcessId':1},
              20:{'Name':'chrome.exe','CommandLine':'dedicated','ParentProcessId':1},
              21:{'Name':'python.exe','CommandLine':None,'ParentProcessId':20}}
        with patch('bridge.headless_chrome.split_commandline',side_effect=lambda line:
                   ['chrome.exe','--user-data-dir=C:/'+line]):
            self.assertEqual(owned_processes(config,rows),{20,21})
            del rows[20]
            self.assertEqual(owned_processes(config,rows,prior_pid=20),{21})

    def test_native_requires_actual_headless_profile_pid_and_process_birth(self):
        config={'mode':'headless','enabled':True,'paused':False,'binding_id':'a'*32,
                'chrome_exe':'C:/chrome.exe','user_data_dir':'C:/dedicated'}
        launch={'binding_id':'a'*32,'mode':'headless','state':'STARTED','launch_id':'b'*32,'pid':10,'process_birth':'birth'}
        args=['C:/chrome.exe','--headless','--profile-directory=Default','--user-data-dir=C:/dedicated']
        rows={12:{'Name':'python.exe','ParentProcessId':11},11:{'Name':'cmd.exe','ParentProcessId':10},
              10:{'Name':'chrome.exe','ParentProcessId':1,'CommandLine':'fixed'}}
        with patch('bridge.headless_chrome.split_commandline',return_value=args):
            value=verify_native_browser(config,launch,rows=rows,pid=12,birth=lambda _: 'birth')
            self.assertEqual(value['browser_pid'],10)
            with self.assertRaisesRegex(BridgeError,'INSTANCE_CHANGED'):
                verify_native_browser(config,launch,rows=rows,pid=12,birth=lambda _: 'reused')
            args.remove('--headless')
            with self.assertRaisesRegex(BridgeError,'MODE_CHANGED'):
                verify_native_browser(config,launch,rows=rows,pid=12,birth=lambda _: 'birth')


class CutoverTests(unittest.TestCase):
    def setUp(self):
        self.f=startup_fixture.StartupFixture();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.root=self.f.root
        self.desired={**self.f.config,'v':2,'mode':'headless','binding_id':'a'*32,'session_floor':1,
                      'extension_id':'b'*32,'user_data_dir':str(self.root/'.local/headless-lab/user-data')}
        self.service={'app_id':'app','tenant_key':'tenant','extension_id':'a'*32,'enabled':True}
        write_json(self.root/'.local/daily-service.json',self.service)
        self.plan_path=self.root/'.local/headless-lab/daily-plan.json'
        write_json(self.plan_path,{'state':'PREPARED','config':self.desired})
        for name, value in [('owned_processes',set()),('validate_metadata',None)]:
            p=patch('bridge.daily_headless_setup.'+name,return_value=value);p.start();self.addCleanup(p.stop)

    def draft(self,user):
        with self.f.store.transaction() as c:
            model=self.f.f.catalog.get('GPT-5.4-Nano')
            return DailyStore.create_draft(c,Incoming(Scope('app','tenant',user,'chat-'+user),'message-'+user,''),
                                          model,self.f.f.catalog.defaults('GPT-5.4-Nano'))

    def test_cutover_backup_and_rollback_preserve_all_topics_without_migration(self):
        # These local drafts never enter an external service or send a message.
        original=self.draft('old')
        result=cutover(self.root)
        self.assertEqual(result['code'],'DAILY_HEADLESS_ACTIVATED')
        plan=read_json(self.plan_path)
        self.assertTrue((Path(plan['activation_backup'])/'state.sqlite3').is_file())
        self.assertEqual(settings(self.root)['extension_id'],'b'*32)
        dedicated=self.draft('new')
        cutover(self.root,rollback=True)
        self.assertEqual(settings(self.root),self.f.config)
        self.assertEqual(read_json(self.root/'.local/daily-service.json'),self.service)
        with self.f.store.transaction() as c:
            self.assertEqual(self.f.store.topic(c,original['id'],original['scope']),original)
            self.assertEqual(self.f.store.topic(c,dedicated['id'],dedicated['scope']),dedicated)
            self.assertIsNone(c.execute("SELECT name FROM sqlite_master WHERE name='daily_browser_topics'").fetchone())

    def test_live_queue_prevents_any_config_cutover(self):
        self.f.f.start()
        with self.assertRaisesRegex(BridgeError,'CUTOVER_BUSY'):cutover(self.root)
        self.assertEqual(settings(self.root),self.f.config)
        self.assertEqual(read_json(self.plan_path)['state'],'PREPARED')

    def test_interrupted_activation_stays_latched_and_explicit_rollback_restores_config(self):
        original_write=write_json
        def fail_service(path,value):
            if str(path).endswith('daily-service.json') and value.get('extension_id')=='b'*32:
                raise OSError('disk write failed')
            original_write(path,value)
        with patch('bridge.daily_headless_setup.write_json',side_effect=fail_service):
            with self.assertRaises(OSError):cutover(self.root)
        self.assertEqual(read_json(self.plan_path)['state'],'ACTIVATION_INTENT')
        self.assertFalse(settings(self.root)['enabled'])
        with self.assertRaisesRegex(BridgeError,'STATE_INVALID'):cutover(self.root)
        cutover(self.root,rollback=True)
        self.assertEqual(settings(self.root),self.f.config)

    def prepare_failed_revision(self):
        plan={'state':'ROLLED_BACK','version':'1.0.25','config':self.desired}
        write_json(self.plan_path,plan)
        launch={'state':'STARTED','mode':'headless','binding_id':self.desired['binding_id'],
                'launch_id':'c'*32,'pid':100,'at':10}
        write_json(self.root/'.local/daily-headless-launch.json',launch)
        with self.f.store.transaction() as c:
            save_health(c,{'state':'STARTING','binding_id':self.desired['binding_id'],
                           'launch_id':launch['launch_id']})
        ext=self.root/'.local/headless-lab/extension';ext.mkdir(parents=True,exist_ok=True)
        write_json(ext/'manifest.json',{'version':'1.0.25','key':'original-public-key'})
        source=self.root/'extension';source.mkdir()
        for name in ('daily-headless-worker.mjs','daily-client.mjs','daily-page.mjs'):
            (ext/name).write_text('old source',encoding='utf-8')
            (source/name).write_text('fixed source',encoding='utf-8')
        (source/'daily-extension-maintenance.mjs').write_text('new maintenance dependency',encoding='utf-8')
        return launch,ext

    def test_explicit_revision_archives_failed_start_and_preserves_original_configuration(self):
        launch,ext=self.prepare_failed_revision()
        self.assertTrue(revise(self.root)['reload_required'])
        plan=read_json(self.plan_path)
        self.assertEqual(plan['state'],'PREPARED');self.assertEqual(plan['version'],'1.0.26')
        self.assertEqual(read_json(Path(plan['revision_backup'])/'daily-headless-launch.json'),launch)
        self.assertFalse((self.root/'.local/daily-headless-launch.json').exists())
        self.assertNotEqual(plan['config']['binding_id'],launch['binding_id'])
        self.assertEqual(read_json(ext/'manifest.json')['key'],'original-public-key')
        self.assertEqual((ext/'daily-extension-maintenance.mjs').read_text(encoding='utf-8'), 'new maintenance dependency')
        self.assertEqual((ext/'daily-client.mjs').read_text(encoding='utf-8'), 'fixed source')
        self.assertEqual((Path(plan['revision_backup'])/'daily-client.mjs').read_text(encoding='utf-8'), 'old source')
        self.assertEqual(settings(self.root),self.f.config)
        self.assertEqual(read_json(self.root/'.local/daily-service.json'),self.service)
        with self.assertRaisesRegex(BridgeError,'REVISION_NOT_PERMITTED'):revise(self.root)

    def test_revision_refuses_an_unclosed_instance_or_any_previous_native_connection(self):
        launch,ext=self.prepare_failed_revision()
        with patch('bridge.daily_headless_setup.owned_processes',return_value={100}):
            with self.assertRaisesRegex(BridgeError,'PROFILE_BUSY'):revise(self.root)
        with self.f.store.transaction() as c:
            save_health(c,{'state':'CHECKING','binding_id':self.desired['binding_id'],
                           'launch_id':launch['launch_id'],'browser_pid':100})
        with self.assertRaisesRegex(BridgeError,'REVISION_NOT_PERMITTED'):revise(self.root)
        self.assertEqual(read_json(ext/'manifest.json')['version'],'1.0.25')
        self.assertEqual(read_json(self.root/'.local/daily-headless-launch.json'),launch)

    def test_revision_write_failure_preserves_old_launch_and_latches_the_partial_update(self):
        import shutil
        launch,ext=self.prepare_failed_revision()
        original=shutil.copyfile
        def fail_candidate(source,target,**kwargs):
            if Path(target).resolve()==(ext/'daily-headless-worker.mjs').resolve():raise OSError('disk')
            return original(source,target,**kwargs)
        with patch('bridge.daily_headless_setup.shutil.copyfile',side_effect=fail_candidate):
            with self.assertRaises(OSError):revise(self.root)
        self.assertEqual(read_json(self.plan_path)['state'],'REVISING')
        self.assertEqual(read_json(self.root/'.local/daily-headless-launch.json'),launch)
        self.assertEqual(settings(self.root),self.f.config)
        with self.assertRaisesRegex(BridgeError,'REVISION_NOT_PERMITTED'):revise(self.root)
