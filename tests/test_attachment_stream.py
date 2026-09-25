import base64
from dataclasses import asdict, replace
import io
import json
import os
from pathlib import Path
import tempfile
import tracemalloc
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge.attachment_stream import (
    AttachmentSpool, AttachmentStream, BATCH_LIMIT, CHUNK_BYTES, FILE_COUNT,
    FILE_LIMIT, FORMAT, TransferBinding, WIRE_FRAME_LIMIT, MAX_CHUNK_BYTES,
)
from bridge.domain import BridgeError
from bridge.native_protocol import read_message, write_message


def binding(**updates):
    return replace(TransferBinding('app', 'tenant', 'actual-user', 'private-chat',
                                   'internal-draft', 'draft', 'question-batch'), **updates)


class SizedSource:
    """Generate bytes only when read; never keep a large synthetic payload."""

    def __init__(self, size, *, short_reads=None):
        self.remaining = size
        self.max_read = 0
        self.read_calls = 0
        self.short_reads = short_reads

    def read(self, count):
        if not 0 < count <= CHUNK_BYTES:
            raise AssertionError('unbounded attachment read')
        self.max_read = max(self.max_read, count)
        self.read_calls += 1
        amount = min(self.remaining, count, self.short_reads or count)
        self.remaining -= amount
        return b'\x93' * amount


class ReadTracker:
    """Observe actual local file reads without retaining their contents."""

    def __init__(self, raw, stats):
        self.raw = raw
        self.stats = stats
        stats['open'] += 1
        stats['max_open'] = max(stats['max_open'], stats['open'])

    def read(self, count):
        if not 0 < count <= CHUNK_BYTES:
            raise AssertionError('unbounded local attachment read')
        self.stats['max_read'] = max(self.stats['max_read'], count)
        self.stats['reads'] += 1
        part = self.raw.read(count)
        self.stats['bytes'] += len(part)
        return part

    def fileno(self):
        return self.raw.fileno()

    def close(self):
        if not self.raw.closed:
            self.stats['open'] -= 1
        self.raw.close()


