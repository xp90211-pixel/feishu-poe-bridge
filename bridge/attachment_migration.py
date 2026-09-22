"""Explicit schema6 -> schema7 migration, absent from Store startup and CLI.

Only synthetic databases are migrated in this phase. The caller owns both
project process locks and one transaction; this module never commits it.
"""
from contextlib import contextmanager
import hashlib
import json
from pathlib import Path
import sqlite3
import uuid

from .domain import BridgeError
from .lock import ProcessLock

SCHEMA_7_SQL = '''
CREATE TABLE attachment_upload_grants (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, draft_id TEXT NOT NULL UNIQUE,
 text_grant_id TEXT NOT NULL, policy_hash TEXT NOT NULL,
 manifest_sha256 TEXT NOT NULL, created REAL NOT NULL, expires REAL NOT NULL,
 consumed_task_id TEXT UNIQUE, revoked INTEGER NOT NULL DEFAULT 0 CHECK(revoked IN (0,1)));
CREATE TABLE attachment_upload_jobs (
 task_id TEXT PRIMARY KEY REFERENCES tasks(id),
 upload_grant_id TEXT NOT NULL UNIQUE REFERENCES attachment_upload_grants(id),
 request_sha256 TEXT NOT NULL, snapshot_sha256 TEXT NOT NULL,
 phase TEXT NOT NULL, binding TEXT, error TEXT, updated REAL NOT NULL);
'''
SOURCE_CATALOG = 'd105d5fbc3e202fda04fcd2374400832b931387dcf848fc2a182bc2597553f25'
TARGET_CATALOG = 'bf218f6b712c7e0959e80f1d92fe7e53740d1529bfa9a1a29875c3b6fe8edcaf'
DDL_SHA256 = '916ed9613b06ec35c019f92daa1e6694acb1a44d8f2f4df71a1d29f44c4a7bd8'
MARKER = 'attachment_schema_7'
LEGACY_TABLES = ('attachment_drafts','attachment_files','inbound','meta','outbox','poe_execution',
    'poe_grants','poe_text_current','poe_text_grants','poe_text_jobs','poe_text_parameter_checks',
    'poe_text_sessions','poe_text_settings','principals','review_audit','runtime_health','tasks')


def require(ok, code):
    if not ok: raise BridgeError(code)


def connection_root(c):
    require(isinstance(c, sqlite3.Connection), 'ATTACHMENT_MIGRATION_CONNECTION_REQUIRED')
    databases = c.execute('PRAGMA database_list').fetchall()
    main = [r[2] for r in databases if r[1] == 'main']
    require(len(main) == 1 and main[0] and all(r[1] in ('main','temp') for r in databases),
            'ATTACHMENT_MIGRATION_DATABASE_REQUIRED')
    # SQLite may create an empty temp schema during its own work. Reject named
    # temp objects that could shadow application tables, not the empty schema.
    if any(r[1] == 'temp' for r in databases):
        require(c.execute('SELECT 1 FROM sqlite_temp_master LIMIT 1').fetchone() is None,
                'ATTACHMENT_MIGRATION_DATABASE_REQUIRED')
    path = Path(main[0]).resolve()
    root = path.parent.parent
    require(path == root / '.local/state.sqlite3' and c.execute('PRAGMA foreign_keys').fetchone()[0] == 1,
            'ATTACHMENT_MIGRATION_DATABASE_REQUIRED')
    return root


def catalog_digest(c):
    rows = [(t,n,table,' '.join(sql.split()) if sql else None) for t,n,table,sql in c.execute(
        "SELECT type,name,tbl_name,sql FROM sqlite_master WHERE name NOT GLOB 'sqlite_*' ORDER BY type,name")]
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False, separators=(',',':')).encode()).hexdigest()


