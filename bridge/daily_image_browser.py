"""Typed, single-consumer browser reads of already generated original images.

Only result bytes cross Native Messaging. No cookies, credentials, arbitrary
URLs, generation commands, or whole-file buffers are accepted by this channel.
"""
import base64
import binascii
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import stat
import time
import uuid

from .attachment_stream import _linked
from .daily_execution import CHAT, CODE, DOCUMENT, MESSAGE, TOKEN, matches
from .daily_image_results import DailyImageResults, MIMES, validate_images, image_link_text
from .daily_model_support import is_image
from .daily_store import encoded, require
from .lock import ProcessLock

CAPABILITY = 'daily-image-browser-v3'
MAX_INTEGER = 9007199254740991
CLOSING = {'CLOSING_LINK':'READ_LINK','CLOSING_FILE':'READ','CLOSING_FAILED':'FAILED','CLOSING_RETRY':'RETRYING'}
TRANSIENT = {'DAILY_IMAGE_PUBLIC_LINK_NETWORK_WAIT','DAILY_IMAGE_NETWORK_WAIT','DAILY_IMAGE_DOWNLOAD_IDLE_TIMEOUT',
             'DAILY_IMAGE_DOWNLOAD_FAILED','DAILY_NATIVE_INTERRUPTED','DAILY_IMAGE_READ_INTERRUPTED',
             'DAILY_RESULT_NETWORK_UNAVAILABLE','DAILY_PAGE_LOADING'}
SCHEMA = '''CREATE TABLE daily_image_reads (
 outbox_id TEXT PRIMARY KEY REFERENCES daily_image_deliveries(outbox_id),
 transfer_id TEXT NOT NULL UNIQUE, state TEXT NOT NULL, reader TEXT,
 borrowed INTEGER NOT NULL DEFAULT 0, local_ref TEXT, size INTEGER NOT NULL DEFAULT 0,
 mime TEXT, declared_size INTEGER, error_code TEXT, created REAL NOT NULL, updated REAL NOT NULL);
INSERT INTO meta(key,value) VALUES('daily_image_browser_schema','1');'''


def migrate_browser_images(root):
    from .daily_store import DailyStore
    from .daily_headless_setup import idle
    root = Path(root)
    store = DailyStore(root/'.local/state.sqlite3')
    with ProcessLock(root/'.local/gateway.lock'), ProcessLock(root/'.local/browser-executor.lock'):
        with closing(store.connect()) as c:
            marker = c.execute("SELECT value FROM meta WHERE key='daily_image_browser_schema'").fetchone()
            require(marker is None or marker[0] == '1', 'DAILY_IMAGE_SCHEMA_UNSUPPORTED')
            if marker:
                return None
            require(DailyImageResults(store).enabled, 'DAILY_IMAGE_SCHEMA_REQUIRED')
            idle(c)
            directory = root/'.local/backups'
            directory.mkdir(exist_ok=True)
            backup = directory/('before-image-browser-'+uuid.uuid4().hex+'.sqlite3')
            with sqlite3.connect(backup) as copy:
                c.backup(copy)
                require(copy.execute('PRAGMA quick_check').fetchall() == [('ok',)], 'DAILY_BACKUP_FAILED')
            c.executescript('BEGIN IMMEDIATE;\n'+SCHEMA)
            c.commit()
            return backup


def reader_valid(reader, *, loading=False):
    return (type(reader) is dict and set(reader) == {'window_id','tab_id','document_id'}
            and all(type(reader[k]) is int and 0 < reader[k] < 2147483648 for k in ('window_id','tab_id'))
            and (matches(DOCUMENT, reader['document_id']) or loading and reader['document_id'] is None))


