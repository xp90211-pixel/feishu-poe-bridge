"""MOV compatibility contracts only; synthetic records, no Poe generation."""
import io
import json
import time
from types import SimpleNamespace
import unittest

from bridge.daily_store import encoded
from bridge.daily_video_results import expected_video_mime, require_video_metadata, require_video_inputs
from bridge.daily_video_links import validate_link
from bridge.domain import BridgeError
from bridge.feishu_threads import ThreadTransport
import test_daily_video_results as fixture


def mov_snapshot():
    return {'model': {'id': 'Seedance-2.5-EL', 'profile': 'seedance-25-el-video-v2',
                      'url': 'https://poe.com/Seedance-2.5-EL', 'parameters': {}},
            'parameters': {'task': 'Auto', 'format': 'mov'}, 'files': []}


class DailyMovTests(unittest.TestCase):
    def test_format_and_nullable_metadata_only_for_frozen_seedance_v2_mov(self):
        snap = mov_snapshot()
        empty = {'mime': 'video/quicktime', 'width': None, 'height': None, 'duration': None}
        self.assertEqual(expected_video_mime(snap), 'video/quicktime')
        require_video_metadata(snap, empty)
        require_video_metadata(snap, {**empty, 'width': 854, 'height': 480, 'duration': 4.0})
        for media in ({**empty, 'width': 854}, {**empty, 'mime': 'video/mp4'},
                      {**empty, 'width': 854, 'height': 480, 'duration': float('nan')},
                      {**empty, 'source': 'invented'}):
            with self.assertRaises(BridgeError): require_video_metadata(snap, media)
        for model in ({'id': 'Seedance-2.5-EL', 'profile': 'seedance-25-el-video-v1'},
                      {'id': 'Gemini-Omni-1.2-Flash', 'profile': 'omni-12-video-v2'}):
            legacy = {**snap, 'model': model}
            self.assertEqual(expected_video_mime(legacy), 'video/mp4')
            with self.assertRaises(BridgeError): require_video_metadata(legacy, empty)
        snap['parameters']['format'] = 'mp4'
        with self.assertRaises(BridgeError): require_video_metadata(snap, {**empty, 'mime': 'video/mp4'})
        snap['parameters']['format'] = 'webm'
        with self.assertRaises(BridgeError): expected_video_mime(snap)

    def test_original_pmaid_link_is_retained_without_allowing_other_queries(self):
        url = 'https://pfst.cf2.poecdn.net/base/video/synthetic-mov'
        now = int(time.time() * 1000)
        validate_link(url + '?pmaid=123', now)
        for extra in ('?pmaid=', '?pmaid=1&token=x', '?pmaid=abc', '?token=x', '?pmaid=1#x'):
            with self.assertRaises(BridgeError): validate_link(url + extra, now)

    def test_mov_fallback_streams_same_file_once_with_mov_name(self):
        f = fixture.DailyVideoResultsTests(); f.setUp(); self.addCleanup(f.doCleanups)
        with f.f.store.transaction() as c:
            snap = json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?', (f.job['id'],)).fetchone()[0])
            snap.update(mov_snapshot())
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?', (encoded(snap), f.job['id']))
            c.execute('UPDATE daily_sessions SET model=?,parameters=? WHERE id=?',
                      (encoded(snap['model']), encoded(snap['parameters']), f.topic['id']))
        f.ready(); f.results.upload_once(f); f.results.upload_once(f)
        self.assertEqual(f.uploads, [('Poe-' + f.job['id'][:12] + '.mov', b'synthetic video result')])
        self.assertEqual(f.result()['state'], 'STAGED')

    def test_mov_feishu_upload_is_unconverted_generic_file(self):
        source = io.BytesIO(b'synthetic original MOV bytes')
        seen = []
        def create(req):
            body = req.request_body
            self.assertIs(body.file, source)
            self.assertEqual(body.file_type, 'stream')
            seen.append(body.file_name)
            return SimpleNamespace(code=0, success=lambda: True, data=SimpleNamespace(file_key='file_mov'))
        client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(file=SimpleNamespace(create=create))))
        self.assertEqual(ThreadTransport(client).upload_video(source, 'Poe-' + 'a'*12 + '.mov'), 'file_mov')
        self.assertEqual(seen, ['Poe-' + 'a'*12 + '.mov'])
        for name in ('../result.mov', 'Poe-' + 'a'*12 + '.exe', 'Poe-' + 'a'*12 + '.mov.mp4'):
            with self.assertRaises(BridgeError): ThreadTransport(client).upload_video(source, name)
        self.assertEqual(len(seen), 1)

    def test_omni_v2_frame_and_extend_require_this_batch_inputs(self):
        model = {'id': 'Gemini-Omni-1.2-Flash', 'profile': 'omni-12-video-v2'}
        for task in ('Use references', 'First and last frame (2 images)', 'Extend scene'):
            with self.assertRaisesRegex(BridgeError, 'REFERENCE_REQUIRED'):
                require_video_inputs(model, {'task': task}, [])
            require_video_inputs(model, {'task': task}, [{'id': 'synthetic'}])
        require_video_inputs(model, {'task': 'First and last frame (2 images)'}, [{}, {}])
        with self.assertRaisesRegex(BridgeError, 'FIRST_LAST_COUNT'):
            require_video_inputs(model, {'task': 'First and last frame (2 images)'}, [{}, {}, {}])
        # The old frozen profile never adopts the new mode implicitly.
        with self.assertRaises(BridgeError):
            require_video_inputs({**model, 'profile': 'omni-12-video-v1'}, {'task': 'Extend scene'}, [{}])

    def test_seedance_final_uses_bound_draft_without_reuploading_original_references(self):
        snap=mov_snapshot()
        for task in ('First Frame', 'First + Last Frame', 'Multimodal Reference'):
            parameters={**snap['parameters'], 'task':task, 'draft':'final', 'resolution':'1080p'}
            require_video_inputs(snap['model'], parameters, [])
            with self.assertRaisesRegex(BridgeError, 'DRAFT_FINAL_HAS_FILES'):
                require_video_inputs(snap['model'], parameters, [{'id':'new-file'}])
            with self.assertRaisesRegex(BridgeError, 'REFERENCE_REQUIRED'):
                require_video_inputs(snap['model'], {**parameters, 'draft':'draft'}, [])


if __name__ == '__main__': unittest.main()
