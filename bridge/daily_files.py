"""Official-resource downloads and crash-safe cleanup of daily draft files.

The gateway owns its process lock. Download intent and a server-generated file
ID are committed before reading. References are detached and committed before
physical deletion; local_ref remains the exact cleanup registration until unlink
succeeds. Unknown files/directories are not scanned or recursively deleted.
"""
from contextlib import closing
import json
from pathlib import Path
import stat
import uuid

from .attachment_stream import AttachmentSpool, TransferBinding, FILE_LIMIT, _linked, _token
from .domain import BridgeError, Scope
from .daily_store import encoded, require


def spool_root(store):
    return Path(store.path).resolve().parent / 'daily-files'


def binding_for(topic, batch, *, task_id=None, kind=None):
    require(batch['session_id'] == topic['id'] and batch['scope'] == topic['scope'], 'FILE_SCOPE_MISMATCH')
    require(Scope(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id']).key()
            == topic['scope'], 'FILE_SCOPE_MISMATCH')
    return TransferBinding(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id'],
                           topic['id'], kind or ('draft' if topic['state'] == 'DRAFT' else 'topic'),
                           batch['id'], task_id)


def _reference(topic, batch, *, task_id=None):
    require(batch['spool_ref'], 'FILES_NOT_READY')
    try:
        reference = json.loads(batch['spool_ref'])
        require(type(reference) is dict and isinstance(reference.get('files'), list), 'FILE_REFERENCE_INVALID')
        stored = TransferBinding(**reference['binding'])
        expected_task = batch['task_id'] if task_id is None else task_id
        require(task_id is None or batch['task_id'] in (None, task_id), 'FILE_TASK_MISMATCH')
        expected = binding_for(topic, batch, task_id=expected_task, kind=stored.conversation_kind)
        require(stored == expected, 'FILE_BINDING_MISMATCH')
        _token(reference['storage_id'])
        return reference, expected
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, BridgeError):
            raise
        raise BridgeError('FILE_REFERENCE_INVALID') from None


