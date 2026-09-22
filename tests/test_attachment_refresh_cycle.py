import json
from pathlib import Path
from unittest.mock import patch

from bridge.attachment_refresh_cycle import run_cycle
from attachment_refresh_fixture import RefreshFixture


class AttachmentRefreshCycleTests(RefreshFixture):
    def cycle(self, *, lost_ack=False, change_source=False):
        self.control.session(self.client,0)
        sources={'synthetic/offline-check.py':'a'*64}
        full=self.root/'.local/extension-debug-runs/offline-full/report.json'
        full.parent.mkdir(parents=True)
        full.write_text(json.dumps(dict(ok=True,checks_passed=True,full_regression=True,code='DEBUG_CHECKS_PASSED',
            source_sha256=sources,steps=[dict(name=n,state='PASSED',exit_code=0) for n in ('bundles','python','javascript','demo')])),encoding='utf-8')
        # Only the prior test-run report is synthetic. Real local transactions,
        # locks, control queue, ACK verification and session cleanup run below.
        changed=False
        elapsed=0.0
        def pause(_):
            nonlocal changed,elapsed
            reply=self.control.poll(self.client,self.boot,self.extension,self.report)
            command=reply['command']
            if command is not None:
                self.command_id=command['id'];self.params=command['params'];self.refresh_id=self.params['refresh_id']
                self.page_job=self.tx(lambda tx:tx.page_job(self.origin_id,self.refresh_id,self.command_id,self.extension))
                self.observe()
                if not lost_ack:self.ack()
                if change_source:changed=True
            # Advance the orchestration wait without racing its one-second
            # wall-clock deadline against real SQLite/Windows scheduling.
            # Persisted expiry, locks, observations and ACK checks remain real.
            elapsed+=81.0
        with patch('bridge.attachment_refresh_cycle.source_hashes',side_effect=lambda _: {'changed.py':'b'*64} if changed else sources):
            result=run_cycle(self.root,task_id=self.origin_id,instance_id=self.client,
                review_sha256=self.local_review['review_sha256'],check_report=full,wait=80,pause=pause,
                monotonic=lambda:elapsed)
        self.assertTrue(result['session_closed'],result)
        self.assertFalse(result['poe_send_enabled']);self.assertFalse(result['business_e2e_verified'])
        self.assertEqual(len(result['native_commands']),1)
        self.assert_origin_retained();self.assertEqual(self.used(),2)
        self.assertEqual(json.loads(Path(result['report_path']).read_text(encoding='utf-8')),result)
        return result

    def test_one_fixed_command_ack_and_separate_activation_close_the_local_session(self):
        result=self.cycle()
        self.assertTrue(result['ok'],result);self.assertTrue(result['binding_active'])
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED','ACTIVE'))

    def test_unknown_control_ack_keeps_observation_and_never_activates_or_retries(self):
        result=self.cycle(lost_ack=True)
        self.assertFalse(result['ok']);self.assertFalse(result['binding_active'])
        self.assertEqual(result['code'],'ATTACHMENT_REFRESH_COMMAND_UNCONFIRMED')
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
        self.assertEqual(result['native_commands'][0]['state'],'DISPATCHED')

    def test_changed_source_after_observation_stops_before_activation(self):
        result=self.cycle(change_source=True)
        self.assertFalse(result['ok']);self.assertFalse(result['binding_active'])
        self.assertEqual(result['code'],'DEBUG_SOURCE_CHANGED')
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
