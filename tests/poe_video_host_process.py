"""Owned subprocess fault fixture; only explicitly marked temporary synthetic DBs.

Never a production entry point. It performs no browser or network operation.
"""
import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile
import threading
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bridge.attachment_store import AttachmentStore7
from bridge.domain import Scope
from bridge.lock import ProcessLock
from bridge.poe_video_host import VideoHost
from bridge.poe_video_observations import VideoDraft
from bridge.poe_video_request import ENTRY_URL
from bridge.poe_video_result import context_from_request
from bridge.poe_video_service import GENERATION
from bridge.poe_video_storage import VideoRecords


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--root', required=True)
    parser.add_argument('--token', required=True)
    parser.add_argument('--stage', choices=('before_commit', 'after_commit'), required=True)
    args = parser.parse_args()
    root = Path(args.root).resolve(strict=True)
    temporary_root = Path(tempfile.gettempdir()).resolve(strict=True)
    assert root != temporary_root and root.is_relative_to(temporary_root)
    marker = json.loads((root / '.synthetic-video-process.json').read_text(encoding='utf-8'))
    assert marker['kind'] == 'synthetic_video_intent_fault_v1' and marker['token'] == args.token
    assert marker['root'] == str(root) and marker['stage'] == args.stage
    owner = Scope('app_synthetic', 'tenant_synthetic', 'owner_synthetic', 'chat_synthetic')
    store = AttachmentStore7(root / '.local/state.sqlite3')
    records = VideoRecords(store, owner)
    with store.transaction() as c:
        assert c.execute('SELECT COUNT(*) FROM principals').fetchone()[0] == 1
        job = records.require_job(c, marker['task_id'])
        assert job['phase'] == 'PREPARED' and job['request']['payload']['question'] == '合成小河与树林视频。'
        grant = records.find(c, 'grant', id=job['grant_id'])
        assert grant['budget_points'] == 100 and grant['expires'] == 200 and grant['used'] == 1
        execution = records.find(c, 'execution', task_id=marker['task_id'])
        assert execution['lease_token'] == marker['lease']
    context = context_from_request(job['request'], tab_id=execution['tab_id'], document_id=execution['document_id'])
    draft = VideoDraft(context, ENTRY_URL, dict(GENERATION), job['request']['payload']['question'], 0, 0, False, 160000)
    signal = root / '.synthetic-video-process-stage.json'
    def pause():
        temporary = signal.with_suffix('.tmp')
        assert not signal.exists()
        with temporary.open('x', encoding='utf-8', newline='\n') as output:
            json.dump({'stage':args.stage, 'token':args.token, 'synthetic_only':True}, output)
            output.flush(); os.fsync(output.fileno())
        temporary.replace(signal)
        threading.Event().wait(30)
        raise RuntimeError('synthetic parent did not terminate its owned child')
    with ProcessLock(root / '.local/browser-executor.lock') as executor:
        host = VideoHost(store, owner, executor_lock=executor, clock=lambda:160)
        original = store.transaction
        @contextmanager
        def interrupted_transaction():
            with original() as c:
                yield c
                if args.stage == 'before_commit': pause()
            if args.stage == 'after_commit': pause()
        with patch.object(store, 'transaction', interrupted_transaction), \
             patch('bridge.poe_video_service.require_video_cost_bound', return_value=None):
            host.submit_intent(marker['task_id'], marker['lease'], draft)
    raise RuntimeError('fault point was not reached')


if __name__ == '__main__': main()
