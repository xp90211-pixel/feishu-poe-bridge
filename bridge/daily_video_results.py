"""Durable video-result intake and ordinary Feishu file delivery.

This is the output half of the daily executor, not a video generator or a URL
downloader. The browser must establish completion for the bound question before
calling begin. No URL, local path, file key or content digest comes from it.
"""
import base64
from contextlib import closing
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from .attachment_stream import CHUNK_BYTES, MAX_CHUNK_BYTES, _linked
from .config import valid_identifier
from .daily_execution import DailyExecution, MESSAGE, TOKEN, matches
from .daily_store import DailyStore, encoded, require
from .domain import BridgeError, Scope
from .lock import ProcessLock

MODEL = 'Gemini-Omni-1.1-Flash'
PROFILE = 'omni-video-v1'
REFERENCE_PROFILE = 'omni-video-v2'
VIDEO_PROFILES = {MODEL: (PROFILE, REFERENCE_PROFILE),
                  'Gemini-Omni-1.2-Flash': ('omni-12-video-v1', 'omni-12-video-v2'),
                  'Seedance-2.5-EL': ('seedance-25-el-video-v1', 'seedance-25-el-video-v2')}
VIDEO_MODELS = tuple(VIDEO_PROFILES)
REFERENCE_PROFILES = (REFERENCE_PROFILE, 'omni-12-video-v1', 'omni-12-video-v2',
                      'seedance-25-el-video-v1', 'seedance-25-el-video-v2')
CAPABILITY = 'omni-mp4-v1'
REFERENCE_CAPABILITY = 'omni-reference-v1'
LINK_CAPABILITY = 'omni-link-v1'
# Wire counters use JSON numbers in Chrome. This is an exact-integer contract,
# not an output quota; there is no bridge product limit on total output bytes.
NATIVE_MAX_EXACT_INTEGER = (1 << 53) - 1
SCHEMA = '''CREATE TABLE daily_video_results (
 task_id TEXT PRIMARY KEY REFERENCES tasks(id),
 transfer_id TEXT NOT NULL UNIQUE, state TEXT NOT NULL,
 declared_size INTEGER, size INTEGER NOT NULL DEFAULT 0,
 local_ref TEXT, file_key TEXT, outbox_id TEXT REFERENCES outbox(id),
 error_code TEXT, created REAL NOT NULL, delivery_paused INTEGER NOT NULL DEFAULT 0);
INSERT INTO meta(key,value) VALUES('daily_video_results_schema','1');'''


def is_video(snapshot):
    return snapshot.get('model', {}).get('id') in VIDEO_PROFILES


def has_video_profile(model):
    return model.get('profile') in VIDEO_PROFILES.get(model.get('id'), ())


def expected_video_mime(snapshot):
    model = snapshot.get('model', {})
    require(has_video_profile(model), 'DAILY_VIDEO_PROFILE_UNSUPPORTED')
    if model['profile'] == 'seedance-25-el-video-v2':
        output = snapshot.get('parameters', {}).get('format')
        require(output in ('mp4', 'mov'), 'DAILY_VIDEO_FORMAT_UNSUPPORTED')
        return 'video/quicktime' if output == 'mov' else 'video/mp4'
    return 'video/mp4'


def require_video_metadata(snapshot, media, code='DAILY_WAIT_RESULT_UNVERIFIED'):
    mime = expected_video_mime(snapshot)
    require(type(media) is dict and set(media) == {'mime', 'width', 'height', 'duration'}
            and media['mime'] == mime, code)
    # MOV may be downloadable but unsupported by Chrome's decoder. A completed
    # unique original-file link + matching anonymous HEAD supplies the result;
    # null is explicit missing metadata, never synthetic dimensions/duration.
    absent = all(media[k] is None for k in ('width', 'height', 'duration'))
    decoded = (all(type(media[k]) is int and 0 < media[k] <= 32768 for k in ('width', 'height'))
               and type(media['duration']) in (int, float) and math.isfinite(media['duration'])
               and media['duration'] > 0)
    require(decoded or mime == 'video/quicktime' and absent, code)


def needs_reference_capability(model, files):
    return is_video({'model':model}) and (model.get('profile') in REFERENCE_PROFILES or bool(files))


