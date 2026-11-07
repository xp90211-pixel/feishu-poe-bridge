"""Bound generated images: link first, optional original bytes, never generation.

Only the observed public asset from the original answer is accepted. Network
reads are anonymous, do not follow redirects, and never use a Poe API. Each
image and delivery has durable state; an uncertain external write is not retried.
"""
from contextlib import closing
import json
from http.client import IncompleteRead, RemoteDisconnected
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.parse import urlsplit, parse_qs
import uuid

from .attachment_stream import _linked
from .config import valid_identifier
from .daily_execution import DailyExecution, MESSAGE, TOKEN, matches
from .daily_model_support import IMAGE_PROFILES, is_image, require_ready
from .daily_store import DailyStore, encoded, require
from .domain import BridgeError
from .lock import ProcessLock

SOURCE = re.compile(r'https://pfst\.cf2\.poecdn\.net/base/image/[0-9a-f]{64}\?w=[1-9][0-9]*&h=[1-9][0-9]*&pmaid=[1-9][0-9]*')
MIMES = {'image/png': 'png', 'image/jpeg': 'jpg', 'image/webp': 'webp', 'image/gif': 'gif', 'image/avif': 'avif'}
ORIGINAL_COMMANDS = ('发送原图', '发原图', '回传原图', '下载原图', '原图', '请发送原图', '请发原图',
                     '我要原图', '请回传原图', '请提供原图', '把原图发给我', '把图片发给我', '发送图片文件', '/image original')


def original_reply_command(text):
    value = text.strip().rstrip('。.!！')
    return value in ORIGINAL_COMMANDS or bool(re.fullmatch(
        r'(?:请)?(?:直接)?(?:发送|回传|返回|提供|下载)(?:本次|全部|所有)?(?:原图(?:文件)?|图片(?:文件)?|原始图片)', value))


def original_reply_reference(text):
    """An explicit saved-result reference, never a user-supplied download URL."""
    match = re.fullmatch(r'(?:发送原图|请发送原图|/image original)\s+(.+)', text.strip(), re.DOTALL)
    if match is None:
        return None
    require(matches(SOURCE, match[1]), 'DAILY_IMAGE_REFERENCE_INVALID')
    return match[1]


def image_link_text(position, source, model_id):
    require(model_id in IMAGE_PROFILES, 'DAILY_IMAGE_PROFILE_UNSUPPORTED')
    return (f'[Poe / {model_id}] 第{position+1}张原图\n{source}\n'
            '请及时保存，链接有效期由Poe决定。\n如需本次全部原图文件，请在本话题发送“发送原图 ”，'
            '空格后粘贴上方完整原图链接；不会重新生成。')


SCHEMA = '''CREATE TABLE daily_image_results (
 task_id TEXT NOT NULL REFERENCES tasks(id), position INTEGER NOT NULL,
 source_url TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
 mime TEXT, local_ref TEXT, size INTEGER NOT NULL DEFAULT 0,
 PRIMARY KEY(task_id,position), UNIQUE(task_id,source_url));
CREATE TABLE daily_image_deliveries (
 outbox_id TEXT PRIMARY KEY REFERENCES outbox(id),
 task_id TEXT NOT NULL, position INTEGER NOT NULL, kind TEXT NOT NULL,
 state TEXT NOT NULL, file_key TEXT, error_code TEXT,
 next_check REAL NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
 created REAL NOT NULL, delivery_paused INTEGER NOT NULL DEFAULT 0,
 UNIQUE(task_id,position,kind),
 FOREIGN KEY(task_id,position) REFERENCES daily_image_results(task_id,position));
INSERT INTO meta(key,value) VALUES('daily_image_results_schema','1');'''
DELIVERY_SCHEMA = '''ALTER TABLE daily_batches ADD COLUMN image_delivery TEXT
 CHECK(image_delivery IN ('link','file') OR image_delivery IS NULL);
INSERT INTO meta(key,value) VALUES('daily_image_delivery_schema','1');'''
SCHEMA += '\n' + DELIVERY_SCHEMA


def enabled(c):
    return bool(c.execute("SELECT 1 FROM meta WHERE key='daily_image_results_schema' AND value='1'").fetchone())


