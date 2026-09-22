"""Dedicated-profile Native entry; only the existing typed daily protocol."""
import os
from pathlib import Path
import re
import sys

from .daily_store import require
from .daily_startup import settings
from .daily_native import serve_native
from .native_protocol import read_message, write_message
from .domain import BridgeError


def main():
    if os.name == 'nt':
        import msvcrt
        msvcrt.setmode(sys.stdin.fileno(), os.O_BINARY)
        msvcrt.setmode(sys.stdout.fileno(), os.O_BINARY)
    try:
        root = Path(__file__).resolve().parent.parent
        config = settings(root)
        require(config and config.get('mode') == 'headless', 'DAILY_HEADLESS_DISABLED')
        args = sys.argv[1:]
        require(len(args) in (1, 2) and args[0] == 'chrome-extension://' + config['extension_id'] + '/'
                and (len(args) == 1 or re.fullmatch(r'--parent-window=[0-9]+', args[1])),
                'DAILY_NATIVE_ORIGIN_REJECTED')
        first = read_message(getattr(sys.stdin.buffer, 'raw', sys.stdin.buffer), strict=True)
        require(type(first) is dict and first.get('v') == 15, 'DAILY_NATIVE_FRAME_INVALID')
        return serve_native(root, first, sys.stdin.fileno(), sys.stdout.fileno(), args[0])
    except Exception as error:
        code = error.code if isinstance(error, BridgeError) else 'DAILY_HEADLESS_NATIVE_FAILED'
        try:
            write_message(sys.stdout.buffer, {'v': 15, 'ok': False, 'code': code})
        except Exception:
            pass
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
