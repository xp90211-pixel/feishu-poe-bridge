"""Content-free local observations. Never create state or control a process."""
import json
import math
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time

from .domain import BridgeError

TASK_STATES=('QUEUED','RUNNING','SUCCEEDED','FAILED','NEEDS_REVIEW','CANCELLED','CLOSED_UNCONFIRMED')
DELIVERY_STATES=('PENDING','SENDING','SENT','DELIVERY_UNKNOWN','CLOSED_UNCONFIRMED')
DRAFT_STATES=('OPEN','BLOCKED','SEALED','CANCELLED','EXPIRED','COMPLETED')
FILE_STATES=('UNBOUND','QUEUED','DOWNLOADING','READY','FAILED','CANCELLED','EXPIRED','COMPLETED')
EXECUTORS={'local_mock':'MOCK_ONLY','browser_mock':'MOCK_ONLY','browser_poe':'POE_TEXT_TEST_ONLY',
           'browser_text':'POE_OWNER_TEXT','browser_attachment_repository_preview':'POE_ATTACHMENT_REPOSITORY_PREVIEW',
           'browser_owner_mixed':'POE_OWNER_MIXED'}
LOCAL_NAMES={'state.sqlite3','access.json','poe-text-policy.json','gateway.lock','browser-executor.lock'}


def _local_file(root, name):
    if name not in LOCAL_NAMES: raise ValueError('LOCAL_DIAGNOSTIC_PATH_INVALID')
    root=Path(root).resolve(); path=root/'.local'/name
    for candidate, directory in ((path.parent,True),(path,False)):
        try: info=candidate.lstat()
        except FileNotFoundError: return None
        if (stat.S_ISLNK(info.st_mode) or getattr(info,'st_file_attributes',0)&0x400
            or (not stat.S_ISDIR(info.st_mode) if directory else not stat.S_ISREG(info.st_mode) or info.st_nlink!=1)):
            raise ValueError('LOCAL_DIAGNOSTIC_PATH_INVALID')
    return path


def _windows_resource_users(path):
    """RmGetList observes users of a resource, not exclusive lock ownership."""
    import ctypes as c
    from ctypes import wintypes as w
    class UniqueProcess(c.Structure):
        _fields_=[('pid',w.DWORD),('started',w.FILETIME)]
    class ProcessInfo(c.Structure):
        _fields_=[('process',UniqueProcess),('app_name',w.WCHAR*256),('service_name',w.WCHAR*64),
                 ('app_type',c.c_int),('status',w.ULONG),('session',w.DWORD),('restartable',w.BOOL)]
    rm=c.WinDLL('rstrtmgr',use_last_error=True)
    rm.RmStartSession.argtypes=[c.POINTER(w.DWORD),w.DWORD,w.LPWSTR];rm.RmStartSession.restype=w.DWORD
    rm.RmRegisterResources.argtypes=[w.DWORD,w.UINT,c.POINTER(w.LPCWSTR),w.UINT,c.POINTER(UniqueProcess),w.UINT,c.POINTER(w.LPCWSTR)]
    rm.RmRegisterResources.restype=w.DWORD
    rm.RmGetList.argtypes=[w.DWORD,c.POINTER(w.UINT),c.POINTER(w.UINT),c.POINTER(ProcessInfo),c.POINTER(w.DWORD)]
    rm.RmGetList.restype=w.DWORD
    rm.RmEndSession.argtypes=[w.DWORD];rm.RmEndSession.restype=w.DWORD
    session,key=w.DWORD(),c.create_unicode_buffer(33)
    if rm.RmStartSession(c.byref(session),0,key): raise OSError('RESOURCE_QUERY_UNAVAILABLE')
    try:
        if rm.RmRegisterResources(session,1,(w.LPCWSTR*1)(str(path)),0,None,0,None):
            raise OSError('RESOURCE_QUERY_UNAVAILABLE')
        needed,count,reasons=w.UINT(),w.UINT(),w.DWORD()
        result=rm.RmGetList(session,c.byref(needed),c.byref(count),None,c.byref(reasons))
        for _ in range(2):
            if result==0: return count.value
            if result!=234 or not 1<=needed.value<=16: raise OSError('RESOURCE_QUERY_UNAVAILABLE')
            count.value=needed.value; processes=(ProcessInfo*count.value)()
            result=rm.RmGetList(session,c.byref(needed),c.byref(count),processes,c.byref(reasons))
        if result==0: return count.value
        raise OSError('RESOURCE_QUERY_UNAVAILABLE')
    finally:
        if rm.RmEndSession(session): raise OSError('RESOURCE_QUERY_UNAVAILABLE')