def validate_images(images):
    require(type(images) is list and images, 'DAILY_IMAGE_RESULT_UNVERIFIED')
    sources = set()
    for value in images:
        require(type(value) is dict and set(value) == {'source_url', 'width', 'height'}
                and matches(SOURCE, value['source_url']) and value['source_url'] not in sources
                and all(type(value[k]) is int and 0 < value[k] <= 32768 for k in ('width', 'height')),
                'DAILY_IMAGE_RESULT_UNVERIFIED')
        params = parse_qs(urlsplit(value['source_url']).query)
        require(int(params['w'][0]) == value['width'] and int(params['h'][0]) == value['height'],
                'DAILY_IMAGE_RESULT_UNVERIFIED')
        sources.add(value['source_url'])


def wants_original(text):
    # A narrow delivery request, not an inferred model parameter. Exact reply
    # commands below are preferred and never reach the generation queue.
    return bool(re.search(r'(?:^|[。！？；，,\n])\s*(?:请|并请|并)?(?:直接|只|仅)?(?:发送|回传|返回|提供|给我|需要|要)'
                          r'(?:一份|这张|生成的|图片的|图片|图像)?(?:原图(?:文件)?|图片(?:文件)?|图像文件|原始图片|原文件)(?:[。！？；，,\n\s]|$)', text))


def batch_delivery(batch):
    selected = dict(batch).get('image_delivery')
    require(selected in (None, 'link', 'file'), 'DAILY_IMAGE_DELIVERY_INVALID')
    return selected or ('file' if wants_original(batch['question']) else 'link')


def _new_delivery(c, topic, task, position, kind, now):
    key = f'image:{task}:{position}:{kind}'
    mid = uuid.uuid5(uuid.NAMESPACE_URL, 'poe-bridge-daily:' + key).hex
    DailyStore.emit_daily(c, key, topic, {} if kind == 'file' else '',
                         msg_type='file' if kind == 'file' else 'text', purpose='image_file' if kind == 'file' else 'image_link')
    c.execute("UPDATE outbox SET state='WAITING_FILE' WHERE id=?", (mid,))
    c.execute("INSERT INTO daily_image_deliveries(outbox_id,task_id,position,kind,state,created) VALUES(?,?,?,?,?,?)",
              (mid, task, position, kind, 'WAIT_READ' if kind == 'file' else 'WAIT_CHECK', now))
    return mid


def stage(c, store, job, topic, answer_id, images, now):
    snap = json.loads(job['snapshot'])
    require_ready(c, snap['model'])
    require(is_image(snap) and snap['model']['profile'] == IMAGE_PROFILES[snap['model']['id']]
            and topic['state'] == 'ACTIVE' and topic['thread_id'] and topic['root_id'] and topic['poe_url']
            and all(snap[k] == topic[k] for k in ('app_id', 'tenant_key', 'user_id', 'thread_id', 'root_id'))
            and snap['session_id'] == topic['id'] and snap['reply_chat_id'] == topic['chat_id']
            and snap['model'] == json.loads(topic['model']) and snap['parameters'] == json.loads(topic['parameters']),
            'DAILY_IMAGE_BINDING_CHANGED')
    batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
    files = c.execute("SELECT * FROM daily_files WHERE batch_id=? AND state!='REMOVED' ORDER BY rowid", (job['batch_id'],)).fetchall()
    require(batch and batch['state'] == 'FROZEN' and batch['task_id'] == job['id']
            and batch['session_id'] == topic['id'] and batch['scope'] == job['scope']
            and all(file['state'] == 'READY' for file in files)
            and snap['files'] == [{key:file[key] for key in ('id','name','size','mime','local_ref')} for file in files],
            'DAILY_IMAGE_BINDING_CHANGED')
    require(matches(MESSAGE, answer_id) and answer_id != job['question_id']
            and answer_id not in (topic['last_question_id'], topic['last_answer_id']), 'DAILY_ANSWER_ID_REUSED')
    validate_images(images)
    require(not c.execute('SELECT 1 FROM daily_image_results WHERE task_id=?', (job['id'],)).fetchone(), 'DAILY_IMAGE_RESULT_EXISTS')
    mode = snap.get('image_delivery', 'link')
    require(mode in ('link', 'file') and mode == batch_delivery(batch), 'DAILY_IMAGE_DELIVERY_INVALID')
    mids = []
    for i, item in enumerate(images):
        c.execute('INSERT INTO daily_image_results(task_id,position,source_url,width,height) VALUES(?,?,?,?,?)',
                  (job['id'], i, item['source_url'], item['width'], item['height']))
        mids.append(_new_delivery(c, topic, job['id'], i, mode, now))
    return mids, encoded({'kind': 'images', 'count': len(images), 'delivery': mode})


