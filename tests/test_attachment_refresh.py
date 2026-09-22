from contextlib import redirect_stdout
import copy
import io
import json
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import unittest
import uuid

from bridge import attachment_followup as followup
from bridge import attachment_refresh_records as records
from bridge import attachment_refresh_review as review
from bridge.attachment_refresh import main, RefreshTransactions
from bridge.attachment_refresh_cycle import check_full_report
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_mixed_entry import mixed_status
from attachment_refresh_fixture import RefreshFixture


class AttachmentRefreshTests(RefreshFixture):
    def test_active_binding_outlives_observation_window_but_expiry_blocks_next_claim(self):
        self.bind()
        stages = copy.deepcopy(self.stages())
        config = {name: (self.root / '.local' / name).read_bytes() for name in review.CONFIG_FILES}
        after_observation = stages['INTENT']['expires_ms'] / 1000 + 1
        self.assertLess(after_observation, self.case['expires_at'])
        self.runtime = self.ready()
        self.refreshed_host()
        # Advance the follow-up authorization clock without changing the
        # unrelated background worker's heartbeat or persistent timestamps.
        with patch('bridge.attachment_followup.time', SimpleNamespace(time=lambda: after_observation)):
            self.assertTrue(mixed_status(self.root)['attachment_topic_text_followup'])
            self.claim('synthetic question after the observation window')
            self.assertEqual(self.job['attachment_followup']['binding_id'], self.refresh_id)
            self.assertEqual(self.job['attachment_followup']['document_id'], 'synthetic-refreshed-document')
            self.finish('synthetic answer before authorization expiry')
            queued = self.send('synthetic queued question that must expire before claim')
            self.assertTrue(queued['ok'], queued)
        frozen = self.store.task(queued['task_id'])
        grants = self.rows('poe_text_grants')
        with patch('bridge.attachment_followup.time', SimpleNamespace(time=lambda: self.case['expires_at'])):
            status = mixed_status(self.root)
            self.assertFalse(status['ok'])
            self.assertEqual(status['code'], 'ATTACHMENT_FOLLOWUP_EXPIRED')
            self.assertEqual(self.send('synthetic late admission')['code'], 'ATTACHMENT_FOLLOWUP_EXPIRED')
            with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_FOLLOWUP_EXPIRED'):
                self.call('claim')
        self.assertEqual(self.store.task(queued['task_id']), frozen)
        self.assertFalse(any(row['task_id'] == queued['task_id'] for row in self.rows('poe_execution')))
        self.assertEqual(self.rows('poe_text_grants'), grants)
        self.assertEqual(self.stages(), stages)
        self.assertEqual({name: (self.root / '.local' / name).read_bytes() for name in config}, config)
        self.assert_origin_retained()

    def test_control_six_can_prepare_and_dispatch_existing_attachment_refresh(self):
        self.report['control_version']=6
        self.control.poll(self.client,self.boot,self.extension,self.report)
        before=self.used()
        self.create_intent();self.dispatch()
        self.assertEqual(self.control.result(self.command_id)['state'],'DISPATCHED')
        self.assertEqual(self.used(),before);self.assert_origin_retained()

    def test_confirmed_binding_only_changes_new_generation_and_keeps_original_evidence(self):
        used=self.used()
        self.assertTrue(self.bind()['new_tasks_only'])
        self.assertEqual(tuple(self.stages()), ('INTENT','OBSERVED','ACTIVE'))
        self.assertEqual(self.used(),used);self.assert_origin_retained()
        self.runtime=self.ready()
        hello=self.refreshed_host();self.assertIs(hello['attachment_refresh_support'],True)
        for index in range(2):
            self.claim('new synthetic followup '+str(index))
            link=self.job['attachment_followup']
            self.assertEqual(link['format'],records.FOLLOWUP_FORMAT)
            self.assertEqual(link['document_id'],'synthetic-refreshed-document')
            self.assertEqual(link['binding_id'],self.refresh_id)
            self.assertEqual(link['binding_generation'],1)
            self.assertEqual(len(self.job['history']),index+1)
            self.assertEqual(self.job['parameters'],self.origin_snapshot['settings'])
            self.finish('synthetic refreshed answer '+str(index))
        self.assertEqual(self.used(),used+2);self.assert_origin_retained()
        self.assertTrue(mixed_status(str(self.root))['attachment_topic_text_followup'])
        self.quiet()
        with self.assertRaises(BridgeError):self.activate()
        with self.assertRaises(BridgeError):followup.configure(self.root,self.origin_id)

    def test_observation_without_control_ack_never_admits_or_refunds_a_question(self):
        self.create_intent();self.dispatch();self.observe()
        before=self.used()
        with self.assertRaises(BridgeError):self.activate()
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
        self.runtime=self.ready()
        result=self.send('must remain paused')
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_REFRESH_CONFIRMATION_REQUIRED')
        self.assertEqual(self.used(),before);self.assert_origin_retained()
        self.assertFalse(mixed_status(self.root)['attachment_topic_text_followup'])

    def test_legacy_client_cannot_claim_new_generation_but_new_client_can(self):
        self.bind();self.runtime=self.ready()
        queued=self.send('new generation requires new capability');self.assertTrue(queued['ok'])
        self.refreshed_host(enabled=False)
        with self.assertRaisesRegex(BridgeError,'EXTENSION_UPDATE_REQUIRED'):self.call('claim')
        self.assertEqual(self.store.task(queued['task_id'])['state'],'QUEUED')
        self.host.close();self.refreshed_host();self.claim();self.finish('new capability answer')
        self.assert_origin_retained()

    def test_bad_page_observations_cannot_append_or_activate(self):
        self.create_intent();self.dispatch()
        value=self.observation()
        mutations=[{'document_id':self.original['document_id']},{'document_id':''},{'frame_id':1},{'frame_id':False},
            {'tab_id':self.original['tab_id']+1},{'empty_draft':False},{'history_hash':'e'*64},
            {'target_url':'https://poe.com/chat/different123'},{'extra':True},
            {'attachment_evidence':{**value['attachment_evidence'],'ui':{}}}]
        for change in mutations:
            with self.subTest(change=change):
                with self.assertRaises(BridgeError):self.observe({**value,**change})
                self.assertEqual(tuple(self.stages()),('INTENT',))
        self.assertEqual(self.used(),2);self.assert_origin_retained()

    def test_duplicate_prepare_command_and_observation_are_never_replayed(self):
        self.create_intent()
        with self.assertRaises(BridgeError):self.create_intent()
        self.dispatch()
        with self.assertRaisesRegex(BridgeError,'ALREADY_RECORDED'):
            self.control.enqueue(self.client,'inspect-attachment-refresh',self.params)
        self.observe()
        with self.assertRaises(BridgeError):self.observe()
        with self.assertRaises(BridgeError):self.tx(lambda tx:tx.page_job(self.origin_id,self.refresh_id,self.command_id,self.extension))
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'));self.assert_origin_retained()

    def test_changed_worker_or_failed_unknown_expired_command_blocks_activation(self):
        self.create_intent();self.dispatch();self.observe()
        with self.control.db() as c:
            original=dict(c.execute('SELECT * FROM commands WHERE id=?',(self.command_id,)).fetchone())
        for changes in ({'state':'DONE','result':json.dumps({'ok':False,'code':'FAILED'})},
                        {'state':'DISPATCHED','deadline':1},
                        {'state':'DONE','result':json.dumps({'ok':True,'code':'DEV_PROBE_OK'})},
                        {'boot_id':str(uuid.uuid4())}):
            with self.subTest(changes=changes):
                with self.control.db() as c:
                    row={**original,**changes}
                    c.execute('UPDATE commands SET '+','.join(k+'=?' for k in row if k!='id')+' WHERE id=?',
                              tuple(v for k,v in row.items() if k!='id')+(self.command_id,))
                with self.assertRaises(BridgeError):self.activate()
                self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
        self.assert_origin_retained()

    def test_original_config_change_after_observation_prevents_activation(self):
        self.create_intent();self.dispatch();self.observe();self.ack()
        path=self.root/'.local/attachment-followup.json'
        original=path.read_bytes();path.write_bytes(original+b' ')
        with self.assertRaises(BridgeError):self.activate()
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'));self.assert_origin_retained()

    def test_close_without_retry_preserves_intent_usage_and_allows_new_topic_only(self):
        self.create_intent();self.dispatch();self.observe()
        before=copy.deepcopy(self.stages());used=self.used()
        result=self.tx(lambda tx:tx.close_unconfirmed(self.origin_id,self.refresh_id,'Synthetic unknown receipt; no retry.'))
        self.assertEqual(result['code'],'ATTACHMENT_REFRESH_CLOSED_UNCONFIRMED')
        self.assertEqual({k:self.stages()[k] for k in before},before)
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED','CLOSED'))
        with self.assertRaises(BridgeError):self.activate()
        with self.assertRaises(BridgeError):followup.configure(self.root,self.origin_id)
        self.runtime=self.ready()
        self.assertFalse(self.send('old topic must stay closed')['ok'])
        self.assertTrue(self.send('/new')['ok'])
        result=self.send('independent new text');self.assertTrue(result['ok'])
        self.assertNotIn('attachment_followup',json.loads(self.store.task(result['task_id'])['snapshot']))
        self.assertEqual(self.used(),used+1);self.assert_origin_retained()

    def test_expired_intent_can_only_close_without_changing_grant(self):
        self.create_intent()
        before=self.rows('poe_text_grants')
        with patch('bridge.attachment_refresh.time.time',return_value=self.refresh_intent['expires_ms']/1000+1):
            with self.assertRaisesRegex(BridgeError,'EXPIRED'):
                self.control.enqueue(self.client,'inspect-attachment-refresh',self.params)
            result=self.tx(lambda tx:tx.close_unconfirmed(self.origin_id,self.refresh_id,'Expired synthetic observation.'))
        self.assertTrue(result['ok']);self.assertEqual(self.rows('poe_text_grants'),before)

    def test_pending_original_followup_is_not_retargeted_or_refunded(self):
        queued=self.send('already frozen v1');self.assertTrue(queued['ok'])
        frozen=self.store.task(queued['task_id'])
        with self.assertRaisesRegex(BridgeError,'WORK_PENDING'):self.create_intent()
        self.assertIsNone(self.stages())
        self.assertEqual(self.store.task(queued['task_id']),frozen);self.assertEqual(self.used(),3)

    def test_missing_or_fake_idle_lock_is_rejected_without_a_record(self):
        with self.assertRaises(BridgeError):RefreshTransactions(self.root,None,None)
        with ProcessLock(self.root/'.local/gateway.lock') as gateway:
            with self.assertRaises(BridgeError):RefreshTransactions(self.root,gateway,None)
            with self.assertRaises(BridgeError):self.create_intent()
        self.assertIsNone(self.stages());self.assert_origin_retained()

    def test_corrupted_audit_chain_blocks_new_tasks_instead_of_falling_back_to_old_document(self):
        self.bind()
        with self.store.transaction() as c:
            row=c.execute('SELECT id,decision FROM review_audit WHERE object_type=?',(records.KINDS['ACTIVE'],)).fetchone()
            value=json.loads(row['decision']);value['observation_sha256']='e'*64
            c.execute('UPDATE review_audit SET decision=? WHERE id=?',(json.dumps(value),row['id']))
        with self.assertRaises(BridgeError):self.stages()
        self.assertFalse(self.send('no fallback')['ok']);self.assertEqual(self.used(),2);self.assert_origin_retained()


