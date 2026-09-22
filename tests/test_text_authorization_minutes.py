from contextlib import closing, redirect_stdout, redirect_stderr
import io,json,sqlite3,unittest
from types import SimpleNamespace
from unittest.mock import patch
from bridge import __main__ as cli
from bridge.domain import BridgeError
from bridge.lock import ProcessLock
from bridge.poe_text import authorize_text,text_authorization_preflight,load_text_policy,OwnerTextService
from test_owner_text import TextFixture


class MinuteAuthorizationTests(TextFixture):
    def database(self):
        with closing(self.store.connect()) as c:return '\n'.join(c.iterdump())

    def expired_clock(self):
        return patch('bridge.poe_text.time',SimpleNamespace(time=lambda:self.policy['expires_at']))

    def test_five_and_sixty_minutes_create_exact_deadlines_with_existing_schema(self):
        for minutes in (5,60):
            with self.subTest(minutes=minutes),self.expired_clock():
                self.path.write_text(json.dumps(self.policy),encoding='utf-8')
                before=self.database()
                result=authorize_text(self.root,1,minutes=minutes,confirmed=True,renew=True)
                current,_=load_text_policy(self.root,'app')
                self.assertEqual(current['expires_at']-current['created_at'],minutes*60)
                self.assertEqual(set(current),set(self.policy))
                self.assertEqual(result['valid_minutes'],minutes);self.assertNotIn('valid_hours',result)
                self.assertEqual(self.database(),before)

    def test_existing_expired_charge_and_task_are_not_reset(self):
        task=self.send('Old synthetic task')['task_id'];self.send('/cancel '+task)
        before=self.database();old_id=self.policy['grant_id']
        with self.expired_clock():
            authorize_text(self.root,1,minutes=5,confirmed=True,renew=True)
            new,_=load_text_policy(self.root,'app')
        self.assertNotEqual(new['grant_id'],old_id);self.assertEqual(self.database(),before)
        self.assertEqual(self.used(),1)

    def test_active_hour_budget_cannot_be_replaced_by_minutes(self):
        before=self.path.read_bytes();database=self.database()
        result=text_authorization_preflight(self.root,1,minutes=5,renew=True)
        self.assertEqual(result['requested'],{'max_messages':1,'valid_minutes':5})
        self.assertEqual(result['code'],'POE_TEXT_AUTHORIZATION_STILL_ACTIVE')
        with self.assertRaisesRegex(BridgeError,'STILL_ACTIVE'):
            authorize_text(self.root,1,minutes=5,confirmed=True,renew=True)
        self.assertEqual(self.path.read_bytes(),before);self.assertEqual(self.database(),database)

    def test_minute_creation_requires_existing_confirmation(self):
        before=self.path.read_bytes()
        with self.expired_clock(),self.assertRaisesRegex(BridgeError,'SPEND_CONFIRMATION_REQUIRED'):
            authorize_text(self.root,1,minutes=5,renew=True)
        self.assertEqual(self.path.read_bytes(),before)

    def test_invalid_minute_types_and_ranges_never_write(self):
        before=self.path.read_bytes();database=self.database()
        for minutes in (True,False,0,4,61,5.0,'5',float('nan')):
            with self.subTest(minutes=minutes):
                result=text_authorization_preflight(self.root,1,minutes=minutes,renew=True)
                self.assertEqual(result['code'],'POE_TEXT_INVALID_BUDGET')
                with self.assertRaisesRegex(BridgeError,'INVALID_BUDGET'):
                    authorize_text(self.root,1,minutes=minutes,confirmed=True,renew=True)
        self.assertEqual(self.path.read_bytes(),before);self.assertEqual(self.database(),database)

    def test_hours_and_minutes_conflict_in_api_before_writing(self):
        before=self.path.read_bytes()
        with self.expired_clock():
            self.assertEqual(text_authorization_preflight(self.root,1,1,minutes=5,renew=True)['code'],'POE_TEXT_INVALID_BUDGET')
            with self.assertRaisesRegex(BridgeError,'INVALID_BUDGET'):
                authorize_text(self.root,1,24,minutes=5,confirmed=True,renew=True)
        self.assertEqual(self.path.read_bytes(),before)

    def test_default_day_and_explicit_hour_output_are_compatible(self):
        for args,hours in (({},24),({'hours':2},2)):
            with self.subTest(args=args),self.expired_clock():
                self.path.write_text(json.dumps(self.policy),encoding='utf-8')
                result=authorize_text(self.root,1,confirmed=True,renew=True,**args)
                new,_=load_text_policy(self.root,'app')
                self.assertEqual(result['valid_hours'],hours);self.assertNotIn('valid_minutes',result)
                self.assertEqual(new['expires_at']-new['created_at'],hours*3600)

    def test_pending_task_still_blocks_minute_creation(self):
        self.send('Pending synthetic task');before=self.path.read_bytes()
        with self.expired_clock():
            self.assertEqual(text_authorization_preflight(self.root,1,minutes=5,renew=True)['code'],'POE_TEXT_PENDING_WORK')
            with self.assertRaisesRegex(BridgeError,'PENDING_WORK'):
                authorize_text(self.root,1,minutes=5,confirmed=True,renew=True)
        self.assertEqual(self.path.read_bytes(),before)

    def test_executor_lock_blocks_creation_but_not_readonly_check(self):
        before=self.path.read_bytes()
        with self.expired_clock(),ProcessLock(self.root/'.local/browser-executor.lock'):
            self.assertTrue(text_authorization_preflight(self.root,1,minutes=5,renew=True)['ok'])
            with self.assertRaisesRegex(BridgeError,'GATEWAY_ALREADY_RUNNING'):
                authorize_text(self.root,1,minutes=5,confirmed=True,renew=True)
        self.assertEqual(self.path.read_bytes(),before)

    def test_cli_readonly_minutes_does_not_create_even_with_confirmation(self):
        before=self.path.read_bytes();database=self.database()
        with patch.object(cli,'ROOT',self.root),self.expired_clock(),patch('sys.argv',[
            'bridge','authorize-text','--max-messages','1','--minutes','5','--renew','--check','--confirm-owner-text-spend']),redirect_stdout(io.StringIO()) as output:
            self.assertEqual(cli.main(),0)
        result=json.loads(output.getvalue())
        self.assertEqual(result['requested'],{'max_messages':1,'valid_minutes':5})
        self.assertFalse(result['authorization_created']);self.assertEqual(self.path.read_bytes(),before)
        self.assertEqual(self.database(),database)

    def test_cli_mutually_exclusive_units_never_reach_authorization(self):
        before=self.path.read_bytes()
        with patch.object(cli,'ROOT',self.root),patch('sys.argv',[
            'bridge','authorize-text','--hours','1','--minutes','5','--renew','--confirm-owner-text-spend']),redirect_stderr(io.StringIO()),self.assertRaises(SystemExit) as failure:
            cli.main()
        self.assertEqual(failure.exception.code,2);self.assertEqual(self.path.read_bytes(),before)

    def test_cli_creates_minute_policy_only_with_explicit_confirmation(self):
        with patch.object(cli,'ROOT',self.root),self.expired_clock(),patch('sys.argv',[
            'bridge','authorize-text','--max-messages','1','--minutes','5','--renew','--confirm-owner-text-spend']),redirect_stdout(io.StringIO()) as output:
            cli.main();new,_=load_text_policy(self.root,'app')
        self.assertEqual(json.loads(output.getvalue())['valid_minutes'],5)
        self.assertEqual(new['expires_at']-new['created_at'],300)

    def test_minute_policy_expiry_uses_original_admission_and_dedup(self):
        with self.expired_clock():
            authorize_text(self.root,1,minutes=5,confirmed=True,renew=True)
            new,_=load_text_policy(self.root,'app')
        self.service=OwnerTextService(self.store,self.catalog,self.allowed,new)
        with patch('bridge.poe_text.time',SimpleNamespace(time=lambda:new['expires_at'])):
            first=self.send('Expired short synthetic question',mid='short-expired')
            second=self.send('Expired short synthetic question',mid='short-expired')
        self.assertEqual(first['code'],'POE_TEXT_AUTHORIZATION_EXPIRED');self.assertFalse(first['duplicate'])
        self.assertEqual(second,{**first,'duplicate':True})
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT used FROM poe_text_grants WHERE id=?',(new['grant_id'],)).fetchone()[0],0)
            self.assertEqual(c.execute('SELECT count(*) FROM tasks').fetchone()[0],0)


if __name__=='__main__':unittest.main()
