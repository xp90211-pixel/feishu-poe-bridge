from contextlib import closing
import os
from pathlib import Path
import sqlite3
from unittest.mock import patch

from bridge.attachment_migration import MARKER, TARGET_CATALOG, catalog_digest
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError
from test_attachment_migration import MigrationFixture


class AttachmentStoreTests(MigrationFixture):
    def test_schema6_missing_database_and_wrong_filename_are_never_created_or_adopted(self):
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED'):
            AttachmentStore7(self.store.path)
        for path in (self.root/'missing/.local/state.sqlite3', self.root/'.local/unknown.sqlite3'):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_PATH_REJECTED'): AttachmentStore7(path)
            self.assertFalse(path.exists())
        self.assertFalse((self.root/'missing').exists())
        self.assertEqual(self.version(), '6'); self.preserved()

    def test_existing_migrated_store_opens_without_ddl_row_changes_or_charge(self):
        self.migrate(); store = AttachmentStore7(self.store.path)
        with closing(store.connect()) as c:
            self.assertEqual(c.total_changes, 0)
            self.assertEqual(catalog_digest(c), TARGET_CATALOG)
            self.assertEqual(c.execute('PRAGMA foreign_keys').fetchone()[0], 1)
            self.assertEqual(c.execute('PRAGMA busy_timeout').fetchone()[0], 10000)
        self.preserved(); self.assertEqual(self.used(), 1)

    def test_inherited_outbox_uses_committed_transactions_and_rollback_is_not_delivered(self):
        self.migrate(); store = AttachmentStore7(self.store.path)
        with self.assertRaisesRegex(RuntimeError, 'synthetic rollback'):
            with store.transaction() as c:
                store.emit(c, 'rollback-only', self.scope.key(), self.scope.chat_id, 'rollback')
                raise RuntimeError('synthetic rollback')
        self.assertIsNone(store.claim_delivery())
        with store.transaction() as c: store.emit(c, 'new-receipt', self.scope.key(), self.scope.chat_id, 'committed')
        item = AttachmentStore7(self.store.path).claim_delivery()
        self.assertEqual(item['content'], 'committed')
        AttachmentStore7(self.store.path).recover_delivery()
        self.assertIsNone(store.claim_delivery())
        with closing(store.connect()) as c:
            self.assertEqual(c.execute('SELECT state FROM outbox WHERE id=?', (item['id'],)).fetchone()[0], 'DELIVERY_UNKNOWN')
        self.assertEqual(self.used(), 1)

    def test_version_marker_and_catalog_changes_are_checked_on_every_connection(self):
        self.migrate(); store = AttachmentStore7(self.store.path)
        changes = [("UPDATE meta SET value='6' WHERE key='schema_version'", 'SCHEMA_UNSUPPORTED'),
                   ("UPDATE meta SET value='changed' WHERE key='attachment_schema_7'", 'SCHEMA_CHANGED'),
                   ('CREATE TABLE unexpected(id)', 'SCHEMA_CHANGED')]
        for sql, code in changes:
            with self.subTest(sql=sql), self.store.transaction() as c:
                c.execute(sql)
                # Publish each mutation, then restore it independently below.
            try:
                with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_'+code): store.connect()
            finally:
                with self.store.transaction() as c:
                    if 'schema_version' in sql: c.execute("UPDATE meta SET value='7' WHERE key='schema_version'")
                    elif 'attachment_schema_7' in sql:
                        from bridge.attachment_migration import DDL_SHA256
                        c.execute('UPDATE meta SET value=? WHERE key=?', (DDL_SHA256, MARKER))
                    else: c.execute('DROP TABLE unexpected')
        self.preserved()

    def test_schema_is_rechecked_after_waiting_for_begin_before_business_writes(self):
        self.migrate(); store = AttachmentStore7(self.store.path); original_connect = store.connect
        def changed_after_open():
            c = original_connect()
            with self.store.transaction() as writer:
                writer.execute("UPDATE meta SET value='8' WHERE key='schema_version'")
            return c
        with patch.object(store, 'connect', changed_after_open):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED'):
                with store.transaction() as c: store.emit(c, 'must-not-run', self.scope.key(), self.scope.chat_id, 'wrong')
        self.assertEqual(self.version(), '8'); self.preserved()

    def test_constructor_checks_foreign_key_integrity_without_repairing_it(self):
        self.migrate()
        with closing(sqlite3.connect(self.store.path)) as c:
            c.execute('INSERT INTO attachment_upload_jobs VALUES(?,?,?,?,?,?,?,?)',
                      ('missing-task', 'missing-grant', 'x', 'x', 'QUEUED', None, None, 1)); c.commit()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_INTEGRITY_FAILED'): AttachmentStore7(self.store.path)
        self.assertEqual(self.version(), '7'); self.preserved()

    def test_hardlink_and_directory_database_are_rejected(self):
        self.migrate(); alias = self.root/'.local/alias.sqlite3'
        os.link(self.store.path, alias)
        try:
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_PATH_REJECTED'): AttachmentStore7(self.store.path)
        finally: alias.unlink()
        directory = self.root/'directory/.local/state.sqlite3'; directory.mkdir(parents=True)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_PATH_REJECTED'): AttachmentStore7(directory)
        with closing(AttachmentStore7(self.store.path).connect()): pass
        self.preserved()

    def test_missing_or_replaced_database_is_not_recreated_or_silently_followed(self):
        self.migrate(); store = AttachmentStore7(self.store.path)
        database = Path(self.store.path); replacement = database.with_name('replacement.sqlite3')
        moved = database.with_name('original.sqlite3')
        # Every filesystem mutation below stays in this owned TemporaryDirectory.
        for path in (database, replacement, moved): self.assertTrue(path.resolve().is_relative_to(self.root.resolve()))
        with closing(self.store.connect()) as c, closing(sqlite3.connect(replacement)) as other:
            c.backup(other)
        database.rename(moved)
        try:
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_DATABASE_CHANGED'): store.connect()
            self.assertFalse(database.exists())
            replacement.rename(database)
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORE_DATABASE_CHANGED'): store.connect()
            with closing(AttachmentStore7(database).connect()) as c:
                self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '7')
        finally:
            if database.exists(): database.unlink()
            moved.rename(database)
        self.preserved()
