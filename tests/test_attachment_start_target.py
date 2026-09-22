import json
import time
import uuid
import unittest
from importlib.util import find_spec
from unittest.mock import patch

from bridge.attachment_acceptance import PNG_FORMAT, PDF_FORMAT, FORMAT
from bridge.attachment_formats import PNG, PDF, TXT
from bridge.attachment_start_target import inspect_attachment_start_target, validate_png_target
from bridge.domain import BridgeError
from bridge.extension_dev import DevStore
from bridge.poe_test import ENTRY
from png_fixture import png_bytes
from pdf_fixture import pdf_bytes
import test_attachment_acceptance_native as acceptance_checks
import test_attachment_completion_browser_process as browser_checks
from test_attachment_question_submit import QuestionSubmitFixture


class AttachmentStartTargetTests(QuestionSubmitFixture):
    attachment_profile = PNG
    attachment_contents = [('target.png', png_bytes())]
    case_format = PNG_FORMAT
    registered_acceptance = True
    expected_task_binding = True
    attachment_answer = '3'
    budget = 2
    action = 'connect-png-attachment'
    control_version = 2
    enqueue = acceptance_checks.AcceptanceNativeTests.enqueue

    def test_bound_task_runs_through_real_native_pipe_and_local_page(self):
        browser_checks.AttachmentCompletionBrowserProcessTests.scenario(self, 'success')

    def target(self):
        return dict(tab_id=17, url=ENTRY, task_id=self.task_id,
                    case_id=self.repo.case['case_id'], case_sha256=self.repo.case_sha256)

    def state(self):
        return {table: self.rows(table) for table in ('tasks', 'poe_execution', 'poe_text_grants',
                'attachment_upload_grants', 'attachment_upload_jobs', 'review_audit', 'outbox')}

    def inspect(self, target=None):
        before = self.state()
        try:
            return inspect_attachment_start_target(self.root, target or self.target(), self.attachment_profile)
        finally:
            self.assertEqual(self.state(), before)

    def test_exact_target_is_read_only_and_does_not_claim_or_refund(self):
        result = self.inspect()
        self.assertEqual(result['code'], 'ATTACHMENT_START_TARGET_READY')
        self.assertEqual(result['target'], self.target())
        self.assertTrue(result['read_only'])
        self.assertFalse(result['task_claimed'])
        self.assertFalse(result['poe_send_enabled'])

    def test_case_identity_or_hash_changed_is_rejected_without_adoption(self):
        for key, value in (('case_id', '0' * 32), ('case_sha256', '0' * 64)):
            with self.subTest(key=key), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_START_CASE_CHANGED'):
                self.inspect({**self.target(), key: value})

    def test_another_task_is_not_selected_from_the_queue(self):
        with self.assertRaises(BridgeError):
            self.inspect({**self.target(), 'task_id': '0' * 32})

    def test_expired_upload_permit_is_not_extended(self):
        with self.store.transaction() as connection:
            connection.execute('UPDATE attachment_upload_grants SET expires=? WHERE consumed_task_id=?',
                               (time.time() - 1, self.task_id))
        with self.assertRaises(BridgeError):
            self.inspect()

    def test_nonqueued_tasks_cannot_start_and_unknowns_are_preserved(self):
        for state in ('RUNNING', 'NEEDS_REVIEW', 'CANCELLED', 'SUCCEEDED'):
            with self.store.transaction() as connection:
                connection.execute('UPDATE tasks SET state=? WHERE id=?', (state, self.task_id))
            with self.subTest(state=state), self.assertRaises(BridgeError):
                self.inspect()

    def test_existing_execution_proof_is_not_cleared(self):
        with self.store.transaction() as connection:
            connection.execute("INSERT INTO poe_execution(task_id,phase,updated) VALUES(?,'ATTACHMENT_BOUND',?)",
                               (self.task_id, time.time()))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_START_REVIEW_REQUIRED'):
            self.inspect()

    def test_other_pending_task_stops_start_without_cancelling_it(self):
        with self.store.transaction() as connection:
            old = connection.execute('SELECT id FROM tasks WHERE id<>?', (self.task_id,)).fetchone()
            self.assertIsNotNone(old)
            connection.execute("UPDATE tasks SET state='NEEDS_REVIEW' WHERE id=?", (old['id'],))
        with self.assertRaises(BridgeError):
            self.inspect()

    def test_start_target_rejects_extra_code_urls_and_wrong_types(self):
        for change in ({'script': 'alert(1)'}, {'url': 'chrome-extension://anything/popup.html'},
                       {'url': ENTRY + '?x=1'}, {'tab_id': True}, {'tab_id': 0}, {'case_sha256': 'x' * 64}):
            with self.subTest(change=change), self.assertRaises(BridgeError):
                validate_png_target({**self.target(), **change})

    def test_wrong_format_cannot_adopt_the_task_or_create_a_command(self):
        control, instance, _ = self.control()
        before = self.state()
        for profile, action in ((TXT, 'connect-txt-attachment'), (PDF, 'connect-pdf-attachment'), (PNG, 'connect-png-attachment')):
            if profile == self.attachment_profile:
                continue
            with self.subTest(profile=profile), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH'):
                control.enqueue(instance, action, self.target())
        self.assertEqual(self.state(), before)
        with control.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 0)

    def control(self, version=None):
        control = DevStore(self.root)
        instance, boot = str(uuid.uuid4()), str(uuid.uuid4())
        control.poll(instance, boot, 'a' * 32, dict(manifest_version='0.6.28', background_version='0.6.28',
            control_version=self.control_version if version is None else version, poe_permission=True, business_busy=False,
            owner_state='stopped', owner_code='STOPPED'))
        control.session(instance, 5)
        return control, instance, boot

    def test_native_command_cannot_be_queued_for_old_worker(self):
        control, instance, _ = self.control(self.control_version - 1)
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'DEV_CONTROL_UPGRADE_REQUIRED'):
            control.enqueue(instance, self.action, self.target())
        self.assertEqual(self.state(), before)

    def test_control_six_preserves_the_original_attachment_start_contract(self):
        control,instance,_=self.control(6)
        before=self.state()
        cid=control.enqueue(instance,self.action,self.target())
        self.assertEqual(control.result(cid)['state'],'QUEUED')
        self.assertEqual(self.state(),before)

    def test_same_task_gets_no_second_start_even_after_failed_ack(self):
        control, instance, boot = self.control()
        before = self.state()
        first = control.enqueue(instance, self.action, self.target())
        with control.db() as connection:
            connection.execute("UPDATE commands SET state='DISPATCHED' WHERE id=?", (first,))
        control.ack(instance, boot, 'a' * 32, first, {'ok': False, 'code': 'DEV_HOST_DISCONNECTED'})
        with self.assertRaisesRegex(BridgeError, 'DEV_ATTACHMENT_START_ALREADY_RECORDED'):
            control.enqueue(instance, self.action, self.target())
        self.assertEqual(self.state(), before)
        with control.db() as connection:
            self.assertEqual(connection.execute('SELECT COUNT(*) FROM commands').fetchone()[0], 1)

    def test_same_task_recorded_under_another_format_is_not_reissued(self):
        control, instance, boot = self.control()
        first = control.enqueue(instance, self.action, self.target())
        other = 'connect-txt-attachment' if self.action != 'connect-txt-attachment' else 'connect-pdf-attachment'
        with control.db() as connection:
            connection.execute("UPDATE commands SET action=?,state='DISPATCHED' WHERE id=?", (other, first))
        before = self.state()
        with self.assertRaisesRegex(BridgeError, 'DEV_ATTACHMENT_START_ALREADY_RECORDED'):
            control.enqueue(instance, self.action, self.target())
        self.assertEqual(self.state(), before)


class TxtStartTargetTests(AttachmentStartTargetTests):
    attachment_profile = TXT
    attachment_contents = [('first.txt', b'SYNTHETIC CODE: PINE57'), ('second.txt', b'SYNTHETIC NUMBER: 42')]
    case_format = FORMAT
    attachment_answer = 'PINE57'
    action = 'connect-txt-attachment'
    control_version = 3


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser is not installed')
class PdfStartTargetTests(AttachmentStartTargetTests):
    attachment_profile = PDF
    attachment_contents = [('target.pdf', pdf_bytes())]
    case_format = PDF_FORMAT
    attachment_answer = 'CEDAR84'
    action = 'connect-pdf-attachment'
    control_version = 3
