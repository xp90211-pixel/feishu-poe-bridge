"""Read-only admission for an unattended debug workflow, before business setup.

This describes existing project commands. It neither adds browser capabilities
nor treats a successful local check as permission or end-to-end verification.
"""
from __future__ import annotations

from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time

from .domain import BridgeError
from .extension_dev import ACTIONS, UUID, matches, require, validate_report
from .poe_channels import DEFAULT_BOT, channel

WORKLOADS = ('text', 'txt', 'pdf', 'png', 'txt-refresh', 'pdf-refresh', 'png-refresh', 'video')


def automation_capability(workload):
    require(workload in WORKLOADS, 'DEBUG_WORKLOAD_REQUIRED')
    if workload == 'video':
        from .poe_video_preflight import video_capability
        return video_capability(ACTIONS)
    action = {'text': 'connect-owner-text', 'txt': 'connect-txt-attachment',
              'pdf': 'connect-pdf-attachment', 'png': 'connect-png-attachment',
              'txt-refresh': 'inspect-attachment-refresh',
              'pdf-refresh': 'inspect-attachment-refresh',
              'png-refresh': 'inspect-attachment-refresh'}.get(workload)
    supported = action is not None and action in ACTIONS
    return dict(workload=workload, automatic_start_supported=supported,
                native_action=action, available_native_actions=list(ACTIONS),
                manual_fallback=False,
                code='DEBUG_AUTOSTART_SUPPORTED' if supported else 'DEBUG_AUTOSTART_UNAVAILABLE',
                detail=('已有该模式的固定连接命令，现场状态和明确任务仍需单独核对。' if supported else
                        '当前 Native 调试命令没有附件自动启动入口；保留本地检查，不进入需要人工点击的自动验收。'))


def require_automatic_start(workload):
    capability = automation_capability(workload)
    require(capability['automatic_start_supported'], capability['code'])
    return capability


def automation_preflight(root, *, workload, instance=None, clock=time.time, bot_id=None):
    """Inspect only an existing control database; never create it or take a lease.

    A ready snapshot still requires the actual command's fresh-heartbeat handshake,
    exact tab/URL checks, and the existing business authorization checks.
    """
    if workload == 'video':
        from .poe_video_preflight import video_preflight
        return video_preflight(root, instance=instance, clock=clock, bot_id=bot_id, actions=ACTIONS)
    bot_id = DEFAULT_BOT if bot_id is None else bot_id
    report = dict(ok=False, code='DEBUG_PREFLIGHT_RUNNING', read_only=True,
                  instance_id=instance, instance_checked=False, control_ready=False,
                  connection_verified=False, business_e2e_verified=False,
                  manual_fallback=False, next_action='KEEP_LOCAL_CHECKS_ONLY')
    try:
        selected = channel(bot_id)
        require(bot_id == DEFAULT_BOT or workload == 'text', 'POE_MULTI_TEXT_ATTACHMENTS_UNAVAILABLE')
        if bot_id != DEFAULT_BOT:
            report['text_channel'] = {'bot_id':bot_id, 'entry_url':selected.entry_url,
                                      'business_verified':False, 'explicit_candidate_authorization_required':True}
        report['capability'] = automation_capability(workload)
        require_automatic_start(workload)
        require(matches(UUID, instance), 'DEBUG_INSTANCE_REQUIRED')
        root = Path(root).resolve()
        path = root / '.local/extension-dev/control.sqlite3'
        require(path.is_file(), 'DEBUG_NATIVE_STATE_UNAVAILABLE')
        now = clock()
        with closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=3)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('BEGIN')
            client = connection.execute('SELECT * FROM clients WHERE id=?', (instance,)).fetchone()
            require(client is not None, 'DEV_INSTANCE_NOT_RECENT')
            seen = client['seen']
            require(type(seen) in (int, float) and math.isfinite(seen) and -5 <= now-seen <= 90,
                    'DEV_INSTANCE_NOT_RECENT')
            state = json.loads(client['report'])
            validate_report(state)
            require(matches(UUID, client['boot_id']), 'DEBUG_NATIVE_STATE_INVALID')
            report['instance_checked'] = True
            report['instance'] = dict(boot_id=client['boot_id'], observed_at=seen, **state)
            expected_version = json.loads((root / 'extension/manifest.json').read_text(encoding='utf-8'))['version']
            report['expected_version'] = expected_version
            require(state['manifest_version'] == state['background_version'] == expected_version,
                    'DEBUG_VERSION_MISMATCH')
            if bot_id != DEFAULT_BOT:
                require(state['control_version'] in (4, 5, 6), 'DEV_CONTROL_UPGRADE_REQUIRED')
            if workload == 'png':
                require(state['control_version'] in (2, 3, 4, 5, 6), 'DEV_CONTROL_UPGRADE_REQUIRED')
            elif workload in ('txt', 'pdf'):
                require(state['control_version'] in (3, 4, 5, 6), 'DEV_CONTROL_UPGRADE_REQUIRED')
            elif workload in ('txt-refresh', 'pdf-refresh', 'png-refresh'):
                require(state['control_version'] in (5, 6), 'DEV_CONTROL_UPGRADE_REQUIRED')
            require(state['poe_permission'], 'DEV_POE_PERMISSION_REQUIRED')
            require(not state['business_busy'] and state['owner_state'] == 'stopped', 'DEBUG_BUSINESS_BUSY')
            session = connection.execute('SELECT expires FROM sessions WHERE client_id=?', (instance,)).fetchone()
            require(session is None or session['expires'] <= now, 'DEBUG_SESSION_IN_USE')
            unresolved = connection.execute("SELECT 1 FROM commands WHERE client_id=? AND state<>'DONE'",
                                            (instance,)).fetchone()
            require(unresolved is None, 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
        report.update(ok=True, code='DEBUG_CONTROL_PREFLIGHT_READY', control_ready=True,
                      next_action=('VALIDATE_CASE_AND_PAGE_BEFORE_CONNECT_TEXT' if workload == 'text' else
                                   'VALIDATE_IDLE_'+workload.split('-')[0].upper()+'_REFRESH_AND_FULL_REGRESSION'
                                   if workload in ('txt-refresh', 'pdf-refresh', 'png-refresh') else
                                   'VALIDATE_FROZEN_'+workload.upper()+'_TASK_AND_PAGE'))
    except BridgeError as error:
        report['code'] = error.code
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        report.update(code='DEBUG_PREFLIGHT_LOCAL_ERROR', error_type=type(error).__name__)
    return report
