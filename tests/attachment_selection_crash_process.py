"""Synthetic commit barriers for an owned child, never a real Chrome Host."""
from contextlib import contextmanager
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_repository import AttachmentJobRepository
from bridge.attachment_store import AttachmentStore7
from bridge.attachment_file_selection import AttachmentFileSelectionSession
from bridge.native_protocol import read_message, write_message
from bridge.poe_text import load_text_policy
from bridge.domain import BridgeError


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-selection-crash.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_SELECTION_CRASH\n': return 2
    policy, owner = load_text_policy(root, 'app')
    if owner['app_id'] != 'app' or owner['user_id'] != 'alice': return 2
    store = AttachmentStore7(root / '.local/state.sqlite3')
    repo = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
    try:
        with AttachmentFileSelectionSession(repo) as host:
            write_message(sys.stdout.buffer, {'ok': True})
            while (msg := read_message(sys.stdin.buffer)) is not None:
                action = msg.get('action')
                if action == 'start' and set(msg) == {'action', 'job'}:
                    job = msg['job']
                    reply = host.start_transfer(job['task_id'], tab_id=job['tab_id'], document_id=job['document_id'],
                        target_url=job['target_url'], observed_history_sha256=job['history_sha256'])
                elif action == 'frame' and set(msg) == {'action', 'request'}: reply = host.request(msg['request'])
                elif action == 'intent' and set(msg) == {'action', 'request'}: reply = host.record_upload_intent(msg['request'])
                elif action in ('permit', 'result') and set(msg) == {'action', 'request', 'fault'}:
                    fault, original, once = msg['fault'], store.transaction, [True]
                    if fault not in ('none', 'before_commit', 'after_commit'): raise BridgeError('SYNTHETIC_FAULT_INVALID')
                    def barrier(stage):
                        write_message(sys.stdout.buffer, {'checkpoint': stage})
                        if read_message(sys.stdin.buffer) != {'action': 'release'}: raise BridgeError('SYNTHETIC_RELEASE_REQUIRED')
                    @contextmanager
                    def transaction():
                        chosen = once[0]; once[0] = False
                        with original() as c:
                            yield c
                            if chosen and fault == 'before_commit': barrier('BEFORE_COMMIT')
                        if chosen and fault == 'after_commit': barrier('AFTER_COMMIT')
                    with host._mutex:
                        store.transaction = transaction
                        try: reply = (host.authorize_file_selection if action == 'permit' else host.record_file_selection)(msg['request'])
                        finally: store.transaction = original
                else: raise BridgeError('SYNTHETIC_SELECTION_MESSAGE_INVALID')
                write_message(sys.stdout.buffer, reply)
    except BridgeError as exc:
        write_message(sys.stdout.buffer, {'ok': False, 'code': exc.code}); return 2
    return 0


if __name__ == '__main__': raise SystemExit(main())
