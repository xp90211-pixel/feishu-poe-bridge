"""Opt-in, project-local extension control. Never writes the business database."""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
from pathlib import Path
import re
import sqlite3
import time
import uuid

from .domain import BridgeError
from .poe_channels import DEFAULT_BOT, valid_text_url

MODE = 'project_extension_dev'
UUID = re.compile(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}')
VERSION = re.compile(r'\d{1,3}(?:\.\d{1,3}){2}')
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,63}')
POE = re.compile(r'https://poe\.com/(?:GPT-5\.4-Nano|chat/[a-zA-Z0-9]{8,64})')
ATTACHMENT_ACTIONS = {'connect-png-attachment': 'png_single_v1',
                      'connect-txt-attachment': 'txt_v1', 'connect-pdf-attachment': 'pdf_single_v1'}
REFRESH_ACTION = 'inspect-attachment-refresh'
VIDEO_ACTION = 'connect-owner-video'
VIDEO_PROBE_ACTION = 'inspect-video-page'
ACTIONS = ('probe', 'read-daily-diagnostic', 'read-daily-window', 'read-daily-group', 'connect-owner-text', 'stop-owner-text', 'reload', 'enable-daily-service', 'stop-daily-service', *ATTACHMENT_ACTIONS, REFRESH_ACTION, VIDEO_ACTION, VIDEO_PROBE_ACTION)


def require(value, code='DEV_INVALID_REQUEST'):
    if not value:
        raise BridgeError(code)


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def validate_params(action, params):
    require(action in ACTIONS and isinstance(params, dict))
    if action == 'connect-owner-text':
        require(set(params) == {'tab_id', 'url'} | ({'bot_id'} if 'bot_id' in params else set())
                and type(params['tab_id']) is int and 0 < params['tab_id'] < 2147483648
                and valid_text_url(params['url'], params.get('bot_id', DEFAULT_BOT)))
    elif action in ATTACHMENT_ACTIONS:
        from .attachment_start_target import validate_attachment_target
        validate_attachment_target(params)
    elif action == REFRESH_ACTION:
        from .attachment_refresh_records import validate_params as validate_refresh_params
        validate_refresh_params(params)
    elif action == VIDEO_ACTION:
        from .poe_video_start import validate_video_target
        validate_video_target(params)
    elif action == VIDEO_PROBE_ACTION:
        from .poe_video_page_probe import validate_params as validate_probe_params
        validate_probe_params(params)
    elif action == 'reload':
        require(set(params) == {'expected_version'} and matches(VERSION, params['expected_version']))
    else:
        require(params == {})


def validate_report(report):
    require(isinstance(report, dict) and set(report) == {
        'manifest_version', 'background_version', 'control_version',
        'poe_permission', 'business_busy', 'owner_state', 'owner_code'})
    require(matches(VERSION, report['manifest_version']) and matches(VERSION, report['background_version'])
            and type(report['control_version']) is int and report['control_version'] in (1, 2, 3, 4, 5, 6, 7)
            and type(report['poe_permission']) is bool and type(report['business_busy']) is bool
            and report['owner_state'] in ('stopped', 'connecting', 'ready', 'executing', 'completed', 'failed')
            and matches(CODE, report['owner_code']))


