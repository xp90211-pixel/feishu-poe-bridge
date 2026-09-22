"""Owner-scoped, local-only attachment drafts; TXT is the default profile.

Downloads require either the exact /files new reply or an explicit binding
command replying to the file. Unquoted files remain UNBOUND metadata only.
File bytes and resource keys stay private; the question budget never changes.
"""
from contextlib import closing
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets
import stat
import time
import unicodedata
import uuid

from .domain import BridgeError
from .attachment_formats import TXT, PDF, PNG, profile_info, validate_file
from .feishu_files import (FileReference, FILE_LIMIT, BATCH_LIMIT, FILE_COUNT,
                           CHUNK_SIZE, check_name, validate_text_file)
from .poe_parameters import load_saved
from .poe_text import BOT, QUESTION_LIMIT, text_valid, load_text_policy
from .poe_test import fingerprint

TTL = 1800
ACTIVE = ('OPEN', 'BLOCKED', 'SEALED')
HELP = ('附件草稿仅在本机接收和检查，尚不向 Poe 上传。仅 UTF-8 TXT，单文件64 KiB，'
        '每批最多3个、合计128 KiB，30分钟后清理缓存。/files new 建批次；'
        '回复你发送的这条 /files new 消息来添加文件；若网页版丢失引用，文件只暂存信息，'
        '按回执回复该文件并发送 /files add 批次码，才开始下载；/files question 问题 保存问题；'
        '/files review 查看整批清单；/files confirm 确认码 确认本机草稿；'
        '/files 查看状态；/files clear 取消并清理。附件及其问题不消耗 Poe 问题次数。')


def digest(value):
    return hashlib.sha256(value).hexdigest()


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'))


def name_key(name):
    return unicodedata.normalize('NFKC', name).casefold()


