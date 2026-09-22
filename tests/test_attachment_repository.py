from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import re
import shutil
import time
import unittest
import uuid
from unittest.mock import patch

from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_repository import AttachmentJobRepository, EXECUTOR, MODE, PREVIEW_SCHEMA
from bridge.domain import BridgeError, Incoming, Scope
from bridge.feishu_files import FileReference
from bridge.poe_test import ENTRY
from bridge.poe_text import OwnerTextService, history_hash
from test_attachment_drafts import MemorySource
from test_owner_text import TextFixture


class RepositoryFixture(TextFixture):
    def setUp(self):
        super().setUp()
        self.source = MemorySource()
        self.drafts = AttachmentDrafts(self.store, self.policy, self.source)
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy,
                                       parameters_enabled=True, attachment_drafts=self.drafts)
        self.draft_id = self.send('/files new', mid='file-batch')['draft_id']
        self.source.files['synthetic-file'] = (b'synthetic upload preview\n', 25)
        added = self.service.handle(Incoming(self.scope, 'attachment-1', '', 'file',
            file_reference=FileReference('synthetic-file', 'sample.txt'), reply_to='file-batch'))
        self.assertTrue(added['ok'], added)
        self.file_id = added['file_id']
        self.drafts.poll_once()
        self.assertTrue(self.send('/files question 只回复测试代号。')['ok'])
        review = self.send('/files review')
        self.assertTrue(review['ok'], review)
        token = re.search(r'/files confirm ([0-9a-f]{12})', review['text']).group(1)
        sealed = self.send('/files confirm ' + token)
        self.assertTrue(sealed['ok'], sealed)
        self.manifest_hash = sealed['manifest_sha256']
        with closing(self.store.connect()) as c:
            c.executescript(PREVIEW_SCHEMA)
        self.preview_health = {**self.health, 'executor': EXECUTOR, 'mode': MODE, 'heartbeat': time.time()}
        self.store.set_health(self.preview_health)
        self.repo = AttachmentJobRepository(self.store, self.drafts)

    def rows(self, table):
        with closing(self.store.connect()) as c:
            return [dict(r) for r in c.execute('SELECT * FROM ' + table)]

    def approve(self):
        return self.repo.approve(self.draft_id, self.manifest_hash, confirmed=True)

    def enqueue(self, grant=None, mid='upload-command'):
        grant = grant or self.approve()
        return self.repo.enqueue(Incoming(self.scope, mid, '/files send ' + grant), grant)

    def claim_upload(self, task_id):
        return self.repo.claim(task_id, run_id=self.preview_health['run_id'], native_session='7' * 32,
            tab_id=12, document_id='synthetic-document', target_url=ENTRY, observed_history_sha256=history_hash([]))

    @staticmethod
    def transfer_request(transfer, seq):
        offer = transfer.offer
        return {'transfer_id': offer['transfer_id'], 'context_id': offer['context_id'], 'tab_id': 12,
                'document_id': 'synthetic-document', 'seq': seq}


