from contextlib import closing
import json
from pathlib import Path
import uuid

from bridge import attachment_followup as followup
from bridge import attachment_refresh_records as records
from bridge import attachment_refresh_review as review
from bridge.attachment_refresh import PAGE_CODE, source_version
from bridge.attachment_refresh_cycle import locked
from bridge.extension_dev import DevStore
from bridge.owner_text_entry7 import owner_text_native_host
from bridge.poe_parameters import CAPABILITY
from bridge.poe_text import history_hash
from attachment_followup_fixture import FollowupFixture
from test_attachment_runtime import RuntimeFixture


class RefreshFixture(FollowupFixture):
    attachment_contents = [('idle-refresh.txt', b'SYNTHETIC IDLE REFRESH CODE: CEDAR41\n')]

    def ready(self, **kwargs):
        # FollowupFixture keeps the active instance in self.runtime, which shadows
        # RuntimeFixture.runtime(). Explicitly use the factory for a second start.
        runtime = RuntimeFixture.runtime(self, owner_mixed=True, **kwargs)
        runtime.__enter__()
        self.gateway = runtime._gateway
        self.repo = self.gateway.repository
        self.service = self.gateway.service
        return runtime

    def setUp(self):
        super().setUp()
        followup.configure(self.root, self.origin_id)
        self.quiet()
        self.client, self.boot = str(uuid.uuid4()), str(uuid.uuid4())
        self.extension = 'a' * 32
        self.control = DevStore(self.root)
        self.report = dict(manifest_version=source_version(), background_version=source_version(), control_version=5,
            poe_permission=True, business_busy=False, owner_state='stopped', owner_code='STOPPED')
        self.control.poll(self.client, self.boot, self.extension, self.report)
        self.control.session(self.client, 5)
        self.local_review = review.inspect(self.root, self.origin_id)
        self.assertTrue(self.local_review['ok'], self.local_review)
        self.origin_before = self.store.task(self.origin_id)
        self.execution_before = dict(self.original)
        self.files_before = self.rows('attachment_files')
        self.uploads_before = self.rows('attachment_upload_jobs')

    def quiet(self):
        self.until(lambda: all(r['state'] == 'SENT' for r in self.rows('outbox')))
        self.host.close()
        self.assertTrue(self.runtime.close(5))
        self.stopped(self.runtime)

    def tx(self, action):
        return locked(self.root, action)

    def stages(self):
        with closing(self.store._open('ro')) as c:
            return records.read(c, self.origin_id)

    def create_intent(self):
        self.refresh_intent = self.tx(lambda tx: tx.prepare(self.origin_id, self.client, self.local_review['review_sha256']))
        self.params = self.refresh_intent['params']
        self.refresh_id = self.params['refresh_id']
        return self.refresh_intent

    def dispatch(self):
        self.command_id = self.control.enqueue(self.client, 'inspect-attachment-refresh', self.params)
        self.command = self.control.poll(self.client, self.boot, self.extension, self.report)['command']
        self.assertEqual(self.command['id'], self.command_id)
        self.page_job = self.tx(lambda tx: tx.page_job(self.origin_id, self.refresh_id, self.command_id, self.extension))
        return self.command

    def observation(self):
        return dict(document_id='synthetic-refreshed-document', frame_id=0, tab_id=self.original['tab_id'],
            target_url=self.original['chat_url'], history_hash=history_hash(self.page_job['args']['history']), empty_draft=True,
            attachment_evidence=followup.page_evidence(self.page_job['args']['attachment_followup']))

    def observe(self, value=None):
        return self.tx(lambda tx: tx.observe(self.origin_id, self.refresh_id, self.command_id, value or self.observation()))

    def ack(self, result=None):
        self.control.ack(self.client, self.boot, self.extension, self.command_id, result or {'ok':True, 'code':PAGE_CODE})

    def activate(self):
        return self.tx(lambda tx: tx.activate(self.origin_id, self.refresh_id, self.command_id))

    def bind(self):
        self.create_intent(); self.dispatch(); self.observe(); self.ack()
        return self.activate()

    def assert_origin_retained(self):
        self.assertEqual(self.store.task(self.origin_id), self.origin_before)
        self.assertEqual(next(r for r in self.rows('poe_execution') if r['task_id']==self.origin_id), self.execution_before)
        self.assertEqual(self.rows('attachment_files'), self.files_before)
        self.assertEqual(self.rows('attachment_upload_jobs'), self.uploads_before)

    def refreshed_host(self, *, enabled=True):
        self.host = owner_text_native_host(self.root)
        self.addCleanup(self.host.close)
        self.seq=0; self.session=None; self.run_id=None
        return self.call('hello', capabilities=[CAPABILITY] + ([records.FOLLOWUP_CAPABILITY] if enabled else []))

    def base(self):
        if getattr(self, 'job', None) and self.job.get('attachment_followup',{}).get('format') == records.FOLLOWUP_FORMAT:
            return {'task_id':self.job['task_id'], 'lease':self.job['lease'], 'document_id':self.job['attachment_followup']['document_id']}
        return super().base()