class AttachmentDrafts:
    def __init__(self, store, policy, source, *, profile=TXT):
        self.store, self.policy, self.source = store, policy, source
        self.profile = profile
        self.mime, _, self.manifest_mode, _ = profile_info(profile)
        parent = Path(store.path).absolute().parent
        # Windows short (8.3) names may resolve to a different spelling without
        # being links. Reject actual reparse points, then canonicalize the parent.
        for component in (parent, *parent.parents):
            st = component.lstat()
            if stat.S_ISLNK(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400:
                raise BridgeError('FILE_CACHE_PATH_REJECTED')
        self.directory = parent.resolve() / 'attachment-cache'
        if self.directory.resolve() != self.directory:
            raise BridgeError('FILE_CACHE_PATH_REJECTED')
        self.directory.mkdir(exist_ok=True)
        self._check_directory()

    def _check_directory(self):
        st = self.directory.lstat()
        if (not stat.S_ISDIR(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400
                or self.directory.resolve() != self.directory):
            raise BridgeError('FILE_CACHE_PATH_REJECTED')

    def _path(self, file_id, suffix='bin'):
        self._check_directory()
        if not isinstance(file_id, str) or not re.fullmatch('[0-9a-f]{32}', file_id) or suffix not in ('bin', 'part'):
            raise BridgeError('FILE_CACHE_PATH_REJECTED')
        path = self.directory / (file_id + '.' + suffix)
        if path.resolve().parent != self.directory:
            raise BridgeError('FILE_CACHE_PATH_REJECTED')
        if path.exists() or path.is_symlink():
            st = path.lstat()
            if (not stat.S_ISREG(st.st_mode) or getattr(st, 'st_file_attributes', 0) & 0x400
                    or st.st_nlink != 1):
                raise BridgeError('FILE_CACHE_PATH_REJECTED')
        return path

    def active(self, c):
        return c.execute("SELECT * FROM attachment_drafts WHERE scope=? AND state IN ('OPEN','BLOCKED','SEALED')",
                         (self.policy['scope'],)).fetchone()

    def _context(self, c):
        principal = c.execute('SELECT app_id,tenant_key,user_id FROM principals WHERE scope=?', (self.policy['scope'],)).fetchone()
        if principal is None:
            raise BridgeError('FILE_DRAFT_CONTEXT_CHANGED')
        policy, owner = load_text_policy(self.directory.parent.parent, principal['app_id'])
        if fingerprint(policy) != fingerprint(self.policy) or any(principal[k] != owner[k] for k in ('app_id','tenant_key','user_id')):
            raise BridgeError('FILE_DRAFT_AUTHORIZATION_CHANGED')
        row = c.execute('SELECT session_id FROM poe_text_current WHERE scope=?', (self.policy['scope'],)).fetchone()
        version, saved = load_saved(c, self.policy['scope'])
        if row is None:
            raise BridgeError('FILE_DRAFT_CONTEXT_CHANGED')
        return row[0], version, saved

    def _usable(self, c, draft):
        if draft is None:
            raise BridgeError('FILE_DRAFT_REQUIRED')
        if time.time() >= min(draft['expires_at'], self.policy['expires_at']):
            raise BridgeError('FILE_DRAFT_EXPIRED')
        if draft['state'] != 'OPEN':
            raise BridgeError('FILE_DRAFT_NOT_OPEN')
        session, version, saved = self._context(c)
        if (draft['scope'] != self.policy['scope'] or draft['bot_id'] != BOT
                or draft['session_id'] != session or draft['parameter_version'] != version
                or json.loads(draft['parameters']) != saved):
            raise BridgeError('FILE_DRAFT_CONTEXT_CHANGED')

    @staticmethod
    def _invalidate(c, draft_id):
        c.execute('UPDATE attachment_drafts SET version=version+1,confirm_hash=NULL,confirm_expires=NULL,manifest=NULL WHERE id=?',
                  (draft_id,))

    def block(self, c, draft_id, code):
        c.execute("UPDATE attachment_drafts SET state='BLOCKED',error=?,version=version+1,confirm_hash=NULL,confirm_expires=NULL,manifest=NULL WHERE id=? AND state='OPEN'",
                  (code, draft_id))
        c.execute("UPDATE attachment_files SET state='FAILED',error=?,file_key=NULL WHERE draft_id=? AND state IN ('QUEUED','UNBOUND')",
                  (code, draft_id))

    def input_rejected(self, c, msg):
        draft = self.active(c)
        if draft is not None and msg.reply_to == draft['anchor_message_id']:
            self.block(c, draft['id'], 'FILE_BATCH_INPUT_REJECTED')

    def receive(self, c, msg):
        draft = self.active(c)
        if draft is None:
            raise BridgeError('FILE_DRAFT_REQUIRED')
        if msg.reply_to is None:
            return self._stage_unbound(c, msg, draft)
        if msg.reply_to != draft['anchor_message_id']:
            raise BridgeError('FILE_REPLY_TO_DRAFT_REQUIRED')
        try:
            self._usable(c, draft)
            ref = msg.file_reference
            if msg.kind != 'file' or not isinstance(ref, FileReference):
                raise BridgeError('FILE_TXT_ONLY')
            check_name(ref.name, profile=self.profile)
            rows = c.execute('SELECT name FROM attachment_files WHERE draft_id=?', (draft['id'],)).fetchall()
            if len(rows) >= (1 if self.profile != TXT else FILE_COUNT):
                raise BridgeError('FILE_BATCH_COUNT_EXCEEDED')
            if any(name_key(r['name']) == name_key(ref.name) for r in rows):
                raise BridgeError('FILE_DUPLICATE_NAME')
            file_id = uuid.uuid4().hex
            c.execute("INSERT INTO attachment_files(id,draft_id,app_id,source_message_id,file_key,name,expected_bytes,state,created) VALUES(?,?,?,?,?,?,?,'QUEUED',?)",
                      (file_id, draft['id'], msg.scope.app_id, msg.message_id, ref.file_key, ref.name, ref.expected_bytes, time.time()))
            self._invalidate(c, draft['id'])
            return {'ok': True, 'draft_id': draft['id'], 'file_id': file_id,
                    'text': f'附件已加入本机草稿 {draft["id"][:8]}：{ref.name}。等待下载和完整内容检查；尚未向 Poe 上传。'}
        except BridgeError as exc:
            self.block(c, draft['id'], exc.code)
            raise

    def _stage_unbound(self, c, msg, draft):
        # Feishu Web's file picker drops the editor's quote. Keep only bounded
        # metadata; the active draft is a candidate, never a download authority.
        self._usable(c, draft)
        ref = msg.file_reference
        if msg.kind != 'file' or not isinstance(ref, FileReference):
            raise BridgeError('FILE_TXT_ONLY')
        check_name(ref.name, profile=self.profile)
        rows = c.execute('SELECT name FROM attachment_files WHERE draft_id=?', (draft['id'],)).fetchall()
        if len(rows) >= (1 if self.profile != TXT else FILE_COUNT):
            raise BridgeError('FILE_BATCH_COUNT_EXCEEDED')
        if any(name_key(row['name']) == name_key(ref.name) for row in rows):
            raise BridgeError('FILE_DUPLICATE_NAME')
        file_id = uuid.uuid4().hex
        c.execute("INSERT INTO attachment_files(id,draft_id,app_id,source_message_id,file_key,name,expected_bytes,state,created) VALUES(?,?,?,?,?,?,?,'UNBOUND',?)",
                  (file_id, draft['id'], msg.scope.app_id, msg.message_id, ref.file_key, ref.name, ref.expected_bytes, time.time()))
        self._invalidate(c, draft['id'])
        return {'ok': True, 'draft_id': draft['id'], 'file_id': file_id, 'awaiting_binding': True,
                'download_queued': False,
                'text': f'文件尚未绑定、未下载：{ref.name}。请回复你刚发送的这条文件消息，并发送：/files add {draft["id"][:12]} 。绑定到草稿 {draft["id"][:8]} 后才会下载检查。尚未向 Poe 上传。'}

    def _manifest(self, c, draft):
        self._usable(c, draft)
        if not text_valid(draft['question'], QUESTION_LIMIT):
            raise BridgeError('FILE_DRAFT_QUESTION_REQUIRED')
        rows = c.execute('SELECT * FROM attachment_files WHERE draft_id=? ORDER BY created,id', (draft['id'],)).fetchall()
        if not 1 <= len(rows) <= (1 if self.profile != TXT else FILE_COUNT) or any(r['state'] != 'READY' for r in rows):
            raise BridgeError('FILE_BATCH_NOT_READY')
        files = []
        for row in rows:
            try:
                with self._path(row['id']).open('rb') as stream:
                    data = stream.read(FILE_LIMIT + 1)
                validate_file(row['name'], data, profile=self.profile)
                if row['mime'] != self.mime:
                    raise BridgeError('FILE_CACHE_CHANGED')
                if len(data) != row['size'] or digest(data) != row['sha256']:
                    raise BridgeError('FILE_CACHE_CHANGED')
            except OSError:
                raise BridgeError('FILE_CACHE_MISSING') from None
            files.append({k: row[k] for k in ('id', 'name', 'size', 'sha256', 'mime', 'source_message_id')})
        if sum(f['size'] for f in files) > BATCH_LIMIT:
            raise BridgeError('FILE_BATCH_SIZE_EXCEEDED')
        return {'mode': self.manifest_mode, 'draft_id': draft['id'], 'scope': draft['scope'],
                'session_id': draft['session_id'], 'bot_id': draft['bot_id'], 'version': draft['version'],
                'parameter_version': draft['parameter_version'], 'parameters': json.loads(draft['parameters']),
                'question': draft['question'], 'files': files, 'conversion': 'none', 'poe_upload_enabled': False}

    def command(self, c, msg):
        text = msg.text.strip()
        draft = self.active(c)
        help_text = HELP
        if self.profile != TXT:
            label = '仅登记的1至2页文字 PDF' if self.profile == PDF else '仅登记的单张 RGB8 PNG'
            help_text = (HELP.replace('仅 UTF-8 TXT', label)
                         .replace('每批最多3个', '每批1个').replace('合计128 KiB', '合计64 KiB'))
        if text == '/files help':
            return {'ok': True, 'text': help_text}
        if text == '/files new':
            if draft is not None:
                raise BridgeError('FILE_DRAFT_ACTIVE')
            now = time.time()
            if now >= self.policy['expires_at']:
                raise BridgeError('FILE_DRAFT_AUTHORIZATION_EXPIRED')
            if c.execute("SELECT 1 FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchone():
                raise BridgeError('FILE_DRAFT_PENDING_TEXT_TASK')
            if c.execute('SELECT COUNT(*) FROM attachment_drafts WHERE scope=? AND created>?',
                         (self.policy['scope'], now - 86400)).fetchone()[0] >= 20:
                raise BridgeError('FILE_DRAFT_DAILY_LIMIT')
            session, version, saved = self._context(c)
            draft_id = uuid.uuid4().hex
            c.execute("INSERT INTO attachment_drafts(id,scope,anchor_message_id,session_id,bot_id,parameter_version,parameters,question,state,version,created,expires_at) VALUES(?,?,?,?,?,?,?,'','OPEN',1,?,?)",
                      (draft_id, self.policy['scope'], msg.message_id, session, BOT, version, canonical(saved), now,
                       min(now + TTL, self.policy['expires_at'])))
            file_type = {TXT:'UTF-8 TXT',PDF:'登记的1至2页文字 PDF',PNG:'登记的单张 RGB8 PNG'}[self.profile]
            limits = '单个64 KiB、最多1个、合计64 KiB' if self.profile != TXT else '单个64 KiB、最多3个、合计128 KiB'
            return {'ok': True, 'draft_id': draft_id,
                    'text': f'已创建本机附件草稿 {draft_id[:8]}。请回复你刚发送的“/files new”消息来添加 {file_type} 文件。若网页版上传丢失引用，文件只暂存信息，按回执回复文件绑定后才下载。{limits}；30分钟有效。/files help 查看步骤。不会向 Poe 上传。'}
        if text == '/files':
            if draft is None:
                return {'ok': True, 'text': '没有活动附件草稿。' + help_text}
            files = [{k: r[k] for k in ('name', 'state', 'size', 'sha256', 'error')}
                     for r in c.execute('SELECT * FROM attachment_files WHERE draft_id=? ORDER BY created,id', (draft['id'],))]
            return {'ok': True, 'text': json.dumps({'draft': draft['id'][:8], 'state': draft['state'],
                'version': draft['version'], 'question': draft['question'], 'files': files, 'error': draft['error'],
                'expires_at': draft['expires_at'], 'poe_uploaded': False, 'poe_questions_charged': 0}, ensure_ascii=False)}
        if text == '/files clear':
            if draft is not None:
                self.store.check_attachment_clear(c, draft['id'])
                self._end(c, draft['id'], 'CANCELLED')
            return {'ok': True, 'text': '附件草稿已取消；本机文件缓存将在后台清理。没有向 Poe 上传或消耗问题次数。'}
        self._usable(c, draft)
        if text.startswith('/files add '):
            token = text[len('/files add '):]
            if not re.fullmatch('[0-9a-f]{12}', token) or not hmac.compare_digest(token, draft['id'][:12]):
                raise BridgeError('FILE_BIND_BATCH_MISMATCH')
            if msg.reply_to is None:
                raise BridgeError('FILE_BIND_REPLY_TO_FILE_REQUIRED')
            row = c.execute("SELECT id FROM attachment_files WHERE draft_id=? AND app_id=? AND source_message_id=? AND state='UNBOUND'",
                            (draft['id'], msg.scope.app_id, msg.reply_to)).fetchone()
            if row is None:
                raise BridgeError('FILE_BIND_SOURCE_NOT_PENDING')
            c.execute("UPDATE attachment_files SET state='QUEUED' WHERE id=? AND state='UNBOUND'", (row['id'],))
            self._invalidate(c, draft['id'])
            return {'ok': True, 'draft_id': draft['id'], 'file_id': row['id'], 'binding': 'explicit_file_reply',
                    'text': f'附件已明确绑定到本机草稿 {draft["id"][:8]}，等待下载和完整内容检查；尚未向 Poe 上传。'}
        if text.startswith('/files question '):
            question = text[len('/files question '):].strip()
            if not text_valid(question, QUESTION_LIMIT):
                raise BridgeError('FILE_DRAFT_QUESTION_INVALID')
            c.execute('UPDATE attachment_drafts SET question=? WHERE id=?', (question, draft['id']))
            self._invalidate(c, draft['id'])
            return {'ok': True, 'text': '问题已保存到附件草稿。文件全部检查通过后，用 /files review 查看整批清单。尚未发送到 Poe。'}
        if text == '/files review':
            manifest = self._manifest(c, draft)
            token = secrets.token_hex(6)
            c.execute('UPDATE attachment_drafts SET confirm_hash=?,confirm_expires=?,manifest=? WHERE id=?',
                      (digest(token.encode()), min(time.time()+300, draft['expires_at']), canonical(manifest), draft['id']))
            listing = '\n'.join(f'{f["name"]} — {f["size"]} bytes — SHA256 {f["sha256"][:12]}' for f in manifest['files'])
            return {'ok': True, 'text': f'本机草稿 {draft["id"][:8]} V{draft["version"]}\n{listing}\n问题：{draft["question"]}\n参数 V{draft["parameter_version"]}：{draft["parameters"]}\n原始文件，无转换。确认仅封存本机草稿，不上传 Poe、不扣次数。5分钟内发送：/files confirm {token}'}
        if text.startswith('/files confirm '):
            token = text[len('/files confirm '):]
            if (not re.fullmatch('[0-9a-f]{12}', token) or not draft['confirm_hash']
                    or not draft['confirm_expires'] or time.time() >= draft['confirm_expires']
                    or not hmac.compare_digest(digest(token.encode()), draft['confirm_hash'])):
                raise BridgeError('FILE_DRAFT_CONFIRMATION_STALE')
            manifest = self._manifest(c, draft)
            if canonical(manifest) != draft['manifest']:
                raise BridgeError('FILE_DRAFT_CONFIRMATION_STALE')
            c.execute("UPDATE attachment_drafts SET state='SEALED',confirmed_at=?,confirm_hash=NULL,confirm_expires=NULL WHERE id=?",
                      (time.time(), draft['id']))
            return {'ok': True, 'draft_id': draft['id'], 'manifest_sha256': digest(canonical(manifest).encode()),
                    'text': '本机附件草稿已确认，文件、问题及参数已封存。当前尚未接入 Poe 上传，没有发送问题或扣次数；/files 查看，/files clear 清理并恢复文字问答。'}
        raise BridgeError('FILE_DRAFT_COMMAND_INVALID')

    @staticmethod
    def _end(c, draft_id, state):
        c.execute('UPDATE attachment_drafts SET state=?,question=\'\',manifest=NULL,confirm_hash=NULL,confirm_expires=NULL WHERE id=?', (state, draft_id))
        c.execute('UPDATE attachment_files SET state=?,file_key=NULL WHERE draft_id=?', (state, draft_id))

    def recover(self):
        # Called only once during gateway startup under the existing process lock.
        with self.store.transaction() as c:
            rows = c.execute("SELECT id,draft_id FROM attachment_files WHERE state='DOWNLOADING'").fetchall()
            for row in rows:
                c.execute("UPDATE attachment_files SET state='FAILED',error='FILE_DOWNLOAD_INTERRUPTED',file_key=NULL WHERE id=?", (row['id'],))
                self.block(c, row['draft_id'], 'FILE_DOWNLOAD_INTERRUPTED')
                self._emit(c, row['draft_id'], 'file-interrupted:' + row['id'],
                           '附件下载因重启中断，原批次已暂停。请用 /files 查看或 /files clear 清理；不会自动重试或向 Poe 发送。')
        self.sweep()

    def _emit(self, c, draft_id, key, message):
        row = c.execute('SELECT d.scope,p.chat_id FROM attachment_drafts d JOIN principals p ON p.scope=d.scope WHERE d.id=?', (draft_id,)).fetchone()
        if row:
            self.store.emit(c, key, row['scope'], row['chat_id'], message)

    def sweep(self):
        with self.store.transaction() as c:
            for row in c.execute("SELECT id FROM attachment_drafts WHERE state IN ('OPEN','BLOCKED','SEALED') AND expires_at<=?", (time.time(),)).fetchall():
                self._end(c, row['id'], 'EXPIRED')
            keep = {r['id']: r['state'] for r in c.execute("SELECT id,state FROM attachment_files WHERE state IN ('READY','DOWNLOADING')")}
        self._check_directory()
        for path in self.directory.iterdir():
            match = re.fullmatch(r'([0-9a-f]{32})\.(bin|part)', path.name)
            if not match:
                continue
            file_id, suffix = match.groups()
            if (suffix == 'bin' and keep.get(file_id) == 'READY') or (suffix == 'part' and keep.get(file_id) == 'DOWNLOADING'):
                continue
            try:
                self._path(file_id, suffix).unlink(missing_ok=True)
            except OSError:
                # Windows may keep a cancelled stream open until its next read.
                # Retry cleanup on the next worker iteration; never claim erasure.
                pass

    def poll_once(self, cancelled=lambda: False):
        self.sweep()
        with self.store.transaction() as c:
            row = c.execute("SELECT f.* FROM attachment_files f JOIN attachment_drafts d ON d.id=f.draft_id WHERE f.state='QUEUED' AND d.scope=? ORDER BY f.created,f.id LIMIT 1", (self.policy['scope'],)).fetchone()
            if row is None:
                return False
            job = dict(row)
            c.execute("UPDATE attachment_files SET state='DOWNLOADING' WHERE id=?", (job['id'],))
        started = time.monotonic()

        def guard():
            if cancelled() or time.monotonic() - started > 20:
                raise BridgeError('FILE_DOWNLOAD_CANCELLED_OR_TIMED_OUT')
            with closing(self.store.connect()) as c:
                draft = c.execute('SELECT * FROM attachment_drafts WHERE id=?', (job['draft_id'],)).fetchone()
                self._usable(c, draft)
                row = c.execute('SELECT state FROM attachment_files WHERE id=?', (job['id'],)).fetchone()
                if not row or row[0] != 'DOWNLOADING':
                    raise BridgeError('FILE_DOWNLOAD_CANCELLED_OR_TIMED_OUT')

        try:
            guard()
            part = self._path(job['id'], 'part')
            with self.source.open(job['source_message_id'], job['file_key']) as (response, expected):
                if expected is not None and (type(expected) is not int or not 0 < expected <= FILE_LIMIT):
                    raise BridgeError('FILE_SIZE_REJECTED')
                if expected is not None and job['expected_bytes'] is not None and expected != job['expected_bytes']:
                    raise BridgeError('FILE_RESOURCE_LENGTH_MISMATCH')
                size, sha = 0, hashlib.sha256()
                with part.open('xb') as stream:
                    while True:
                        guard()
                        chunk = response.read(min(CHUNK_SIZE, FILE_LIMIT + 1 - size))
                        if not isinstance(chunk, bytes):
                            raise BridgeError('FILE_RESOURCE_RESPONSE_REJECTED')
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > FILE_LIMIT:
                            raise BridgeError('FILE_SIZE_REJECTED')
                        stream.write(chunk)
                        sha.update(chunk)
                    stream.flush()
                    os.fsync(stream.fileno())
                if any(value is not None and size != value for value in (expected, job['expected_bytes'])):
                    raise BridgeError('FILE_RESOURCE_LENGTH_MISMATCH')
            guard()
            with part.open('rb') as stream:
                mime = validate_file(job['name'], stream.read(FILE_LIMIT + 1), profile=self.profile)
            with self.store.transaction() as c:
                draft = c.execute('SELECT * FROM attachment_drafts WHERE id=?', (job['draft_id'],)).fetchone()
                self._usable(c, draft)
                state = c.execute('SELECT state FROM attachment_files WHERE id=?', (job['id'],)).fetchone()[0]
                if state != 'DOWNLOADING':
                    raise BridgeError('FILE_DOWNLOAD_CANCELLED_OR_TIMED_OUT')
                ready = c.execute("SELECT size,sha256 FROM attachment_files WHERE draft_id=? AND state='READY'", (job['draft_id'],)).fetchall()
                if sum(r['size'] for r in ready) + size > BATCH_LIMIT:
                    raise BridgeError('FILE_BATCH_SIZE_EXCEEDED')
                if any(r['sha256'] == sha.hexdigest() for r in ready):
                    raise BridgeError('FILE_DUPLICATE_CONTENT')
                part.replace(self._path(job['id']))
                c.execute("UPDATE attachment_files SET state='READY',size=?,sha256=?,mime=?,file_key=NULL,completed=? WHERE id=?",
                          (size, sha.hexdigest(), mime, time.time(), job['id']))
                self._invalidate(c, job['draft_id'])
                self._emit(c, job['draft_id'], 'file-checked:' + job['id'],
                    f'附件检查通过：{job["name"]}，{size} bytes，{mime}，SHA256 {sha.hexdigest()[:12]}。原始文件保留在本机，尚未向 Poe 上传。/files review 查看整批清单。')
        except Exception as exc:
            code = exc.code if isinstance(exc, BridgeError) else 'FILE_DOWNLOAD_FAILED'
            with self.store.transaction() as c:
                c.execute("UPDATE attachment_files SET state='FAILED',error=?,file_key=NULL WHERE id=? AND state='DOWNLOADING'", (code, job['id']))
                self.block(c, job['draft_id'], code)
                draft = c.execute('SELECT state FROM attachment_drafts WHERE id=?', (job['draft_id'],)).fetchone()
                if draft and draft[0] == 'BLOCKED':
                    self._emit(c, job['draft_id'], 'file-failed:' + job['id'],
                               '附件批次暂停：' + code + '。没有向 Poe 上传或发送问题；/files 查看，/files clear 清理后重新建批次。')
        self.sweep()
        return True
