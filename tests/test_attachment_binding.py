import copy
import shutil
import unittest

from bridge.attachment_binding import FrozenAttachmentBatch, GuardedAttachmentTransfer
from bridge.attachment_transfer import canonical, sha256
from bridge.domain import BridgeError
from bridge.poe_test import BOT, ENTRY
from test_attachment_transfer import receive_in_node


class Fixture:
    def __init__(self, files=None):
        self.now, self.elapsed = 1000, 0
        self.read_ids, self.authority_reads = [], 0
        files = files or [('first.txt', '合成附件🙂\n'.encode()), ('second.txt', b'B' * 20000)]
        self.data = {f'{i:032x}': data for i, (_, data) in enumerate(files, 1)}
        self.manifest = {'mode': 'attachment_draft_local_v1', 'draft_id': 'a' * 32,
            'scope': 'b' * 64, 'session_id': 'c' * 32, 'bot_id': BOT, 'version': 4,
            'parameter_version': 4, 'parameters': {'web_search': False, 'verbosity': 'low', 'reasoning_effort': 'low'},
            'question': '只回复附件中的测试代号。', 'conversion': 'none', 'poe_upload_enabled': False,
            'files': [{'id': file_id, 'name': name, 'size': len(data), 'sha256': sha256(data),
                       'mime': 'text/plain', 'source_message_id': 'om_synthetic_' + str(i)}
                      for i, ((name, data), file_id) in enumerate(zip(files, self.data), 1)]}
        self.batch = self.freeze()
        self.binding = {'mode': 'poe_attachment_upload_v1', 'scope': 'b' * 64,
            'text_grant_id': 'd' * 32, 'text_policy_sha256': 'e' * 64, 'upload_grant_id': 'f' * 32,
            'sealed_manifest_sha256': self.batch.manifest_sha256, 'task_id': '1' * 32,
            'lease': '2' * 32, 'run_id': '3' * 32, 'native_session': '4' * 32,
            'tab_id': 12, 'document_id': 'synthetic-document', 'target_url': ENTRY,
            'history_sha256': '5' * 64, 'policy_expires_ms': 61000,
            'upload_expires_ms': 51000, 'lease_expires_ms': 41000}
        self.authority = {'binding': self.binding, 'gateway_ready': True, 'heartbeat_ms': 1000,
            'owner_authorized': True, 'upload_authorized': True, 'grant_consumed': True,
            'batch_state': 'SEALED', 'task_state': 'RUNNING', 'execution_phase': 'ATTACHMENT_TRANSFER',
            'cancelled': False}

    def freeze(self, **kwargs):
        return FrozenAttachmentBatch(self.manifest, confirmed_at_ms=900, expires_at_ms=101000, **kwargs)

    def load(self):
        self.authority_reads += 1
        return copy.deepcopy(self.authority)

    def read(self, file_id):
        self.read_ids.append(file_id)
        return self.data[file_id]

    def open(self, **kwargs):
        args = {'load_authority': self.load, 'read_file': self.read,
                'clock': lambda: self.now, 'monotonic': lambda: self.elapsed}
        return GuardedAttachmentTransfer(self.batch, **(args | kwargs))

    def request(self, guard, sequence, **changes):
        offer = guard.offer
        return {'transfer_id': offer['transfer_id'], 'context_id': offer['context_id'],
                'tab_id': 12, 'document_id': 'synthetic-document', 'seq': sequence, **changes}


