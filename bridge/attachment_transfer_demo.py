"""Offline Python -> Windows stdio frames -> JavaScript attachment demonstration."""
import io
import json
from pathlib import Path
import shutil
import subprocess

from .attachment_transfer import AttachmentTransfer, canonical, sha256, WIRE_FRAME_LIMIT
from .domain import BridgeError
from .native_protocol import read_message, write_message


def demo():
    root = Path(__file__).resolve().parents[1]
    node = shutil.which('node')
    if not node:
        raise BridgeError('TRANSFER_DEMO_NODE_MISSING')
    files = [('attachment-test.txt', (root / 'examples/attachment-test.txt').read_bytes()),
             ('unicode-boundary.txt', b'\xef\xbb\xbf' + ('界🙂\r\n' * 4000).encode()),
             ('third.txt', b'Synthetic third file.\r\n')]
    transfer = AttachmentTransfer(files, context_id='d' * 64, deadline_ms=31000, clock=lambda: 1000)
    frames = []
    while (frame := transfer.next_frame()) is not None:
        frames.append(frame)
    pipe = io.BytesIO()
    write_message(pipe, {'offer': transfer.offer, 'now_ms': 1000})
    for frame in frames:
        write_message(pipe, frame)
    child = subprocess.run([node, str(root / 'tests/attachment_transfer_receiver.mjs')],
                           input=pipe.getvalue(), capture_output=True, timeout=15)
    output = io.BytesIO(child.stdout)
    result = read_message(output)
    expected = [{'name': name, 'size': len(data), 'sha256': sha256(data)} for name, data in files]
    if (child.returncode or child.stderr or output.read() or not result.get('ok')
            or result['files'] != expected or result['buffered_bytes'] != 0):
        raise BridgeError('TRANSFER_DEMO_FAILED')
    report = {'status': 'PASS_OFFLINE_ATTACHMENT_NATIVE_FRAMES', 'files': expected,
              'total_bytes': sum(len(b) for _, b in files), 'frame_count': len(frames),
              'largest_json_frame_bytes': max(len(canonical(f)) for f in frames),
              'json_frame_limit_bytes': WIRE_FRAME_LIMIT, 'original_bytes_verified_by_sha256': True,
              'sender_buffered_bytes_after_finish': transfer.buffered_bytes,
              'receiver_buffered_bytes_after_take': result['buffered_bytes'],
              'browser_or_live_host_connection': False, 'network_requests': 0,
              'poe_files_uploaded': 0, 'poe_questions_created': 0, 'poe_questions_charged': 0}
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return report


if __name__ == '__main__':
    demo()