class DevStore:
    def __init__(self, root, clock=time.time):
        self.path = Path(root) / '.local/extension-dev/control.sqlite3'
        self.clock = clock

    @contextmanager
    def db(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path, timeout=3)
        connection.row_factory = sqlite3.Row
        try:
            connection.executescript('''
                CREATE TABLE IF NOT EXISTS clients(
                    id TEXT PRIMARY KEY, extension_id TEXT NOT NULL, boot_id TEXT NOT NULL,
                    report TEXT NOT NULL, seen REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS sessions(client_id TEXT PRIMARY KEY, expires REAL NOT NULL);
                CREATE TABLE IF NOT EXISTS commands(
                    id TEXT PRIMARY KEY, client_id TEXT NOT NULL, boot_id TEXT NOT NULL,
                    action TEXT NOT NULL, params TEXT NOT NULL, deadline REAL NOT NULL,
                    state TEXT NOT NULL, result TEXT);
            ''')
            connection.execute('BEGIN IMMEDIATE')
            yield connection
            connection.commit()
        finally:
            connection.close()

    def poll(self, client_id, boot_id, extension_id, report):
        now = self.clock()
        with self.db() as c:
            previous = c.execute('SELECT * FROM clients WHERE id=?', (client_id,)).fetchone()
            require(previous is None or previous['extension_id'] == extension_id, 'DEV_INSTANCE_MISMATCH')
            # A reload is only verified by a subsequent worker boot reporting the expected version.
            for row in c.execute("SELECT * FROM commands WHERE client_id=? AND state='RELOAD_REQUESTED'", (client_id,)):
                if row['boot_id'] != boot_id and now <= row['deadline']:
                    version = json.loads(row['params'])['expected_version']
                    ok = report['manifest_version'] == report['background_version'] == version
                    result = {'ok': ok, 'code': 'DEV_RELOAD_VERIFIED' if ok else 'DEV_RELOAD_VERSION_MISMATCH'}
                    c.execute("UPDATE commands SET state='DONE',result=? WHERE id=?", (json.dumps(result), row['id']))
            c.execute('INSERT OR REPLACE INTO clients VALUES(?,?,?,?,?)',
                      (client_id, extension_id, boot_id, json.dumps(report), now))
            session = c.execute('SELECT expires FROM sessions WHERE client_id=?', (client_id,)).fetchone()
            active = session is not None and session['expires'] > now
            command = None
            if active:
                row = c.execute("SELECT * FROM commands WHERE client_id=? AND state='QUEUED' AND deadline>? ORDER BY rowid LIMIT 1",
                                (client_id, now)).fetchone()
                if row:
                    if row['boot_id'] != boot_id:
                        c.execute("UPDATE commands SET state='DONE',result=? WHERE id=?",
                                  (json.dumps({'ok': False, 'code': 'DEV_WORKER_CHANGED'}), row['id']))
                    else:
                        if row['action'] in (VIDEO_ACTION, VIDEO_PROBE_ACTION):
                            from .poe_video_control import inspect_queued_video
                            from .poe_video_page_probe import inspect_queued
                            try:
                                inspector = inspect_queued_video if row['action'] == VIDEO_ACTION else inspect_queued
                                inspector(self.path.resolve().parents[2], row, instance=client_id,
                                    boot_id=boot_id, extension_id=extension_id, report=report, clock=self.clock)
                            except BridgeError as error:
                                code = str(error)
                                if not matches(CODE, code):
                                    code = 'POE_VIDEO_START_REJECTED'
                                c.execute("UPDATE commands SET state='DONE',result=? WHERE id=?",
                                          (json.dumps({'ok':False,'code':code}), row['id']))
                                return {'active': active, 'command': None}
                        # Commit before delivery. Lost responses must not replay a command.
                        c.execute("UPDATE commands SET state='DISPATCHED' WHERE id=?", (row['id'],))
                        command = {'id': row['id'], 'action': row['action'], 'boot_id': boot_id,
                                   'deadline_ms': int(row['deadline'] * 1000), 'params': json.loads(row['params'])}
            return {'active': active, 'command': command}

    def ack(self, client_id, boot_id, extension_id, command_id, result):
        require(isinstance(result, dict) and type(result.get('ok')) is bool and matches(CODE, result.get('code')))
        with self.db() as c:
            client = c.execute('SELECT * FROM clients WHERE id=?', (client_id,)).fetchone()
            row = c.execute('SELECT * FROM commands WHERE id=?', (command_id,)).fetchone()
            require(client is not None and client['extension_id'] == extension_id and row is not None
                    and row['client_id'] == client_id and row['boot_id'] == boot_id
                    and row['state'] == 'DISPATCHED', 'DEV_RECEIPT_MISMATCH')
            if row['action'] == VIDEO_PROBE_ACTION:
                from .poe_video_page_probe import inspect_context, validate_result
                require(client['boot_id'] == boot_id, 'POE_VIDEO_PAGE_PROBE_CLIENT_CHANGED')
                params = json.loads(row['params'])
                if result['ok']:
                    inspect_context(self.path.resolve().parents[2], params, json.loads(client['report']),
                        instance=client_id, boot_id=boot_id, extension_id=extension_id)
                validate_result(result, params, deadline=row['deadline'], now=self.clock())
            elif row['action'] == 'read-daily-diagnostic' and result['ok']:
                require(set(result)=={'ok','code','recorded_at_ms','tab_id','owned_tab_id'}
                        and type(result['recorded_at_ms']) is int
                        and 0 <= result['recorded_at_ms'] <= int(self.clock()*1000)
                        and all(result[k] is None or type(result[k]) is int and 0 < result[k] < 2147483648
                                for k in ('tab_id','owned_tab_id')), 'DEV_RECEIPT_MISMATCH')
            elif row['action'] == 'read-daily-group' and result['ok']:
                from .daily_group_diagnostic import validate_group_diagnostic
                validate_group_diagnostic(result, int(self.clock()*1000))
            elif row['action'] == 'read-daily-window' and result['ok']:
                ids = {'tab_id','owned_tab_id','window_id','owned_window_id','focused_window_id','focused_tab_id'}
                keys = ids | {'ok','code','observed_at_ms','window_state','window_focused','window_tab_count','exclusive','creation_pending'}
                require(set(result) in (keys,keys|{'creation'})
                        and result['code'] == 'DAILY_WINDOW_OBSERVED'
                        and type(result['observed_at_ms']) is int
                        and 0 <= result['observed_at_ms'] <= int(self.clock()*1000)
                        and all(result[k] is None or type(result[k]) is int and 0 < result[k] < 2147483648 for k in ids)
                        and result['window_state'] in (None,'normal','minimized','maximized','fullscreen','locked-fullscreen')
                        and (result['window_focused'] is None or type(result['window_focused']) is bool)
                        and (result['window_tab_count'] is None or type(result['window_tab_count']) is int
                             and 0 <= result['window_tab_count'] <= 32767)
                        and type(result['exclusive']) is bool and type(result['creation_pending']) is bool,
                        'DEV_RECEIPT_MISMATCH')
                creation=result.get('creation')
                if creation is not None:
                    creation_ids={'returned_window_id','returned_tab_id','observed_window_id','observed_tab_id','observed_tab_window_id'}
                    creation_keys=creation_ids|{'phase','returned_tab_count','window_type','window_state','window_focused',
                        'window_tab_count','window_incognito','tab_incognito'}
                    require(isinstance(creation,dict) and set(creation) in (creation_keys,creation_keys|{'initial_minimize_attempted'})
                        and creation['phase'] in ('REQUESTED','CREATE_RETURNED','TAB_OBSERVED','WINDOW_OBSERVED','MINIMIZING','SAVING','SAVED')
                        and ('initial_minimize_attempted' not in creation or type(creation['initial_minimize_attempted']) is bool)
                        and all(creation[k] is None or type(creation[k]) is int and 0<creation[k]<2147483648 for k in creation_ids)
                        and all(creation[k] is None or type(creation[k]) is int and 0<=creation[k]<=32767
                                for k in ('returned_tab_count','window_tab_count'))
                        and all(creation[k] is None or type(creation[k]) is bool
                                for k in ('window_focused','window_incognito','tab_incognito'))
                        and creation['window_state'] in (None,'normal','minimized','maximized','fullscreen','locked-fullscreen')
                        and creation['window_type'] in (None,'normal','popup','panel','app','devtools'), 'DEV_RECEIPT_MISMATCH')
            else:
                require(set(result) == {'ok', 'code'})
            reload_ready = row['action'] == 'reload' and result == {'ok': True, 'code': 'DEV_RELOAD_READY'}
            require(result['code'] != 'DEV_RELOAD_READY' or reload_ready)
            if row['action'] == VIDEO_ACTION:
                from .poe_video_start import STARTED_CODE
                require(not result['ok'] or result['code'] == STARTED_CODE, 'DEV_RECEIPT_MISMATCH')
                require(result['code'] != STARTED_CODE or result['ok'], 'DEV_RECEIPT_MISMATCH')
            c.execute('UPDATE commands SET state=?,result=? WHERE id=?',
                      ('RELOAD_REQUESTED' if reload_ready else 'DONE', json.dumps(result), command_id))

    def status(self):
        now = self.clock()
        with self.db() as c:
            return [dict(instance_id=r['id'], extension_id=r['extension_id'], boot_id=r['boot_id'],
                         age_seconds=round(max(0, now-r['seen']), 1),
                         session_active=r['expires'] is not None and r['expires'] > now,
                         **json.loads(r['report'])) for r in c.execute(
                             'SELECT clients.*,sessions.expires FROM clients LEFT JOIN sessions ON client_id=clients.id')]

    def session(self, instance, minutes):
        require(matches(UUID, instance) and type(minutes) is int and 0 <= minutes <= 60)
        with self.db() as c:
            client = c.execute('SELECT seen FROM clients WHERE id=?', (instance,)).fetchone()
            require(client is not None and (minutes == 0 or self.clock()-client['seen'] <= 90), 'DEV_INSTANCE_NOT_RECENT')
            expires = self.clock() + minutes * 60
            c.execute('INSERT OR REPLACE INTO sessions VALUES(?,?)', (instance, expires))
            if minutes == 0:
                c.execute("UPDATE commands SET state='DONE',result=? WHERE client_id=? AND state='QUEUED'",
                          (json.dumps({'ok': False, 'code': 'DEV_SESSION_ENDED'}), instance))
            return {'ok': True, 'instance_id': instance, 'expires_at': expires, 'poe_authorization_changed': False}

    def enqueue(self, instance, action, params, ttl=90):
        validate_params(action, params)
        require(matches(UUID, instance) and type(ttl) is int and 1 <= ttl <= 120)
        if action == VIDEO_PROBE_ACTION:
            from .poe_video_page_probe import enqueue
            return enqueue(self.path.resolve().parents[2], instance, params, ttl=min(ttl, 60), clock=self.clock)
        if action == VIDEO_ACTION:
            from .poe_video_control import enqueue_video_command
            return enqueue_video_command(self.path.resolve().parents[2], instance, params, ttl=ttl, clock=self.clock)
        if action in ATTACHMENT_ACTIONS:
            from .attachment_start_target import inspect_attachment_start_target
            inspect_attachment_start_target(self.path.resolve().parents[2], params, ATTACHMENT_ACTIONS[action])
        intent = None
        if action == REFRESH_ACTION:
            from .attachment_refresh import validate_start_target
            intent = validate_start_target(self.path.resolve().parents[2], params, instance)
        now = self.clock()
        with self.db() as c:
            client = c.execute('SELECT * FROM clients WHERE id=?', (instance,)).fetchone()
            session = c.execute('SELECT * FROM sessions WHERE client_id=?', (instance,)).fetchone()
            require(client is not None and now-client['seen'] <= 90, 'DEV_INSTANCE_NOT_RECENT')
            require(session is not None and session['expires'] > now, 'DEV_SESSION_REQUIRED')
            if action == 'connect-owner-text' and 'bot_id' in params:
                require(json.loads(client['report'])['control_version'] in (4, 5, 6, 7), 'DEV_CONTROL_UPGRADE_REQUIRED')
            if action in ('enable-daily-service','stop-daily-service'):
                report=json.loads(client['report'])
                require(report['control_version']==7,'DEV_CONTROL_UPGRADE_REQUIRED')
                require(report['poe_permission'] is True,'DEV_POE_PERMISSION_REQUIRED')
                if action=='enable-daily-service':
                    from .daily_config import load_daily_config
                    daily=load_daily_config(self.path.resolve().parents[2])
                    require(client['extension_id']==daily.extension_id,'DAILY_NATIVE_ORIGIN_REJECTED')
            if action in ATTACHMENT_ACTIONS:
                minimum = 2 if action == 'connect-png-attachment' else 3
                version = json.loads(client['report'])['control_version']
                require(type(version) is int and version in (2, 3, 4, 5, 6, 7) and version >= minimum, 'DEV_CONTROL_UPGRADE_REQUIRED')
                prior = c.execute('SELECT params FROM commands WHERE action IN (?,?,?)', tuple(ATTACHMENT_ACTIONS)).fetchall()
                require(not any(json.loads(row['params']).get('task_id') == params['task_id'] for row in prior),
                        'DEV_ATTACHMENT_START_ALREADY_RECORDED')
            if intent is not None:
                report = json.loads(client['report'])
                require(report['control_version'] in (5, 6, 7), 'DEV_CONTROL_UPGRADE_REQUIRED')
                require(report['business_busy'] is False and report['poe_permission'] is True and
                        client['boot_id'] == intent['boot_id'] and client['extension_id'] == intent['extension_id'] and
                        report['manifest_version'] == report['background_version'] == intent['source_version'],
                        'ATTACHMENT_REFRESH_CLIENT_CHANGED')
                prior = c.execute('SELECT params FROM commands WHERE action=?', (REFRESH_ACTION,)).fetchall()
                require(not any(json.loads(row['params']).get('origin_task_id') == params['origin_task_id'] for row in prior),
                        'ATTACHMENT_REFRESH_COMMAND_ALREADY_RECORDED')
                require(now < intent['expires_ms'] / 1000, 'ATTACHMENT_REFRESH_EXPIRED')
            pending = c.execute("SELECT id FROM commands WHERE client_id=? AND state<>'DONE' AND deadline>?",
                                (instance, now)).fetchone()
            require(pending is None, 'DEV_COMMAND_PENDING')
            command_id = str(uuid.uuid4())
            c.execute('INSERT INTO commands VALUES(?,?,?,?,?,?,?,NULL)',
                      (command_id, instance, client['boot_id'], action, json.dumps(params),
                       min(now+ttl, session['expires'], intent['expires_ms'] / 1000 if intent else now+ttl), 'QUEUED'))
            return command_id

    def result(self, command_id):
        require(matches(UUID, command_id))
        with self.db() as c:
            row = c.execute('SELECT * FROM commands WHERE id=?', (command_id,)).fetchone()
            require(row is not None, 'DEV_COMMAND_NOT_FOUND')
            state = row['state']
            if state != 'DONE' and row['deadline'] <= self.clock():
                state = 'EXPIRED_NOT_DISPATCHED' if state == 'QUEUED' else 'UNKNOWN'
            return {'command_id': command_id, 'action': row['action'], 'state': state,
                    'result': json.loads(row['result']) if row['result'] else None, 'automatic_retry': False}