def require_video_inputs(model, parameters, files):
    require(has_video_profile(model), 'DAILY_VIDEO_PROFILE_UNSUPPORTED')
    require(type(files) is list and len(files) <= 5, 'FILE_COUNT_REJECTED')
    if model['profile'] in ('seedance-25-el-video-v1', 'seedance-25-el-video-v2'):
        if model['profile'] == 'seedance-25-el-video-v2':
            expected_video_mime({'model': model, 'parameters': parameters})
        task = parameters.get('task')
        require(task in ('Auto', 'Text-to-Video', 'First Frame', 'First + Last Frame', 'Multimodal Reference'),
                'MODEL_PARAMETERS_INVALID')
        if model['profile'] == 'seedance-25-el-video-v2' and parameters.get('draft') == 'final':
            # The source draft ID and its task/question/answer identity are
            # verified by the queue/Native intent path. Its original inputs
            # remain with that draft; final rendering must not reupload them.
            require(not files, 'DAILY_VIDEO_DRAFT_FINAL_HAS_FILES')
            return
        require(task != 'Text-to-Video' or not files, 'DAILY_VIDEO_TEXT_MODE_HAS_FILES')
        require(task not in ('First Frame', 'First + Last Frame', 'Multimodal Reference') or files,
                'DAILY_VIDEO_REFERENCE_REQUIRED')
        require(task != 'First Frame' or len(files) == 1, 'DAILY_VIDEO_FIRST_FRAME_COUNT')
        require(task != 'First + Last Frame' or len(files) == 2, 'DAILY_VIDEO_FIRST_LAST_COUNT')
        return
    if model['profile'] == 'omni-12-video-v2':
        task = parameters.get('task')
        require(task in ('Auto', 'Use references', 'First and last frame (2 images)', 'Extend scene'),
                'MODEL_PARAMETERS_INVALID')
        require(task == 'Auto' or files, 'DAILY_VIDEO_REFERENCE_REQUIRED')
        require(task != 'First and last frame (2 images)' or len(files) in (1, 2),
                'DAILY_VIDEO_FIRST_LAST_COUNT')
        return
    tasks = ('Auto', 'Use references') if model['profile'] in REFERENCE_PROFILES else ('Auto',)
    require(parameters.get('task') in tasks, 'MODEL_PARAMETERS_INVALID')
    require(parameters.get('task') != 'Use references' or files, 'DAILY_VIDEO_REFERENCE_REQUIRED')


def require_generation_ready(c, model, *, now=None, live=False):
    """Feature/compatibility gate, not a per-question development grant."""
    require(has_video_profile(model), 'DAILY_VIDEO_PROFILE_UNSUPPORTED')
    require(c.execute("SELECT 1 FROM meta WHERE key='daily_video_results_schema' AND value='1'").fetchone(),
            'DAILY_VIDEO_MIGRATION_REQUIRED')
    if not live:
        return
    now = time.time() if now is None else now
    health = dict(c.execute("SELECT key,value FROM runtime_health WHERE key IN ('daily_gateway','daily_native')"))
    try:
        gateway = json.loads(health.get('daily_gateway', '{}'))
        native = json.loads(health.get('daily_native', '{}'))
        ready = (gateway.get('state') == 'RUNNING' and gateway.get('connected') is True
            and gateway.get('poe_send_enabled') is True and native.get('state') == 'CONNECTED'
            and gateway.get('video_capability') == native.get('video_capability') == CAPABILITY
            and gateway.get('run_id') and gateway['run_id'] == native.get('gateway_run_id')
            and all(type(value.get('heartbeat')) in (int, float) and 0 <= now-value['heartbeat'] < 8
                    for value in (gateway,native)))
    except (ValueError,TypeError,AttributeError):
        ready = False
    require(ready, 'DAILY_VIDEO_CAPABILITY_NOT_READY')


def mark_delivery_uncertain(c, outbox_id):
    if not c.execute("SELECT 1 FROM meta WHERE key='daily_video_results_schema' AND value='1'").fetchone():
        return
    row=c.execute("SELECT j.session_id FROM daily_video_results r JOIN daily_jobs j ON j.task_id=r.task_id "
                  "WHERE r.outbox_id=? AND r.state IN ('STAGED','LINK_STAGED')",(outbox_id,)).fetchone()
    if row:
        c.execute('UPDATE daily_video_results SET delivery_paused=1 WHERE outbox_id=?',(outbox_id,))
        c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?",(row['session_id'],))
    else:
        # An explicit link recovery may preserve an older UNKNOWN file row.
        c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id IN "
                  "(SELECT session_id FROM daily_outbox WHERE id=? AND purpose='video_link')",(outbox_id,))


