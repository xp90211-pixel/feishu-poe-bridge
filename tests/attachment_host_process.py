"""Synthetic process/pipe harness. Never registered as a Chrome Native Host."""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_repository import AttachmentJobRepository
from bridge.domain import BridgeError
from bridge.native_protocol import read_message, write_message
from bridge.poe_test import ENTRY
from bridge.poe_text import history_hash, load_text_policy
from bridge.store import Store


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-test-root.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_TEST_ROOT\n':
        return 2
    store = Store(root / '.local/state.sqlite3')
    policy, _ = load_text_policy(root, 'app')  # fixed synthetic identity only
    repo = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
    try:
        with AttachmentHostSession(repo, poll_interval=0.05) as host:
            write_message(sys.stdout.buffer, {'ok': True, 'state': host.status['state'], 'recovered': host.status['recovered_tasks']})
            while (request := read_message(sys.stdin.buffer)) is not None:
                if set(request) == {'action', 'task_id'} and request['action'] == 'start':
                    offer = host.start_transfer(request['task_id'], tab_id=12, document_id='synthetic-document',
                                               target_url=ENTRY, observed_history_sha256=history_hash([]))
                    write_message(sys.stdout.buffer, {'ok': True, 'offer': offer})
                elif set(request) == {'action', 'request'} and request['action'] == 'frame':
                    write_message(sys.stdout.buffer, {'ok': True, 'frame': host.request(request['request'])})
                else:
                    raise BridgeError('SYNTHETIC_HARNESS_REQUEST_INVALID')
    except BridgeError as exc:
        write_message(sys.stdout.buffer, {'ok': False, 'code': exc.code})
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
