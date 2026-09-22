import io
import struct
from unittest.mock import patch

from bridge.attachment_acceptance_entry import prepared,acceptance_status,InitialFrameTransport,run_acceptance
from bridge.attachment_acceptance import AttachmentAcceptanceRepository
from bridge.attachment_submission import AttachmentSubmissionService
from bridge.domain import BridgeError
from bridge.native_protocol import read_message
from test_attachment_acceptance_gateway import AcceptanceRuntimeFixture
from test_attachment_schema7 import Schema7Fixture


class AcceptanceEntryTests(AcceptanceRuntimeFixture):
    budget=2
    def test_status_is_readonly_and_does_not_initialize_grants_start_gateway_or_claim_tasks(self):
        before=self.snapshot();result=acceptance_status(self.root)
        self.assertTrue(result['ok'],result);self.assertFalse(result['gateway_started']);self.assertFalse(result['poe_send_enabled'])
        self.assertEqual(self.snapshot(),before);self.assertEqual(self.used(),1)

    def test_registered_entry_accepts_last_already_charged_question_without_refunding(self):
        self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
        self.preview_health={**self.preview_health,'attachment_acceptance_case':self.repo.case_sha256}
        self.store.set_health(self.preview_health);self.gateway.service=AttachmentSubmissionService(self.repo)
        Schema7Fixture.enqueue(self)
        self.assertEqual(self.used(),2);before=self.snapshot();prepared(self.root)
        self.assertEqual(self.snapshot(),before);self.assertEqual(self.used(),2)

    def test_exhausted_budget_without_a_bound_queued_case_is_rejected(self):
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        result=acceptance_status(self.root)
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_ACCEPTANCE_EXISTING_BUDGET_REQUIRED')

    def test_no_case_cannot_start_sdk_or_request_secret_configuration(self):
        self.case_path.write_text('{}',encoding='utf-8')
        with patch('bridge.config.load_config',side_effect=AssertionError('must not request configuration')):
            with self.assertRaisesRegex(BridgeError,'ATTACHMENT_ACCEPTANCE_CASE_INVALID'):run_acceptance(self.root)

    def test_initial_frame_is_delivered_once_before_cancellable_pipe_reads(self):
        calls=[]
        class Pipe:
            def read(self,stopped):calls.append('read');return {'next':True}
            def write(self,value,stopped):calls.append(value)
        transport=InitialFrameTransport({'first':True},Pipe())
        self.assertEqual(transport.read(),{'first':True});self.assertEqual(calls,[])
        self.assertEqual(transport.read(),{'next':True});transport.write({'reply':True})
        self.assertEqual(calls,['read',{'reply':True}])

    def test_strict_first_native_frame_rejects_duplicate_fields_nan_and_surrogates(self):
        for body in (b'{"v":9,"v":9}',b'{"x":NaN}',b'{"x":"\\ud800"}'):
            with self.subTest(body=body),self.assertRaisesRegex(BridgeError,'INVALID_NATIVE_JSON'):
                read_message(io.BytesIO(struct.pack('=I',len(body))+body),strict=True)

    def test_strict_first_frame_does_not_prefetch_the_next_frame(self):
        first=b'{"v":1,"action":"ping","nonce":"synthetic"}';second=b'{"v":9}'
        stream=io.BytesIO(struct.pack('=I',len(first))+first+struct.pack('=I',len(second))+second)
        self.assertEqual(read_message(stream,strict=True)['v'],1)
        self.assertEqual(stream.tell(),4+len(first));self.assertEqual(read_message(stream,strict=True),{'v':9})
