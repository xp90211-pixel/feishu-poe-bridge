from contextlib import closing, redirect_stdout
import io
import json
import sqlite3
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from bridge import __main__ as cli
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_text import authorize_text, text_authorization_preflight
from test_owner_text import TextFixture


class AuthorizationPreflightTests(TextFixture):
    def snapshot(self):
        # WAL reader bookkeeping may create or change -shm/-wal sidecars.
        # Compare database contents and all non-database files, not lock bytes.
        with closing(sqlite3.connect((self.root/'.local/state.sqlite3').as_uri()+'?mode=ro',uri=True)) as c:
            database='\n'.join(c.iterdump())
        files={str(p.relative_to(self.root)):p.read_bytes() for p in self.root.rglob('*')
               if p.is_file() and p.name not in ('state.sqlite3','state.sqlite3-shm','state.sqlite3-wal')}
        return {'database':database,'files':files}

    def check(self, **kwargs):
        return text_authorization_preflight(self.root,3,1,renew=True,**kwargs)

    def test_active_unused_budget_reports_deadline_without_writes_or_identity(self):
        task=self.send('private synthetic test')['task_id']
        self.send('/cancel '+task)
        before=self.snapshot()
        result=self.check()
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'],'POE_TEXT_AUTHORIZATION_STILL_ACTIVE')
        self.assertEqual(result['current'],{'max_messages':5,'used_messages':1,
            'remaining_messages':4,'expires_at':self.policy['expires_at']})
        self.assertFalse(result['authorization_created']);self.assertFalse(result['poe_submitted'])
        for value in ('alice','chat-alice','private synthetic test',self.policy['grant_id'],self.policy['scope']):
            self.assertNotIn(value,json.dumps(result))
        self.assertEqual(self.snapshot(),before)

    def test_expiry_boundary_is_eligible_without_restoring_unused_messages(self):
        before=self.snapshot()
        with patch('bridge.poe_text.time',SimpleNamespace(time=lambda:self.policy['expires_at']-0.001)):
            self.assertFalse(self.check()['ok'])
        with patch('bridge.poe_text.time',SimpleNamespace(time=lambda:self.policy['expires_at'])):
            result=self.check()
        self.assertTrue(result['ok'],result)
        self.assertEqual(result['current']['remaining_messages'],5)
        self.assertFalse(result['authorization_created'])
        self.assertEqual(self.snapshot(),before)

    def test_exhaustion_allows_check_but_does_not_create_an_authorization(self):
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        before=self.snapshot();result=self.check()
        self.assertTrue(result['ok'],result)
        self.assertEqual(result['current']['remaining_messages'],0)
        self.assertEqual(self.snapshot(),before)

    def test_pending_work_is_blocked_even_after_authorization_expires(self):
        task=self.send()['task_id']
        for state in ('QUEUED','RUNNING','NEEDS_REVIEW'):
            with self.subTest(state=state):
                with self.store.transaction() as c:c.execute('UPDATE tasks SET state=? WHERE id=?',(state,task))
                before=self.snapshot()
                with patch('bridge.poe_text.time',SimpleNamespace(time=lambda:self.policy['expires_at'])):
                    self.assertEqual(self.check()['code'],'POE_TEXT_PENDING_WORK')
                    with self.assertRaisesRegex(BridgeError,'POE_TEXT_PENDING_WORK'):
                        authorize_text(self.root,3,1,confirmed=True,renew=True)
                self.assertEqual(self.snapshot(),before)

    def test_check_is_not_a_reservation_and_authorization_rechecks_current_tasks(self):
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        self.assertTrue(self.check()['ok'])
        # A competing startup has admitted work since the read-only check.
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'QUEUED','{}',1)",
                ('f'*32,self.scope.key()))
        before=self.snapshot()
        with self.assertRaisesRegex(BridgeError,'POE_TEXT_PENDING_WORK'):
            authorize_text(self.root,3,1,confirmed=True,renew=True)
        self.assertEqual(self.snapshot(),before)

    def test_changed_grant_binding_is_rejected_by_check_and_authorization(self):
        with closing(self.store.connect()) as c:
            original=dict(c.execute('SELECT * FROM poe_text_grants WHERE id=?',(self.policy['grant_id'],)).fetchone())
        for key,value in (('policy_hash','0'*64),('scope','0'*64),('max_messages',4),('used',-1),('used',6)):
            with self.subTest(key=key,value=value):
                with self.store.transaction() as c:
                    c.execute('UPDATE poe_text_grants SET '+key+'=? WHERE id=?',(value,self.policy['grant_id']))
                before=self.snapshot()
                with patch('bridge.poe_text.time',SimpleNamespace(time=lambda:self.policy['expires_at'])):
                    self.assertEqual(self.check()['code'],'POE_TEXT_GRANT_CHANGED')
                    with self.assertRaisesRegex(BridgeError,'POE_TEXT_GRANT_CHANGED'):
                        authorize_text(self.root,3,1,confirmed=True,renew=True)
                self.assertEqual(self.snapshot(),before)
                with self.store.transaction() as c:
                    c.execute('UPDATE poe_text_grants SET '+key+'=? WHERE id=?',(original[key],self.policy['grant_id']))

    def test_missing_policy_check_does_not_write_a_first_policy(self):
        self.path.unlink();before=self.snapshot()
        result=text_authorization_preflight(self.root,3,1)
        self.assertTrue(result['ok'],result);self.assertIsNone(result['current'])
        self.assertEqual(self.snapshot(),before)

    def test_missing_database_check_never_creates_a_directory_or_database(self):
        root=self.root/'missing';result=text_authorization_preflight(root,3,1)
        self.assertFalse(result['ok']);self.assertFalse(root.exists())

    def test_check_reports_only_policy_eligibility_and_never_acquires_executor_lock(self):
        with self.store.transaction() as c:c.execute('UPDATE poe_text_grants SET used=max_messages')
        with ProcessLock(self.root/'.local/browser-executor.lock'):
            result=self.check()
            self.assertTrue(result['ok'],result)
            with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
                authorize_text(self.root,3,1,confirmed=True,renew=True)

    def test_cli_check_never_authorizes_even_with_confirmation_flag(self):
        before=self.snapshot()
        for expired,expected_exit in ((False,2),(True,0)):
            clock=self.policy['expires_at'] if expired else self.policy['created_at']
            with self.subTest(expired=expired),patch.object(cli,'ROOT',self.root),\
                 patch('sys.argv',['bridge','authorize-text','--renew','--check','--max-messages','3','--hours','1',
                                   '--confirm-owner-text-spend']),\
                 patch('bridge.poe_text.time',SimpleNamespace(time=lambda:clock)),\
                 patch('bridge.poe_text.authorize_text',side_effect=AssertionError('read-only command must not authorize')):
                output=io.StringIO()
                with redirect_stdout(output):self.assertEqual(cli.main(),expected_exit)
                result=json.loads(output.getvalue())
                self.assertFalse(result['authorization_created']);self.assertFalse(result['poe_submitted'])
        self.assertEqual(self.snapshot(),before)

    def test_invalid_budget_and_missing_renew_flag_fail_without_writes(self):
        before=self.snapshot()
        for budget,hours in ((True,1),(0,1),(51,1),(3,0),(3,25),(3,True)):
            self.assertEqual(text_authorization_preflight(self.root,budget,hours,renew=True)['code'],
                             'POE_TEXT_INVALID_BUDGET')
        self.assertEqual(text_authorization_preflight(self.root,3,1)['code'],'POE_TEXT_ALREADY_CONFIGURED')
        self.assertEqual(self.snapshot(),before)


if __name__=='__main__':unittest.main()
