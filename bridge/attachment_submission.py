"""Inactive Gateway service preview: one transaction for tasks and receipts.

Only synthetic tests inject this service into Gateway. It cannot approve a
batch, start a network connection, activate preview health or migrate a schema.
"""
import hashlib
import json
import re

from .attachment_repository import (hex_id, object_json, require,
                                    submission_hash, submission_savepoint)
from .domain import BridgeError, Incoming

FORMAT = 'attachment_submission_preview_v1'
COMMAND = re.compile(r'/files send ([0-9a-f]{32})\Z')
PUBLIC_CODES = frozenset({
    'ATTACHMENT_FIRST_TURN_REQUIRED','ATTACHMENT_SYNTHETIC_CASE_MISMATCH',
    'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED','ATTACHMENT_ACCEPTANCE_CASE_CHANGED',
    'ATTACHMENT_ACCEPTANCE_CASE_EXPIRED','ATTACHMENT_ACCEPTANCE_POLICY_CHANGED',
    'ATTACHMENT_UPLOAD_GRANT_INVALID', 'ATTACHMENT_UPLOAD_GRANT_CONSUMED',
    'ATTACHMENT_SEALED_BATCH_REQUIRED', 'ATTACHMENT_SEALED_BATCH_CHANGED',
    'ATTACHMENT_BATCH_EXPIRED', 'ATTACHMENT_DRAFT_CONTEXT_CHANGED',
    'ATTACHMENT_FILE_SET_CHANGED', 'ATTACHMENT_CACHE_CHANGED', 'ATTACHMENT_CACHE_UNAVAILABLE',
    'ATTACHMENT_REVIEW_CHANGED', 'ATTACHMENT_PENDING_WORK', 'ATTACHMENT_TEXT_BUDGET_EXHAUSTED',
    'ATTACHMENT_TOPIC_LIMIT', 'ATTACHMENT_SUBMISSION_REJECTED'})


def receipt_text(result):
    if result['ok']:
        return '[附件传输预览 / 未提交 Poe] 已创建任务：' + result['task_id']
    return '[附件传输预览 / 未提交 Poe] 未执行：' + result['code']


class AttachmentSubmissionService:
    def __init__(self, repository):
        self.repository, self.store = repository, repository.store

    @staticmethod
    def _outbox_id(msg):
        return hashlib.sha256((msg.scope.app_id + ':' + msg.message_id).encode()).hexdigest()[:40]

    def _check_outbox(self, c, msg, text):
        row = c.execute('SELECT * FROM outbox WHERE id=?', (self._outbox_id(msg),)).fetchone()
        require(row is not None and row['scope'] == msg.scope.key() and row['chat_id'] == msg.scope.chat_id
                and row['content'] == text, 'ATTACHMENT_RECEIPT_INVALID')

    def _duplicate(self, c, row, msg, request_hash, scope):
        stored = object_json(row['receipt'], 'ATTACHMENT_RECEIPT_INVALID')
        require(row['scope'] == scope and stored.get('receipt_format') == FORMAT
                and stored.get('request_sha256') == request_hash, 'ATTACHMENT_SOURCE_MESSAGE_REUSED')
        base = {'ok', 'preview', 'text', 'receipt_format', 'request_sha256'}
        require(type(stored.get('ok')) is bool and stored.get('preview') is True,
                'ATTACHMENT_RECEIPT_INVALID')
        if stored['ok']:
            require(set(stored) == base | {'task_id'} and hex_id(stored['task_id']), 'ATTACHMENT_RECEIPT_INVALID')
            task = c.execute('SELECT t.scope,j.request_sha256 FROM tasks t JOIN attachment_upload_jobs j ON j.task_id=t.id WHERE t.id=?',
                             (stored['task_id'],)).fetchone()
            require(task is not None and task['scope'] == scope and task['request_sha256'] == request_hash,
                    'ATTACHMENT_RECEIPT_INVALID')
        else:
            require(set(stored) == base | {'code'} and type(stored['code']) is str and stored['code'] in PUBLIC_CODES,
                    'ATTACHMENT_RECEIPT_INVALID')
        require(stored['text'] == receipt_text(stored), 'ATTACHMENT_RECEIPT_INVALID')
        self._check_outbox(c, msg, stored['text'])
        return {k: v for k, v in stored.items() if k not in ('receipt_format', 'request_sha256')} | {'duplicate': True}

    def handle(self, msg):
        with self.store.transaction() as c:
            return self.handle_in_transaction(c, msg)

    def handle_in_transaction(self, c, msg):
        self.store.require_transaction(c)
        require(type(msg) is Incoming and type(msg.text) is str, 'ATTACHMENT_SUBMISSION_INVALID')
        match = COMMAND.fullmatch(msg.text)
        require(match is not None, 'ATTACHMENT_SUBMISSION_INVALID')
        grant_id = match.group(1)
        request_hash = submission_hash(msg, grant_id)
        self.repository.require_transaction(c)
        _, policy, owner, _ = self.repository._context(c)
        require(msg.scope.key() == policy['scope'], 'ATTACHMENT_OWNER_CHANGED')
        old = c.execute('SELECT scope,receipt FROM inbound WHERE app_id=? AND message_id=?',
                        (msg.scope.app_id, msg.message_id)).fetchone()
        if old:
            return self._duplicate(c, old, msg, request_hash, policy['scope'])
        require(c.execute('SELECT 1 FROM outbox WHERE id=?', (self._outbox_id(msg),)).fetchone() is None,
                'ATTACHMENT_SOURCE_MESSAGE_REUSED')
        try:
            # Roll back before converting a business rejection to a receipt.
            # Unexpected/SQLite failures still roll back the whole event.
            with submission_savepoint(c):
                result = self.repository.enqueue_in_transaction(c, msg, grant_id)
                require(result.get('ok') is True and hex_id(result.get('task_id')) and not result.get('duplicate'),
                        'ATTACHMENT_SUBMISSION_REJECTED')
                result = {'ok': True, 'task_id': result['task_id'], 'preview': True}
        except BridgeError as exc:
            result = {'ok': False, 'code': exc.code if exc.code in PUBLIC_CODES else 'ATTACHMENT_SUBMISSION_REJECTED',
                      'preview': True}
        result['text'] = receipt_text(result)
        stored = {**result, 'receipt_format': FORMAT, 'request_sha256': request_hash}
        # The repository's success receipt is provisional until the same
        # transaction commits this final receipt and its stable outbox UUID.
        if result['ok']:
            changed = c.execute('UPDATE inbound SET receipt=? WHERE app_id=? AND message_id=? AND scope=?',
                      (json.dumps(stored, ensure_ascii=False), msg.scope.app_id, msg.message_id, policy['scope']))
            require(changed.rowcount == 1, 'ATTACHMENT_RECEIPT_INVALID')
        else:
            c.execute('INSERT INTO inbound(app_id,message_id,scope,receipt) VALUES(?,?,?,?)',
                      (msg.scope.app_id, msg.message_id, policy['scope'], json.dumps(stored, ensure_ascii=False)))
        self.store.emit(c, msg.scope.app_id + ':' + msg.message_id, policy['scope'], owner['chat_id'], result['text'])
        self._check_outbox(c, msg, result['text'])
        return {**result, 'duplicate': False}
