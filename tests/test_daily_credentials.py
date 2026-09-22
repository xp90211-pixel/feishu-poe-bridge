import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from bridge.daily_credentials import read_secret,save_secret
from bridge.domain import BridgeError


@unittest.skipUnless(os.name=='nt','Windows current-user DPAPI integration')
class DailyCredentialsTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup);self.root=Path(temp.name)
        (self.root/'.local').mkdir()
        self.config={'app_id':'synthetic-app','tenant_key':'synthetic-tenant','extension_id':'a'*32,'enabled':True}
        self.config_path=self.root/'.local/daily-service.json'
        self.config_path.write_text(json.dumps(self.config))
        guard=patch.dict(os.environ,{},clear=True);guard.start();self.addCleanup(guard.stop)

    def test_real_dpapi_roundtrip_is_not_plaintext_and_is_bound_to_app(self):
        save_secret(self.root,'synthetic-test-secret')
        self.assertNotIn(b'synthetic-test-secret',(self.root/'.local/credentials/feishu-secret.dpapi').read_bytes())
        self.assertEqual(read_secret(self.root),'synthetic-test-secret')
        self.config['app_id']='another-app';self.config_path.write_text(json.dumps(self.config))
        with self.assertRaisesRegex(BridgeError,'SCOPE_MISMATCH'):read_secret(self.root)

    def test_missing_or_corrupt_secret_is_fixed_error_without_hidden_prompt(self):
        with self.assertRaisesRegex(BridgeError,'APP_SECRET_MISSING'):read_secret(self.root)
        (self.root/'.local/credentials/feishu-secret.dpapi').write_bytes(b'invalid synthetic ciphertext')
        with self.assertRaisesRegex(BridgeError,'DECRYPT_FAILED'):read_secret(self.root)

    def test_configured_secret_is_not_silently_overwritten(self):
        save_secret(self.root,'first-synthetic')
        with self.assertRaisesRegex(BridgeError,'ALREADY_SAVED'):save_secret(self.root,'second-synthetic')
        self.assertEqual(read_secret(self.root),'first-synthetic')

    def test_process_environment_requires_matching_app_when_provided(self):
        with patch.dict(os.environ,{'FEISHU_APP_SECRET':'env-synthetic','FEISHU_APP_ID':'different'}):
            with self.assertRaisesRegex(BridgeError,'APP_ID_MISMATCH'):read_secret(self.root)
