"""Read-only fixed video target, control and source checks.

The fixed control-6 command is registered separately. This module does not
advertise video autostart. No control or business writes occur here.
The production cost verifier remains unavailable.
"""
from contextlib import closing
import json
import math
from pathlib import Path
import sqlite3
import time

from .attachment_store import AttachmentStore7
from .domain import Scope
from .poe_video_native import HEALTH_FORMAT, HEALTH_KEY, HEALTH_TTL_SECONDS
from .poe_video_records import canonical, digest, require
from .poe_video_request import CAPABILITY, ENTRY_URL
from . import poe_video_service as service
from .poe_video_storage import VideoRecords
from . import poe_video_wire as wire

ACTION = 'connect-owner-video'
STARTED_CODE = 'POE_VIDEO_START_ACCEPTED'
CONTROL_VERSION = 6
PARAMS = {'url', 'intake_id', 'plan_sha256', 'target'}
SOURCE_FILES = {'extension/manifest.json', 'extension/background.js', 'bridge/native_host.py',
                'bridge/poe_video_native.py', 'bridge/poe_video_runtime.py'}


def validate_video_target(params):
    wire.shape(params, PARAMS, 'POE_VIDEO_START_PARAMS_INVALID')
    require(params['url'] == ENTRY_URL and wire.matches(params['intake_id'], '[0-9a-f]{32}')
            and wire.matches(params['plan_sha256'], '[0-9a-f]{64}'), 'POE_VIDEO_START_PARAMS_INVALID')
    wire.shape(params['target'], set(wire.VideoNativeTarget.__dataclass_fields__), 'POE_VIDEO_START_PARAMS_INVALID')
    target = wire.VideoNativeTarget(**params['target']); wire.target_data(target)
    wire.encode(params)
    return target


def source_state(root):
    from .extension_debug import source_hashes
    sources = source_hashes(root)
    require(SOURCE_FILES <= set(sources), 'POE_VIDEO_START_SOURCE_MISSING')
    # Hash the same source set as project regression, including tests. This is
    # content binding, not proof that a full regression or deployment passed.
    version = json.loads((root / 'extension/manifest.json').read_text(encoding='utf-8'))['version']
    require(wire.matches(version, r'\d{1,3}(?:\.\d{1,3}){2}'), 'POE_VIDEO_START_SOURCE_INVALID')
    return digest(sources), version


