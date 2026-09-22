"""Synthetic schema7 answer reconciliation; no browser, SDK or network calls."""
from contextlib import closing
import json
import math
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import time
from unittest.mock import patch

from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.owner_text_gateway7 import RuntimeOwnerTextHost7
from bridge.owner_text_schema7 import OwnerTextStore7
from bridge.poe_parameters import CAPABILITY
from bridge.poe_text import BOT, OwnerTextService, text_hash
from bridge.poe_text_review import reconcile_text_answer
import test_owner_text as legacy_review
from test_owner_text import TextFixture
from test_schema7_compatibility import TypedTextFixture

ROOT=Path(__file__).resolve().parents[1]


class TextReview7Fixture(TypedTextFixture):
    def setUp(self):
        super().setUp()
        self.health.update(schema7_owner_text=True,owner_text_enabled=True,poe_send_enabled=True,
            poe_attachment_upload_support=False,parameter_support=True,heartbeat=time.time())
        self.store.set_health(self.health)
        self.service=OwnerTextService(self.store,self.catalog,self.allowed,self.policy,parameters_enabled=True)
        self.host=RuntimeOwnerTextHost7(self.root);self.addCleanup(self.host.close)

    def call(self, action, **extra):
        if action=='hello':extra.setdefault('capabilities',[CAPABILITY])
        return super().call(action,**extra)

    def prepare(self):
        result=super().prepare()
        if 'parameters' in self.job:
            self.call('parameters_checked',**self.base(),parameters=self.job['parameters'],
                      parameter_version=self.job['parameter_version'])
        return result

    def intent(self):
        if 'parameters' not in self.job:return super().intent()
        return self.call('submit_intent',**self.base(),target_url=self.job['target_url'],
            question=self.job['question'],parameters=self.job['parameters'],parameter_version=self.job['parameter_version'])

    def recover(self):
        return reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,confirmed=True,schema7=True)

    def rejected_unchanged(self, code=None):
        before=self.image()
        if code is None:
            with self.assertRaises(BridgeError):self.recover()
        else:
            with self.assertRaisesRegex(BridgeError,code):self.recover()
        self.assertEqual(self.image(),before)