def resume_confirmed_delivery(c, topic, outbox_id):
    """Only undo our delivery-only pause after an exact confirmed file receipt."""
    if topic['state']!='REVIEW' or not c.execute("SELECT 1 FROM meta WHERE key='daily_video_results_schema' AND value='1'").fetchone():
        return
    result=c.execute("SELECT r.task_id FROM daily_video_results r JOIN outbox o ON o.id=r.outbox_id "
                     "JOIN daily_outbox d ON d.id=o.id "
                     "WHERE r.outbox_id=? AND r.state IN ('STAGED','LINK_STAGED','CLEANING','CLEANED') AND r.delivery_paused=1 "
                     "AND ((r.file_key IS NOT NULL AND d.msg_type='file' AND d.purpose='answer') OR "
                     "(r.file_key IS NULL AND d.msg_type='text' AND d.purpose='video_link')) AND o.state='SENT'",(outbox_id,)).fetchone()
    if not result:
        return
    if c.execute("SELECT 1 FROM daily_jobs j JOIN tasks t ON t.id=j.task_id WHERE j.session_id=? "
                 "AND t.state IN ('RUNNING','NEEDS_REVIEW','CLOSED_UNCONFIRMED')",(topic['id'],)).fetchone():
        return
    if c.execute("SELECT 1 FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.session_id=? AND "
                 "(o.state='UNKNOWN' OR ((d.msg_type='file' OR d.purpose='video_link') AND o.state!='SENT'))",(topic['id'],)).fetchone():
        return
    if c.execute("SELECT 1 FROM daily_executor e JOIN daily_jobs j ON j.task_id=e.task_id "
                 "WHERE j.session_id=? AND e.clean=0",(topic['id'],)).fetchone():
        return
    c.execute('UPDATE daily_video_results SET delivery_paused=0 WHERE outbox_id=?',(outbox_id,))
    c.execute("UPDATE daily_sessions SET state='ACTIVE' WHERE id=?",(topic['id'],))
    DailyStore.emit_daily(c,'video-delivery-resumed:'+result['task_id'],topic,
                         '视频结果回传已确认，页面已安全清理，可以继续本话题。')


def resume_after_page_cleanup(store, c, task_id):
    if not c.execute("SELECT 1 FROM meta WHERE key='daily_video_results_schema' AND value='1'").fetchone():
        return
    row=c.execute('SELECT r.outbox_id,j.session_id,t.scope FROM daily_video_results r '
                  'JOIN daily_jobs j ON j.task_id=r.task_id JOIN tasks t ON t.id=r.task_id '
                  'WHERE r.task_id=? AND r.delivery_paused=1',(task_id,)).fetchone()
    if row:
        topic=store.topic(c,row['session_id'],row['scope'])
        resume_confirmed_delivery(c,topic,row['outbox_id'])



