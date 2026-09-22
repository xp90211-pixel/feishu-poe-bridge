"""Actual Windows Native to Node File objects; never selects or uploads files."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

import test_attachment_schema7 as schema_helpers

ROOT=Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name=='nt' and shutil.which('node'),'Windows and Node required')
class AttachmentFilePipelineTests(schema_helpers.Schema7Fixture):
    def test_actual_native_to_file_objects_preserves_all_bytes_and_one_original_review_notice(self):
        self.enqueue(); self.assertTrue(self.gateway.poll_once())
        proc=subprocess.run([shutil.which('node'),str(ROOT/'tests/attachment_client_pipe.mjs'),
            sys.executable,str(self.root),json.dumps(self.job),'schema7','files'],cwd=ROOT,
            capture_output=True,timeout=15,creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode,0,'Synthetic Native to File conversion failed')
        self.assertEqual(proc.stderr,b'')
        expected=[{'name':name,'size':len(data),'sha256':hashlib.sha256(data).hexdigest()} for name,data in self.contents]
        self.assertEqual(json.loads(proc.stdout),{'state':'FILES_READY','poe_send_enabled':False,'files':expected,
            'requests':11,'disconnects':1,'host_exit_code':0,'listeners':0,'file_objects':True,'mutable_buffer_bytes':0})
        self.assert_preserved('NEEDS_REVIEW');self.assert_review_notice('PENDING')
        self.assertTrue(self.gateway.poll_once());self.assertFalse(self.gateway.poll_once());self.assert_review_notice('SENT')
        self.assertEqual(len(self.transport.items),2)
