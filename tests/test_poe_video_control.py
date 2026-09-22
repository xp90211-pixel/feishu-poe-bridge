"""Fixed video control transactions on synthetic SDK intake and control rows."""
from copy import deepcopy
import json
import sqlite3
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import uuid

from bridge.domain import BridgeError
from bridge.extension_dev import DevControlHost, DevStore, validate_report
from bridge.poe_video_control import enqueue_video_command
from bridge.poe_video_start import ACTION, STARTED_CODE
from bridge.poe_video_wire import encode
import test_poe_video_start as helpers


class VideoControlTests(unittest.TestCase):
    for _name in ('setUp','rows','values','initialize','event','register','pending','synthetic_cost',
                  'state','gateway','consume','update_health','command','control_rows'):
        locals()[_name]=getattr(helpers.VideoStartTests,_name)

    def enqueue(self,params=None,**options):
        return self.control.enqueue(self.target.browser_instance,ACTION,params or self.params,**options)

    def poll(self,**changes):
        report={**self.report,**changes.pop('report',{})}
        return self.control.poll(changes.get('instance',self.target.browser_instance),changes.get('boot',self.boot),
                                 changes.get('extension',self.target.extension_id),report)

    def ready_command(self):
        with self.synthetic_cost():return self.enqueue()

    def test_control_six_and_seven_reports_do_not_infer_video_preflight(self):
        from bridge.debug_preflight import automation_capability
        for version in (6,7):
            with self.subTest(control_version=version):
                validate_report({**self.report,'control_version':version})
                self.assertFalse(automation_capability('video')['automatic_start_supported'])
        for version in (True,0,8,99,'6','7'):
            with self.assertRaises(BridgeError):validate_report({**self.report,'control_version':version})

    def test_default_cost_refuses_before_any_command_or_business_write(self):
        before=self.state();control=self.control_rows()
        with self.assertRaisesRegex(BridgeError,'COST_BOUND_UNAVAILABLE'):self.enqueue()
        self.assertEqual(self.state(),before);self.assertEqual(self.control_rows(),control)

    def test_missing_control_store_does_not_initialize_any_database(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            with self.assertRaises((BridgeError,OSError,sqlite3.Error)):
                enqueue_video_command(root,self.target.browser_instance,self.params,clock=lambda:self.now)
            self.assertEqual(list(root.iterdir()),[])

    def test_target_id_and_deadline_are_frozen_before_return_and_business_is_readonly(self):
        before=self.state()
        cid=self.ready_command()
        self.assertEqual(cid,self.target.command_id)
        row=self.control_rows()['commands'][0]
        self.assertEqual(row[:4],(cid,self.target.browser_instance,self.boot,ACTION))
        self.assertEqual(json.loads(row[4]),self.params)
        self.assertEqual(row[5:],(190.0,'QUEUED',None))
        self.assertEqual(self.state(),before)

    def test_wrong_instance_and_invalid_ttl_cannot_write_a_command(self):
        before=self.control_rows()
        with self.assertRaises(BridgeError):
            enqueue_video_command(self.root,str(uuid.uuid4()),self.params,clock=lambda:self.now)
        for ttl in (True,0,121,1.5,'2'):
            with self.assertRaises(BridgeError):self.enqueue(ttl=ttl)
        self.assertEqual(self.control_rows(),before)

    def test_committed_command_is_not_recreated_after_a_lost_caller_receipt(self):
        self.ready_command();before=self.control_rows()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'ALREADY_RECORDED'):self.enqueue()
        self.assertEqual(self.control_rows(),before)

    def test_new_command_id_cannot_replay_the_same_task_after_recorded_failure(self):
        cid=self.ready_command()
        with self.control.db() as c:
            c.execute("UPDATE commands SET state='DONE',result=? WHERE id=?",
                      (json.dumps({'ok':False,'code':'SYNTHETIC_STOP'}),cid))
        params=deepcopy(self.params);params['target']['command_id']=str(uuid.uuid4())
        before=self.control_rows()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'TASK_ALREADY_RECORDED'):self.enqueue(params)
        self.assertEqual(self.control_rows(),before)

    def test_expired_unresolved_old_command_still_blocks_new_video(self):
        self.command(state='DISPATCHED',command_id=str(uuid.uuid4()),deadline=1)
        before=self.control_rows()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'PREVIOUS_COMMAND_UNRESOLVED'):self.enqueue()
        self.assertEqual(self.control_rows(),before)

    def test_source_change_before_enqueue_leaves_no_command(self):
        (self.root/'bridge/native_host.py').write_text('# another synthetic source\n',encoding='utf-8')
        with self.assertRaisesRegex(BridgeError,'SOURCE_CHANGED'):self.enqueue()
        self.assertEqual(self.control_rows()['commands'],[])

    def test_insert_failure_rolls_back_without_consuming_a_new_command_id(self):
        # SQLite failure occurs before commit, so there is provably no command.
        with self.control.db() as c:
            c.execute("CREATE TRIGGER fail_synthetic_insert BEFORE INSERT ON commands BEGIN SELECT RAISE(ABORT,'SYNTHETIC_INSERT_FAILURE'); END")
        before=self.state()
        with self.synthetic_cost(),self.assertRaisesRegex(sqlite3.Error,'SYNTHETIC_INSERT_FAILURE'):self.enqueue()
        self.assertEqual(self.control_rows()['commands'],[]);self.assertEqual(self.state(),before)

    def test_expiry_at_the_final_enqueue_check_prevents_insert(self):
        calls=0
        def clock():
            nonlocal calls
            calls+=1
            return self.now if calls<3 else 190
        before=self.control_rows()
        with self.synthetic_cost(),self.assertRaisesRegex(BridgeError,'EXPIRED'):
            enqueue_video_command(self.root,self.target.browser_instance,self.params,clock=clock)
        self.assertEqual(self.control_rows(),before)

    def test_dispatch_is_persisted_before_delivery_and_lost_delivery_is_not_replayed(self):
        cid=self.ready_command();before=self.state()
        with self.synthetic_cost():reply=self.poll()
        self.assertEqual(reply['command']['id'],cid)
        self.assertEqual(self.control.result(cid)['state'],'DISPATCHED')
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.state(),before)

    def test_default_cost_recheck_records_one_failure_before_dispatch(self):
        cid=self.ready_command();before=self.state()
        self.assertIsNone(self.poll()['command'])
        result=self.control.result(cid)
        self.assertEqual(result['state'],'DONE');self.assertFalse(result['result']['ok'])
        self.assertIn('COST_BOUND_UNAVAILABLE',result['result']['code'])
        self.assertIsNone(self.poll()['command']);self.assertEqual(self.state(),before)

    def test_new_control_report_busy_cannot_use_the_old_idle_report(self):
        cid=self.ready_command()
        with self.synthetic_cost():reply=self.poll(report={'business_busy':True})
        self.assertIsNone(reply['command'])
        self.assertEqual(self.control.result(cid)['result']['code'],'POE_VIDEO_START_CLIENT_BUSY')

    def test_permission_withdrawn_in_the_new_poll_prevents_dispatch(self):
        cid=self.ready_command()
        with self.synthetic_cost():reply=self.poll(report={'poe_permission':False})
        self.assertIsNone(reply['command'])
        self.assertEqual(self.control.result(cid)['result']['code'],'POE_VIDEO_START_EXTENSION_CHANGED')

    def test_source_change_after_enqueue_stops_the_original_command(self):
        cid=self.ready_command()
        (self.root/'bridge/native_host.py').write_text('# changed after enqueue\n',encoding='utf-8')
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.control.result(cid)['result']['code'],'POE_VIDEO_START_SOURCE_CHANGED')

    def test_worker_restart_does_not_dispatch_the_old_video_target(self):
        cid=self.ready_command()
        self.assertIsNone(self.poll(boot=str(uuid.uuid4()))['command'])
        self.assertEqual(self.control.result(cid)['result']['code'],'DEV_WORKER_CHANGED')

    def test_stale_gateway_or_changed_target_prevents_dispatch(self):
        cid=self.ready_command();self.update_health(updated_at_ms=int((self.now-5)*1000))
        with self.synthetic_cost():reply=self.poll()
        self.assertIsNone(reply['command'])
        self.assertEqual(self.control.result(cid)['result']['code'],'POE_VIDEO_START_GATEWAY_STALE')

    def test_command_deadline_prevents_dispatch_without_changing_used_slot(self):
        with self.synthetic_cost():cid=self.enqueue(ttl=1)
        before=self.state();self.now+=1
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.control.result(cid)['state'],'EXPIRED_NOT_DISPATCHED')
        self.assertEqual(self.state(),before)

    def test_only_matching_video_start_ack_can_mark_a_successful_control_result(self):
        cid=self.ready_command()
        with self.synthetic_cost():self.poll()
        for result in ({'ok':True,'code':'DEV_PROBE_OK'},{'ok':False,'code':STARTED_CODE}):
            with self.assertRaisesRegex(BridgeError,'RECEIPT_MISMATCH'):
                self.control.ack(self.target.browser_instance,self.boot,self.target.extension_id,cid,result)
        self.assertEqual(self.control.result(cid)['state'],'DISPATCHED')
        self.control.ack(self.target.browser_instance,self.boot,self.target.extension_id,cid,{'ok':True,'code':STARTED_CODE})
        self.assertEqual(self.control.result(cid)['state'],'DONE')
        self.assertEqual(self.values('job')[0]['phase'],'QUEUED')

    def test_new_host_can_only_observe_a_lost_dispatch_until_it_expires(self):
        cid=self.ready_command()
        host=DevControlHost(self.root,'chrome-extension://'+self.target.extension_id+'/',clock=lambda:self.now)
        frame={'v':10,'action':'poll','nonce':str(uuid.uuid4()),'client_id':self.target.browser_instance,
               'boot_id':self.boot,'report':self.report}
        with self.synthetic_cost():reply=host.respond(frame)
        self.assertEqual(reply['command']['id'],cid)
        replacement=DevControlHost(self.root,'chrome-extension://'+self.target.extension_id+'/',clock=lambda:self.now)
        self.assertIsNone(replacement.respond({**frame,'nonce':str(uuid.uuid4())})['command'])
        self.now=191
        self.assertEqual(self.control.result(cid)['state'],'UNKNOWN')
        self.assertEqual(len(self.control_rows()['commands']),1)