class AttachmentBindingTests(unittest.TestCase):
    def test_existing_local_manifest_hash_and_copy_are_preserved(self):
        f = Fixture()
        expected = sha256(canonical(f.manifest))
        self.assertEqual(f.batch.manifest_sha256, expected)
        f.manifest['question'] = 'changed'
        f.batch.manifest['files'][0]['sha256'] = '0' * 64
        self.assertEqual(f.batch.manifest_sha256, expected)
        guard = f.open()
        f.binding['tab_id'] = 99
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_BINDING_CHANGED'):
            guard.request(f.request(guard, 0))
        self.assertEqual(guard.buffered_bytes, 0)

    def test_local_confirmation_and_text_grant_do_not_authorize_file_reads(self):
        cases = [('upload_authorized', False), ('upload_authorized', 1), ('grant_consumed', False),
                 ('owner_authorized', False), ('batch_state', 'OPEN'), ('batch_state', 'CANCELLED'),
                 ('task_state', 'QUEUED'), ('execution_phase', 'PREPARED'), ('cancelled', True),
                 ('gateway_ready', False)]
        for key, value in cases:
            with self.subTest(key=key, value=value):
                f = Fixture(); f.authority[key] = value
                with self.assertRaises(BridgeError): f.open()
                self.assertEqual(f.read_ids, [])
        for key, value in [('mode', 'poe_owner_text'), ('upload_grant_id', 'd' * 32),
                           ('scope', '9' * 64), ('sealed_manifest_sha256', '9' * 64),
                           ('tab_id', True), ('target_url', 'https://example.org/'),
                           ('document_id', 'bad/document')]:
            with self.subTest(key=key):
                f = Fixture(); f.binding[key] = value
                with self.assertRaises(BridgeError): f.open()
                self.assertEqual(f.read_ids, [])

    def test_malformed_sealed_manifests_are_rejected_before_any_io(self):
        variants = []
        f = Fixture()
        for key, value in [('poe_upload_enabled', True), ('conversion', 'converted'), ('bot_id', 'other'),
                           ('question', ''), ('scope', None), ('parameter_version', True),
                           ('version', 0), ('parameters', {'web_search': 0}), ('files', [])]:
            item = copy.deepcopy(f.manifest); item[key] = value; variants.append(item)
        for key, value in [('size', True), ('size', 65537), ('mime', 'application/pdf'),
                           ('id', '../path'), ('source_message_id', 'om_\nsecret'), ('sha256', None)]:
            item = copy.deepcopy(f.manifest); item['files'][0][key] = value; variants.append(item)
        item = copy.deepcopy(f.manifest); item['files'][1]['name'] = 'FIRST.txt'; variants.append(item)
        item = copy.deepcopy(f.manifest); item['files'][1]['id'] = item['files'][0]['id']; variants.append(item)
        item = copy.deepcopy(f.manifest); item['files'][1]['source_message_id'] = item['files'][0]['source_message_id']; variants.append(item)
        item = copy.deepcopy(f.manifest); item['files'][0]['file_key'] = 'private-key'; variants.append(item)
        for item in variants:
            with self.subTest(), self.assertRaises(BridgeError):
                FrozenAttachmentBatch(item, confirmed_at_ms=900, expires_at_ms=101000)
        for confirmed, expires in [(True, 2000), (1000, 1000), (900, 1800901), (1000, float('inf'))]:
            with self.subTest(expires=expires), self.assertRaises(BridgeError):
                FrozenAttachmentBatch(f.manifest, confirmed_at_ms=confirmed, expires_at_ms=expires)

    def test_exact_question_parameters_topic_and_file_set_are_committed(self):
        for key, value in [('question', '另一题'), ('parameter_version', 5), ('session_id', '8' * 32),
                           ('version', 5), ('parameters', {'web_search': True, 'verbosity': 'low', 'reasoning_effort': 'low'})]:
            with self.subTest(key=key):
                f = Fixture(); f.manifest[key] = value; f.batch = f.freeze()
                with self.assertRaisesRegex(BridgeError, 'TRANSFER_BATCH_BINDING_CHANGED'): f.open()
                self.assertEqual(f.read_ids, [])
        f = Fixture(); f.manifest['files'].reverse(); f.batch = f.freeze()
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_BATCH_BINDING_CHANGED'): f.open()
        self.assertEqual(f.read_ids, [])

    def test_all_source_bytes_rechecked_and_failure_never_exposes_offer(self):
        for data in (b'changed', b'\xff', b'', b'B' * 20001):
            with self.subTest(size=len(data)):
                f = Fixture(); f.data['2'.zfill(32)] = data
                with self.assertRaises(BridgeError): f.open()
        f = Fixture()
        def missing(_): raise OSError('private path must not be exposed')
        with self.assertRaisesRegex(BridgeError, '^TRANSFER_SOURCE_UNAVAILABLE$'): f.open(read_file=missing)

    def test_revocation_while_reading_never_opens_a_transfer(self):
        f = Fixture()
        def read(file_id):
            data = f.read(file_id)
            f.authority['upload_authorized'] = False
            return data
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_AUTHORITY_REJECTED'): f.open(read_file=read)
        self.assertEqual(len(f.read_ids), 1)

    def test_each_frame_refreshes_authority_and_revocation_discards_rest(self):
        for key, value in [('upload_authorized', False), ('cancelled', True), ('batch_state', 'EXPIRED'),
                           ('task_state', 'NEEDS_REVIEW'), ('execution_phase', 'SUBMIT_INTENT')]:
            with self.subTest(key=key):
                f = Fixture(); guard = f.open(); start = f.authority_reads
                self.assertEqual(guard.request(f.request(guard, 0))['kind'], 'begin')
                self.assertEqual(f.authority_reads, start + 1)
                f.authority[key] = value
                with self.assertRaises(BridgeError): guard.request(f.request(guard, 1))
                self.assertEqual((guard.state, guard.buffered_bytes), ('FAILED', 0))

    def test_all_execution_anchors_and_authority_deadlines_are_pinned(self):
        replacements = {'task_id': '9' * 32, 'lease': '9' * 32, 'run_id': '9' * 32,
            'native_session': '9' * 32, 'text_grant_id': '9' * 32, 'upload_grant_id': '9' * 32,
            'text_policy_sha256': '9' * 64, 'history_sha256': '9' * 64, 'tab_id': 13,
            'document_id': 'new-document', 'target_url': 'https://poe.com/chat/syntheticNewChat',
            'policy_expires_ms': 62000, 'upload_expires_ms': 52000, 'lease_expires_ms': 42000}
        for key, value in replacements.items():
            with self.subTest(key=key):
                f = Fixture(); guard = f.open(); request = f.request(guard, 0)
                f.binding[key] = value
                with self.assertRaisesRegex(BridgeError, 'TRANSFER_BINDING_CHANGED'): guard.request(request)
                self.assertEqual(guard.buffered_bytes, 0)

    def test_foreign_document_offer_out_of_order_and_extra_fields_fail_closed(self):
        for changes in ({'tab_id': True}, {'tab_id': 13}, {'document_id': 'changed'},
                        {'transfer_id': '9' * 32}, {'context_id': '9' * 64}, {'seq': True},
                        {'seq': 1}, {'path': 'private.txt'}):
            with self.subTest(changes=changes):
                f = Fixture(); guard = f.open()
                with self.assertRaises(BridgeError): guard.request(f.request(guard, 0, **changes))
                self.assertEqual(guard.buffered_bytes, 0)
        f = Fixture(); guard = f.open(); req = f.request(guard, 0)
        guard.request(req)
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_REQUEST_OUT_OF_ORDER'): guard.request(req)
        self.assertEqual(guard.buffered_bytes, 0)

    def test_deadline_uses_shortest_permission_lease_and_batch_window(self):
        for field in ('policy_expires_ms', 'upload_expires_ms', 'lease_expires_ms'):
            with self.subTest(field=field):
                f = Fixture(); f.binding[field] = 1200; guard = f.open()
                self.assertEqual(guard.offer['deadline_ms'], 1200)
                req = f.request(guard, 0); f.now = 1200
                with self.assertRaises(BridgeError): guard.request(req)
                self.assertEqual(guard.buffered_bytes, 0)
        f = Fixture(); f.batch = FrozenAttachmentBatch(f.manifest, confirmed_at_ms=900, expires_at_ms=1100)
        guard = f.open(); self.assertEqual(guard.offer['deadline_ms'], 1100)

    def test_monotonic_timeout_clock_rollback_and_stale_gateway_are_terminal(self):
        for change in ('monotonic', 'wall_rollback', 'monotonic_rollback', 'heartbeat', 'future_heartbeat'):
            with self.subTest(change=change):
                f = Fixture(); guard = f.open(); req = f.request(guard, 0)
                if change == 'monotonic': f.elapsed = 30000
                elif change == 'wall_rollback': f.now = 999
                elif change == 'monotonic_rollback': f.elapsed = -1
                elif change == 'heartbeat': f.now = 16000
                else: f.authority['heartbeat_ms'] = 1001
                with self.assertRaises(BridgeError): guard.request(req)
                self.assertEqual(guard.buffered_bytes, 0)

    def test_slow_authority_provider_cannot_make_old_heartbeat_fresh(self):
        f = Fixture()
        def slow():
            snapshot = f.load(); f.now += 15000; f.elapsed += 15000
            return snapshot
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_GATEWAY_STALE'): f.open(load_authority=slow)
        self.assertEqual(f.read_ids, [])

    def test_authority_io_failure_and_cancel_during_callback_never_emit(self):
        f = Fixture(); guard = f.open(); req = f.request(guard, 0)
        def broken(): raise OSError('private record unavailable')
        guard._load_authority = broken
        with self.assertRaisesRegex(BridgeError, '^TRANSFER_AUTHORITY_UNAVAILABLE$'): guard.request(req)
        self.assertEqual(guard.buffered_bytes, 0)
        f = Fixture(); guard = f.open(); req = f.request(guard, 0)
        def cancelled(): guard.cancel(); return f.load()
        guard._load_authority = cancelled
        with self.assertRaisesRegex(BridgeError, 'TRANSFER_CLOSED'): guard.request(req)
        self.assertEqual(guard.buffered_bytes, 0)

    def test_reentrant_request_cannot_release_a_frame_after_failure(self):
        f = Fixture(); guard = f.open(); req = f.request(guard, 0)
        def nested():
            with self.assertRaises(BridgeError): guard.request(req)
            return f.load()
        guard._load_authority = nested
        with self.assertRaises(BridgeError): guard.request(req)
        self.assertEqual((guard.state, guard.buffered_bytes), ('FAILED', 0))

    def test_cancel_disconnect_is_terminal_without_replay_or_partial_finish(self):
        f = Fixture(); guard = f.open(); req = f.request(guard, 1)
        guard.request(f.request(guard, 0)); guard.cancel(); guard.cancel()
        self.assertEqual((guard.state, guard.buffered_bytes), ('CANCELLED', 0))
        with self.assertRaises(BridgeError): guard.request(req)
        with self.assertRaises(BridgeError): _ = guard.offer

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: guarded cross-language pipe NOT verified')
    def test_revocation_after_last_chunk_prevents_whole_batch_release(self):
        f = Fixture(files=[('one.txt', b'one')]); guard = f.open(); offer = guard.offer
        frames = [guard.request(f.request(guard, 0)), guard.request(f.request(guard, 1))]
        f.authority['upload_authorized'] = False
        with self.assertRaises(BridgeError): guard.request(f.request(guard, 2))
        result = receive_in_node(offer, frames)
        self.assertFalse(result['ok'])
        self.assertNotIn('files', result)
        self.assertEqual((guard.buffered_bytes, result['buffered_bytes']), (0, 0))

    @unittest.skipUnless(shutil.which('node'), 'Node unavailable: guarded cross-language pipe NOT verified')
    def test_guarded_host_frames_roundtrip_in_real_javascript_receiver(self):
        f = Fixture(); guard = f.open(); offer, frames = guard.offer, []
        while guard.state != 'DONE':
            frames.append(guard.request(f.request(guard, len(frames))))
        result = receive_in_node(offer, frames)
        self.assertTrue(result['ok'])
        self.assertEqual(result['files'], [{'name': v['name'], 'size': v['size'], 'sha256': v['sha256']}
                                          for v in f.manifest['files']])
        self.assertEqual((guard.buffered_bytes, result['buffered_bytes']), (0, 0))
        wire = canonical([offer, frames]).decode()
        for private_key in ('scope', 'source_message_id', 'question', 'upload_grant_id', 'text_grant_id', 'path', 'file_key'):
            self.assertNotIn('"' + private_key + '"', wire)
        with self.assertRaises(BridgeError):
            guard.request({'transfer_id': offer['transfer_id'], 'context_id': offer['context_id'],
                           'tab_id': 12, 'document_id': 'synthetic-document', 'seq': len(frames)})


if __name__ == '__main__':
    unittest.main()