def registered_params(root, command_id, instance):
    """Read the server-recorded target; a Native frame cannot supply it."""
    require(wire.matches(command_id,wire.UUID) and wire.matches(instance,wire.UUID), 'POE_VIDEO_START_COMMAND_INVALID')
    path = Path(root).absolute() / '.local/extension-dev/control.sqlite3'
    identity = AttachmentStore7._path_signature(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        c.row_factory = sqlite3.Row; c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        row = c.execute("SELECT client_id,action,CASE WHEN typeof(params)='text' AND length(CAST(params AS BLOB))<=32768 "
                        'THEN params ELSE NULL END AS params FROM commands WHERE id=?',(command_id,)).fetchone()
        require(row is not None and row['client_id']==instance and row['action']==ACTION
                and type(row['params']) is str,'POE_VIDEO_START_COMMAND_CHANGED')
        params = wire.decode(row['params'].encode('utf-8')); target = validate_video_target(params)
        require(target.command_id==command_id and target.browser_instance==instance,'POE_VIDEO_START_COMMAND_CHANGED')
        require(AttachmentStore7._path_signature(path)==identity,'POE_VIDEO_START_CONTROL_CHANGED')
        return params


def owner_store(root):
    store = AttachmentStore7(Path(root).absolute() / '.local/state.sqlite3')
    with closing(store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        owners = c.execute('SELECT app_id,tenant_key,user_id,chat_id FROM principals LIMIT 2').fetchall()
        require(len(owners)==1, 'POE_VIDEO_START_OWNER_CHANGED')
        owner = Scope(*tuple(owners[0])); VideoRecords(store,owner).validate(c)
    return store,owner


def _video_report(value):
    # Video requires its exact capability version, not merely a newer number.
    wire.shape(value, {'manifest_version','background_version','control_version','poe_permission',
                      'business_busy','owner_state','owner_code'}, 'POE_VIDEO_START_CLIENT_INVALID')
    require(type(value['control_version']) is int and value['control_version'] == CONTROL_VERSION,
            'POE_VIDEO_START_CONTROL_UPGRADE_REQUIRED')
    require(all(wire.matches(value[k], r'\d{1,3}(?:\.\d{1,3}){2}') for k in ('manifest_version','background_version'))
            and type(value['poe_permission']) is bool and type(value['business_busy']) is bool
            and value['owner_state'] in ('stopped','connecting','ready','executing','completed','failed')
            and wire.matches(value['owner_code'], '[A-Z][A-Z0-9_]{0,63}'), 'POE_VIDEO_START_CLIENT_INVALID')


def _read_control(root, params, *, phase, now, version):
    target = validate_video_target(params)
    path = root / '.local/extension-dev/control.sqlite3'
    identity = AttachmentStore7._path_signature(path)
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=3)) as c:
        c.row_factory = sqlite3.Row; c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        row = c.execute("SELECT id,extension_id,boot_id,seen,CASE WHEN typeof(report)='text' "
                        "AND length(CAST(report AS BLOB))<=32768 THEN report ELSE NULL END AS report "
                        'FROM clients WHERE id=?',(target.browser_instance,)).fetchone()
        require(row is not None and row['extension_id'] == target.extension_id
                and wire.matches(row['boot_id'], wire.UUID), 'POE_VIDEO_START_CLIENT_CHANGED')
        seen = row['seen']
        require(type(seen) in (int,float) and 0 <= now-seen <= 90, 'POE_VIDEO_START_CLIENT_STALE')
        require(type(row['report']) is str,'POE_VIDEO_START_CLIENT_INVALID')
        report = wire.decode(row['report'].encode('utf-8')); _video_report(report)
        require(report['poe_permission'] is True and report['manifest_version'] == report['background_version'] == version,
                'POE_VIDEO_START_EXTENSION_CHANGED')
        session = c.execute('SELECT expires FROM sessions WHERE client_id=?',(target.browser_instance,)).fetchone()
        if phase != 'active':
            require(session is not None and type(session['expires']) in (int,float)
                    and math.isfinite(session['expires']) and session['expires'] > now,
                    'POE_VIDEO_START_CONTROL_SESSION_REQUIRED')
        command = c.execute("SELECT id,client_id,boot_id,action,deadline,state,typeof(result) AS result_type,CASE WHEN typeof(params)='text' "
            "AND length(CAST(params AS BLOB))<=32768 THEN params ELSE NULL END AS params,"
            "CASE WHEN typeof(result)='text' AND length(CAST(result AS BLOB))<=256 THEN result ELSE NULL END AS result "
            'FROM commands WHERE id=?',(target.command_id,)).fetchone()
        if phase == 'enqueue':
            require(report['business_busy'] is False and report['owner_state']=='stopped', 'POE_VIDEO_START_CLIENT_BUSY')
            require(command is None, 'POE_VIDEO_START_ALREADY_RECORDED')
            require(c.execute("SELECT 1 FROM commands WHERE client_id=? AND state<>'DONE' LIMIT 1",
                              (target.browser_instance,)).fetchone() is None, 'POE_VIDEO_START_PREVIOUS_COMMAND_UNRESOLVED')
            rows = c.execute("SELECT CASE WHEN typeof(params)='text' AND length(CAST(params AS BLOB))<=32768 "
                             'THEN params ELSE NULL END AS params FROM commands WHERE action=? ORDER BY rowid LIMIT 1025',(ACTION,)).fetchall()
            require(len(rows) <= 1024, 'POE_VIDEO_START_HISTORY_LIMIT')
            for previous in rows:
                require(type(previous['params']) is str,'POE_VIDEO_START_HISTORY_INVALID')
                original = validate_video_target(wire.decode(previous['params'].encode('utf-8')))
                require(original.task_id != target.task_id, 'POE_VIDEO_START_TASK_ALREADY_RECORDED')
            deadline = session['expires']
        else:
            require(command is not None and command['client_id']==target.browser_instance
                    and command['boot_id']==row['boot_id'] and command['action']==ACTION
                    and type(command['params']) is str
                    and canonical(wire.decode(command['params'].encode('utf-8'))) == canonical(params),
                    'POE_VIDEO_START_COMMAND_CHANGED')
            deadline = command['deadline']
            require(type(deadline) in (int,float) and 0 < deadline < float('inf'), 'POE_VIDEO_START_COMMAND_CHANGED')
            if phase == 'queued':
                require(report['business_busy'] is False and report['owner_state']=='stopped', 'POE_VIDEO_START_CLIENT_BUSY')
                require(command['state']=='QUEUED' and command['result_type']=='null' and command['result'] is None and now < deadline,
                        'POE_VIDEO_START_COMMAND_NOT_QUEUED')
            elif phase == 'dispatch':
                require(command['state']=='DISPATCHED' and command['result_type']=='null' and command['result'] is None and now < deadline,
                        'POE_VIDEO_START_COMMAND_NOT_DISPATCHED')
            elif command['state']=='DONE':
                require(type(command['result']) is str,'POE_VIDEO_START_COMMAND_UNCONFIRMED')
                ack = wire.decode(command['result'].encode('utf-8'))
                require(type(ack.get('ok')) is bool and ack == {'ok':True,'code':STARTED_CODE},
                        'POE_VIDEO_START_COMMAND_UNCONFIRMED')
            else:
                require(command['state']=='DISPATCHED' and command['result_type']=='null' and command['result'] is None and now < deadline,
                        'POE_VIDEO_START_COMMAND_UNCONFIRMED')
        require(AttachmentStore7._path_signature(path)==identity, 'POE_VIDEO_START_CONTROL_CHANGED')
        return {'boot_id':row['boot_id'],'command_deadline':deadline}


