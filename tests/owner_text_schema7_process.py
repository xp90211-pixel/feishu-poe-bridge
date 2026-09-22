"""Test-only factory injection into the actual v4 Native main; no registration."""
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from bridge.native_host import main
from bridge.owner_text_schema7 import OwnerTextHost7

root = Path(sys.argv[1]).resolve()
marker = root/'.local/owner-text-schema7-test.marker'
if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_OWNER_TEXT_SCHEMA7_ROOT\n':
    raise SystemExit(2)
with patch('bridge.owner_text_entry7.owner_text_native_host', OwnerTextHost7):
    raise SystemExit(main(root))
