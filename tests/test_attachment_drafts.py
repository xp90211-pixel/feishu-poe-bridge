"""Synthetic owner drafts and official-download transport doubles; no network."""
from contextlib import closing, contextmanager
from email.message import Message
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import time
import unittest
from unittest.mock import Mock, patch
from urllib.error import HTTPError

from bridge.attachment_drafts import AttachmentDrafts, canonical
from bridge.config import FeishuConfig
from bridge.domain import BridgeError, Scope
from bridge.feishu import Gateway, normalize
from bridge.feishu_files import (FileReference, FeishuResourceSource, NoRedirect,
                                FILE_LIMIT, CHUNK_SIZE, parse_file_reference, validate_text_file)
from bridge.store import Store
from test_m1 import event
from test_owner_text import TextFixture


def tearDownModule():
    # lark-oapi creates a process-global event loop at import time, even without
    # connecting. The real SDK tests replace it with their own managed loops.
    import sys
    runtime = sys.modules.get('lark_oapi.ws.client')
    if runtime is not None and not runtime.loop.is_running() and not runtime.loop.is_closed():
        runtime.loop.close()


class MemorySource:
    def __init__(self):
        self.files, self.calls, self.streams = {}, [], []
        self.before_read = None
        self.failure = None

    @contextmanager
    def open(self, message_id, file_key):
        self.calls.append((message_id, file_key))
        if self.failure:
            raise self.failure
        data, size = self.files[file_key]
        source = self

        class Stream(io.BytesIO):
            def __init__(self, data):
                super().__init__(data)
                self.reads = []
            def read(self, n=-1):
                self.reads.append(n)
                if source.before_read:
                    source.before_read()
                return super().read(n)

        stream = Stream(data)
        self.streams.append(stream)
        try:
            yield stream, size
        finally:
            stream.close()


def file_event(mid='file-1', name='sample.txt', key='resource-1', parent='batch-1', **extra):
    payload = event(message_id=mid)
    payload['event']['message'].update(message_type='file', parent_id=parent,
        content=json.dumps({'file_name': name, 'file_key': key, **extra}, ensure_ascii=False))
    return payload


class FileParsingTests(unittest.TestCase):
    def test_only_explicit_file_draft_mode_retains_valid_event_reference(self):
        payload = file_event(file_size=12)
        self.assertIsNone(normalize(payload, 'app').file_reference)
        parsed = normalize(payload, 'app', allow_file_drafts=True)
        self.assertEqual(parsed.kind, 'file')
        self.assertEqual(parsed.reply_to, 'batch-1')
        self.assertEqual(parsed.file_reference, FileReference('resource-1', 'sample.txt', 12))
        self.assertNotIn('resource-1', repr(parsed))

    def test_malformed_duplicate_unknown_fields_and_bad_sizes_fail_whole_event(self):
        raws = ['{', 'null', '[]', '{"file_key":"a","file_key":"b","file_name":"a.txt"}',
                '{"file_key":"a","file_name":"a.txt","file_size":NaN}', '['*1500+']'*1500]
        for changes in ({'file_key': '../secret'}, {'file_key': 'https://example.invalid/file'},
                        {'file_size': True}, {'file_size': 0}, {'file_size': FILE_LIMIT+1},
                        {'file_size': None}, {'url': 'https://example.invalid'}, {'file_name': None}):
            raws.append(json.dumps({'file_key': 'key', 'file_name': 'sample.txt', **changes}))
        for raw in raws:
            with self.subTest(raw=raw[:60]), self.assertRaises(BridgeError):
                parse_file_reference(raw)

    def test_windows_names_and_unverified_types_are_rejected(self):
        for name in ('../a.txt', 'a/b.txt', 'a\\b.txt', 'NUL.txt', 'con.txt', 'COM1.txt',
                     'a.txt:stream', 'a?.txt', 'a*.txt', 'a\x00.txt', 'a\u202e.txt', 'a.txt ',
                     ' a.txt', 'a.pdf', 'a.png', 'a.docx', 'a.txt.exe', 'a'*121+'.txt'):
            with self.subTest(name=name), self.assertRaises(BridgeError):
                parse_file_reference(json.dumps({'file_key': 'key', 'file_name': name}))

    def test_full_utf8_content_is_validated_and_code_is_inert_original_text(self):
        self.assertEqual(validate_text_file(b'\xef\xbb\xbfhello\r\n'), 'hello\r\n')
        self.assertIn('<script>', validate_text_file(b'<script>example()</script>\n/new'))
        for data in (b'', b' ', b'\x00', b'hello\x81', b'hi\x1b[0m', b'a'*(FILE_LIMIT+1), b'\xff\xfea\x00'):
            with self.assertRaises(BridgeError):
                validate_text_file(data)


