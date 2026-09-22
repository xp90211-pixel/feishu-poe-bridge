"""Deterministic test child: actual framing/dispatch, stubbed v4 business host.

No database, gateway, browser, Native registration or business authorization.
Only a freshly marked directory under this worktree's ignored diagnostic root.
"""
from pathlib import Path
import sys
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from bridge.domain import BridgeError
from bridge.native_host import main

MODES={'normal','request_error','runtime_error','close_error'}
root=Path(sys.argv[1]).resolve()
allowed=(ROOT/'.local/native-exit2-investigation/temp').resolve()
if (not root.is_relative_to(allowed) or root==allowed or sys.argv[2] not in MODES
        or (root/'synthetic.marker').read_bytes()!=b'NATIVE_EXIT2_SYNTHETIC\n'):
    raise SystemExit('Synthetic diagnostic root required')
mode=sys.argv[2]


class SyntheticHost:
    def __init__(self, active_root):
        assert active_root==root

    def respond(self, request):
        if request['action']!='hello':
            if mode=='request_error':raise BridgeError('SYNTHETIC_REQUEST_REJECTED')
            if mode=='runtime_error':raise RuntimeError('Synthetic exception')
        return {'v':4,'seq':request['seq'],'nonce':request['nonce'],'ok':True,'code':'SYNTHETIC_READY'}

    def close(self):
        sys.stderr.write('SYNTHETIC_CLOSE_CALLED\n')
        if mode=='close_error':raise OSError('Synthetic cleanup exception')


with patch('bridge.owner_text_entry7.owner_text_native_host',SyntheticHost):
    raise SystemExit(main(root))
