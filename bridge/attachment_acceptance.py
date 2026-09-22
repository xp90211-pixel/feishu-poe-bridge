"""Admission for one frozen synthetic attachment case; no live registration.

The adapters support one first-turn question with a registered TXT, PDF or PNG
case. This repository binds that case to the owner policy and consumes it in the same
transaction as the original task. It never creates or renews authorization.
"""
import copy
import json
import math
from pathlib import Path
import re
import time

from .attachment_repository import AttachmentJobRepository, object_json, require, submission_savepoint
from .attachment_store import AttachmentStore7
from .attachment_transfer import canonical,sha256
from .domain import BridgeError
from .attachment_formats import TXT, PDF, PNG, profile_info
from .feishu_files import BATCH_LIMIT,FILE_COUNT,FILE_LIMIT,check_name
from .poe_test import BOT,ENTRY,fingerprint
from .poe_text import text_valid

FORMAT='attachment_synthetic_acceptance_v1'
PDF_FORMAT='attachment_synthetic_pdf_acceptance_v1'
PNG_FORMAT='attachment_synthetic_png_acceptance_v1'
AUDIT_TYPE='attachment_synthetic_case'
FIELDS={'format','case_id','scope','grant_id','policy_sha256','bot_id','entry_url',
    'created_at','expires_at','max_questions','purpose','question','files','synthetic','stop_on_unknown'}
SPEC_FIELDS={'format','bot_id','entry_url','max_questions','purpose','question','files','synthetic','stop_on_unknown'}
HEX32=re.compile('[0-9a-f]{32}\\Z')
HEX64=re.compile('[0-9a-f]{64}\\Z')


def case_profile(case):
    return {FORMAT:TXT,PDF_FORMAT:PDF,PNG_FORMAT:PNG}[case['format']]


def validate_case_spec(spec):
    """Validate immutable business fields before any grant or runtime exists.

    This checks declared metadata only. It does not read files, authorize a user,
    inspect Chrome, create a case or establish original-byte/upload evidence.
    """
    require(type(spec) is dict and set(spec)==SPEC_FIELDS
        and spec['format'] in (FORMAT, PDF_FORMAT, PNG_FORMAT)
        and spec['synthetic'] is True and spec['stop_on_unknown'] is True
        and type(spec['max_questions']) is int and spec['max_questions']==1
        and spec['bot_id']==BOT and spec['entry_url']==ENTRY, 'ATTACHMENT_CASE_SPEC_INVALID')
    require(text_valid(spec['purpose'],256), 'ATTACHMENT_CASE_PURPOSE_INVALID')
    require(text_valid(spec['question'],2000), 'ATTACHMENT_CASE_QUESTION_INVALID')
    require(type(spec['files']) is list and 1<=len(spec['files'])<=FILE_COUNT,
        'ATTACHMENT_CASE_FILES_INVALID')
    profile=case_profile(spec)
    require(profile==TXT or len(spec['files'])==1, 'ATTACHMENT_CASE_FILES_INVALID')
    names=set();size=0
    for file in spec['files']:
        require(type(file) is dict and set(file)=={'name','size','sha256','mime'}
            and type(file['size']) is int and 0<file['size']<=FILE_LIMIT and file['mime']==profile_info(profile)[0]
            and type(file['sha256']) is str and HEX64.fullmatch(file['sha256']),
            'ATTACHMENT_CASE_FILES_INVALID')
        check_name(file['name'],profile=profile)
        require(file['name'] not in names, 'ATTACHMENT_CASE_FILES_INVALID')
        names.add(file['name']);size+=file['size']
    require(size<=BATCH_LIMIT, 'ATTACHMENT_CASE_FILES_INVALID')
    return {'ok':True,'code':'ATTACHMENT_CASE_SPEC_VALID','read_only':True,
        'file_profile':profile,'file_count':len(spec['files']),'total_bytes':size,
        'spec_sha256':sha256(canonical(spec)),'authorization_created':False,
        'gateway_started':False,'file_bytes_verified':False,'poe_send_enabled':False}


def load_case(root, *, allow_expired=False):
    try:
        path=Path(root).absolute()/'.local/attachment-acceptance.json'
        identity=AttachmentStore7._path_signature(path)
        with path.open('rb') as stream:raw=stream.read(8193)
        require(len(raw)<=8192 and AttachmentStore7._path_signature(path)==identity,
            'ATTACHMENT_ACCEPTANCE_CASE_INVALID')
        def unique(pairs):
            result={}
            for key,value in pairs:
                require(key not in result,'ATTACHMENT_ACCEPTANCE_CASE_INVALID');result[key]=value
            return result
        case=json.loads(raw.decode('utf-8'),object_pairs_hook=unique)
        require(type(case) is dict and set(case)==FIELDS
            and all(type(case[k]) is str and HEX32.fullmatch(case[k]) for k in ('case_id','grant_id'))
            and all(type(case[k]) is str and HEX64.fullmatch(case[k]) for k in ('scope','policy_sha256')),
            'ATTACHMENT_ACCEPTANCE_CASE_INVALID')
        validate_case_spec({key:case[key] for key in SPEC_FIELDS})
        now=time.time()
        require(all(type(case[k]) in (int,float) and math.isfinite(case[k]) for k in ('created_at','expires_at'))
            and 0<case['created_at']<=now+5
            and case['created_at']<case['expires_at']<=case['created_at']+3600
            and (now<case['expires_at'] or allow_expired is True),
            'ATTACHMENT_ACCEPTANCE_CASE_EXPIRED')
        return case,sha256(canonical(case))
    except BridgeError as exc:
        if exc.code.startswith('ATTACHMENT_ACCEPTANCE_'):raise
        raise BridgeError('ATTACHMENT_ACCEPTANCE_CASE_INVALID') from None
    except (OSError,ValueError,TypeError,KeyError,UnicodeError,RecursionError):
        raise BridgeError('ATTACHMENT_ACCEPTANCE_CASE_INVALID') from None


