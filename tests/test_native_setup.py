import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import venv

from bridge.domain import BridgeError
from bridge.native_protocol import read_message, write_message
from bridge.native_setup import describe, prepare, LAUNCHER

ROOT = Path(__file__).resolve().parent.parent
EXTENSION_ID = 'abcdefghijklmnopabcdefghijklmnop'


class NativeSetupTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='bridge-native-')
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / '桥接 test ! chars'
        (self.root / '.venv/Scripts').mkdir(parents=True)
        (self.root / '.venv/Scripts/python.exe').touch()

    def test_manifest_is_single_origin_current_user_and_project_local(self):
        data = describe(self.root, EXTENSION_ID, 'Chrome')
        self.assertTrue(data['registry_key'].startswith('HKCU:\\Software\\Google\\Chrome\\'))
        self.assertEqual(data['manifest']['allowed_origins'], ['chrome-extension://' + EXTENSION_ID + '/'])
        self.assertTrue(Path(data['manifest']['path']).is_relative_to(self.root.resolve()))
        self.assertFalse((self.root / '.local').exists())

    def test_invalid_ids_and_browsers_cannot_prepare_files(self):
        for extension_id, browser in [('*', 'Chrome'), ('a' * 31, 'Chrome'), ('z' * 32, 'Chrome'), (EXTENSION_ID, 'other')]:
            with self.assertRaisesRegex(BridgeError, 'INVALID_NATIVE_REGISTRATION'):
                prepare(self.root, extension_id, browser)
        self.assertFalse((self.root / '.local').exists())

    def test_prepare_refuses_to_overwrite_another_origin(self):
        result = prepare(self.root, EXTENSION_ID, 'Chrome')
        original = Path(result['manifest_path']).read_bytes()
        with self.assertRaisesRegex(BridgeError, 'NATIVE_FILES_CONFLICT'):
            prepare(self.root, 'a' * 32, 'Chrome')
        self.assertEqual(Path(result['manifest_path']).read_bytes(), original)

    def test_launcher_has_no_encoded_absolute_path(self):
        data = prepare(self.root, EXTENSION_ID, 'Chrome')
        source = Path(data['manifest']['path']).read_bytes()
        source.decode('ascii')
        self.assertEqual(source, LAUNCHER.encode('ascii'))
        self.assertNotIn(str(self.root).encode('utf-8'), source)

    @unittest.skipUnless(os.name == 'nt', 'Windows cmd launcher integration')
    def test_windows_launcher_with_unicode_spaces_and_binary_stdio(self):
        # A new isolated environment; never access an existing browser profile.
        venv.EnvBuilder(with_pip=False).create(self.root / '.venv')
        (self.root / 'bridge').mkdir()
        for name in ('__init__.py', 'native_host.py', 'native_protocol.py', 'domain.py'):
            shutil.copyfile(ROOT / 'bridge' / name, self.root / 'bridge' / name)
        result = prepare(self.root, EXTENSION_ID, 'Chrome')
        stream = io.BytesIO()
        nonce = '本机-ping-🙂\n第二行'
        write_message(stream, {'v': 1, 'action': 'ping', 'nonce': nonce})
        proc = subprocess.run(['cmd.exe', '/d', '/c', result['manifest']['path'], 'chrome-extension://' + EXTENSION_ID + '/'],
                              input=stream.getvalue(), capture_output=True, timeout=20,
                              cwd=self.tmp.name, creationflags=subprocess.CREATE_NO_WINDOW)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr, b'')
        response = io.BytesIO(proc.stdout)
        self.assertEqual(read_message(response)['nonce'], nonce)
        self.assertIsNone(read_message(response))


if __name__ == '__main__':
    unittest.main()