class TextReview7Tests(TextReview7Fixture):
    def test_explicit_review_completes_original_route_and_keeps_parameter_proof_and_consumed_grant(self):
        self.paused_proof()
        with closing(self.store.connect()) as c:
            unchanged={table:[tuple(row) for row in c.execute('SELECT rowid,* FROM '+table+' ORDER BY rowid')]
                for table in ('poe_text_grants','poe_text_parameter_checks','attachment_drafts','attachment_files',
                              'attachment_upload_jobs','attachment_upload_grants','poe_text_current')}
            task_before=c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.job['task_id'],)).fetchone()[0]
        result=self.recover()
        self.assertEqual(result,{'ok':True,'completed_from_observed_page':True,'result_queued':True,
            'poe_resubmitted':False,'quota_restored':False})
        with closing(self.store.connect()) as c:
            for table,rows in unchanged.items():
                self.assertEqual([tuple(row) for row in c.execute('SELECT rowid,* FROM '+table+' ORDER BY rowid')],rows)
            task=c.execute('SELECT * FROM tasks WHERE id=?',(self.job['task_id'],)).fetchone()
            self.assertEqual(task['state'],'SUCCEEDED');self.assertEqual(task['snapshot'],task_before)
            self.assertEqual(task['result'],'[Poe / '+BOT+']\nsynthetic final answer')
            delivery=c.execute('SELECT * FROM outbox WHERE id=?',(text_hash('result:'+task['id'])[:40],)).fetchone()
            self.assertEqual((delivery['scope'],delivery['chat_id'],delivery['state']),
                (self.scope.key(),self.scope.chat_id,'PENDING'))
            self.assertEqual(delivery['content'],task['result'])
            execution=c.execute('SELECT * FROM poe_execution WHERE task_id=?',(task['id'],)).fetchone()
            self.assertEqual((execution['phase'],execution['user_message_id'],execution['assistant_message_id']),
                ('COMPLETED','message-999','message-1000'))
            self.assertEqual(len(json.loads(c.execute('SELECT history FROM poe_text_sessions WHERE id=?',
                (self.job_session_id(c),)).fetchone()[0])),2)
            audits=c.execute('SELECT * FROM review_audit WHERE object_id=?',(task['id'],)).fetchall()
            self.assertEqual(len(audits),1)
            audit=json.loads(audits[0]['decision'])
            self.assertFalse(audit['poe_resubmitted'])
            self.assertEqual(audit['proof_sha256'],text_hash(self.proof_path.read_text(encoding='utf-8')))
        self.assertEqual(self.used(),2)
        self.rejected_unchanged('STATE_CONFLICT')

    def job_session_id(self,c):
        return c.execute('SELECT session_id FROM poe_text_jobs WHERE task_id=?',(self.job['task_id'],)).fetchone()[0]

    def test_schema7_requires_explicit_mode_and_existing_observed_answer_confirmation(self):
        self.paused_proof();before=self.image()
        with self.assertRaisesRegex(BridgeError,'SCHEMA_VERSION_MISMATCH'):
            reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,confirmed=True)
        with self.assertRaisesRegex(BridgeError,'CONFIRMATION_REQUIRED'):
            reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,schema7=True)
        self.assertEqual(self.image(),before)

    def test_later_settings_and_new_topic_do_not_retarget_the_frozen_answer(self):
        self.paused_proof()
        self.assertTrue(self.send('/set verbosity "high"')['ok'])
        self.assertTrue(self.send('/new')['ok'])
        with closing(self.store.connect()) as c:
            current=[tuple(r) for r in c.execute('SELECT * FROM poe_text_current')]
            saved=[tuple(r) for r in c.execute('SELECT * FROM poe_text_settings')]
            old_session=self.job_session_id(c)
        self.assertTrue(self.recover()['ok'])
        with closing(self.store.connect()) as c:
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM poe_text_current')],current)
            self.assertEqual([tuple(r) for r in c.execute('SELECT * FROM poe_text_settings')],saved)
            self.assertEqual(len(json.loads(c.execute('SELECT history FROM poe_text_sessions WHERE id=?',
                (old_session,)).fetchone()[0])),2)
            self.assertEqual(c.execute('SELECT history FROM poe_text_sessions WHERE id=?',
                (current[0][1],)).fetchone()[0],'[]')
        self.assertEqual(self.used(),2)

    def test_missing_or_changed_parameter_submission_record_blocks_recovery_without_writes(self):
        self.paused_proof()
        with closing(self.store.connect()) as c:
            original=dict(c.execute('SELECT * FROM poe_text_parameter_checks WHERE task_id=?',(self.job['task_id'],)).fetchone())
        mutations=[None,{'document_id':'foreign-document'},{'before_submit_at':None},
            {'checked_at':original['before_submit_at']+1},{'config_version':original['config_version']+1},
            {'observed':json.dumps({'web_search':True,'verbosity':'high','reasoning_effort':'high'})},
            {'expected_hash':'0'*64},{'before_submit_at':math.inf}]
        for change in mutations:
            with self.subTest(change=change):
                with self.store.transaction() as c:
                    c.execute('DELETE FROM poe_text_parameter_checks WHERE task_id=?',(self.job['task_id'],))
                    if change is not None:
                        row={**original,**change}
                        c.execute('INSERT INTO poe_text_parameter_checks('+','.join(row)+') VALUES('+','.join('?' for _ in row)+')',tuple(row.values()))
                self.rejected_unchanged()

    def test_gateway_flags_and_current_identity_still_must_match_explicit_text_mode(self):
        self.paused_proof()
        with closing(self.store.connect()) as c:
            original=json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])
        for change in ({'schema7_owner_text':False},{'owner_text_enabled':False},{'poe_send_enabled':False},
            {'poe_attachment_upload_support':True},{'heartbeat':time.time()-60},
            {'executor':'browser_mock'},{'poe_policy_hash':'f'*64},{'parameter_support':False}):
            with self.subTest(change=change):
                self.store.set_health({**original,**change});self.rejected_unchanged()

    def test_attachment_draft_or_another_active_task_prevents_partial_recovery(self):
        self.paused_proof()
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_drafts SET state='OPEN'")
        self.rejected_unchanged('SCHEMA7_TEXT_ATTACHMENTS_PENDING')
        with self.store.transaction() as c:
            c.execute("UPDATE attachment_drafts SET state='CANCELLED'")
            c.execute("UPDATE tasks SET state='QUEUED' WHERE id<>?",(self.job['task_id'],))
        self.rejected_unchanged('STATE_CONFLICT')

    def test_text_shaped_attachment_job_cannot_enter_answer_recovery(self):
        self.paused_proof()
        with self.store.transaction() as c:
            # A malformed mixed marker must be rejected before interpreting
            # otherwise valid text proofs or rewriting either state machine.
            c.execute("INSERT INTO attachment_upload_grants(id,draft_id,scope,text_grant_id,manifest_sha256,policy_hash,expires,created) "
                "SELECT 'a-test-grant',id,scope,?, ?, ?, ?, ? FROM attachment_drafts LIMIT 1",
                (self.policy['grant_id'],'a'*64,'b'*64,time.time()+60,time.time()))
            c.execute("INSERT INTO attachment_upload_jobs(task_id,upload_grant_id,request_sha256,snapshot_sha256,phase,updated) VALUES(?,?,?,?,?,?)",
                (self.job['task_id'],'a-test-grant','c'*64,'d'*64,'NEEDS_REVIEW',time.time()))
        self.rejected_unchanged('SCHEMA7_TEXT_TASK_TYPE_REQUIRED')

    def test_changed_history_final_question_or_unstable_answer_is_not_accepted(self):
        self.paused_proof();original=json.loads(self.proof_path.read_text(encoding='utf-8'))
        mutations=[lambda p:p['pages'][1]['messages'][-1].update(text='unstable answer'),
            lambda p:[page['messages'][0].update(text='another history') for page in p['pages']],
            lambda p:[page['messages'][-2].update(text='another question') for page in p['pages']],
            lambda p:[page.update(url='https://poe.com/chat/foreign1234') for page in p['pages']],
            lambda p:[page['messages'][-1].update(complete=False) for page in p['pages']]]
        for index,change in enumerate(mutations):
            with self.subTest(index=index):
                proof=json.loads(json.dumps(original));change(proof)
                self.proof_path.write_text(json.dumps(proof),encoding='utf-8');self.rejected_unchanged()

    def test_wrong_failure_reason_or_reply_route_cannot_be_reconciled(self):
        self.paused_proof();pause_id=text_hash('poe-text-paused:'+self.job['task_id']+':'+self.job['lease'])[:40]
        with self.store.transaction() as c:
            original=c.execute('SELECT content FROM outbox WHERE id=?',(pause_id,)).fetchone()[0]
            c.execute("UPDATE outbox SET content='unrelated failure' WHERE id=?",(pause_id,))
        self.rejected_unchanged('REASON_REJECTED')
        with self.store.transaction() as c:
            c.execute('UPDATE outbox SET content=? WHERE id=?',(original,pause_id))
            snap=json.loads(c.execute('SELECT snapshot FROM tasks WHERE id=?',(self.job['task_id'],)).fetchone()[0])
            snap['reply_chat_id']='foreign-chat'
            c.execute('UPDATE tasks SET snapshot=? WHERE id=?',(json.dumps(snap),self.job['task_id']))
        self.rejected_unchanged('SCHEMA7_TEXT_OWNER_CHANGED')

    def test_active_executor_blocks_recovery_and_releases_only_its_own_lock(self):
        self.paused_proof()
        with ProcessLock(self.root/'.local/browser-executor.lock'):
            self.rejected_unchanged()
        self.assertTrue(self.recover()['ok'])
        with ProcessLock(self.root/'.local/browser-executor.lock'):pass

    def test_outbox_failure_rolls_back_answer_history_and_audit_together(self):
        self.paused_proof()
        with patch.object(OwnerTextStore7,'emit',side_effect=sqlite3.OperationalError('synthetic outbox failure')):
            self.rejected_unchanged('POE_TEXT_OBSERVATION_INVALID')
        self.assertTrue(self.recover()['ok'])

    def test_actual_command_parser_routes_explicit_schema7_and_rejects_replay(self):
        self.paused_proof()
        runner="from pathlib import Path; import sys; import bridge.__main__ as entry; from bridge.domain import BridgeError; entry.ROOT=Path(sys.argv.pop(1));\ntry: sys.exit(entry.main())\nexcept BridgeError as exc: print(exc.code,file=sys.stderr); sys.exit(2)"
        args=[sys.executable,'-X','utf8','-W','error::ResourceWarning','-c',runner,str(self.root),
              'reconcile-text-answer','--task-id',self.job['task_id'],'--proof',str(self.proof_path),
              '--confirm-observed-answer']
        before=self.image()
        def invoke(extra):
            return subprocess.run(args+extra,cwd=ROOT,capture_output=True,timeout=12,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        default=invoke([])
        self.assertEqual(default.returncode,2);self.assertEqual(default.stderr.strip(),b'SCHEMA_VERSION_MISMATCH')
        self.assertEqual(self.image(),before)
        result=invoke(['--schema7'])
        self.assertEqual(result.returncode,0,result.stderr.decode());self.assertEqual(result.stderr,b'')
        self.assertTrue(json.loads(result.stdout)['result_queued']);after=self.image()
        repeated=invoke(['--schema7'])
        self.assertEqual(repeated.returncode,2);self.assertEqual(repeated.stderr.strip(),b'POE_TEXT_RECONCILE_STATE_CONFLICT')
        self.assertEqual(self.image(),after)


class Review7VersionTests(TextFixture):
    paused_proof=legacy_review.TextAnswerReviewTests.paused_proof
    write_proof=legacy_review.TextAnswerReviewTests.write_proof

    def test_explicit_schema7_never_migrates_the_legacy_database(self):
        self.paused_proof();before=TypedTextFixture.image(self)
        with self.assertRaisesRegex(BridgeError,'ATTACHMENT_STORE_SCHEMA_UNSUPPORTED'):
            reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,confirmed=True,schema7=True)
        self.assertEqual(TypedTextFixture.image(self),before)
        self.assertTrue(reconcile_text_answer(self.root,self.job['task_id'],self.proof_path,confirmed=True)['ok'])
