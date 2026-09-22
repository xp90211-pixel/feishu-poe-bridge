from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from dataclasses import replace
import json
import sqlite3
import unittest
from unittest.mock import patch

from bridge.attachment_commands import AttachmentCommandRouter
from bridge.attachment_drafts import AttachmentDrafts
from bridge.attachment_repository import AttachmentJobRepository
from bridge.domain import BridgeError, Incoming, Scope
from bridge.feishu_files import FileReference
from bridge.poe_text import OwnerTextService
from test_attachment_schema7 import Schema7Fixture
from test_m1 import event


class CommandFixture(Schema7Fixture):
    def setUp(self):
        super().setUp()
        self.owner = OwnerTextService(self.store,self.catalog,self.allowed,self.policy,
            parameters_enabled=True,attachment_drafts=self.drafts)
        self.router = AttachmentCommandRouter(self.repo,self.owner)
        self.gateway.service = self.router
        with self.store.transaction() as c:c.execute("UPDATE outbox SET state='SENT'")
        self.old_outbox={row['id'] for row in self.rows('outbox')}

    def command(self,text,mid='command'):
        return self.router.handle(Incoming(self.scope,mid,text))

    def queue(self):
        result=self.command('/files send '+self.grant,mid='router-send')
        self.assertTrue(result['ok']);self.task_id=result['task_id']
        session=self.rows('poe_text_sessions')[0]
        from bridge.poe_text import history_hash
        self.job={'task_id':self.task_id,'tab_id':12,'document_id':'synthetic-document',
            'target_url':session['chat_url'],'history_sha256':history_hash(json.loads(session['history']))}
        return result

    def claim_attachment(self):
        return self.repo.claim(self.task_id,run_id=self.preview_health['run_id'],native_session='7'*32,
            tab_id=12,document_id='synthetic-document',target_url=self.job['target_url'],
            observed_history_sha256=self.job['history_sha256'])

    def image(self):
        with closing(self.store.connect()) as c:
            names=[row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
            return {name:[tuple(row) for row in c.execute('SELECT rowid,* FROM '+name+' ORDER BY rowid')] for name in names}

    def new_outbox(self):return [row for row in self.rows('outbox') if row['id'] not in self.old_outbox]


class AttachmentCommandTests(CommandFixture):
    def test_submit_status_cancel_and_clear_share_gateway_router_without_another_charge(self):
        payload=event('/files send '+self.grant,'alice','router-send')
        sent=self.gateway.accept(payload);self.task_id=sent['task_id'];self.assertTrue(sent['ok'])
        again=self.gateway.accept(payload);self.assertTrue(again['duplicate']);self.assertEqual(again['task_id'],self.task_id)
        files=json.loads(self.command('/files',mid='files-before-cancel')['text'])
        self.assertEqual(files['poe_questions_charged'],1);self.assertEqual(files['task']['phase'],'QUEUED')
        self.assertTrue(files['preview'])
        status=self.command('/files task '+self.task_id,mid='task-status')['text']
        self.assertIn(self.task_id+' QUEUED / QUEUED',status)
        cancelled=self.gateway.accept(event('/cancel '+self.task_id,'alice','router-cancel'))
        self.assertTrue(cancelled['ok']);self.assertEqual(cancelled['state'],'CANCELLED')
        clear=self.command('/files clear',mid='clear-after-cancel');self.assertTrue(clear['ok'])
        self.assertNotIn('没有向 Poe 上传或消耗',clear['text']);self.assertIn('不恢复',clear['text'])
        self.assert_preserved('CANCELLED');self.assertEqual(len(list(self.drafts.directory.glob('*.bin'))),3)
        self.drafts.sweep();self.assertEqual(list(self.drafts.directory.glob('*.bin')),[])

    def test_charged_draft_clear_is_a_durable_failure_and_never_clears_running_or_queued_files(self):
        self.queue();result=self.command('/files clear',mid='blocked-clear')
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_ACTIVE_TASK_USE_CANCEL_OR_REVIEW')
        self.assert_preserved('QUEUED')
        with closing(self.store.connect()) as c:self.assertEqual(self.drafts.active(c)['state'],'SEALED')
        self.command('/cancel '+self.task_id,mid='cancel-after-block')
        duplicate=self.command('/files clear',mid='blocked-clear')
        self.assertTrue(duplicate['duplicate']);self.assertEqual(duplicate['code'],result['code'])
        self.assertEqual(len([row for row in self.new_outbox() if row['content']==result['text']]),1)

    def test_bare_owner_service_also_refuses_clear_of_a_consumed_attachment_task(self):
        self.queue();result=self.owner.handle(Incoming(self.scope,'bare-clear','/files clear'))
        self.assertFalse(result['ok']);self.assertEqual(result['code'],'ATTACHMENT_ACTIVE_TASK_USE_CANCEL_OR_REVIEW')
        self.assert_preserved('QUEUED')

    def test_running_cancel_returns_fixed_durable_failure_and_does_not_later_execute(self):
        self.queue();claim=self.claim_attachment()
        payload=event('/cancel '+self.task_id,'alice','running-cancel')
        result=self.gateway.accept(payload);self.assertFalse(result['ok'])
        self.assertEqual(result['code'],'ATTACHMENT_TASK_NOT_CANCELLABLE')
        self.assert_preserved('RUNNING');self.repo.hold(claim)
        again=self.gateway.accept(payload);self.assertTrue(again['duplicate']);self.assertEqual(again['code'],result['code'])
        self.assert_preserved('NEEDS_REVIEW')

    def test_unknown_command_formatted_and_reply_commands_are_rejected_once_with_no_task(self):
        for i,msg in enumerate((Incoming(self.scope,'bad-command','/files send invalid'),
            Incoming(self.scope,'formatted-command','/files clear',source_kind='post'),
            Incoming(self.scope,'reply-command','/files clear',reply_to='unrelated'))):
            result=self.router.handle(msg);self.assertFalse(result['ok'])
            self.assertTrue(self.router.handle(msg)['duplicate'])
            self.assertEqual(self.used(),1)
        self.assertEqual(len(self.new_outbox()),3)

    def test_status_is_owner_scoped_and_does_not_return_question_filename_grant_or_route(self):
        self.queue();status=self.command('/status',mid='status')['text']
        for private in ('synthetic migration question','只回复附件','跨块.txt',self.grant,self.scope.chat_id):
            self.assertNotIn(private,status)
        before=self.image()
        with self.assertRaises(BridgeError):
            self.router.handle(Incoming(Scope('app','tenant','alice','other-chat'),'other-status','/status'))
        self.assertEqual(self.image(),before)

    def test_ordinary_settings_and_local_file_receiving_retain_original_owner_service(self):
        settings=self.command('/settings',mid='settings')
        self.assertEqual(json.loads(settings['text'])['remaining_messages'],self.budget-1)
        blocked=self.command('ordinary text with active draft',mid='ordinary')
        self.assertFalse(blocked['ok']);self.assertEqual(blocked['code'],'FILE_DRAFT_ACTIVE')
        self.assertTrue(self.command('/files clear',mid='local-clear')['ok'])
        batch=self.command('/files new',mid='router-new');self.assertTrue(batch['ok'])
        self.source.files['router-local-file']=(b'synthetic local file\n',21)
        received=self.router.handle(Incoming(self.scope,'router-file','',kind='file',
            file_reference=FileReference('router-local-file','router.txt'),reply_to='router-new'))
        self.assertTrue(received['ok']);self.assertTrue(self.drafts.poll_once())
        self.assertEqual(self.used(),1)

    def test_existing_legacy_draft_receipt_is_returned_without_reinterpreting_its_source_id(self):
        before=self.image()
        result=self.command('/files clear',mid='schema7-batch')
        self.assertTrue(result['duplicate']);self.assertEqual(result['draft_id'],self.draft_id)
        self.assertEqual(self.image(),before)

    def test_reused_router_source_cannot_switch_to_ordinary_text_or_change_command(self):
        self.command('/status',mid='same-source');before=self.image()
        for text in ('ordinary text','/files clear'):
            with self.assertRaises(BridgeError):self.command(text,mid='same-source')
            self.assertEqual(self.image(),before)

    def test_submit_or_cancel_receipts_cannot_be_reinterpreted_as_another_action(self):
        self.queue();before=self.image()
        with self.assertRaises(BridgeError):self.command('/cancel '+self.task_id,mid='router-send')
        self.assertEqual(self.image(),before)
        self.command('/cancel '+self.task_id,mid='same-cancel');before=self.image()
        with self.assertRaises(BridgeError):self.command('/files',mid='same-cancel')
        self.assertEqual(self.image(),before)

    def test_parallel_identical_commands_create_one_status_receipt(self):
        with ThreadPoolExecutor(max_workers=4) as pool:
            results=list(pool.map(lambda _:self.command('/status',mid='parallel-status'),range(4)))
        self.assertEqual(sum(not result['duplicate'] for result in results),1)
        self.assertEqual(len(self.new_outbox()),1);self.assertEqual(self.used(),1)

    def test_unknown_delivery_is_not_resent_when_router_is_reconstructed(self):
        result=self.command('/files send invalid',mid='unknown-delivery')
        self.transport.fail=True
        with self.assertLogs('bridge',level='ERROR'):self.assertTrue(self.gateway.poll_once())
        router=AttachmentCommandRouter(self.repo,self.owner)
        self.assertTrue(router.handle(Incoming(self.scope,'unknown-delivery','/files send invalid'))['duplicate'])
        self.assertFalse(self.gateway.poll_once());self.assertEqual(len(self.transport.items),1)
        self.assertEqual(self.new_outbox()[0]['content'],result['text'])

    def test_missing_notice_or_corrupt_response_is_not_repaired_on_redelivery(self):
        self.command('/status',mid='missing-notice')
        with self.store.transaction() as c:c.execute('DELETE FROM outbox WHERE id=?',(self.new_outbox()[0]['id'],))
        before=self.image()
        with self.assertRaisesRegex(BridgeError,'RECEIPT_CHANGED'):self.command('/status',mid='missing-notice')
        self.assertEqual(self.image(),before)
        self.command('/status',mid='corrupt-response')
        with self.store.transaction() as c:
            row=c.execute("SELECT receipt FROM inbound WHERE message_id='corrupt-response'").fetchone()
            saved=json.loads(row[0]);saved['public']['text']='synthetic tampered status'
            c.execute("UPDATE inbound SET receipt=? WHERE message_id='corrupt-response'",(json.dumps(saved),))
        before=self.image()
        with self.assertRaisesRegex(BridgeError,'RECEIPT_CHANGED'):self.command('/status',mid='corrupt-response')
        self.assertEqual(self.image(),before)

    def test_sql_failure_while_writing_error_receipt_does_not_acknowledge_or_keep_partial_rows(self):
        before=self.image();original=self.store.transaction
        @contextmanager
        def denied():
            with original() as c:
                c.set_authorizer(lambda a,b,_c,_d,_e:sqlite3.SQLITE_DENY if (a,b)==(sqlite3.SQLITE_INSERT,'outbox') else sqlite3.SQLITE_OK)
                try:yield c
                finally:c.set_authorizer(None)
        with patch.object(self.store,'transaction',denied),self.assertRaises(sqlite3.DatabaseError):
            self.command('/files send invalid',mid='storage-failure')
        self.assertEqual(self.image(),before)
        self.assertFalse(self.command('/files send invalid',mid='storage-failure')['ok'])

    def test_late_business_error_in_cancel_rolls_back_cancel_before_error_receipt_is_saved(self):
        self.queue();original=self.router.lifecycle.handle_in_transaction
        def late(c,msg):original(c,msg);raise BridgeError('synthetic private detail')
        with patch.object(self.router.lifecycle,'handle_in_transaction',late):
            result=self.command('/cancel '+self.task_id,mid='late-cancel')
        self.assertEqual(result['code'],'ATTACHMENT_COMMAND_REJECTED');self.assertNotIn('private detail',result['text'])
        self.assert_preserved('QUEUED');self.assertEqual(self.rows('attachment_upload_grants')[0]['revoked'],0)
        self.assertEqual(self.rows('attachment_upload_jobs')[0]['phase'],'QUEUED')
        self.assertEqual(len([row for row in self.rows('review_audit') if row['object_type']=='attachment_lifecycle']),0)
        self.assertTrue(self.command('/cancel '+self.task_id,mid='late-cancel')['duplicate'])

    def test_unexpected_cancel_failure_rolls_back_entire_event_before_successful_redelivery(self):
        self.queue();original=self.router.lifecycle.handle_in_transaction;before=self.image()
        def broken(c,msg):original(c,msg);raise RuntimeError('synthetic callback failure')
        with patch.object(self.router.lifecycle,'handle_in_transaction',broken),self.assertRaises(RuntimeError):
            self.command('/cancel '+self.task_id,mid='callback-failure')
        self.assertEqual(self.image(),before)
        result=self.command('/cancel '+self.task_id,mid='callback-failure')
        self.assertTrue(result['ok']);self.assertFalse(result['duplicate']);self.assert_preserved('CANCELLED')


class ServiceTransactionTests(CommandFixture):
    def test_borrowed_connection_is_checked_and_owner_chat_guard_is_not_bypassed(self):
        msg=Incoming(self.scope,'borrowed','/settings')
        with closing(self.store.connect()) as c:
            with self.assertRaisesRegex(BridgeError,'STORE_TRANSACTION_REQUIRED'):self.owner.handle_in_transaction(c,msg)
        before=self.image()
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError,'POE_TEXT_OWNER_CHAT_REQUIRED'):
                self.owner.handle_in_transaction(c,replace(msg,scope=Scope('app','tenant','alice','other-chat')))
        self.assertEqual(self.image(),before)

    def test_foreign_and_shadowed_caller_transactions_are_rejected_before_service_writes(self):
        msg=Incoming(self.scope,'wrong-connection','/settings')
        with closing(sqlite3.connect(':memory:')) as foreign:
            foreign.execute('PRAGMA foreign_keys=ON');foreign.execute('BEGIN IMMEDIATE')
            with self.assertRaisesRegex(BridgeError,'STORE_TRANSACTION_DATABASE_MISMATCH'):
                self.owner.handle_in_transaction(foreign,msg)
        before=self.image()
        with self.store.transaction() as c:
            c.execute('CREATE TEMP TABLE inbound(id)')
            with self.assertRaisesRegex(BridgeError,'STORE_TRANSACTION_DATABASE_MISMATCH'):
                self.owner.handle_in_transaction(c,msg)
        self.assertEqual(self.image(),before)

    def test_subservices_join_outer_transaction_without_commit_and_caller_rollback_removes_all_effects(self):
        before=self.image()
        with self.assertRaisesRegex(RuntimeError,'synthetic rollback'):
            with self.store.transaction() as c:
                result=self.router.submission.handle_in_transaction(c,Incoming(self.scope,'borrowed-send','/files send '+self.grant))
                self.assertTrue(result['ok']);self.assertEqual(self.image(),before)
                self.router.lifecycle.handle_in_transaction(c,Incoming(self.scope,'borrowed-cancel','/cancel '+result['task_id']))
                raise RuntimeError('synthetic rollback')
        self.assertEqual(self.image(),before);self.assertEqual(self.used(),1)
