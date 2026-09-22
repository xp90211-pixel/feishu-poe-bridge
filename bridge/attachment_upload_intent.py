"""Inactive pre-upload intent journal and process-locked session.

Only the explicitly constructed preview session can record an intent. No live
Native verb, browser action or send permission is added. Returning a receipt
means its transaction committed, not that Poe received or stored a file.
"""
import copy
import json
import re
import time
import uuid

from .attachment_host_session import AttachmentHostSession
from .attachment_repository import require, hex_id, milliseconds
from .attachment_transfer import canonical, sha256, CHUNK_BYTES, TRANSFER_TTL_MS
from .attachment_formats import profile_info
from .domain import BridgeError

PHASE = 'UPLOAD_INTENT'
EXECUTION_PHASE = 'ATTACHMENT_UPLOAD_INTENT'
AUDIT_TYPE = 'attachment_upload_intent'
RECORD_FORMAT = 'attachment_upload_intent_record_v1'
REQUEST_FORMAT = 'attachment_upload_intent_request_v1'
RECORD_FIELDS = {'format','intent_id','created_ms','offer','byte_manifest','binding_sha256','request','request_sha256'}
REQUEST_FIELDS = {'format','request_id','transfer_id','context_id','manifest_sha256','prepared_state',
                  'prepared_files','prepared_bytes','tab_id','document_id','target_url','history_sha256','ui'}


def empty_ui():
    # Exact result contract of the inactive poeAttachmentDom inspector. These
    # false flags must not be turned into a claim of verified upload or context.
    return {'mode':'poe_attachment_ui_inspection','poe_send_enabled':False,'upload_verified':False,
        'file_bytes_verified':False,'context_verified':False,'ok':True,'code':'POE_ATTACHMENT_UI_EMPTY',
        'draft_state':'empty','visible_files':0,'exact_metadata_match':True,'send_control_enabled':False}


def _record(value, keys, code):
    require(type(value) is dict and set(value) == keys, code)


def _hex64(value):
    return type(value) is str and re.fullmatch('[0-9a-f]{64}', value) is not None


def _sources(offer, manifest, binding, batch, now):
    code = 'ATTACHMENT_UPLOAD_INTENT_SOURCES_CHANGED'
    _record(offer, {'format','transfer_id','context_id','deadline_ms','manifest_sha256'}, code)
    _record(manifest, {'files','total_bytes','chunk_bytes'}, code)
    sealed = batch.manifest['files']
    require(offer['format'] == profile_info(batch.profile)[3] and hex_id(offer['transfer_id']) and _hex64(offer['context_id'])
        and _hex64(offer['manifest_sha256']) and type(offer['deadline_ms']) is int
        and now < offer['deadline_ms'] <= now + TRANSFER_TTL_MS
        and offer['deadline_ms'] <= min(batch.expires_at_ms, *(binding[k] for k in
            ('policy_expires_ms','upload_expires_ms','lease_expires_ms'))), code)
    context = sha256(canonical({'format':'attachment_host_binding_v1','binding':binding,
        'batch_confirmed_at_ms':batch.confirmed_at_ms,'batch_expires_at_ms':batch.expires_at_ms}))
    require(offer['context_id'] == context and type(manifest['files']) is list
        and len(manifest['files']) == len(sealed) and type(manifest['chunk_bytes']) is int
        and manifest['chunk_bytes'] == CHUNK_BYTES and type(manifest['total_bytes']) is int, code)
    ids = set()
    for actual, expected in zip(manifest['files'], sealed):
        png = actual.get('mime') == 'image/png' if type(actual) is dict else False
        _record(actual, {'id','name','size','sha256','mime'} | ({'width','height'} if png else set()), code)
        if png:
            require(type(actual['width']) is int and type(actual['height']) is int
                and 1 <= actual['width'] <= 1024 and 1 <= actual['height'] <= 1024
                and actual['width'] * actual['height'] <= 262144, code)
        require(hex_id(actual['id']) and actual['id'] not in ids and all(type(actual[k]) is type(expected[k])
            and actual[k] == expected[k] for k in ('name','size','sha256','mime')), code)
        ids.add(actual['id'])
    require(manifest['total_bytes'] == sum(f['size'] for f in sealed)
        and offer['manifest_sha256'] == sha256(canonical(manifest)), code)