def migrate_video_results(root):
    """Explicit, idle-only additive migration. Never called by a live worker."""
    root = Path(root)
    store = DailyStore(root / '.local/state.sqlite3')
    with ProcessLock(root / '.local/gateway.lock'), ProcessLock(root / '.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='daily_video_results_schema'").fetchone()
            if marker:
                require(marker[0] == '1', 'DAILY_VIDEO_SCHEMA_UNSUPPORTED')
                return None
            require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
                    and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
                    and c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1,
                    'DAILY_VIDEO_MIGRATION_REQUIRES_IDLE')
            directory = root / '.local/backups'
            directory.mkdir(parents=True, exist_ok=True)
            backup = directory / ('before-video-results-' + uuid.uuid4().hex + '.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
            try:
                c.executescript('BEGIN IMMEDIATE;\n' + SCHEMA)
                c.commit()
            except BaseException:
                c.rollback()
                raise
            return backup


_PERMISSION_REJECTION = 'FEISHU_FILE_UPLOAD_FAILED_99991672'
_RETRY_DECISION = 'retry-permission-rejected-upload-once'


def _permission_retry_context(store, c, task_id):
    from .daily_seedance_drafts import configuration_matches
    require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
            and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
            and c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1
            and not c.execute("SELECT 1 FROM daily_video_results WHERE state IN ('RECEIVING','UPLOADING','CLEANING')").fetchone(),
            'DAILY_VIDEO_RETRY_REQUIRES_IDLE')
    require(not c.execute("SELECT 1 FROM review_audit WHERE object_type='video_upload' AND object_id=? AND decision=?",
                          (task_id, _RETRY_DECISION)).fetchone(), 'DAILY_VIDEO_RETRY_ALREADY_USED')
    row = c.execute('SELECT * FROM daily_video_results WHERE task_id=?', (task_id,)).fetchone()
    require(row is not None and row['state'] == 'REJECTED' and row['error_code'] == _PERMISSION_REJECTION
            and row['file_key'] is None and row['local_ref'] == row['transfer_id']
            and row['outbox_id'] == uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:answer:'+task_id+':0').hex
            and type(row['size']) is int and 0 < row['size'] <= NATIVE_MAX_EXACT_INTEGER
            and row['declared_size'] in (None, row['size']), 'DAILY_VIDEO_RETRY_REJECTION_REQUIRED')
    job = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.submission_id,j.question_id,j.answer_id '
                    'FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?', (task_id,)).fetchone()
    require(job is not None and job['state'] == 'SUCCEEDED' and job['phase'] == 'DONE'
            and matches(TOKEN, job['submission_id']) and matches(MESSAGE, job['question_id'])
            and matches(MESSAGE, job['answer_id']) and job['question_id'] != job['answer_id'],
            'DAILY_VIDEO_RETRY_GENERATION_UNVERIFIED')
    topic = store.topic(c, job['session_id'], job['scope'])
    item = c.execute('SELECT o.*,d.session_id,d.reply_to,d.thread_id,d.reply_in_thread,d.msg_type,d.purpose,'
                     'd.platform_message_id FROM outbox o JOIN daily_outbox d ON d.id=o.id WHERE o.id=?',
                     (row['outbox_id'],)).fetchone()
    try:
        snap = json.loads(job['snapshot'])
        require(type(snap) is dict and type(snap.get('model')) is dict and item is not None,
                'DAILY_VIDEO_RETRY_BINDING_UNVERIFIED')
        same_config = configuration_matches(c, dict(job), topic, snap)
        completed = json.loads(job['result']) == {'kind':'video_file','bytes':row['size']}
        empty_content = json.loads(item['content']) == {}
    except (ValueError,TypeError,KeyError):
        raise BridgeError('DAILY_VIDEO_RETRY_BINDING_UNVERIFIED') from None
    require(has_video_profile(snap['model'])
            and type(snap.get('files')) is list and len(snap['files']) <= 5
            and snap['model'].get('url') == 'https://poe.com/'+snap['model']['id'] and same_config and completed
            and topic['state'] == 'REVIEW' and topic['thread_id'] and topic['root_id'] and topic['poe_url']
            and Scope(topic['app_id'],topic['tenant_key'],topic['user_id'],topic['chat_id']).key() == job['scope']
            and all(snap.get(k) == topic[k] for k in ('app_id','tenant_key','user_id','thread_id','root_id'))
            and snap.get('session_id') == topic['id'] and snap.get('reply_chat_id') == topic['chat_id']
            and topic['last_question_id'] == job['question_id'] and topic['last_answer_id'] == job['answer_id']
            and item is not None and item['scope'] == job['scope'] and item['session_id'] == topic['id']
            and item['chat_id'] == topic['chat_id'] and item['thread_id'] == topic['thread_id']
            and item['reply_to'] == topic['root_id'] and item['reply_in_thread'] == 1
            and item['state'] == 'UNKNOWN' and item['error_code'] == _PERMISSION_REJECTION
            and item['msg_type'] == 'file' and item['purpose'] == 'answer'
            and item['platform_message_id'] is None and empty_content,
            'DAILY_VIDEO_RETRY_BINDING_UNVERIFIED')
    require(not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON t.id=j.task_id WHERE j.session_id=? "
                          "AND t.state IN ('NEEDS_REVIEW','CLOSED_UNCONFIRMED')", (topic['id'],)).fetchone()
            and not c.execute("SELECT 1 FROM outbox o JOIN daily_outbox d ON o.id=d.id WHERE d.session_id=? "
                              "AND o.state!='SENT' AND o.id!=?", (topic['id'], row['outbox_id'])).fetchone(),
            'DAILY_VIDEO_RETRY_TOPIC_UNRESOLVED')
    return dict(row)


def retry_permission_rejected_upload(store, task_id, *, apply=False):
    """Explicit single-task recovery after the operator grants upload scope.

    Default is a local check only. No network/browser calls occur here. Only a
    definitive permission rejection before any file key/send can be scheduled
    once more; all other unknowns are ineligible. History remains in review_audit.
    """
    require(matches(TOKEN, task_id) and type(apply) is bool, 'DAILY_VIDEO_RETRY_ARGUMENT_INVALID')
    directory = Path(store.path).resolve().parent
    results = DailyVideoResults(store)
    require(results.enabled, 'DAILY_VIDEO_MIGRATION_REQUIRED')
    with ProcessLock(directory/'gateway.lock'), ProcessLock(directory/'browser-executor.lock'):
        with closing(store.connect()) as c:
            row = _permission_retry_context(store, c, task_id)
            with results._open(row):
                pass
            response = {'ok': True, 'code': 'DAILY_VIDEO_RETRY_ELIGIBLE', 'task_id': task_id,
                        'outbox_id': row['outbox_id'], 'bytes': row['size'], 'permission': 'im:resource',
                        'applied': False, 'poe_submission': False}
            if not apply:
                return response
            backups = directory/'backups'
            backups.mkdir(exist_ok=True)
            backup = backups/('before-video-upload-retry-'+uuid.uuid4().hex+'.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
        with store.transaction() as c:
            current = _permission_retry_context(store, c, task_id)
            require(current == row, 'DAILY_VIDEO_RETRY_STATE_CHANGED')
            with results._open(current):
                pass
            # The audit and re-armed upload commit atomically. A repeat call,
            # restart or another failed upload can never grant another attempt.
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('video_upload', task_id, 'REJECTED:'+_PERMISSION_REJECTION, _RETRY_DECISION, time.time()))
            c.execute("UPDATE daily_video_results SET state='READY',error_code=NULL,delivery_paused=1 WHERE task_id=?", (task_id,))
            c.execute("UPDATE outbox SET state='WAITING_FILE',error_code=NULL WHERE id=?", (row['outbox_id'],))
        return {**response, 'code': 'DAILY_VIDEO_RETRY_SCHEDULED', 'applied': True, 'backup': str(backup)}