def _inspect(c):
    connection_root(c)
    require(hashlib.sha256(SCHEMA_7_SQL.strip().encode()).hexdigest() == DDL_SHA256,
            'ATTACHMENT_MIGRATION_DEFINITION_CHANGED')
    require(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None,
            'ATTACHMENT_MIGRATION_SCHEMA_UNSUPPORTED')
    version = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    require(version is not None and version[0] in ('6','7'), 'ATTACHMENT_MIGRATION_SCHEMA_UNSUPPORTED')
    marker = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
    if version[0] == '6':
        require(marker is None and catalog_digest(c) == SOURCE_CATALOG, 'ATTACHMENT_MIGRATION_SCHEMA_CHANGED')
    else:
        require(marker is not None and marker[0] == DDL_SHA256 and catalog_digest(c) == TARGET_CATALOG,
                'ATTACHMENT_MIGRATION_SCHEMA_CHANGED')
    require([tuple(r) for r in c.execute('PRAGMA quick_check')] == [('ok',)], 'ATTACHMENT_MIGRATION_INTEGRITY_FAILED')
    require(c.execute('PRAGMA foreign_key_check').fetchone() is None, 'ATTACHMENT_MIGRATION_INTEGRITY_FAILED')
    pending = {
        'tasks': c.execute("SELECT COUNT(*) FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone()[0],
        'outbox': c.execute("SELECT COUNT(*) FROM outbox WHERE state IN ('PENDING','SENDING','DELIVERY_UNKNOWN')").fetchone()[0],
        'drafts': c.execute("SELECT COUNT(*) FROM attachment_drafts WHERE state IN ('OPEN','BLOCKED','SEALED')").fetchone()[0]}
    return {'from_version': int(version[0]), 'to_version': 7,
            'action': 'MIGRATE' if version[0] == '6' else 'ALREADY_APPLIED',
            'ready': not any(pending.values()), 'pending': pending, 'advisory_only': True, 'poe_upload_enabled': False}


def plan_schema7(c):
    """Read-only, advisory inspection. Apply repeats it under the caller's lock."""
    try: return _inspect(c)
    except sqlite3.Error: raise BridgeError('ATTACHMENT_MIGRATION_INSPECTION_FAILED') from None


def _held(lock, expected):
    require(type(lock) is ProcessLock and lock.file is not None and not lock.file.closed
            and lock.path.resolve() == expected, 'ATTACHMENT_MIGRATION_LOCKS_REQUIRED')


@contextmanager
def _savepoint(c):
    name = 'attachment_migration_' + uuid.uuid4().hex
    c.execute('SAVEPOINT ' + name)
    try:
        yield
        c.execute('RELEASE SAVEPOINT ' + name)
    except BaseException:
        if c.in_transaction:
            c.execute('ROLLBACK TO SAVEPOINT ' + name)
            c.execute('RELEASE SAVEPOINT ' + name)
        raise


def _legacy_digest(c, *, exclude_runtime_health=False):
    digest = hashlib.sha256()
    def add(value):
        if value is None: data=b'n'
        elif isinstance(value, bytes): data=b'b'+value
        elif isinstance(value, str): data=b's'+value.encode('utf-8')
        elif isinstance(value, int): data=b'i'+str(value).encode('ascii')
        else: data=b'f'+value.hex().encode('ascii')
        digest.update(len(data).to_bytes(8,'big')); digest.update(data)
    for table in LEGACY_TABLES:
        if exclude_runtime_health and table == 'runtime_health': continue
        add(table)
        # Table names are frozen constants, never supplied by database content.
        condition = " WHERE key NOT IN ('schema_version','attachment_schema_7')" if table == 'meta' else ''
        for row in c.execute('SELECT rowid,* FROM '+table+condition+' ORDER BY rowid'):
            add(len(row))
            for value in row: add(value)
    return digest.hexdigest()


def migrate_schema7(c, *, gateway_lock, executor_lock):
    """Apply in an existing transaction after taking gateway then executor locks.

    Return means changes are prepared inside the transaction, not committed.
    Existing Store deliberately still rejects schema7, preventing downgrade.
    """
    try:
        root = connection_root(c)
        require(c.in_transaction, 'ATTACHMENT_MIGRATION_TRANSACTION_REQUIRED')
        _held(gateway_lock, root / '.local/gateway.lock')
        _held(executor_lock, root / '.local/browser-executor.lock')
        before = _inspect(c)
        require(before['ready'], 'ATTACHMENT_MIGRATION_PENDING_WORK')
        if before['action'] == 'ALREADY_APPLIED':
            return {'changed': False, 'version': 7, 'committed': False, 'poe_upload_enabled': False}
        with _savepoint(c):
            original = _legacy_digest(c)
            # executescript would commit a pending legacy-control transaction.
            # Each of these two fixed DDL statements remains in the savepoint.
            for statement in SCHEMA_7_SQL.strip().split(';'):
                if statement.strip(): c.execute(statement)
            c.execute('INSERT INTO meta(key,value) VALUES(?,?)', (MARKER, DDL_SHA256))
            changed = c.execute("UPDATE meta SET value='7' WHERE key='schema_version' AND value='6'")
            require(changed.rowcount == 1, 'ATTACHMENT_MIGRATION_SCHEMA_CHANGED')
            require(_inspect(c)['action'] == 'ALREADY_APPLIED' and _legacy_digest(c) == original,
                    'ATTACHMENT_MIGRATION_OLD_ROWS_CHANGED')
        return {'changed': True, 'version': 7, 'committed': False, 'poe_upload_enabled': False}
    except sqlite3.Error:
        raise BridgeError('ATTACHMENT_MIGRATION_FAILED') from None
