"""Read existing Native control observations without taking a development lease."""
import json
import math
from pathlib import Path
import re
import sqlite3
import stat
import time

from .diagnostics import _json_pairs
from .domain import BridgeError
from .extension_dev import UUID, matches, validate_report

VERSION=re.compile(r'[0-9]{1,3}(?:\.[0-9]{1,3}){2}')
MAX_CLIENTS=32
MAX_SESSIONS=128
MAX_UNRESOLVED=256
COMMAND_STATES=('QUEUED','DISPATCHED','RELOAD_REQUESTED')


def _file(root, parts):
    """Only fixed project paths, with no linked files or intermediate directories."""
    path=root
    for index,part in enumerate(parts):
        path=path/part
        try:info=path.lstat()
        except FileNotFoundError:return None
        directory=index<len(parts)-1
        if (stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else
                not stat.S_ISREG(info.st_mode) or info.st_nlink!=1)):
            raise ValueError('DIAGNOSTIC_PATH_INVALID')
    return path


def _json(value, limit):
    if type(value) is not str or len(value)>limit:raise ValueError('DIAGNOSTIC_JSON_INVALID')
    return json.loads(value,object_pairs_hook=_json_pairs)


def _source_version(root):
    try:
        path=_file(root,('extension','manifest.json'))
        if path is None:return None
        with path.open('rb') as source:raw=source.read(16385)
        if len(raw)>16384:return None
        value=_json(raw.decode('utf-8'),16384)
        version=value.get('version') if type(value) is dict else None
        return version if matches(VERSION,version) else None
    except (OSError,ValueError,TypeError,RecursionError):return None


def _timestamp(value):
    return type(value) in (int,float) and math.isfinite(value) and value>0


def _client(row, source, now):
    seen=row['seen']
    valid_stamp=_timestamp(seen)
    age=now-seen if valid_stamp else None
    heartbeat=('FUTURE' if age < -5 else 'RECENT' if age<=90 else 'STALE') if valid_stamp else 'UNKNOWN'
    result=dict(heartbeat=heartbeat,age_seconds=round(max(0,age),1) if valid_stamp else None,
                report_valid=False,manifest_version=None,background_version=None,control_version=None,
                source_version_matches=None,poe_permission=None,business_busy=None,owner_state=None)
    try:
        if not (matches(UUID,row['id']) and matches(UUID,row['boot_id'])
                and type(row['extension_id']) is str and re.fullmatch('[a-p]{32}',row['extension_id'])):
            return result
        value=_json(row['report'],2048)
        validate_report(value)
        if not all(matches(VERSION,value[key]) for key in ('manifest_version','background_version')):
            return result
        result.update({key:value[key] for key in ('manifest_version','background_version','control_version',
                                                  'poe_permission','business_busy','owner_state')})
        result.update(report_valid=True,source_version_matches=(
            value['manifest_version']==value['background_version']==source if source is not None else None))
    except (ValueError,TypeError,KeyError,RecursionError,BridgeError):pass
    return result


def _tables(connection):
    required={'clients':{'id','extension_id','boot_id','report','seen'},
              'sessions':{'client_id','expires'},'commands':{'client_id','state'}}
    for table,columns in required.items():
        row=connection.execute("SELECT type FROM sqlite_master WHERE name=?",(table,)).fetchone()
        if row is None or row[0]!='table':raise ValueError('DIAGNOSTIC_SCHEMA_INVALID')
        actual={r[1] for r in connection.execute('PRAGMA table_info('+table+')')}
        if not columns<=actual:raise ValueError('DIAGNOSTIC_SCHEMA_INVALID')


