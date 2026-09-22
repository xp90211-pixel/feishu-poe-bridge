"""Explicit existing-schema7 store, currently used only by synthetic previews.

This entry never creates a database, migrates it or changes the default Store.
Opening a connection checks its version/catalog again; transactions repeat the
check after BEGIN IMMEDIATE so a change while waiting for the writer is caught.
"""
from contextlib import contextmanager
from pathlib import Path
import sqlite3
import stat

from .attachment_migration import (DDL_SHA256, MARKER, TARGET_CATALOG,
                                   catalog_digest, connection_root, plan_schema7)
from .domain import BridgeError
from .store import Store


def require(ok, code):
    if not ok: raise BridgeError(code)


class AttachmentStore7(Store):
    def __init__(self, path):
        # Deliberately do not call Store.__init__: its schema6 startup owns DDL.
        try:
            raw = Path(path).absolute()
            self._path_signature(raw)
            self._database = raw.resolve(strict=True)
            require(self._database.name == 'state.sqlite3' and self._database.parent.name == '.local',
                    'ATTACHMENT_STORE_PATH_REJECTED')
            self.path = str(self._database)
            self._root = self._database.parent.parent
            self._identity = self._path_signature(self._database)
            c = self._open('ro')
            try:
                # Full integrity check at construction. Pending runtime work is
                # expected here; migration's idle-only requirement does not apply.
                plan = plan_schema7(c)
                require(plan['from_version'] == 7, 'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED')
            except BridgeError as exc:
                if exc.code == 'ATTACHMENT_MIGRATION_INTEGRITY_FAILED':
                    raise BridgeError('ATTACHMENT_STORE_INTEGRITY_FAILED') from None
                raise
            finally:
                c.close()
        except BridgeError:
            raise
        except (OSError, ValueError, TypeError):
            raise BridgeError('ATTACHMENT_STORE_PATH_REJECTED') from None

    @staticmethod
    def _path_signature(path):
        signature = []
        for index, component in enumerate((path, *path.parents)):
            st = component.lstat()
            require(not stat.S_ISLNK(st.st_mode) and not getattr(st, 'st_file_attributes', 0) & 0x400,
                    'ATTACHMENT_STORE_PATH_REJECTED')
            require((stat.S_ISREG(st.st_mode) and st.st_nlink == 1) if index == 0 else stat.S_ISDIR(st.st_mode),
                    'ATTACHMENT_STORE_PATH_REJECTED')
            signature.append((st.st_dev, st.st_ino))
        return tuple(signature)

    def _check_path(self):
        try:
            require(self.path == str(self._database) and self._path_signature(self._database) == self._identity,
                    'ATTACHMENT_STORE_DATABASE_CHANGED')
        except OSError:
            raise BridgeError('ATTACHMENT_STORE_DATABASE_CHANGED') from None

    def _check_schema(self, c):
        self._check_path()
        require(connection_root(c) == self._root, 'ATTACHMENT_STORE_PATH_REJECTED')
        require(c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone() is not None,
                'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED')
        row = c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        require(row is not None and row[0] == '7', 'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED')
        marker = c.execute('SELECT value FROM meta WHERE key=?', (MARKER,)).fetchone()
        require(marker is not None and marker[0] == DDL_SHA256 and catalog_digest(c) == TARGET_CATALOG,
                'ATTACHMENT_STORE_SCHEMA_CHANGED')

    def _open(self, mode):
        c = None
        try:
            self._check_path()
            c = sqlite3.connect(self._database.as_uri() + '?mode=' + mode, uri=True,
                                timeout=10, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute('PRAGMA foreign_keys=ON')
            c.execute('PRAGMA busy_timeout=10000')
            self._check_schema(c)
            return c
        except BaseException as exc:
            if c is not None: c.close()
            if isinstance(exc, sqlite3.Error):
                raise BridgeError('ATTACHMENT_STORE_OPEN_FAILED') from None
            raise

    def connect(self):
        return self._open('rw')

    def require_transaction(self, c):
        super().require_transaction(c)
        self._check_schema(c)

    # An attachment task has a second durable state machine. Inherited generic
    # task operations would update tasks without its upload job or proof.
    def claim(self, seconds=60, validator=None):
        raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')

    def finish(self, task_id, lease, result, validator=None):
        raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')

    def hold_for_review(self, task_id, lease):
        raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')

    def recover_execution(self):
        raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')

    def cancel_queued(self, c, task_id, scope):
        raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')

    def check_attachment_clear(self, c, draft_id):
        self.require_transaction(c)
        rows = c.execute('SELECT t.state,j.phase FROM attachment_upload_grants g '
            'LEFT JOIN tasks t ON t.id=g.consumed_task_id LEFT JOIN attachment_upload_jobs j ON j.task_id=t.id '
            'WHERE g.draft_id=? AND g.consumed_task_id IS NOT NULL', (draft_id,)).fetchall()
        require(all(row['state'] == row['phase'] and row['state'] in ('CANCELLED','CLOSED_UNCONFIRMED') for row in rows),
                'ATTACHMENT_ACTIVE_TASK_USE_CANCEL_OR_REVIEW')

    def resolve_review(self, kind, object_id, decision):
        if kind == 'task':
            raise BridgeError('ATTACHMENT_STORE_TYPED_OPERATION_REQUIRED')
        return super().resolve_review(kind, object_id, decision)

    @contextmanager
    def transaction(self):
        c = self.connect()
        try:
            c.execute('BEGIN IMMEDIATE')
            self._check_schema(c)
            yield c
            c.commit()
        except BaseException:
            c.rollback()
            raise
        finally:
            c.close()