def request_original(c, store, msg, topic, now=None, *, source_url=None):
    require(enabled(c) and topic and msg.thread_id and msg.parent_id, 'DAILY_IMAGE_REPLY_REQUIRED')
    if source_url is None:
        # Preserve exact native replies. A topic root alone is not a result.
        row = c.execute("SELECT i.task_id,d.platform_message_id FROM daily_image_deliveries i "
                        "JOIN daily_outbox d ON d.id=i.outbox_id JOIN outbox o ON o.id=d.id "
                        "WHERE d.platform_message_id=? AND d.session_id=? AND d.thread_id=? AND d.reply_to=? "
                        "AND o.scope=? AND o.chat_id=? AND o.state='SENT'",
                        (msg.parent_id, topic['id'], msg.thread_id, topic['root_id'], msg.scope.key(), msg.scope.chat_id)).fetchone()
        require(row is not None, 'DAILY_IMAGE_REPLY_REQUIRED')
    else:
        require(matches(SOURCE, source_url) and msg.root_id == topic['root_id'], 'DAILY_IMAGE_REFERENCE_INVALID')
        # Match both the saved asset and its delivered link receipt in the real
        # scope. Never fetch the argument, choose the latest image, or rewrite
        # the platform parent_id when this client replies only to the root.
        rows = c.execute("SELECT i.task_id,d.platform_message_id,o.content FROM daily_image_results r "
                         "JOIN daily_image_deliveries i ON i.task_id=r.task_id AND i.position=r.position "
                         "JOIN daily_outbox d ON d.id=i.outbox_id JOIN outbox o ON o.id=d.id "
                         "WHERE r.source_url=? AND d.session_id=? AND d.thread_id=? AND d.reply_to=? "
                         "AND o.scope=? AND o.chat_id=? AND o.state='SENT' AND d.purpose='image_link' "
                         "AND d.msg_type='text' AND d.platform_message_id IS NOT NULL",
                         (source_url, topic['id'], msg.thread_id, topic['root_id'], msg.scope.key(), msg.scope.chat_id)).fetchall()
        require(rows, 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        require(len(rows) == 1, 'DAILY_IMAGE_REFERENCE_AMBIGUOUS')
        row = rows[0]
        try:
            body = json.loads(row['content'])
            require(type(body) is dict and isinstance(body.get('text'), str)
                    and source_url in body['text'].split(), 'DAILY_IMAGE_REFERENCE_UNVERIFIED')
        except (TypeError, ValueError, RecursionError):
            raise BridgeError('DAILY_IMAGE_REFERENCE_UNVERIFIED') from None
        require(msg.parent_id in (topic['root_id'], row['platform_message_id']), 'DAILY_IMAGE_REFERENCE_MISMATCH')
    task = row['task_id']
    from .daily_image_review import recovered_read_failures
    covered = recovered_read_failures(c, task)
    blocked = c.execute("SELECT i.outbox_id FROM daily_image_deliveries i JOIN outbox o ON o.id=i.outbox_id WHERE i.task_id=? "
                        "AND (o.state='UNKNOWN' OR i.state IN ('FAILED','UNKNOWN','UPLOADING'))", (task,)).fetchall()
    require(not any(r['outbox_id'] not in covered for r in blocked), 'DAILY_IMAGE_DELIVERY_REVIEW_REQUIRED')
    if topic['state'] != 'ACTIVE':
        # A verified recovery receipt may request the same original bytes;
        # the historical topic stays REVIEW and cannot generate a new image.
        uncertain = c.execute("SELECT d.id FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.session_id=? "
                              "AND (o.state='UNKNOWN' OR d.purpose IN ('image_link','image_file','video_link') AND o.state='FAILED')",
                              (topic['id'],)).fetchall()
        require(topic['state'] == 'REVIEW' and covered and not any(r['id'] not in covered for r in uncertain)
                and not c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? "
                                  "AND t.state IN ('QUEUED','RUNNING','NEEDS_REVIEW','CLOSED_UNCONFIRMED')", (topic['id'],)).fetchone(),
                'DAILY_IMAGE_DELIVERY_REVIEW_REQUIRED')
    images = c.execute('SELECT position FROM daily_image_results WHERE task_id=? ORDER BY position', (task,)).fetchall()
    added = 0
    for image in images:
        if not c.execute("SELECT 1 FROM daily_image_deliveries WHERE task_id=? AND position=? AND kind='file'",
                         (task, image['position'])).fetchone():
            _new_delivery(c, topic, task, image['position'], 'file', time.time() if now is None else now)
            added += 1
    store.emit_daily(c, 'image-request:' + msg.message_id, topic,
                     '已安排回传本次生成的全部原图文件，不会重新生成。' if added else '原图文件已安排或已回传，不会重复上传或重新生成。')
    return {'ok': True, 'code': 'DAILY_IMAGE_ORIGINAL_REQUESTED', 'task_id': task, 'generation_requested': False,
            'reference_message_id': row['platform_message_id'], 'reference_kind': 'image_url' if source_url else 'reply'}


