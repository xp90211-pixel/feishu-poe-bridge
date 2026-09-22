import json
import os
from pathlib import Path
import subprocess
import sys

from bridge.attachment_followup import configure, page_evidence
from bridge.poe_text import history_hash
from test_owner_mixed import MixedFixture


class FollowupFixture(MixedFixture):
    budget = 8

    def wait_for_batch_files(self, runtime):
        # poll_once permits up to 20 s for each serial file download. This
        # fixture tests follow-up invariants, not a 10 s whole-batch SLA.
        # Only file readiness gets this bound; other waits retain their limits.
        def ready():
            status = runtime.status
            states = [row['state'] for row in self.rows('attachment_files')
                      if row['draft_id'] == self.draft_id]
            self.assertEqual(status['state'], 'RUNNING', 'FOLLOWUP_FILE_RUNTIME_STOPPED')
            self.assertTrue(all(state in ('QUEUED', 'DOWNLOADING', 'READY') for state in states),
                            'FOLLOWUP_FILE_TERMINAL_STATE: '+repr(states))
            return len(states) == len(self.contents) and all(state == 'READY' for state in states)
        self.until(ready, timeout=20*len(self.contents)+5)

    def until(self, condition, timeout=10):
        # This fixture runs an attachment pipeline before every follow-up test.
        # File-worker scheduling is not a four-second production guarantee.
        try:
            return super().until(condition, timeout=timeout)
        except AssertionError as exc:
            status = getattr(getattr(self, 'runtime', None), 'status', {})
            states = [row['state'] for row in self.rows('attachment_files')
                      if row['draft_id'] == self.draft_id]
            self.fail(f'{exc}; runtime={status.get("state")}/{status.get("code")}; attachment_states={states}')

    def setUp(self):
        super().setUp()
        self.runtime = self.ready()
        self.origin_id = self.enqueue_attachment(self.runtime)
        (self.root/'.local/attachment-completion-test.marker').write_bytes(b'SYNTHETIC_ATTACHMENT_COMPLETION_ROOT\n')
        process = subprocess.run(['node', 'tests/attachment_completion_browser_process_client.mjs'],
            cwd=Path(__file__).resolve().parents[1], input=json.dumps({'root': str(self.root),
            'python': sys.executable, 'scenario': getattr(self, 'origin_scenario', 'success'), 'acceptance': True,
            'file_profile': getattr(self, 'attachment_profile', 'txt_v1'),
            'answer': getattr(self, 'attachment_answer', '海星73')})+'\n',
            capture_output=True, text=True, encoding='utf-8', timeout=40,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout)['code'], 'ATTACHMENT_PAGE_CLIENT_RECORDED', process.stdout)
        self.assertEqual(self.store.task(self.origin_id)['state'], 'SUCCEEDED')
        self.original = next(r for r in self.rows('poe_execution') if r['task_id']==self.origin_id)
        self.origin_snapshot = json.loads(self.store.task(self.origin_id)['snapshot'])

    def enable(self):
        value = configure(self.root, self.origin_id)
        self.assertTrue(value['ok']); self.text_host()
        return value

    def base(self):
        if not hasattr(self, 'original'): return super().base()
        return {'task_id': self.job['task_id'], 'lease': self.job['lease'], 'document_id': self.original['document_id']}

    def prepare(self):
        if 'attachment_followup' not in self.job: return super().prepare()
        result = self.call('prepare', **self.base(), tab_id=self.original['tab_id'], target_url=self.job['target_url'],
            history_hash=history_hash(self.job['history']), empty_draft=True,
            attachment_evidence=page_evidence(self.job['attachment_followup']))
        self.call('parameters_checked', **self.base(), parameters=self.job['parameters'], parameter_version=self.job['parameter_version'])
        return result

    def intent(self):
        if 'attachment_followup' not in self.job: return super().intent()
        return self.call('submit_intent', **self.base(), target_url=self.job['target_url'], question=self.job['question'],
            parameters=self.job['parameters'], parameter_version=self.job['parameter_version'],
            attachment_evidence=page_evidence(self.job['attachment_followup']))
