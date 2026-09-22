import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import uuid

from bridge.domain import BridgeError
from bridge.extension_dev import DevControlHost, DevStore, validate_params
from bridge.native_protocol import read_message, write_message

ORIGIN = 'chrome-extension://' + 'a'*32 + '/'
REPORT = dict(manifest_version='0.6.24', background_version='0.6.24', control_version=1,
              poe_permission=False, business_busy=False, owner_state='stopped', owner_code='NOT_CONNECTED')


class ExtensionDevTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.now = 2000.
        self.client, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.host = DevControlHost(self.root, ORIGIN, lambda: self.now)
        self.store = self.host.store

    def poll(self, host=None, **changes):
        request = dict(v=10, action='poll', nonce=str(uuid.uuid4()), client_id=self.client,
                       boot_id=self.boot, report=REPORT.copy())
        request.update(changes)
        return (host or self.host).respond(request)

    def ready(self):
        self.poll()
        self.store.session(self.client, 5)

    def ack(self, command_id, result=None, host=None, **changes):
        request = dict(v=10, action='ack', nonce=str(uuid.uuid4()), client_id=self.client, boot_id=self.boot,
                       command_id=command_id, result=result or dict(ok=True, code='DEV_PROBE_OK'))
        request.update(changes)
        return (host or self.host).respond(request)

    def test_idle_heartbeat_does_not_create_session_or_touch_business_state(self):
        (self.root/'.local').mkdir()
        business = self.root/'.local/state.sqlite3'
        business.write_bytes(b'unrelated business state')
        reply = self.poll()
        self.assertFalse(reply['active'])
        self.assertIsNone(reply['command'])
        self.assertFalse(self.store.status()[0]['session_active'])
        self.assertEqual(business.read_bytes(), b'unrelated business state')

    def test_origin_and_message_validation(self):
        for origin in ('', 'https://poe.com/', 'chrome-extension://*/*'):
            with self.assertRaises(BridgeError):
                DevControlHost(self.root, origin)
        for changes in ({'v': True}, {'script': 'anything'}, {'report': {**REPORT, 'control_version': True}}, {'nonce': ''}):
            with self.assertRaises(BridgeError):
                self.poll(**changes)

    def test_saved_daily_diagnostic_receipt_is_bounded_and_does_not_touch_business(self):
        self.ready()
        cid=self.store.enqueue(self.client,'read-daily-diagnostic',{})
        self.poll()
        value=dict(ok=True,code='DAILY_EXECUTOR_TAB_CHANGED',recorded_at_ms=123,tab_id=29,owned_tab_id=29)
        for bad in ({**value,'question':'private'}, {**value,'tab_id':True}, {**value,'recorded_at_ms':2000001}):
            with self.assertRaises(BridgeError):self.ack(cid,bad)
        self.ack(cid,value)
        self.assertEqual(self.store.result(cid)['result'],value)
        self.assertFalse((self.root/'.local/state.sqlite3').exists())

    def test_no_cross_instance_identity_or_origin(self):
        self.poll()
        with self.assertRaises(BridgeError):
            self.poll(client_id=str(uuid.uuid4()))
        other = DevControlHost(self.root, 'chrome-extension://'+'b'*32+'/', lambda: self.now)
        with self.assertRaises(BridgeError):
            self.poll(other)

    def test_window_diagnostic_is_fixed_read_only_metadata(self):
        self.ready()
        cid=self.store.enqueue(self.client,'read-daily-window',{})
        self.poll()
        value=dict(ok=True,code='DAILY_WINDOW_OBSERVED',observed_at_ms=123,
            tab_id=29,owned_tab_id=29,window_id=8,owned_window_id=8,focused_window_id=9,focused_tab_id=30,
            window_state='minimized',window_focused=False,window_tab_count=1,exclusive=True,creation_pending=False)
        creation=dict(phase='WINDOW_OBSERVED',returned_window_id=8,returned_tab_id=29,returned_tab_count=1,
            observed_window_id=8,observed_tab_id=29,observed_tab_window_id=8,window_type='normal',
            window_state='minimized',window_focused=False,window_tab_count=1,window_incognito=False,tab_incognito=False,
            initial_minimize_attempted=True)
        value['creation']=creation
        for bad in ({**value,'url':'private'}, {**value,'window_id':True}, {**value,'window_tab_count':-1},
                    {**value,'observed_at_ms':2000001}, {**value,'window_state':'hidden'}, {**value,'exclusive':1},
                    {**value,'creation':{**creation,'url':'private'}}, {**value,'creation':{**creation,'returned_window_id':True}}):
            with self.assertRaises(BridgeError):self.ack(cid,bad)
        self.ack(cid,value)
        self.assertEqual(self.store.result(cid)['result'],value)
        self.assertFalse((self.root/'.local/state.sqlite3').exists())
        with self.assertRaises(BridgeError):validate_params('read-daily-window',{'window_id':9})

    def test_commands_require_recent_specific_instance_and_live_session(self):
        with self.assertRaises(BridgeError):
            self.store.session(self.client, 1)
        self.poll()
        with self.assertRaises(BridgeError):
            self.store.enqueue(self.client, 'probe', {})

        self.store.session(self.client, 1)
        self.now += 91
        with self.assertRaises(BridgeError):
            self.store.enqueue(self.client, 'probe', {})

    def test_group_trace_receipt_has_only_bounded_metadata_and_no_business_mutation(self):
        self.ready()
        cid=self.store.enqueue(self.client,'read-daily-group',{})
        self.poll()
        row=dict(at=100,phase='WAIT_ANSWER',tab_id=29,window_id=8,group_id=7,work_tab_id=30,
            focused_window_id=8,focused_tab_id=30,collapsed=False,active=False,frozen=False,discarded=False)
        trace=dict(started_at=100,finished_at=None,sample_count=1,frozen_seen=False,active_seen=False,
            work_tab_changed=False,focus_changed=False,observation_failed=False,rows=[row])
        value=dict(ok=True,code='DAILY_GROUP_OBSERVED',observed_at_ms=200,current=row,creation_pending=False,trace=trace)
        for bad in ({**value,'url':'private'}, {**value,'current':{**row,'phase':[]}},
                    {**value,'current':{**row,'work_tab_id':True}}, {**value,'current':{**row,'at':201}},
                    {**value,'trace':{**trace,'rows':[row]*97}}, {**value,'trace':{**trace,'sample_count':True}}):
            with self.assertRaises(BridgeError):self.ack(cid,bad)
        self.ack(cid,value)
        self.assertEqual(self.store.result(cid)['result'],value)
        self.assertFalse((self.root/'.local/state.sqlite3').exists())
        with self.assertRaises(BridgeError):validate_params('read-daily-group',{'script':'anything'})

    def test_only_narrow_commands_and_exact_target_urls(self):
        cases = [('eval', {}), ('reload', {}), ('probe', {'extra': 1}),
                 ('connect-owner-text', {'tab_id': True, 'url': 'https://poe.com/GPT-5.4-Nano'}),
                 ('connect-owner-text', {'tab_id': 1, 'url': 'https://poe.com/GPT-5.4-Nano?extra'}),
                 ('connect-owner-text', {'tab_id': 1, 'url': 'chrome://extensions/'}),
                 ('connect-owner-text', {'tab_id': 1, 'url': 'https://poe.com/OtherBot'})]
        for action, params in cases:
            with self.assertRaises(BridgeError):
                validate_params(action, params)
        validate_params('connect-owner-text', {'tab_id': 17, 'url': 'https://poe.com/GPT-5.4-Nano'})

    def test_dispatch_is_durable_and_not_replayed_after_host_crash(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'probe', {})
        self.assertEqual(self.poll()['command']['id'], cid)
        self.assertEqual(self.store.result(cid)['state'], 'DISPATCHED')
        replacement = DevControlHost(self.root, ORIGIN, lambda: self.now)
        self.assertIsNone(self.poll(replacement)['command'])
        self.now += 91
        self.assertEqual(self.store.result(cid)['state'], 'UNKNOWN')

    def test_single_outstanding_command_and_unmatched_receipt_rejected(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'probe', {})
        with self.assertRaises(BridgeError):
            self.store.enqueue(self.client, 'probe', {})
        with self.assertRaises(BridgeError):
            self.ack(cid)
        self.poll()
        with self.assertRaises(BridgeError):
            self.ack(str(uuid.uuid4()))
        self.ack(cid)
        self.assertEqual(self.store.result(cid)['state'], 'DONE')
        with self.assertRaises(BridgeError):
            self.ack(cid)

    def test_expired_queue_never_executes(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'probe', {}, ttl=2)
        self.now += 3
        self.assertIsNone(self.poll()['command'])
        self.assertEqual(self.store.result(cid)['state'], 'EXPIRED_NOT_DISPATCHED')

    def test_ending_session_cancels_queued_command_without_replaying(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'probe', {})
        self.store.session(self.client, 0)
        self.assertFalse(self.poll()['active'])
        self.assertEqual(self.store.result(cid)['result']['code'], 'DEV_SESSION_ENDED')

    def test_old_worker_target_never_executes_after_revival(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'probe', {})
        host = DevControlHost(self.root, ORIGIN, lambda: self.now)
        self.assertIsNone(self.poll(host, boot_id=str(uuid.uuid4()))['command'])
        self.assertEqual(self.store.result(cid)['result']['code'], 'DEV_WORKER_CHANGED')

    def test_reload_ack_is_not_success_until_new_worker_version_matches(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'reload', {'expected_version': '0.6.24'})
        self.poll()
        self.ack(cid, dict(ok=True, code='DEV_RELOAD_READY'))
        self.poll()
        self.assertEqual(self.store.result(cid)['state'], 'RELOAD_REQUESTED')
        host = DevControlHost(self.root, ORIGIN, lambda: self.now)
        self.poll(host, boot_id=str(uuid.uuid4()))
        self.assertEqual(self.store.result(cid)['result']['code'], 'DEV_RELOAD_VERIFIED')

    def test_reload_wrong_version_or_missing_revival_is_not_success(self):
        self.ready()
        cid = self.store.enqueue(self.client, 'reload', {'expected_version': '0.6.25'})
        self.poll()
        self.ack(cid, dict(ok=True, code='DEV_RELOAD_READY'))
        self.poll(DevControlHost(self.root, ORIGIN, lambda: self.now), boot_id=str(uuid.uuid4()))
        self.assertFalse(self.store.result(cid)['result']['ok'])

    def test_native_process_framing_uses_actual_origin_and_rejects_protocol_switch(self):
        request = dict(v=10, action='poll', nonce=str(uuid.uuid4()), client_id=self.client,
                       boot_id=self.boot, report=REPORT.copy())
        stream = io.BytesIO()
        write_message(stream, request)
        write_message(stream, dict(v=1, action='ping', nonce='legacy'))
        proc = subprocess.run([sys.executable, '-c',
            'import sys; from bridge.native_host import main; root=sys.argv.pop(1); raise SystemExit(main(root))',
            str(self.root), ORIGIN], input=stream.getvalue(), capture_output=True, timeout=10)
        self.assertEqual(proc.returncode, 2, proc.stderr)
        output = io.BytesIO(proc.stdout)
        self.assertEqual(read_message(output)['mode'], 'project_extension_dev')
        self.assertEqual(read_message(output)['code'], 'NATIVE_SESSION_VERSION_MISMATCH')
        self.assertEqual(list(self.root.glob('.local/state*')), [])


if __name__ == '__main__':
    unittest.main()
