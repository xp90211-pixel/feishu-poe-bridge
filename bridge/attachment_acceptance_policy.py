"""Register an already-authorized local policy in existing schema7 explicitly.

This does not create/renew the policy file. It never resets an existing grant,
starts a service, changes a session or changes an attachment case.
"""
from pathlib import Path
import sqlite3
import time

from .attachment_migration import plan_schema7
from .attachment_migration_command import _database,_lock_path
from .attachment_repository import require
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical
from .domain import BridgeError
from .lock import ProcessLock
from .poe_text import load_text_policy
from .poe_test import fingerprint


def initialize_policy(root,*,confirmed=False):
    try:return _initialize_policy(root,confirmed=confirmed)
    except BridgeError:raise
    except (OSError,ValueError,TypeError,sqlite3.Error):
        raise BridgeError('ATTACHMENT_POLICY_INITIALIZATION_FAILED') from None


def _initialize_policy(root,*,confirmed=False):
    require(confirmed is True,'ATTACHMENT_POLICY_INITIALIZATION_CONFIRMATION_REQUIRED')
    path,_=_database(root);root=path.parent.parent
    for name in ('gateway.lock','browser-executor.lock'):_lock_path(path.parent/name)
    with ProcessLock(path.parent/'gateway.lock'),ProcessLock(path.parent/'browser-executor.lock'):
        store=AttachmentStore7(path)
        with store.transaction() as c:
            require(plan_schema7(c)['ready'],'ATTACHMENT_POLICY_INITIALIZATION_PENDING_WORK')
            rows=c.execute('SELECT * FROM principals').fetchall()
            require(len(rows)==1,'ATTACHMENT_ACCEPTANCE_OWNER_REQUIRED')
            principal=rows[0];policy,owner=load_text_policy(root,principal['app_id'])
            require(policy['scope']==principal['scope'] and all(principal[k]==owner[k] for k in ('app_id','tenant_key','user_id')),
                'ATTACHMENT_ACCEPTANCE_OWNER_REQUIRED')
            checksum=fingerprint(policy)
            row=c.execute('SELECT * FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
            changed=row is None
            if row is None:
                require(c.execute("SELECT 1 FROM review_audit WHERE object_type='attachment_policy_initialized' AND object_id=?",
                    (policy['grant_id'],)).fetchone() is None,'ATTACHMENT_POLICY_INITIALIZATION_RECORD_CHANGED')
                c.execute('INSERT INTO poe_text_grants(id,policy_hash,scope,max_messages,used) VALUES(?,?,?,?,0)',
                    (policy['grant_id'],checksum,policy['scope'],policy['max_messages']))
                c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                    ('attachment_policy_initialized',policy['grant_id'],'ABSENT',canonical({
                        'format':'attachment_policy_initialization_v1','policy_sha256':checksum,
                        'scope':policy['scope'],'max_messages':policy['max_messages'],'expires_at':policy['expires_at'],
                        'existing_grants_reset':False,'policy_file_changed':False}).decode(),time.time()))
                row=c.execute('SELECT * FROM poe_text_grants WHERE id=?',(policy['grant_id'],)).fetchone()
            require(row['policy_hash']==checksum and row['scope']==policy['scope']
                and row['max_messages']==policy['max_messages'] and 0<=row['used']<=row['max_messages'],
                'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED')
            return {'ok':True,'code':'ATTACHMENT_POLICY_INITIALIZED' if changed else 'ATTACHMENT_POLICY_ALREADY_INITIALIZED',
                'changed':changed,'max_messages':row['max_messages'],'used_messages':row['used'],
                'expires_at':policy['expires_at'],'existing_grants_reset':False,'policy_file_changed':False,
                'service_started':False,'poe_send_enabled':False}