class DevControlHost:
    def __init__(self, root, origin, clock=time.time):
        match = re.fullmatch(r'chrome-extension://([a-p]{32})/', origin or '')
        require(match is not None, 'DEV_NATIVE_ORIGIN_REQUIRED')
        self.extension_id = match[1]
        self.store = DevStore(root, clock)
        self.identity = None

    def respond(self, obj):
        base = {'v', 'action', 'nonce', 'client_id', 'boot_id'}
        require(obj.get('v') == 10 and type(obj['v']) is int and obj.get('action') in ('poll', 'ack'))
        require(set(obj) == base | ({'report'} if obj['action'] == 'poll' else {'command_id', 'result'}))
        require(all(matches(UUID, obj[key]) for key in ('nonce', 'client_id', 'boot_id')))
        identity = (obj['client_id'], obj['boot_id'])
        require(self.identity is None or self.identity == identity, 'DEV_INSTANCE_MISMATCH')
        self.identity = identity
        reply = {'v': 10, 'ok': True, 'nonce': obj['nonce'], 'mode': MODE}
        if obj['action'] == 'poll':
            validate_report(obj['report'])
            reply.update(self.store.poll(*identity, self.extension_id, obj['report']))
        else:
            require(matches(UUID, obj['command_id']))
            self.store.ack(*identity, self.extension_id, obj['command_id'], obj['result'])
        return reply

    def close(self):
        pass


