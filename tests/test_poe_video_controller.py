"""Synthetic runtime-owned command registration and unknown-return cleanup."""
from contextlib import closing
import json
import sqlite3
import threading
import unittest
from unittest.mock import patch
import uuid

from bridge.domain import BridgeError
from bridge.extension_dev import DevStore
from bridge.lock import ProcessLock
from bridge.poe_video_control import enqueue_video_command
from bridge.poe_video_entry import serve
from bridge.poe_video_start import SOURCE_FILES,source_state
from bridge.poe_video_wire import VERSION
from bridge.poe_video_request import CAPABILITY
from bridge import poe_video_service as service
import test_poe_video_runtime as helpers

REAL_COST_CHECK=service.require_video_cost_bound


class VideoControllerTests(unittest.TestCase):
    for _name in ('rows','values','initialize','event','register','pending','synthetic_cost','state',
                  'make_runtime','started','stop','health','wait_for','free_locks'):
        locals()[_name]=getattr(helpers.VideoRuntimeTests,_name)

    def setUp(self):
        helpers.VideoRuntimeTests.setUp(self)
        self.enterContext(self.synthetic_cost())
        for name in SOURCE_FILES:
            path=self.root/name;path.parent.mkdir(parents=True,exist_ok=True)
            path.write_text(json.dumps({'version':'0.6.44'}) if name.endswith('manifest.json')
                            else '# Synthetic source, never loaded as code.\n',encoding='utf-8')
        self.source=source_state(self.root)[0]
        self.instance,self.boot=str(uuid.uuid4()),str(uuid.uuid4());self.extension='a'*32
        self.report={'manifest_version':'0.6.44','background_version':'0.6.44','control_version':6,
                     'poe_permission':True,'business_busy':False,'owner_state':'stopped','owner_code':'STOPPED'}
        self.control=DevStore(self.root,clock=lambda:self.now)
        self.control.poll(self.instance,self.boot,self.extension,self.report);self.control.session(self.instance,5)

    def commands(self):
        with closing(sqlite3.connect(self.control.path)) as c:
            c.row_factory=sqlite3.Row
            return [dict(r) for r in c.execute('SELECT * FROM commands ORDER BY rowid')]

    def ready(self):
        runtime,barrier=self.started();runtime.accept(self.event())
        return runtime,barrier

    def start(self,runtime,**changes):
        args={'browser_instance':self.instance,'extension_id':self.extension,'tab_id':17,
              'document_id':'synthetic-document','source_sha256':self.source}
        return runtime.start_native(**{**args,**changes})

    def test_pending_intake_does_not_create_a_target_command_or_authorization(self):
        runtime,barrier=self.started()
        with self.assertRaisesRegex(BridgeError,'INTAKE_REQUIRED'):self.start(runtime)
        self.assertFalse(runtime.status['target_bound']);self.assertEqual(self.commands(),[])
        self.assertEqual(self.values('grant'),[]);self.assertEqual(self.rows('tasks'),[])
        self.stop(runtime,barrier)

    def test_source_edit_before_binding_creates_no_start_record(self):
        runtime,barrier=self.ready()
        (self.root/'bridge/native_host.py').write_text('# modified synthetic source\n',encoding='utf-8')
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):self.start(runtime)
        self.assertFalse(runtime.status['target_bound']);self.assertEqual(self.commands(),[])
        self.assertEqual(self.values('grant')[0]['used'],1);self.stop(runtime,barrier)

    def test_invalid_target_or_ttl_is_rejected_before_target_publication(self):
        runtime,barrier=self.ready()
        for changes in ({'browser_instance':'invalid'},{'extension_id':'*'},{'tab_id':True},
                        {'document_id':''},{'ttl':True},{'ttl':121}):
            with self.assertRaises(BridgeError):self.start(runtime,**changes)
            self.assertFalse(runtime.status['target_bound']);self.assertEqual(self.commands(),[])
        self.stop(runtime,barrier)

    def test_one_registration_binds_current_runtime_and_original_consumed_plan(self):
        runtime,barrier=self.ready();result=self.start(runtime)
        self.assertTrue(result['command_registered']);self.assertFalse(result['video_submission_allowed'])
        self.assertFalse(result['automatic_retry']);self.assertFalse(result['video_completion_verified'])
        rows=self.commands();self.assertEqual(len(rows),1);row=rows[0]
        self.assertEqual(row['id'],result['command_id']);self.assertEqual(row['state'],'QUEUED')
        target=json.loads(row['params'])['target'];health=self.health();plan=self.values('intake')[0]
        for key in target:self.assertEqual(health[key],target[key])
        self.assertEqual(target['run_id'],runtime.run_id)
        for key in ('task_id','request_sha256','grant_id','case_id'):self.assertEqual(target[key],plan[key])
        self.assertTrue(health['connected']);self.assertEqual(self.values('execution'),[])
        self.assertEqual(self.values('grant')[0]['used'],1);self.stop(runtime,barrier)

    def test_second_start_cannot_generate_a_new_uuid_or_adopt_the_task(self):
        runtime,barrier=self.ready();self.start(runtime);before=self.commands()
        with self.assertRaisesRegex(BridgeError,'ALREADY_BOUND'):self.start(runtime)
        self.assertEqual(self.commands(),before);self.assertEqual(self.values('grant')[0]['used'],1)
        self.stop(runtime,barrier)

    def test_real_cost_verifier_stops_before_command_and_withdraws_target_health(self):
        runtime,barrier=self.ready()
        with runtime._health_mutex,patch('bridge.poe_video_service.require_video_cost_bound',REAL_COST_CHECK):
            with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.start(runtime)
        self.assertEqual(self.commands(),[]);self.assertFalse(self.health()['connected'])
        self.stop(runtime,barrier)
        self.assertIn('COST_BOUND_UNAVAILABLE',runtime.status['code'])
        self.assertEqual(self.values('grant')[0]['used'],1);self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')

    def test_control_five_refusal_is_terminal_after_first_binding(self):
        runtime,barrier=self.ready()
        self.control.poll(self.instance,self.boot,self.extension,{**self.report,'control_version':5})
        with self.assertRaisesRegex(BridgeError,'CONTROL_UPGRADE_REQUIRED'):self.start(runtime)
        self.assertFalse(self.health()['connected']);self.assertEqual(self.commands(),[])
        with self.assertRaises(BridgeError):self.start(runtime)
        self.stop(runtime,barrier);self.assertIn('CONTROL_UPGRADE_REQUIRED',runtime.status['code'])
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_lost_registration_return_preserves_committed_id_and_stops_without_retry(self):
        runtime,barrier=self.ready()
        def lost(*args,**kwargs):
            enqueue_video_command(*args,**kwargs)
            raise RuntimeError('SYNTHETIC_RETURN_LOST_AFTER_COMMIT')
        with patch('bridge.poe_video_control.enqueue_video_command',side_effect=lost) as call:
            with self.assertRaisesRegex(RuntimeError,'RETURN_LOST'):self.start(runtime)
            self.assertEqual(call.call_count,1)
        before=self.commands();self.assertEqual(len(before),1);self.assertEqual(before[0]['state'],'QUEUED')
        self.assertFalse(self.health()['connected'])
        with self.assertRaises(BridgeError):self.start(runtime)
        self.stop(runtime,barrier)
        self.assertEqual(self.commands(),before);self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(runtime.status['code'],'POE_VIDEO_NATIVE_START_UNCONFIRMED')

    def test_failure_before_registration_does_not_refund_consumed_intake(self):
        runtime,barrier=self.ready()
        with patch('bridge.poe_video_control.enqueue_video_command',side_effect=RuntimeError('SYNTHETIC_BEFORE_INSERT')):
            with self.assertRaisesRegex(RuntimeError,'BEFORE_INSERT'):self.start(runtime)
        self.assertEqual(self.commands(),[]);self.assertFalse(self.health()['connected'])
        self.stop(runtime,barrier)
        self.assertEqual(self.values('intake')[0]['state'],'CONSUMED')
        self.assertEqual(self.values('grant')[0]['used'],1);self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')

    def test_executor_lock_is_free_as_soon_as_the_fixed_command_can_be_delivered(self):
        runtime,barrier=self.ready();checked=[]
        def eager(*args,**kwargs):
            cid=enqueue_video_command(*args,**kwargs)
            with ProcessLock(self.root/'.local/browser-executor.lock'):checked.append(cid)
            return cid
        with patch('bridge.poe_video_control.enqueue_video_command',side_effect=eager):result=self.start(runtime)
        self.assertEqual(checked,[result['command_id']]);self.stop(runtime,barrier)

    def test_registered_runtime_target_reaches_guarded_native_claim_once(self):
        runtime,barrier=self.ready();self.start(runtime)
        command=self.control.poll(self.instance,self.boot,self.extension,self.report)['command']
        self.assertIsNotNone(command);target=command['params']['target'];responses=[];reads=0
        class Transport:
            def read(inner,*args):
                nonlocal reads
                reads+=1
                return {'v':VERSION,'mode':service.MODE,'capability':CAPABILITY,'action':'hello' if reads==1 else 'stop',
                    'nonce':str(uuid.uuid4()),'seq':reads,'native_session':None if reads==1 else responses[0]['native_session'],
                    **{key:target[key] for key in ('run_id','command_id','browser_instance','task_id','request_sha256')},'payload':{}}
            def write(inner,value,*args):responses.append(value)
        self.assertEqual(serve(self.root,Transport(),'chrome-extension://'+self.extension+'/',
            clock=lambda:self.now,monotonic=lambda:self.mono),0)
        self.assertEqual(responses[0]['result']['state'],'CLAIMED');self.assertEqual(len(responses),2)
        self.assertEqual(len(self.values('execution')),1);self.assertEqual(self.values('execution')[0]['phase'],'CLAIMED')
        self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED');self.assertEqual(self.values('grant')[0]['used'],1)
        self.stop(runtime,barrier)

    def test_failed_health_publication_never_registers_a_command(self):
        runtime,barrier=self.ready();original=runtime._write_health
        def write(state):
            if state=='RUNNING' and runtime._target is not None:raise RuntimeError('SYNTHETIC_HEALTH_WRITE_FAILURE')
            return original(state)
        with patch.object(runtime,'_write_health',side_effect=write):
            with self.assertRaisesRegex(RuntimeError,'HEALTH_WRITE_FAILURE'):self.start(runtime)
        self.assertEqual(self.commands(),[]);self.stop(runtime,barrier)
        self.assertEqual(runtime.status['code'],'POE_VIDEO_GATEWAY_TARGET_PUBLICATION_FAILED')
        self.assertFalse(self.health()['connected']);self.assertEqual(self.values('grant')[0]['used'],1)

    def test_two_local_controllers_serialize_to_one_fixed_command(self):
        runtime,barrier=self.ready();outcomes=[]
        def start():
            try:outcomes.append(self.start(runtime))
            except BridgeError as error:outcomes.append(error.code)
        threads=[threading.Thread(target=start) for _ in range(2)]
        for thread in threads:thread.start()
        for thread in threads:thread.join(5);self.assertFalse(thread.is_alive())
        self.assertEqual(sum(type(v) is dict for v in outcomes),1)
        self.assertIn('POE_VIDEO_GATEWAY_TARGET_ALREADY_BOUND',outcomes)
        self.assertEqual(len(self.commands()),1);self.assertEqual(self.values('grant')[0]['used'],1)
        self.stop(runtime,barrier)

    def test_sdk_disconnect_prevents_a_new_local_start(self):
        runtime,barrier=self.ready();runtime.sdk_connection('reconnecting')
        with self.assertRaisesRegex(BridgeError,'NOT_RUNNING'):self.start(runtime)
        self.assertEqual(self.commands(),[]);self.stop(runtime,barrier)
        self.assertFalse(self.health()['connected']);self.assertEqual(runtime.status['code'],'POE_VIDEO_SDK_DISCONNECTED')

    def test_shutdown_waits_for_sdk_barrier_after_a_failed_command_registration(self):
        runtime,barrier=self.ready()
        with patch('bridge.poe_video_control.enqueue_video_command',side_effect=RuntimeError('SYNTHETIC_FAILURE')):
            with self.assertRaises(RuntimeError):self.start(runtime)
        self.assertFalse(runtime.wait_closed(.03))
        with self.assertRaises(BridgeError):ProcessLock(self.root/'.local/gateway.lock').__enter__()
        self.stop(runtime,barrier);self.free_locks()
        self.assertEqual(runtime.status['workers_alive'],0);self.assertTrue(runtime.status['review_saved'])
