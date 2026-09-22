"""Small schema7 Host mixin. Reuses the original intent/finish transactions."""
import copy
import time

from . import attachment_followup as followup
from .attachment_repository import require
from .attachment_transfer import canonical
from .poe_test import fingerprint


class AttachmentFollowupHost:
    def respond(self, obj):
        # The v4 text envelope stays compatible. Only prepare/intent may carry
        # this additional evidence; duplicate checking covers the full request.
        request = dict(obj) if type(obj) is dict else obj
        evidence = request.pop('attachment_evidence', None) if type(request) is dict else None
        if type(obj) is dict and 'attachment_evidence' in obj:
            require(type(evidence) is dict and request.get('action') in ('prepare', 'submit_intent'), 'INVALID_POE_MESSAGE')
        if type(obj) is dict and obj.get('seq') == self.sequence:
            previous = getattr(self, '_followup_last_request', None)
            require(previous == fingerprint(obj), 'POE_NONCE_REUSED')
        self._followup_action = request.get('action') if type(request) is dict else None
        self._followup_evidence = evidence
        try:
            reply = super().respond(request)
            self._followup_last_request = fingerprint(obj)
            return reply
        finally:
            self._followup_action = self._followup_evidence = None

    def _job(self, task):
        result = super()._job(task)
        link = task['snapshot'].get('attachment_followup')
        if link is not None:
            result['job']['attachment_followup'] = copy.deepcopy(link)
        return result

    def _bound(self, c, obj, phase):
        result = super()._bound(c, obj, phase)
        proof, task, _, _ = result
        link = task['snapshot'].get('attachment_followup')
        action = getattr(self, '_followup_action', None)
        evidence = getattr(self, '_followup_evidence', None)
        if link is None:
            require(evidence is None, 'ATTACHMENT_FOLLOWUP_UNEXPECTED_EVIDENCE')
            return result
        require(obj['document_id'] == link['document_id'] and
                (obj.get('tab_id') if action == 'prepare' else proof['tab_id']) == link['tab_id'],
                'ATTACHMENT_FOLLOWUP_DOCUMENT_CHANGED')
        if action in ('prepare', 'submit_intent'):
            require(canonical(evidence) == canonical(followup.page_evidence(link)),
                    'ATTACHMENT_FOLLOWUP_PAGE_EVIDENCE_REQUIRED')
            kind = 'attachment_followup_' + action
            require(c.execute('SELECT 1 FROM review_audit WHERE object_type=? AND object_id=?',
                              (kind, task['id'])).fetchone() is None, 'ATTACHMENT_FOLLOWUP_ALREADY_CHECKED')
            record = {'format': link['capability'], 'evidence': evidence,
                      'tab_id': link['tab_id'], 'document_id': obj['document_id']}
            c.execute('INSERT INTO review_audit(object_type,object_id,previous_state,decision,created) VALUES(?,?,?,?,?)',
                      (kind, task['id'], phase, canonical(record).decode(), time.time()))
        elif phase != 'CLAIMED':
            prepared = followup.audit(c, task['id'], 'attachment_followup_prepare')
            require(prepared['evidence'] == followup.page_evidence(link)
                    and prepared['document_id'] == obj['document_id'] and prepared['tab_id'] == link['tab_id'],
                    'ATTACHMENT_FOLLOWUP_PAGE_EVIDENCE_REQUIRED')
        return result
