"""Only synthetic control databases, never the live Native/Chrome instance."""
from contextlib import closing
import json
from pathlib import Path
import shutil
import subprocess
import unittest

from bridge.debug_preflight import automation_preflight
from bridge.domain import BridgeError
from bridge.extension_dev import validate_params
from bridge.poe_channels import CHANNELS, CANDIDATES, DEFAULT_BOT, channel
import test_debug_preflight as preflight_fixture
import test_extension_debug as debug_fixture

ROOT = Path(__file__).resolve().parents[1]


class MultiControlTests(unittest.TestCase):
    # Reuse the synthetic control fixture and its existing no-write checks.
    setUp = preflight_fixture.DebugPreflightTests.setUp
    poll = preflight_fixture.DebugPreflightTests.poll
    snapshot = preflight_fixture.DebugPreflightTests.snapshot
    def candidate_preflight(self, bot='Grok-4.6', workload='text'):
        before = self.snapshot()
        result = automation_preflight(self.root, workload=workload, bot_id=bot,
                                      instance=self.instance, clock=lambda:self.now)
        self.assertEqual(self.snapshot(), before)
        self.assertFalse(result['business_e2e_verified']); self.assertFalse(result['connection_verified'])
        return result

    def test_candidate_preflight_requires_control_four_and_does_not_create_authorization(self):
        for version in (1, 2, 3, 4):
            self.state['control_version'] = version; self.poll()
            result = self.candidate_preflight()
            self.assertEqual(result['ok'], version == 4)
            self.assertFalse(result['text_channel']['business_verified'])
            self.assertTrue(result['text_channel']['explicit_candidate_authorization_required'])
            self.assertFalse((self.root/'.local/poe-text-policy.json').exists())

    def test_each_candidate_fixed_target_requires_matching_id_without_aliases_or_query(self):
        for bot in CANDIDATES:
            target = {'tab_id':10, 'bot_id':bot, 'url':channel(bot).entry_url}
            validate_params('connect-owner-text', target)
            validate_params('connect-owner-text', {**target, 'url':'https://poe.com/chat/synthetic1234'})
            for patch in ({'bot_id':DEFAULT_BOT}, {'url':target['url']+'/'}, {'url':target['url']+'?q=1'},
                          {'url':'https://poe.com@evil.test/'}, {'script':'alert(1)'}):
                with self.assertRaises(BridgeError): validate_params('connect-owner-text', {**target, **patch})
            with self.assertRaises(BridgeError): validate_params('connect-owner-text', {'tab_id':10, 'url':target['url']})

    def test_control_three_cannot_enqueue_candidate_command_and_four_can(self):
        for version in (3, 4):
            self.state['control_version'] = version; self.poll(); self.store.session(self.instance, 5)
            params = {'tab_id':10,'bot_id':'muse-spark-1-1','url':channel('muse-spark-1-1').entry_url}
            if version == 3:
                with self.assertRaisesRegex(BridgeError, 'CONTROL_UPGRADE_REQUIRED'):
                    self.store.enqueue(self.instance, 'connect-owner-text', params)
            else:
                command = self.store.enqueue(self.instance, 'connect-owner-text', params)
                result = self.store.result(command)
                self.assertEqual(result['state'], 'QUEUED'); self.assertFalse(result['automatic_retry'])

    def test_control_six_keeps_candidate_preflight_and_fixed_text_command(self):
        self.state['control_version']=6;self.poll()
        self.assertTrue(self.candidate_preflight()['ok'])
        self.store.session(self.instance,5)
        params={'tab_id':10,'bot_id':'muse-spark-1-1','url':channel('muse-spark-1-1').entry_url}
        cid=self.store.enqueue(self.instance,'connect-owner-text',params)
        self.assertEqual(self.store.result(cid)['state'],'QUEUED')

    def test_candidates_cannot_preflight_attachment_or_video_modes(self):
        self.state['control_version'] = 4; self.poll()
        for workload in ('txt','pdf','png'):
            self.assertEqual(self.candidate_preflight(workload=workload)['code'], 'POE_MULTI_TEXT_ATTACHMENTS_UNAVAILABLE')
        for alias in ('Muse-Spark-1.1','Gemini-Omni-1.1-Flash','Grok-4.6/'):
            self.assertEqual(self.candidate_preflight(bot=alias)['code'], 'POE_TEXT_BOT_UNAVAILABLE')

    def test_candidate_preflight_preserves_unresolved_command_and_busy_checks(self):
        self.state['control_version'] = 4; self.state['business_busy'] = True; self.poll()
        self.assertEqual(self.candidate_preflight()['code'], 'DEBUG_BUSINESS_BUSY')
        self.state['business_busy'] = False; self.poll(); self.store.session(self.instance, 5)
        self.store.enqueue(self.instance, 'probe', {})
        self.poll()  # Dispatch before stopping; queued unexecuted commands are cancelled safely.
        self.store.session(self.instance, 0)
        self.assertEqual(self.candidate_preflight()['code'], 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')


class MultiRegistryParityTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), 'Node unavailable')
    def test_python_and_extension_whitelists_have_identical_ids_labels_urls_and_parameters(self):
        result = subprocess.run(['node','--input-type=module','-e',
            "import {TEXT_CHANNELS} from './extension/poe-text-channels.mjs'; process.stdout.write(JSON.stringify(TEXT_CHANNELS));"],
            cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=30, check=True)
        expected = [{'id':c.bot_id,'label':c.display_name,'url':c.entry_url,'parameters':bool(c.parameter_profile)} for c in CHANNELS]
        self.assertEqual(json.loads(result.stdout), expected)


class MultiDebugCycleTests(unittest.TestCase):
    setUp = debug_fixture.ExtensionDebugTests.setUp
    advance = debug_fixture.ExtensionDebugTests.advance
    run_debug = debug_fixture.ExtensionDebugTests.run_debug

    def test_candidate_cycle_preserves_exact_id_in_native_intent_and_receipt(self):
        self.report['control_version'] = 4
        self.store.poll(self.instance, self.boot, 'a' * 32, self.report)
        result = self.run_debug(mode='connect-text', workload='text', instance=self.instance,
                               tab_id=17, bot_id='muse-spark-1-1', url=channel('muse-spark-1-1').entry_url)
        self.assertTrue(result['ok']); self.assertTrue(result['connection_verified'])
        self.assertEqual(result['native_commands'][-1]['params'],
            {'tab_id':17, 'bot_id':'muse-spark-1-1', 'url':'https://poe.com/muse-spark-1-1'})
        self.assertEqual(self.operations, ['probe','connect-owner-text'])

    def test_wrong_target_and_candidate_on_attachment_stop_before_check_or_command(self):
        with self.assertRaises(BridgeError):
            self.run_debug(mode='connect-text', workload='text', instance=self.instance,
                           tab_id=17, bot_id='Muse-Spark-1.1', url='https://poe.com/muse-spark-1-1')
        with self.assertRaises(BridgeError):
            self.run_debug(mode='connect-pdf', workload='pdf', instance=self.instance, bot_id='Grok-4.6')
        self.assertEqual(self.operations, [])