class RefreshArgumentTests(unittest.TestCase):
    def test_invalid_cli_request_does_not_create_a_database_or_lock(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'missing'
            with redirect_stdout(io.StringIO()) as output:
                code=main(['prepare','--root',str(root),'--task-id','a'*32])
            self.assertEqual(code,1);self.assertFalse(root.exists())
            self.assertEqual(json.loads(output.getvalue())['code'],'ATTACHMENT_REFRESH_REQUEST_INVALID')

    def test_full_check_must_match_current_source_and_all_required_commands(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);path=root/'.local/extension-debug-runs/synthetic/report.json';path.parent.mkdir(parents=True)
            sources={'bridge/synthetic.py':'a'*64}
            value=dict(ok=True,checks_passed=True,full_regression=True,code='DEBUG_CHECKS_PASSED',source_sha256=sources,
                steps=[dict(name=n,state='PASSED',exit_code=0) for n in ('bundles','python','javascript','demo')])
            path.write_text(json.dumps(value),encoding='utf-8');self.assertEqual(check_full_report(root,path,sources),str(path.resolve()))
            for changed in ({'source_sha256':{}},{'full_regression':False},{'steps':value['steps'][:2]}, {'ok':False}):
                path.write_text(json.dumps({**value,**changed}),encoding='utf-8')
                with self.assertRaises(BridgeError):check_full_report(root,path,sources)