def mark_delivery_uncertain(c, outbox_id):
    if not enabled(c):
        return
    row = c.execute('SELECT j.session_id FROM daily_image_deliveries i JOIN daily_jobs j ON j.task_id=i.task_id WHERE i.outbox_id=?',
                    (outbox_id,)).fetchone()
    if row:
        c.execute('UPDATE daily_image_deliveries SET delivery_paused=1 WHERE outbox_id=?', (outbox_id,))
        c.execute("UPDATE daily_sessions SET state='REVIEW' WHERE id=?", (row['session_id'],))


def resume_confirmed_delivery(c, topic, outbox_id):
    if topic['state'] != 'REVIEW' or not enabled(c):
        return
    row = c.execute("SELECT i.task_id FROM daily_image_deliveries i JOIN outbox o ON o.id=i.outbox_id "
                    "WHERE i.outbox_id=? AND i.state IN ('STAGED','SENT') AND i.delivery_paused=1 AND o.state='SENT'", (outbox_id,)).fetchone()
    if not row or c.execute("SELECT 1 FROM tasks t JOIN daily_jobs j ON j.task_id=t.id WHERE j.session_id=? "
                            "AND t.state IN ('RUNNING','NEEDS_REVIEW','CLOSED_UNCONFIRMED')", (topic['id'],)).fetchone():
        return
    if c.execute("SELECT 1 FROM daily_outbox d JOIN outbox o ON o.id=d.id WHERE d.session_id=? AND "
                 "(o.state='UNKNOWN' OR (d.purpose IN ('image_link','image_file','video_link') OR d.msg_type='file') AND o.state!='SENT')",
                 (topic['id'],)).fetchone():
        return
    if c.execute('SELECT 1 FROM daily_executor e JOIN daily_jobs j ON j.task_id=e.task_id WHERE j.session_id=? AND e.clean=0',
                 (topic['id'],)).fetchone():
        return
    c.execute('UPDATE daily_image_deliveries SET delivery_paused=0 WHERE outbox_id=?', (outbox_id,))
    c.execute("UPDATE daily_sessions SET state='ACTIVE' WHERE id=?", (topic['id'],))
    DailyStore.emit_daily(c, 'image-delivery-resumed:' + row['task_id'], topic, '图片回传已确认，页面已安全清理，可以继续本话题。')


def resume_after_page_cleanup(store, c, task):
    if not enabled(c):
        return
    for row in c.execute('SELECT i.outbox_id,j.session_id,t.scope FROM daily_image_deliveries i JOIN daily_jobs j ON j.task_id=i.task_id '
                         'JOIN tasks t ON t.id=j.task_id WHERE i.task_id=? AND i.delivery_paused=1', (task,)).fetchall():
        resume_confirmed_delivery(c, store.topic(c, row['session_id'], row['scope']), row['outbox_id'])


def status_text(c, task):
    if not enabled(c):
        return None
    rows = c.execute('SELECT i.outbox_id,i.position,i.kind,i.error_code,i.state delivery_state,o.state FROM daily_image_deliveries i JOIN outbox o ON o.id=i.outbox_id '
                     'WHERE i.task_id=? ORDER BY i.position,i.created', (task,)).fetchall()
    if not rows:
        return None
    total = len({row['position'] for row in rows})
    links = sum(row['kind'] in ('link','review_link','reader_review_link') and row['state'] == 'SENT' and row['error_code'] is None for row in rows)
    files = sum(row['kind'] == 'file' and row['state'] == 'SENT' for row in rows)
    # Older readers wrote UNKNOWN before any upload/send. Their durable
    # delivery_state=FAILED distinguishes a known read failure; display it
    # accurately without rewriting those historical outbox records.
    from .daily_image_review import recovered_read_failures
    covered = recovered_read_failures(c, task)
    failed = sum(row['outbox_id'] not in covered and row['delivery_state'] == 'FAILED' and row['state'] in ('FAILED','UNKNOWN') for row in rows)
    pending = sum(row['state'] not in ('SENT','UNKNOWN','FAILED') for row in rows)
    unknown = sum(row['state'] == 'UNKNOWN' and row['delivery_state'] != 'FAILED' for row in rows)
    return (f'本次生成{total}张图片；链接已回传{links}条，原文件已回传{files}份。'
            + (f'仍有{pending}项正在处理。' if pending else '')
            + (f'{failed}项原资源读取失败，尚未向飞书发送；保留原结果，暂停交付。' if failed else '')
            + (f'{len(covered)}项历史读取失败已另行核对并补回，原记录与话题暂停状态保留。' if covered else '')
            + (f'{unknown}项上传或回执未知，保留原结果，不会重新生成或重复上传。' if unknown else ''))


