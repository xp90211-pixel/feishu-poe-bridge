"""Synthetic database crash/commit harness; never used for the running project."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys

PROJECT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT))
from bridge.attachment_migration import migrate_schema7
from bridge.lock import ProcessLock


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-migration-test.marker'
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_MIGRATION_TEST_ROOT\n': return 2
    with ProcessLock(root / '.local/gateway.lock') as gateway, \
         ProcessLock(root / '.local/browser-executor.lock') as executor, \
         closing(sqlite3.connect((root / '.local/state.sqlite3').as_uri()+'?mode=rw', uri=True, isolation_level=None)) as c:
        c.execute('PRAGMA foreign_keys=ON'); c.execute('BEGIN IMMEDIATE')
        migrate_schema7(c, gateway_lock=gateway, executor_lock=executor)
        print('PREPARED', flush=True)
        if sys.stdin.buffer.read(1) == b'c':
            c.commit(); print('COMMITTED', flush=True)
        else: c.rollback()
    return 0


if __name__ == '__main__': raise SystemExit(main())
