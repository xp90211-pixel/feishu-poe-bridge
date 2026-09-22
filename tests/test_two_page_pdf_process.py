"""Original two-page PDF through Native/page bundles and one same-topic follow-up."""
from importlib.util import find_spec
import json
import shutil
import unittest

from bridge.attachment_acceptance import PDF_FORMAT
from bridge.attachment_followup import configure
from bridge.attachment_formats import PDF
from bridge.attachment_transfer import sha256
from attachment_followup_fixture import FollowupFixture
from pdf_fixture import pdf_pages
import test_attachment_followup_process as process_checks


DATA = pdf_pages([b'BT /F1 12 Tf 25 100 Td (CEDAR84) Tj ET\n',
                  b'BT /F1 12 Tf 25 100 Td (BROOK27) Tj ET\n'], size=65536)


@unittest.skipUnless(find_spec('pypdf') and shutil.which('node'), 'PDF parser and Node required')
class TwoPagePdfProcessTests(FollowupFixture):
    attachment_profile = PDF
    attachment_contents = [('two-pages.pdf', DATA)]
    attachment_answer = 'CEDAR84/BROOK27'
    case_format = PDF_FORMAT
    origin_scenario = 'rounded_pdf64'
    execute = process_checks.AttachmentFollowupProcessTests.execute
    failure_context = process_checks.AttachmentFollowupProcessTests.failure_context

    def test_two_page_file_and_followup_preserve_bytes_topic_parameters_and_single_selection(self):
        configure(self.root, self.origin_id)
        task_id, result = self.execute()
        self.assertEqual(result['status']['completed'], 1, result)
        self.assertEqual((result['clicks'], result['file_events']), (1, 0))
        self.assertTrue(result['targets_pinned'])
        self.assertEqual(result['requests'].count('submit_intent'), 1)
        self.assertEqual(result['requests'].count('complete'), 1)
        self.assertEqual(self.store.task(task_id)['state'], 'SUCCEEDED')
        self.until(lambda:sum(r['content'].startswith('[Poe /') for r in self.transport.items) == 2)
        replies = [r for r in self.transport.items if r['content'].startswith('[Poe /')]
        self.assertEqual([r['content'] for r in replies],
            ['[Poe / GPT-5.4-Nano]\nCEDAR84/BROOK27', '[Poe / GPT-5.4-Nano]\n后续答案1'])
        self.assertTrue(all(r['chat_id'] == self.scope.chat_id for r in replies))
        files = [r for r in self.rows('attachment_files') if r['draft_id'] == self.origin_snapshot['draft_id']]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]['sha256'], sha256(DATA))
        self.assertEqual(len(self.rows('attachment_upload_jobs')), 1)
        followup = json.loads(self.store.task(task_id)['snapshot'])
        for key in ('config_version', 'settings', 'session_id'):
            self.assertEqual(followup[key], self.origin_snapshot[key])
        proof = next(r for r in self.rows('poe_execution') if r['task_id'] == task_id)
        for key in ('tab_id', 'document_id', 'chat_url'):
            self.assertEqual(proof[key], self.original[key])
        selections = [r for r in self.rows('review_audit') if r['object_type'] == 'attachment_file_selection_result']
        self.assertEqual(len(selections), 1)
        self.assertTrue(json.loads(selections[0]['decision'])['request']['result']['input_bytes_verified'])
        self.assertEqual(self.used(), 3)  # Fixture's prior text plus attachment and follow-up.

    def test_missing_original_two_page_card_stops_without_reupload_or_followup_submission(self):
        configure(self.root, self.origin_id)
        task_id, result = self.execute('missing_card')
        self.assertEqual((result['clicks'], result['file_events']), (0, 0))
        self.assertNotIn('submit_intent', result['requests'])
        self.assertEqual(self.store.task(task_id)['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.store.task(self.origin_id)['state'], 'SUCCEEDED')
        self.assertEqual(len(self.rows('attachment_upload_jobs')), 1)
        self.assertIsNone(self.store.task(task_id)['result'])
        self.assertFalse(self.send('do not retry')['ok'])
        self.assertEqual(self.used(), 3)
