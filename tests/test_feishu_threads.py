import copy
import json
from types import SimpleNamespace
import unittest

from bridge.domain import BridgeError
from bridge.feishu_threads import normalize_daily, parse_generic_file, build_reply_request, read_receipt
from test_m1 import event


class ThreadContractTests(unittest.TestCase):
    def test_reply_mentions_are_display_text_without_changing_identity_or_route(self):
        payload = event('@_user_1 上述数字之和？', user='bob')
        payload['event']['message'].update(thread_id='omt_topic', root_id='om_root', parent_id='om_root',
            mentions=[{'key':'@_user_1','name':'Poe桥接测试','id':{'open_id':'ou_bot'},'tenant_key':'tenant'}])
        incoming = normalize_daily(payload, 'app', 'tenant')
        self.assertEqual(incoming.text, '[提及：Poe桥接测试] 上述数字之和？')
        self.assertEqual((incoming.scope.user_id,incoming.thread_id,incoming.root_id,incoming.parent_id),
                         ('bob','omt_topic','om_root','om_root'))
        from bridge.feishu import normalize
        self.assertEqual(normalize(payload,'app','tenant').text, '@_user_1 上述数字之和？')

    def test_mentions_do_not_replace_unlisted_text_or_prefix_of_another_key(self):
        payload = event('@_user_1 @_user_10 @_user_2 mail@example.com')
        payload['event']['message']['mentions']=[{'key':'@_user_1','name':'A@B'}, {'key':'@_user_10','name':'十'}]
        self.assertEqual(normalize_daily(payload,'app','tenant').text,
                         '[提及：A＠B] [提及：十] @_user_2 mail@example.com')

    def test_invalid_mention_metadata_refuses_question_in_original_scope(self):
        for mentions in ({}, [{'key':'hello','name':'Bot'}], [{'key':'@_user_1','name':'bad\nname'}],
                         [{'key':'@_user_1','name':'A'},{'key':'@_user_1','name':'B'}]):
            payload=event('@_user_1 question')
            payload['event']['message'].update(mentions=mentions,thread_id='omt_topic')
            incoming=normalize_daily(payload,'app','tenant')
            self.assertEqual((incoming.input_error,incoming.thread_id),('FEISHU_MENTION_INVALID','omt_topic'))

    def test_thread_fields_preserved_without_guessing(self):
        payload = event()
        payload['event']['message'].update(thread_id='omt_topic', root_id='om_root', parent_id='om_parent')
        incoming = normalize_daily(payload, 'app', 'tenant')
        self.assertEqual((incoming.thread_id, incoming.root_id, incoming.parent_id),
                         ('omt_topic', 'om_root', 'om_parent'))
        del payload['event']['message']['thread_id']
        self.assertIsNone(normalize_daily(payload, 'app', 'tenant').thread_id)

    def test_real_principal_and_private_chat_filters(self):
        for change in ('app', 'tenant', 'bot', 'group', 'malformed'):
            payload = event(user='bob')
            if change == 'app': payload['header']['app_id'] = 'other'
            if change == 'tenant': payload['header']['tenant_key'] = 'other'
            if change == 'bot': payload['event']['sender']['sender_type'] = 'app'
            if change == 'group': payload['event']['message']['chat_type'] = 'group'
            if change == 'malformed': payload['event']['message']['thread_id'] = ['omt_bad']
            self.assertIsNone(normalize_daily(payload, 'app', 'tenant'))
        self.assertEqual(normalize_daily(event(user='bob'), 'app', 'tenant').scope.user_id, 'bob')

    def test_generic_file_boundary_and_no_extension_gate(self):
        for name, size in [('data.bin', 30_000_000), ('scanned.pdf', 0), ('../../same.html', 16)]:
            ref = parse_generic_file(json.dumps({'file_key':'file_key', 'file_name':name, 'file_size':size}))
            self.assertEqual((ref.name, ref.expected_bytes), (name, size))
        for size in (30_000_001, -1, True, '12'):
            with self.assertRaisesRegex(BridgeError, 'FILE_SIZE_REJECTED'):
                parse_generic_file(json.dumps({'file_key':'file_key', 'file_name':'f', 'file_size':size}))

    def test_file_failure_stays_in_scope_and_does_not_become_text(self):
        payload = event()
        payload['event']['message'].update(message_type='file', content='{}', thread_id='omt_topic')
        incoming = normalize_daily(payload, 'app', 'tenant')
        self.assertEqual((incoming.kind, incoming.input_error, incoming.thread_id),
                         ('file', 'FEISHU_FILE_INVALID', 'omt_topic'))

    def test_sdk_reply_request_uses_native_thread_flag(self):
        item = {'id':'dedup', 'reply_to':'om_source', 'msg_type':'text',
                'content':json.dumps({'text':'synthetic'}), 'reply_in_thread':True}
        request = build_reply_request(item)
        self.assertEqual(request.message_id, 'om_source')
        self.assertTrue(request.request_body.reply_in_thread)
        self.assertEqual(request.request_body.uuid, 'dedup')

    def test_receipt_requires_actual_thread_and_exact_destination(self):
        response = SimpleNamespace(code=0, success=lambda: True, data=SimpleNamespace(
            message_id='om_reply', chat_id='chat_alice', thread_id='omt_topic', root_id='om_source', parent_id='om_source'))
        receipt = read_receipt(response, chat_id='chat_alice', thread_id='omt_topic')
        self.assertEqual(receipt.message_id, 'om_reply')
        with self.assertRaisesRegex(BridgeError, 'THREAD_MISMATCH'):
            read_receipt(response, chat_id='chat_alice', thread_id='omt_other')
        response.data.thread_id = None
        with self.assertRaisesRegex(BridgeError, 'PRIVATE_THREAD_UNAVAILABLE'):
            read_receipt(response, chat_id='chat_alice')
        response.code = 230071
        with self.assertRaisesRegex(BridgeError, 'FEISHU_REPLY_FAILED_230071'):
            read_receipt(response, chat_id='chat_alice')
