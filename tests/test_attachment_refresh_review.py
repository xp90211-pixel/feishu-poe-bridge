from contextlib import closing, redirect_stdout
import copy
from importlib.util import find_spec
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import uuid

from bridge import attachment_refresh_review as review
from bridge.attachment_acceptance import PDF_FORMAT, PNG_FORMAT
from bridge.attachment_followup import configure, PATH
from bridge.attachment_formats import PDF, PNG
from bridge.attachment_transfer import canonical, sha256
from attachment_followup_fixture import FollowupFixture
from pdf_fixture import pdf_bytes_sized
from png_fixture import png_bytes


class AttachmentRefreshReviewTests(FollowupFixture):
    attachment_contents = [('refresh-single.txt', b'SYNTHETIC REVIEW CODE: CEDAR41\n')]

    def setUp(self):
        super().setUp()
        configure(self.root, self.origin_id)
        self.quieted = False

    def quiet(self):
        if not self.quieted:
            self.until(lambda: all(r['state'] == 'SENT' for r in self.rows('outbox')))
            self.host.close()
            self.assertTrue(self.runtime.close(5))
            self.stopped(self.runtime)
            self.quieted = True

    def retained(self):
        with closing(self.store._open('ro')) as c:
            c.execute('BEGIN')
            tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
            rows = {name: [tuple(r) for r in c.execute('SELECT * FROM ' + name + ' ORDER BY rowid')]
                    for name in tables}
        files = {name: (self.root / '.local' / name).read_bytes()
                 for name in review.CONFIG_FILES if (self.root / '.local' / name).exists()}
        return rows, files

    def inspect_unchanged(self, *, ok=False, code=None, task_id=None):
        self.quiet()
        before = self.retained()
        value = review.inspect(self.root, task_id or self.origin_id)
        self.assertEqual(self.retained(), before)
        self.assertEqual(value['ok'], ok, value)
        self.assertEqual(value['local_review_passed'], ok)
        self.assertTrue(value['read_only'])
        for key in ('refresh_resume_enabled', 'browser_verified', 'runtime_idle_verified',
                    'document_binding_changed', 'poe_send_enabled', 'file_selection_enabled',
                    'quota_changed', 'automatic_retry'):
            self.assertIs(value[key], False, value)
        if code:
            self.assertEqual(value['code'], code, value)
        if not ok:
            self.assertNotIn('review', value)
        return value

    def test_completed_origin_has_stable_readonly_summary_but_no_resume_permission(self):
        first = self.inspect_unchanged(ok=True, code='ATTACHMENT_REFRESH_LOCAL_REVIEW_PASSED')
        second = self.inspect_unchanged(ok=True)
        self.assertEqual(first['review_sha256'], second['review_sha256'])
        value = first['review']
        self.assertEqual(value['completed_turns'], 1)
        self.assertEqual(value['remaining_messages'], self.budget - 2)
        self.assertEqual(value['target']['original_document_id'], self.original['document_id'])
        self.assertEqual(value['target']['chat_url'], self.original['chat_url'])
        self.assertEqual(first['review_sha256'], sha256(canonical(value)))
        self.assertNotIn(self.origin_snapshot['question'], json.dumps(first, ensure_ascii=False))
        self.assertNotIn('海星73', json.dumps(first, ensure_ascii=False))

    def test_completed_followup_is_checked_with_original_attachment_and_full_history(self):
        self.text_host()
        self.claim('one completed synthetic continuation')
        self.finish('continued synthetic answer')
        value = self.inspect_unchanged(ok=True)['review']
        self.assertEqual(value['completed_turns'], 2)
        self.assertEqual(value['used_messages'], 3)
        self.assertEqual(value['origin_task_id'], self.origin_id)

    def test_queued_running_and_unknown_followups_cannot_be_rebound(self):
        task_id = self.send('never resume this pending task')['task_id']
        self.quiet()
        for state in ('QUEUED', 'RUNNING', 'NEEDS_REVIEW'):
            with self.subTest(state=state):
                with self.store.transaction() as c:
                    c.execute('UPDATE tasks SET state=? WHERE id=?', (state, task_id))
                self.inspect_unchanged()
        self.assertEqual(self.used(), 3)

    def test_work_in_another_topic_still_blocks_the_local_idle_review(self):
        self.quiet()
        row = dict(self.store.task(self.origin_id))
        row.update(id=uuid.uuid4().hex, scope='foreign-synthetic-scope', state='QUEUED', result=None)
        with self.store.transaction() as c:
            c.execute('INSERT INTO tasks VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        self.inspect_unchanged(code='ATTACHMENT_REFRESH_WORK_PENDING')

    def test_new_attachment_draft_blocks_the_local_idle_review(self):
        self.quiet()
        # A consumed case must not admit another /files new. Seed a distinct
        # already-persisted draft only in this temporary fixture instead.
        row = next(r for r in self.rows('attachment_drafts') if r['id'] == self.origin_snapshot['draft_id'])
        row = {**row, 'id': uuid.uuid4().hex, 'anchor_message_id': 'separate-synthetic-draft',
               'state': 'OPEN', 'version': 1, 'question': '', 'manifest': None,
               'confirm_hash': None, 'confirm_expires': None, 'confirmed_at': None, 'error': None}
        with self.store.transaction() as c:
            c.execute('INSERT INTO attachment_drafts VALUES(' + ','.join('?' for _ in row) + ')', tuple(row.values()))
        self.inspect_unchanged(code='ATTACHMENT_REFRESH_DRAFT_PENDING')

    def test_unknown_origin_cannot_be_replaced_by_its_successful_looking_history(self):
        self.quiet()
        for state in ('NEEDS_REVIEW', 'CLOSED_UNCONFIRMED'):
            with self.subTest(state=state):
                with self.store.transaction() as c:
                    c.execute('UPDATE tasks SET state=? WHERE id=?', (state, self.origin_id))
                self.inspect_unchanged(code='ATTACHMENT_FOLLOWUP_ORIGIN_UNCONFIRMED')

    def test_pending_or_unknown_receipt_blocks_without_redelivery(self):
        self.quiet()
        receipt_id = sha256(('result:' + self.origin_id).encode())[:40]
        for state in ('PENDING', 'SENDING', 'DELIVERY_UNKNOWN', 'CLOSED_UNCONFIRMED'):
            with self.subTest(state=state):
                with self.store.transaction() as c:
                    c.execute('UPDATE outbox SET state=? WHERE id=?', (state, receipt_id))
                self.inspect_unchanged(code='ATTACHMENT_REFRESH_RECEIPT_UNCONFIRMED'
                                       if state == 'CLOSED_UNCONFIRMED' else 'ATTACHMENT_REFRESH_RECEIPT_PENDING')

    def test_followup_result_receipt_must_match_its_exact_target_and_content(self):
        self.text_host()
        self.claim('completed before receipt review')
        self.finish('answer with immutable receipt')
        self.quiet()
        receipt_id = sha256(('result:' + self.job['task_id']).encode())[:40]
        with self.store.transaction() as c:
            c.execute("UPDATE outbox SET chat_id='foreign-chat' WHERE id=?", (receipt_id,))
        self.inspect_unchanged(code='ATTACHMENT_REFRESH_RECEIPT_UNCONFIRMED')

    def test_exhausted_grant_stays_exhausted(self):
        self.quiet()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_grants SET used=max_messages')
        self.inspect_unchanged(code='POE_TEXT_MESSAGE_LIMIT_REACHED')
        self.assertEqual(self.used(), self.budget)

    def test_expired_authorization_is_not_renewed(self):
        self.quiet()
        with patch('bridge.poe_text.time.time', return_value=self.policy['expires_at'] + 1):
            self.inspect_unchanged()

    def test_switched_current_topic_cannot_borrow_an_old_attachment(self):
        self.assertTrue(self.send('/new')['ok'])
        self.inspect_unchanged(code='ATTACHMENT_REFRESH_CURRENT_TOPIC_CHANGED')

    def test_explicit_origin_must_match_the_enabled_origin(self):
        self.inspect_unchanged(code='ATTACHMENT_REFRESH_ORIGIN_MISMATCH', task_id='f' * 32)

    def test_changed_paired_identity_and_changed_gate_are_rejected(self):
        self.quiet()
        with self.store.transaction() as c:
            c.execute("UPDATE principals SET tenant_key='foreign-tenant'")
        self.inspect_unchanged(code='SCHEMA7_TEXT_OWNER_CHANGED')

    def test_gate_is_never_created_by_inspection(self):
        self.quiet()
        (self.root / PATH).unlink()
        self.inspect_unchanged()
        self.assertFalse((self.root / PATH).exists())

    def test_changed_retained_file_and_history_remain_blocked(self):
        self.quiet()
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_files SET sha256=?", ('f' * 64,))
        self.inspect_unchanged()

    def test_incomplete_history_cannot_be_repaired_by_the_review(self):
        self.quiet()
        with self.store.transaction() as c:
            c.execute("UPDATE poe_text_sessions SET history='[]' WHERE id=?", (self.origin_snapshot['session_id'],))
        self.inspect_unchanged(code='ATTACHMENT_FOLLOWUP_HISTORY_CHANGED')

    def test_original_parameter_version_is_retained_after_settings_change(self):
        self.assertTrue(self.send('/set verbosity "high"')['ok'])
        result = self.inspect_unchanged(ok=True)['review']
        self.assertEqual(result['parameter_version'], self.origin_snapshot['config_version'])
        self.assertEqual(result['parameters_sha256'], sha256(canonical(self.origin_snapshot['settings'])))

    def test_changed_configuration_during_review_cannot_produce_a_pass(self):
        self.quiet()
        original = review._config_hashes(self.root)
        changed = {**original, 'access.json': 'f' * 64}
        with patch.object(review, '_config_hashes', side_effect=[original, changed]):
            self.inspect_unchanged(code='ATTACHMENT_REFRESH_CONFIG_CHANGED')

    def test_sqlite_refuses_writes_even_if_a_review_helper_regresses(self):
        self.quiet()
        def accidental_write(store, c, root, task_id):
            c.execute('UPDATE poe_text_grants SET used=0')
        with patch.object(review, '_review', accidental_write):
            self.inspect_unchanged(code='ATTACHMENT_REFRESH_REVIEW_UNAVAILABLE')
        self.assertEqual(self.used(), 2)


class AttachmentRefreshReviewCliTests(unittest.TestCase):
    def test_missing_database_does_not_initialize_workspace_or_authorization(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'missing-project'
            output = io.StringIO()
            with redirect_stdout(output):
                code = review.main(['--root', str(root), '--task-id', 'a' * 32])
            value = json.loads(output.getvalue())
            self.assertEqual(code, 1)
            self.assertFalse(value['ok'])
            self.assertFalse(root.exists())

    def test_invalid_task_id_cannot_be_interpreted_as_a_path_or_command(self):
        with tempfile.TemporaryDirectory() as directory:
            for task_id in (None, True, '../state.sqlite3', 'a' * 31, 'a' * 32 + ';shutdown'):
                with self.subTest(task_id=task_id):
                    value = review.inspect(directory, task_id)
                    self.assertEqual(value['code'], 'ATTACHMENT_REFRESH_TASK_ID_INVALID')
            self.assertEqual(list(Path(directory).iterdir()), [])


class _UnsupportedProfile:
    def test_other_completed_formats_do_not_inherit_the_single_txt_refresh_scope(self):
        configure(self.root, self.origin_id)
        self.until(lambda: all(r['state'] == 'SENT' for r in self.rows('outbox')))
        self.host.close()
        self.assertTrue(self.runtime.close(5))
        before = self.used(), self.rows('attachment_files'), self.rows('poe_execution')
        value = review.inspect(self.root, self.origin_id)
        self.assertEqual(value['code'], 'ATTACHMENT_REFRESH_PROFILE_UNSUPPORTED', value)
        self.assertFalse(value['ok'])
        self.assertFalse(value['refresh_resume_enabled'])
        self.assertEqual((self.used(), self.rows('attachment_files'), self.rows('poe_execution')), before)


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class AttachmentRefreshPdfReviewTests(FollowupFixture):
    attachment_profile = PDF
    attachment_contents = [('refresh.pdf', pdf_bytes_sized(1805))]
    case_format = PDF_FORMAT
    origin_scenario = 'rounded_pdf1805'

    def setUp(self):
        super().setUp()
        configure(self.root, self.origin_id)
        self.quieted = False

    quiet = AttachmentRefreshReviewTests.quiet
    retained = AttachmentRefreshReviewTests.retained
    inspect_unchanged = AttachmentRefreshReviewTests.inspect_unchanged
    test_pdf_readonly_origin_and_budget = AttachmentRefreshReviewTests.test_completed_origin_has_stable_readonly_summary_but_no_resume_permission
    test_pdf_unknown_origin_is_not_rebound = AttachmentRefreshReviewTests.test_unknown_origin_cannot_be_replaced_by_its_successful_looking_history
    test_pdf_requires_confirmed_receipt = AttachmentRefreshReviewTests.test_pending_or_unknown_receipt_blocks_without_redelivery
    test_pdf_exhausted_grant_stays_exhausted = AttachmentRefreshReviewTests.test_exhausted_grant_stays_exhausted
    test_pdf_retained_bytes_mismatch_is_rejected = AttachmentRefreshReviewTests.test_changed_retained_file_and_history_remain_blocked


class AttachmentRefreshPngReviewTests(FollowupFixture):
    attachment_profile = PNG
    attachment_contents = [('refresh.png', png_bytes())]
    case_format = PNG_FORMAT

    def setUp(self):
        super().setUp()
        configure(self.root,self.origin_id)
        self.quieted=False

    quiet=AttachmentRefreshReviewTests.quiet
    retained=AttachmentRefreshReviewTests.retained
    inspect_unchanged=AttachmentRefreshReviewTests.inspect_unchanged
    test_png_original_evidence_and_budget=AttachmentRefreshReviewTests.test_completed_origin_has_stable_readonly_summary_but_no_resume_permission
    test_png_receipt_must_be_confirmed=AttachmentRefreshReviewTests.test_pending_or_unknown_receipt_blocks_without_redelivery
    test_png_exhausted_grant_stays_exhausted=AttachmentRefreshReviewTests.test_exhausted_grant_stays_exhausted

    def test_legacy_context_without_source_marker_cannot_enter_refresh(self):
        # Exercise admission after the separately tested legacy UI validator.
        # No original journal, task or quota is edited to create this context.
        original=review.followup.context
        def legacy_context(*args,**kwargs):
            gate,origin,history=original(*args,**kwargs)
            origin=copy.deepcopy(origin)
            self.assertEqual(origin['ui'].pop('png_source'),{'format':'poe_png_source_v1','id':'a'*64})
            return gate,origin,history
        with patch.object(review.followup,'context',legacy_context):
            self.inspect_unchanged(code='ATTACHMENT_REFRESH_PNG_SOURCE_REQUIRED')


class AttachmentRefreshMultipleTxtReviewTests(_UnsupportedProfile, FollowupFixture):
    attachment_contents = [('refresh-a.txt', b'SYNTHETIC A 21\n'), ('refresh-b.txt', b'SYNTHETIC B 34\n')]
