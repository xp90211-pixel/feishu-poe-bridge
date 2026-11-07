"""Opt-in headless admission and fresh, single-use pre-claim login evidence.

The durable queue and executor lock remain the ordinary daily service's. A
browser launch, a cached UI flag, or a previous login result is not a claim
permit. No credential material is read or retained here.
"""
import json
import re
import time
import uuid

from .daily_store import encoded, require

CAPABILITY = 'dedicated-headless-v1'
HEALTH_KEY = 'daily_headless'
PROOF_SECONDS = 10
CHECK_SECONDS = 35


def read_health(connection):
    row = connection.execute('SELECT value FROM runtime_health WHERE key=?', (HEALTH_KEY,)).fetchone()
    value = json.loads(row[0]) if row else {}
    require(type(value) is dict, 'DAILY_HEADLESS_STATE_INVALID')
    return value


def save_health(connection, value):
    connection.execute('INSERT OR REPLACE INTO runtime_health VALUES(?,?)', (HEALTH_KEY, encoded(value)))


def stop_requested(c, config, context):
    row=c.execute("SELECT value FROM runtime_health WHERE key='daily_headless_stop'").fetchone()
    value=json.loads(row[0]) if row else {}
    return value.get('binding_id')==config['binding_id'] and all(
        context.get(k) is not None and value.get(k)==context[k] for k in ('browser_pid','launch_id'))


def admission(config):
    def check(connection, topic):
        state = read_health(connection)
        # Intake durably saves work while a normal pre-claim check is running.
        # Only a confirmed stop/blocked state rejects new intake; claims always
        # require the separate fresh, single-use proof below.
        blocked={'LOGIN_REQUIRED','REVIEW_REQUIRED','EXIT_REQUESTED','MANUAL_LOGIN','STOPPING','STOP_REQUESTED'}
        require(state.get('binding_id')!=config['binding_id'] or state.get('state') not in blocked,
                'DAILY_POE_LOGIN_NOT_READY')
        require(not stop_requested(connection,config,state),'DAILY_HEADLESS_STOP_REQUESTED')
    return check


