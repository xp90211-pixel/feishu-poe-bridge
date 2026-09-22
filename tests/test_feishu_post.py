"""Synthetic rich posts only; no Feishu/Poe network or live database access."""
from contextlib import closing
import copy
import json
import unittest
from unittest.mock import patch

from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.feishu import Gateway, normalize
from bridge.feishu_post import parse_text_post, RAW_LIMIT, TEXT_LIMIT, NODE_LIMIT, PARAGRAPH_LIMIT
from bridge.poe_text import OwnerTextService, QUESTION_LIMIT
from test_m1 import event
from test_owner_text import TextFixture


def post_doc(text='格式测试', **node_fields):
    return {'title': '', 'content': [[{'tag': 'text', 'text': text, **node_fields}]]}


def post_event(doc=None, mid='post-1', user='alice'):
    payload = event(user=user, message_id=mid)
    payload['event']['message'].update(message_type='post', content=json.dumps(doc if doc is not None else post_doc(), ensure_ascii=False))
    return payload


def extract(doc):
    return parse_text_post(json.dumps(doc, ensure_ascii=False))


class PostParserTests(unittest.TestCase):
    def test_flat_receive_document_keeps_title_paragraphs_blank_lines_and_styles(self):
        doc = {'title': '题目', 'content': [
            [{'tag': 'text', 'text': '第一', 'style': ['bold', 'italic']}, {'tag': 'text', 'text': '段', 'style': []}],
            [], [{'tag': 'text', 'text': '第二段\r\n\t缩进 😀', 'style': ['underline', 'lineThrough']}]]}
        self.assertEqual(extract(doc), '题目\n第一段\n\n第二段\n\t缩进 😀')

    def test_code_styles_and_blocks_are_plain_inert_text_with_boundaries(self):
        doc = {'content': [[{'tag': 'text', 'text': '说明', 'style': ['code', 'strikethrough']},
                            {'tag': 'code_block', 'language': 'PYTHON', 'text': 'print("示例")\n    # 缩进'},
                            {'tag': 'text', 'text': '结束'}]]}
        self.assertEqual(extract(doc), '说明\nprint("示例")\n    # 缩进\n结束')
        self.assertEqual(extract({'content': [[{'tag': 'code_block', 'text': '/new'}]]}), '/new')

    def test_single_locale_compatibility_does_not_pick_between_translations(self):
        for locale in ('zh_cn', 'en_us', 'ja_jp'):
            self.assertEqual(extract({locale: post_doc()}), '格式测试')
        for doc in ({'zh_cn': post_doc(), 'en_us': post_doc('other')},
                    {'zh_cn': post_doc(), 'secret': 'not-to-drop'}, {'unexpected': post_doc()}):
            with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_UNSUPPORTED$'):
                extract(doc)

    def test_content_v2_is_checked_instead_of_silently_discarded(self):
        doc = post_doc('内容')
        doc['content_v2'] = copy.deepcopy(doc['content'])
        doc['content_v2'][0][0]['style'] = ['bold']
        self.assertEqual(extract(doc), '内容')
        for rows in (post_doc('different')['content'], [[{'tag': 'md', 'text': '内容'}]],
                     [[{'tag': 'img', 'image_key': 'synthetic-resource'}]]):
            with self.assertRaises(BridgeError):
                extract({**doc, 'content_v2': rows})

    def test_mixed_resources_reject_entire_post_in_every_position(self):
        text = {'tag': 'text', 'text': 'Do not send only this fragment'}
        for tag in ('img', 'media', 'file', 'audio', 'video', 'sticker'):
            for row in ([text, {'tag': tag}], [{'tag': tag}, text]):
                with self.subTest(tag=tag, row=row), self.assertRaisesRegex(BridgeError, '^FEISHU_POST_HAS_RESOURCE$'):
                    extract({'content': [row]})

    def test_links_mentions_unknown_tags_and_hidden_fields_reject_whole_message(self):
        for node in ({'tag': 'a', 'text': 'label', 'href': 'https://example.invalid/'},
                     {'tag': 'at', 'user_id': 'synthetic-id'}, {'tag': 'emotion'}, {'tag': 'hr'},
                     {'tag': 'md', 'text': 'hello'}, {'tag': 'text', 'text': 'hi', 'image_key': 'hidden'},
                     {'tag': 'text', 'text': 'hi', 'style': ['unknown']},
                     {'tag': 'code_block', 'text': 'hi', 'resource': {}},
                     {'tag': 'text', 'text': 'hi', 'style': 'bold'}):
            with self.subTest(node=node), self.assertRaisesRegex(BridgeError, '^FEISHU_POST_UNSUPPORTED$'):
                extract({'content': [[node]]})
        with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_UNSUPPORTED$'):
            extract({**post_doc(), 'attachments': ['hidden']})

    def test_html_entities_are_not_decoded_and_unverified_escape_flag_rejects(self):
        self.assertEqual(extract(post_doc('&lt;script&gt;&amp;', un_escape=False)), '&lt;script&gt;&amp;')
        for value in (True, 0, 1, None, 'false'):
            with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_UNSUPPORTED$'):
                extract(post_doc(un_escape=value))

    def test_malformed_and_duplicate_key_json_never_sends_a_partial_question(self):
        cases = [None, '', '{', 'null', '[]', '{"content":NaN}',
                 '{"content":[[{"tag":"img","tag":"text","text":"hidden image"}]]}',
                 '{"content":[[{"tag":"img"}]],"content":[[{"tag":"text","text":"hidden"}]]}',
                 '[' * 1500 + ']' * 1500]
        for raw in cases:
            with self.subTest(raw_type=type(raw).__name__), self.assertRaisesRegex(BridgeError, '^FEISHU_POST_INVALID$'):
                parse_text_post(raw)

    def test_schema_types_controls_and_language_are_validated(self):
        for doc in ({'content': None}, {'content': [None]}, {'content': [[None]]},
                    {'content': [[{'tag': []}]]}, {'content': [[{'tag': 'text', 'text': 5}]]},
                    post_doc('\x00'), post_doc('\ud800'), {'title': [], 'content': []},
                    {'content': [[{'tag': 'code_block', 'text': 'x', 'language': 'shell\nexecute'}]]}):
            with self.subTest(doc=repr(doc)), self.assertRaisesRegex(BridgeError, '^FEISHU_POST_INVALID$'):
                extract(doc)

    def test_empty_title_body_and_code_are_rejected(self):
        for doc in (post_doc(' \n\t'), {'content': []}, {'content': [[{'tag': 'code_block', 'text': ''}]]}):
            with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_EMPTY$'):
                extract(doc)
        self.assertEqual(extract({'title': '只有标题', 'content': []}), '只有标题')

    def test_wire_bytes_and_total_output_node_paragraph_limits_are_bounded(self):
        for doc in (post_doc('x' * (TEXT_LIMIT + 1)),
                    {'title': 'x', 'content': post_doc('x' * TEXT_LIMIT)['content']},
                    {'content': [[]] * (PARAGRAPH_LIMIT + 1)},
                    {'content': [[{'tag': 'text', 'text': ''}] * (NODE_LIMIT + 1)]}):
            with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_TOO_LARGE$'):
                extract(doc)
        self.assertEqual(extract(post_doc('x' * TEXT_LIMIT)), 'x' * TEXT_LIMIT)
        for raw in (' ' * (RAW_LIMIT + 1), '中' * (RAW_LIMIT // 3 + 1)):
            with self.assertRaisesRegex(BridgeError, '^FEISHU_POST_TOO_LARGE$'):
                parse_text_post(raw)


class OwnerPostGatewayTests(TextFixture):
    def setUp(self):
        super().setUp()
        self.gateway = Gateway(self.store, self.catalog, FeishuConfig('app', 'synthetic-secret', 'tenant', self.allowed),
                               None, executor='browser_text', poe_policy=self.policy)
        self.gateway.update_health(gateway='running', worker='running')
        self.gateway.save_health()

    def test_post_roundtrip_dedupe_quota_provenance_and_original_route(self):
        payload = post_event(post_doc('7+9 等于几？只回复数字。', style=['code']))
        first = self.gateway.accept(payload)
        duplicate = self.gateway.accept(post_event(post_doc('mutated duplicate body'), mid='post-1'))
        self.assertTrue(first['ok']); self.assertTrue(duplicate['duplicate'])
        self.assertEqual(first['task_id'], duplicate['task_id']); self.assertEqual(self.used(), 1)
        snap = json.loads(self.store.task(first['task_id'])['snapshot'])
        self.assertEqual(snap['source_message_type'], 'post'); self.assertEqual(snap['attachments'], [])
        self.assertEqual(snap['source_message_id'], 'post-1'); self.assertEqual(snap['reply_chat_id'], 'chat-alice')
        self.assertEqual(snap['question'], '7+9 等于几？只回复数字。')
        job = self.claim(); self.assertEqual(job['question'], snap['question'])
        self.assertTrue(self.finish('16')['ok'])
        with closing(self.store.connect()) as c:
            rows = c.execute('SELECT chat_id,content FROM outbox WHERE content LIKE ?', ('[Poe /%',)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [('chat-alice', '[Poe / GPT-5.4-Nano]\n16')])

    def test_unsupported_post_has_durable_actionable_receipt_without_raw_content_or_quota(self):
        doc = post_doc('sensitive-synthetic-question')
        doc['content'][0].append({'tag': 'img', 'image_key': 'sensitive-resource-key'})
        first = self.gateway.accept(post_event(doc))
        duplicate = self.gateway.accept(post_event())
        self.assertEqual(first['code'], 'FEISHU_POST_HAS_RESOURCE'); self.assertIn('整条问题未转发', first['text'])
        self.assertTrue(duplicate['duplicate']); self.assertEqual(duplicate['code'], first['code'])
        self.assertEqual(self.used(), 0)
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0], 0)
            receipt = c.execute("SELECT receipt FROM inbound WHERE message_id='post-1'").fetchone()[0]
        self.assertIn('"source_message_type": "post"', receipt)
        self.assertNotIn('sensitive', receipt)

    def test_owner_chat_and_authenticated_envelope_checked_before_post_parser(self):
        mutations = [lambda p: p['header'].update(app_id='other'), lambda p: p['header'].update(tenant_key='other'),
                     lambda p: p['event']['message'].update(chat_type='group'),
                     lambda p: p['event']['sender'].update(sender_type='app')]
        for mutate in mutations:
            payload = post_event(); mutate(payload)
            with patch('bridge.feishu.parse_text_post', side_effect=AssertionError('must not parse')):
                self.assertIsNone(self.gateway.accept(payload))
        self.assertIsNone(self.gateway.accept(post_event(user='bob')))
        other_chat = post_event(); other_chat['event']['message']['chat_id'] = 'another-chat'
        self.assertIsNone(self.gateway.accept(other_chat)); self.assertEqual(self.used(), 0)

    def test_formatted_commands_do_not_execute_or_consume_budget(self):
        with closing(self.store.connect()) as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM poe_text_current')]
        for i, doc in enumerate((post_doc('/new', style=['bold']),
                                 {'content': [[{'tag': 'code_block', 'language': 'TEXT', 'text': '/new'}]]},
                                 post_doc('/cancel anything'), post_doc('/settings'))):
            reply = self.gateway.accept(post_event(doc, mid='command-' + str(i)))
            self.assertEqual(reply['code'], 'POE_TEXT_FORMATTED_COMMAND_UNAVAILABLE')
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM poe_text_current')], before)
        self.assertEqual(self.used(), 0)
        self.assertTrue(self.gateway.accept(event('/new', message_id='plain-command'))['ok'])

    def test_old_rejected_post_receipt_is_not_replayed_after_upgrade(self):
        old = normalize(post_event(), 'app', 'tenant')
        self.assertEqual(old.kind, 'post'); self.assertEqual(old.text, '')
        previous = self.service.handle(old)
        with closing(self.store.connect()) as c:
            before = [tuple(r) for r in c.execute('SELECT * FROM outbox')]
        upgraded = self.gateway.accept(post_event())
        self.assertTrue(upgraded['duplicate']); self.assertEqual(upgraded['code'], previous['code'])
        self.assertEqual(self.used(), 0)
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM outbox')], before)

    def test_existing_owner_limits_and_expiry_still_apply_to_post(self):
        too_long = self.gateway.accept(post_event(post_doc('x' * (QUESTION_LIMIT + 1))))
        self.assertEqual(too_long['code'], 'POE_TEXT_QUESTION_INVALID_OR_TOO_LONG'); self.assertEqual(self.used(), 0)
        with patch('bridge.poe_text.time.time', return_value=self.policy['expires_at'] + 1):
            expired = self.gateway.accept(post_event(mid='expired'))
        self.assertEqual(expired['code'], 'POE_TEXT_AUTHORIZATION_EXPIRED'); self.assertEqual(self.used(), 0)
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_grants SET used=max_messages')
        self.assertEqual(self.gateway.accept(post_event(mid='quota'))['code'], 'POE_TEXT_MESSAGE_LIMIT_REACHED')

    def test_restart_preserves_policy_counters_snapshots_and_topic(self):
        task = self.gateway.accept(post_event())['task_id']
        before_policy, before_task = self.path.read_bytes(), self.store.task(task)
        with closing(self.store.connect()) as c:
            before_topic = [tuple(r) for r in c.execute('SELECT * FROM poe_text_current')]
        OwnerTextService(self.store, self.catalog, self.allowed, self.policy)
        self.assertEqual(self.path.read_bytes(), before_policy); self.assertEqual(self.store.task(task), before_task)
        self.assertEqual(self.used(), 1)
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM poe_text_current')], before_topic)


if __name__ == '__main__':
    unittest.main()
