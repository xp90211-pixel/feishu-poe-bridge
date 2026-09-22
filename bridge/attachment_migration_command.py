"""Explicit schema migration plan/apply with verified local backup.

Plan uses read-only SQLite and does not touch locks, configuration or credentials.
Apply needs an exact plan fingerprint and explicit confirmation. It never starts
a service, renews a grant, restores a backup or retries an ambiguous commit.
"""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import time
import uuid

from .attachment_migration import (DDL_SHA256, SOURCE_CATALOG, TARGET_CATALOG,
    _legacy_digest, catalog_digest, migrate_schema7, plan_schema7, require)
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical
from .domain import BridgeError
from .lock import ProcessLock

FORMAT='attachment_schema7_plan_v1'


def _database(root):
    try:
        path=Path(root).absolute()/'.local/state.sqlite3'
        identity=AttachmentStore7._path_signature(path)
        return path.resolve(strict=True),identity
    except (OSError, ValueError, TypeError, BridgeError):
        raise BridgeError('ATTACHMENT_MIGRATION_PATH_REJECTED') from None


def _connect(path, mode):
    c=sqlite3.connect(path.as_uri()+'?mode='+mode,uri=True,isolation_level=None,timeout=2)
    c.execute('PRAGMA foreign_keys=ON')
    if mode=='ro':c.execute('PRAGMA query_only=ON')
    return c


def _plan(c,path,identity):
    advisory=plan_schema7(c)
    require(AttachmentStore7._path_signature(path)==identity,'ATTACHMENT_MIGRATION_DATABASE_CHANGED')
    # Heartbeat changes are expected between a running read-only inspection and
    # an explicit stop. Every other legacy row, including quotas, stays bound.
    frozen={'format':FORMAT,'root':str(path.parent.parent),'file_identity':identity,
        'catalog_sha256':catalog_digest(c),'ddl_sha256':DDL_SHA256,
        'legacy_sha256':_legacy_digest(c,exclude_runtime_health=True)}
    return {'ok':True,'format':FORMAT,'plan_id':hashlib.sha256(canonical(frozen)).hexdigest(),
        **advisory,'requires_gateway_and_executor_stopped':True,
        'starts_service':False,'renews_authorization':False}


def migration_plan(root):
    path,identity=_database(root)
    try:
        with closing(_connect(path,'ro')) as c:
            c.execute('BEGIN')
            result=_plan(c,path,identity)
            require(c.total_changes==0,'ATTACHMENT_MIGRATION_READONLY_REQUIRED')
            return result
    except sqlite3.Error:
        raise BridgeError('ATTACHMENT_MIGRATION_INSPECTION_FAILED') from None


def _safe_directory(path):
    for component in (path,*path.parents):
        info=component.lstat()
        require(stat.S_ISDIR(info.st_mode) and not stat.S_ISLNK(info.st_mode)
            and not getattr(info,'st_file_attributes',0)&0x400,'ATTACHMENT_MIGRATION_PATH_REJECTED')


def _lock_path(path):
    _safe_directory(path.parent)
    if path.exists() or path.is_symlink():AttachmentStore7._path_signature(path)


def _write_json(path,value,*,replace=False):
    _safe_directory(path.parent)
    expected=AttachmentStore7._path_signature(path) if replace else None
    temporary=path.with_name(path.name+'.'+uuid.uuid4().hex+'.tmp') if replace else path
    # Failed partial writes remain local evidence; never replace another file.
    with temporary.open('xb') as stream:
        stream.write(canonical(value)+b'\n');stream.flush();os.fsync(stream.fileno())
    if replace:
        require(AttachmentStore7._path_signature(path)==expected,'ATTACHMENT_MIGRATION_RECEIPT_CHANGED')
        os.replace(temporary,path)


def _backup_checksum(path):
    identity=AttachmentStore7._path_signature(path)
    with path.open('rb') as stream:checksum=hashlib.file_digest(stream,'sha256').hexdigest()
    require(AttachmentStore7._path_signature(path)==identity,'ATTACHMENT_MIGRATION_BACKUP_CHANGED')
    return checksum


