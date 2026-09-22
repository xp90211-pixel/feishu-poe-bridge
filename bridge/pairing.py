"""Interactive, one-time Feishu enrollment. Secrets stay in local process memory.

The parent enforces the deadline even if the pinned SDK's synchronous connection
discovery stalls. The SDK child accepts only one challenge event and never runs
the gateway or sends a chat reply. No connection opens when this module imports.
"""
from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import os
from pathlib import Path
import queue
import secrets
import subprocess
import sys
import threading
import time
import warnings

from .config import valid_identifier
from .domain import BridgeError
from .feishu import normalize, require_sdk
from .lock import ProcessLock

TTL = 600


def validate_candidate(value, app_id):
    if (not isinstance(value, dict) or set(value) != {'app_id', 'tenant_key', 'user_id'}
            or value['app_id'] != app_id or not all(valid_identifier(v) for v in value.values())):
        raise BridgeError('PAIRING_IDENTITY_INVALID')
    return dict(value)


class Challenge:
    def __init__(self, app_id, token=None, *, ttl=TTL, clock=time.monotonic):
        self.token = secrets.token_hex(16) if token is None else token
        if (not valid_identifier(app_id) or len(self.token) != 32
                or any(c not in '0123456789abcdef' for c in self.token)
                or not 0 < ttl <= TTL):
            raise BridgeError('PAIRING_ARGUMENT_INVALID')
        self.app_id, self.clock, self.expires = app_id, clock, clock() + ttl
        self.used = False
        self._lock = threading.Lock()

    @property
    def command(self):
        return '/pair ' + self.token

    def consume(self, payload):
        with self._lock:
            return self._consume(payload)

    def _consume(self, payload):
        if self.used or self.clock() >= self.expires or not isinstance(payload, dict):
            return None
        if payload.get('schema') != '2.0':
            return None
        incoming = normalize(payload, self.app_id)
        if (incoming is None or incoming.kind != 'text'
                or not secrets.compare_digest(incoming.text.encode('utf-8'), self.command.encode('ascii'))):
            return None
        self.used = True
        return {'app_id': incoming.scope.app_id, 'tenant_key': incoming.scope.tenant_key,
                'user_id': incoming.scope.user_id}


def save_access(root, candidate, app_id, decision):
    entry = validate_candidate(candidate, app_id)
    if decision != 'BIND':
        raise BridgeError('PAIRING_NOT_APPROVED')
    path = Path(root) / '.local/access.json'
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        # Exclusive creation also rejects a file created after the startup check.
        # A failed write is left for review; it is never silently overwritten.
        with path.open('xb') as stream:
            stream.write((json.dumps([entry], ensure_ascii=True, indent=2) + '\n').encode('utf-8'))
            stream.flush()
            os.fsync(stream.fileno())
    except FileExistsError:
        raise BridgeError('ACCESS_ALREADY_CONFIGURED') from None
    except OSError:
        raise BridgeError('PAIRING_ACCESS_WRITE_FAILED') from None