def extension_control_report(root):
    """This snapshot neither identifies the original Chrome nor permits execution.

    SQLite mode=ro and query_only prevent application writes. No DevStore helper
    is called: its status path initializes tables and takes a write transaction.
    Do not use immutable: the Native host can update this database concurrently.
    """
    root=Path(root).resolve()
    source=_source_version(root)
    result=dict(read_only=True,present=None,catalog_scope='ALL_RECORDED_INSTANCES',
                source_version=source,client_count=None,clients=None,
                heartbeat_counts=None,session_counts=None,unresolved_command_counts=None,
                original_chrome_identified=False,snapshot_is_execution_permission=False,
                end_to_end_verification='NOT_CHECKED',code='EXTENSION_CONTROL_UNAVAILABLE',
                codes=['EXTENSION_CONTROL_UNAVAILABLE'])
    connection=None
    try:
        path=_file(root,('.local','extension-dev','control.sqlite3'))
        if path is None:
            return {**result,'present':False,'code':'EXTENSION_CONTROL_NOT_CONFIGURED',
                    'codes':['EXTENSION_CONTROL_NOT_CONFIGURED']}
        result['present']=True
        for suffix in ('-wal','-shm','-journal'):
            _file(root,('.local','extension-dev','control.sqlite3'+suffix))
        connection=sqlite3.connect(path.as_uri()+'?mode=ro',uri=True,timeout=2)
        connection.row_factory=sqlite3.Row
        connection.execute('PRAGMA query_only=ON')
        connection.execute('PRAGMA trusted_schema=OFF')
        connection.execute('BEGIN')
        _tables(connection)
        rows=connection.execute('''SELECT
            CASE WHEN length(id)<=36 THEN id END AS id,
            CASE WHEN length(extension_id)<=32 THEN extension_id END AS extension_id,
            CASE WHEN length(boot_id)<=36 THEN boot_id END AS boot_id,
            CASE WHEN length(report)<=2048 THEN report END AS report,
            CASE WHEN typeof(seen) IN ('integer','real') THEN seen END AS seen
            FROM clients ORDER BY id LIMIT ?''',(MAX_CLIENTS+1,)).fetchall()
        sessions=connection.execute('''SELECT CASE WHEN length(client_id)<=36 THEN client_id END AS client_id,
            CASE WHEN typeof(expires) IN ('integer','real') THEN expires END AS expires
            FROM sessions LIMIT ?''',(MAX_SESSIONS+1,)).fetchall()
        commands=connection.execute("""SELECT CASE WHEN length(client_id)<=36 THEN client_id END AS client_id,
            CASE WHEN state IN ('QUEUED','DISPATCHED','RELOAD_REQUESTED')
            THEN state ELSE 'UNKNOWN' END AS state FROM commands
            WHERE state IS NULL OR state<>'DONE' LIMIT ?""",(MAX_UNRESOLVED+1,)).fetchall()
        if len(rows)>MAX_CLIENTS or len(sessions)>MAX_SESSIONS or len(commands)>MAX_UNRESOLVED:
            return {**result,'code':'EXTENSION_CONTROL_LIMIT_EXCEEDED','codes':['EXTENSION_CONTROL_LIMIT_EXCEEDED']}
        now=time.time()
        clients=[_client(row,source,now) for row in rows]
        heartbeat={key:sum(client['heartbeat']==key for client in clients) for key in ('RECENT','STALE','FUTURE','UNKNOWN')}
        session_states=[]
        for row in sessions:
            key=('ACTIVE' if row['expires']>now else 'EXPIRED') if (
                matches(UUID,row['client_id']) and _timestamp(row['expires'])) else 'UNKNOWN'
            session_states.append((row['client_id'],key))
        def count_sessions(identity=None):
            return {key:sum(state==key and (identity is None or client==identity) for client,state in session_states)
                    for key in ('ACTIVE','EXPIRED','UNKNOWN')}
        def count_commands(identity=None):
            return {key:sum(row['state']==key and (identity is None or row['client_id']==identity) for row in commands)
                    for key in (*COMMAND_STATES,'UNKNOWN')}
        session_counts=count_sessions()
        command_counts=count_commands()
        for row,client in zip(rows,clients):
            valid_id=matches(UUID,row['id'])
            client.update(session_counts=count_sessions(row['id']) if valid_id else None,
                          unresolved_command_counts=count_commands(row['id']) if valid_id else None)
        fresh=[client for client in clients if client['heartbeat']=='RECENT' and client['report_valid']]
        codes=[]
        if any(not client['report_valid'] for client in clients):codes.append('EXTENSION_REPORT_UNCONFIRMED')
        identities={row['id'] for row in rows if matches(UUID,row['id'])}
        if (any(identity not in identities for identity,_ in session_states)
            or any(row['client_id'] not in identities for row in commands)):
            codes.append('EXTENSION_CONTROL_REFERENCES_UNCONFIRMED')
        if source is None:codes.append('EXTENSION_SOURCE_VERSION_UNCONFIRMED')
        if not clients:codes.append('EXTENSION_CONTROL_EMPTY')
        elif not fresh:
            codes.append('EXTENSION_HEARTBEAT_STALE' if heartbeat['STALE']==len(clients)
                         else 'EXTENSION_HEARTBEAT_UNCONFIRMED')
        if heartbeat['FUTURE'] or heartbeat['UNKNOWN']:codes.append('EXTENSION_HEARTBEAT_UNCONFIRMED')
        if len(clients)>1:codes.append('EXTENSION_CONTROL_MULTIPLE_INSTANCES')
        if any(client['source_version_matches'] is False for client in fresh):codes.append('EXTENSION_LOADED_VERSION_MISMATCH')
        if any(not client['poe_permission'] for client in fresh):codes.append('EXTENSION_POE_PERMISSION_NOT_OBSERVED')
        if any(client['business_busy'] or client['owner_state']!='stopped' for client in fresh):codes.append('EXTENSION_BUSINESS_ACTIVE')
        if session_counts['ACTIVE']:codes.append('EXTENSION_DEV_SESSION_ACTIVE')
        if session_counts['UNKNOWN']:codes.append('EXTENSION_DEV_SESSION_UNCONFIRMED')
        if commands:codes.append('EXTENSION_COMMAND_REVIEW_REQUIRED')
        codes=list(dict.fromkeys(codes))
        result.update(client_count=len(clients),clients=clients,heartbeat_counts=heartbeat,
                      session_counts=session_counts,unresolved_command_counts=command_counts,
                      code=codes[0] if codes else 'EXTENSION_CONTROL_OBSERVED',codes=codes)
        return result
    except (OSError,ValueError,TypeError,OverflowError,RecursionError,sqlite3.Error):return result
    finally:
        if connection is not None:connection.close()
