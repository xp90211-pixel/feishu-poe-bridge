"""File fixture waits honor the download budget and retain failure evidence."""
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_attachment_acceptance_gateway import AcceptanceRuntimeFixture
import test_attachment_runtime as runtime_fixture


class AttachmentFixtureWaitTests(unittest.TestCase):
    def fixture(self,states,runtime_state='RUNNING'):
        target=AcceptanceRuntimeFixture('runTest')
        target.draft_id='synthetic-current'
        target.contents=[('one.txt',b'one'),('two.txt',b'two'),('three.txt',b'three')]
        clock=[0.0]
        def rows(_):
            return [{'draft_id':target.draft_id,'state':state,'error':error,
                     'file_key':'synthetic-private-resource','source_message_id':'synthetic-source'}
                    for state,error in states(clock[0])]
        target.rows=rows
        runtime=SimpleNamespace(status={'state':runtime_state,
            'code':'ATTACHMENT_RUNTIME_READY' if runtime_state=='RUNNING' else 'ATTACHMENT_RUNTIME_FILE_FAILED',
            'workers_alive':3 if runtime_state=='RUNNING' else 0})
        def sleep(seconds):clock[0]+=seconds
        return target,runtime,clock,SimpleNamespace(monotonic=lambda:clock[0],sleep=sleep)

    def test_ready_after_generic_four_seconds_is_still_within_real_batch_budget(self):
        target,runtime,clock,virtual=self.fixture(lambda elapsed:
            [('READY' if elapsed>=4.5 else 'DOWNLOADING',None)]*3)
        with patch.object(runtime_fixture,'time',virtual):target.wait_for_batch_files(runtime)
        self.assertGreaterEqual(clock[0],4.5)
        self.assertLess(clock[0],5)

    def test_terminal_file_state_fails_immediately_with_fixed_diagnostic_only(self):
        target,runtime,clock,virtual=self.fixture(lambda elapsed:
            [('READY',None),('FAILED','FILE_DOWNLOAD_FAILED'),('QUEUED',None)])
        with patch.object(runtime_fixture,'time',virtual),self.assertRaises(AssertionError) as caught:
            target.wait_for_batch_files(runtime)
        self.assertEqual(clock[0],0)
        self.assertIn('FILE_DOWNLOAD_FAILED',str(caught.exception))
        self.assertNotIn('synthetic-private-resource',str(caught.exception))
        self.assertNotIn('synthetic-source',str(caught.exception))

    def test_stopped_runtime_cannot_wait_or_report_ready_files_as_success(self):
        target,runtime,clock,virtual=self.fixture(lambda elapsed:[('READY',None)]*3,'FAILED')
        with patch.object(runtime_fixture,'time',virtual),self.assertRaises(AssertionError) as caught:
            target.wait_for_batch_files(runtime)
        self.assertEqual(clock[0],0)
        self.assertIn('ATTACHMENT_RUNTIME_FILE_FAILED',str(caught.exception))

    def test_missing_ready_files_stay_failed_at_bounded_batch_deadline(self):
        target,runtime,clock,virtual=self.fixture(lambda elapsed:[('DOWNLOADING',None)]*3)
        with patch.object(runtime_fixture,'time',virtual),self.assertRaises(AssertionError) as caught:
            target.wait_for_batch_files(runtime)
        self.assertGreaterEqual(clock[0],62)
        self.assertLess(clock[0],62.03)
        self.assertIn('DOWNLOADING',str(caught.exception))
        self.assertIn('"expected_files": 3',str(caught.exception))
