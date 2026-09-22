"""Synthetic stdio driver runner, not a registered/live Native Host."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_native_preview import CancellablePipeIO, serve_preview
from bridge.attachment_repository import AttachmentJobRepository
from bridge.poe_text import load_text_policy
from bridge.store import Store


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-test-root.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_TEST_ROOT\n': return 2
    store = Store(root / '.local/state.sqlite3')
    policy, _ = load_text_policy(root, 'app')
    repo = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
    transport = CancellablePipeIO(sys.stdin.fileno(), sys.stdout.fileno(), read_timeout=1, write_timeout=1)
    return serve_preview(repo, transport)


if __name__ == '__main__': raise SystemExit(main())