def status_file(root, state, connected=False):
    path = Path(root) / '.local/pairing-status.json'
    data = {'mode': 'PAIRING_ONLY', 'state': state, 'connected': connected,
            'heartbeat': time.time(), 'chat_replies_enabled': False, 'poe_send_enabled': False}
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def worker(app_id):
    """Private child protocol: a bounded input record, then fixed status records."""
    raw = sys.stdin.buffer.readline(8193)
    if len(raw) > 8192 or not raw.endswith(b'\n'):
        raise BridgeError('PAIRING_WORKER_INPUT_INVALID')
    try:
        config = json.loads(raw)
    except (ValueError, UnicodeError):
        raise BridgeError('PAIRING_WORKER_INPUT_INVALID') from None
    if (not isinstance(config, dict) or set(config) != {'secret', 'token'}
            or not isinstance(config['secret'], str) or not 0 < len(config['secret']) <= 4096
            or not config['secret'].strip() or not isinstance(config['token'], str)):
        raise BridgeError('PAIRING_WORKER_INPUT_INVALID')
    challenge = Challenge(app_id, config['token'])
    lark = require_sdk()
    from lark_oapi.core.log import logger
    from lark_oapi.ws import client as runtime
    asyncio.set_event_loop(runtime.loop)
    previous_disabled = logger.disabled
    logger.disabled = True
    found = threading.Event()

    def emit(value):
        print(json.dumps(value, ensure_ascii=True), flush=True)

    def on_message(data):
        try:
            candidate = challenge.consume(json.loads(lark.JSON.marshal(data)))
        except Exception:
            # SDK must not print event content or an exception containing it.
            raise RuntimeError('PAIRING_EVENT_INVALID') from None
        if candidate is not None:
            emit({'state': 'candidate', 'identity': candidate})
            found.set()

    ws = None
    try:
        handler = lark.EventDispatcherHandler.builder('', '').register_p2_im_message_receive_v1(on_message).build()
        ws = lark.ws.Client(app_id, config['secret'], event_handler=handler,
                            log_level=lark.LogLevel.ERROR, auto_reconnect=False)

        async def supervise():
            connected = False
            while not found.is_set():
                if ws._conn is not None and not connected:
                    connected = True
                    emit({'state': 'connected'})
                elif connected and ws._conn is None:
                    emit({'state': 'disconnected'})
                    break
                await asyncio.sleep(0.1)
            runtime.loop.stop()

        runtime.loop.create_task(supervise())
        try:
            ws.start()
        except Exception:
            if not found.is_set():
                raise BridgeError('PAIRING_CONNECTION_FAILED') from None
    finally:
        try:
            async def drain():
                pending = asyncio.all_tasks() - {asyncio.current_task()}
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
            runtime.loop.run_until_complete(drain())
            if ws is not None:
                runtime.loop.run_until_complete(asyncio.wait_for(ws._disconnect(), timeout=3))
        except Exception:
            pass
        logger.disabled = previous_disabled


def start_worker(root, app_id, secret, token):
    args = [sys.executable, '-X', 'utf8', '-m', 'bridge.pairing', '--worker', '--app-id', app_id]
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    process = subprocess.Popen(args, cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                               stderr=subprocess.DEVNULL, text=True, encoding='utf-8',
                               creationflags=flags)
    try:
        # App Secret is never in argv, environment changes, or a file.
        process.stdin.write(json.dumps({'secret': secret, 'token': token}) + '\n')
        process.stdin.close()
    except Exception:
        stop_worker(process)
        raise BridgeError('PAIRING_WORKER_START_FAILED') from None
    return process


def stop_worker(process):
    if process.poll() is None:
        process.terminate()
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=3)
    for stream in (process.stdin, process.stdout):
        if stream is not None and not stream.closed:
            stream.close()


def wait_candidate(process, root, challenge, output):
    messages = queue.Queue(maxsize=8)

    def read_messages():
        try:
            while True:
                line = process.stdout.readline(4097)
                if not line:
                    messages.put_nowait({'state': 'ended'})
                    return
                if len(line) > 4096 or not line.endswith('\n'):
                    raise ValueError()
                record = json.loads(line)
                if not isinstance(record, dict):
                    raise ValueError()
                messages.put_nowait(record)
        except Exception:
            try:
                messages.put_nowait({'state': 'invalid'})
            except queue.Full:
                pass

    reader = threading.Thread(target=read_messages, name='pairing-status-reader', daemon=True)
    reader.start()
    connected, next_heartbeat = False, 0
    try:
        while challenge.clock() < challenge.expires:
            now = challenge.clock()
            if now >= next_heartbeat:
                status_file(root, 'connected' if connected else 'connecting', connected)
                next_heartbeat = now + 5
            try:
                record = messages.get(timeout=min(0.2, max(0.001, challenge.expires - now)))
            except queue.Empty:
                continue
            if record.get('state') == 'connected' and set(record) == {'state'}:
                connected = True
                status_file(root, 'connected', True)
                output('已连接飞书（PAIRING_CONNECTED）。保持本窗口打开，完成长连接订阅和本人可用范围的发布。')
                output('然后在机器人单聊中发送本窗口上方的 /pair 配对码。')
            elif record.get('state') == 'candidate' and set(record) == {'state', 'identity'}:
                return validate_candidate(record['identity'], challenge.app_id)
            else:
                raise BridgeError('PAIRING_CONNECTION_FAILED')
        raise BridgeError('PAIRING_EXPIRED')
    finally:
        stop_worker(process)
        reader.join(timeout=3)


