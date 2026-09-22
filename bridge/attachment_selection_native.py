"""Explicit v7 preview only; intentionally absent from native_host.main.

The envelope grants no blanket permission. Only the separately committed,
bound, single-use selection permit enables a file assignment. No send verb.
"""
from .attachment_file_selection import AttachmentFileSelectionSession
from .attachment_page_native import AttachmentPageHost, AttachmentPageProtocol, serve_page_protocol
from .domain import BridgeError


class AttachmentSelectionHost(AttachmentPageHost, AttachmentFileSelectionSession):
    pass


class AttachmentSelectionProtocol(AttachmentPageProtocol):
    version = 7
    mode = 'attachment_file_selection_preview'
    capabilities = ['attachment_bytes_v1', 'attachment_upload_intent_v1', 'attachment_file_selection_v1']
    host_type = AttachmentSelectionHost
    extra_actions = {'selection_permit': {'task_id', 'request'}, 'selection_result': {'task_id', 'request'}}

    def extra_response(self, action, obj):
        if action == 'selection_permit':
            return {'permit': self.host.authorize_file_selection(obj['request'])}
        if action == 'selection_result':
            return {'receipt': self.host.record_file_selection(obj['request'])}
        raise BridgeError('ATTACHMENT_PAGE_NATIVE_ACTION_INVALID')


def serve_selection_preview(repository, transport):
    return serve_page_protocol(repository, transport, AttachmentSelectionProtocol)
