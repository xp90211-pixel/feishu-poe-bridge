import copy
import time
import uuid
from unittest.mock import patch

from bridge.attachment_page_native import AttachmentPageProtocol, CAPABILITIES
from bridge.domain import BridgeError
from test_attachment_upload_intent import IntentFixture, request_for


class AttachmentPageNativeTests(IntentFixture):
    def protocol(self):
        self.store.set_health({**self.preview_health,'heartbeat':time.time()})
        protocol=AttachmentPageProtocol(self.repo);self.addCleanup(protocol.close)
        self.protocol_instance=protocol;self.sequence=0;self.connection={}
        self.send_native('hello',capabilities=CAPABILITIES)
        return protocol

    def send_native(self, action, **fields):
        self.sequence+=1
        request={'v':6,'action':action,'seq':self.sequence,'nonce':str(uuid.uuid4()),
            **({} if action=='hello' else self.connection),**fields}
        response=self.protocol_instance.respond(request)
        self.assertFalse(response['poe_send_enabled']);self.assertFalse(response['file_selection_enabled'])
        if action=='hello':self.connection={k:response[k] for k in ('session','run_id')}
        return response

    def transfer(self):
        candidate=self.send_native('candidate')['candidate']
        result=self.send_native('start',**self.job);offer=result['offer'];frames=[]
        for seq in range(13):
            result_frame=self.send_native('frame',task_id=self.task_id,transfer_id=offer['transfer_id'],context_id=offer['context_id'],
                tab_id=self.job['tab_id'],document_id=self.job['document_id'],frame_seq=seq)['frame']
            frames.append(result_frame)
            if result_frame['kind']=='end':break
        self.assertEqual(frames[-1]['kind'],'end')
        return candidate,result['job'],offer,frames

    def test_candidate_is_readonly_frozen_and_omits_identity_paths_and_file_payloads(self):
        protocol=self.protocol();first=self.send_native('candidate')['candidate'];copy_of=copy.deepcopy(first)
        self.assertEqual(set(first),{'task_id','question','history','target_url','history_sha256'})
        self.assert_preserved('QUEUED');self.assertEqual(self.intent_audits(),[])
        first['question']='changed';first['history'].clear()
        self.assertEqual(self.send_native('candidate')['candidate'],copy_of)
        protocol.close();self.assert_preserved('QUEUED')

    def test_actual_frames_and_bound_browser_job_lead_to_one_disabled_intent_receipt(self):
        protocol=self.protocol();candidate,job,offer,frames=self.transfer()
        self.assertEqual(job,{**candidate,'tab_id':self.job['tab_id'],'document_id':self.job['document_id']})
        self.assertEqual(frames[0]['manifest']['total_bytes'],39814)
        self.assertEqual(len(frames[0]['manifest']['files']),3)
        request=request_for(job,offer,frames[0]['manifest'])
        receipt=self.send_native('intent',task_id=self.task_id,request=request)['receipt']
        self.assertFalse(receipt['file_selection_enabled']);self.assertFalse(receipt['poe_send_enabled'])
        self.assertEqual(self.send_native('status')['status']['state'],'OPEN')
        protocol.close();self.reviewed();self.assertEqual(self.proof()['permit'],receipt['intent_id'])

    def test_start_requires_same_session_candidate_before_any_bytes_or_claim(self):
        self.protocol()
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_PAGE_CANDIDATE_REQUIRED'):
            self.send_native('start',**self.job)
        self.assert_preserved('QUEUED');self.assertEqual(self.intent_audits(),[])

    def test_changed_candidate_after_read_does_not_claim_a_task(self):
        protocol=self.protocol();self.send_native('candidate')
        original=protocol.host._page_candidate
        def changed(*args):
            result=original(*args);result['question']='other question';return result
        with patch.object(protocol.host,'_page_candidate',changed):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_PAGE_CANDIDATE_CHANGED'):self.send_native('start',**self.job)
        self.assert_preserved('QUEUED')

    def test_version_capabilities_extra_fields_and_boolean_sequences_are_rejected(self):
        for change in ({'v':5},{'seq':True},{'capabilities':['attachment_bytes_v1']},{'path':'arbitrary'}):
            protocol=AttachmentPageProtocol(self.repo);self.addCleanup(protocol.close)
            with self.assertRaises(BridgeError):
                protocol.respond({'v':6,'action':'hello','seq':1,'nonce':str(uuid.uuid4()),'capabilities':CAPABILITIES,**change})
            self.assertIsNone(protocol.host);self.assert_preserved('QUEUED')

    def test_foreign_session_is_rejected_after_hello_without_claiming(self):
        self.protocol();self.connection['session']='0'*32
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_PAGE_NATIVE_SESSION_INVALID'):self.send_native('candidate')
        self.assert_preserved('QUEUED')

    def test_replayed_envelope_stops_running_task_without_reissuing_intent(self):
        protocol=self.protocol();_,job,offer,frames=self.transfer()
        message={'v':6,'action':'intent','seq':self.sequence+1,'nonce':str(uuid.uuid4()),**self.connection,
            'task_id':self.task_id,'request':request_for(job,offer,frames[0]['manifest'])}
        protocol.respond(message)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_PAGE_NATIVE_SEQUENCE_INVALID'):protocol.respond(message)
        self.reviewed()

    def test_a_second_intent_request_with_new_envelope_also_stops_without_new_receipt(self):
        self.protocol();_,job,offer,frames=self.transfer();request=request_for(job,offer,frames[0]['manifest'])
        self.send_native('intent',task_id=self.task_id,request=request)
        request['request_id']='a'*32
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_UPLOAD_INTENT_ALREADY_RECORDED'):
            self.send_native('intent',task_id=self.task_id,request=request)
        self.reviewed()

    def reject_frame_change(self,field,value):
        self.protocol();self.send_native('candidate');offer=self.send_native('start',**self.job)['offer']
        fields={'task_id':self.task_id,'transfer_id':offer['transfer_id'],'context_id':offer['context_id'],
            'tab_id':self.job['tab_id'],'document_id':self.job['document_id'],'frame_seq':0}
        fields[field]=value
        with self.assertRaises(BridgeError):self.send_native('frame',**fields)
        self.reviewed(journal=False)

    def test_foreign_task_frame_stops_claim_and_keeps_original_notice(self):
        self.reject_frame_change('task_id','a'*32)

    def test_foreign_document_frame_stops_claim_and_keeps_original_notice(self):
        self.reject_frame_change('document_id','foreign-document')

    def test_cancel_after_bytes_closes_host_and_notifies_once(self):
        self.protocol();self.transfer()
        self.assertEqual(self.send_native('cancel',task_id=self.task_id)['cancelled'],True)
        self.reviewed(journal=False)
