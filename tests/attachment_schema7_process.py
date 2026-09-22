"""Synthetic migrated-db stdio runner; never registered with Chrome."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_native_preview import CancellablePipeIO, serve_preview
from bridge.attachment_repository import AttachmentJobRepository
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError
from bridge.poe_text import load_text_policy


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-schema7-test.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n': return 2
    try:
        store = AttachmentStore7(root / '.local/state.sqlite3')
        policy, _ = load_text_policy(root, 'app')
        repo = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
        # Restarting the sibling SDK process can exceed one second on Windows.
        # Use the production idle deadline; retirement must still interrupt
        # within the parent's six-second wait. Short IO deadlines have their
        # own tests in test_attachment_native_preview.py.
        transport = CancellablePipeIO(sys.stdin.fileno(), sys.stdout.fileno(), read_timeout=30, write_timeout=1)
        return serve_preview(repo, transport)
    except BridgeError:
        return 2


if __name__ == '__main__': raise SystemExit(main())
