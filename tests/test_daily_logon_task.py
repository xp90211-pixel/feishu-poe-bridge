"""Owned scheduler lifetime, bounded restarts, and bootstrap failure visibility."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch, Mock
import xml.etree.ElementTree as ET

from bridge.daily_logon_task import definition, matches, change, invoke, NS
from bridge.domain import BridgeError


class LogonTaskTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='daily logon ')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.sid = 'S-1-5-21-123-1001'
        self.xml = definition(self.root, self.sid)

    def test_exact_current_user_background_contract_and_disabled_identity(self):
        self.assertTrue(matches(self.root,self.sid,self.xml))
        tree=ET.fromstring(self.xml)
        tree.find('{'+NS+'}Settings/{'+NS+'}Enabled').text='false'
        self.assertTrue(matches(self.root,self.sid,ET.tostring(tree,encoding='unicode')))
        self.assertIn('--scheduled',self.xml)
        self.assertEqual(tree.find('{'+NS+'}Actions/{'+NS+'}Exec/{'+NS+'}Arguments').text,
                         '-X utf8 "'+str(self.root/'scripts/daily-login.py')+'" --scheduled')

    def test_other_identity_elevation_password_limits_and_extra_triggers_are_rejected(self):
        for old,new in ((self.sid,'S-1-5-21-456-1001'),('LeastPrivilege','HighestAvailable'),
                        ('InteractiveToken','Password'),('PT0S','PT72H'),('IgnoreNew','Parallel'),
                        ('<StopIfGoingOnBatteries>false','<StopIfGoingOnBatteries>true'),
                        ('<RunOnlyIfIdle>false','<RunOnlyIfIdle>true'),
                        ('<RunOnlyIfNetworkAvailable>false','<RunOnlyIfNetworkAvailable>true'),
                        ('--scheduled','--manual')):
            with self.subTest(new=new):self.assertFalse(matches(self.root,self.sid,self.xml.replace(old,new)))
        self.assertFalse(matches(self.root,self.sid,self.xml.replace('</Triggers>','<TimeTrigger/></Triggers>')))
        self.assertFalse(matches(self.root,self.sid,self.xml.replace('</Settings>','<RestartOnFailure/></Settings>')))
        self.assertFalse(matches(self.root,self.sid,self.xml.replace('</LogonTrigger>','<StartBoundary>2030-01-01T00:00:00</StartBoundary></LogonTrigger>')))
        self.assertFalse(matches(self.root,self.sid,self.xml.replace('<ExecutionTimeLimit>PT0S</ExecutionTimeLimit>','<ExecutionTimeLimit>PT72H</ExecutionTimeLimit>',1)))
        self.assertFalse(matches(self.root/'other',self.sid,self.xml))

    def test_register_failure_or_foreign_task_cannot_fall_back_to_another_entry(self):
        before={'present':True,'matches':False}
        with patch('bridge.daily_logon_task.invoke',return_value=before) as call:
            with self.assertRaisesRegex(BridgeError,'DAILY_LOGON_TASK_CONFLICT'):change(self.root,'Install')
        self.assertEqual(call.call_count,1)
        before={'present':False,'user_sid':self.sid}
        with patch('bridge.daily_logon_task.invoke',side_effect=[before,BridgeError('DAILY_LOGON_TASK_ACCESS_DENIED')]) as call:
            with self.assertRaisesRegex(BridgeError,'DAILY_LOGON_TASK_ACCESS_DENIED'):change(self.root,'Install')
        self.assertEqual(call.call_count,2)

    def test_omitted_xml_defaults_require_actual_typed_properties_and_resolved_sid(self):
        tree=ET.fromstring(self.xml)
        settings=tree.find('{'+NS+'}Settings')
        settings.remove(settings.find('{'+NS+'}RunOnlyIfIdle'))
        trigger=tree.find('{'+NS+'}Triggers/{'+NS+'}LogonTrigger/{'+NS+'}UserId')
        trigger.text='LOCAL\\synthetic-user'
        xml=ET.tostring(tree,encoding='unicode')
        self.assertFalse(matches(self.root,self.sid,xml))
        contract={'Settings/RunOnlyIfIdle':'false','Triggers/LogonTrigger/UserId':self.sid}
        self.assertTrue(matches(self.root,self.sid,xml,contract))
        self.assertFalse(matches(self.root,self.sid,xml,{**contract,'Settings/RunOnlyIfIdle':'true'}))
        self.assertFalse(matches(self.root,self.sid,xml,{**contract,'Triggers/LogonTrigger/UserId':'S-1-5-21-999'}))

    def test_only_exact_legacy_task_can_upgrade_without_reenabling_disabled_task(self):
        legacy = definition(self.root, self.sid, revision=1, enabled=False)
        self.assertFalse(matches(self.root, self.sid, legacy))
        self.assertTrue(matches(self.root, self.sid, legacy, revision=1))
        before = {'present': True, 'matches': False, 'owned': True, 'legacy_matches': True,
                  'enabled': False, 'user_sid': self.sid, 'task_xml': legacy}
        after = {**before, 'matches': True}
        with patch('bridge.daily_logon_task.invoke', side_effect=[before, after]) as invoke:
            self.assertEqual(change(self.root, 'Upgrade'), after)
        self.assertEqual(invoke.call_args.args[1], 'Install')
        payload = invoke.call_args.args[2]
        self.assertEqual(payload['expected_xml'], legacy)
        self.assertTrue(matches(self.root, self.sid, payload['xml']))
        self.assertIn('<Enabled>false</Enabled>', payload['xml'])

    def test_legacy_enabled_task_is_not_mistaken_for_already_upgraded(self):
        before = {'present': True, 'matches': False, 'owned': True, 'enabled': True,
                  'user_sid': self.sid, 'task_xml': definition(self.root, self.sid, revision=1)}
        with patch('bridge.daily_logon_task.invoke', side_effect=[before, {**before, 'matches': True}]) as invoke:
            change(self.root, 'Install')
        self.assertEqual(invoke.call_count, 2)
        with patch('bridge.daily_logon_task.invoke', return_value=before) as invoke:
            with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_UPGRADE_REQUIRED'):
                change(self.root, 'Run')
        self.assertEqual(invoke.call_count, 1)

    def test_v4_runs_at_normal_priority_and_rejects_changed_or_duplicate_priority(self):
        self.assertIn('<Priority>5</Priority>', self.xml)
        for value in ('0', '1', '7', '10'):
            with self.subTest(value=value):
                changed = self.xml.replace('<Priority>5</Priority>', f'<Priority>{value}</Priority>')
                self.assertFalse(matches(self.root, self.sid, changed, {'Settings/Priority': '5'}))
        duplicate = self.xml.replace('</Settings>', '<Priority>5</Priority></Settings>')
        self.assertFalse(matches(self.root, self.sid, duplicate))

    def test_omitted_priority_requires_typed_com_value_for_current_and_legacy_tasks(self):
        for revision, priority in ((1, '7'), (2, '7'), (3, '7'), (4, '5')):
            with self.subTest(revision=revision):
                xml = definition(self.root, self.sid, revision=revision)
                xml = xml.replace(f'<Priority>{priority}</Priority>', '')
                self.assertFalse(matches(self.root, self.sid, xml, revision=revision))
                self.assertTrue(matches(self.root, self.sid, xml, {'Settings/Priority': priority}, revision=revision))
                self.assertFalse(matches(self.root, self.sid, xml, {'Settings/Priority': '1'}, revision=revision))

    def test_registered_v3_default_priority_is_owned_and_upgrade_preserves_disabled_state(self):
        helper = self.root / 'scripts/daily-logon-task.ps1'
        helper.parent.mkdir(); helper.write_text('# fixture')
        legacy = definition(self.root, self.sid, revision=3, enabled=False).replace('<Priority>7</Priority>', '')
        response = {'ok': True, 'present': True, 'enabled': False, 'user_sid': self.sid,
                    'task_xml': legacy, 'contract': {'Settings/Priority': '7'}}
        with patch('bridge.daily_logon_task.subprocess.run', return_value=Mock(returncode=0, stdout=json.dumps(response))):
            before = invoke(self.root)
        self.assertTrue(before['owned'])
        self.assertFalse(before['matches'])
        self.assertEqual(before['legacy_revision'], 3)
        with patch('bridge.daily_logon_task.invoke', side_effect=[before, {**before, 'matches': True}]) as call:
            change(self.root, 'Upgrade')
        payload = call.call_args.args[2]
        self.assertEqual(payload['expected_xml'], legacy)
        self.assertTrue(matches(self.root, self.sid, payload['xml']))
        self.assertIn('<Enabled>false</Enabled>', payload['xml'])
        self.assertIn('<Priority>5</Priority>', payload['xml'])

    def test_restart_policy_requires_both_exact_bounded_fields(self):
        for old, new in (('<Count>3</Count>', '<Count>255</Count>'),
                         ('<Interval>PT1M</Interval>', '<Interval>PT1S</Interval>'),
                         ('<Count>3</Count>', ''),
                         ('<Count>3</Count>', '<Count>3</Count><Count>3</Count>')):
            with self.subTest(new=new):
                self.assertFalse(matches(self.root, self.sid, self.xml.replace(old, new)))
        legacy = definition(self.root, self.sid, revision=1)
        self.assertFalse(matches(self.root, self.sid, legacy.replace('--scheduled', '--manual'), revision=1))

    def test_periodic_recovery_is_the_same_owned_task_and_v2_is_exactly_migratable(self):
        tree = ET.fromstring(self.xml)
        triggers = tree.find('{'+NS+'}Triggers')
        self.assertEqual([node.tag.split('}')[-1] for node in triggers], ['LogonTrigger', 'TimeTrigger'])
        recovery = triggers[1]
        self.assertEqual(recovery.find('{'+NS+'}Repetition/{'+NS+'}Interval').text, 'PT1M')
        self.assertIsNone(recovery.find('{'+NS+'}Repetition/{'+NS+'}Duration'))
        for old, new in (('<Interval>PT1M</Interval>', '<Interval>PT1S</Interval>'),
                         ('<StopAtDurationEnd>false</StopAtDurationEnd>', '<StopAtDurationEnd>true</StopAtDurationEnd>'),
                         ('2026-01-01T00:00:00', '2026-01-02T00:00:00')):
            self.assertFalse(matches(self.root, self.sid, self.xml.replace(old, new)))
        v2 = definition(self.root, self.sid, revision=2)
        self.assertTrue(matches(self.root, self.sid, v2, revision=2))
        self.assertFalse(matches(self.root, self.sid, v2))

    def test_repetition_default_omitted_by_windows_still_requires_typed_false(self):
        xml = self.xml.replace('<StopAtDurationEnd>false</StopAtDurationEnd>', '')
        key = 'Triggers/TimeTrigger/Repetition/StopAtDurationEnd'
        self.assertFalse(matches(self.root, self.sid, xml))
        self.assertTrue(matches(self.root, self.sid, xml, {key: 'false'}))
        self.assertFalse(matches(self.root, self.sid, xml, {key: 'true'}))
        self.assertFalse(matches(self.root, self.sid, xml.replace('</Repetition>', '<Duration>PT1H</Duration></Repetition>'), {key: 'false'}))

    def test_helper_gets_structured_input_without_shell_or_execution_policy_change(self):
        helper=self.root/'scripts/daily-logon-task.ps1';helper.parent.mkdir();helper.write_text('# fixture')
        response={'ok':True,'present':False,'user_sid':self.sid}
        with patch('bridge.daily_logon_task.subprocess.run',return_value=Mock(returncode=0,stdout=json.dumps(response))) as run:
            invoke(self.root,'Install',{'xml':self.xml})
        args,kw=run.call_args
        self.assertFalse(kw['shell']);self.assertNotIn('-ExecutionPolicy',args[0])
        self.assertEqual(json.loads(kw['input'])['xml'],self.xml)
        self.assertNotIn(self.xml,' '.join(args[0]))

    def test_bootstrap_import_failure_is_recorded_before_any_project_code(self):
        script=Path(__file__).resolve().parents[1]/'scripts/daily-login.py'
        spec=importlib.util.spec_from_file_location('daily_bootstrap_fixture',script)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);module.ROOT=self.root
        with patch.object(sys,'argv',[str(script),'--scheduled']), patch.dict(sys.modules,{'bridge.daily_startup':None}):
            self.assertEqual(module.main(),2)
        entry=json.loads((self.root/'.local/daily-login-entry.json').read_text())
        self.assertEqual(entry['code'],'DAILY_LOGIN_BOOTSTRAP_FAILED')
        self.assertEqual(entry['mode'],'scheduled')
        self.assertEqual(set(entry),{'at','pid','mode','code'})

    def test_slow_scheduler_call_is_bounded_and_uncertain_actions_are_not_retried(self):
        helper = self.root / 'scripts/daily-logon-task.ps1'
        helper.parent.mkdir(); helper.write_text('# fixture')
        for mode in ('Inspect', 'Install', 'Disable', 'Run'):
            with self.subTest(mode=mode), patch('bridge.daily_logon_task.subprocess.run',
                    side_effect=subprocess.TimeoutExpired('scheduler helper', 60)) as run:
                with self.assertRaisesRegex(BridgeError, 'DAILY_LOGON_TASK_UNAVAILABLE'):
                    invoke(self.root, mode, {'expected_xml': self.xml})
                self.assertEqual(run.call_count, 1)
                self.assertEqual(run.call_args.kwargs['timeout'], 60)

    def test_worker_entry_does_not_overwrite_scheduled_entry(self):
        script=Path(__file__).resolve().parents[1]/'scripts/daily-login.py'
        spec=importlib.util.spec_from_file_location('daily_bootstrap_worker_fixture',script)
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module);module.ROOT=self.root
        module.record('DAILY_LOGIN_ENTRY_STARTED','scheduled')
        module.record('DAILY_LOGIN_ENTRY_STARTED','worker')
        self.assertEqual(json.loads((self.root/'.local/daily-login-entry.json').read_text())['mode'],'scheduled')
        self.assertEqual(json.loads((self.root/'.local/daily-login-worker-entry.json').read_text())['mode'],'worker')


if __name__=='__main__':unittest.main()
