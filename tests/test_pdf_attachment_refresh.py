"""PDF crosses completion, read-only refresh, and the new-document Native path."""
from importlib.util import find_spec
import unittest

from bridge.attachment_acceptance import PDF_FORMAT
from bridge.attachment_formats import PDF
from attachment_refresh_fixture import RefreshFixture
from pdf_fixture import pdf_bytes_sized
import test_attachment_refresh as binding_tests
import test_attachment_refresh_cycle as cycle_tests
import test_attachment_refresh_process as process_tests


class PdfProfile:
    attachment_profile = PDF
    attachment_contents = [('refresh.pdf', pdf_bytes_sized(1805))]
    case_format = PDF_FORMAT
    origin_scenario = 'rounded_pdf1805'


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class PdfRefreshBindingTests(PdfProfile, RefreshFixture):
    # Reuse the established state invariants against a real completed PDF origin.
    # The original question uses the displayed 2 kB label through the Native pipe.
    test_pdf_new_generation_preserves_original = binding_tests.AttachmentRefreshTests.test_confirmed_binding_only_changes_new_generation_and_keeps_original_evidence
    test_pdf_changed_document_or_history_cannot_activate = binding_tests.AttachmentRefreshTests.test_bad_page_observations_cannot_append_or_activate
    test_pdf_does_not_replay_or_refresh_twice = binding_tests.AttachmentRefreshTests.test_duplicate_prepare_command_and_observation_are_never_replayed
    test_pdf_inflight_followup_stays_frozen = binding_tests.AttachmentRefreshTests.test_pending_original_followup_is_not_retargeted_or_refunded
    test_pdf_expired_intent_keeps_original_grant = binding_tests.AttachmentRefreshTests.test_expired_intent_can_only_close_without_changing_grant
    test_pdf_active_binding_obeys_business_expiry = binding_tests.AttachmentRefreshTests.test_active_binding_outlives_observation_window_but_expiry_blocks_next_claim


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class PdfRefreshProcessTests(PdfProfile, process_tests.AttachmentRefreshProcessTests):
    pass


@unittest.skipUnless(find_spec('pypdf'), 'optional PDF parser required')
class PdfRefreshCycleTests(PdfProfile, cycle_tests.AttachmentRefreshCycleTests):
    pass