class AttachmentStreamTests(unittest.TestCase):
    def test_negotiated_64k_transfers_all_five_30mb_files_with_bounded_native_frames(self):
        for _ in range(5):
            self.receive(FILE_LIMIT)
        self.spool.freeze(task_id='task-64k')
        stream=AttachmentStream(self.spool,binding=self.spool.binding,chunk_bytes=MAX_CHUNK_BYTES)
        chunks=total=largest=0
        for frame in iter(stream.next_frame,None):
            largest=max(largest,len(json.dumps(frame).encode('utf-8')))
            if frame['kind']=='chunk':
                chunks+=1;total+=frame['size'];self.assertLessEqual(frame['size'],MAX_CHUNK_BYTES)
            if frame['kind']=='begin':self.assertEqual(frame['chunk_bytes'],MAX_CHUNK_BYTES)
        self.assertEqual((chunks,total),(2290,150_000_000))
        self.assertLess(largest,WIRE_FRAME_LIMIT)
        self.assertEqual(stream.state,'DONE')
        print(json.dumps({'negotiated_64k_offline':{'chunks':chunks,'bytes':total,'largest_frame':largest,'poe_verified':False}}))

    def test_negotiated_chunk_size_cannot_change_mid_stream_or_accept_arbitrary_sizes(self):
        self.receive(70000);self.spool.freeze(task_id='task-64k')
        for invalid in (True,65537,131072,1):
            with self.assertRaisesRegex(BridgeError,'CHUNK_LIMIT'):
                AttachmentStream(self.spool,binding=self.spool.binding,chunk_bytes=invalid)
        stream=AttachmentStream(self.spool,binding=self.spool.binding,chunk_bytes=MAX_CHUNK_BYTES)
        stream.next_frame()
        with self.assertRaisesRegex(BridgeError,'CHUNK_LIMIT'):stream.next_frame(limit=65537)
        self.assertEqual(stream.next_frame()['size'],65536)
        stream.cancel()
        with self.assertRaisesRegex(BridgeError,'TRANSFER_CLOSED'):stream.next_frame()

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='bridge-attachment-stream-')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / 'service-spool'
        self.spool = AttachmentSpool(self.root, binding())

    def receive(self, size=3, **fields):
        return self.spool.receive(SizedSource(size), name=fields.pop('name', 'arbitrary.unknown'),
                                  mime=fields.pop('mime', 'application/x-whatever'), **fields)

    def stream(self, spool=None):
        spool = spool or self.spool
        spool.freeze(task_id='task-1')
        return AttachmentStream(spool, binding=spool.binding)

    def finish(self, stream):
        frames = []
        while (frame := stream.next_frame()) is not None:
            frames.append(frame)
        return frames

    def test_contract_constants_use_decimal_30mb_per_file(self):
        self.assertEqual((FILE_LIMIT, FILE_COUNT, BATCH_LIMIT), (30_000_000, 5, 150_000_000))

    def test_arbitrary_types_duplicate_and_path_looking_names_only_are_metadata(self):
        original = '../../same.audio-archive.any'
        one = self.receive(7, name=original, mime='made-up/format')
        two = self.receive(11, name=original, mime='')
        self.assertNotEqual(one.file_id, two.file_id)
        for item in (one, two):
            path = self.spool.file_path(item.file_id)
            self.assertEqual(path.name, item.file_id + '.bin')
            self.assertEqual(path.parent.parent, self.root.resolve())
            self.assertEqual(path.stat().st_size, item.actual_size)
        frames = self.finish(self.stream())
        self.assertEqual([f['name'] for f in frames[0]['files']], [original, original])
        self.assertEqual([f['mime'] for f in frames[0]['files']], ['made-up/format', ''])
        self.assertEqual(frames[-1]['total_bytes'], 18)
        for frame in frames:
            text = json.dumps(frame)
            for forbidden in ('sha256', 'md5', 'checksum', 'fingerprint', str(self.root)):
                self.assertNotIn(forbidden, text)
        self.spool.cleanup()

    def test_zero_byte_files_allowed_with_zero_and_unknown_declared_size(self):
        self.receive(0, declared_size=0)
        self.receive(0)
        frames = self.finish(self.stream())
        self.assertEqual([frame['kind'] for frame in frames], ['begin', 'file_end', 'file_end', 'end'])
        self.assertEqual(frames[-1]['total_bytes'], 0)
        self.spool.cleanup()

    def test_known_declared_oversize_rejected_before_read(self):
        for invalid in (FILE_LIMIT + 1, -1, True, 5.0, '5'):
            source = SizedSource(0)
            with self.subTest(invalid=invalid), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_REJECTED'):
                self.spool.receive(source, name='a', declared_size=invalid)
            self.assertEqual(source.read_calls, 0)
        self.assertEqual(self.spool.files, ())

    def test_actual_limit_plus_one_rejected_and_previous_file_preserved(self):
        existing = self.receive(7)
        source = SizedSource(FILE_LIMIT + 1)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_REJECTED'):
            self.spool.receive(source, name='too-large')
        self.assertEqual(self.spool.files, (existing,))
        path = self.spool.file_path(existing.file_id)
        self.assertEqual(list(path.parent.iterdir()), [path])
        self.assertEqual(path.stat().st_size, 7)
        self.assertLessEqual(source.max_read, CHUNK_BYTES)

    def test_declared_short_and_long_data_leave_ready_files_untouched(self):
        existing = self.receive(9)
        for actual, declared in ((4, 5), (6, 5), (1, 0)):
            with self.subTest(actual=actual), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_MISMATCH'):
                self.spool.receive(SizedSource(actual), name='bad', declared_size=declared)
            self.assertEqual(self.spool.files, (existing,))
        self.assertEqual(len(list(self.spool.file_path(existing.file_id).parent.iterdir())), 1)

    def test_sixth_file_refused_without_read_and_removing_one_allows_new_file(self):
        files = [self.receive(1, name='same') for _ in range(5)]
        source = SizedSource(1)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_COUNT_REJECTED'):
            self.spool.receive(source, name='sixth')
        self.assertEqual(source.read_calls, 0)
        self.assertEqual(self.spool.files, tuple(files))
        self.spool.remove(files[2].file_id)
        self.receive(2, name='replacement')
        self.assertEqual(len(self.spool.files), 5)
        self.assertEqual(self.spool.total_bytes, 6)

    def test_failed_source_and_invalid_read_response_remove_partial_file(self):
        class BadSource:
            def __init__(self, mode):
                self.calls = 0
                self.mode = mode

            def read(self, count):
                self.calls += 1
                if self.calls == 1:
                    return b'part'
                if self.mode == 'raise':
                    raise OSError('synthetic download interruption')
                return None if self.mode == 'none' else b'x' * (count + 1)

        item = self.receive(3)
        path = self.spool.file_path(item.file_id)
        for mode in ('raise', 'none', 'oversized-read'):
            with self.subTest(mode=mode), self.assertRaises(BridgeError):
                self.spool.receive(BadSource(mode), name='interrupted')
            self.assertEqual(list(path.parent.iterdir()), [path])
            self.assertEqual(self.spool.files, (item,))

    def test_server_generated_name_collision_never_removes_existing_file(self):
        item = self.receive(8)
        path = self.spool.file_path(item.file_id)
        source = SizedSource(4)
        with patch('bridge.attachment_stream.uuid.uuid4', return_value=SimpleNamespace(hex=item.file_id)):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_FILE_ALREADY_REGISTERED'):
                self.spool.receive(source, name='second')
        self.assertEqual(path.stat().st_size, 8)
        self.assertEqual(self.spool.files, (item,))
        self.assertEqual(source.read_calls, 0)

    def test_preallocated_server_id_uses_exclusive_path_and_rejects_unsafe_reference(self):
        file_id = '7' * 32
        item = self.spool.receive(SizedSource(8), name='../display-only', file_id=file_id)
        self.assertEqual(item.file_id, file_id)
        directory = self.spool.file_path(file_id).parent
        occupied_id = '8' * 32
        occupied = directory / (occupied_id + '.bin')
        occupied.write_bytes(b'existing')
        source = SizedSource(5)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_RECEIVE_FAILED'):
            self.spool.receive(source, name='new', file_id=occupied_id)
        self.assertEqual(occupied.stat().st_size, 8)
        self.assertEqual(source.read_calls, 0)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_REFERENCE_INVALID'):
            self.spool.receive(SizedSource(0), name='new', file_id='../outside')

    def test_short_reads_are_accumulated_to_declared_size(self):
        item = self.spool.receive(SizedSource(57, short_reads=3), name='opaque', declared_size=57)
        self.assertEqual(item.actual_size, 57)
        self.assertTrue(item.complete)

    def test_draft_scope_freezes_task_without_replacing_user_or_conversation(self):
        self.receive()
        initial = self.spool.binding
        self.assertIsNone(initial.task_id)
        self.spool.freeze(task_id='real-task')
        self.assertEqual(self.spool.binding, replace(initial, task_id='real-task'))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BINDING_MISMATCH'):
            AttachmentStream(self.spool, binding=replace(self.spool.binding, user_id='another-user'))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BINDING_MISMATCH'):
            AttachmentStream(self.spool, binding=replace(self.spool.binding, conversation_id='another-topic'))
        self.assertEqual(self.spool.state, 'FROZEN')

    def test_freeze_requires_task_and_file_and_blocks_further_mutation(self):
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_EMPTY'):
            self.spool.freeze(task_id='a')
        item = self.receive()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TASK_REQUIRED'):
            self.spool.freeze()
        self.spool.freeze(task_id='a')
        for action in (lambda: self.receive(), lambda: self.spool.remove(item.file_id),
                       lambda: self.spool.freeze(task_id='b')):
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_FROZEN'):
                action()

    def test_foreign_file_ids_and_path_traversal_cannot_be_resolved(self):
        other = AttachmentSpool(self.root, binding(user_id='other'))
        foreign = other.receive(SizedSource(3), name='same')
        for file_id in (foreign.file_id, '../outside', str(self.root), ''):
            with self.subTest(file_id=file_id), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_FILE_NOT_OWNED'):
                self.spool.file_path(file_id)
        other.cancel()
        other.cleanup()

    def test_order_offsets_limit_eof_and_terminal_state(self):
        items = [self.receive(11), self.receive(0), self.receive(9)]
        stream = self.stream()
        frames = []
        while (frame := stream.next_frame(limit=4)) is not None:
            frames.append(frame)
        self.assertEqual([frame['seq'] for frame in frames], list(range(len(frames))))
        self.assertEqual(frames[0]['format'], FORMAT)
        self.assertEqual(frames[0]['binding'], asdict(self.spool.binding))
        self.assertEqual([f['file_id'] for f in frames if f['kind'] == 'file_end'],
                         [item.file_id for item in items])
        for item in items:
            chunks = [f for f in frames if f['kind'] == 'chunk' and f['file_id'] == item.file_id]
            offset = 0
            for chunk in chunks:
                self.assertEqual(chunk['offset'], offset)
                self.assertEqual(len(base64.b64decode(chunk['data'], validate=True)), chunk['size'])
                self.assertLessEqual(chunk['size'], 4)
                offset += chunk['size']
                self.assertNotIn('binding', chunk)
                self.assertNotIn('files', chunk)
            self.assertEqual(offset, item.actual_size)
        self.assertEqual(stream.state, 'DONE')
        with patch.object(self.spool, '_open_file', side_effect=AssertionError('terminal reread')):
            self.assertIsNone(stream.next_frame())
            self.assertIsNone(stream.next_frame())
            self.assertIsNone(stream.cancel())
        self.spool.cleanup()

    def test_bad_chunk_limit_does_not_start_or_consume_transfer(self):
        self.receive()
        stream = self.stream()
        for limit in (0, -1, CHUNK_BYTES + 1, True, 3.5):
            with self.subTest(limit=limit), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_CHUNK_LIMIT_INVALID'):
                stream.next_frame(limit=limit)
        self.assertEqual(stream.next_frame()['kind'], 'begin')
        stream.cancel()
        self.spool.cleanup()

    def test_frozen_or_active_files_cannot_be_cleaned_or_reopened(self):
        self.receive()
        self.spool.freeze(task_id='a')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_IN_USE'):
            self.spool.cleanup()
        stream = AttachmentStream(self.spool, binding=self.spool.binding)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_IN_USE'):
            self.spool.cleanup()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSFER_ACTIVE'):
            self.spool.cancel()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_NOT_READY'):
            AttachmentStream(self.spool, binding=self.spool.binding)
        stream.cancel()
        self.spool.cleanup()

    def test_cancel_closes_current_file_and_only_cleans_its_own_batch(self):
        first = self.receive(CHUNK_BYTES * 2)
        other = AttachmentSpool(self.root, binding(user_id='other'))
        other_file = other.receive(SizedSource(4), name='other')
        path = self.spool.file_path(first.file_id)
        stream = self.stream()
        stream.next_frame()
        stream.next_frame()
        self.assertEqual(stream.cancel()['kind'], 'abort')
        self.assertIsNone(stream._reader)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_TRANSFER_CLOSED'):
            stream.next_frame()
        self.spool.cleanup()
        self.spool.cleanup()
        self.assertFalse(path.exists())
        self.assertTrue(other.file_path(other_file.file_id).exists())
        other.cancel()
        other.cleanup()

    def test_cleanup_does_not_delete_unregistered_files(self):
        item = self.receive()
        directory = self.spool.file_path(item.file_id).parent
        unrelated = directory / 'not-registered'
        unrelated.touch()
        self.spool.cancel()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_CLEANUP_FAILED'):
            self.spool.cleanup()
        self.assertTrue(unrelated.exists())
        unrelated.unlink()
        self.spool.cleanup()

    def test_file_length_change_before_start_fails_without_end(self):
        for changed_size in (0, 12):
            spool = AttachmentSpool(self.root, binding())
            item = spool.receive(SizedSource(9), name='opaque')
            spool.freeze(task_id='a')
            with spool.file_path(item.file_id).open('r+b') as writer:
                writer.truncate(changed_size)
            stream = AttachmentStream(spool, binding=spool.binding)
            self.assertEqual(stream.next_frame()['kind'], 'begin')
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_MISMATCH'):
                stream.next_frame()
            self.assertEqual(stream.state, 'FAILED')
            self.assertIsNone(stream._reader)
            spool.cleanup()

    def test_eof_growth_during_open_read_prevents_complete(self):
        item = self.receive(6)
        path = self.spool.file_path(item.file_id)
        stream = self.stream()
        stream.next_frame()
        self.assertEqual(stream.next_frame()['size'], 6)
        with path.open('ab') as writer:
            writer.write(b'+')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_MISMATCH'):
            stream.next_frame()
        self.assertEqual(stream.state, 'FAILED')
        self.spool.cleanup()

    def test_early_eof_during_open_read_prevents_complete(self):
        item = self.receive(20)
        path = self.spool.file_path(item.file_id)
        stream = self.stream()
        stream.next_frame()
        stream.next_frame(limit=4)
        with path.open('r+b') as writer:
            writer.truncate(4)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_MISMATCH'):
            stream.next_frame()
        self.assertEqual(stream.state, 'FAILED')
        self.spool.cleanup()

    def test_reparse_point_file_refused_without_opening_target(self):
        item = self.receive()
        path = self.spool.file_path(item.file_id)
        original_lstat = Path.lstat
        actual = path.lstat()

        class Reparse:
            st_mode = actual.st_mode
            st_file_attributes = 0x400

        def lstat(candidate, *args, **kwargs):
            return Reparse() if candidate == path else original_lstat(candidate, *args, **kwargs)

        with patch.object(Path, 'lstat', lstat), patch('bridge.attachment_stream.os.open') as open_file:
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_INVALID'):
                self.spool.freeze(task_id='a')
            open_file.assert_not_called()

    def test_reference_can_restore_trusted_queued_files_with_original_binding(self):
        self.receive(8, name='arbitrary.mov', mime='video/custom')
        self.spool.freeze(task_id='queue-task')
        reference = self.spool.reference()
        self.assertEqual(set(reference), {'storage_id', 'binding', 'files'})
        restored = AttachmentSpool.restore(self.root, reference, binding=self.spool.binding,
                                            submission_state='NOT_SUBMITTED')
        self.assertEqual(restored.binding, self.spool.binding)
        self.assertEqual(restored.files, self.spool.files)
        frames = self.finish(AttachmentStream(restored, binding=restored.binding))
        self.assertEqual(frames[-1]['total_bytes'], 8)
        restored.cleanup()

    def test_open_restore_can_remove_append_and_freeze_without_affecting_ready_files(self):
        first = self.receive(5, name='same')
        second = self.receive(7, name='same')
        second_path = self.spool.file_path(second.file_id)
        original_binding = self.spool.binding
        reference = self.spool.reference()
        self.assertEqual(reference['state'], 'OPEN')
        self.assertIsNone(reference['binding']['task_id'])
        restored = AttachmentSpool.restore(self.root, reference, binding=original_binding,
                                            submission_state='NOT_SUBMITTED')
        self.assertEqual(restored.state, 'OPEN')
        restored.remove(first.file_id)
        self.assertEqual(restored.files, (second,))
        self.assertEqual(second_path.stat().st_size, 7)
        third = restored.receive(SizedSource(9), name='same', mime='anything/new')
        self.assertEqual(restored.files, (second, third))
        restored.freeze(task_id='newly-confirmed-task')
        self.assertEqual(restored.binding, replace(original_binding, task_id='newly-confirmed-task'))
        self.assertNotIn('state', restored.reference())
        frames = self.finish(AttachmentStream(restored, binding=restored.binding))
        self.assertEqual(frames[-1]['total_bytes'], 16)
        restored.cleanup()

    def test_open_reference_can_preserve_empty_draft_and_all_removed_draft(self):
        for remove_existing in (False, True):
            spool = AttachmentSpool(self.root, binding())
            if remove_existing:
                item = spool.receive(SizedSource(3), name='removed')
                spool.remove(item.file_id)
            reference = spool.reference()
            self.assertEqual(reference['files'], [])
            restored = AttachmentSpool.restore(self.root, reference, binding=spool.binding,
                                                submission_state='NOT_SUBMITTED')
            self.assertEqual(restored.state, 'OPEN')
            self.assertEqual(restored.files, ())
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_EMPTY'):
                restored.freeze(task_id='future-task')
            restored.receive(SizedSource(0), name='later-file')
            restored.freeze(task_id='future-task')
            restored.cancel()
            restored.cleanup()

    def test_open_reference_records_no_partial_download(self):
        ready = self.receive(4)
        snapshots = []
        spool = self.spool

        class InterruptedSource:
            calls = 0

            def read(self, count):
                self.calls += 1
                snapshots.append(spool.reference())
                if self.calls == 1:
                    return b'part'
                raise OSError('synthetic interruption before ready')

        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_RECEIVE_FAILED'):
            spool.receive(InterruptedSource(), name='partial')
        self.assertEqual(len(snapshots), 2)
        for snapshot in snapshots:
            self.assertEqual(snapshot['state'], 'OPEN')
            self.assertEqual(snapshot['files'], [asdict(ready)])
        restored = AttachmentSpool.restore(self.root, snapshots[-1], binding=spool.binding,
                                            submission_state='NOT_SUBMITTED')
        self.assertEqual(restored.files, (ready,))
        restored.cancel()
        restored.cleanup()

    def test_open_restore_keeps_any_preassigned_task_and_frozen_binding(self):
        spool = AttachmentSpool(self.root, binding(task_id='reserved-task'))
        item = spool.receive(SizedSource(5), name='ready')
        restored = AttachmentSpool.restore(self.root, spool.reference(), binding=spool.binding,
                                            submission_state='NOT_SUBMITTED')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BINDING_MISMATCH'):
            restored.freeze(task_id='other-task')
        self.assertEqual(restored.state, 'OPEN')
        self.assertEqual(restored.files, (item,))
        restored.freeze()
        frozen = AttachmentSpool.restore(self.root, restored.reference(), binding=restored.binding,
                                          submission_state='NOT_SUBMITTED')
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_FROZEN'):
            frozen.remove(item.file_id)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BATCH_FROZEN'):
            frozen.freeze(task_id='other-task')
        self.assertEqual(frozen.binding.task_id, 'reserved-task')
        frozen.cancel()
        frozen.cleanup()

    def test_open_restore_rejects_unknown_submission_and_unready_metadata(self):
        self.receive()
        reference = self.spool.reference()
        for state in ('UNKNOWN', 'SUBMIT_INTENT', 'SUBMITTED', None):
            with self.subTest(state=state), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SUBMISSION_NOT_SAFE'):
                AttachmentSpool.restore(self.root, reference, binding=self.spool.binding,
                                         submission_state=state)
        changed = json.loads(json.dumps(reference))
        changed['files'][0]['complete'] = False
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_NOT_READY'):
            AttachmentSpool.restore(self.root, changed, binding=self.spool.binding,
                                     submission_state='NOT_SUBMITTED')
        for state in ('SENDING', 'DONE', 'CANCELLED', 'FAILED', None):
            changed = dict(reference, state=state)
            with self.subTest(state=state), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_REFERENCE_INVALID'):
                AttachmentSpool.restore(self.root, changed, binding=self.spool.binding,
                                         submission_state='NOT_SUBMITTED')

    def test_open_restore_empty_reference_still_requires_owned_existing_directory(self):
        reference = self.spool.reference()
        self.spool.cancel()
        self.spool.cleanup()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_INVALID'):
            AttachmentSpool.restore(self.root, reference, binding=self.spool.binding,
                                     submission_state='NOT_SUBMITTED')

    def test_reference_unavailable_after_transfer_start_and_terminal_states(self):
        self.receive()
        stream = self.stream()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_REFERENCE_UNAVAILABLE'):
            self.spool.reference()
        self.finish(stream)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_REFERENCE_UNAVAILABLE'):
            self.spool.reference()
        self.spool.cleanup()
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_REFERENCE_UNAVAILABLE'):
            self.spool.reference()

    def test_restore_rejects_unknown_submission_foreign_owner_and_unsafe_paths(self):
        self.receive()
        self.spool.freeze(task_id='queue-task')
        reference = self.spool.reference()
        for state in ('UNKNOWN', 'SUBMIT_INTENT', 'SUBMITTED', None):
            with self.subTest(state=state), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SUBMISSION_NOT_SAFE'):
                AttachmentSpool.restore(self.root, reference, binding=self.spool.binding,
                                         submission_state=state)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_BINDING_MISMATCH'):
            AttachmentSpool.restore(self.root, reference, binding=replace(self.spool.binding, user_id='other'),
                                     submission_state='NOT_SUBMITTED')
        for field in ('storage_id', 'file_id'):
            changed = json.loads(json.dumps(reference))
            if field == 'storage_id':
                changed[field] = '../outside'
            else:
                changed['files'][0][field] = '../../outside'
            with self.subTest(field=field), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_REFERENCE_INVALID'):
                AttachmentSpool.restore(self.root, changed, binding=self.spool.binding,
                                         submission_state='NOT_SUBMITTED')

    def test_restore_requires_explicit_complete_metadata_and_actual_file_size(self):
        item = self.receive(9)
        self.spool.freeze(task_id='queue-task')
        reference = self.spool.reference()
        for field in reference['files'][0]:
            changed = json.loads(json.dumps(reference))
            del changed['files'][0][field]
            with self.subTest(missing=field), self.assertRaisesRegex(BridgeError, 'ATTACHMENT_STORAGE_REFERENCE_INVALID'):
                AttachmentSpool.restore(self.root, changed, binding=self.spool.binding,
                                         submission_state='NOT_SUBMITTED')
        with self.spool.file_path(item.file_id).open('r+b') as writer:
            writer.truncate(7)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_SIZE_MISMATCH'):
            AttachmentSpool.restore(self.root, reference, binding=self.spool.binding,
                                     submission_state='NOT_SUBMITTED')

    def test_actual_five_30mb_files_stream_through_native_frames_with_bounded_reads(self):
        stats = {'open': 0, 'max_open': 0, 'reads': 0, 'max_read': 0, 'bytes': 0}
        native_bytes = frame_count = max_frame = 0
        tracemalloc.start()
        try:
            for _ in range(5):
                source = SizedSource(FILE_LIMIT)
                item = self.spool.receive(source, name='same.any-type', mime='unknown/opaque',
                                           declared_size=FILE_LIMIT)
                self.assertEqual(item.actual_size, FILE_LIMIT)
                self.assertEqual(self.spool.file_path(item.file_id).stat().st_size, FILE_LIMIT)
                self.assertLessEqual(source.max_read, CHUNK_BYTES)
            self.assertEqual(self.spool.total_bytes, 150_000_000)
            stream = self.stream()
            open_file = self.spool._open_file
            offsets = {item.file_id: 0 for item in self.spool.files}
            finished = []
            with patch.object(self.spool, '_open_file', side_effect=lambda item: ReadTracker(open_file(item), stats)):
                while (frame := stream.next_frame()) is not None:
                    # Exercise the existing length-prefixed Native codec one
                    # frame at a time, not a 200MB BytesIO containing the batch.
                    wire = io.BytesIO()
                    write_message(wire, frame)
                    length = wire.tell()
                    max_frame = max(max_frame, length - 4)
                    self.assertLessEqual(length - 4, WIRE_FRAME_LIMIT)
                    native_bytes += length
                    wire.seek(0)
                    received = read_message(wire, strict=True)
                    self.assertEqual(received['seq'], frame_count)
                    self.assertEqual(wire.read(), b'')
                    frame_count += 1
                    if received['kind'] == 'chunk':
                        size = len(base64.b64decode(received['data'], validate=True))
                        self.assertEqual(size, received['size'])
                        self.assertEqual(received['offset'], offsets[received['file_id']])
                        offsets[received['file_id']] += size
                    elif received['kind'] == 'file_end':
                        self.assertEqual(received['size'], FILE_LIMIT)
                        finished.append(received['file_id'])
                    elif received['kind'] == 'end':
                        self.assertEqual(received['total_bytes'], 150_000_000)
                        self.assertEqual(received['file_count'], 5)
                        self.assertTrue(received['complete'])
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(list(offsets.values()), [FILE_LIMIT] * 5)
        self.assertEqual(finished, [item.file_id for item in self.spool.files])
        self.assertEqual((stats['max_open'], stats['open']), (1, 0))
        self.assertEqual(stats['bytes'], 150_000_000)
        self.assertLessEqual(stats['max_read'], CHUNK_BYTES)
        self.assertLess(peak, 4 * 1024 * 1024)
        self.assertEqual(frame_count, 5 * ((FILE_LIMIT + CHUNK_BYTES - 1) // CHUNK_BYTES + 1) + 2)
        print(json.dumps({'attachment_stream_offline': {'files': 5, 'bytes_per_file': FILE_LIMIT,
              'actual_bytes': stats['bytes'], 'native_frames': frame_count,
              'native_wire_bytes': native_bytes, 'max_frame_bytes': max_frame,
              'max_read_bytes': stats['max_read'], 'max_open_files': stats['max_open'],
              'python_traced_peak_bytes': peak, 'poe_upload_verified': False}}))
        self.spool.cleanup()


if __name__ == '__main__':
    unittest.main()