def migrate_image_results(root):
    root = Path(root)
    store = DailyStore(root / '.local/state.sqlite3')
    with ProcessLock(root / '.local/gateway.lock'), ProcessLock(root / '.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='daily_image_results_schema'").fetchone()
            delivery = c.execute("SELECT value FROM meta WHERE key='daily_image_delivery_schema'").fetchone()
            if marker:
                require(marker[0] == '1', 'DAILY_IMAGE_SCHEMA_UNSUPPORTED')
                require(delivery is None or delivery[0] == '1', 'DAILY_IMAGE_SCHEMA_UNSUPPORTED')
                if delivery:
                    return None
            require(not c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING')").fetchone()
                    and not c.execute("SELECT 1 FROM outbox WHERE state IN ('PENDING','SENDING','WAITING_FILE')").fetchone()
                    and c.execute('SELECT clean FROM daily_executor WHERE id=1').fetchone()[0] == 1,
                    'DAILY_IMAGE_MIGRATION_REQUIRES_IDLE')
            directory = root / '.local/backups'
            directory.mkdir(parents=True, exist_ok=True)
            backup = directory / ('before-image-results-' + uuid.uuid4().hex + '.sqlite3')
            with closing(sqlite3.connect(backup)) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
            try:
                c.executescript('BEGIN IMMEDIATE;\n' + (DELIVERY_SCHEMA if marker else SCHEMA))
                c.commit()
            except BaseException:
                c.rollback()
                raise
            return backup


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def anonymous_open(url, method):
    require(matches(SOURCE, url) and method in ('HEAD', 'GET'), 'DAILY_IMAGE_SOURCE_INVALID')
    return build_opener(_NoRedirect()).open(Request(url, headers={'Accept': 'image/*', 'Accept-Encoding': 'identity'}, method=method), timeout=20)


class DailyImageResults:
    def __init__(self, store, *, clock=time.time, opener=anonymous_open, stopped=lambda: False):
        self.store, self.clock, self.opener, self.stopped = store, clock, opener, stopped
        self.execution = DailyExecution(store, clock=clock)
        self.directory = Path(store.path).resolve().parent / 'daily-image-results'
        with closing(store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='daily_image_results_schema'").fetchone()
            delivery = c.execute("SELECT value FROM meta WHERE key='daily_image_delivery_schema'").fetchone()
        require(marker is None or marker[0] == '1', 'DAILY_IMAGE_SCHEMA_UNSUPPORTED')
        require(delivery is None or delivery[0] == '1', 'DAILY_IMAGE_SCHEMA_UNSUPPORTED')
        self.enabled = marker is not None and delivery is not None
        with closing(store.connect()) as c:
            self.browser_enabled = bool(c.execute("SELECT 1 FROM meta WHERE key='daily_image_browser_schema' AND value='1'").fetchone())

    def complete(self, task, lease, document, tab, permit, question, answer, images):
        with self.store.transaction() as c:
            job = self.execution.bound(c, task, lease, {'SUBMITTED'})
            require(job['document_id'] == document and job['tab_id'] == tab and job['submission_id'] == permit
                    and job['question_id'] == question, 'DAILY_DOCUMENT_CHANGED')
            topic = self.store.topic(c, job['session_id'], job['scope'])
            mids, result = stage(c, self.store, job, topic, answer, images, self.clock())
            c.execute("UPDATE tasks SET state='SUCCEEDED',result=?,finished=? WHERE id=?", (result, self.clock(), task))
            c.execute("UPDATE daily_jobs SET phase='DONE',answer_id=? WHERE task_id=?", (answer, task))
            c.execute("UPDATE daily_batches SET state='DONE' WHERE id=?", (job['batch_id'],))
            c.execute('UPDATE daily_sessions SET last_question_id=?,last_answer_id=? WHERE id=?', (question, answer, topic['id']))
            return mids

    def _path(self, token, *, create=False):
        require(matches(TOKEN, token), 'DAILY_IMAGE_STORAGE_INVALID')
        if create:
            self.directory.mkdir(exist_ok=True)
        info = self.directory.lstat()
        require(stat.S_ISDIR(info.st_mode) and not _linked(info), 'DAILY_IMAGE_STORAGE_INVALID')
        return self.directory / (token + '.bin')

    def _open_file(self, row):
        path = self._path(row['local_ref'])
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink == 1, 'DAILY_IMAGE_STORAGE_INVALID')
        fd = os.open(path, os.O_RDONLY | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0))
        try:
            opened = os.fstat(fd)
            require(os.path.samestat(info, opened) and opened.st_size == row['size'], 'DAILY_IMAGE_SIZE_CHANGED')
            return os.fdopen(fd, 'rb')
        except BaseException:
            os.close(fd)
            raise

    def _remove(self, token):
        if token is None:
            return
        path = self._path(token)
        try:
            info = path.lstat()
        except FileNotFoundError:
            return
        require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink == 1, 'DAILY_IMAGE_STORAGE_INVALID')
        path.unlink()

    def _failed(self, row, code, *, unknown=False):
        with self.store.transaction() as c:
            c.execute('UPDATE daily_image_deliveries SET state=?,error_code=?,delivery_paused=1 WHERE outbox_id=?',
                      ('UNKNOWN' if unknown else 'FAILED', code, row['outbox_id']))
            # Only an attempted external write can be unknown. HEAD/GET
            # failures occur while WAITING_FILE and have never been sent.
            c.execute("UPDATE outbox SET state=?,error_code=? WHERE id=? AND state='WAITING_FILE'",
                      ('UNKNOWN' if unknown else 'FAILED', code, row['outbox_id']))
            job = c.execute('SELECT j.session_id,t.scope FROM daily_jobs j JOIN tasks t ON t.id=j.task_id WHERE j.task_id=?', (row['task_id'],)).fetchone()
            topic = self.store.topic(c, job['session_id'], job['scope'])
            mark_delivery_uncertain(c, row['outbox_id'])
            self.store.emit_daily(c, 'image-delivery-failed:' + row['outbox_id'], topic,
                f"第{row['position']+1}张图片已生成，{'上传结果未知' if unknown else '原资源读取失败，尚未向飞书发送'}：{code}。保留原结果供核对，不会重新生成或自动重复上传。",
                purpose='execution_error')

    def _defer(self, row, state, code):
        # Reads may resume indefinitely with bounded backoff; no generation or
        # external write is repeated and there is no hidden overall deadline.
        with self.store.transaction() as c:
            c.execute('UPDATE daily_image_deliveries SET state=?,error_code=?,attempts=attempts+1,next_check=? WHERE outbox_id=?',
                      (state, code, self.clock() + min(30, 2 ** min(row['attempts'] + 1, 5)), row['outbox_id']))

    @staticmethod
    def _headers(response, source):
        require(response.geturl() == source and response.status == 200, 'DAILY_IMAGE_SOURCE_UNAVAILABLE')
        require(response.headers.get('Content-Encoding', 'identity').lower() == 'identity', 'DAILY_IMAGE_CONTENT_ENCODING_UNSUPPORTED')
        mime = response.headers.get('Content-Type', '').split(';', 1)[0].strip().lower()
        require(mime in MIMES, 'DAILY_IMAGE_CONTENT_TYPE_UNSUPPORTED')
        length = response.headers.get('Content-Length')
        require(length is None or re.fullmatch(r'[1-9][0-9]{0,18}', length) is not None, 'DAILY_IMAGE_SIZE_INVALID')
        return mime, int(length) if length is not None else None

    def recover(self):
        if not self.enabled:
            return
        with closing(self.store.connect()) as c:
            rows = [dict(r) for r in c.execute("SELECT * FROM daily_image_deliveries WHERE state='UPLOADING'")]
        for row in rows:
            self._failed(row, 'DAILY_IMAGE_UPLOAD_INTERRUPTED', unknown=True)
        with self.store.transaction() as c:
            c.execute("UPDATE daily_image_deliveries SET state='WAIT_CHECK' WHERE state='CHECKING'")
            c.execute("UPDATE daily_image_deliveries SET state='WAIT_READ' WHERE state='READING'")

    def poll_once(self, transport):
        if not self.enabled or self.stopped():
            return
        query = ("SELECT i.*,r.source_url,r.width,r.height,r.mime,r.size,r.local_ref,"
                 "json_extract(t.snapshot,'$.model.id') AS model_id FROM daily_image_deliveries i "
                 "JOIN daily_image_results r ON r.task_id=i.task_id AND r.position=i.position "
                 "JOIN tasks t ON t.id=i.task_id "
                 "JOIN outbox o ON o.id=i.outbox_id WHERE i.state IN ('WAIT_CHECK','WAIT_READ','READY_UPLOAD') "
                 "AND o.state='WAITING_FILE' AND i.next_check<=? ORDER BY i.created,i.position LIMIT 1")
        with closing(self.store.connect()) as c:
            if c.execute(query, (self.clock(),)).fetchone() is None:
                return
        with self.store.transaction() as c:
            row = c.execute(query, (self.clock(),)).fetchone()
            if row is None:
                return
            row = dict(row)
            if row['state'] in ('WAIT_READ','WAIT_CHECK') and self.browser_enabled:
                # The browser owns original-file reads. Never move its login
                # state into this process or race it with another HEAD/GET.
                c.execute("UPDATE daily_image_deliveries SET state='WAIT_BROWSER' WHERE outbox_id=?", (row['outbox_id'],))
                return
            phase = {'WAIT_CHECK': 'CHECKING', 'WAIT_READ': 'READING', 'READY_UPLOAD': 'UPLOADING'}[row['state']]
            c.execute('UPDATE daily_image_deliveries SET state=? WHERE outbox_id=?', (phase, row['outbox_id']))
        # No database transaction or inbound/card lock is held across I/O.
        if phase == 'UPLOADING':
            try:
                with self._open_file(row) as source:
                    key = transport.upload_image(source, f"Poe-{row['task_id'][:12]}-{row['position']+1}.{MIMES[row['mime']]}")
                require(valid_identifier(key), 'FEISHU_FILE_RECEIPT_UNVERIFIED')
            except Exception as error:
                self._failed(row, error.code if isinstance(error, BridgeError) else 'DAILY_IMAGE_UPLOAD_UNCERTAIN', unknown=True)
                return
            with self.store.transaction() as c:
                require(c.execute("SELECT 1 FROM daily_image_deliveries WHERE outbox_id=? AND state='UPLOADING'", (row['outbox_id'],)).fetchone(),
                        'DAILY_IMAGE_UPLOAD_STATE_CHANGED')
                c.execute("UPDATE daily_image_deliveries SET state='STAGED',file_key=?,error_code=NULL WHERE outbox_id=?", (key, row['outbox_id']))
                c.execute("UPDATE outbox SET state='PENDING',content=?,error_code=NULL WHERE id=? AND state='WAITING_FILE'",
                          (encoded({'file_key': key}), row['outbox_id']))
            return
        try:
            self._read(row, head=phase == 'CHECKING')
        except HTTPError as error:
            error.close()
            if error.code in (408, 425, 429) or 500 <= error.code < 600 and error.code != 501:
                self._defer(row, row['state'], 'DAILY_IMAGE_NETWORK_WAIT')
            elif phase == 'CHECKING' and error.code in (404, 405, 410, 501):
                # Compatibility for the older anonymous transport. Browser
                # reads are dispatched above and never pass through this GET.
                with self.store.transaction() as c:
                    existing = c.execute("SELECT outbox_id FROM daily_image_deliveries WHERE task_id=? AND position=? AND kind='file'",
                                         (row['task_id'], row['position'])).fetchone()
                    if existing:
                        # A reply to an earlier image may already have requested
                        # ALL originals while this HEAD was in flight. Reuse it.
                        c.execute("UPDATE daily_image_deliveries SET state='STAGED',error_code='DAILY_IMAGE_LINK_UNAVAILABLE_ORIGINAL_QUEUED' WHERE outbox_id=?", (row['outbox_id'],))
                        content = encoded({'text': f"第{row['position']+1}张图片链接不可用，已安排回传同一原文件，不会重新生成。"})
                        c.execute("UPDATE outbox SET state='PENDING',content=? WHERE id=? AND state='WAITING_FILE'", (content, row['outbox_id']))
                    else:
                        c.execute("UPDATE daily_image_deliveries SET kind='file',state='WAIT_READ',error_code=NULL WHERE outbox_id=?", (row['outbox_id'],))
                        c.execute("UPDATE daily_outbox SET purpose='image_file',msg_type='file' WHERE id=?", (row['outbox_id'],))
                        c.execute("UPDATE outbox SET content='{}' WHERE id=?", (row['outbox_id'],))
            else:
                self._failed(row, 'DAILY_IMAGE_SOURCE_ACCESS_DENIED' if error.code in (401, 403) else 'DAILY_IMAGE_SOURCE_UNAVAILABLE')
        except (URLError, TimeoutError, ConnectionError, IncompleteRead, RemoteDisconnected):
            self._defer(row, row['state'], 'DAILY_IMAGE_NETWORK_WAIT')
        except Exception as error:
            self._failed(row, error.code if isinstance(error, BridgeError) else 'DAILY_IMAGE_READ_FAILED')

    def _read(self, row, *, head):
        source = row['source_url']
        require(matches(SOURCE, source), 'DAILY_IMAGE_SOURCE_INVALID')
        if not head:
            # A prior interrupted read is safe to discard only at its exact
            # owned random path. External uploads never reach this state again.
            self._remove(row['local_ref'])
            token = uuid.uuid4().hex
            path = self._path(token, create=True)
            with self.store.transaction() as c:
                c.execute('UPDATE daily_image_results SET local_ref=?,size=0 WHERE task_id=? AND position=?',
                          (token, row['task_id'], row['position']))
        with self.opener(source, 'HEAD' if head else 'GET') as response:
            mime, expected = self._headers(response, source)
            if head:
                with self.store.transaction() as c:
                    c.execute('UPDATE daily_image_results SET mime=? WHERE task_id=? AND position=?', (mime, row['task_id'], row['position']))
                    c.execute("UPDATE daily_image_deliveries SET state='STAGED',error_code=NULL WHERE outbox_id=?", (row['outbox_id'],))
                    content = image_link_text(row['position'], source, row['model_id'])
                    c.execute("UPDATE outbox SET state='PENDING',content=?,error_code=NULL WHERE id=? AND state='WAITING_FILE'",
                              (encoded({'text': content}), row['outbox_id']))
                return
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_BINARY', 0) | getattr(os, 'O_NOFOLLOW', 0), 0o600)
            size = 0
            with os.fdopen(fd, 'wb') as output:
                while not self.stopped():
                    try:
                        block = response.read(65536)
                    except OSError as error:
                        raise ConnectionError() from error
                    require(type(block) is bytes and len(block) <= 65536, 'DAILY_IMAGE_STREAM_INVALID')
                    if not block:
                        break
                    size += len(block)
                    require(expected is None or size <= expected, 'DAILY_IMAGE_SIZE_MISMATCH')
                    output.write(block)
                else:
                    self._defer(row, 'WAIT_READ', 'DAILY_IMAGE_SERVICE_STOPPED')
                    return
                if expected is not None and size < expected:
                    raise IncompleteRead(b'', expected-size)
                require(size > 0, 'DAILY_IMAGE_SIZE_MISMATCH')
                output.flush()
                os.fsync(output.fileno())
        with self.store.transaction() as c:
            c.execute('UPDATE daily_image_results SET mime=?,size=? WHERE task_id=? AND position=?', (mime, size, row['task_id'], row['position']))
            c.execute("UPDATE daily_image_deliveries SET state='READY_UPLOAD',error_code=NULL WHERE outbox_id=?", (row['outbox_id'],))

    def cleanup(self):
        if not self.enabled:
            return
        with self.store.transaction() as c:
            c.execute("UPDATE daily_image_deliveries SET state='SENT' WHERE state='STAGED' AND outbox_id IN (SELECT id FROM outbox WHERE state='SENT')")
            rows = [dict(row) for row in c.execute("SELECT r.* FROM daily_image_results r WHERE r.local_ref IS NOT NULL AND "
                "EXISTS(SELECT 1 FROM daily_image_deliveries i WHERE i.task_id=r.task_id AND i.position=r.position AND i.kind='file' AND i.state='SENT')")]
        for row in rows:
            self._remove(row['local_ref'])
            with self.store.transaction() as c:
                c.execute('UPDATE daily_image_results SET local_ref=NULL WHERE task_id=? AND position=? AND local_ref=?',
                          (row['task_id'], row['position'], row['local_ref']))
