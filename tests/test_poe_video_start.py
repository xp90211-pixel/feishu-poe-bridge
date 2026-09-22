"""Prospective control-6 source checks; all code/files/control rows are fixtures."""
from contextlib import closing
from copy import deepcopy
from dataclasses import asdict, replace
import json
import sqlite3
import unittest
import uuid
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.extension_dev import DevStore, ACTIONS
from bridge.lock import ProcessLock
from bridge.poe_video_host import VideoHost
from bridge.poe_video_native import HEALTH_FORMAT, HEALTH_KEY
from bridge.poe_video_records import canonical, digest
from bridge.poe_video_request import CAPABILITY, ENTRY_URL
from bridge.poe_video_service import MODE
from bridge.poe_video_start import ACTION, SOURCE_FILES, STARTED_CODE, inspect_video_start, source_state, validate_video_target
from bridge.poe_video_wire import VideoNativeTarget
import test_poe_video_gateway as helpers


class VideoStartTests(unittest.TestCase):
    rows = helpers.VideoGatewayTests.rows
    values = helpers.VideoGatewayTests.values
    initialize = helpers.VideoGatewayTests.initialize
    event = helpers.VideoGatewayTests.event
    register = helpers.VideoGatewayTests.register
    pending = helpers.VideoGatewayTests.pending
    synthetic_cost = helpers.VideoGatewayTests.synthetic_cost
    state = helpers.VideoGatewayTests.state
    gateway = helpers.VideoGatewayTests.gateway
    consume = helpers.VideoGatewayTests.consume

    def setUp(self):
        helpers.VideoGatewayTests.setUp(self)
        with self.synthetic_cost():self.consume(self.gateway())
        for name in SOURCE_FILES:
            path=self.root/name;path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'version':'0.6.44'}) if name.endswith('manifest.json')
                            else '# Synthetic source fixture, never executed.\n',encoding='utf-8')
        source,_=source_state(self.root);plan=self.values('intake')[0]
        self.target=VideoNativeTarget(self.task_id,plan['request_sha256'],self.grant_id,self.plan['case_id'],
            '8'*32,str(uuid.uuid4()),str(uuid.uuid4()),'a'*32,source,17,'synthetic-document')
        self.params={'url':ENTRY_URL,'intake_id':self.plan['id'],'plan_sha256':self.plan_sha,'target':asdict(self.target)}
        self.boot=str(uuid.uuid4())
        self.report={'manifest_version':'0.6.44','background_version':'0.6.44','control_version':6,
                     'poe_permission':True,'business_busy':False,'owner_state':'stopped','owner_code':'STOPPED'}
        self.control=DevStore(self.root,clock=lambda:self.now)
        # The future report is inserted as synthetic SQL, never passed off as
        # an implemented current client or as an original Chrome observation.
        with self.control.db() as c:
            c.execute('INSERT INTO clients VALUES(?,?,?,?,?)',(self.target.browser_instance,self.target.extension_id,
                      self.boot,json.dumps(self.report),self.now))
            c.execute('INSERT INTO sessions VALUES(?,?)',(self.target.browser_instance,190))
        self.update_health()

    def update_health(self, **changes):
        health={**asdict(self.target),'format':HEALTH_FORMAT,'scope':self.owner.key(),'mode':MODE,
                'capability':CAPABILITY,'connected':True,'state':'RUNNING','updated_at_ms':int(self.now*1000),**changes}
        with self.store.transaction() as c:
            c.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)',(HEALTH_KEY,canonical(health)))

    def inspect(self,phase='enqueue',params=None,**options):
        return inspect_video_start(self.root,params or self.params,phase=phase,clock=lambda:self.now,**options)

    def command(self, state='DISPATCHED', result=None, deadline=175, params=None, command_id=None):
        with self.control.db() as c:
            c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,?)',
                (command_id or self.target.command_id,self.target.browser_instance,self.boot,ACTION,
                 json.dumps(params or self.params),deadline,state,json.dumps(result) if result is not None else None))

    def control_rows(self):
        path=self.control.path
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True)) as c:
            return {t:c.execute('SELECT * FROM '+t+' ORDER BY 1').fetchall() for t in ('clients','sessions','commands')}

    def claim(self):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            host=VideoHost(self.store,self.owner,executor_lock=executor,clock=lambda:self.now)
            with self.synthetic_cost():return host.claim(self.task_id)

    def test_video_action_is_registered_but_autostart_remains_unavailable(self):
        from bridge.debug_preflight import automation_capability
        self.assertIn(ACTION,ACTIONS)
        self.assertFalse(automation_capability('video')['automatic_start_supported'])

    def test_default_cost_check_leaves_both_databases_and_slot_unchanged(self):
        before=self.state();control=self.control_rows()
        with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.inspect()
        self.assertEqual(self.state(),before);self.assertEqual(self.control_rows(),control)

    def test_enqueue_inspection_is_readonly_and_is_not_submission_authority(self):
        before=self.state();control=self.control_rows()
        with self.synthetic_cost():result=self.inspect()
        self.assertEqual(result['code'],'POE_VIDEO_START_SOURCE_READY');self.assertTrue(result['read_only'])
        self.assertFalse(result['task_claimed']);self.assertFalse(result['video_submission_allowed'])
        self.assertFalse(result['automatic_start_verified'])
        self.assertEqual(self.state(),before);self.assertEqual(self.control_rows(),control)

    def test_alternate_bot_or_extra_script_fields_are_rejected(self):
        for value in ({**self.params,'url':'https://poe.com/GPT-5.4-Nano'},
                      {**self.params,'script':'synthetic-not-executed'},
                      {**self.params,'target':{**self.params['target'],'tab_id':True}}):
            with self.assertRaises(BridgeError):validate_video_target(value)

    def test_source_edit_is_detected_before_control_or_business_use(self):
        (self.root/'bridge/native_host.py').write_text('# changed synthetic fixture\n',encoding='utf-8')
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):self.inspect()

    def test_missing_source_does_not_hash_as_a_valid_empty_project(self):
        (self.root/'bridge/native_host.py').unlink()
        with self.assertRaisesRegex(BridgeError,'SOURCE_MISSING'):self.inspect()

    def test_current_control_five_cannot_masquerade_as_video_capability(self):
        with self.control.db() as c:
            c.execute('UPDATE clients SET report=?',(json.dumps({**self.report,'control_version':5}),))
        with self.assertRaisesRegex(BridgeError,'CONTROL_UPGRADE_REQUIRED'):self.inspect()

    def test_missing_permission_or_wrong_deployment_is_rejected(self):
        for changes in ({'poe_permission':False},{'background_version':'0.0.1'}):
            with self.control.db() as c:c.execute('UPDATE clients SET report=?',(json.dumps({**self.report,**changes}),))
            with self.assertRaisesRegex(BridgeError,'EXTENSION_CHANGED'):self.inspect()

    def test_oversized_report_is_rejected_without_decoding(self):
        with self.control.db() as c:c.execute('UPDATE clients SET report=?',('x'*32769,))
        with self.assertRaisesRegex(BridgeError,'CLIENT_INVALID'):self.inspect()

    def test_expired_or_infinite_control_session_cannot_start(self):
        for expires in (150,float('inf')):
            with self.control.db() as c:c.execute('UPDATE sessions SET expires=?',(expires,))
            with self.assertRaisesRegex(BridgeError,'CONTROL_SESSION_REQUIRED'):self.inspect()

    def test_unresolved_expired_control_command_still_blocks_enqueue(self):
        other=deepcopy(self.params);other['target']['command_id']=str(uuid.uuid4())
        self.command(state='DISPATCHED',deadline=149,params=other,command_id=other['target']['command_id'])
        with self.assertRaisesRegex(BridgeError,'PREVIOUS_COMMAND_UNRESOLVED'):self.inspect()

    def test_same_task_cannot_get_another_command_after_completed_failure(self):
        other=deepcopy(self.params);other['target']['command_id']=str(uuid.uuid4())
        self.command(state='DONE',result={'ok':False,'code':'SYNTHETIC_STOP'},deadline=149,
                     params=other,command_id=other['target']['command_id'])
        with self.assertRaisesRegex(BridgeError,'TASK_ALREADY_RECORDED'):self.inspect()

    def test_dispatch_requires_exact_committed_control_command(self):
        with self.assertRaisesRegex(BridgeError,'COMMAND_CHANGED'):self.inspect('dispatch')
        self.command()
        with self.synthetic_cost():result=self.inspect('dispatch',origin='chrome-extension://'+'a'*32+'/')
        self.assertEqual(result['boot_id'],self.boot);self.assertEqual(self.rows('tasks')[0]['state'],'QUEUED')

    def test_wrong_native_origin_or_worker_boot_is_rejected(self):
        self.command()
        with self.assertRaisesRegex(BridgeError,'ORIGIN_CHANGED'):self.inspect('dispatch',origin='chrome-extension://'+'b'*32+'/')
        with self.control.db() as c:c.execute('UPDATE clients SET boot_id=?',(str(uuid.uuid4()),))
        with self.assertRaisesRegex(BridgeError,'COMMAND_CHANGED'):self.inspect('dispatch')

    def test_queued_command_or_masked_nonnull_result_cannot_dispatch(self):
        self.command(state='QUEUED')
        with self.assertRaisesRegex(BridgeError,'NOT_DISPATCHED'):self.inspect('dispatch')
        with self.control.db() as c:c.execute("UPDATE commands SET state='DISPATCHED',result=?",('x'*257,))
        with self.assertRaisesRegex(BridgeError,'NOT_DISPATCHED'):self.inspect('dispatch')

    def test_claimed_task_cannot_repeat_start_inspection(self):
        self.command();self.claim()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'RECONNECT_REJECTED'):self.inspect('dispatch')

    def test_active_job_keeps_grant_deadline_after_successful_start_ack(self):
        self.command(state='DONE',result={'ok':True,'code':STARTED_CODE},deadline=145);self.claim()
        with self.control.db() as c:c.execute('UPDATE sessions SET expires=140')
        with self.synthetic_cost():result=self.inspect('active')
        self.assertEqual(result['grant_expires'],200);self.assertEqual(self.values('grant')[0]['used'],1)

    def test_unknown_start_result_does_not_continue_even_with_live_grant(self):
        self.command(deadline=145);self.claim()
        with self.assertRaisesRegex(BridgeError,'COMMAND_UNCONFIRMED'):self.inspect('active')
        with self.control.db() as c:c.execute("UPDATE commands SET state='DONE',result=?",(json.dumps({'ok':1,'code':STARTED_CODE}),))
        with self.assertRaisesRegex(BridgeError,'COMMAND_UNCONFIRMED'):self.inspect('active')

    def test_health_target_change_or_exact_five_second_gap_stops(self):
        self.command()
        with self.synthetic_cost():
            self.update_health(document_id='changed-document')
            with self.assertRaisesRegex(BridgeError,'GATEWAY_CHANGED'):self.inspect('dispatch')
            self.update_health(updated_at_ms=145000)
            with self.assertRaisesRegex(BridgeError,'GATEWAY_STALE'):self.inspect('dispatch')

    def test_case_hash_or_source_message_request_change_is_rejected(self):
        with self.synthetic_cost():
            params=deepcopy(self.params);params['plan_sha256']='f'*64
            with self.assertRaisesRegex(BridgeError,'INTAKE_CHANGED'):self.inspect(params=params)
            params=deepcopy(self.params);params['target']['request_sha256']='e'*64
            with self.assertRaisesRegex(BridgeError,'INTAKE_CHANGED'):self.inspect(params=params)

    def test_source_change_during_business_inspection_is_detected(self):
        import bridge.poe_video_start as start
        original=start.source_state;calls=0
        def changing(root):
            nonlocal calls
            calls+=1
            if calls==2:(self.root/'bridge/native_host.py').write_text('# changed in inspection\n',encoding='utf-8')
            return original(root)
        with self.synthetic_cost(),patch.object(start,'source_state',side_effect=changing):
            with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):self.inspect()
