"""Real Host/Native completion on disposable databases with a synthetic verifier."""
from contextlib import contextmanager
from dataclasses import asdict
from unittest.mock import patch
import unittest

from bridge.domain import BridgeError
from bridge.poe_video_records import digest
from bridge.poe_video_native import serve_video
import test_poe_video_native as fixture


class VideoNativeCompletionTests(unittest.TestCase):
    rows=fixture.VideoNativeTests.rows
    values=fixture.VideoNativeTests.values
    initialize=fixture.VideoNativeTests.initialize
    request_for=fixture.VideoNativeTests.request_for
    state=fixture.VideoNativeTests.state
    synthetic_cost=fixture.VideoNativeTests.synthetic_cost
    enqueue=fixture.VideoNativeTests.enqueue
    setUp=fixture.VideoNativeTests.setUp
    new_session=fixture.VideoNativeTests.new_session
    update_health=fixture.VideoNativeTests.update_health
    advance=fixture.VideoNativeTests.advance
    frame=fixture.VideoNativeTests.frame
    observation=fixture.VideoNativeTests.observation
    send=fixture.VideoNativeTests.send
    to_stage=fixture.VideoNativeTests.to_stage
    free_executor=fixture.VideoNativeTests.free_executor

    def ready(self):
        self.to_stage('submitted');self.advance(158,18)
        return {**self.observation('observe'),'video_count':1,'completion_marker_visible':True}

    def completion_profile(self):
        def verified(context,reference,observation):
            self.assertEqual(context.task_id,self.task_id)
            self.assertEqual(reference.page_url,'https://poe.com/chat/SyntheticOmni01')
            return {'profile_id':'synthetic-native-only','evidence_sha256':digest({
                'context':asdict(context),'page_url':reference.page_url,'observed_at_ms':observation.observed_at_ms})}
        return patch('bridge.poe_video_completion.verify_completion',side_effect=verified)

    def test_default_completion_verifier_still_stops_without_success(self):
        observation=self.ready()
        result=self.send('observe',observation=observation)
        self.assertFalse(result['ok']);self.assertFalse(result['video_completion_verified'])
        self.assertEqual(result['result']['state'],'NEEDS_REVIEW')
        self.assertEqual(result['result']['code'],'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED')
        self.assertEqual(self.values('completion'),[]);self.assertEqual(self.values('grant')[0]['used'],1)
        self.free_executor()

    def test_native_success_comes_from_committed_original_receipt_and_closes_cleanly(self):
        observation=self.ready()
        with self.completion_profile() as verifier:reply=self.send('observe',observation=observation)
        self.assertTrue(reply['ok']);self.assertTrue(reply['video_completion_verified'])
        self.assertFalse(reply['video_submission_allowed']);self.assertFalse(reply['automatic_retry'])
        self.assertEqual(verifier.call_count,1)
        value=self.values('completion')[0]
        self.assertEqual(reply['result']['outbox_id'],value['outbox_id'])
        self.assertEqual(reply['result']['page_url'],value['chat_url'])
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED')
        self.assertEqual(self.session.status['state'],'CLOSED')
        self.assertEqual(self.session.status['cleanup'],'CONFIRMED')
        self.assertEqual(self.session.status['task_state'],'SUCCEEDED')
        self.assertTrue(self.session.status['video_completion_verified'])
        self.assertTrue(self.session.closed);self.free_executor()
        before=self.state();self.session.close();self.assertEqual(before,self.state())

    def test_unknown_layout_or_two_videos_cannot_use_the_completion_transaction(self):
        observation=self.ready();observation['video_count']=2
        with self.completion_profile() as verifier:
            result=self.send('observe',observation=observation)
        self.assertFalse(result['ok']);self.assertFalse(result['video_completion_verified'])
        self.assertEqual(result['result']['code'],'POE_VIDEO_COMPLETION_OBSERVATION_INVALID')
        self.assertEqual(self.values('grant')[0]['used'],1)
        verifier.assert_not_called();self.assertEqual(self.values('completion'),[])
        self.assertEqual(self.rows('tasks')[0]['state'],'NEEDS_REVIEW');self.free_executor()

    def test_success_cannot_accept_repeated_frames_or_reconnect(self):
        observation=self.ready()
        with self.completion_profile():self.send('observe',observation=observation)
        before=self.state()
        with self.assertRaises(BridgeError):self.send('observe',observation=observation)
        self.assertEqual(before,self.state())
        self.session=self.new_session()
        with self.assertRaises(BridgeError):self.send('hello')
        self.assertEqual(before,self.state());self.free_executor()

    def test_complete_return_lost_after_commit_keeps_success_without_review_overwrite(self):
        observation=self.ready();original=self.store.transaction;committed=False
        @contextmanager
        def lose_once():
            nonlocal committed
            with original() as c:
                yield c
                completed=bool(c.execute("SELECT 1 FROM tasks WHERE state='SUCCEEDED'").fetchone())
            if completed and not committed:
                committed=True;raise RuntimeError('synthetic lost transaction return')
        with self.completion_profile(),patch.object(self.store,'transaction',lose_once),self.assertRaises(RuntimeError):
            self.send('observe',observation=observation)
        self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED')
        self.assertEqual(self.values('job')[0]['phase'],'COMPLETED')
        self.assertEqual(len(self.values('completion')),1)
        self.assertFalse(self.session.status['video_completion_verified'])
        self.assertEqual(self.values('grant')[0]['used'],1);self.free_executor()

    def test_full_terminal_response_is_written_once_before_serve_closes(self):
        observation=self.ready();frame=self.frame('observe',{'observation':observation});written=[]
        class Transport:
            def read(self,_):return frame
            def write(self,value,interrupted):
                assert interrupted() is False
                written.append(value)
        with self.completion_profile():self.assertEqual(serve_video(self.session,Transport()),0)
        self.assertEqual(len(written),1);self.assertTrue(written[0]['video_completion_verified'])
        self.assertEqual(written[0]['result']['state'],'COMPLETED')
        self.assertEqual(len(self.values('completion')),1);self.free_executor()

    def test_failed_terminal_write_never_rolls_back_success_or_appends_another_frame(self):
        observation=self.ready();frame=self.frame('observe',{'observation':observation});writes=[]
        class Transport:
            def read(self,_):return frame
            def write(self,value,_):
                writes.append(value);raise OSError('synthetic broken pipe')
        with self.completion_profile():self.assertEqual(serve_video(self.session,Transport()),2)
        self.assertEqual(len(writes),1);self.assertEqual(self.rows('tasks')[0]['state'],'SUCCEEDED')
        self.assertEqual(self.values('grant')[0]['used'],1)
        self.assertEqual(len(self.values('completion')),1);self.free_executor()


if __name__=='__main__':unittest.main()