def _check_submission(c, batch):
    current = c.execute('SELECT * FROM daily_batches WHERE id=?', (batch['id'],)).fetchone()
    require(current is not None and all(current[key] == batch[key] for key in
            ('session_id', 'scope', 'state', 'task_id', 'spool_ref')), 'FILE_BATCH_CHANGED')
    if batch['task_id'] is None:
        require(batch['state'] == 'OPEN', 'FILE_BATCH_NOT_READABLE')
        return
    row = c.execute('SELECT t.state,j.phase,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                    'WHERE t.id=? AND t.scope=?', (batch['task_id'], batch['scope'])).fetchone()
    require(row is not None and row['batch_id'] == batch['id'] and row['state'] in ('QUEUED', 'RUNNING')
            and row['phase'] in ('QUEUED', 'PREPARING', 'PREPARED'), 'FILE_SUBMISSION_NOT_SAFE')


def restore_batch(store, topic, batch, *, task_id=None):
    """Read only files for a known-not-submitted draft or claimed task."""
    reference, binding = _reference(topic, batch, task_id=task_id)
    with closing(store.connect()) as c:
        _check_submission(c, batch)
    return AttachmentSpool.restore(spool_root(store), reference, binding=binding,
                                   submission_state='NOT_SUBMITTED')


def _files(c, batch):
    return c.execute('SELECT * FROM daily_files WHERE batch_id=? ORDER BY rowid', (batch['id'],)).fetchall()


def _ready_reference(reference, files):
    """Select ready entries without deleting anything or changing binding."""
    by_id = {entry['file_id']: entry for entry in reference['files']}
    require(len(by_id) == len(reference['files']), 'FILE_BATCH_CHANGED')
    registered = {row['local_ref'] for row in files if row['local_ref'] is not None}
    require(set(by_id) <= registered, 'FILE_BATCH_CHANGED')
    ready = []
    for row in files:
        if row['state'] != 'READY':
            continue
        entry = by_id.get(row['local_ref'])
        require(entry is not None and entry['actual_size'] == row['size']
                and entry['name'] == row['name'] and entry['mime'] == row['mime']
                and entry['complete'] is True, 'FILE_BATCH_CHANGED')
        ready.append(entry)
    return {**reference, 'files': ready}


def freeze_batch(store, c, topic, batch, task_id):
    """Called in DailyStore.queue's transaction; deliberately does no unlink."""
    require(batch['state'] == 'OPEN' and batch['task_id'] is None, 'BATCH_ALREADY_FROZEN')
    files = _files(c, batch)
    active = [row for row in files if row['state'] != 'REMOVED']
    require(all(row['state'] == 'READY' for row in active), 'FILES_NOT_READY')
    if not active:
        return None
    reference, binding = _reference(topic, batch)
    require(reference.get('state') == 'OPEN', 'BATCH_ALREADY_FROZEN')
    reference = _ready_reference(reference, files)
    require(len(reference['files']) == len(active), 'FILE_BATCH_CHANGED')
    spool = AttachmentSpool.restore(spool_root(store), reference, binding=binding,
                                   submission_state='NOT_SUBMITTED')
    spool.freeze(task_id=task_id)
    frozen = spool.reference()
    c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?', (encoded(frozen), batch['id']))
    return frozen


def _storage_directory(store, reference):
    """Resolve only registered server tokens; do not create storage for GC."""
    root = spool_root(store)
    directory = root / _token(reference['storage_id'])
    for path in (root, directory):
        try:
            info = path.lstat()
        except FileNotFoundError:
            return directory, False
        require(not _linked(info) and stat.S_ISDIR(info.st_mode), 'FILE_STORAGE_INVALID')
    require(directory.resolve(strict=True).parent == root.resolve(strict=True), 'FILE_STORAGE_INVALID')
    return directory, True


def _unlink_registered(store, reference, file_id):
    """The caller has committed detachment before reaching this function."""
    require(not any(entry['file_id'] == file_id for entry in reference['files']), 'FILE_STILL_REFERENCED')
    directory, exists = _storage_directory(store, reference)
    path = directory / (_token(file_id) + '.bin')
    if not exists:
        return False
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    require(not _linked(info) and stat.S_ISREG(info.st_mode), 'FILE_STORAGE_INVALID')
    path.unlink()
    return True


class DailyFileDownloads:
    def __init__(self, service, source, *, stopped=lambda: False):
        self.service, self.store, self.source, self.stopped = service, service.store, source, stopped
        self.last_cleanup = {'deleted_files': 0, 'cleaned_batches': 0, 'retained': []}

    def _topic(self, c, batch):
        topic = self.store.topic(c, batch['session_id'], batch['scope'])
        self.service.authorize(Scope(topic['app_id'], topic['tenant_key'], topic['user_id'], topic['chat_id']))
        binding_for(topic, batch)
        return topic

    def _open_spool(self, c, topic, batch):
        if not batch['spool_ref']:
            spool = AttachmentSpool(spool_root(self.store), binding_for(topic, batch))
            reference = spool.reference()
        else:
            reference, binding = _reference(topic, batch)
            require(reference.get('state') == 'OPEN', 'BATCH_ALREADY_FROZEN')
            reference = _ready_reference(reference, _files(c, batch))
            spool = AttachmentSpool.restore(spool_root(self.store), reference, binding=binding,
                                            submission_state='NOT_SUBMITTED')
        c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?', (encoded(reference), batch['id']))
        return spool

    def poll_once(self):
        if self.stopped():
            return False
        query = ("SELECT f.* FROM daily_files f JOIN daily_batches b ON b.id=f.batch_id "
                 "JOIN daily_sessions s ON s.id=b.session_id WHERE f.state='PENDING' AND b.state='OPEN' "
                 "AND s.app_id=? AND s.tenant_key=? AND NOT EXISTS(SELECT 1 FROM daily_files active "
                 "WHERE active.batch_id=b.id AND active.state='DOWNLOADING') ORDER BY f.rowid LIMIT 1")
        params = (self.service.app_id, self.service.tenant_key)
        with closing(self.store.connect()) as c:
            if c.execute(query, params).fetchone() is None:
                return False
        with self.store.transaction() as c:
            row = c.execute(query, params).fetchone()
            if row is None:
                return False
            file = dict(row)
            batch = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (file['batch_id'],)).fetchone())
            topic = self._topic(c, batch)
            require(file['app_id'] == topic['app_id'] and file['local_ref'] is None, 'FILE_SCOPE_MISMATCH')
            try:
                spool = self._open_spool(c, topic, batch)
            except BridgeError as error:
                c.execute("UPDATE daily_files SET state='FAILED',error_code=? WHERE id=?", (error.code, file['id']))
                self.service.issue_card(c, self.service.changed(c, topic))
                return True
            # Intent and exact filename precede network reads and fsync. A crash
            # cannot produce an unregistered completed payload from this path.
            local_ref = uuid.uuid4().hex
            c.execute("UPDATE daily_files SET state='DOWNLOADING',local_ref=?,error_code=NULL WHERE id=?",
                      (local_ref, file['id']))
        item, error = None, None
        try:
            require(not self.stopped(), 'FILE_DOWNLOAD_INTERRUPTED')
            require(file['resource_type'] in ('file', 'image'), 'FILE_RESOURCE_TYPE_INVALID')
            with self.source.open(file['source_message_id'], file['resource_key'],
                                  resource_type=file['resource_type']) as (stream, length):
                require(length is None or type(length) is int and 0 <= length <= FILE_LIMIT, 'FILE_SIZE_REJECTED')
                require(file['declared_size'] is None or length is None or length == file['declared_size'],
                        'FILE_RESOURCE_LENGTH_MISMATCH')
                headers = getattr(stream, 'headers', None) or {}
                mime = headers.get('Content-Type', 'application/octet-stream').split(';', 1)[0].strip()
                stopped = self.stopped

                class CancellableReader:
                    def read(self, limit):
                        require(not stopped(), 'FILE_DOWNLOAD_INTERRUPTED')
                        return stream.read(limit)

                item = spool.receive(CancellableReader(), name=file['name'], mime=mime,
                                     declared_size=length if length is not None else file['declared_size'],
                                     file_id=local_ref)
        except BridgeError as failure:
            item, error = None, failure.code
        except Exception:
            item, error = None, 'FILE_DOWNLOAD_FAILED'
        reference = spool.reference()
        if item is None:
            reference['files'] = [entry for entry in reference['files'] if entry['file_id'] != local_ref]
        with self.store.transaction() as c:
            row = c.execute('SELECT state,local_ref FROM daily_files WHERE id=?', (file['id'],)).fetchone()
            require(row is not None and row['state'] == 'DOWNLOADING' and row['local_ref'] == local_ref,
                    'FILE_DOWNLOAD_STATE_CHANGED')
            if item is None:
                c.execute("UPDATE daily_files SET state='FAILED',error_code=? WHERE id=?", (error, file['id']))
            else:
                c.execute("UPDATE daily_files SET state='READY',size=?,mime=?,error_code=NULL WHERE id=?",
                          (item.actual_size, item.mime, file['id']))
            c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?', (encoded(reference), batch['id']))
            current = self.store.topic(c, topic['id'], topic['scope'])
            self.service.issue_card(c, self.service.changed(c, current))
        self.last_cleanup = self._collect_detached(batch['id'])
        return True

    def recover(self):
        """Run after the gateway lock, before starting download workers."""
        batches, topics, count = set(), {}, 0
        with self.store.transaction() as c:
            rows = c.execute("SELECT f.id,f.batch_id FROM daily_files f JOIN daily_batches b ON b.id=f.batch_id "
                "JOIN daily_sessions s ON s.id=b.session_id WHERE f.state='DOWNLOADING' "
                "AND s.app_id=? AND s.tenant_key=?", (self.service.app_id, self.service.tenant_key)).fetchall()
            for row in rows:
                batch = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (row['batch_id'],)).fetchone())
                topic = self._topic(c, batch)
                topics[topic['id']] = topic
                batches.add(batch['id'])
                c.execute("UPDATE daily_files SET state='FAILED',error_code='FILE_DOWNLOAD_INTERRUPTED' WHERE id=?",
                          (row['id'],))
                count += 1
            for topic in topics.values():
                self.service.issue_card(c, self.service.changed(c, topic))
        result = {'interrupted': count, 'deleted_files': 0, 'cleaned_batches': 0, 'retained': []}
        for batch_id in batches:
            self._merge(result, self._collect_detached(batch_id))
        self.last_cleanup = result
        return result

    def remove(self, c, topic, batch, file_ids):
        """Compatibility helper: database-only removal within the caller's TX."""
        require(batch['state'] == 'OPEN', 'BATCH_ALREADY_FROZEN')
        self._topic(c, batch)
        require(topic['id'] == batch['session_id'], 'FILE_SCOPE_MISMATCH')
        for file_id in file_ids:
            row = c.execute('SELECT state FROM daily_files WHERE id=? AND batch_id=?', (file_id, batch['id'])).fetchone()
            require(row is not None and row['state'] != 'DOWNLOADING', 'FILE_DOWNLOAD_IN_PROGRESS')
            c.execute("UPDATE daily_files SET state='REMOVED' WHERE id=? AND batch_id=?", (file_id, batch['id']))
        if batch['spool_ref']:
            reference, unused = _reference(topic, batch)
            require(reference.get('state') == 'OPEN', 'BATCH_ALREADY_FROZEN')
            reference = _ready_reference(reference, _files(c, batch))
            c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?', (encoded(reference), batch['id']))

    def _can_clean(self, c, batch):
        if c.execute("SELECT 1 FROM daily_files WHERE batch_id=? AND state='DOWNLOADING'", (batch['id'],)).fetchone():
            return False
        if batch['task_id'] is None:
            return not c.execute('SELECT 1 FROM daily_jobs WHERE batch_id=?', (batch['id'],)).fetchone()
        row = c.execute('SELECT t.state,j.phase,j.batch_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id '
                        'WHERE t.id=? AND t.scope=?', (batch['task_id'], batch['scope'])).fetchone()
        if (row is None or row['batch_id'] != batch['id'] or row['state'] not in ('SUCCEEDED', 'FAILED', 'CANCELLED')
                or row['phase'] in ('INTENT', 'SUBMITTED', 'UNKNOWN', 'NEEDS_REVIEW')):
            return False
        executor = c.execute('SELECT task_id,clean FROM daily_executor WHERE id=1').fetchone()
        return executor is not None and (executor['task_id'] != batch['task_id'] or executor['clean'] == 1)

    @staticmethod
    def _merge(target, source):
        for key in ('deleted_files', 'cleaned_batches'):
            target[key] += source.get(key, 0)
        target['retained'].extend(source.get('retained', []))

    def _collect_detached(self, batch_id, *, limit=32):
        result = {'deleted_files': 0, 'cleaned_batches': 0, 'retained': []}
        try:
            with self.store.transaction() as c:
                row = c.execute('SELECT * FROM daily_batches WHERE id=?', (batch_id,)).fetchone()
                if row is None or not row['spool_ref']:
                    return result
                batch = dict(row)
                topic = self._topic(c, batch)
                if batch['state'] not in ('OPEN', 'CLEANING') or not self._can_clean(c, batch):
                    return result
                reference, unused = _reference(topic, batch)
                rows = c.execute("SELECT id,local_ref,state FROM daily_files WHERE batch_id=? AND local_ref IS NOT NULL "
                    "AND state IN ('REMOVED','FAILED','CLEANING') ORDER BY rowid LIMIT ?", (batch_id, limit)).fetchall()
                for row in rows:
                    if any(entry['file_id'] == row['local_ref'] for entry in reference['files']):
                        continue  # Detachment must already be committed.
                    deleted = _unlink_registered(self.store, reference, row['local_ref'])
                    c.execute("UPDATE daily_files SET local_ref=NULL,state=CASE WHEN state='CLEANING' THEN 'CLEANED' ELSE state END "
                              'WHERE id=? AND local_ref=?', (row['id'], row['local_ref']))
                    result['deleted_files'] += int(deleted)
        except (BridgeError, OSError) as error:
            result['retained'].append(error.code if isinstance(error, BridgeError) else 'FILE_CLEANUP_FAILED')
        return result

    def cleanup_expired(self, *, limit=32):
        """Clean explicit terminal/EXPIRED batches; impose no implicit TTL.

        The process owns only its configured app/enterprise. Queued, running,
        unknown, or browser-held tasks remain intact. CLEANING commits before
        unlink and is resumable. An unrelated file makes rmdir fail safely.
        """
        require(type(limit) is int and 1 <= limit <= 256, 'FILE_CLEANUP_LIMIT_INVALID')
        result = {'deleted_files': 0, 'cleaned_batches': 0, 'retained': []}
        with closing(self.store.connect()) as c:
            rows = c.execute('SELECT b.id FROM daily_batches b JOIN daily_sessions s ON s.id=b.session_id '
                "WHERE b.spool_ref IS NOT NULL AND (b.state IN ('DONE','FAILED','CANCELLED','EXPIRED','CLEANING') "
                "OR b.state='OPEN' AND EXISTS(SELECT 1 FROM daily_files f WHERE f.batch_id=b.id "
                "AND f.state IN ('REMOVED','FAILED') AND f.local_ref IS NOT NULL)) "
                "AND NOT EXISTS(SELECT 1 FROM daily_files f WHERE f.batch_id=b.id AND f.state='DOWNLOADING') "
                "AND (b.task_id IS NULL OR EXISTS(SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id "
                "WHERE t.id=b.task_id AND j.batch_id=b.id AND t.state IN ('SUCCEEDED','FAILED','CANCELLED') "
                "AND j.phase NOT IN ('INTENT','SUBMITTED','UNKNOWN','NEEDS_REVIEW'))) "
                'AND NOT EXISTS(SELECT 1 FROM daily_executor e WHERE e.task_id=b.task_id AND e.clean!=1) '
                'AND s.app_id=? AND s.tenant_key=? ORDER BY b.created,b.id LIMIT ?',
                (self.service.app_id, self.service.tenant_key, limit)).fetchall()
        for selected in rows:
            try:
                terminal = False
                with self.store.transaction() as c:
                    batch = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (selected['id'],)).fetchone())
                    if batch['state'] not in ('OPEN','DONE','FAILED','CANCELLED','EXPIRED','CLEANING'):
                        continue  # A selected OPEN batch may since have been retained.
                    topic = self._topic(c, batch)
                    if not batch['spool_ref'] or not self._can_clean(c, batch):
                        continue
                    reference, unused = _reference(topic, batch)
                    if batch['state'] == 'OPEN':
                        require(reference.get('state') == 'OPEN', 'BATCH_ALREADY_FROZEN')
                        reference = _ready_reference(reference, _files(c, batch))
                    else:
                        terminal = True
                        reference = {**reference, 'state': 'OPEN', 'files': []}
                        c.execute("UPDATE daily_files SET state='CLEANING' WHERE batch_id=? "
                                  "AND state NOT IN ('REMOVED','FAILED','CLEANED')", (batch['id'],))
                        c.execute("UPDATE daily_batches SET state='CLEANING' WHERE id=?", (batch['id'],))
                    c.execute('UPDATE daily_batches SET spool_ref=? WHERE id=?', (encoded(reference), batch['id']))
                self._merge(result, self._collect_detached(batch['id'], limit=limit))
                if not terminal:
                    continue
                with self.store.transaction() as c:
                    current = dict(c.execute('SELECT * FROM daily_batches WHERE id=?', (batch['id'],)).fetchone())
                    if current['state'] != 'CLEANING' or not self._can_clean(c, current):
                        continue
                    if c.execute('SELECT 1 FROM daily_files WHERE batch_id=? AND local_ref IS NOT NULL',
                                 (batch['id'],)).fetchone():
                        continue
                    reference, unused = _reference(self._topic(c, current), current)
                    require(not reference['files'], 'FILE_STILL_REFERENCED')
                    directory, exists = _storage_directory(self.store, reference)
                    if exists:
                        try:
                            directory.rmdir()
                        except OSError:
                            raise BridgeError('FILE_CLEANUP_UNREGISTERED_CONTENT_RETAINED') from None
                    c.execute("UPDATE daily_batches SET state='CLEANED',spool_ref=NULL WHERE id=?", (batch['id'],))
                    result['cleaned_batches'] += 1
            except (BridgeError, OSError) as error:
                result['retained'].append(error.code if isinstance(error, BridgeError) else 'FILE_CLEANUP_FAILED')
        self.last_cleanup = result
        return result
