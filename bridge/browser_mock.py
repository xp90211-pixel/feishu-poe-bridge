"""Opt-in Native Messaging task transport. This executor can only return MOCK text."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .config import load_access
from .domain import BridgeError
from .lock import ProcessLock
from .store import Store

HEX = re.compile(r'[0-9a-f]{32}\Z')
NONCE = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z')


def mock_result(job):
    return (f"[MOCK / 非 Poe 回答] {job['bot_label']}\n"
            "执行器：Chrome 扩展（Native Messaging）\n"
            f"会话 {job['session_tag']}；配置 V{job['config_version']}\n"
            f"已收到：{job['question'][:500]}")


class BrowserMockHost:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.store = None
        self.lock = None
        self.run_id = None
        self.session = None
        self.active = None
        self.last = None
        self.sequence = 0
        self.closed = False

    def _context(self, connection):
        row = connection.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()
        try:
            health = json.loads(row[0]) if row else {}
            recent = type(health.get('heartbeat')) in (int, float) and 0 <= time.time() - health['heartbeat'] < 15
            if (not recent or health.get('gateway') != 'running' or health.get('worker') != 'running'
                    or health.get('mode') != 'MOCK_ONLY' or health.get('executor') != 'browser_mock'):
                raise BridgeError('BROWSER_MOCK_GATEWAY_NOT_READY')
            run_id = health.get('run_id')
            if not isinstance(run_id, str) or not HEX.fullmatch(run_id):
                raise BridgeError('BROWSER_MOCK_GATEWAY_NOT_READY')
            if self.run_id is not None and run_id != self.run_id:
                raise BridgeError('BROWSER_MOCK_GATEWAY_CHANGED')
            allowed = load_access(self.root / '.local/access.json', health.get('app_id'))
            if len(allowed) != 1:
                raise BridgeError('BROWSER_MOCK_OWNER_ONLY')
            return run_id, allowed[0]
        except BridgeError:
            raise
        except (ValueError, TypeError, AttributeError):
            raise BridgeError('BROWSER_MOCK_GATEWAY_NOT_READY') from None

    def _check_context(self, connection):
        self._context(connection)

    def _open_store(self, path):
        return Store(path)

    def _hello(self):
        if self.session is not None:
            raise BridgeError('BROWSER_MOCK_ALREADY_CONNECTED')
        path = self.root / '.local/state.sqlite3'
        if not path.is_file():
            raise BridgeError('BROWSER_MOCK_GATEWAY_NOT_READY')
        connection = sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=2)
        try:
            self.run_id, _ = self._context(connection)
        finally:
            connection.close()
        self.lock = ProcessLock(self.root / '.local/browser-executor.lock')
        try:
            self.lock.__enter__()
        except BridgeError:
            raise BridgeError('BROWSER_MOCK_EXECUTOR_ALREADY_CONNECTED') from None
        self.store = self._open_store(path)
        with self.store.transaction() as connection:
            self._check_context(connection)
        self.session = uuid.uuid4().hex
        return {'session': self.session, 'run_id': self.run_id}

    def _claim(self):
        if self.active is not None:
            raise BridgeError('BROWSER_MOCK_TASK_IN_PROGRESS')
        task = self.store.claim(seconds=60, validator=self._check_context)
        if task is None:
            return {'job': None}
        self.active = {'id': task['id'], 'lease': task['lease']}
        snap = task['snapshot']
        with self.store.transaction() as connection:
            _, allowed = self._context(connection)
            principal = connection.execute('SELECT * FROM principals WHERE scope=?', (task['scope'],)).fetchone()
        try:
            if (snap.get('mode') != 'mock' or snap.get('bot', {}).get('adapter') != 'mock'
                    or snap['bot']['id'] not in ('mock-a', 'mock-b')
                    or any(snap.get(key) != allowed[key] for key in ('app_id', 'tenant_key', 'user_id'))
                    or principal is None or principal['chat_id'] != snap.get('reply_chat_id')
                    or any(principal[key] != allowed[key] for key in ('app_id', 'tenant_key', 'user_id'))
                    or not isinstance(snap.get('question'), str) or not 0 < len(snap['question']) <= 8000
                    or not isinstance(snap['bot'].get('label'), str) or not 0 < len(snap['bot']['label']) <= 120
                    or not isinstance(snap.get('session_id'), str) or not HEX.fullmatch(snap['session_id'])
                    or type(snap.get('config_version')) is not int or not 1 <= snap['config_version'] <= 2147483647
                    or snap.get('attachments') != []):
                raise BridgeError('BROWSER_MOCK_TASK_REJECTED')
        except (KeyError, TypeError, AttributeError):
            raise BridgeError('BROWSER_MOCK_TASK_REJECTED') from None
        job = {'mode': 'browser_mock', 'task_id': task['id'], 'lease': task['lease'],
               'deadline_ms': int(task['lease_until'] * 1000), 'question': snap['question'],
               'bot_id': snap['bot']['id'], 'bot_label': snap['bot']['label'],
               'session_tag': snap['session_id'][:8], 'config_version': snap['config_version']}
        self.active['expected_result'] = mock_result(job)
        return {'job': job}

    def _complete(self, obj):
        if (not self.active or obj['task_id'] != self.active['id'] or obj['lease'] != self.active['lease']
                or obj['result'] != self.active.get('expected_result')):
            raise BridgeError('BROWSER_MOCK_RESULT_REJECTED')
        self.store.finish(obj['task_id'], obj['lease'], obj['result'], validator=self._check_context)
        self.active = None
        return {'completed': True}

    def respond(self, obj):
        if self.closed:
            raise BridgeError('BROWSER_MOCK_CONNECTION_CLOSED')
        if not isinstance(obj, dict):
            raise BridgeError('INVALID_BROWSER_MOCK_MESSAGE')
        action = obj.get('action')
        fields = {'v', 'action', 'nonce', 'seq'}
        if action in ('claim', 'complete'):
            fields |= {'session', 'run_id'}
        if action == 'complete':
            fields |= {'task_id', 'lease', 'result'}
        if (set(obj) != fields or type(obj.get('v')) is not int or obj['v'] != 2
                or action not in ('hello', 'claim', 'complete')
                or type(obj.get('seq')) is not int or not 1 <= obj['seq'] <= 2147483647
                or not isinstance(obj.get('nonce'), str) or not NONCE.fullmatch(obj['nonce'])):
            raise BridgeError('INVALID_BROWSER_MOCK_MESSAGE')
        if action != 'hello' and (self.session is None or obj['session'] != self.session or obj['run_id'] != self.run_id):
            raise BridgeError('BROWSER_MOCK_SESSION_REJECTED')
        if action == 'complete' and (not all(isinstance(obj.get(key), str) and HEX.fullmatch(obj[key]) for key in ('task_id', 'lease'))
                                     or not isinstance(obj['result'], str) or len(obj['result']) > 2000):
            raise BridgeError('INVALID_BROWSER_MOCK_MESSAGE')
        digest = hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()
        if obj['seq'] < self.sequence or obj['seq'] > self.sequence + 1:
            raise BridgeError('BROWSER_MOCK_REQUEST_OUT_OF_ORDER')
        if obj['seq'] == self.sequence:
            if self.last is None or obj['nonce'] != self.last[0] or digest != self.last[1]:
                raise BridgeError('BROWSER_MOCK_NONCE_REUSED')
            with self.store.transaction() as connection:
                self._check_context(connection)
            return self.last[2]
        result = self._hello() if action == 'hello' else self._claim() if action == 'claim' else self._complete(obj)
        response = {'v': 2, 'ok': True, 'nonce': obj['nonce'], 'seq':obj['seq'],
                    'mode': 'browser_mock', 'poe_send_enabled': False, **result}
        self.sequence = obj['seq']
        self.last = (obj['nonce'], digest, response)
        return response

    def close(self):
        if self.closed:
            return
        self.closed = True
        try:
            if self.active and self.store:
                self.store.hold_for_review(self.active['id'], self.active['lease'])
        finally:
            if self.lock:
                self.lock.__exit__(None, None, None)
