import json
import time
import uuid

from bridge.attachment_acceptance import AttachmentAcceptanceRepository,FORMAT
from bridge.attachment_transfer import canonical
from bridge.attachment_submission import AttachmentSubmissionService
from bridge.attachment_completion_native import AttachmentCompletionProtocol,serve_completion_preview
from bridge.poe_test import BOT,ENTRY,fingerprint
from test_attachment_question_submit import QuestionSubmitFixture
from test_attachment_schema7 import Schema7Fixture
import test_attachment_completion_browser_process as browser_checks


class AcceptanceNativeTests(QuestionSubmitFixture):
    registered_acceptance=True
    case_format=FORMAT
    completion_protocol=AttachmentCompletionProtocol
    serve_protocol=staticmethod(serve_completion_preview)
    budget=2  # One old text task and exactly one remaining attachment question.
    def enqueue(self):
        draft=next(row for row in self.rows('attachment_drafts') if row['id']==self.draft_id)
        manifest=json.loads(draft['manifest'])
        case={'format':self.case_format,'case_id':'b'*32,'scope':self.policy['scope'],'grant_id':self.policy['grant_id'],
            'policy_sha256':fingerprint(self.policy),'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),
            'expires_at':min(time.time()+600,self.policy['expires_at']),'max_questions':1,
            'purpose':'registered Native dispatch regression','question':manifest['question'],
            'files':[{k:file[k] for k in ('name','size','sha256','mime')} for file in manifest['files']],
            'synthetic':True,'stop_on_unknown':True}
        (self.root/'.local/attachment-acceptance.json').write_bytes(canonical(case))
        self.repo=AttachmentAcceptanceRepository(self.store,self.drafts)
        self.preview_health={**self.preview_health,'attachment_acceptance_case':self.repo.case_sha256}
        self.store.set_health(self.preview_health)
        self.gateway.service=AttachmentSubmissionService(self.repo)
        return Schema7Fixture.enqueue(self)
    def test_actual_registered_dispatch_completes_the_bound_case_and_original_reply(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'success')
    def test_registered_dispatch_ignores_collapsed_thinking_and_completes_original_reply(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'collapsed_thinking')
    def test_registered_dispatch_lost_answer_ack_keeps_completed_case_without_retry(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self,'lost_answer_ack')
    def test_expired_candidate_returns_fixed_code_without_claim_or_quota_changes(self):
        now=time.time()
        self.store.set_health({**self.preview_health,'heartbeat':now})
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_upload_grants SET created=?,expires=? WHERE consumed_task_id=?',
                (now-299,now-1,self.task_id))
        tables=['tasks','poe_execution','poe_text_grants','attachment_upload_grants','attachment_upload_jobs','review_audit']
        before={table:self.rows(table) for table in tables}
        protocol=self.completion_protocol
        class Transport:
            def __init__(self):
                self.replies=[]
                self.next={'v':protocol.version,'action':'hello','seq':1,'nonce':str(uuid.uuid4()),
                    'capabilities':protocol.capabilities}
            def read(self,stopped):
                request,self.next=self.next,None
                return request
            def write(self,value,stopped=lambda:False):
                self.replies.append(value)
                if value.get('ok'):
                    self.next={'v':protocol.version,'action':'candidate','seq':2,'nonce':str(uuid.uuid4()),
                        'session':value['session'],'run_id':value['run_id']}
        transport=Transport()
        self.assertEqual(self.serve_protocol(self.repo,transport),2)
        self.assertEqual(len(transport.replies),2)
        self.assertEqual(transport.replies[-1],{'v':protocol.version,'ok':False,'mode':'attachment_answer_completion_preview',
            'poe_send_enabled':False,'file_selection_enabled':False,'code':'ATTACHMENT_UPLOAD_GRANT_EXPIRED'})
        self.assertEqual({table:self.rows(table) for table in tables},before)
