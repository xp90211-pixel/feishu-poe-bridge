"""Explicit v8 submit-intent preview. Not registered by the live Native host."""
import json
from .attachment_page_native import AttachmentPageHost, serve_page_protocol
from .attachment_selection_native import AttachmentSelectionProtocol
from .attachment_question_submit import AttachmentQuestionSubmitSession


class AttachmentQuestionHost(AttachmentPageHost, AttachmentQuestionSubmitSession):
    def _page_candidate(self, c, task_id):
        candidate = super()._page_candidate(c, task_id)
        snapshot = json.loads(self.repository._job(c, task_id)[3]['snapshot'])
        return {**candidate, 'parameters': snapshot['settings'], 'parameter_version': snapshot['config_version']}


class AttachmentQuestionProtocol(AttachmentSelectionProtocol):
    version = 8
    mode = 'attachment_question_submit_preview'
    capabilities = [*AttachmentSelectionProtocol.capabilities, 'attachment_question_submit_v2']
    host_type = AttachmentQuestionHost
    extra_actions = {**AttachmentSelectionProtocol.extra_actions, 'question_submit': {'task_id', 'request'}}

    def extra_response(self, action, obj):
        if action == 'question_submit':
            return {'permit': self.host.authorize_question_submit(obj['request'])}
        return super().extra_response(action, obj)


def serve_question_preview(repository, transport):
    return serve_page_protocol(repository, transport, AttachmentQuestionProtocol)
