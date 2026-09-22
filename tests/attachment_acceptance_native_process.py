"""Synthetic-root child using the actual registered Native dispatch function."""
from pathlib import Path
import sys

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from bridge.native_host import main
from bridge.poe_text import load_text_policy

root=Path(sys.argv[1]).resolve()
marker=root/'.local/attachment-schema7-test.marker'
if root==ROOT or not marker.is_file() or marker.read_bytes()!=b'SYNTHETIC_ATTACHMENT_SCHEMA7_ROOT\n':raise SystemExit(2)
_,owner=load_text_policy(root,'app')
if owner['app_id']!='app' or owner['user_id']!='alice':raise SystemExit(2)
if len(sys.argv)==3:
    import re
    if re.fullmatch(r'chrome-extension://[a-p]{32}/',sys.argv[2]) is None:raise SystemExit(2)
    sys.argv=[sys.argv[0],sys.argv[2]]
raise SystemExit(main(root))
