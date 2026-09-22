"""Atomic metadata finalization of a verified attachment answer.

Only the completion transaction calls this module. It neither opens a file nor
deletes anything; the existing bounded cache sweep later releases terminal files.
The original task snapshot, answer, history and outbox are retained.
"""
import copy
import json

from .attachment_file_selection import _audit, _same
from .attachment_repository import require
from .attachment_transfer import canonical, sha256

AUDIT_TYPE='attachment_batch_completed'
STATE='COMPLETED'


def _expected(before, completion):
    draft, files, grant=before['draft'],before['files'],before['upload_grant']
    snapshot=json.loads(before['task']['snapshot'])
    require(draft['state']=='SEALED' and draft['id']==snapshot['draft_id']
        and grant['draft_id']==draft['id'] and grant['consumed_task_id']==before['task']['id']
        and grant['id']==snapshot['upload_grant_id'] and draft['scope']==grant['scope']==before['task']['scope'],
        'ATTACHMENT_FINALIZATION_BINDING_CHANGED')
    require(len(files)==len(snapshot['attachments']) and all(file['state']=='READY'
        and file['draft_id']==draft['id'] and file['app_id']==snapshot['app_id']
        and {k:file[k] for k in ('id','name','size','sha256','mime','source_message_id')}==expected
        for file,expected in zip(files,snapshot['attachments'])), 'ATTACHMENT_FINALIZATION_FILES_CHANGED')
    require(draft['confirm_hash'] is None and draft['confirm_expires'] is None and draft['manifest'] is not None,
        'ATTACHMENT_FINALIZATION_DRAFT_CHANGED')
    # Do not erase the frozen manifest or label a successful batch CANCELLED.
    after_draft={**draft,'state':STATE}
    after_files=[{**file,'state':STATE,'file_key':None} for file in files]
    after_grant={**grant,'revoked':1}
    record={'format':'attachment_batch_completed_v1','created_ms':completion['created_ms'],
        'completion_id':completion['completion_id'],'completion_sha256':sha256(canonical(completion)),
        'task_id':before['task']['id'],'draft_id':draft['id'],'upload_grant_id':grant['id'],
        'snapshot_sha256':sha256(canonical(snapshot)),'file_ids':[file['id'] for file in files],
        'before_draft_sha256':sha256(canonical(draft)),'before_files_sha256':sha256(canonical(files)),
        'after_draft_sha256':sha256(canonical(after_draft)),'after_files_sha256':sha256(canonical(after_files)),
        'quota_restored':False,'poe_resubmitted':False,'cache_deletion_verified':False,'server_deletion_verified':False}
    return after_draft,after_files,after_grant,record


def _rows(c,before):
    draft=c.execute('SELECT * FROM attachment_drafts WHERE id=?',(before['draft']['id'],)).fetchone()
    files=c.execute('SELECT * FROM attachment_files WHERE draft_id=? ORDER BY created,id',(before['draft']['id'],)).fetchall()
    grant=c.execute('SELECT * FROM attachment_upload_grants WHERE id=?',(before['upload_grant']['id'],)).fetchone()
    require(draft is not None and grant is not None,'ATTACHMENT_FINALIZATION_BINDING_CHANGED')
    return dict(draft),[dict(file) for file in files],dict(grant)


def check_finalized(c,before,completion):
    # The complete answer/outbox proof must still match. Later delivery state may
    # advance; finalization never sends or re-queues an outbox item.
    from .attachment_completion import _terminal
    _terminal(c,before,completion)
    expected_draft,expected_files,expected_grant,expected=_expected(before,completion)
    draft,files,grant=_rows(c,before)
    for actual,wanted in ((draft,expected_draft),(files,expected_files),(grant,expected_grant)):
        _same(actual,wanted,'ATTACHMENT_FINALIZATION_RECORD_CHANGED')
    record=_audit(c,before['task']['id'],AUDIT_TYPE,'SEALED',set(expected))
    _same(record,expected,'ATTACHMENT_FINALIZATION_RECORD_CHANGED')


def finalize_batch(c,before,completion):
    from .attachment_completion import _terminal
    require(c.in_transaction,'ATTACHMENT_FINALIZATION_TRANSACTION_REQUIRED')
    # This proof includes the original frozen route, previous four journals,
    # parameters and the atomically written answer. SUCCEEDED alone is inadequate.
    _terminal(c,before,completion,pending=True)
    expected_draft,expected_files,expected_grant,record=_expected(before,completion)
    draft,files,grant=_rows(c,before)
    for actual,wanted in ((draft,before['draft']),(files,before['files']),(grant,before['upload_grant'])):
        _same(actual,wanted,'ATTACHMENT_FINALIZATION_RECORD_CHANGED')
    require(c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
        (AUDIT_TYPE,before['task']['id'])).fetchone() is None,'ATTACHMENT_FINALIZATION_ALREADY_RECORDED')
    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
        (AUDIT_TYPE,before['task']['id'],'SEALED',canonical(record).decode(),completion['created_ms']/1000))
    c.execute('UPDATE attachment_drafts SET state=? WHERE id=?',(STATE,draft['id']))
    c.execute('UPDATE attachment_files SET state=?,file_key=NULL WHERE draft_id=?',(STATE,draft['id']))
    c.execute('UPDATE attachment_upload_grants SET revoked=1 WHERE id=?',(grant['id'],))
    check_finalized(c,before,completion)
    return copy.deepcopy(record)
