"""Unregistered synthetic Native v7 child; cannot open the user's live root."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_repository import AttachmentJobRepository
from bridge.attachment_store import AttachmentStore7
from bridge.attachment_selection_native import serve_selection_preview
from bridge.attachment_native_preview import CancellablePipeIO
from bridge.poe_text import load_text_policy


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-selection-test.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_SELECTION_ROOT\n':
        return 2
    policy, owner = load_text_policy(root, 'app')
    if owner['app_id'] != 'app' or owner['user_id'] != 'alice':
        return 2
    store = AttachmentStore7(root / '.local/state.sqlite3')
    repository = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
    return serve_selection_preview(repository, CancellablePipeIO(sys.stdin.fileno(), sys.stdout.fileno()))


if __name__ == '__main__':
    raise SystemExit(main())
