"""Exercise production Native selection on an isolated synthetic schema7 root."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.native_host import main

root = Path(sys.argv[1]).resolve()
marker = root/'.local/owner-text-runtime7-test.marker'
if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_OWNER_TEXT_RUNTIME7_ROOT\n':
    raise SystemExit(2)
raise SystemExit(main(root))