def _request(value, offer, manifest, binding):
    code = 'ATTACHMENT_UPLOAD_INTENT_REQUEST_INVALID'
    _record(value, REQUEST_FIELDS, code)
    require(hex_id(value['request_id']), code)
    expected = {'format':REQUEST_FORMAT,'request_id':value['request_id'],
        'transfer_id':offer['transfer_id'],'context_id':offer['context_id'],
        'manifest_sha256':offer['manifest_sha256'],'prepared_state':'FILES_READY',
        'prepared_files':len(manifest['files']),'prepared_bytes':manifest['total_bytes'],
        **{k:binding[k] for k in ('tab_id','document_id','target_url','history_sha256')},'ui':empty_ui()}
    # Canonical JSON distinguishes false from 0 and integers from floats. Never
    # interpret a UI result or a browser-supplied field as executable code.
    require(canonical(value) == canonical(expected), code)


def check_record(c, rows, binding, proof):
    """Validate the journal while the repository already owns its transaction."""
    code = 'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED'
    task, job, batch = rows[3], rows[4], rows[5]
    audits = c.execute('SELECT * FROM review_audit WHERE object_type=? AND object_id=?',
                       (AUDIT_TYPE,task['id'])).fetchall()
    phases = {PHASE: EXECUTION_PHASE, 'FILE_SELECTION_INTENT': 'ATTACHMENT_FILE_SELECTION_INTENT',
              'FILE_CARDS_OBSERVED': 'ATTACHMENT_FILE_CARDS_OBSERVED',
              'QUESTION_SUBMIT_INTENT': 'ATTACHMENT_QUESTION_SUBMIT_INTENT'}
    require(len(audits) == 1 and job['phase'] in phases and proof['phase'] == phases[job['phase']], code)
    audit = audits[0]
    try:
        raw = audit['decision']
        require(type(raw) is str and len(raw) <= 16000, code)
        record = json.loads(raw)
        _record(record, RECORD_FIELDS, code)
        require(canonical(record).decode() == raw and record['format'] == RECORD_FORMAT
            and hex_id(record['intent_id']) and proof['permit'] == record['intent_id']
            and audit['previous_state'] == 'BYTES_TRANSFERRED'
            and type(record['created_ms']) is int and 0 < record['created_ms'] <= milliseconds(time.time())
            and type(audit['created']) in (float,int) and audit['created'] == record['created_ms']/1000
            and record['binding_sha256'] == sha256(canonical(binding)), code)
        _sources(record['offer'],record['byte_manifest'],binding,batch,record['created_ms'])
        require(milliseconds(time.time()) < record['offer']['deadline_ms'], 'ATTACHMENT_UPLOAD_INTENT_EXPIRED')
        _request(record['request'],record['offer'],record['byte_manifest'],binding)
        require(record['request_sha256'] == sha256(canonical(record['request'])), code)
        return record
    except BridgeError:
        raise
    except (ValueError, TypeError, KeyError, OverflowError):
        raise BridgeError(code) from None