def inspect_video_start(root, params, *, phase='enqueue', origin=None, clock=None):
    """A trusted caller selects the phase; payload flags cannot select it.

    Enqueue/queued/dispatch require an unclaimed original task and a live development
    session. After a successful dispatch ACK, that maintenance session may end;
    ongoing video work still obeys its original grant and Native lease.
    """
    require(phase in ('enqueue','queued','dispatch','active'), 'POE_VIDEO_START_PHASE_INVALID')
    params = wire.decode(wire.encode(params)); target = validate_video_target(params)
    if origin is not None:
        require(origin == 'chrome-extension://'+target.extension_id+'/', 'POE_VIDEO_START_ORIGIN_CHANGED')
    require(clock is None or callable(clock),'POE_VIDEO_CLOCK_INVALID')
    clock = time.time if clock is None else clock
    root = Path(root).absolute(); now = service._now(clock)
    checksum, version = source_state(root)
    require(checksum == target.source_sha256, 'POE_VIDEO_START_SOURCE_CHANGED')
    control = _read_control(root, params, phase=phase, now=now, version=version)
    store,owner = owner_store(root)
    with closing(store._open('ro')) as c:
        c.execute('PRAGMA query_only=ON'); c.execute('BEGIN')
        records = VideoRecords(store,owner)
        plan = records.require_intake(c,params['intake_id'])
        require(plan['state']=='CONSUMED' and plan['plan_sha256']==params['plan_sha256']
                and all(getattr(target,k)==plan[k] for k in ('task_id','request_sha256','grant_id','case_id')),
                'POE_VIDEO_START_INTAKE_CHANGED')
        job = records.require_job(c,target.task_id)
        task = c.execute('SELECT * FROM tasks WHERE id=?',(target.task_id,)).fetchone()
        execution = records.find(c,'execution',task_id=target.task_id)
        pending = c.execute("SELECT id FROM tasks WHERE state IN ('QUEUED','RUNNING','NEEDS_REVIEW')").fetchall()
        require(len(pending)==1 and pending[0]['id']==target.task_id, 'POE_VIDEO_START_OTHER_WORK')
        if phase in ('enqueue','queued','dispatch'):
            require(task['state']==job['phase']=='QUEUED' and task['lease'] is None and task['lease_until'] is None
                    and execution is None, 'POE_VIDEO_START_RECONNECT_REJECTED')
        else:
            require(task['state']=='RUNNING' and execution is not None and execution['lease_token']==task['lease']
                    and task['lease_until']==execution['observe_until'] and now < execution['observe_until']
                    and execution['request_sha256']==target.request_sha256
                    and ((execution['phase']=='CLAIMED' and execution['tab_id'] is execution['document_id'] is None)
                         or execution['tab_id']==target.tab_id and execution['document_id']==target.document_id),
                    'POE_VIDEO_START_EXECUTION_CHANGED')
        grant = records.find(c,'grant',id=target.grant_id)
        service.require_current_grant(grant,job['request'],now=now,unused=False)
        service.require_video_cost_bound(job['request'],grant,now=now)
        row = c.execute("SELECT CASE WHEN typeof(value)='text' AND length(CAST(value AS BLOB))<=8192 "
                        'THEN value ELSE NULL END FROM runtime_health WHERE key=?',(HEALTH_KEY,)).fetchone()
        require(row is not None and type(row[0]) is str, 'POE_VIDEO_START_GATEWAY_REQUIRED')
        health = wire.decode(row[0].encode('utf-8'))
        expected = {**wire.target_data(target),'format':HEALTH_FORMAT,'scope':owner.key(),
                    'mode':service.MODE,'capability':CAPABILITY,'connected':True,'state':'RUNNING'}
        wire.shape(health,set(expected)|{'updated_at_ms'},'POE_VIDEO_START_GATEWAY_CHANGED')
        require(all(type(health[k]) is type(v) and health[k]==v for k,v in expected.items()), 'POE_VIDEO_START_GATEWAY_CHANGED')
        updated = health['updated_at_ms']
        require(type(updated) is int and 0 <= updated <= now*1000 and now-updated/1000 < HEALTH_TTL_SECONDS,
                'POE_VIDEO_START_GATEWAY_STALE')
        require(now >= job['updated'], 'POE_VIDEO_CLOCK_REGRESSED')
    require(source_state(root)==(checksum,version), 'POE_VIDEO_START_SOURCE_CHANGED')
    final_now = service._now(clock)
    require(now <= final_now < grant['expires'] and final_now-updated/1000 < HEALTH_TTL_SECONDS,
            'POE_VIDEO_START_EXPIRED')
    if phase in ('enqueue','queued','dispatch'):
        require(final_now < control['command_deadline'],'POE_VIDEO_START_EXPIRED')
    return {'ok':True,'code':'POE_VIDEO_START_SOURCE_READY','read_only':True,'target':wire.target_data(target),
            'scope':owner.key(),'source_version':version,'grant_expires':grant['expires'],**control,
            'task_claimed':False,'video_submission_allowed':False,'automatic_start_verified':False}
