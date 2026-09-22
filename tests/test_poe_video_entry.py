"""Guarded Native entry with frozen synthetic sources, including real stdio."""
from copy import deepcopy
import io
import json
import os
import struct
import subprocess
import sys
import unittest
import uuid

from bridge.poe_video_entry import serve
from bridge.poe_video_request import CAPABILITY, ENTRY_URL
from bridge.poe_video_service import MODE, GENERATION
import test_poe_video_start as helpers


class VideoEntryTests(unittest.TestCase):
    rows = helpers.VideoStartTests.rows
    values = helpers.VideoStartTests.values
    initialize = helpers.VideoStartTests.initialize
    event = helpers.VideoStartTests.event
    register = helpers.VideoStartTests.register
    pending = helpers.VideoStartTests.pending
    synthetic_cost = helpers.VideoStartTests.synthetic_cost
    state = helpers.VideoStartTests.state
    gateway = helpers.VideoStartTests.gateway
    consume = helpers.VideoStartTests.consume
    update_health = helpers.VideoStartTests.update_health
    command = helpers.VideoStartTests.command
    control_rows = helpers.VideoStartTests.control_rows

    def setUp(self):
        helpers.VideoStartTests.setUp(self);self.command()
        self.origin='chrome-extension://'+'a'*32+'/'

    def hello(self):
        return {'v':14,'mode':MODE,'capability':CAPABILITY,'action':'hello','nonce':str(uuid.uuid4()),
            'seq':1,'native_session':None,'run_id':self.target.run_id,'command_id':self.target.command_id,
            'browser_instance':self.target.browser_instance,'task_id':self.task_id,
            'request_sha256':self.target.request_sha256,'payload':{}}

    def native_transport(self, actions=('hello',), *, before_read=None, first=None):
        case=self
        class Transport:
            def __init__(self):self.actions=list(actions);self.responses=[];self.reads=0
            def read(self,stopped=lambda:False):
                if before_read is not None:before_read(self.reads)
                self.reads+=1
                if not self.actions:return None
                action=self.actions.pop(0)
                if self.reads==1 and first is not None:return deepcopy(first)
                frame=case.hello();frame.update(action=action,seq=self.reads,
                    native_session=self.responses[0].get('native_session') if self.responses else None)
                if action in ('prepare','submit_intent'):
                    observation={'tab_id':17,'document_id':'synthetic-document','blocked':False,
                        'observed_at_ms':int(case.now*1000),'url':ENTRY_URL,'generation':dict(GENERATION),
                        'attachment_count':0,'message_count':0}
                    observation.update({'empty_draft':True} if action=='prepare' else {'question':case.plan['question']})
                    frame['payload']={'observation':observation}
                return frame
            def write(self,value,stopped=lambda:False):self.responses.append(deepcopy(value))
        return Transport()

    def run_entry(self,transport,origin=None):
        return serve(self.root,transport,origin or self.origin,clock=lambda:self.now,monotonic=lambda:20)

    def test_default_cost_refuses_before_native_claim_or_lease(self):
        before=self.state();control=self.control_rows();transport=self.native_transport()
        self.assertEqual(self.run_entry(transport),2)
        self.assertEqual(transport.responses[0]['code'],'POE_VIDEO_COST_BOUND_UNAVAILABLE')
        self.assertEqual(self.state(),before);self.assertEqual(self.control_rows(),control)

    def test_origin_mismatch_or_added_target_payload_cannot_claim(self):
        before=self.state();transport=self.native_transport()
        self.assertEqual(self.run_entry(transport,'chrome-extension://'+'b'*32+'/'),2)
        self.assertEqual(transport.responses[0]['code'],'POE_VIDEO_START_ORIGIN_CHANGED')
        first=self.hello();first['payload']={'target':self.params['target']}
        transport=self.native_transport(first=first);self.assertEqual(self.run_entry(transport),2)
        self.assertEqual(self.state(),before)

    def test_unknown_server_command_is_not_replaced_by_frame_fields(self):
        before=self.state();first=self.hello();first['command_id']=str(uuid.uuid4())
        transport=self.native_transport(first=first);self.assertEqual(self.run_entry(transport),2)
        self.assertEqual(transport.responses[0]['code'],'POE_VIDEO_START_COMMAND_CHANGED')
        self.assertEqual(self.state(),before)

    def test_entry_claims_once_and_eof_before_permit_only_cancels_locally(self):
        transport=self.native_transport(('hello','prepare'))
        with self.synthetic_cost():self.assertEqual(self.run_entry(transport),0)
        self.assertEqual(len(transport.responses),2);self.assertTrue(all(r['ok'] for r in transport.responses))
        self.assertEqual(self.values('execution')[0]['phase'],'PREPARED')
        self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED');self.assertEqual(self.values('grant')[0]['used'],1)
        again=self.native_transport();before=self.state()
        with self.synthetic_cost():self.assertEqual(self.run_entry(again),2)
        self.assertEqual(self.state(),before)

    def test_entry_eof_after_submit_intent_keeps_original_unknown_stage(self):
        transport=self.native_transport(('hello','prepare','submit_intent'))
        with self.synthetic_cost():self.assertEqual(self.run_entry(transport),0)
        self.assertTrue(transport.responses[-1]['video_submission_allowed'])
        self.assertEqual(self.rows('tasks')[0]['state'],'NEEDS_REVIEW')
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT')
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_source_change_between_actions_stops_without_a_permit(self):
        def change(index):
            if index==1:(self.root/'bridge/native_host.py').write_text('# changed fixture\n',encoding='utf-8')
        transport=self.native_transport(('hello','prepare'),before_read=change)
        with self.synthetic_cost():self.assertEqual(self.run_entry(transport),2)
        self.assertEqual(transport.responses[-1]['code'],'POE_VIDEO_START_SOURCE_CHANGED')
        self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')
        self.assertIsNone(self.values('execution')[0]['permit_sha256'])

    def test_unconfirmed_control_ack_after_hello_stops_before_prepare(self):
        def fail_ack(index):
            if index==1:
                with self.control.db() as c:
                    c.execute("UPDATE commands SET state='DONE',result=?",(json.dumps({'ok':False,'code':'SYNTHETIC_STOP'}),))
        transport=self.native_transport(('hello','prepare'),before_read=fail_ack)
        with self.synthetic_cost():self.assertEqual(self.run_entry(transport),2)
        self.assertEqual(transport.responses[-1]['code'],'POE_VIDEO_START_COMMAND_UNCONFIRMED')
        self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED');self.assertEqual(self.values('grant')[0]['used'],1)

    def test_entry_stop_uses_native_cleanup_without_rechecking_closed_job(self):
        transport=self.native_transport(('hello','stop'))
        with self.synthetic_cost():self.assertEqual(self.run_entry(transport),0)
        self.assertTrue(transport.responses[-1]['ok'])
        self.assertEqual(transport.responses[-1]['result']['code'],'POE_VIDEO_NATIVE_STOPPED')
        self.assertEqual(self.rows('tasks')[0]['state'],'CANCELLED')

    def child(self, frames):
        program=('import sys; from pathlib import Path; from bridge.native_host import main; '
                 'root=Path(sys.argv[1]); origin=sys.argv[2]; sys.argv=[sys.argv[0],origin]; '
                 'raise SystemExit(main(root))')
        raw=b''
        for frame in frames:
            body=json.dumps(frame,ensure_ascii=False).encode('utf-8');raw+=struct.pack('<I',len(body))+body
        result=subprocess.run([sys.executable,'-X','utf8','-c',program,str(self.root),self.origin],input=raw,
            stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=20,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        stream=io.BytesIO(result.stdout);responses=[]
        while True:
            header=stream.read(4)
            if not header:break
            self.assertEqual(len(header),4);length=struct.unpack('<I',header)[0]
            body=stream.read(length);self.assertEqual(len(body),length);responses.append(json.loads(body))
        self.assertEqual(result.stderr,b'')
        return result.returncode,responses

    @unittest.skipUnless(os.name=='nt','Windows Native host stdio required')
    def test_windows_registered_main_routes_v14_and_rejects_stale_synthetic_control(self):
        before=self.state();control=self.control_rows()
        code,responses=self.child([self.hello()])
        self.assertEqual(code,2);self.assertEqual(len(responses),1)
        self.assertEqual(responses[0]['v'],14);self.assertEqual(responses[0]['mode'],MODE)
        self.assertEqual(responses[0]['code'],'POE_VIDEO_START_CLIENT_STALE')
        self.assertEqual(self.state(),before);self.assertEqual(self.control_rows(),control)

    @unittest.skipUnless(os.name=='nt','Windows Native host stdio required')
    def test_windows_diagnostic_connection_cannot_switch_into_video(self):
        before=self.state()
        code,responses=self.child([{'v':1,'action':'ping','nonce':str(uuid.uuid4())},self.hello()])
        self.assertEqual(code,2);self.assertEqual(len(responses),2)
        self.assertEqual(responses[-1]['v'],14);self.assertEqual(responses[-1]['code'],'NATIVE_SESSION_VERSION_MISMATCH')
        self.assertEqual(self.state(),before)