class BrowserImageReads:
    def __init__(self, results, *, clock=time.time):
        self.results, self.store, self.clock = results, results.store, clock
        self.enabled = results.browser_enabled

    def active(self, c):
        if not self.enabled:
            return None
        rows = c.execute("SELECT * FROM daily_image_reads WHERE state NOT IN ('CLOSED','WAIT_RETRY')").fetchall()
        require(len(rows) <= 1, 'DAILY_IMAGE_READER_CONFLICT')
        return dict(rows[0]) if rows else None

    def pending(self, c, task=None):
        if not self.enabled:
            return None
        return c.execute("SELECT i.outbox_id FROM daily_image_deliveries i JOIN outbox o ON o.id=i.outbox_id "
            "WHERE i.state IN ('WAIT_CHECK','WAIT_READ','WAIT_BROWSER') AND i.kind IN ('file','link','review_link','reader_review_link') AND i.delivery_paused=0 "
            "AND o.state='WAITING_FILE' AND i.next_check<=? AND (? IS NULL OR i.task_id=?) "
            "AND NOT EXISTS(SELECT 1 FROM daily_image_reads r WHERE r.outbox_id=i.outbox_id AND r.state!='WAIT_RETRY') "
            "ORDER BY i.created,i.position LIMIT 1", (self.clock(),task,task)).fetchone()

    def context(self, c, mid):
        delivery = c.execute("SELECT i.*,o.scope,o.chat_id,o.state outbox_state,d.session_id,d.thread_id,d.reply_to,"
            "d.reply_in_thread,d.msg_type,d.purpose,d.platform_message_id FROM daily_image_deliveries i "
            "JOIN outbox o ON o.id=i.outbox_id JOIN daily_outbox d ON d.id=i.outbox_id WHERE i.outbox_id=?", (mid,)).fetchone()
        require(delivery and delivery['kind'] in ('file','link','review_link','reader_review_link') and delivery['file_key'] is None
                and delivery['outbox_state'] in ('WAITING_FILE','FAILED') and delivery['platform_message_id'] is None,
                'DAILY_IMAGE_READ_NOT_UNSENT')
        job = c.execute('SELECT t.*,j.session_id,j.batch_id,j.phase,j.question_id,j.answer_id FROM tasks t '
                        'JOIN daily_jobs j ON j.task_id=t.id WHERE t.id=?', (delivery['task_id'],)).fetchone()
        require(job and job['state'] == 'SUCCEEDED' and job['phase'] == 'DONE'
                and matches(MESSAGE, job['question_id']) and matches(MESSAGE, job['answer_id'])
                and job['question_id'] != job['answer_id'], 'DAILY_IMAGE_GENERATION_UNVERIFIED')
        snap = json.loads(job['snapshot'])
        topic = self.store.topic(c, job['session_id'], job['scope'])
        require(is_image(snap) and matches(CHAT, topic['poe_url']) and topic['state'] in ('ACTIVE','REVIEW')
                and all(snap[k] == topic[k] for k in ('app_id','tenant_key','user_id','thread_id','root_id'))
                and snap['session_id'] == topic['id'] and snap['reply_chat_id'] == topic['chat_id']
                and snap['model'] == json.loads(topic['model']) and snap['parameters'] == json.loads(topic['parameters'])
                and delivery['scope'] == job['scope'] and delivery['chat_id'] == topic['chat_id']
                and delivery['session_id'] == topic['id'] and delivery['thread_id'] == topic['thread_id']
                and delivery['reply_to'] == topic['root_id'] and delivery['reply_in_thread'] == 1
                and delivery['purpose'] == ('image_file' if delivery['kind']=='file' else 'image_link')
                and delivery['msg_type'] == ('file' if delivery['kind']=='file' else 'text'), 'DAILY_IMAGE_BINDING_CHANGED')
        batch = c.execute('SELECT * FROM daily_batches WHERE id=?', (job['batch_id'],)).fetchone()
        require(batch and batch['state'] in ('DONE','CLEANED') and batch['task_id'] == job['id']
                and batch['session_id'] == topic['id'] and batch['scope'] == job['scope']
                and snap['batch_id'] == batch['id'] and snap['question'] == batch['question'], 'DAILY_IMAGE_BINDING_CHANGED')
        image = c.execute('SELECT * FROM daily_image_results WHERE task_id=? AND position=?',
                          (job['id'],delivery['position'])).fetchone()
        require(image is not None, 'DAILY_IMAGE_BINDING_CHANGED')
        validate_images([{k:image[k] for k in ('source_url','width','height')}])
        # Input spools are normally removed after completion. Their frozen
        # metadata remains in the task; reading a result never uploads them.
        files = [dict(file_id=f['local_ref'],name=f['name'],mime=f['mime'],actual_size=f['size'],
                      declared_size=f['size'],complete=True) for f in snap['files']]
        # The exact-result reader locates this Q/A even after later questions.
        request = dict(task_id=job['id'],session_id=topic['id'],model=snap['model'],parameters=snap['parameters'],
                       question=snap['question'],files=files,target_url=topic['poe_url'],
                       last_question_id=job['question_id'],last_answer_id=job['answer_id'])
        return dict(delivery), dict(image), request, dict(url=topic['poe_url'],question_id=job['question_id'],answer_id=job['answer_id'])

    def offer(self, c, row):
        delivery, image, job, binding = self.context(c, row['outbox_id'])
        if row['borrowed']:
            from .daily_answer_wait import read
            waiting=read(c,delivery['task_id'])
            require(waiting and waiting['reader']==json.loads(row['reader']) and waiting['binding']==binding,
                    'DAILY_IMAGE_READER_CHANGED')
            job=waiting['job']
        return {'transfer_id':row['transfer_id'],'job':job,'binding':binding,'position':delivery['position'],
                'delivery':'file' if delivery['kind']=='file' else 'link',
                'retry':delivery['attempts']>0,
                'image':{k:image[k] for k in ('source_url','width','height')},'state':row['state'],
                'reader':json.loads(row['reader']) if row['reader'] else None,'borrowed':bool(row['borrowed'])}

    def claim(self, c, *, task=None, reader=None):
        require(self.enabled and self.active(c) is None, 'DAILY_IMAGE_READER_CONFLICT')
        pending = self.pending(c, task)
        if not pending:
            return None
        if task is not None:
            require(reader_valid(reader), 'DAILY_IMAGE_READER_INVALID')
        else:
            require(reader is None, 'DAILY_IMAGE_READER_INVALID')
        now = self.clock()
        self.context(c, pending['outbox_id'])
        previous=c.execute('SELECT * FROM daily_image_reads WHERE outbox_id=?',(pending['outbox_id'],)).fetchone()
        if previous:
            require(previous['state']=='WAIT_RETRY','DAILY_IMAGE_READER_CONFLICT')
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      ('image-read',previous['transfer_id'],encoded(dict(previous)),'closed-read-only-retry',now))
        c.execute('INSERT OR REPLACE INTO daily_image_reads(outbox_id,transfer_id,state,reader,borrowed,created,updated) VALUES(?,?,?,?,?,?,?)',
                  (pending['outbox_id'],uuid.uuid4().hex,'BOUND' if reader else 'CLAIMED',encoded(reader) if reader else None,
                   int(reader is not None),now,now))
        c.execute("UPDATE daily_image_deliveries SET state='BROWSER_READING' WHERE outbox_id=?", (pending['outbox_id'],))
        return self.offer(c,self.active(c))

    def bound(self, c, transfer, reader=None):
        row = self.active(c)
        require(row and row['transfer_id'] == transfer, 'DAILY_IMAGE_TRANSFER_CHANGED')
        self.context(c,row['outbox_id'])
        if reader is not None:
            require(reader_valid(reader) and encoded(reader) == row['reader'], 'DAILY_IMAGE_READER_CHANGED')
        return row

    def bind_reader(self, transfer, event, reader):
        with self.store.transaction() as c:
            row = self.bound(c,transfer)
            require(not row['borrowed'] and reader_valid(reader,loading=event == 'created'), 'DAILY_IMAGE_READER_INVALID')
            if event == 'created':
                require(row['state'] == 'CLAIMED' and row['reader'] is None and reader['document_id'] is None,
                        'DAILY_IMAGE_READER_CHANGED')
            else:
                require(event == 'bound' and row['state'] in ('LOADING','FAILED','RETRYING'), 'DAILY_IMAGE_READER_CHANGED')
                prior = json.loads(row['reader'])
                require(prior['document_id'] is None and all(prior[k] == reader[k] for k in ('window_id','tab_id')),
                        'DAILY_IMAGE_READER_CHANGED')
            # After an interrupted/failed loading phase, binding this existing
            # page permits cleanup only. Never reopen its read or delivery.
            state=row['state'] if row['state'] in ('FAILED','RETRYING') else 'LOADING' if event=='created' else 'BOUND'
            c.execute('UPDATE daily_image_reads SET state=?,reader=?,updated=? WHERE outbox_id=?',
                      (state,encoded(reader),self.clock(),row['outbox_id']))

    def begin(self, transfer, reader, image, mime, declared_size):
        require(mime in MIMES and (declared_size is None or type(declared_size) is int and 0 < declared_size <= MAX_INTEGER),
                'DAILY_IMAGE_METADATA_INVALID')
        with self.store.transaction() as c:
            row = self.bound(c,transfer,reader)
            require(row['state'] == 'BOUND', 'DAILY_IMAGE_READ_ALREADY_STARTED')
            delivery, saved, _, _ = self.context(c,row['outbox_id'])
            require(delivery['kind']=='file','DAILY_IMAGE_LINK_CHECK_REQUIRED')
            require(image == {k:saved[k] for k in ('source_url','width','height')}, 'DAILY_IMAGE_SOURCE_CHANGED')
            token = uuid.uuid4().hex
            path = self.results._path(token,create=True)
            with path.open('xb'): pass
            c.execute("UPDATE daily_image_reads SET state='RECEIVING',local_ref=?,mime=?,declared_size=?,updated=? WHERE outbox_id=?",
                      (token,mime,declared_size,self.clock(),row['outbox_id']))

    def link(self, transfer, reader, proof):
        with self.store.transaction() as c:
            row=self.bound(c,transfer,reader)
            delivery,image,job,_=self.context(c,row['outbox_id'])
            require(row['state']=='BOUND' and delivery['kind'] in ('link','review_link','reader_review_link')
                    and type(proof) is dict and type(proof.get('available')) is bool,'DAILY_IMAGE_LINK_UNVERIFIED')
            if proof['available']:
                require(set(proof)=={'available','source_url','mime','checked_at_ms'} and proof['source_url']==image['source_url']
                        and proof['mime'] in MIMES and type(proof['checked_at_ms']) is int
                        and 0 <= self.clock()*1000-proof['checked_at_ms'] <= 30000,'DAILY_IMAGE_LINK_UNVERIFIED')
                content=image_link_text(delivery['position'], image['source_url'], job['model']['id'])
                c.execute('UPDATE daily_image_deliveries SET error_code=NULL WHERE outbox_id=?',(row['outbox_id'],))
                c.execute('UPDATE daily_image_reads SET mime=? WHERE outbox_id=?',(proof['mime'],row['outbox_id']))
            else:
                require(set(proof)=={'available','code'} and proof['code']=='DAILY_IMAGE_PUBLIC_LINK_UNAVAILABLE',
                        'DAILY_IMAGE_LINK_UNVERIFIED')
                existing=c.execute("SELECT 1 FROM daily_image_deliveries WHERE task_id=? AND position=? AND kind='file'",
                                   (delivery['task_id'],delivery['position'])).fetchone()
                if not existing:
                    c.execute("UPDATE daily_image_deliveries SET kind='file' WHERE outbox_id=?",(row['outbox_id'],))
                    c.execute("UPDATE daily_outbox SET purpose='image_file',msg_type='file' WHERE id=?",(row['outbox_id'],))
                    c.execute("UPDATE outbox SET content='{}' WHERE id=?",(row['outbox_id'],))
                    return {'read_file':True}
                content=f"第{delivery['position']+1}张图片链接不可用，已安排回传同一原文件，不会重新生成。"
                c.execute("UPDATE daily_image_deliveries SET error_code='DAILY_IMAGE_LINK_UNAVAILABLE_ORIGINAL_QUEUED' WHERE outbox_id=?",(row['outbox_id'],))
            c.execute("UPDATE outbox SET content=? WHERE id=? AND state='WAITING_FILE'",(encoded({'text':content}),row['outbox_id']))
            c.execute("UPDATE daily_image_reads SET state='READ_LINK',updated=? WHERE outbox_id=?",(self.clock(),row['outbox_id']))
            return {'read_file':False}

    def append(self, transfer, reader, offset, data, *, chunk_bytes=16384):
        from .attachment_stream import CHUNK_BYTES, MAX_CHUNK_BYTES
        require(type(chunk_bytes) is int and chunk_bytes in (CHUNK_BYTES, MAX_CHUNK_BYTES), 'DAILY_IMAGE_CHUNK_INVALID')
        require(type(offset) is int and 0 <= offset <= MAX_INTEGER and isinstance(data,str) and 0 < len(data) <= 4*((chunk_bytes+2)//3),
                'DAILY_IMAGE_CHUNK_INVALID')
        try:
            block = base64.b64decode(data, validate=True)
        except (ValueError,binascii.Error):
            require(False, 'DAILY_IMAGE_CHUNK_INVALID')
        require(0 < len(block) <= chunk_bytes and base64.b64encode(block).decode() == data, 'DAILY_IMAGE_CHUNK_INVALID')
        with self.store.transaction() as c:
            row = self.bound(c,transfer,reader)
            require(row['state'] == 'RECEIVING' and row['size'] == offset, 'DAILY_IMAGE_OFFSET_CHANGED')
            size = offset+len(block)
            require(size <= MAX_INTEGER and (row['declared_size'] is None or size <= row['declared_size']), 'DAILY_IMAGE_SIZE_MISMATCH')
            path = self.results._path(row['local_ref'])
            info = path.lstat()
            require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink == 1 and info.st_size == offset,
                    'DAILY_IMAGE_STORAGE_INVALID')
            fd = os.open(path,os.O_WRONLY | os.O_APPEND | getattr(os,'O_BINARY',0) | getattr(os,'O_NOFOLLOW',0))
            with os.fdopen(fd,'ab') as stream:
                opened = os.fstat(stream.fileno())
                require(os.path.samestat(info,opened) and opened.st_size == offset, 'DAILY_IMAGE_STORAGE_INVALID')
                stream.write(block); stream.flush()
            c.execute('UPDATE daily_image_reads SET size=?,updated=? WHERE outbox_id=?', (size,self.clock(),row['outbox_id']))
            return size

    def finish(self, transfer, reader, size):
        with self.store.transaction() as c:
            row = self.bound(c,transfer,reader)
            require(row['state'] == 'RECEIVING' and type(size) is int and 0 < size == row['size']
                    and row['declared_size'] in (None,size), 'DAILY_IMAGE_SIZE_MISMATCH')
            path=self.results._path(row['local_ref']);info=path.lstat()
            require(stat.S_ISREG(info.st_mode) and not _linked(info) and info.st_nlink==1 and info.st_size==size,
                    'DAILY_IMAGE_STORAGE_INVALID')
            fd=os.open(path,os.O_WRONLY | os.O_APPEND | getattr(os,'O_BINARY',0) | getattr(os,'O_NOFOLLOW',0))
            try:
                require(os.path.samestat(info,os.fstat(fd)) and os.fstat(fd).st_size==size,'DAILY_IMAGE_STORAGE_INVALID')
                os.fsync(fd)
            finally:os.close(fd)
            c.execute("UPDATE daily_image_reads SET state='READ',updated=? WHERE outbox_id=?", (self.clock(),row['outbox_id']))

    def fail(self, transfer, code):
        require(matches(CODE,code), 'DAILY_ERROR_CODE_INVALID')
        with self.store.transaction() as c:
            row = self.bound(c,transfer)
            if row['state'] == 'FAILED' or row['state'] in CLOSING:
                return
            c.execute("UPDATE daily_image_reads SET state='FAILED',error_code=?,updated=? WHERE outbox_id=?",
                      (code,self.clock(),row['outbox_id']))
            delivery, _, _, _ = self.context(c,row['outbox_id'])
        self.results._failed(delivery,code)

    def defer(self, transfer, code):
        require(code in TRANSIENT,'DAILY_IMAGE_RETRY_NOT_READ_ONLY')
        with self.store.transaction() as c:
            row=self.bound(c,transfer)
            if row['state'] in ('FAILED','RETRYING','READ','READ_LINK') or row['state'] in CLOSING:
                return
            c.execute("UPDATE daily_image_reads SET state='RETRYING',error_code=?,updated=? WHERE outbox_id=?",
                      (code,self.clock(),row['outbox_id']))

    def closing(self, transfer, reader):
        with self.store.transaction() as c:
            row=self.bound(c,transfer,reader)
            states={value:key for key,value in CLOSING.items()}
            require(not row['borrowed'] and row['state'] in states,'DAILY_IMAGE_CLOSE_NOT_READY')
            c.execute('UPDATE daily_image_reads SET state=?,updated=? WHERE outbox_id=?',
                      (states[row['state']],self.clock(),row['outbox_id']))

    def release(self, transfer, reader, *, closed):
        with self.store.transaction() as c:
            row = self.bound(c,transfer,reader)
            state=CLOSING.get(row['state'],row['state'])
            require(state in ('READ','READ_LINK','FAILED','RETRYING') and type(closed) is bool and closed != bool(row['borrowed']),
                    'DAILY_IMAGE_CLEANUP_UNVERIFIED')
            delivery, _, _, _ = self.context(c,row['outbox_id'])
            if state=='RETRYING':
                self.results._remove(row['local_ref'])
                delay=min(30,2**min(delivery['attempts']+1,5))
                c.execute("UPDATE daily_image_deliveries SET state='WAIT_BROWSER',error_code=?,attempts=attempts+1,next_check=? WHERE outbox_id=?",
                          (row['error_code'],self.clock()+delay,row['outbox_id']))
                c.execute("UPDATE daily_image_reads SET state='WAIT_RETRY',local_ref=NULL,size=0,updated=? WHERE outbox_id=?",(self.clock(),row['outbox_id']))
                return
            if state == 'READ_LINK':
                c.execute("UPDATE daily_image_deliveries SET state='STAGED' WHERE outbox_id=?",(row['outbox_id'],))
                c.execute("UPDATE outbox SET state='PENDING' WHERE id=? AND state='WAITING_FILE'",(row['outbox_id'],))
            elif state == 'READ':
                c.execute('UPDATE daily_image_results SET local_ref=?,size=?,mime=? WHERE task_id=? AND position=?',
                          (row['local_ref'],row['size'],row['mime'],delivery['task_id'],delivery['position']))
                c.execute("UPDATE daily_image_deliveries SET state='READY_UPLOAD',error_code=NULL WHERE outbox_id=?", (row['outbox_id'],))
            else:
                self.results._remove(row['local_ref'])
            c.execute("UPDATE daily_image_reads SET state='CLOSED',updated=? WHERE outbox_id=?", (self.clock(),row['outbox_id']))
