"""Read-only video admission diagnostics, before grants or business setup.

Only an explicitly selected, existing control snapshot is read. A registered
command and a healthy control-6 client do not establish an enforceable cost
cap or a verified completion profile. Those production gaps remain blocking;
no caller flag, stored declaration or browser report can turn them into proof.
"""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3

from .attachment_store import AttachmentStore7
from .domain import BridgeError
from .extension_dev import UUID, VERSION, matches, require, validate_report
from .poe_video_request import BOT_ID, CAPABILITY, ENTRY_URL, MAX_SAFE_INTEGER
from .poe_video_start import ACTION, CONTROL_VERSION
from . import poe_video_wire as wire


def video_capability(actions):
    registered = ACTION in actions
    return dict(workload='video', automatic_start_supported=False,
                fixed_start_registered=registered,
                native_action=ACTION if registered else None,
                available_native_actions=list(actions), required_capability=CAPABILITY,
                required_control_version=CONTROL_VERSION, manual_fallback=False,
                code='DEBUG_VIDEO_PREREQUISITES_UNAVAILABLE' if registered else 'DEBUG_AUTOSTART_UNAVAILABLE',
                detail='视频固定命令及完成回执已接线，费用上限和完成证据仍未就绪；只读预检不会创建授权或启动生成。'
                if registered else '缺少视频固定启动命令；只保留本地检查。')


def video_preflight(root, *, instance, clock, bot_id, actions):
    capability = video_capability(actions)
    gaps = ['POE_VIDEO_COST_BOUND_UNAVAILABLE', 'POE_VIDEO_COMPLETION_PROFILE_UNVERIFIED']
    video = dict(implemented=True, bot_id=BOT_ID, entry_url=ENTRY_URL,
                 fixed_start_registered=capability['fixed_start_registered'],
                 required_control_version=CONTROL_VERSION, control_code='NOT_CHECKED',
                 cost_bound_verified=False, completion_profile_verified=False,
                 completion_transaction_implemented=True, submission_permitted=False,
                 page_checked=False, grant_checked=False, full_regression_verified=False,
                 blockers=list(gaps))
    report = dict(ok=False, code='DEBUG_VIDEO_PREFLIGHT_RUNNING', read_only=True,
                  capability=capability, video_preflight=video,
                  instance_id=instance, instance_checked=False, control_ready=False,
                  connection_verified=False, business_e2e_verified=False,
                  manual_fallback=False, next_action='KEEP_LOCAL_CHECKS_ONLY')
    try:
        require(bot_id is None or bot_id == BOT_ID, 'POE_VIDEO_BOT_UNAVAILABLE')
        require(capability['fixed_start_registered'], 'DEBUG_AUTOSTART_UNAVAILABLE')
        require(matches(UUID, instance), 'DEBUG_INSTANCE_REQUIRED')
        root = Path(root).absolute()
        path = root / '.local/extension-dev/control.sqlite3'
        require(path.is_file(), 'DEBUG_NATIVE_STATE_UNAVAILABLE')
        identity = AttachmentStore7._path_signature(path)
        now = clock()
        require(type(now) in (int, float) and math.isfinite(now) and 0 <= now <= MAX_SAFE_INTEGER,
                'POE_VIDEO_CLOCK_INVALID')
        expected = json.loads((root / 'extension/manifest.json').read_text(encoding='utf-8'))['version']
        require(matches(VERSION, expected), 'DEBUG_INVALID_VERSION')
        report['expected_version'] = expected
        with closing(sqlite3.connect(path.as_uri()+'?mode=ro', uri=True, timeout=3)) as connection:
            connection.row_factory = sqlite3.Row
            connection.execute('PRAGMA query_only=ON')
            connection.execute('BEGIN')
            client = connection.execute(
                "SELECT boot_id,extension_id,seen,CASE WHEN typeof(report)='text' "
                "AND length(CAST(report AS BLOB))<=32768 THEN report ELSE NULL END AS report "
                'FROM clients WHERE id=?', (instance,)).fetchone()
            require(client is not None, 'DEV_INSTANCE_NOT_RECENT')
            seen = client['seen']
            require(type(seen) in (int, float) and math.isfinite(seen) and 0 <= now-seen <= 90,
                    'DEV_INSTANCE_NOT_RECENT')
            require(matches(UUID, client['boot_id']) and wire.matches(client['extension_id'], '[a-p]{32}')
                    and type(client['report']) is str, 'DEBUG_NATIVE_STATE_INVALID')
            state = wire.decode(client['report'].encode('utf-8'))
            validate_report(state)
            report['instance_checked'] = True
            report['instance'] = dict(boot_id=client['boot_id'], observed_at=seen, **state)
            require(state['manifest_version'] == state['background_version'] == expected,
                    'DEBUG_VERSION_MISMATCH')
            require(state['control_version'] == CONTROL_VERSION, 'DEV_CONTROL_UPGRADE_REQUIRED')
            require(state['poe_permission'], 'DEV_POE_PERMISSION_REQUIRED')
            require(not state['business_busy'] and state['owner_state'] == 'stopped', 'DEBUG_BUSINESS_BUSY')
            session = connection.execute('SELECT expires FROM sessions WHERE client_id=?', (instance,)).fetchone()
            if session is not None:
                expires = session['expires']
                require(type(expires) in (int, float) and math.isfinite(expires)
                        and 0 <= expires <= MAX_SAFE_INTEGER, 'DEBUG_NATIVE_STATE_INVALID')
                require(expires <= now, 'DEBUG_SESSION_IN_USE')
            unresolved = connection.execute("SELECT 1 FROM commands WHERE client_id=? AND state<>'DONE' LIMIT 1",
                                            (instance,)).fetchone()
            require(unresolved is None, 'DEBUG_PREVIOUS_COMMAND_UNRESOLVED')
            require(AttachmentStore7._path_signature(path) == identity, 'DEBUG_NATIVE_STATE_CHANGED')
        report['control_ready'] = True
        video['control_code'] = 'DEBUG_CONTROL_PREFLIGHT_READY'
        # This is a diagnostic, not a substitute request/grant/cost verifier.
        # Even a fully matching client is denied until the independent cost and
        # completion admission have real implementations and verified evidence.
        report['code'] = gaps[0]
    except BridgeError as error:
        report['code'] = video['control_code'] = error.code
        video['blockers'].insert(0, error.code)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
        report.update(code='DEBUG_PREFLIGHT_LOCAL_ERROR', error_type=type(error).__name__)
        video['control_code'] = report['code']
        video['blockers'].insert(0, report['code'])
    return report
