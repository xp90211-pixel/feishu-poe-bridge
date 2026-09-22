"""Synthetic startup retirement transaction runner, never registered to Chrome."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_startup import AttachmentStartupRecovery
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.native_protocol import read_message, write_message


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root/'.local/attachment-schema7-test.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n': return 2
    try:
        store = AttachmentStore7(root/'.local/state.sqlite3')
        recovery = AttachmentStartupRecovery(store)
        with ProcessLock(root/'.local/gateway.lock') as gateway, ProcessLock(root/'.local/browser-executor.lock') as executor:
            write_message(sys.stdout.buffer, {'stage': 'locked'})
            if read_message(sys.stdin.buffer) != {'action': 'retire'}: raise BridgeError('SYNTHETIC_COMMAND_REQUIRED')
            with store.transaction() as c:
                result = recovery.retire_in_transaction(c, gateway_lock=gateway, executor_lock=executor)
                write_message(sys.stdout.buffer, {'stage': 'uncommitted', **result})
                if read_message(sys.stdin.buffer) != {'action': 'commit'}: raise BridgeError('SYNTHETIC_COMMIT_REQUIRED')
            write_message(sys.stdout.buffer, {'stage': 'committed', 'new_execution_allowed': False})
        return 0
    except BridgeError: return 2


if __name__ == '__main__': raise SystemExit(main())