class AttachmentAcceptanceRepository(AttachmentJobRepository):
    def __init__(self,store,drafts):
        super().__init__(store,drafts)
        self.case,self.case_sha256=load_case(self.root)
        require(drafts.profile == case_profile(self.case), 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')

    def _context(self,c):
        result=super()._context(c)
        health,policy,_,_=result
        case,checksum=load_case(self.root)
        require(checksum==self.case_sha256 and canonical(case)==canonical(self.case),
            'ATTACHMENT_ACCEPTANCE_CASE_CHANGED')
        require(case['scope']==policy['scope'] and case['grant_id']==policy['grant_id']
            and case['policy_sha256']==fingerprint(policy) and case['expires_at']<=policy['expires_at']
            and case['created_at']>=policy['created_at'], 'ATTACHMENT_ACCEPTANCE_POLICY_CHANGED')
        require(health.get('attachment_acceptance_case')==checksum,
            'ATTACHMENT_ACCEPTANCE_GATEWAY_REQUIRED')
        return result

    def _sealed(self,c,draft_id,policy,**kwargs):
        batch,session=super()._sealed(c,draft_id,policy,**kwargs)
        if kwargs.get('current'):
            require(self._case_record(c) is None,'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED')
        require(session['chat_url'] is None and json.loads(session['history'])==[],
            'ATTACHMENT_FIRST_TURN_REQUIRED')
        manifest=batch.manifest
        require(batch.profile == case_profile(self.case), 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
        files=[{k:f[k] for k in ('name','size','sha256','mime')} for f in manifest['files']]
        require(manifest['question']==self.case['question'] and files==self.case['files'],
            'ATTACHMENT_SYNTHETIC_CASE_MISMATCH')
        return batch,session

    def _case_record(self,c):
        rows=c.execute('SELECT * FROM review_audit WHERE object_type=? AND object_id=?',
            (AUDIT_TYPE,self.case['case_id'])).fetchall()
        require(len(rows)<=1,'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
        if not rows:return None
        record=object_json(rows[0]['decision'],'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
        require(rows[0]['previous_state']=='UNUSED' and set(record)=={
            'format','case_sha256','task_id','source_message_id','upload_grant_id','request_sha256','snapshot_sha256'}
            and record['format']==self.case['format'] and record['case_sha256']==self.case_sha256,
            'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
        return record

    def enqueue_in_transaction(self,c,msg,upload_grant_id):
        self.require_transaction(c)
        with submission_savepoint(c):
            self._context(c)
            record=self._case_record(c)
            if record is not None:
                require(record['source_message_id']==msg.message_id and record['upload_grant_id']==upload_grant_id,
                    'ATTACHMENT_ACCEPTANCE_CASE_CONSUMED')
            result=super().enqueue_in_transaction(c,msg,upload_grant_id)
            task=c.execute('SELECT snapshot FROM tasks WHERE id=?',(result['task_id'],)).fetchone()
            job=c.execute('SELECT request_sha256 FROM attachment_upload_jobs WHERE task_id=?',(result['task_id'],)).fetchone()
            expected={'format':self.case['format'],'case_sha256':self.case_sha256,'task_id':result['task_id'],
                'source_message_id':msg.message_id,'upload_grant_id':upload_grant_id,
                'request_sha256':job[0],'snapshot_sha256':sha256(canonical(json.loads(task[0])))}
            if record is None:
                # Do not adopt an existing task created through another entry.
                require(not result.get('duplicate'),'ATTACHMENT_ACCEPTANCE_RECORD_REQUIRED')
                c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                    (AUDIT_TYPE,self.case['case_id'],'UNUSED',canonical(expected).decode(),time.time()))
            else:require(canonical(record)==canonical(expected),'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
            require(canonical(self._case_record(c))==canonical(expected),'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
            return copy.deepcopy(result)

    def _job(self,c,task_id):
        rows=super()._job(c,task_id)
        record=self._case_record(c)
        require(record is not None and record['task_id']==task_id
            and record['snapshot_sha256']==rows[4]['snapshot_sha256']
            and record['request_sha256']==rows[4]['request_sha256']
            and record['upload_grant_id']==rows[2]['id'], 'ATTACHMENT_ACCEPTANCE_RECORD_CHANGED')
        return rows
