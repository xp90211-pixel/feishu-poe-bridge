"""Fixed pythonw login entry, independent of Explorer's working directory."""
from pathlib import Path
import json
import os
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

def record(code, mode):
    path = ROOT / ('.local/daily-login-worker-entry.json' if mode == 'worker' else '.local/daily-login-entry.json')
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + '.' + str(os.getpid()) + '.tmp')
    try:
        with temp.open('w', encoding='utf-8') as stream:
            json.dump({'at':time.time(),'pid':os.getpid(),'mode':mode,'code':code}, stream)
            stream.flush(); os.fsync(stream.fileno())
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def main():
    modes = {():'legacy', ('--scheduled',):'scheduled', ('--manual',):'manual', ('--worker',):'worker'}
    mode = modes.get(tuple(sys.argv[1:]), 'invalid')
    if len(sys.argv) == 3 and sys.argv[1] == '--worker': mode = 'worker'
    try:
        record('DAILY_LOGIN_ENTRY_STARTED', mode)
        from bridge.daily_startup import login_main
        return login_main(ROOT)
    except Exception:
        try: record('DAILY_LOGIN_BOOTSTRAP_FAILED', mode)
        except Exception: pass
        return 2


if __name__ == '__main__':
    sys.exit(main())