def main(argv=None):
    parser = argparse.ArgumentParser(description='Control only this project extension after its one-time opt-in')
    sub = parser.add_subparsers(dest='operation', required=True)
    sub.add_parser('status')
    session = sub.add_parser('session')
    session.add_argument('--instance', required=True)
    session.add_argument('--minutes', type=int, default=30, help='0 ends the control session, without changing business authorization')
    command = sub.add_parser('command')
    command.add_argument('--instance', required=True)
    command.add_argument('--action', choices=ACTIONS, required=True)
    command.add_argument('--tab-id', type=int)
    command.add_argument('--url')
    command.add_argument('--bot-id')
    command.add_argument('--expected-version')
    command.add_argument('--task-id')
    command.add_argument('--case-id')
    command.add_argument('--case-sha256')
    command.add_argument('--wait', type=int, default=20)
    result_parser = sub.add_parser('result')
    result_parser.add_argument('--id', required=True)
    args = parser.parse_args(argv)
    store = DevStore(Path(__file__).resolve().parent.parent)
    if args.operation == 'status':
        result = {'instances': store.status()}
    elif args.operation == 'session':
        result = store.session(args.instance, args.minutes)
    elif args.operation == 'result':
        result = store.result(args.id)
    else:
        require(0 <= args.wait <= 60)
        params = {}
        for arg, key in ((args.tab_id, 'tab_id'), (args.url, 'url'), (args.expected_version, 'expected_version'),
                         (args.task_id, 'task_id'), (args.case_id, 'case_id'), (args.case_sha256, 'case_sha256'), (args.bot_id, 'bot_id')):
            if arg is not None:
                params[key] = arg
        command_id = store.enqueue(args.instance, args.action, params)
        until = time.monotonic() + args.wait
        while True:
            result = store.result(command_id)
            if result['state'] in ('DONE', 'UNKNOWN', 'EXPIRED_NOT_DISPATCHED') or time.monotonic() >= until:
                break
            time.sleep(.2)
    print(json.dumps(result, ensure_ascii=False))
    if args.operation in ('command', 'result'):
        return 0 if result['state'] == 'DONE' and result['result']['ok'] else 3
    return 0


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except BridgeError as exc:
        print(json.dumps({'ok': False, 'code': exc.code}))
        raise SystemExit(2)
