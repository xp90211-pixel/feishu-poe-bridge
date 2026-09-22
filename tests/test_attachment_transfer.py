import base64
import copy
import io
import json
from pathlib import Path
import shutil
import subprocess
import sys
import unittest

from bridge.attachment_transfer import AttachmentTransfer, CHUNK_BYTES, WIRE_FRAME_LIMIT, canonical, sha256
from bridge.domain import BridgeError
from bridge.native_protocol import read_message, write_message

ROOT = Path(__file__).resolve().parents[1]
CONTEXT = 'a' * 64


def make(files=None, clock=lambda: 1000):
    return AttachmentTransfer(files or [('sample.txt', '合成测试\n'.encode())],
                              context_id=CONTEXT, deadline_ms=31000, clock=clock)


def collect(transfer):
    frames = []
    while (frame := transfer.next_frame()) is not None:
        frames.append(frame)
    return frames


def receive_in_node(offer, frames):
    native = io.BytesIO()
    write_message(native, {'offer': offer, 'now_ms': 1000})
    for frame in frames:
        write_message(native, frame)
    process = subprocess.run([shutil.which('node'), str(ROOT / 'tests/attachment_transfer_receiver.mjs')],
                             input=native.getvalue(), capture_output=True, timeout=15)
    stream = io.BytesIO(process.stdout)
    result = read_message(stream)
    assert not stream.read() and not process.stderr
    assert process.returncode == (0 if result['ok'] else 2)
    return result


class TransferTests(unittest.TestCase):
    def test_frames_preserve_original_bytes_and_omit_private_routes(self):
        source = b'\xef\xbb\xbf' + ('界🙂\r\n' * 4000).encode()
        transfer = make([('test.txt', source)])
        frames = collect(transfer)
        self.assertEqual([f['seq'] for f in frames], list(range(len(frames))))
        self.assertTrue(all(len(canonical(f)) < WIRE_FRAME_LIMIT for f in frames))
        self.assertEqual(b''.join(base64.b64decode(f['data']) for f in frames if f['kind'] == 'chunk'), source)
        self.assertEqual(frames[0]['manifest']['files'][0]['sha256'], sha256(source))
        self.assertEqual(transfer.buffered_bytes, 0)
        for key in ('path', 'file_key', 'source_message_id', 'app_id', 'scope', 'user_id', 'reply_chat_id'):
            self.assertNotIn('"' + key + '"', canonical(frames).decode())

    def test_size_count_content_name_and_duplicate_limits(self):
        cases = [[], [('a.txt', b'a')] * 4, [('a.txt', b'x' * 65537)],
                 [('a.txt', b'a' * 65536), ('b.txt', b'b' * 65536), ('c.txt', b'c')],
                 [('a.txt', b'')], [('a.txt', b'\xff')], [('a.txt', b'a\0b')],
                 [('a.txt', b' \r\n')], [('../a.txt', b'a')], [('a.pdf', b'a')],
                 [('CON.txt', b'a')], [('A.txt', b'a'), ('a.txt', b'b')]]
        for files in cases:
            with self.subTest(files_count=len(files)), self.assertRaises(BridgeError):
                AttachmentTransfer(files, context_id=CONTEXT, deadline_ms=31000, clock=lambda: 1000)

    def test_context_and_deadline_are_bounded_and_not_coerced(self):
        for context, deadline in [('x', 31000), (CONTEXT, 1000), (CONTEXT, 31001),
                                  (CONTEXT, True), (CONTEXT, 2000.0)]:
            with self.subTest(deadline=deadline), self.assertRaises(BridgeError):
                AttachmentTransfer([('a.txt', b'a')], context_id=context, deadline_ms=deadline, clock=lambda: 1000)

    def test_offer_and_manifest_copies_cannot_mutate_remaining_frames(self):
        transfer = make()
        original = transfer.offer
        transfer.offer['context_id'] = 'b' * 64
        begin = transfer.next_frame()
        begin['manifest']['files'][0]['id'] = 'b' * 32
        chunk = transfer.next_frame()
        self.assertNotEqual(chunk['file_id'], 'b' * 32)
        self.assertEqual(transfer.offer, original)

    def test_mid_transfer_expiry_clears_sender_references(self):
        now = [1000]
        transfer = make(clock=lambda: now[0])
        transfer.next_frame()
        now[0] = 31000
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_EXPIRED'):
            transfer.next_frame()
        self.assertEqual(transfer.buffered_bytes, 0)
        self.assertEqual(transfer.state, 'EXPIRED')

    def test_cancel_is_terminal_and_does_not_replay_bytes(self):
        transfer = make()
        transfer.next_frame()
        self.assertEqual(transfer.cancel()['kind'], 'abort')
        self.assertEqual(transfer.buffered_bytes, 0)
        self.assertIsNone(transfer.cancel())
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_CLOSED'):
            transfer.next_frame()

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: cross-language pipe NOT verified')
    def test_windows_python_native_frames_reassemble_in_javascript_at_batch_limit(self):
        files = [('one.txt', b'A' * 65536), ('two.txt', b'B' * 65536)]
        transfer = make(files)
        result = receive_in_node(transfer.offer, collect(transfer))
        self.assertTrue(result['ok'])
        self.assertEqual(result['buffered_bytes'], 0)
        self.assertEqual(result['files'], [{'name': n, 'size': len(b), 'sha256': sha256(b)} for n, b in files])

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: cross-language pipe NOT verified')
    def test_windows_multifile_bom_unicode_crosses_chunk_boundaries_unchanged(self):
        files = [('attachment-test.txt', (ROOT / 'examples/attachment-test.txt').read_bytes()),
                 ('中文🙂.txt', b'\xef\xbb\xbf' + ('界🙂\r\n' * 4000).encode()), ('last.txt', b'last')]
        transfer = make(files)
        result = receive_in_node(transfer.offer, collect(transfer))
        self.assertTrue(result['ok'])
        self.assertEqual(result['files'], [{'name': n, 'size': len(b), 'sha256': sha256(b)} for n, b in files])

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: cross-language pipe NOT verified')
    def test_windows_corruption_truncation_and_replay_never_release_partial_batch(self):
        transfer = make([('one.txt', b'A' * CHUNK_BYTES), ('two.txt', b'B')])
        frames = collect(transfer)
        corrupt = copy.deepcopy(frames)
        corrupt[1]['data'] = base64.b64encode(b'B' * CHUNK_BYTES).decode()
        mismatch = copy.deepcopy(corrupt)
        mismatch[1]['sha256'] = sha256(b'B' * CHUNK_BYTES)
        for changed in (frames[:-1], frames[:2] + frames[1:], corrupt, mismatch):
            with self.subTest(frame_count=len(changed)):
                result = receive_in_node(transfer.offer, changed)
                self.assertFalse(result['ok'])
                self.assertEqual(result['buffered_bytes'], 0)

    def test_live_native_entry_still_rejects_a_new_file_protocol(self):
        request = io.BytesIO()
        write_message(request, {'v': 5, 'action': 'attachment-transfer'})
        process = subprocess.run([sys.executable, '-m', 'bridge', 'native-host'], cwd=ROOT,
                                 input=request.getvalue(), capture_output=True, timeout=10)
        self.assertEqual(process.returncode, 2)
        self.assertEqual(read_message(io.BytesIO(process.stdout)),
                         {'v': 1, 'ok': False, 'code': 'INVALID_NATIVE_MESSAGE'})
        self.assertFalse(process.stderr)


if __name__ == '__main__':
    unittest.main()
