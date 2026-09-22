"""New PNG source evidence crosses completion and the real local Native pipe."""
from bridge.attachment_acceptance import PNG_FORMAT
from bridge.attachment_formats import PNG
from attachment_refresh_fixture import RefreshFixture
from png_fixture import png_bytes
import test_attachment_refresh as binding_tests
import test_attachment_refresh_cycle as cycle_tests
import test_attachment_refresh_process as process_tests


class PngProfile:
    attachment_profile=PNG
    attachment_contents=[('source-refresh.png',png_bytes())]
    case_format=PNG_FORMAT


class PngRefreshBindingTests(PngProfile,RefreshFixture):
    def test_source_marker_is_retained_in_immutable_completion_after_refresh_binding(self):
        from bridge.attachment_followup import confirmed_origin
        with self.store.transaction() as c:
            origin=confirmed_origin(c,self.origin_id)
        self.assertEqual(origin['ui']['png_source'],{'format':'poe_png_source_v1','id':'a'*64})
        self.bind()
        self.assert_origin_retained()
        with self.store.transaction() as c:
            self.assertEqual(confirmed_origin(c,self.origin_id),origin)

    test_png_changed_document_or_history_cannot_activate=binding_tests.AttachmentRefreshTests.test_bad_page_observations_cannot_append_or_activate
    test_png_no_replay_or_second_refresh=binding_tests.AttachmentRefreshTests.test_duplicate_prepare_command_and_observation_are_never_replayed
    test_png_inflight_followup_stays_frozen=binding_tests.AttachmentRefreshTests.test_pending_original_followup_is_not_retargeted_or_refunded
    test_png_expired_intent_keeps_original_grant=binding_tests.AttachmentRefreshTests.test_expired_intent_can_only_close_without_changing_grant
    test_png_active_binding_obeys_business_expiry=binding_tests.AttachmentRefreshTests.test_active_binding_outlives_observation_window_but_expiry_blocks_next_claim


class PngRefreshProcessTests(PngProfile,process_tests.AttachmentRefreshProcessTests):
    pass


class PngRefreshCycleTests(PngProfile,cycle_tests.AttachmentRefreshCycleTests):
    pass
