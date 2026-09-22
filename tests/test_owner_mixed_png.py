"""PNG uses the same sequential quota, FIFO, topic boundary and Native pipes."""
import json
import unittest

from bridge.attachment_acceptance import PNG_FORMAT
from bridge.attachment_completion_native import AttachmentPngCompletionProtocol, serve_png_completion
from bridge.attachment_formats import PNG
from bridge.domain import BridgeError
from bridge.owner_mixed import MODE, EXECUTOR, MixedAttachmentRepository
from bridge.owner_mixed_entry import mixed_status
from png_fixture import png_bytes
import test_owner_mixed as mixed_checks
import test_attachment_start_target as target_checks


class MixedPngGatewayTests(mixed_checks.MixedGatewayTests):
    attachment_profile = PNG
    attachment_contents = [('mixed.png', png_bytes())]
    attachment_answer = '3'
    case_format = PNG_FORMAT

    def test_status_help_and_settings_report_the_frozen_png_profile(self):
        before = self.snapshot()
        status = mixed_status(self.root)
        self.assertTrue(status['ok'], status)
        self.assertEqual(status['attachment_file_profile'], PNG)
        self.assertEqual(self.snapshot(), before)
        runtime = self.ready()
        self.assertEqual(runtime._gateway.attachment_drafts.profile, PNG)
        self.assertIn('单张PNG', self.command(runtime, '/help')['text'])
        settings = json.loads(self.command(runtime, '/settings')['text'])
        self.assertEqual(settings['attachment_file_profile'], PNG)
        self.assertEqual(self.health_value()['attachment_file_profile'], PNG)


class MixedPngNativeTests(mixed_checks.MixedRegisteredNativeTests):
    attachment_profile = PNG
    attachment_contents = [('mixed-native.png', png_bytes())]
    attachment_answer = '3'
    case_format = PNG_FORMAT
    completion_protocol = AttachmentPngCompletionProtocol
    serve_protocol = staticmethod(serve_png_completion)


class MixedPngStartTargetTests(target_checks.AttachmentStartTargetTests):
    def enqueue(self):
        result = super().enqueue()
        self.preview_health = {**self.preview_health, 'mode':MODE, 'executor':EXECUTOR,
            'schema7_owner_mixed':True, 'owner_text_enabled':True, 'poe_send_enabled':True,
            'attachment_acceptance_enabled':True, 'poe_attachment_upload_support':True}
        self.store.set_health(self.preview_health)
        self.repo = MixedAttachmentRepository(self.store, self.drafts)
        return result

    def test_mixed_flag_alone_does_not_grant_start_permission(self):
        self.store.set_health({**self.preview_health, 'owner_text_enabled':False})
        with self.assertRaises(BridgeError):
            self.inspect()


if __name__ == '__main__':
    unittest.main()
