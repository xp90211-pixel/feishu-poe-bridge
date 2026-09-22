"""Real Windows pipes against a temporary video session, with no browser/SDK."""
import os
import struct
import threading
import unittest
from unittest.mock import patch

from bridge.attachment_native_preview import CancellablePipeIO
from bridge.lock import ProcessLock
from bridge.poe_video_native import serve_video_pipe
import test_poe_video_native as native_fixture


@unittest.skipUnless(os.name == 'nt', 'Windows video Native pipes require Windows')
class VideoNativePipeTests(unittest.TestCase):
    rows = native_fixture.VideoNativeTests.rows
    values = native_fixture.VideoNativeTests.values
    initialize = native_fixture.VideoNativeTests.initialize
    request_for = native_fixture.VideoNativeTests.request_for
    state = native_fixture.VideoNativeTests.state
    synthetic_cost = native_fixture.VideoNativeTests.synthetic_cost
    enqueue = native_fixture.VideoNativeTests.enqueue
    new_session = native_fixture.VideoNativeTests.new_session
    update_health = native_fixture.VideoNativeTests.update_health
    advance = native_fixture.VideoNativeTests.advance
    frame = native_fixture.VideoNativeTests.frame
    observation = native_fixture.VideoNativeTests.observation

    def setUp(self):
        native_fixture.VideoNativeTests.setUp(self)
        self.input, self.writer = os.pipe()
        self.reader, self.output = os.pipe()
        self.fds = {self.input, self.writer, self.reader, self.output}
        self.addCleanup(self.cleanup_pipes)
        self.peer = CancellablePipeIO(self.reader, self.writer, read_timeout=5, write_timeout=3)
        self.result = {}
        def run():
            try: self.result['exit'] = serve_video_pipe(self.session, self.input, self.output)
            except BaseException as error: self.result['error'] = type(error).__name__
        self.thread = threading.Thread(target=run, name='synthetic-video-native-server')

    def cleanup_pipes(self):
        self.session.close()
        if self.thread.ident is not None: self.thread.join(5)
        for fd in self.fds:
            os.close(fd)
        self.fds.clear()

    def close_fd(self, fd):
        os.close(fd); self.fds.remove(fd)

    def send_to(self, action):
        for index, name in enumerate(('hello','prepare','submit_intent','submitted')):
            self.advance(150+index,10+index)
            payload={} if name=='hello' else {'observation':self.observation(name)}
            if name=='submitted': payload['permit']=self.permit
            self.peer.write(self.frame(name,payload))
            response=self.peer.read()
            self.assertTrue(response['ok'],response)
            if name=='submit_intent':self.permit=response['result']['permit']
            if name==action:return response

    def completed(self, expected):
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())
        self.assertEqual(self.result,{'exit':expected})
        self.assertFalse([t for t in threading.enumerate()
            if t.name in ('attachment-preview-io','poe-video-native-watchdog')])
        with ProcessLock(self.root/'.local/browser-executor.lock'):pass

    def test_framed_round_trip_eof_keeps_submitted_evidence_and_one_notice(self):
        with self.synthetic_cost():
            self.thread.start();response=self.send_to('submitted')
            self.assertFalse(response['video_submission_allowed'])
            self.close_fd(self.writer);self.completed(0)
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMITTED')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(sum(x['status']=='SUBMITTED' for x in self.values('notice')),1)
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_partial_input_is_cancelled_by_original_monotonic_deadline(self):
        reading=threading.Event();original=CancellablePipeIO.read;count=0
        def marked_read(transport,stopped=lambda:False):
            nonlocal count
            if transport.input_fd==self.input:
                count+=1
                if count==4:reading.set()
            return original(transport,stopped)
        with self.synthetic_cost(),patch.object(CancellablePipeIO,'read',marked_read):
            self.thread.start();self.send_to('submit_intent')
            # Receipt of bytes alone does not prove the writer's final stop
            # check finished. This case specifically exercises the next read.
            self.assertTrue(reading.wait(3))
            os.write(self.writer,b'\x01\x00')
            self.mono=60
            response=self.peer.read()
            self.assertFalse(response['ok'])
            self.assertEqual(response['code'],'POE_VIDEO_NATIVE_EXPIRED')
            self.completed(2)
        self.assertEqual(self.values('execution')[0]['phase'],'SUBMIT_INTENT')
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')

    def test_broken_permit_output_does_not_retry_or_restore_slot(self):
        with self.synthetic_cost():
            self.thread.start();self.send_to('prepare')
            self.close_fd(self.reader)
            self.advance(152,12)
            self.peer.write(self.frame('submit_intent',{'observation':self.observation('submit_intent')}))
            self.completed(2)
        self.assertIsNotNone(self.values('execution')[0]['permit_sha256'])
        self.assertEqual(self.values('job')[0]['phase'],'NEEDS_REVIEW')
        self.assertEqual(self.values('grant')[0]['used'],1)

    def test_oversized_header_stops_before_body_and_releases_local_claim(self):
        with self.synthetic_cost():
            self.thread.start();self.send_to('hello')
            os.write(self.writer,struct.pack('=I',32769))
            response=self.peer.read();self.assertFalse(response['ok'])
            self.assertEqual(response['code'],'NATIVE_PREVIEW_FRAME_TOO_LARGE')
            self.completed(2)
        self.assertEqual(self.values('job')[0]['phase'],'CANCELLED')
        self.assertIsNone(self.values('execution')[0]['permit_sha256'])


if __name__=='__main__':unittest.main()
