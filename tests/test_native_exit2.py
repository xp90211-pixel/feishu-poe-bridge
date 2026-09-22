"""Small induced exit-path reproducer, not a reproduction of the old PDF flake."""
import io
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from bridge.native_protocol import MAX_FRAME, read_message, write_message

ROOT=Path(__file__).resolve().parents[1]
NONCE='00000000-0000-4000-8000-000000000001'


def frame(value):
    stream=io.BytesIO();write_message(stream,value);return stream.getvalue()


def request(action='hello',seq=1):
    return {'v':4,'action':action,'seq':seq,'nonce':NONCE}


class NativeExit2Tests(unittest.TestCase):
    def run_child(self, data, *, mode='normal', exit_code=0, error=None, version=1, host=True):
        base=ROOT/'.local/native-exit2-investigation/temp';base.mkdir(parents=True,exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='frame-',dir=base) as directory:
            root=Path(directory);(root/'synthetic.marker').write_bytes(b'NATIVE_EXIT2_SYNTHETIC\n')
            process=subprocess.run([sys.executable,'-X','utf8','-W','error::ResourceWarning',
                'tests/native_exit2_process.py',str(root),mode],input=data,cwd=ROOT,capture_output=True,timeout=10,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        replies=[];stream=io.BytesIO(process.stdout)
        while (reply:=read_message(stream,strict=True)) is not None:replies.append(reply)
        context={'exit':process.returncode,'replies':replies,'stderr':process.stderr.decode('utf8')}
        self.assertEqual(process.returncode,exit_code,context)
        self.assertEqual(process.stderr.decode('utf8').splitlines(),['SYNTHETIC_CLOSE_CALLED'] if host else [],context)
        if host:
            self.assertEqual(replies[0]['code'],'SYNTHETIC_READY',context)
            self.assertEqual(len(replies),2 if error else 1,context)
        if error:
            self.assertEqual(replies[-1],({'v':1,'ok':False,'code':error} if version==1 else
                {'v':4,'ok':False,'nonce':NONCE,'seq':2,'code':error,
                 'mode':'poe_owner_text','poe_send_enabled':True}),context)
        return replies

    def test_empty_eof_returns_zero_without_a_reply(self):
        self.assertEqual(self.run_child(b'',host=False),[])

    def test_complete_v1_frame_then_eof_returns_zero(self):
        replies=self.run_child(frame({'v':1,'action':'ping','nonce':'synthetic'}),host=False)
        self.assertEqual(replies[0]['ok'],True)

    def test_eof_after_ready_returns_zero_and_closes_host(self):
        self.run_child(frame(request()))

    def test_partial_header_after_ready_returns_two_with_uncorrelated_error(self):
        self.run_child(frame(request())+b'\x01\x00',exit_code=2,error='TRUNCATED_NATIVE_FRAME')

    def test_partial_body_after_ready_returns_two_with_uncorrelated_error(self):
        self.run_child(frame(request())+struct.pack('=I',10)+b'{}',exit_code=2,error='TRUNCATED_NATIVE_FRAME')

    def test_oversized_frame_after_ready_returns_two(self):
        self.run_child(frame(request())+struct.pack('=I',MAX_FRAME+1),exit_code=2,error='NATIVE_FRAME_TOO_LARGE')

    def test_duplicate_json_key_after_ready_returns_two(self):
        raw=b'{"v":4,"v":4}'
        self.run_child(frame(request())+struct.pack('=I',len(raw))+raw,exit_code=2,error='INVALID_NATIVE_JSON')

    def test_request_rejection_after_ready_returns_correlated_error_and_two(self):
        self.run_child(frame(request())+frame(request('claim',2)),mode='request_error',
                       exit_code=2,error='SYNTHETIC_REQUEST_REJECTED',version=4)

    def test_unexpected_exception_after_ready_returns_runtime_error_and_two(self):
        self.run_child(frame(request())+frame(request('claim',2)),mode='runtime_error',
                       exit_code=2,error='NATIVE_RUNTIME_FAILED',version=4)

    def test_session_version_mismatch_after_ready_returns_two(self):
        self.run_child(frame(request())+frame({'v':1,'action':'ping','nonce':'synthetic'}),
                       exit_code=2,error='NATIVE_SESSION_VERSION_MISMATCH')

    def test_cleanup_exception_after_eof_does_not_change_zero_exit(self):
        self.run_child(frame(request()),mode='close_error')


@unittest.skipUnless(shutil.which('node'),'Node.js is not installed')
class NativePipeObserverTests(unittest.TestCase):
    def test_node_diagnostic_collector(self):
        process=subprocess.run(['node','--test','tests/test_native_pipe_observer.mjs'],cwd=ROOT,
            capture_output=True,text=True,encoding='utf8',timeout=10,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(process.returncode,0,process.stdout+'\n'+process.stderr)


if __name__=='__main__':unittest.main()
