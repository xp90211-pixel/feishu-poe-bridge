"""Follow-up setup waits for permitted slow files but rejects terminal failure."""
from contextlib import contextmanager
import threading
import time
import unittest

from attachment_followup_fixture import FollowupFixture


class SlowFileFollowupTests(FollowupFixture):
    def enqueue_attachment(self, runtime):
        existing_calls = len(self.source.calls)
        self.slow_read_seconds = None
        release = threading.Event()
        self.addCleanup(release.set)

        def slow_second_file():
            if len(self.source.calls) == existing_calls+2 and self.slow_read_seconds is None:
                self.slow_read_seconds = 0
                started = time.monotonic()
                release.wait(11)
                self.slow_read_seconds = time.monotonic()-started
        self.source.before_read = slow_second_file
        return super().enqueue_attachment(runtime)

    def test_valid_slow_file_finishes_before_followup_without_second_upload(self):
        self.assertGreaterEqual(self.slow_read_seconds, 11)
        original_uploads = self.rows('attachment_upload_jobs')
        original_files = self.rows('attachment_files')
        # setUp has already completed the original attachment question after
        # the READY wait, so retained files now carry the COMPLETED state.
        self.assertEqual([r['state'] for r in original_files if r['draft_id']==self.draft_id],
                         ['COMPLETED']*len(self.contents))
        self.enable()
        self.claim('synthetic follow-up after slow file preparation')
        self.assertTrue(self.finish('synthetic answer after slow preparation')['ok'])
        self.assertEqual(self.rows('attachment_upload_jobs'), original_uploads)
        self.assertEqual(self.rows('attachment_files'), original_files)
        self.assertEqual(self.used(), 3)


class FailedFileWaitTests(unittest.TestCase):
    def test_terminal_file_failure_stops_setup_instead_of_waiting_for_ready(self):
        class FailedFileFixture(FollowupFixture):
            def enqueue_attachment(self, runtime):
                self.release_failure = threading.Event()
                self.addCleanup(self.release_failure.set)
                original_open = self.source.open

                @contextmanager
                def fail_after_batch_admission(message_id, file_key):
                    # A failed first download can close the draft before the
                    # second file is admitted. Exercise the readiness wait,
                    # not that independent admission rejection.
                    self.release_failure.wait()
                    with original_open(message_id, file_key) as resource:
                        yield resource

                self.source.failure = OSError('synthetic file source unavailable')
                self.source.open = fail_after_batch_admission
                return super().enqueue_attachment(runtime)

            def wait_for_batch_files(self, runtime):
                files = [row for row in self.rows('attachment_files')
                         if row['draft_id'] == self.draft_id]
                self.assertEqual(len(files), len(self.contents), 'FAILED_FILE_BATCH_NOT_ADMITTED')
                self.release_failure.set()
                return super().wait_for_batch_files(runtime)

            def runTest(self):
                self.fail('FAILED_FILE_MUST_NOT_REACH_FOLLOWUP')
        result = unittest.TestResult()
        FailedFileFixture().run(result)
        self.assertEqual(len(result.errors), 0, result.errors)
        self.assertEqual(len(result.failures), 1, result.failures)
        self.assertIn('FOLLOWUP_FILE_TERMINAL_STATE', result.failures[0][1])
        self.assertNotIn('FAILED_FILE_MUST_NOT_REACH_FOLLOWUP', result.failures[0][1])