def _backup(path,c,folder,run_id):
    _safe_directory(folder)
    backup=folder/('schema6-'+run_id+'.sqlite3')
    with backup.open('xb'):pass
    identity=AttachmentStore7._path_signature(backup)
    original=_legacy_digest(c)
    deadline=time.monotonic()+30
    def progress(_status,_remaining,_total):
        require(time.monotonic()<deadline,'ATTACHMENT_MIGRATION_BACKUP_TIMEOUT')
    # A second read connection can back up the pre-migration snapshot while the
    # caller's BEGIN IMMEDIATE prevents concurrent writes. Backing up from the
    # same connection's open write transaction would block SQLite.
    with closing(_connect(path,'ro')) as source,closing(_connect(backup,'rw')) as destination:
        source.execute('BEGIN')
        require(catalog_digest(source)==SOURCE_CATALOG and _legacy_digest(source)==original,
            'ATTACHMENT_MIGRATION_BACKUP_SOURCE_CHANGED')
        source.backup(destination,pages=64,progress=progress,sleep=.01)
        require(destination.execute('PRAGMA quick_check').fetchall()==[('ok',)]
            and destination.execute('PRAGMA foreign_key_check').fetchone() is None
            and catalog_digest(destination)==SOURCE_CATALOG and _legacy_digest(destination)==original,
            'ATTACHMENT_MIGRATION_BACKUP_INVALID')
    require(AttachmentStore7._path_signature(backup)==identity,'ATTACHMENT_MIGRATION_BACKUP_CHANGED')
    return backup,_backup_checksum(backup),original


def _commit(c):c.commit()


def apply_migration(root,plan_id,*,confirmed=False):
    require(confirmed is True,'ATTACHMENT_MIGRATION_CONFIRMATION_REQUIRED')
    require(type(plan_id) is str and re.fullmatch('[0-9a-f]{64}',plan_id),
        'ATTACHMENT_MIGRATION_PLAN_REQUIRED')
    path,identity=_database(root)
    local=path.parent
    for name in ('gateway.lock','browser-executor.lock'):_lock_path(local/name)
    commit_started=False
    try:
        with ProcessLock(local/'gateway.lock') as gateway,ProcessLock(local/'browser-executor.lock') as executor:
            # Check again after both locks, before opening any write connection.
            require(AttachmentStore7._path_signature(path)==identity,'ATTACHMENT_MIGRATION_DATABASE_CHANGED')
            with closing(_connect(path,'rw')) as c:
                c.execute('BEGIN IMMEDIATE')
                current=_plan(c,path,identity)
                require(current['plan_id']==plan_id,'ATTACHMENT_MIGRATION_PLAN_CHANGED')
                require(current['ready'],'ATTACHMENT_MIGRATION_PENDING_WORK')
                if current['action']=='ALREADY_APPLIED':
                    c.rollback()
                    return {'ok':True,'code':'ATTACHMENT_MIGRATION_ALREADY_APPLIED','changed':False,
                        'version':7,'poe_upload_enabled':False,'service_started':False}
                folder=local/'migration-backups'
                folder.mkdir(exist_ok=True);_safe_directory(folder)
                run_id=uuid.uuid4().hex
                backup,checksum,original=_backup(path,c,folder,run_id)
                record_path=folder/('schema6-'+run_id+'.json')
                record={'format':'attachment_schema7_migration_v1','run_id':run_id,'plan_id':plan_id,
                    'phase':'BACKUP_VERIFIED','created_at':time.time(),'backup_name':backup.name,
                    'backup_sha256':checksum,'backup_bytes':backup.stat().st_size,'legacy_sha256':original,
                    'from_version':6,'to_version':7,'service_started':False,'authorization_renewed':False}
                _write_json(record_path,record)
                prepared=migrate_schema7(c,gateway_lock=gateway,executor_lock=executor)
                require(prepared['changed'] and not prepared['committed'] and _legacy_digest(c)==original,
                    'ATTACHMENT_MIGRATION_PREPARE_FAILED')
                require(_backup_checksum(backup)==checksum,'ATTACHMENT_MIGRATION_BACKUP_CHANGED')
                require(AttachmentStore7._path_signature(path)==identity,'ATTACHMENT_MIGRATION_DATABASE_CHANGED')
                commit_started=True
                _commit(c)
            with closing(_connect(path,'ro')) as check:
                check.execute('BEGIN')
                require(plan_schema7(check)['action']=='ALREADY_APPLIED'
                    and catalog_digest(check)==TARGET_CATALOG and _legacy_digest(check)==original
                    and AttachmentStore7._path_signature(path)==identity,'ATTACHMENT_MIGRATION_VERIFY_FAILED')
            _write_json(record_path,{**record,'phase':'COMMITTED','verified_at':time.time()},replace=True)
            return {'ok':True,'code':'ATTACHMENT_MIGRATION_COMMITTED','changed':True,'version':7,
                'backup':'.local/migration-backups/'+backup.name,
                'receipt':'.local/migration-backups/'+record_path.name,
                'legacy_rows_preserved':True,'poe_upload_enabled':False,'service_started':False,
                'authorization_renewed':False}
    except Exception as exc:
        # Never undo a possible commit or reapply it. The prepared receipt and
        # backup remain for a read-only review; a new plan will report schema7.
        if commit_started:raise BridgeError('ATTACHMENT_MIGRATION_RESULT_REVIEW_REQUIRED') from None
        if isinstance(exc,BridgeError):raise
        raise BridgeError('ATTACHMENT_MIGRATION_COMMAND_FAILED') from None