class DailyVideoResults:
    def __init__(self, store, *, clock=time.time):
        self.store, self.clock = store, clock
        self.execution = DailyExecution(store, clock=clock)
        self.directory = Path(store.path).resolve().parent / 'daily-video-results'
        with closing(store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='daily_video_results_schema'").fetchone()
        require(marker is None or marker[0] == '1', 'DAILY_VIDEO_SCHEMA_UNSUPPORTED')
        self.enabled = marker is not None

    def _path(self, token, *, create=False, missing_ok=False):
        require(matches(TOKEN, token), 'DAILY_VIDEO_STORAGE_INVALID')
        if create:
            self.directory.mkdir(exist_ok=True)
        try:
            info = self.directory.lstat()
        except FileNotFoundError:
            require(missing_ok and not create, 'DAILY_VIDEO_STORAGE_INVALID')
            return self.directory / (token + '.bin')
        require(stat.S_ISDIR(info.st_mode) and not _linked(info), 'DAILY_VIDEO_STORAGE_INVALID')
        return self.directory / (token + '.bin')

    def _open(self, row, *, write=False):
        path = self._path(row['local_ref'])
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink == 1,
                'DAILY_VIDEO_STORAGE_INVALID')
        flags = (os.O_WRONLY | os.O_APPEND) if write else os.O_RDONLY
        fd = os.open(path, flags | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
        try:
            opened = os.fstat(fd)
            require(stat.S_ISREG(opened.st_mode) and not _linked(opened) and opened.st_nlink == 1
                    and os.path.samestat(info, opened) and opened.st_size == row['size'],
                    'DAILY_VIDEO_SIZE_CHANGED')
            return os.fdopen(fd, 'ab' if write else 'rb')
        except BaseException:
            os.close(fd)
            raise

    def begin(self, task_id, lease, document_id, tab_id, permit, question_id, answer_id, declared_size):
        require(self.enabled, 'DAILY_VIDEO_MIGRATION_REQUIRED')
        require(matches(MESSAGE, answer_id) and answer_id != question_id, 'DAILY_ANSWER_INVALID')
        require(declared_size is None or type(declared_size) is int and 0 < declared_size <= NATIVE_MAX_EXACT_INTEGER,
                'DAILY_VIDEO_SIZE_INVALID')
        transfer = uuid.uuid4().hex
        with self.store.transaction() as c:
            job = self.execution.bound(c, task_id, lease, {'SUBMITTED'})
            snap = json.loads(job['snapshot'])
            require(has_video_profile(snap['model'])
                    and snap['model'].get('url') == 'https://poe.com/' + snap['model']['id']
                    and type(snap.get('files')) is list, 'DAILY_VIDEO_TASK_REQUIRED')
            require_video_inputs(snap['model'], snap['parameters'], snap['files'])
            # Reference metadata must still belong to this frozen input batch;
            # a completed video cannot legitimize foreign or invented inputs.
            if snap['files']:
                batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
                files = c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid",
                                  (job['batch_id'],)).fetchall()
                require(batch and batch['state'] == 'FROZEN' and batch['task_id'] == task_id
                        and batch['session_id'] == job['session_id'] and batch['scope'] == job['scope']
                        and all(file['state'] == 'READY' for file in files)
                        and snap['files'] == [{key:file[key] for key in ('id','name','size','mime','local_ref')} for file in files],
                        'DAILY_VIDEO_TASK_REQUIRED')
            require(job['document_id'] == document_id and job['tab_id'] == tab_id
                    and job['submission_id'] == permit and job['question_id'] == question_id,
                    'DAILY_DOCUMENT_CHANGED')
            topic = self.store.topic(c, job['session_id'], job['scope'])
            require(topic['thread_id'] and topic['root_id'] and topic['poe_url']
                    and answer_id not in (topic['last_question_id'], topic['last_answer_id']),
                    'DAILY_ANSWER_ID_REUSED')
            c.execute("INSERT INTO daily_video_results(task_id,transfer_id,state,declared_size,local_ref,created) "
                      "VALUES(?,?,'RECEIVING',?,?,?)", (task_id, transfer, declared_size, transfer, self.clock()))
            # Commit the original conversation + question/answer identity BEFORE
            # any result download. Recovery must never requeue this generation.
            c.execute("UPDATE daily_jobs SET phase='GENERATED',answer_id=? WHERE task_id=?", (answer_id, task_id))
        path = self._path(transfer, create=True)
        with path.open('xb') as output:
            output.flush()
            os.fsync(output.fileno())
        return transfer

    def _receiving(self, c, task_id, lease, document_id, tab_id, transfer_id):
        require(self.enabled, 'DAILY_VIDEO_MIGRATION_REQUIRED')
        # The generation identity is already durable. A large/slow result must
        # not expire from the task's original 30-minute execution lease. The
        # Native owner still checks its live connection, lock, exact lease token
        # and bound document on every request; a disconnect marks NEEDS_REVIEW.
        row = c.execute('SELECT * FROM daily_video_results WHERE task_id=?', (task_id,)).fetchone()
        if row and row['state'] == 'RECOVERY_RECEIVING':
            from .daily_video_recovery import scheduled
            binding, _ = scheduled(self.store, c, task_id, ('RECOVERY_RECEIVING',))
            job = binding['job']
            require(job['lease'] == lease, 'DAILY_EXECUTION_STATE_CHANGED')
        else:
            job = self.execution.bound(c, task_id, lease, {'GENERATED'}, live=False)
        require(job['document_id'] == document_id and job['tab_id'] == tab_id, 'DAILY_DOCUMENT_CHANGED')
        require(row is not None and row['state'] in ('RECEIVING','RECOVERY_RECEIVING') and row['transfer_id'] == transfer_id,
                'DAILY_VIDEO_TRANSFER_CHANGED')
        return job, dict(row)

    def append(self, task_id, lease, document_id, tab_id, transfer_id, offset, data, *, chunk_bytes=CHUNK_BYTES):
        require(type(chunk_bytes) is int and chunk_bytes in (CHUNK_BYTES, MAX_CHUNK_BYTES), 'DAILY_VIDEO_CHUNK_INVALID')
        require(type(offset) is int and 0 <= offset <= NATIVE_MAX_EXACT_INTEGER and isinstance(data, str)
                and 0 < len(data) <= 4 * ((chunk_bytes + 2) // 3), 'DAILY_VIDEO_CHUNK_INVALID')
        try:
            chunk = base64.b64decode(data, validate=True)
        except (ValueError, UnicodeError):
            raise BridgeError('DAILY_VIDEO_CHUNK_INVALID') from None
        require(0 < len(chunk) <= chunk_bytes, 'DAILY_VIDEO_CHUNK_INVALID')
        with self.store.transaction() as c:
            _, row = self._receiving(c, task_id, lease, document_id, tab_id, transfer_id)
            require(row['size'] == offset, 'DAILY_VIDEO_OFFSET_CHANGED')
            size = offset + len(chunk)
            require(size <= NATIVE_MAX_EXACT_INTEGER, 'DAILY_VIDEO_SIZE_INVALID')
            require(row['declared_size'] is None or size <= row['declared_size'],
                    'DAILY_VIDEO_DECLARED_SIZE_EXCEEDED')
            with self._open(row, write=True) as output:
                require(output.write(chunk) == len(chunk), 'DAILY_VIDEO_WRITE_INCOMPLETE')
                output.flush()
                os.fsync(output.fileno())
            # If the transaction fails after the write, the physical-size check
            # refuses another append. It does not repeat or truncate bytes.
            c.execute('UPDATE daily_video_results SET size=? WHERE task_id=?', (size, task_id))
            return size

    def finish(self, task_id, lease, document_id, tab_id, transfer_id, size):
        with self.store.transaction() as c:
            job, row = self._receiving(c, task_id, lease, document_id, tab_id, transfer_id)
            require(type(size) is int and 0 < size == row['size'] <= NATIVE_MAX_EXACT_INTEGER
                    and row['declared_size'] in (None, size), 'DAILY_VIDEO_INCOMPLETE')
            with self._open(row):
                pass
            topic = self.store.topic(c, job['session_id'], job['scope'])
            mid = self.store.emit_daily(c, 'answer:' + task_id + ':0', topic, {}, msg_type='file', purpose='answer')
            c.execute("UPDATE outbox SET state='WAITING_FILE' WHERE id=?", (mid,))
            c.execute("UPDATE daily_video_results SET state='READY',outbox_id=?,error_code=NULL WHERE task_id=?", (mid, task_id))
            if row['state'] == 'RECOVERY_RECEIVING':
                c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                          ('video_read',task_id,encoded({'state':row['state'],'bytes':size}),'read-complete',self.clock()))
            c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?",
                      (encoded({'kind':'video_file','bytes':size}), self.clock(), task_id))
            c.execute("UPDATE daily_jobs SET phase='DONE' WHERE task_id=?", (task_id,))
            c.execute("UPDATE daily_batches SET state='DONE' WHERE id=?", (job['batch_id'],))
            c.execute('UPDATE daily_sessions SET last_question_id=?,last_answer_id=? WHERE id=?',
                      (job['question_id'], job['answer_id'], topic['id']))
            from .daily_seedance_display import draft_id_notice
            notice = draft_id_notice(c, job, topic)
            self.store.emit_daily(c, 'video-ready:' + task_id, topic,
                                  (notice+'\n\n' if notice else '')+'视频已生成，正在准备文件回传。')
            return mid

    def finish_link(self, task_id, lease, document_id, tab_id, transfer_id, url, checked_at_ms):
        from .daily_video_links import validate_link
        from .daily_seedance_display import video_link_text
        validate_link(url, checked_at_ms, now=self.clock())
        with self.store.transaction() as c:
            job, row = self._receiving(c, task_id, lease, document_id, tab_id, transfer_id)
            require(row['state']=='RECEIVING' and row['size']==0 and row['file_key'] is None
                    and row['outbox_id'] is None, 'DAILY_VIDEO_LINK_STATE_CHANGED')
            with self._open(row): pass
            topic = self.store.topic(c, job['session_id'], job['scope'])
            mid = self.store.emit_daily(c, 'answer:'+task_id+':0', topic,
                                       video_link_text(c,job,topic,url), purpose='video_link')
            c.execute("UPDATE daily_video_results SET state='LINK_STAGED',outbox_id=?,error_code=NULL WHERE task_id=?",(mid,task_id))
            c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?",
                      (encoded({'kind':'video_download_link','url':url,'checked_at_ms':checked_at_ms}),self.clock(),task_id))
            c.execute("UPDATE daily_jobs SET phase='DONE' WHERE task_id=?",(task_id,))
            c.execute("UPDATE daily_batches SET state='DONE' WHERE id=?",(job['batch_id'],))
            c.execute('UPDATE daily_sessions SET last_question_id=?,last_answer_id=? WHERE id=?',
                      (job['question_id'],job['answer_id'],topic['id']))
            return mid

    def _uncertain(self, c, row, code):
        rejected = re.fullmatch(r'FEISHU_FILE_UPLOAD_FAILED_[1-9][0-9]{0,8}', code) is not None
        c.execute('UPDATE daily_video_results SET state=?,error_code=? WHERE task_id=?',
                  ('REJECTED' if rejected else 'UNKNOWN', code, row['task_id']))
        c.execute("UPDATE outbox SET state='UNKNOWN',error_code=? WHERE id=? AND state='WAITING_FILE'",
                  (code, row['outbox_id']))
        job = c.execute('SELECT t.scope,j.session_id FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?',
                        (row['task_id'],)).fetchone()
        c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (job['session_id'],))
        topic = self.store.topic(c, job['session_id'], job['scope'])
        message = ('视频已生成，但飞书上传接口拒收文件：超过飞书规定的30MB上限。原文件已保留，未发送给聊天；本话题已暂停，不会重新生成或自动重传。'
                   if code == 'FEISHU_FILE_UPLOAD_FAILED_234006' else
                   '视频已生成，但飞书已拒绝文件上传。原文件已保留，未发送给聊天；本话题已暂停，不会重新生成或自动重传。'
                   if rejected else '视频已生成，但文件回传未确认，已暂停本话题供核对；不会重新生成。')
        self.store.emit_daily(c, 'video-delivery-failed:' + row['task_id'], topic, message + '\n' + code,
                             purpose='execution_error')

    def recover(self):
        """Gateway startup owns both process locks; never restart an upload."""
        if not self.enabled:
            return
        from .daily_video_recovery import fail_read
        from .daily_video_links import fail_link
        with closing(self.store.connect()) as c:
            interrupted = c.execute("SELECT task_id FROM daily_video_results WHERE state='RECOVERY_RECEIVING'").fetchall()
            links = c.execute("SELECT object_id FROM review_audit WHERE object_type='video_link' AND decision='link-started'").fetchall()
        for row in interrupted:
            fail_read(self.store, row['task_id'], 'DAILY_NATIVE_INTERRUPTED')
        for row in links:
            fail_link(self.store,row['object_id'],'DAILY_NATIVE_INTERRUPTED')
        with self.store.transaction() as c:
            for row in c.execute("SELECT * FROM daily_video_results WHERE state='UPLOADING'").fetchall():
                self._uncertain(c, row, 'DAILY_VIDEO_UPLOAD_INTERRUPTED')
            c.execute("UPDATE daily_video_results SET state='INTERRUPTED',error_code='DAILY_VIDEO_DOWNLOAD_INTERRUPTED' "
                      "WHERE state='RECEIVING' AND task_id IN (SELECT id FROM tasks WHERE state='NEEDS_REVIEW')")

    def upload_once(self, transport):
        if not self.enabled:
            return
        with closing(self.store.connect()) as c:
            if not c.execute("SELECT 1 FROM daily_video_results WHERE state='READY' LIMIT 1").fetchone():
                return
        with self.store.transaction() as c:
            from .daily_status import stop_requested
            health=c.execute("SELECT value FROM runtime_health WHERE key='daily_gateway'").fetchone()
            if health and stop_requested(c,json.loads(health[0]).get('run_id')):
                return
            row = c.execute("SELECT * FROM daily_video_results WHERE state='READY' ORDER BY rowid LIMIT 1").fetchone()
            if row is None:
                return
            row = dict(row)
            task = c.execute('SELECT snapshot FROM tasks WHERE id=?', (row['task_id'],)).fetchone()
            snapshot = json.loads(task['snapshot'])
            c.execute("UPDATE daily_video_results SET state='UPLOADING' WHERE task_id=?", (row['task_id'],))
        try:
            # Official synchronous SDK streams this handle via MultipartEncoder.
            # Neither a database transaction nor the event/card mutex spans I/O.
            extension = '.mov' if expected_video_mime(snapshot) == 'video/quicktime' else '.mp4'
            with self._open(row) as source:
                key = transport.upload_video(source, 'Poe-' + row['task_id'][:12] + extension)
            require(valid_identifier(key), 'FEISHU_FILE_RECEIPT_UNVERIFIED')
        except Exception as error:
            code = error.code if isinstance(error, BridgeError) else 'DAILY_VIDEO_UPLOAD_UNCERTAIN'
            with self.store.transaction() as c:
                self._uncertain(c, row, code)
            return
        # A key and the unique reply become durable together. If this commit
        # fails, startup marks UPLOADING unknown, never reuploads/regenerates.
        with self.store.transaction() as c:
            require(c.execute("SELECT 1 FROM daily_video_results WHERE task_id=? AND state='UPLOADING'",
                              (row['task_id'],)).fetchone() is not None, 'DAILY_VIDEO_UPLOAD_STATE_CHANGED')
            c.execute("UPDATE daily_video_results SET state='STAGED',file_key=? WHERE task_id=?", (key, row['task_id']))
            c.execute("UPDATE outbox SET state='PENDING',content=? WHERE id=? AND state='WAITING_FILE'",
                      (encoded({'file_key':key}), row['outbox_id']))

    def cleanup(self):
        if not self.enabled:
            return
        with self.store.transaction() as c:
            # Unknown delivery retains its file for review; receiving/uploading
            # files are in use. Never scan directories or recursively remove.
            c.execute("UPDATE daily_video_results SET state='CLEANING' WHERE state IN ('STAGED','LINK_STAGED') AND "
                      "outbox_id IN (SELECT id FROM outbox WHERE state='SENT')")
            c.execute("UPDATE daily_video_results SET state='CLEANING' WHERE state='INTERRUPTED'")
            c.execute("UPDATE daily_video_results SET state='CLEANING',error_code='DAILY_VIDEO_DOWNLOAD_INTERRUPTED' "
                      "WHERE state='RECEIVING' AND task_id IN (SELECT id FROM tasks WHERE state IN ('NEEDS_REVIEW','CLOSED_UNCONFIRMED'))")
            rows = c.execute("SELECT * FROM daily_video_results WHERE state='CLEANING'").fetchall()
        for row in rows:
            try:
                path = self._path(row['local_ref'], missing_ok=True)
                try:
                    info = path.lstat()
                except FileNotFoundError:
                    info = None
                if info is not None:
                    require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink == 1,
                            'DAILY_VIDEO_STORAGE_INVALID')
                    path.unlink()
            except (OSError, BridgeError):
                continue
            with self.store.transaction() as c:
                c.execute("UPDATE daily_video_results SET state='CLEANED',local_ref=NULL WHERE task_id=? AND state='CLEANING'",
                          (row['task_id'],))