class AttachmentUploadIntentSession(AttachmentHostSession):
    """Opt-in journal-only extension of the existing locked preview session.

    No caller-owned transaction may return an uncommitted receipt. Captured
    offer/manifest come from this session's real frames, never its browser.
    """
    def __init__(self, repository, **kwargs):
        super().__init__(repository, **kwargs)
        self._intent_offer = self._intent_manifest = self._intent_record = None

    def start_transfer(self, task_id, **kwargs):
        with self._mutex:
            offer = super().start_transfer(task_id, **kwargs)
            self._intent_offer = copy.deepcopy(offer)
            return offer

    def request(self, request):
        with self._mutex:
            frame = super().request(request)
            if frame['kind'] == 'begin':
                self._intent_manifest = copy.deepcopy(frame['manifest'])
            return frame

    def record_upload_intent(self, request):
        with self._mutex:
            try:
                require(self._state == 'OPEN' and self._claim is not None
                    and self._transfer is not None and self._transfer.state == 'DONE'
                    and self._intent_offer is not None and self._intent_manifest is not None,
                    'ATTACHMENT_UPLOAD_INTENT_NOT_READY')
                require(self._intent_record is None, 'ATTACHMENT_UPLOAD_INTENT_ALREADY_RECORDED')
                self._time()
                require(self._process_lock.file is not None and not self._process_lock.file.closed,
                    'ATTACHMENT_EXECUTOR_LOCK_REQUIRED')
                with self.repository.store.transaction() as c:
                    rows, binding = self.repository._bound(c, self._claim)
                    task, job, batch = rows[3], rows[4], rows[5]
                    require(job['phase'] == 'BYTES_TRANSFERRED', 'ATTACHMENT_UPLOAD_INTENT_ALREADY_RECORDED')
                    now = milliseconds(time.time())
                    _sources(self._intent_offer,self._intent_manifest,binding,batch,now)
                    _request(request,self._intent_offer,self._intent_manifest,binding)
                    record = {'format':RECORD_FORMAT,'intent_id':uuid.uuid4().hex,'created_ms':now,
                        'offer':copy.deepcopy(self._intent_offer),'byte_manifest':copy.deepcopy(self._intent_manifest),
                        'binding_sha256':sha256(canonical(binding)),'request':copy.deepcopy(request),
                        'request_sha256':sha256(canonical(request))}
                    c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                        (AUDIT_TYPE,task['id'],'BYTES_TRANSFERRED',canonical(record).decode(),now/1000))
                    c.execute('UPDATE attachment_upload_jobs SET phase=?,updated=? WHERE task_id=?',
                        (PHASE,now/1000,task['id']))
                    c.execute('UPDATE poe_execution SET phase=?,permit=?,updated=? WHERE task_id=?',
                        (EXECUTION_PHASE,record['intent_id'],now/1000,task['id']))
                    # Re-read after every write/trigger, before commit; a partial
                    # or malformed durable pair must never escape as a receipt.
                    self.repository._bound(c,self._claim)
                    self._time()
                # A commit error or expiry here is uncertain. Stop and retain
                # the journal for review; never issue another intent/receipt.
                self._intent_record = copy.deepcopy(record)
                self._time()
                self.repository.check_claim(self._claim)
                self._time()  # The final authority read/commit may itself be slow.
                return {'ok':True,'code':'ATTACHMENT_UPLOAD_INTENT_RECORDED',
                    'intent_id':record['intent_id'],'context_id':record['offer']['context_id'],
                    'manifest_sha256':record['offer']['manifest_sha256'],
                    'deadline_ms':record['offer']['deadline_ms'],
                    'file_selection_enabled':False,'poe_send_enabled':False,'upload_verified':False}
            except Exception as exc:
                code = exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_UPLOAD_INTENT_FAILED'
                self._finish_locked(code)
                raise BridgeError(code) from None

    def check(self):
        with self._mutex:
            result = super().check()
            if self._state == 'OPEN' and self._intent_record is not None:
                try:
                    with self.repository.store.transaction() as c:
                        rows, binding = self.repository._bound(c,self._claim)
                        proof = c.execute('SELECT * FROM poe_execution WHERE task_id=?',(self._claim['task_id'],)).fetchone()
                        stored = check_record(c,rows,binding,proof)
                        require(canonical(stored) == canonical(self._intent_record),'ATTACHMENT_UPLOAD_INTENT_RECORD_CHANGED')
                except Exception as exc:
                    self._finish_locked(exc.code if isinstance(exc, BridgeError) else 'ATTACHMENT_UPLOAD_INTENT_FAILED')
                    result = self.status
            return result