def run(root, app_id, *, input_fn=input, secret_fn=getpass.getpass, output=print, ttl=TTL):
    if not valid_identifier(app_id):
        raise BridgeError('FEISHU_APP_ID_MISSING_OR_INVALID')
    if (Path(root) / '.local/access.json').exists():
        raise BridgeError('ACCESS_ALREADY_CONFIGURED')
    with ProcessLock(Path(root) / '.local/gateway.lock'):
        if (Path(root) / '.local/access.json').exists():
            raise BridgeError('ACCESS_ALREADY_CONFIGURED')
        try:
            output('首次配对：连接飞书接收一条本人配对消息，确认后仅保存本人白名单。')
            output('配对期间不发送聊天回复。App Secret 仅在本机隐藏输入，不会保存。Ctrl+C 可退出。')
            with warnings.catch_warnings():
                warnings.simplefilter('error', getpass.GetPassWarning)
                secret = secret_fn('Feishu App Secret（隐藏输入）: ')
            if not isinstance(secret, str) or not 0 < len(secret) <= 4096 or not secret.strip():
                raise BridgeError('FEISHU_APP_SECRET_MISSING')
            challenge = Challenge(app_id, ttl=ttl)
            output('以下配对码仅在本次运行中有效，10 分钟后过期：')
            output(challenge.command)
            status_file(root, 'connecting')
            process = start_worker(root, app_id, secret, challenge.token)
            secret = None
            candidate = wait_candidate(process, root, challenge, output)
            status_file(root, 'awaiting_local_confirmation')
            output('收到匹配的单聊配对请求，连接已停止。')
            decision = input_fn('仅当刚才由你本人向机器人发送配对码时，输入 BIND 确认；其他输入取消：')
            if challenge.clock() >= challenge.expires:
                raise BridgeError('PAIRING_EXPIRED')
            save_access(root, candidate, app_id, decision)
            status_file(root, 'paired')
            output('本人白名单已保存（PAIRING_COMPLETE）。下一步运行 scripts/start-feishu.ps1。')
        except KeyboardInterrupt:
            status_file(root, 'cancelled')
            raise
        except Exception:
            status_file(root, 'stopped')
            raise


def main():
    parser = argparse.ArgumentParser(description='本机首次配对；仅接收配对码，不运行问答')
    parser.add_argument('--app-id')
    parser.add_argument('--worker', action='store_true', help=argparse.SUPPRESS)
    args = parser.parse_args()
    if args.worker:
        worker(args.app_id)
        return
    # Refuse redirected input/output: getpass must never fall back to echoing.
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        raise BridgeError('PAIRING_REQUIRES_LOCAL_INTERACTIVE_TERMINAL')
    root = Path(__file__).resolve().parent.parent
    app_id = args.app_id
    if app_id is None:
        path = root / '.local/feishu-app.json'
        if path.exists():
            try:
                with path.open('rb') as stream:
                    raw = stream.read(4097)
                config = json.loads(raw) if len(raw) <= 4096 else None
                if not isinstance(config, dict) or set(config) != {'app_id'}:
                    raise ValueError()
                app_id = config['app_id']
            except (ValueError, OSError):
                raise BridgeError('FEISHU_APP_CONFIG_INVALID') from None
        else:
            app_id = input('Feishu App ID: ').strip()
    run(root, app_id)


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        print('PAIRING_CANCELLED', file=sys.stderr)
        raise SystemExit(130)
    except BridgeError as exc:
        print(exc.code, file=sys.stderr)
        raise SystemExit(2)
    except Exception:
        print('PAIRING_FAILED_CHECK_LOCAL_SETUP', file=sys.stderr)
        raise SystemExit(2)
