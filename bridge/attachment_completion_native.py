"""Independent v9 answer protocol; registration requires a frozen acceptance case."""
from .attachment_page_native import serve_page_protocol
from .attachment_question_native import AttachmentQuestionHost, AttachmentQuestionProtocol
from .attachment_completion import AttachmentCompletionSession
from .attachment_failure_diagnostics import AttachmentFailureDiagnostics, CAPABILITY
from .attachment_repository import require


class AttachmentCompletionHost(AttachmentFailureDiagnostics, AttachmentQuestionHost, AttachmentCompletionSession):
    pass


class AttachmentCompletionProtocol(AttachmentQuestionProtocol):
    version = 9
    mode = 'attachment_answer_completion_preview'
    capabilities = [*AttachmentQuestionProtocol.capabilities, 'attachment_answer_complete_v1']
    host_type = AttachmentCompletionHost
    extra_actions = {**AttachmentQuestionProtocol.extra_actions, 'answer_complete': {'task_id', 'request'},
                     'browser_failure': {'task_id', 'request'}}

    def hello_capabilities(self, offered):
        require(type(offered) is list and offered in (self.capabilities, [*self.capabilities, CAPABILITY]),
                'ATTACHMENT_PAGE_NATIVE_HELLO_INVALID')
        self.diagnostics_enabled = offered == [*self.capabilities, CAPABILITY]
        return list(offered)

    def respond(self, obj):
        reply = super().respond(obj)
        if obj['action'] == 'hello':
            self.host.failure_diagnostics_enabled = self.diagnostics_enabled
        return reply

    def extra_response(self, action, obj):
        if action == 'browser_failure':
            require(self.diagnostics_enabled, 'ATTACHMENT_BROWSER_FAILURE_NOT_NEGOTIATED')
            receipt = self.host.record_browser_failure(obj['request'])
            self.closed = True  # Only the committed diagnostic receipt may follow.
            return {'receipt': receipt}
        if action == 'answer_complete':
            receipt = self.host.complete_answer(obj['request'])
            # Finish serving after the one committed receipt; its write is allowed
            # after the host closes. Lost output must not undo or replay the task.
            self.closed = True
            return {'receipt': receipt}
        return super().extra_response(action, obj)


def serve_completion_preview(repository, transport):
    from .attachment_acceptance import case_profile
    from .attachment_formats import TXT
    from .attachment_repository import require
    if hasattr(repository, 'case'):
        require(case_profile(repository.case) == TXT, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
    return serve_page_protocol(repository, transport, AttachmentCompletionProtocol)


class AttachmentPdfCompletionProtocol(AttachmentCompletionProtocol):
    version = 11  # v10 belongs to project development control.
    capabilities = ['attachment_pdf_bytes_v1', *AttachmentCompletionProtocol.capabilities[1:]]


def serve_pdf_completion(repository, transport):
    from .attachment_acceptance import case_profile
    from .attachment_formats import PDF
    from .attachment_repository import require
    require(case_profile(repository.case) == PDF, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
    return serve_page_protocol(repository, transport, AttachmentPdfCompletionProtocol)


class AttachmentPngCompletionProtocol(AttachmentCompletionProtocol):
    version = 12
    capabilities = ['attachment_png_bytes_v1', *AttachmentCompletionProtocol.capabilities[1:]]


def serve_png_completion(repository, transport):
    from .attachment_acceptance import case_profile
    from .attachment_formats import PNG
    from .attachment_repository import require
    require(case_profile(repository.case) == PNG, 'ATTACHMENT_ACCEPTANCE_FORMAT_MISMATCH')
    return serve_page_protocol(repository, transport, AttachmentPngCompletionProtocol)