class AttachmentRepositoryTests(RepositoryFixture):
    def test_valid_upload_grant_reports_expiry_at_its_exact_deadline_without_changes(self):
        grant = self.approve()
        original = self.rows('attachment_upload_grants')
        deadline = original[0]['expires']
        with self.store.transaction() as c:
            with patch('bridge.attachment_repository.time.time', return_value=deadline - 0.001):
                self.assertEqual(self.repo._grant(c, grant, self.policy)['id'], grant)
            for now in (deadline, deadline + 885.531):
                with self.subTest(now=now), patch('bridge.attachment_repository.time.time', return_value=now):
                    with self.assertRaisesRegex(BridgeError, '^ATTACHMENT_UPLOAD_GRANT_EXPIRED$'):
                        self.repo._grant(c, grant, self.policy)
        self.assertEqual(self.rows('attachment_upload_grants'), original)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.used(), 0)

    def test_revoked_or_changed_upload_authority_is_not_misreported_as_only_expired(self):
        grant = self.approve()
        deadline = self.rows('attachment_upload_grants')[0]['expires']
        for sql in ('UPDATE attachment_upload_grants SET revoked=1',
                    "UPDATE attachment_upload_grants SET revoked=0,policy_hash='changed'"):
            with self.store.transaction() as c:
                c.execute(sql)
                with patch('bridge.attachment_repository.time.time', return_value=deadline + 1):
                    with self.assertRaisesRegex(BridgeError, '^ATTACHMENT_UPLOAD_GRANT_INVALID$'):
                        self.repo._grant(c, grant, self.policy)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.used(), 0)

    def test_production_executor_cannot_activate_preview_or_create_authority(self):
        self.store.set_health(self.health)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_PREVIEW_GATEWAY_REQUIRED'): self.approve()
        self.assertEqual(self.rows('attachment_upload_grants'), [])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.rows('meta')[0]['value'], '6')

    def test_explicit_exact_upload_confirmation_is_separate_and_does_not_charge(self):
        before = self.path.read_bytes()
        for confirmed in (False, 1, None):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_UPLOAD_CONFIRMATION_REQUIRED'):
                self.repo.approve(self.draft_id, self.manifest_hash, confirmed=confirmed)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_REVIEW_CHANGED'):
            self.repo.approve(self.draft_id, '0' * 64, confirmed=True)
        grant = self.approve()
        self.assertNotEqual(grant, self.policy['grant_id'])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.path.read_bytes(), before)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_ALREADY_AUTHORIZED'): self.approve()

    def test_atomic_enqueue_freezes_routing_files_question_and_charges_once(self):
        original_owner = self.rows('principals')
        grant = self.approve(); first = self.enqueue(grant); again = self.enqueue(grant)
        self.assertEqual(first['task_id'], again['task_id'])
        self.assertTrue(again['duplicate'])
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('tasks')), 1)
        snapshot = json.loads(self.rows('tasks')[0]['snapshot'])
        self.assertEqual(snapshot['reply_chat_id'], self.scope.chat_id)
        self.assertEqual(snapshot['question'], '只回复测试代号。')
        self.assertEqual(snapshot['manifest_sha256'], self.manifest_hash)
        self.assertEqual(snapshot['attachments'][0]['id'], self.file_id)
        self.assertEqual(self.rows('attachment_upload_grants')[0]['consumed_task_id'], first['task_id'])
        self.assertEqual(self.rows('principals'), original_owner)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_UPLOAD_GRANT_CONSUMED'): self.enqueue(grant, mid='new-message')
        self.assertEqual(self.used(), 1)

    def test_cross_owner_wrong_message_format_and_reused_source_are_rejected(self):
        grant = self.approve()
        for msg in (Incoming(Scope('app', 'tenant', 'alice', 'other-chat'), 'foreign', '/files send ' + grant),
                    Incoming(self.scope, 'bad', '/files send ' + grant, source_kind='post'),
                    Incoming(self.scope, 'bad', 'different question')):
            with self.assertRaises(BridgeError): self.repo.enqueue(msg, grant)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SOURCE_MESSAGE_REUSED'):
            self.repo.enqueue(Incoming(self.scope, 'file-batch', '/files send ' + grant), grant)
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.rows('tasks'), [])

    def test_concurrent_duplicate_events_cannot_double_charge(self):
        grant = self.approve()
        def submit(_): return self.enqueue(grant)
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit, range(4)))
        self.assertEqual(len({r['task_id'] for r in results}), 1)
        self.assertEqual(sum(bool(r.get('duplicate')) for r in results), 3)
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('poe_text_jobs')), 1)

    def test_concurrent_distinct_events_share_one_single_use_grant(self):
        grant = self.approve()
        def submit(index):
            try: return self.enqueue(grant, mid='distinct-' + str(index))
            except BridgeError as exc: return {'code': exc.code}
        with ThreadPoolExecutor(max_workers=4) as pool:
            results = list(pool.map(submit, range(4)))
        self.assertEqual(sum(r.get('ok') is True for r in results), 1)
        self.assertEqual(sum(r.get('code') == 'ATTACHMENT_UPLOAD_GRANT_CONSUMED' for r in results), 3)
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('tasks')), 1)

    def test_sql_failure_rolls_back_task_ordinal_grant_and_inbound(self):
        grant = self.approve()
        with self.store.transaction() as c:
            c.execute("CREATE TRIGGER synthetic_failure BEFORE UPDATE OF used ON poe_text_grants "
                      "BEGIN SELECT RAISE(ABORT,'synthetic failure'); END")
        with self.assertRaises(Exception): self.enqueue(grant)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.rows('poe_text_jobs'), [])
        self.assertEqual(self.rows('attachment_upload_jobs'), [])
        self.assertIsNone(self.rows('attachment_upload_grants')[0]['consumed_task_id'])
        self.assertFalse(any(r['message_id'] == 'upload-command' for r in self.rows('inbound')))
        self.assertEqual(self.used(), 0)

    def test_exhausted_expired_revoked_or_changed_batches_do_not_create_tasks(self):
        grant = self.approve()
        with self.store.transaction() as c: c.execute('UPDATE poe_text_grants SET used=max_messages')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TEXT_BUDGET_EXHAUSTED'): self.enqueue(grant)
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_grants SET used=0')
            c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaises(BridgeError): self.enqueue(grant)
        with self.store.transaction() as c:
            c.execute('UPDATE attachment_upload_grants SET revoked=0,expires=?', (time.time() - 1,))
        with self.assertRaises(BridgeError): self.enqueue(grant)
        self.assertEqual(self.rows('tasks'), [])
        self.assertEqual(self.used(), 0)

    def test_local_file_or_metadata_change_is_caught_before_enqueue(self):
        grant = self.approve()
        original = self.drafts._path(self.file_id).read_bytes()
        self.drafts._path(self.file_id).write_bytes(b'changed')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_CACHE_CHANGED'): self.enqueue(grant)
        self.drafts._path(self.file_id).write_bytes(original)
        with self.store.transaction() as c: c.execute("UPDATE attachment_files SET source_message_id='different'")
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_FILE_SET_CHANGED'): self.enqueue(grant)
        self.assertEqual(self.used(), 0)

    def test_claim_binds_observed_document_history_and_has_no_second_lease(self):
        task_id = self.enqueue()['task_id']
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_HISTORY_CHANGED'):
            self.repo.claim(task_id, run_id=self.preview_health['run_id'], native_session='7' * 32,
                tab_id=12, document_id='synthetic-document', target_url=ENTRY, observed_history_sha256='0' * 64)
        self.assertEqual(self.rows('tasks')[0]['state'], 'QUEUED')
        claim = self.claim_upload(task_id)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TASK_ALREADY_CLAIMED'): self.claim_upload(task_id)
        self.assertEqual(self.rows('tasks')[0]['lease'], claim['lease'])
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'BOUND')
        self.assertEqual(self.used(), 1)

    def test_database_authority_detects_ordinal_snapshot_binding_and_document_changes(self):
        claim = self.claim_upload(self.enqueue()['task_id'])
        transfer = self.repo.begin_transfer(claim)
        cases = [
            ("UPDATE poe_text_jobs SET ordinal=2", (), 'ATTACHMENT_TASK_ORDINAL_INVALID'),
            ("UPDATE tasks SET snapshot='{}'", (), 'ATTACHMENT_TASK_CHANGED'),
            ("UPDATE poe_execution SET document_id='changed'", (), 'ATTACHMENT_EXECUTION_CHANGED'),
            ("UPDATE attachment_files SET state='CANCELLED'", (), 'ATTACHMENT_FILE_SET_CHANGED')]
        for sql, args, code in cases:
            with self.subTest(code=code), self.store.transaction() as c:
                c.execute('SAVEPOINT synthetic_tamper'); c.execute(sql, args)
                with self.assertRaisesRegex(BridgeError, code): self.repo._bound(c, claim)
                c.execute('ROLLBACK TO synthetic_tamper'); c.execute('RELEASE synthetic_tamper')
        self.assertTrue(self.repo.authority(claim)['upload_authorized'])
        transfer.cancel()

    def test_open_is_persistent_once_and_cannot_be_reconstructed(self):
        claim = self.claim_upload(self.enqueue()['task_id'])
        transfer = self.repo.begin_transfer(claim)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSFER_ALREADY_STARTED'): self.repo.begin_transfer(claim)
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'TRANSFERRING')
        transfer.cancel()
        replacement = AttachmentJobRepository(self.store, self.drafts)
        with self.assertRaises(BridgeError): replacement.begin_transfer(claim)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)

    def test_revocation_mid_stream_discards_bytes_and_persists_review_without_refund(self):
        claim = self.claim_upload(self.enqueue()['task_id']); transfer = self.repo.begin_transfer(claim)
        self.assertEqual(transfer.request(self.transfer_request(transfer, 0))['kind'], 'begin')
        request = self.transfer_request(transfer, 1)
        with self.store.transaction() as c: c.execute('UPDATE attachment_upload_grants SET revoked=1')
        with self.assertRaises(BridgeError): transfer.request(request)
        self.assertEqual((transfer.state, transfer.buffered_bytes), ('FAILED', 0))
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)
        self.assertEqual(len(self.rows('review_audit')), 1)

    def test_gateway_restart_marks_previous_run_for_review_without_requeue(self):
        claim = self.claim_upload(self.enqueue()['task_id'])
        self.assertEqual(self.repo.recover_previous_run(), 0)
        self.store.set_health({**self.preview_health, 'run_id': uuid.uuid4().hex})
        self.assertEqual(self.repo.recover_previous_run(), 1)
        self.assertEqual(self.repo.recover_previous_run(), 0)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.rows('tasks')[0]['lease'], claim['lease'])
        self.assertEqual(self.used(), 1)

    def test_stale_claim_cannot_cancel_another_native_session(self):
        claim = self.claim_upload(self.enqueue()['task_id'])
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_CLAIM_INVALID'):
            self.repo.hold({**claim, 'native_session': '9' * 32})
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        self.repo.hold(claim)
        self.repo.hold(claim)
        self.assertEqual(len(self.rows('review_audit')), 1)
        self.assertEqual(self.used(), 1)

    def test_malformed_persisted_binding_is_held_on_recovery_without_replay(self):
        self.claim_upload(self.enqueue()['task_id'])
        with self.store.transaction() as c: c.execute("UPDATE attachment_upload_jobs SET binding='null'")
        self.assertEqual(self.repo.recover_previous_run(), 1)
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['error'], 'ATTACHMENT_BINDING_INVALID_ON_RECOVERY')
        self.assertEqual(self.used(), 1)

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: repository pipe NOT verified')
    def test_sqlite_authorized_original_cache_bytes_reach_javascript_receiver(self):
        claim = self.claim_upload(self.enqueue()['task_id']); transfer = self.repo.begin_transfer(claim)
        offer, frames = transfer.offer, []
        while transfer.state != 'DONE':
            frames.append(transfer.request(self.transfer_request(transfer, len(frames))))
        # The harness accepts a trusted test clock; preserve all actual frames
        # and the offer, including their original deadline and context digest.
        now = int(time.time() * 1000)
        from test_attachment_transfer import ROOT
        from bridge.native_protocol import write_message, read_message
        import io, subprocess
        stream = io.BytesIO(); write_message(stream, {'offer': offer, 'now_ms': now})
        for frame in frames: write_message(stream, frame)
        proc = subprocess.run([shutil.which('node'), str(ROOT / 'tests/attachment_transfer_receiver.mjs')],
                              input=stream.getvalue(), capture_output=True, timeout=10)
        result = read_message(io.BytesIO(proc.stdout))
        self.assertEqual(proc.returncode, 0, result); self.assertFalse(proc.stderr)
        self.assertTrue(result['ok'])
        self.assertEqual(result['files'][0]['sha256'], self.rows('attachment_files')[0]['sha256'])
        self.assertEqual(transfer.buffered_bytes, 0)
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'], 'BYTES_TRANSFERRED')
        self.assertEqual(self.rows('tasks')[0]['state'], 'RUNNING')
        self.assertEqual(self.used(), 1)
        transfer.cancel()  # byte transfer is not a completed Poe question
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')

    def test_failure_to_persist_end_never_returns_end_and_keeps_review(self):
        claim = self.claim_upload(self.enqueue()['task_id']); transfer = self.repo.begin_transfer(claim)
        transfer.request(self.transfer_request(transfer, 0)); transfer.request(self.transfer_request(transfer, 1))
        request = self.transfer_request(transfer, 2)
        with patch.object(self.repo, 'transferred', side_effect=BridgeError('SYNTHETIC_STORAGE_FAILURE')):
            with self.assertRaisesRegex(BridgeError, 'SYNTHETIC_STORAGE_FAILURE'): transfer.request(request)
        self.assertEqual(transfer.state, 'FAILED')
        self.assertEqual(self.rows('tasks')[0]['state'], 'NEEDS_REVIEW')
        self.assertEqual(self.used(), 1)


if __name__ == '__main__': unittest.main()