def resource_report(root, name, *, query=None):
    report={'state':'UNKNOWN','resource_users':None,'proves_browser_connection':False}
    try:
        if name not in ('gateway.lock','browser-executor.lock'): return report
        path=_local_file(root,name)
        if path is None: return {**report,'state':'MISSING','resource_users':0}
        if query is None and sys.platform!='win32': return {**report,'state':'UNSUPPORTED'}
        count=(query or _windows_resource_users)(path)
        if type(count) is not int or not 0<=count<=16: return report
        return {**report,'state':'IN_USE' if count else 'IDLE','resource_users':count}
    except Exception:
        # No PID, application name, image, command line or exception text.
        return report


def _counts(c,table,known):
    placeholders=','.join('?' for _ in known)
    rows=c.execute(f"SELECT CASE WHEN state IN ({placeholders}) THEN state ELSE 'UNKNOWN' END AS label,"
                   f'COUNT(*) FROM {table} GROUP BY label',known).fetchall()
    return dict(rows)


def _json_pairs(pairs):
    value={}
    for key,item in pairs:
        if key in value: raise ValueError('DUPLICATE_KEY')
        value[key]=item
    return value


def _choice(value, choices): return value if type(value) is str and value in choices else None
def _flag(value): return value if type(value) is bool else None


def _health(c):
    health={}
    if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='runtime_health'").fetchone():
        row=c.execute("SELECT CASE WHEN length(value)<=16384 THEN value ELSE NULL END FROM runtime_health WHERE key='gateway'").fetchone()
        if row and type(row[0]) is str:
            try:
                value=json.loads(row[0],object_pairs_hook=_json_pairs)
                if type(value) is dict: health=value
            except (ValueError,TypeError): pass
    stamp=health.get('heartbeat');now=time.time()
    valid=type(stamp) in (int,float) and math.isfinite(stamp) and stamp>0
    freshness=('FUTURE' if stamp>now else 'RECENT' if now-stamp<15 else 'STALE') if valid else 'UNKNOWN'
    executor=_choice(health.get('executor'),EXECUTORS)
    mode=_choice(health.get('mode'),set(EXECUTORS.values()))
    gateway=_choice(health.get('gateway'),('starting','running','stopping','stopped'))
    worker=_choice(health.get('worker'),('idle','running','failed','stopped'))
    consistent=executor is not None and mode==EXECUTORS[executor]
    entry=None
    if consistent and executor=='browser_owner_mixed':
        consistent=health.get('schema7_owner_mixed') is True
        if consistent: entry='feishu-owner-mixed'
    elif consistent and executor=='browser_text' and health.get('schema7_owner_text') is True:
        entry='feishu-schema7-text'
    elif consistent and executor=='browser_attachment_repository_preview':
        case=health.get('attachment_acceptance_case')
        if type(case) is str and re.fullmatch('[0-9a-f]{64}',case): entry='feishu-attachment-acceptance'
    upload_entry=entry in ('feishu-owner-mixed','feishu-attachment-acceptance')
    public={'heartbeat':freshness,'gateway':gateway,'worker':worker,
            'connection':_choice(health.get('connection'),('not-yet-observed','reconnecting','reconnected')),
            'executor':executor,'mode':mode,'profile_consistent':consistent,'reported_schema7_entry':entry,
            'features':{'snapshot_current':freshness=='RECENT' and gateway=='running' and worker=='running',
                'owner_text_reported':(_flag(health['owner_text_enabled']) if 'owner_text_enabled' in health
                    else executor=='browser_text') if consistent else None,
                'text_post_reported':_flag(health.get('text_post_support')),
                'web_parameters_reported':_flag(health.get('parameter_support')),
                'attachment_drafts_local_only_reported':_flag(health.get('attachment_drafts_local_only')),
                'attachment_transfer_preview_reported':_flag(health.get('attachment_transfer_preview')),
                'poe_attachment_upload_reported':_flag(health.get('poe_attachment_upload_support')),
                'poe_attachment_upload_supported_by_live_entry':upload_entry,
                'browser_file_preparation_in_live_entry':upload_entry}}
    digest=health.get('poe_policy_hash')
    return public,digest if type(digest) is str and re.fullmatch('[0-9a-f]{64}',digest) else None