class DraftTests(TextFixture):
    def setUp(self):
        super().setUp()
        self.source = MemorySource()
        self.gateway = Gateway(self.store, self.catalog, FeishuConfig('app','synthetic','tenant',self.allowed), Mock(),
            executor='browser_text', poe_policy=self.policy, parameters_enabled=True,
            attachment_drafts=True, resource_source=self.source)
        self.service = self.gateway.service
        self.drafts = self.gateway.attachment_drafts

    def start(self, mid='batch-1'):
        self.anchor = mid
        result = self.send('/files new', mid=mid)
        self.assertTrue(result['ok'], result)
        self.draft_id = result['draft_id']
        return result

    def add(self, data=b'non-sensitive test\n', name='sample.txt', mid='file-1', parent=None, expected='actual'):
        key = 'key-' + mid
        self.source.files[key] = (data, len(data) if expected == 'actual' else expected)
        result = self.gateway.accept(file_event(mid, name, key, self.anchor if parent is None else parent))
        return result

    def rows(self, table):
        with closing(self.store.connect()) as c:
            return [dict(row) for row in c.execute('SELECT * FROM '+table)]

    def token(self):
        result = self.send('/files review')
        self.assertTrue(result['ok'], result)
        return re.search(r'/files confirm ([0-9a-f]{12})', result['text']).group(1)

    def ready(self):
        self.start(); result=self.add(); self.drafts.poll_once()
        self.send('/files question 读取文件中的测试代号。')
        return result

    def test_complete_local_draft_seals_original_bytes_question_parameters_without_poe_spend(self):
        policy_bytes=self.path.read_bytes()
        self.start()
        data=b'\xef\xbb\xbf'+('测试代号：海星73。\r\n').encode('utf-8')
        added=self.add(data)
        self.assertEqual(self.source.calls, [])
        self.drafts.poll_once()
        self.send('/files question 只回复附件中的测试代号。')
        token=self.token()
        result=self.send('/files confirm '+token)
        self.assertTrue(result['ok'], result)
        draft=self.rows('attachment_drafts')[0]
        self.assertEqual(draft['state'], 'SEALED')
        manifest=json.loads(draft['manifest'])
        self.assertEqual(manifest['files'][0]['sha256'], hashlib.sha256(data).hexdigest())
        self.assertEqual(self.drafts._path(added['file_id']).read_bytes(), data)
        self.assertEqual(manifest['parameter_version'], 1)
        self.assertEqual(manifest['scope'], self.scope.key())
        self.assertFalse(manifest['poe_upload_enabled'])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.path.read_bytes(), policy_bytes)
        self.assertIsNone(self.rows('attachment_files')[0]['file_key'])
        self.assertTrue(all(r['chat_id']=='chat-alice' for r in self.rows('outbox')))

    def test_file_and_confirmation_redelivery_are_idempotent(self):
        self.ready()
        duplicate=self.add()
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(len(self.rows('attachment_files')), 1)
        self.assertFalse(self.drafts.poll_once())
        token=self.token()
        original=self.send('/files confirm '+token, mid='confirm-1')
        repeated=self.send('/files confirm '+token, mid='confirm-1')
        self.assertTrue(repeated['duplicate'])
        self.assertEqual(original['manifest_sha256'], repeated['manifest_sha256'])
        self.assertEqual(len(self.source.calls), 1)
        self.assertEqual(self.used(), 0)

    def test_files_require_explicit_exact_draft_parent_and_never_bind_by_recency(self):
        self.anchor='absent'
        self.assertEqual(self.add()['code'], 'FILE_DRAFT_REQUIRED')
        self.start()
        self.assertEqual(self.add(mid='wrong-parent', parent='other-message')['code'], 'FILE_REPLY_TO_DRAFT_REQUIRED')
        self.send('/files clear'); self.drafts.sweep(); self.start('batch-2')
        self.assertEqual(self.add(mid='old-parent', parent='batch-1')['code'], 'FILE_REPLY_TO_DRAFT_REQUIRED')
        self.assertEqual(self.source.calls, [])
        self.assertEqual(self.rows('attachment_files'), [])

    def stage(self, mid='unquoted-file', name='sample.txt', data=b'non-sensitive test\n'):
        key='key-'+mid
        self.source.files[key]=(data,len(data))
        return self.gateway.accept(file_event(mid=mid,name=name,key=key,parent=None))

    def bind(self, parent='unquoted-file', token=None, mid='bind-file'):
        payload=event('/files add '+(token if token is not None else self.draft_id[:12]),message_id=mid)
        payload['event']['message']['parent_id']=parent
        return self.gateway.accept(payload)

    def test_unquoted_file_cannot_download_or_seal_until_explicit_file_reply(self):
        self.start(); added=self.stage()
        self.assertTrue(added['awaiting_binding']); self.assertFalse(added['download_queued'])
        self.assertEqual(self.rows('attachment_files')[0]['state'],'UNBOUND')
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(self.source.calls,[])
        self.send('/files question 只回复测试代号。')
        self.assertEqual(self.send('/files review')['code'],'FILE_BATCH_NOT_READY')
        self.assertTrue(self.bind()['ok']); self.assertTrue(self.drafts.poll_once())
        self.assertEqual(self.source.calls,[('unquoted-file','key-unquoted-file')])
        self.assertEqual(self.rows('attachment_files')[0]['state'],'READY')
        self.assertTrue(self.send('/files confirm '+self.token())['ok'])
        self.assertEqual(self.used(),0); self.assertEqual(self.rows('tasks'),[])

    def test_binding_requires_both_current_batch_code_and_exact_file_reply(self):
        self.start(); self.stage()
        for parent,token,code in ((None,None,'FILE_BIND_REPLY_TO_FILE_REQUIRED'),
                                  ('other-file',None,'FILE_BIND_SOURCE_NOT_PENDING'),
                                  ('unquoted-file','bad','FILE_BIND_BATCH_MISMATCH'),
                                  ('unquoted-file','0'*12,'FILE_BIND_BATCH_MISMATCH')):
            with self.subTest(parent=parent,token=token):
                result=self.bind(parent,token,mid='binding-'+str(parent)+str(token))
                self.assertEqual(result['code'],code)
        self.assertEqual(self.rows('attachment_files')[0]['state'],'UNBOUND')
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(self.source.calls,[])

    def test_binding_duplicate_events_and_second_commands_never_requeue(self):
        self.start(); self.stage()
        self.assertTrue(self.stage()['duplicate'])
        self.assertTrue(self.bind()['ok']); self.assertTrue(self.bind()['duplicate'])
        self.assertEqual(self.bind(mid='second-command')['code'],'FILE_BIND_SOURCE_NOT_PENDING')
        self.drafts.poll_once()
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(len(self.source.calls),1)
        self.assertEqual(len(self.rows('attachment_files')),1)

    def test_unbound_file_is_not_transferable_to_new_batch(self):
        self.start(); self.stage(); old_code=self.draft_id[:12]
        self.send('/files clear'); self.start('batch-2')
        self.assertEqual(self.bind(token=old_code)['code'],'FILE_BIND_BATCH_MISMATCH')
        self.assertEqual(self.bind(mid='new-code')['code'],'FILE_BIND_SOURCE_NOT_PENDING')
        self.assertIsNone(self.rows('attachment_files')[0]['file_key'])
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(self.source.calls,[])

    def test_binding_checks_original_sender_chat_and_live_context(self):
        self.start(); self.stage()
        for key,value in (('chat_id','other-chat'),('sender','bob')):
            payload=event('/files add '+self.draft_id[:12],message_id='wrong-'+key)
            payload['event']['message']['parent_id']='unquoted-file'
            if key=='sender': payload['event']['sender']['sender_id']['open_id']=value
            else: payload['event']['message'][key]=value
            self.assertIsNone(self.gateway.accept(payload))
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_settings SET version=version+1')
        self.assertEqual(self.bind()['code'],'FILE_DRAFT_CONTEXT_CHANGED')
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(self.source.calls,[])

    def test_unbound_metadata_survives_restart_without_download_and_expires(self):
        self.start(); self.stage(); self.drafts.recover()
        self.assertFalse(self.drafts.poll_once())
        self.assertEqual(self.rows('attachment_files')[0]['state'],'UNBOUND')
        expires=self.rows('attachment_drafts')[0]['expires_at']
        with patch('bridge.attachment_drafts.time.time',return_value=expires+1):
            self.drafts.sweep()
        row=self.rows('attachment_files')[0]
        self.assertEqual(row['state'],'EXPIRED'); self.assertIsNone(row['file_key'])
        self.assertEqual(self.source.calls,[]); self.assertEqual(list(self.drafts.directory.iterdir()),[])

    def test_unbound_staging_is_bounded_and_unrelated_invalid_file_does_not_block_batch(self):
        self.start()
        self.assertEqual(self.stage(name='unknown.pdf')['code'],'FILE_TXT_ONLY')
        self.assertEqual(self.rows('attachment_drafts')[0]['state'],'OPEN')
        for i in range(3): self.assertTrue(self.stage(mid='staged-'+str(i),name=str(i)+'.txt')['ok'])
        self.assertEqual(self.stage(mid='fourth',name='fourth.txt')['code'],'FILE_BATCH_COUNT_EXCEEDED')
        self.assertEqual(self.stage(mid='duplicate-name',name='0.txt')['code'],'FILE_BATCH_COUNT_EXCEEDED')
        self.assertEqual(len(self.rows('attachment_files')),3)
        self.assertFalse(self.drafts.poll_once()); self.assertEqual(self.source.calls,[])

    def test_staging_invalidates_old_confirmation_and_named_failure_clears_unbound_keys(self):
        self.ready(); token=self.token()
        self.stage(mid='later-file',name='later.txt')
        self.assertEqual(self.send('/files confirm '+token)['code'],'FILE_DRAFT_CONFIRMATION_STALE')
        self.assertEqual(self.gateway.accept(file_event(mid='bad-bound',name='unknown.pdf'))['code'],'FILE_TXT_ONLY')
        pending=self.rows('attachment_files')[-1]
        self.assertEqual(pending['state'],'FAILED'); self.assertIsNone(pending['file_key'])
        self.assertFalse(self.drafts.poll_once())

    def test_other_sender_chat_tenant_app_and_group_never_download(self):
        self.start()
        cases=[]
        for change in ('user','chat','tenant','app','group'):
            payload=file_event(mid=change)
            if change=='user': payload['event']['sender']['sender_id']['open_id']='bob'
            if change=='chat': payload['event']['message']['chat_id']='other-chat'
            if change=='tenant': payload['header']['tenant_key']='other'
            if change=='app': payload['header']['app_id']='other'
            if change=='group': payload['event']['message']['chat_type']='group'
            cases.append(payload)
        for payload in cases: self.assertIsNone(self.gateway.accept(payload))
        self.assertFalse(self.drafts.poll_once())
        self.assertEqual(self.source.calls, [])

    def test_active_draft_prevents_partial_text_send_and_setting_or_topic_changes(self):
        self.start()
        for command in ('answer this', '/new', '/set verbosity "high"'):
            self.assertEqual(self.send(command)['code'], 'FILE_DRAFT_ACTIVE')
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.used(), 0)
        self.send('/files clear')
        self.assertTrue(self.send('ordinary text after cancellation')['ok'])
        self.assertEqual(self.used(), 1)

    def test_unsupported_file_or_mixed_post_blocks_whole_named_batch(self):
        self.start(); self.add()
        result=self.gateway.accept(file_event(mid='bad', name='unknown.pdf'))
        self.assertEqual(result['code'], 'FILE_TXT_ONLY')
        self.assertEqual(self.rows('attachment_drafts')[0]['state'], 'BLOCKED')
        self.assertFalse(self.drafts.poll_once())
        self.send('/files clear'); self.start('batch-2')
        payload=event(message_id='post-resource')
        payload['event']['message'].update(parent_id='batch-2',message_type='post',
            content=json.dumps({'content':[[{'tag':'text','text':'do not send only this'}, {'tag':'img','image_key':'private-key'}]]}))
        self.assertFalse(self.gateway.accept(payload)['ok'])
        self.assertEqual(self.rows('attachment_drafts')[-1]['state'], 'BLOCKED')
        self.assertEqual(self.rows('tasks'), [])

    def test_invalid_content_failure_discards_part_and_never_retries_or_sends_fragment(self):
        self.start(); self.add(b'valid prefix\n\xff')
        self.drafts.poll_once()
        row=self.rows('attachment_files')[0]
        self.assertEqual(row['state'], 'FAILED')
        self.assertEqual(row['error'], 'FILE_UTF8_REQUIRED')
        self.assertIsNone(row['file_key'])
        self.assertEqual(list(self.drafts.directory.iterdir()), [])
        self.assertFalse(self.drafts.poll_once())
        self.assertEqual(len(self.source.calls), 1)
        self.assertEqual(self.rows('tasks'), [])

    def test_streaming_bound_rejects_one_extra_byte_and_closes_response(self):
        self.start(); self.add(b'x'*(FILE_LIMIT+10000), expected=None)
        self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[0]['error'], 'FILE_SIZE_REJECTED')
        self.assertTrue(self.source.streams[0].closed)
        self.assertTrue(all(0<n<=CHUNK_SIZE for n in self.source.streams[0].reads))
        self.assertEqual(list(self.drafts.directory.iterdir()), [])

    def test_truncated_or_declared_length_mismatch_is_not_ready(self):
        self.start(); self.add(b'hello', expected=10)
        self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[0]['error'], 'FILE_RESOURCE_LENGTH_MISMATCH')
        self.assertEqual(list(self.drafts.directory.iterdir()), [])

    def test_batch_total_count_duplicate_names_and_content_are_enforced(self):
        self.start(); self.add(b'a'*FILE_LIMIT, name='a.txt'); self.drafts.poll_once()
        self.add(b'b'*FILE_LIMIT, name='b.txt', mid='file-2'); self.drafts.poll_once()
        self.add(b'c', name='c.txt', mid='file-3'); self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[-1]['error'], 'FILE_BATCH_SIZE_EXCEEDED')
        self.send('/files clear'); self.drafts.sweep(); self.start('batch-2')
        self.add(name='SAMPLE.txt', mid='file-4')
        self.assertEqual(self.add(name='sample.txt',mid='file-5')['code'], 'FILE_DUPLICATE_NAME')
        self.send('/files clear'); self.drafts.sweep(); self.start('batch-3')
        self.add(mid='file-6'); self.drafts.poll_once()
        self.add(name='other.txt', mid='file-7'); self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[-1]['error'], 'FILE_DUPLICATE_CONTENT')
        self.send('/files clear'); self.drafts.sweep(); self.start('batch-4')
        for n in range(3): self.assertTrue(self.add(str(n).encode(),name=f'{n}.txt',mid=f'count-{n}')['ok'])
        self.assertEqual(self.add(name='extra.txt',mid='count-4')['code'], 'FILE_BATCH_COUNT_EXCEEDED')

    def test_review_requires_all_files_and_question_and_token_expires(self):
        self.start(); self.add()
        self.assertEqual(self.send('/files review')['code'], 'FILE_DRAFT_QUESTION_REQUIRED')
        self.send('/files question question')
        self.assertEqual(self.send('/files review')['code'], 'FILE_BATCH_NOT_READY')
        self.drafts.poll_once(); token=self.token()
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_drafts SET confirm_expires=?',(time.time()-1,))
        self.assertEqual(self.send('/files confirm '+token)['code'], 'FILE_DRAFT_CONFIRMATION_STALE')
        self.assertEqual(self.rows('attachment_drafts')[0]['state'], 'OPEN')

    def test_edited_question_or_added_file_invalidates_previous_confirmation(self):
        self.ready(); token=self.token()
        self.send('/files question changed')
        self.assertEqual(self.send('/files confirm '+token)['code'], 'FILE_DRAFT_CONFIRMATION_STALE')
        token=self.token()
        self.add(b'new file',name='second.txt',mid='second')
        self.assertEqual(self.send('/files confirm '+token)['code'], 'FILE_DRAFT_CONFIRMATION_STALE')

    def test_cache_tampering_is_detected_again_at_confirmation(self):
        added=self.ready(); token=self.token()
        self.drafts._path(added['file_id']).write_bytes(b'changed')
        self.assertEqual(self.send('/files confirm '+token)['code'], 'FILE_CACHE_CHANGED')
        self.assertEqual(self.rows('attachment_drafts')[0]['state'], 'OPEN')
        self.assertEqual(self.rows('tasks'), [])

    def test_cancel_during_stream_drops_partial_cache_without_queued_poe_question(self):
        self.start(); self.add(b'a'*20000)
        self.source.before_read=lambda: self.send('/files clear',mid='cancel-once')
        self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[0]['state'], 'CANCELLED')
        self.assertEqual(list(self.drafts.directory.iterdir()), [])
        self.assertEqual(self.rows('tasks'), [])

    def test_expiry_clears_cache_resource_keys_question_and_manifest(self):
        self.ready(); self.send('/files confirm '+self.token())
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_drafts SET expires_at=?',(time.time()-1,))
        self.drafts.sweep()
        draft=self.rows('attachment_drafts')[0]
        self.assertEqual(draft['state'], 'EXPIRED')
        self.assertEqual(draft['question'], '')
        self.assertIsNone(draft['manifest'])
        self.assertEqual(list(self.drafts.directory.iterdir()), [])

    def test_restart_marks_inflight_download_failed_without_network_retry(self):
        self.start(); added=self.add()
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_files SET state='DOWNLOADING'")
        self.drafts._path(added['file_id'],'part').write_bytes(b'partial')
        restarted=AttachmentDrafts(Store(self.store.path),self.policy,self.source)
        restarted.recover()
        self.assertEqual(self.rows('attachment_files')[0]['error'], 'FILE_DOWNLOAD_INTERRUPTED')
        self.assertEqual(list(self.drafts.directory.iterdir()), [])
        self.assertFalse(restarted.poll_once())
        self.assertEqual(self.source.calls, [])

    def test_context_change_or_access_revocation_stops_before_resource_request(self):
        self.start(); self.add()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_settings SET version=version+1')
        self.drafts.poll_once()
        self.assertEqual(self.source.calls, [])
        self.assertEqual(self.rows('attachment_files')[0]['error'], 'FILE_DRAFT_CONTEXT_CHANGED')
        self.send('/files clear'); self.start('batch-2'); self.add(mid='second')
        self.access.write_text('[]',encoding='utf-8')
        self.drafts.poll_once()
        self.assertEqual(self.source.calls, [])

    def test_network_failure_is_fixed_code_and_never_echoes_exception_or_resource_key(self):
        self.start(); self.add()
        self.source.failure=RuntimeError('synthetic-secret-and-resource-details')
        self.drafts.poll_once()
        text='\n'.join(r['content'] for r in self.rows('outbox'))
        self.assertIn('FILE_DOWNLOAD_FAILED',text)
        self.assertNotIn('synthetic-secret',text)
        self.assertNotIn('key-file-1',text)
        self.assertFalse(self.drafts.poll_once())

    def test_ready_drafts_survive_restart_and_unrelated_cache_files_are_not_deleted(self):
        self.ready()
        unrelated=self.drafts.directory/'not-managed.txt';unrelated.write_bytes(b'untouched')
        restarted=AttachmentDrafts(Store(self.store.path),self.policy,self.source);restarted.recover()
        self.assertEqual(self.rows('attachment_files')[0]['state'],'READY')
        self.assertEqual(unrelated.read_bytes(),b'untouched')
        self.assertTrue(self.send('/files confirm '+self.token())['ok'])

    def test_hardlink_cannot_supply_cache_content_or_delete_external_file(self):
        added=self.ready()
        cache=self.drafts._path(added['file_id']);cache.unlink()
        outside=self.root/'outside.txt';outside.write_bytes(b'untouched')
        os.link(outside,cache)
        self.assertEqual(self.send('/files review')['code'],'FILE_CACHE_PATH_REJECTED')
        self.assertEqual(outside.read_bytes(),b'untouched')

    def test_schema_five_upgrade_preserves_old_rows_and_authorization(self):
        before={t:self.rows(t) for t in ('principals','tasks','outbox','poe_text_grants','poe_text_settings')}
        policy=self.path.read_bytes()
        with self.store.transaction() as c:
            c.execute('DROP TABLE attachment_files');c.execute('DROP TABLE attachment_drafts')
            c.execute("UPDATE meta SET value='5' WHERE key='schema_version'")
        Store(self.store.path)
        for t,rows in before.items(): self.assertEqual(self.rows(t),rows)
        self.assertEqual(self.path.read_bytes(),policy)
        self.assertEqual(self.rows('attachment_drafts'),[])

    def test_restarting_without_draft_flag_cannot_silently_drop_active_files(self):
        self.start()
        for executor in ('browser_text','local_mock'):
            with self.assertRaisesRegex(BridgeError,'FILE_DRAFTS_PENDING_USE_FLAG'):
                Gateway(self.store,self.catalog,self.gateway.config,Mock(),executor=executor,
                        poe_policy=self.policy,parameters_enabled=executor=='browser_text')
        self.assertEqual(self.rows('tasks'),[])

    def test_flag_is_off_by_default_and_cannot_enable_files_in_mock_executor(self):
        gateway=Gateway(self.store,self.catalog,self.gateway.config,Mock(),executor='browser_text',
                        poe_policy=self.policy,parameters_enabled=True)
        self.assertIsNone(gateway.attachment_drafts)
        self.assertEqual(gateway.accept(file_event())['code'],'POE_TEXT_ATTACHMENTS_UNAVAILABLE')
        with self.assertRaisesRegex(BridgeError,'FILE_DRAFTS_REQUIRE_OWNER_PARAMETERS'):
            Gateway(self.store,self.catalog,self.gateway.config,Mock(),attachment_drafts=True)
        self.assertEqual(self.source.calls,[])

    def test_deadline_stops_slow_stream_and_does_not_leave_a_ready_partial_file(self):
        self.start();self.add(b'x'*20000)
        clock=[100.0]
        self.source.before_read=lambda: clock.__setitem__(0,121.0)
        with patch('bridge.attachment_drafts.time.monotonic',side_effect=lambda:clock[0]):
            self.drafts.poll_once()
        self.assertEqual(self.rows('attachment_files')[0]['error'],'FILE_DOWNLOAD_CANCELLED_OR_TIMED_OUT')
        self.assertEqual(list(self.drafts.directory.iterdir()),[])

    def test_expired_authorization_and_pending_text_prevent_new_draft(self):
        self.send('ordinary text')
        self.assertEqual(self.send('/files new')['code'],'FILE_DRAFT_PENDING_TEXT_TASK')
        with self.store.transaction() as c:
            c.execute("UPDATE tasks SET state='CANCELLED'")
        with patch('bridge.attachment_drafts.time.time',return_value=self.policy['expires_at']+1):
            self.assertEqual(self.send('/files new')['code'],'FILE_DRAFT_AUTHORIZATION_EXPIRED')
        self.assertEqual(self.rows('attachment_drafts'),[])


