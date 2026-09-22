from copy import deepcopy
import hashlib
import json
import unittest

from bridge.domain import BridgeError
from bridge.poe_video_wire import encode,frozen_request_json
from video_client_fixture import specimen


class VideoRequestBytesTests(unittest.TestCase):
    def test_float_and_integer_spelling_keep_the_original_distinct_frozen_digest(self):
        integer=specimen(10);floating=specimen(10.0)
        self.assertIn('"declared_budget_points":10,',integer['request_json'])
        self.assertIn('"declared_budget_points":10.0,',floating['request_json'])
        self.assertNotEqual(integer['request']['request_sha256'],floating['request']['request_sha256'])
        for item in (integer,floating,specimen(-0.0),specimen(1e-6)):
            self.assertEqual(hashlib.sha256(item['request_json'].encode('utf-8')).hexdigest(),item['request']['request_sha256'])
            self.assertEqual(json.loads(item['request_json'])['payload'],item['request']['payload'])

    def test_changed_payload_cannot_be_exported_under_an_original_digest(self):
        request=deepcopy(specimen()['request']);request['payload']['question']='Different synthetic question'
        with self.assertRaisesRegex(BridgeError,'REQUEST_INVALID'):frozen_request_json(request)

    def test_maximum_unicode_question_with_duplicate_request_representation_fits_native_frame(self):
        hello=specimen(1.0,question='😀'*2000)
        response={'v':14,'mode':'poe_owner_video','capability':'poe_video_link_v1','ok':True,
            'nonce':'aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa','seq':1,'native_session':'a'*32,
            'video_submission_allowed':False,'file_selection_enabled':False,'automatic_retry':False,
            'video_completion_verified':False,'result':hello}
        self.assertLess(len(encode(response)),32768)