def validate_report(report):
    required = {'ok', 'code', 'read_only', 'poe_send_enabled', 'file_selection_enabled',
                'poe_visited', 'window_closed', 'document_id', 'observations'}
    optional = {'signed_in_ui_verified', 'visibility', 'initial_visibility', 'ui_locale', 'cleanup_code'}
    require(type(report) is dict and required <= set(report) <= required | optional,
            'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    require(isinstance(report['code'], str) and re.fullmatch(r'HEADLESS_[A-Z_]{1,64}', report['code'])
            and report['read_only'] is True and report['poe_send_enabled'] is False
            and report['file_selection_enabled'] is False, 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    require(all(type(report[key]) is bool for key in ('ok', 'poe_visited', 'window_closed'))
            and type(report['observations']) is int and 0 <= report['observations'] <= 128
            and (report['document_id'] is None or isinstance(report['document_id'], str)
                 and re.fullmatch(r'[A-Za-z0-9-]{1,80}', report['document_id'])),
            'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if 'signed_in_ui_verified' in report:
        require(type(report['signed_in_ui_verified']) is bool, 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if 'visibility' in report:
        require(report['visibility'] in ('visible', 'hidden'), 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if 'initial_visibility' in report:
        require(report['initial_visibility'] in (None, 'visible', 'hidden'), 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if 'ui_locale' in report:
        require(report['ui_locale'] in ('en', 'zh-CN'), 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if 'cleanup_code' in report:
        require(report['cleanup_code'] == 'HEADLESS_LOGIN_CLEANUP_UNCONFIRMED', 'DAILY_HEADLESS_LOGIN_REPORT_INVALID')
    if report['ok']:
        require(report['code'] == 'HEADLESS_LOGIN_UI_READY' and report['window_closed']
                and report['poe_visited'] and report.get('signed_in_ui_verified') is True
                and report['document_id'] is not None and report['observations'] >= 2
                and report.get('visibility') in ('visible', 'hidden')
                and report.get('ui_locale') in ('en', 'zh-CN') and 'cleanup_code' not in report,
                'DAILY_HEADLESS_LOGIN_REPORT_INVALID')


class HeadlessGate:
    def __init__(self, config, context, *, clock=time.time):
        self.config, self.context, self.clock = config, context, clock
        self.check_id = None
        self.started = None
        self.ready_at = None

    def record(self, c, state, **details):
        save_health(c, {'binding_id': self.config['binding_id'], **self.context,
                       'state': state, 'at': self.clock(), **details})

    def connected(self, c):
        self.record(c, 'CHECKING', code='DAILY_HEADLESS_LOGIN_REQUIRED', shutdown_safe=False)

    def begin(self, c):
        require(self.check_id is None, 'DAILY_HEADLESS_CHECK_ALREADY_STARTED')
        self.ready_at = None
        self.check_id, self.started = uuid.uuid4().hex, self.clock()
        self.record(c, 'CHECKING', code='DAILY_HEADLESS_LOGIN_CHECKING', shutdown_safe=False)
        return self.check_id

    def finish(self, c, check_id, report):
        require(self.check_id is not None and check_id == self.check_id
                and 0 <= self.clock() - self.started < CHECK_SECONDS, 'DAILY_HEADLESS_CHECK_CHANGED')
        validate_report(report)
        self.check_id = None
        if report['ok']:
            self.ready_at = self.clock()
            self.record(c, 'READY', code='DAILY_HEADLESS_LOGIN_READY', shutdown_safe=False,
                        ui_locale=report['ui_locale'], document_id=report['document_id'])
            return {'login_ready': True, 'shutdown_safe': False}
        self.ready_at = None
        # Only an observed login/challenge with confirmed cleanup can enter the
        # automatic normal-exit -> manual-login lifecycle. Unknown layout,
        # timeout, a lost document or cleanup uncertainty requires review.
        manual = report['code'] in ('HEADLESS_LOGIN_REQUIRED', 'HEADLESS_LOGIN_CHALLENGE')
        safe = report['window_closed'] and 'cleanup_code' not in report
        self.record(c, 'LOGIN_REQUIRED' if manual and safe else 'REVIEW_REQUIRED',
                    code=report['code'], shutdown_safe=bool(manual and safe),
                    check={key: report[key] for key in ('poe_visited', 'window_closed',
                           'document_id', 'observations', 'cleanup_code') if key in report})
        return {'login_ready': False, 'shutdown_safe': bool(manual and safe)}

    def claim(self, c, store, *, allow_video, allow_video_references):
        from .daily_extension_maintenance import admit
        admit(c)
        require(not stop_requested(c,self.config,self.context),'DAILY_HEADLESS_STOP_REQUESTED')
        require(self.ready_at is not None and 0 <= self.clock() - self.ready_at < PROOF_SECONDS,
                'DAILY_HEADLESS_LOGIN_PROOF_REQUIRED')
        state = read_health(c)
        require(state.get('state') == 'READY' and state.get('binding_id') == self.config['binding_id']
                and all(state.get(k) == v for k, v in self.context.items()),
                'DAILY_HEADLESS_LOGIN_PROOF_REQUIRED')
        # Keep every topic's original URL/Q/A/identity. The ordinary page
        # adapter must verify that frozen context; changing profiles never
        # creates a replacement chat or grants access to a different user.
        # Consume even if the queue became empty between peek and claim. A
        # later task needs new evidence, never the last task's login permit.
        self.ready_at = None

    def shutdown(self, c):
        state = read_health(c)
        require(state.get('state') == 'LOGIN_REQUIRED' and state.get('shutdown_safe') is True
                and state.get('binding_id') == self.config['binding_id']
                and all(state.get(k) == v for k, v in self.context.items()),
                'DAILY_HEADLESS_SHUTDOWN_NOT_PERMITTED')
        self.record(c, 'EXIT_REQUESTED', code=state['code'], shutdown_safe=True)
        return {'shutdown_permitted': True}

    def quiesce(self, c):
        require(stop_requested(c,self.config,self.context),'DAILY_HEADLESS_SHUTDOWN_NOT_PERMITTED')
        self.ready_at=None
        self.record(c,'STOP_REQUESTED',code='DAILY_HEADLESS_STOP_REQUESTED',shutdown_safe=True)
        return {'shutdown_permitted':True}