def _authorization(c,root,gateway_hash):
    absent={'state':'NOT_CONFIGURED','max_messages':None,'used_messages':None,'remaining_messages':None,
            'expires_at':None,'matches_reported_gateway':None}
    try:
        access_path=_local_file(root,'access.json'); policy_path=_local_file(root,'poe-text-policy.json')
        if access_path is None or policy_path is None: return absent
        if access_path.stat().st_size>16384: raise ValueError('ACCESS_INVALID')
        access=json.loads(access_path.read_text(encoding='utf-8'),object_pairs_hook=_json_pairs)
        if type(access) is not list or len(access)!=1 or type(access[0]) is not dict: raise ValueError('ACCESS_INVALID')
        from .poe_text import load_text_policy
        from .poe_test import fingerprint
        policy,owner=load_text_policy(root,access[0].get('app_id'),allow_expired=True)
        principal=c.execute('SELECT app_id,tenant_key,user_id FROM principals WHERE scope=?',(policy['scope'],)).fetchone()
        if principal is None or tuple(principal)!=tuple(owner[k] for k in ('app_id','tenant_key','user_id')):
            raise ValueError('OWNER_INVALID')
        row=c.execute('SELECT policy_hash,scope,max_messages,used FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
        if row is None: return {**absent,'state':'UNREGISTERED'}
        if (row[0]!=fingerprint(policy) or row[1]!=policy['scope'] or type(row[2]) is not int
            or row[2]!=policy['max_messages'] or type(row[3]) is not int or not 0<=row[3]<=row[2]):
            raise ValueError('GRANT_INVALID')
        state='EXPIRED' if time.time()>=policy['expires_at'] else 'EXHAUSTED' if row[3]>=row[2] else 'ACTIVE'
        return {'state':state,'max_messages':row[2],'used_messages':row[3],
                'remaining_messages':row[2]-row[3],'expires_at':policy['expires_at'],
                'matches_reported_gateway':row[0]==gateway_hash if gateway_hash is not None else None}
    except (OSError,ValueError,TypeError,KeyError,sqlite3.Error,BridgeError):
        return {**absent,'state':'UNKNOWN'}


def database_diagnostics(path):
    c=None
    try:
        path=Path(path);root=path.absolute().parent.parent
        if path.name!='state.sqlite3': raise ValueError('STATE_PATH_INVALID')
        checked=_local_file(root,path.name)
        if checked is None: return {'present':False,'tasks':{},'deliveries':{}}
        # Windows may spell the same explicit root with its 8.3 alias.
        # _local_file has already rejected reparse points and hard links.
        if checked.resolve()!=path.resolve(): raise ValueError('STATE_PATH_INVALID')
        c=sqlite3.connect(checked.as_uri()+'?mode=ro',uri=True,timeout=2)
        c.execute('PRAGMA query_only=ON');c.execute('PRAGMA trusted_schema=OFF');c.execute('BEGIN')
        report={'present':True,'tasks':_counts(c,'tasks',TASK_STATES),'deliveries':_counts(c,'outbox',DELIVERY_STATES)}
        row=c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
        report['schema']=int(row[0]) if row and row[0] in tuple(str(i) for i in range(1,8)) else None
        report['default_entry_schema_compatible']=report['schema']==6
        gateway,gateway_hash=_health(c);report['gateway']=gateway
        report['schema_source']='STORED_VERSION_MARKER'
        report.update(worker_heartbeat_recent=gateway['heartbeat']=='RECENT',worker_failed=gateway['worker']=='failed',
                      gateway_stopped=gateway['gateway']=='stopped',reconnecting=gateway['connection']=='reconnecting')
        report['authorization']=_authorization(c,root,gateway_hash)
        report['attachments']={'drafts':None,'files':None,'expired_active_drafts':None,'preview_tables_present':0}
        for table,key,known in (('attachment_drafts','drafts',DRAFT_STATES),('attachment_files','files',FILE_STATES)):
            if c.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
                report['attachments'][key]=_counts(c,table,known)
        if report['attachments']['drafts'] is not None:
            report['attachments']['expired_active_drafts']=c.execute("SELECT COUNT(*) FROM attachment_drafts WHERE "
                "state IN ('OPEN','BLOCKED','SEALED') AND expires_at<=?",(time.time(),)).fetchone()[0]
        report['attachments']['preview_tables_present']=c.execute("SELECT COUNT(*) FROM sqlite_master WHERE type='table' "
            "AND name IN ('attachment_upload_grants','attachment_upload_jobs')").fetchone()[0]
        return report
    except (OSError,ValueError,TypeError,AttributeError,OverflowError,sqlite3.Error):
        return {'present':True,'code':'STATE_DIAGNOSTIC_FAILED'}
    finally:
        if c is not None: c.close()


def runtime_diagnostics(root,state,*,resource_query=None):
    resources={name:resource_report(root,filename,query=resource_query) for name,filename in
               (('gateway','gateway.lock'),('native_executor','browser-executor.lock'))}
    codes=[];gateway=state.get('gateway',{});executor=gateway.get('executor')
    if state.get('code'): codes.append('STATE_DIAGNOSTIC_FAILED')
    elif not state.get('present'): codes.append('STATE_NOT_CREATED')
    else:
        if state.get('schema')==7:
            if gateway.get('reported_schema7_entry') is None: codes.append('PREVIEW_SCHEMA_ONLY')
        elif state.get('schema')!=6: codes.append('STATE_SCHEMA_UNSUPPORTED')
        freshness=gateway.get('heartbeat')
        if gateway.get('gateway')=='stopped': codes.append('GATEWAY_STOPPED')
        else:
            if freshness!='RECENT': codes.append('GATEWAY_HEARTBEAT_STALE' if freshness=='STALE' else 'GATEWAY_HEARTBEAT_UNCONFIRMED')
            if gateway.get('gateway')!='running': codes.append('GATEWAY_RUNNING_UNCONFIRMED')
        if gateway.get('worker')=='failed': codes.append('GATEWAY_WORKER_FAILED')
        if resources['gateway']['state'] in ('MISSING','IDLE'): codes.append('GATEWAY_PROCESS_NOT_OBSERVED')
        elif resources['gateway']['state']!='IN_USE': codes.append('GATEWAY_PROCESS_OBSERVATION_UNKNOWN')
        if not gateway.get('profile_consistent'): codes.append('EXECUTOR_PROFILE_UNCONFIRMED')
        features=gateway.get('features',{})
        if features.get('poe_attachment_upload_reported') is True and not features.get('poe_attachment_upload_supported_by_live_entry'):
            codes.append('UNSUPPORTED_UPLOAD_REPORTED')
        if state.get('tasks',{}).get('UNKNOWN') or state.get('deliveries',{}).get('UNKNOWN'): codes.append('UNKNOWN_STATE_VALUES')
        if state.get('tasks',{}).get('NEEDS_REVIEW'): codes.append('TASK_REVIEW_REQUIRED')
        if any(state.get('deliveries',{}).get(v) for v in ('SENDING','DELIVERY_UNKNOWN')): codes.append('DELIVERY_REVIEW_REQUIRED')
        owner_entry=executor in ('browser_text','browser_owner_mixed') or gateway.get('reported_schema7_entry')=='feishu-attachment-acceptance'
        if owner_entry and state.get('authorization',{}).get('state')!='ACTIVE':
            value=state.get('authorization',{}).get('state')
            codes.append('OWNER_AUTHORIZATION_'+value if value in ('EXPIRED','EXHAUSTED') else 'OWNER_AUTHORIZATION_UNCONFIRMED')
        elif owner_entry and state.get('authorization',{}).get('matches_reported_gateway') is not True:
            codes.append('GATEWAY_AUTHORIZATION_UNCONFIRMED')
        if state.get('attachments',{}).get('expired_active_drafts'): codes.append('ATTACHMENT_CLEANUP_PENDING')
        if gateway.get('gateway')!='stopped' and executor in ('browser_mock','browser_poe','browser_text','browser_attachment_repository_preview','browser_owner_mixed'):
            observed=resources['native_executor']['state']
            codes.append('NATIVE_EXECUTOR_NOT_OBSERVED' if observed in ('MISSING','IDLE') else
                         'BROWSER_READINESS_UNVERIFIED' if observed=='IN_USE' else 'NATIVE_EXECUTOR_OBSERVATION_UNKNOWN')
    return {'read_only':True,'resources':resources,'primary_code':codes[0] if codes else 'LOCAL_RUNTIME_OBSERVED',
            'codes':codes,'end_to_end_verification':'NOT_CHECKED','snapshot_is_execution_permission':False}