class ResourceResponse(io.BytesIO):
    def __init__(self,body=b'hello',status=200,headers=None):
        super().__init__(body);self.status=status;self.headers=Message();self.read_calls=0
        for key,value in (headers if headers is not None else [('Content-Type','text/plain'),('Content-Length','5')]):
            self.headers[key]=value
    def geturl(self): return 'https://open.feishu.cn/open-apis/im/v1/messages/message-1/resources/file-1?type=file'
    def read(self,n=-1): self.read_calls+=1;return super().read(n)


@unittest.skipUnless(importlib.util.find_spec('lark_oapi'), 'Optional SDK is not installed')
class ResourceTransportTests(unittest.TestCase):
    def setUp(self):
        import lark_oapi as lark
        from lark_oapi.core.enum import AccessTokenType
        network_guard=patch('requests.request',side_effect=AssertionError('OFFLINE_TEST_NETWORK_FORBIDDEN'))
        network_guard.start();self.addCleanup(network_guard.stop)
        self.client=lark.Client.builder().app_id('synthetic-app').app_secret('synthetic-secret').build()
        self.auth_calls=[]
        def verify(conf,req,option):
            self.auth_calls.append(req)
            option.tenant_access_token='synthetic-token'
            req.token_types={AccessTokenType.TENANT}
        self.verify_patch=patch('lark_oapi.core.token.verify',side_effect=verify)
        self.verify_patch.start();self.addCleanup(self.verify_patch.stop)
        self.opener=Mock();self.source=FeishuResourceSource(self.client,opener=self.opener)

    def test_pinned_official_builder_fixed_origin_streaming_and_response_close(self):
        response=ResourceResponse();self.opener.open.return_value=response
        with self.source.open('message-1','file-1') as (stream,length):
            self.assertEqual(stream.read(3),b'hel');self.assertEqual(length,5)
        self.assertTrue(response.closed)
        req=self.opener.open.call_args.args[0]
        self.assertEqual(req.full_url,response.geturl())
        self.assertEqual(req.get_header('Authorization'),'Bearer synthetic-token')
        self.assertEqual(self.opener.open.call_args.kwargs,{'timeout':8})
        self.assertEqual(self.auth_calls[0].queries,[('type','file')])

    def test_origin_identifiers_and_redirect_handler_cannot_exfiltrate_token(self):
        for mid,key in (('../bad','file-1'),('message-1','https://evil.invalid/')):
            with self.assertRaises(BridgeError),self.source.open(mid,key): pass
        self.assertFalse(self.opener.open.called)
        self.client.im.v1.message_resource.config.domain='https://evil.invalid'
        with self.assertRaisesRegex(BridgeError,'ORIGIN_REJECTED'),self.source.open('message-1','file-1'): pass
        self.assertFalse(self.opener.open.called)
        self.assertIsNone(NoRedirect().redirect_request(None,None,302,'',{},'https://evil.invalid'))

    def test_bad_http_headers_are_rejected_before_body_read_and_always_closed(self):
        cases=[('Content-Type','application/json'),('Content-Type','image/png'),
               ('Content-Encoding','gzip'),('Content-Length',str(FILE_LIMIT+1)),
               ('Content-Length','-1'),('Content-Length','1,2')]
        for key,value in cases:
            headers=[('Content-Type','text/plain'),(key,value)] if key!='Content-Type' else [(key,value)]
            response=ResourceResponse(headers=headers);self.opener.open.return_value=response
            with self.subTest(key=key,value=value),self.assertRaises(BridgeError),self.source.open('message-1','file-1'): pass
            self.assertTrue(response.closed);self.assertEqual(response.read_calls,0)
        response=ResourceResponse(headers=[('Content-Type','text/plain'),('Content-Length','5'),('Content-Length','5')])
        self.opener.open.return_value=response
        with self.assertRaises(BridgeError),self.source.open('message-1','file-1'): pass
        self.assertTrue(response.closed)

    def test_permission_redirect_and_server_errors_are_redacted_and_not_retried(self):
        for status,code in ((403,'PERMISSION_REQUIRED'),(302,'REDIRECT_REJECTED'),(500,'HTTP_ERROR')):
            body=io.BytesIO(b'synthetic-private-response')
            self.opener.open.side_effect=HTTPError('https://example.invalid',status,'synthetic-private-response',Message(),body)
            with self.assertRaisesRegex(BridgeError,code),self.source.open('message-1','file-1'): pass
            self.assertTrue(body.closed)
        body=io.BytesIO(b'{"code":99991672,"msg":"synthetic-private-details"}')
        self.opener.open.side_effect=HTTPError('https://example.invalid',400,'',Message(),body)
        with self.assertRaisesRegex(BridgeError,'PERMISSION_REQUIRED'),self.source.open('message-1','file-1'): pass
        self.assertTrue(body.closed)
