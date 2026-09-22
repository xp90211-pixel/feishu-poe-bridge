"""Fault boundaries for isolated Windows recovery tests, never registered."""
import json
import os
from pathlib import Path
import sys
import threading
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
root = Path(sys.argv[1]).resolve()
mode = sys.argv[2]
marker = root / '.local/owner-text-interruption.marker'
if (root == ROOT or root.is_relative_to(ROOT) or ROOT.is_relative_to(root)
        or not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_TEXT_INTERRUPTION_ROOT\n'
        or mode not in ('native', 'native-complete-ack', 'gateway-reply-ack')):
    raise SystemExit(2)

if os.name == 'nt':
    import msvcrt
    msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
    msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)

from bridge import native_host
from bridge.native_protocol import write_message


def withheld_native_reply(stream, response):
    if response.get('completed') is True:
        (root / '.local/native-ack-withheld').write_bytes(b'COMPLETED_COMMITTED_ACK_WITHHELD\n')
        # The parent terminates only this owned child at the observed boundary.
        threading.Event().wait(20)
        raise RuntimeError('SYNTHETIC_NATIVE_ACK_BOUNDARY_TIMED_OUT')
    write_message(stream, response)


class SyntheticReplyTransport:
    def send(self, item):
        with (root / '.local/synthetic-receipts.jsonl').open('a', encoding='utf-8') as stream:
            stream.write(json.dumps(item, ensure_ascii=False) + '\n')
            stream.flush(); os.fsync(stream.fileno())
        if item['content'].startswith('[Poe /'):
            (root / '.local/reply-ack-withheld').write_bytes(b'SYNTHETIC_REPLY_ACCEPTED_ACK_WITHHELD\n')
            threading.Event().wait(20)
            raise RuntimeError('SYNTHETIC_REPLY_ACK_BOUNDARY_TIMED_OUT')
        return True, 'SYNTHETIC_0'


def run():
    if mode == 'native':
        return native_host.main(root)
    if mode == 'native-complete-ack':
        with patch.object(native_host, 'write_message', withheld_native_reply):
            return native_host.main(root)
    from bridge.attachment_runtime import AttachmentPreviewRuntime
    from bridge.config import FeishuConfig
    from bridge.domain import Catalog
    from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
    catalog = Catalog(json.loads((ROOT / 'config/bots.example.json').read_text(encoding='utf-8')))
    config = FeishuConfig('app', 'synthetic', 'tenant',
                         [{'app_id': 'app', 'tenant_key': 'tenant', 'user_id': 'alice'}])
    with AttachmentPreviewRuntime(OwnerTextGatewayStore7(root / '.local/state.sqlite3'), catalog,
            config, SyntheticReplyTransport(), resource_source=None, owner_text=True,
            poll_interval=.02, heartbeat_interval=.05, startup_timeout=2, shutdown_timeout=.5) as runtime:
        write_message(sys.stdout.buffer, {'ok': True, 'state': runtime.status['state']})
        sys.stdin.buffer.read(1)
    return 0


with patch('socket.socket.connect', side_effect=AssertionError('REAL_NETWORK_FORBIDDEN')):
    raise SystemExit(run())
