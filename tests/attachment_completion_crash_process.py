"""Commit barriers in an owned synthetic child, never a registered/live Host."""
from contextlib import contextmanager
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from bridge.attachment_completion import AttachmentCompletionSession, answer_ui, complete_request
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_file_selection import selection_request, result_request
from bridge.attachment_question_submit import submit_request
from bridge.attachment_repository import AttachmentJobRepository
from bridge.attachment_store import AttachmentStore7
from bridge.domain import BridgeError
from bridge.native_protocol import read_message, write_message
from bridge.poe_text import load_text_policy
from test_attachment_upload_intent import request_for


def main():
    root = Path(sys.argv[1]).resolve()
    marker = root / '.local/attachment-completion-crash.marker'
    if root == ROOT or ROOT.is_relative_to(root):
        return 2
    if not marker.is_file() or marker.read_bytes() != b'SYNTHETIC_ATTACHMENT_COMPLETION_CRASH\n':
        return 2
    policy, owner = load_text_policy(root, 'app')
    if owner['app_id'] != 'app' or owner['user_id'] != 'alice':
        return 2
    store = AttachmentStore7(root / '.local/state.sqlite3')
    repo = AttachmentJobRepository(store, AttachmentDrafts(store, policy, None))
    msg = read_message(sys.stdin.buffer)
    if (type(msg) is not dict or set(msg) != {'job', 'fault'}
            or msg['fault'] not in ('before_commit', 'after_commit')):
        return 2
    job, fault = msg['job'], msg['fault']

    def receive(expected):
        if read_message(sys.stdin.buffer) != expected:
            raise BridgeError('SYNTHETIC_COMPLETION_RELEASE_REQUIRED')

    with AttachmentCompletionSession(repo) as host:
        offer = host.start_transfer(job['task_id'], tab_id=job['tab_id'],
            document_id=job['document_id'], target_url=job['target_url'],
            observed_history_sha256=job['history_sha256'])
        frames = []
        for seq in range(20):
            frame = host.request({'transfer_id': offer['transfer_id'], 'context_id': offer['context_id'],
                'tab_id': job['tab_id'], 'document_id': job['document_id'], 'seq': seq})
            frames.append(frame)
            if frame['kind'] == 'end':
                break
        if frames[-1]['kind'] != 'end':
            return 2
        host.record_upload_intent(request_for(job, offer, frames[0]['manifest']))
        permit = host.authorize_file_selection(selection_request(host._intent_record, job, 'a' * 32))
        host.record_file_selection(result_request(permit, job))
        with store.transaction() as c:
            snapshot = json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?', (job['task_id'],)).fetchone()[0])
        host.authorize_question_submit(submit_request(host._intent_record, host._selection_record,
            job, snapshot, 'f' * 32))
        write_message(sys.stdout.buffer, {'checkpoint': 'SUBMITTED'})
        receive({'action': 'complete'})
        time.sleep(0.52)  # The production collector requires >= 500 ms stability.
        ui = answer_ui('https://poe.com/chat/synthetic1234', 'message-1001', 'message-1002', '海星73', 3)
        request = complete_request(host._submit_record, job, ui, 'e' * 32, 500)
        original, once = store.transaction, [True]

        def assert_result_in(connection):
            task = connection.execute('SELECT state,result FROM tasks WHERE id=?', (job['task_id'],)).fetchone()
            assert tuple(task) == ('SUCCEEDED', '[Poe / GPT-5.4-Nano]\n海星73')
            assert connection.execute('SELECT COUNT(*) FROM review_audit WHERE object_id=? AND object_type IN (?,?)',
                (job['task_id'], 'attachment_answer_complete', 'attachment_batch_completed')).fetchone()[0] == 2

        def barrier(stage):
            write_message(sys.stdout.buffer, {'checkpoint': stage, 'transaction_result_present': True})
            receive({'action': 'release'})

        @contextmanager
        def transaction():
            chosen = once[0]
            once[0] = False
            with original() as c:
                yield c
                if chosen and fault == 'before_commit':
                    assert c.in_transaction
                    assert_result_in(c)
                    barrier('BEFORE_COMMIT')
            if chosen and fault == 'after_commit':
                # Check a separate connection after the actual commit/close.
                with original() as persisted:
                    assert_result_in(persisted)
                barrier('AFTER_COMMIT')

        with host._mutex:
            store.transaction = transaction
            try:
                reply = host.complete_answer(request)
            finally:
                store.transaction = original
        write_message(sys.stdout.buffer, reply)  # Must never be reached by a crash test.
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
