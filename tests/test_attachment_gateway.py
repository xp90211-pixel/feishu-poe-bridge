from contextlib import closing
from dataclasses import replace
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import unittest

from bridge.attachment_gateway import AttachmentPreviewGateway
from bridge.attachment_host_session import AttachmentHostSession
from bridge.attachment_repository import EXECUTOR, MODE
from bridge.config import FeishuConfig
from bridge.domain import BridgeError
from bridge.feishu import Gateway
from bridge.lock import ProcessLock
from test_attachment_repository import RepositoryFixture
from test_attachment_schema7 import Schema7Fixture
from test_m1 import event

ROOT = Path(__file__).resolve().parents[1]


class GatewayFixture(Schema7Fixture):
    def setUp(self):
        super().setUp()
        self.config = FeishuConfig('app', 'synthetic', 'tenant', self.allowed)
        self.gateway_lock = ProcessLock(self.root/'.local/gateway.lock')
        self.gateway_lock.__enter__(); self.addCleanup(self.gateway_lock.__exit__, None, None, None)

    def factory(self, config=None):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            return AttachmentPreviewGateway(self.store, self.catalog, config or self.config, self.transport,
                resource_source=self.source, gateway_lock=self.gateway_lock, executor_lock=executor)

    def ready(self):
        self.gateway = self.factory(); self.repo = self.gateway.repository
        self.gateway.update_health(gateway='running', worker='running'); self.gateway.save_health()
        return self.gateway

    def health_value(self):
        with closing(self.store.connect()) as c:
            return json.loads(c.execute("SELECT value FROM runtime_health WHERE key='gateway'").fetchone()[0])

    def image(self):
        with closing(self.store.connect()) as c:
            names = [row[0] for row in c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT GLOB 'sqlite_*' ORDER BY name")]
            return {name:[tuple(row) for row in c.execute('SELECT rowid,* FROM '+name+' ORDER BY rowid')] for name in names}


class AttachmentGatewayTests(GatewayFixture):
    def test_factory_reuses_existing_owner_state_without_grant_or_topic_creation(self):
        before = self.image(); gateway = self.factory()
        after = self.image(); before['runtime_health'] = after['runtime_health']
        self.assertEqual(after, before); self.assertEqual(self.used(), 1)
        self.assertEqual(self.health_value()['gateway'], 'starting')
        self.assertEqual(self.health_value()['run_id'], gateway._preview_identity['run_id'])
        self.assertEqual(gateway.retirement['retired'], 0)
        self.assertIs(gateway.retirement['new_execution_allowed'], False)

    def test_actual_default_health_writer_is_incompatible_but_preview_writer_matches_repository(self):
        self.gateway.update_health(gateway='running', worker='running'); self.gateway.save_health()
        with self.store.transaction() as c:
            with self.assertRaisesRegex(BridgeError, 'PREVIEW_GATEWAY_REQUIRED'): self.repo._context(c)
        gateway = self.ready()
        with self.store.transaction() as c: health, policy, _, _ = self.repo._context(c)
        self.assertEqual((health['executor'], health['mode']), (EXECUTOR, MODE))
        self.assertEqual(health['run_id'], gateway._preview_identity['run_id'])
        self.assertEqual(policy, self.policy); self.assertFalse(health['poe_send_enabled'])

    def test_heartbeat_pins_identity_mode_and_capabilities_despite_overriding_health_updates(self):
        gateway = self.ready(); original = self.health_value()
        gateway.update_health(executor='browser_text', mode='POE_OWNER_TEXT', run_id='9'*32,
            app_id='different', poe_policy_hash='0'*64, poe_send_enabled=True, poe_attachment_upload_support=True,
            owner_text_enabled=True, attachment_drafts_local_only=False, text_post_support=True)
        gateway.save_health(); health = self.health_value()
        for key in ('executor','mode','run_id','app_id','poe_policy_hash','poe_send_enabled',
                    'poe_attachment_upload_support','owner_text_enabled','attachment_drafts_local_only','text_post_support'):
            self.assertEqual(health[key], original[key])
        with self.store.transaction() as c: self.repo._context(c)

    def test_gateway_lock_is_required_at_construction_and_each_health_write(self):
        with ProcessLock(self.root/'.local/browser-executor.lock') as executor:
            with self.assertRaisesRegex(BridgeError, 'LOCKS_REQUIRED'):
                AttachmentPreviewGateway(self.store, self.catalog, self.config, self.transport,
                    resource_source=self.source, executor_lock=executor)
        gateway = self.ready(); before = self.image(); self.gateway_lock.__exit__(None,None,None)
        with self.assertRaisesRegex(BridgeError, 'GATEWAY_LOCK_REQUIRED'): gateway.save_health()
        self.assertEqual(self.image(), before)

    def test_owner_mismatch_and_new_policy_grant_do_not_create_or_reset_local_authorization(self):
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'OWNER_CHANGED'):
            self.factory(replace(self.config, tenant_key='another-tenant'))
        self.assertEqual(self.image(), before)
        original = self.path.read_bytes(); changed = {**self.policy, 'grant_id':'e'*32}
        try:
            self.path.write_text(json.dumps(changed), encoding='utf-8')
            with self.assertRaisesRegex(BridgeError, 'EXISTING_GRANT_REQUIRED'): self.factory()
        finally: self.path.write_bytes(original)
        self.assertEqual(self.image(), before)

    def test_other_pending_text_work_blocks_preview_factory_instead_of_stranding_the_queue(self):
        with self.store.transaction() as c:
            c.execute("INSERT INTO tasks(id,scope,state,snapshot,created) VALUES(?,?,'QUEUED',?,99999999999)",
                ('e'*32, self.scope.key(), json.dumps({'mode':'poe_owner_text'})))
        before = self.image()
        with self.assertRaisesRegex(BridgeError, 'OTHER_WORK_PENDING'): self.factory()
        self.assertEqual(self.image(), before)

    def test_plain_and_rich_text_are_rejected_once_without_tasks_or_charges(self):
        self.ready(); tasks = self.rows('tasks'); used = self.used()
        payloads = [event('ordinary preview question', 'alice', 'preview-text')]
        rich = event('', 'alice', 'preview-post'); message = rich['event']['message']
        message['message_type'] = 'post'
        message['content'] = json.dumps({'zh_cn':{'title':'', 'content':[[{'tag':'text','text':'rich preview question'}]]}})
        payloads.append(rich)
        for payload in payloads:
            result = self.gateway.accept(payload); self.assertFalse(result['ok'])
            self.assertEqual(result['code'], 'ATTACHMENT_PREVIEW_TEXT_DISABLED')
            duplicate = self.gateway.accept(payload); self.assertTrue(duplicate['duplicate'])
        self.assertEqual(self.rows('tasks'), tasks); self.assertEqual(self.used(), used)
        self.assertEqual(len([row for row in self.rows('outbox') if row['id'] not in self.original_outbox]), 2)

    def test_help_settings_and_topic_copy_describe_preview_capabilities(self):
        self.ready()
        result = self.gateway.accept(event('/help', 'alice', 'preview-help'))
        self.assertIn('普通文字问答在此模式下不执行', result['text'])
        result = self.gateway.accept(event('/settings', 'alice', 'preview-settings'))
        settings = json.loads(result['text'])
        self.assertEqual(settings['mode'], MODE); self.assertFalse(settings['owner_text_enabled'])
        self.assertFalse(settings['poe_send_enabled']); self.assertTrue(settings['attachment_transfer_preview'])
        self.assertTrue(self.gateway.accept(event('/files clear', 'alice', 'preview-clear'))['ok'])
        result = self.gateway.accept(event('/new', 'alice', 'preview-new'))
        self.assertTrue(result['ok']); self.assertIn('Poe上传尚未启用', result['text'])
        self.assertEqual(self.used(), 1)

    def test_actual_gateway_submit_status_cancel_and_durable_delivery_use_one_factory(self):
        self.ready(); first = self.enqueue()
        self.assertEqual(first['task_id'], self.task_id); self.assertTrue(self.gateway.accept(self.payload)['duplicate'])
        status = self.gateway.accept(event('/files task '+self.task_id, 'alice', 'preview-status'))
        self.assertIn('QUEUED / QUEUED', status['text'])
        cancelled = self.gateway.accept(event('/cancel '+self.task_id, 'alice', 'preview-cancel'))
        self.assertTrue(cancelled['ok']); self.assertEqual(cancelled['state'], 'CANCELLED')
        for _ in range(3): self.assertTrue(self.gateway.poll_once())
        self.assertFalse(self.gateway.poll_once()); self.assertEqual(len(self.transport.items), 3)
        self.assert_preserved('CANCELLED')

    def test_new_file_event_download_seal_and_explicit_submit_use_the_factory_owner_service(self):
        self.ready(); self.assertTrue(self.gateway.accept(event('/files clear','alice','factory-clear'))['ok'])
        batch = self.gateway.accept(event('/files new','alice','factory-batch'))
        self.assertTrue(batch['ok']); data = b'synthetic factory file\n'
        self.source.files['factory-resource'] = (data, len(data))
        payload = event('', 'alice', 'factory-file'); message = payload['event']['message']
        message.update(message_type='file', parent_id='factory-batch',
                       content=json.dumps({'file_key':'factory-resource','file_name':'factory.txt'}))
        received = self.gateway.accept(payload); self.assertTrue(received['ok'])
        self.assertTrue(self.gateway.attachment_drafts.poll_once())
        self.assertTrue(self.gateway.accept(event('/files question 只回复合成代号。','alice','factory-question'))['ok'])
        review = self.gateway.accept(event('/files review','alice','factory-review'))
        token = re.search(r'/files confirm ([0-9a-f]{12})', review['text']).group(1)
        sealed = self.gateway.accept(event('/files confirm '+token,'alice','factory-confirm'))
        self.assertTrue(sealed['ok']); self.assertEqual(self.used(), 1)
        grant = self.gateway.repository.approve(batch['draft_id'], sealed['manifest_sha256'], confirmed=True)
        result = self.gateway.accept(event('/files send '+grant,'alice','factory-send'))
        self.assertTrue(result['ok']); self.assertEqual(self.used(), 2)
        task = next(row for row in self.rows('tasks') if row['id'] == result['task_id'])
        snapshot = json.loads(task['snapshot']); self.assertEqual(snapshot['draft_id'], batch['draft_id'])
        self.assertEqual(snapshot['attachments'][0]['name'], 'factory.txt')
        self.assertEqual(snapshot['attachments'][0]['size'], len(data))

    def test_early_starting_or_failed_heartbeat_never_allows_attachment_enqueue(self):
        gateway = self.factory()
        result = gateway.accept(self.payload); self.assertFalse(result['ok']); self.assertEqual(self.used(), 1)
        gateway.update_health(gateway='running', worker='failed'); gateway.save_health()
        result = gateway.accept(event('/files send '+self.grant, 'alice', 'failed-worker'))
        self.assertFalse(result['ok']); self.assertEqual(self.used(), 1)

    def test_factory_stops_original_running_attachment_before_missing_policy_prevents_new_start(self):
        self.enqueue()
        self.repo.claim(self.task_id, run_id=self.preview_health['run_id'], native_session='7'*32,
            tab_id=self.job['tab_id'], document_id=self.job['document_id'], target_url=self.job['target_url'],
            observed_history_sha256=self.job['history_sha256'])
        original = self.path.read_bytes()
        try:
            self.path.unlink()
            with self.assertRaises(BridgeError): self.factory()
        finally: self.path.write_bytes(original)
        self.assert_preserved('NEEDS_REVIEW'); self.assert_review_notice()
        second = self.factory(); self.assertEqual(second.retirement['retired'], 0)

    def test_unknown_delivery_is_preserved_across_factory_reconstruction(self):
        self.ready(); self.enqueue(); self.transport.fail = True
        with self.assertLogs('bridge', level='ERROR'): self.assertTrue(self.gateway.poll_once())
        self.gateway = self.factory(); self.gateway.update_health(gateway='running', worker='running')
        self.gateway.save_health(); self.store.recover_delivery()
        self.assertTrue(self.gateway.accept(self.payload)['duplicate'])
        self.assertFalse(self.gateway.poll_once()); self.assertEqual(len(self.transport.items), 1)
        self.assert_preserved('QUEUED')


class PreviewGatewaySchema6Tests(RepositoryFixture):
    def test_schema6_gateway_cannot_activate_new_preview_factory(self):
        with self.assertRaisesRegex(BridgeError, 'STORE_REQUIRED'):
            AttachmentPreviewGateway(self.store, self.catalog,
                FeishuConfig('app','synthetic','tenant',self.allowed), None, resource_source=self.source)


@unittest.skipUnless(os.name == 'nt' and shutil.which('node'), 'Windows and Node required')
class PreviewGatewayPipeTests(GatewayFixture):
    def test_real_heartbeat_loop_and_node_native_pipe_transfer_then_deliver_one_pause_notice(self):
        self.ready(); self.enqueue(); self.assertTrue(self.gateway.poll_once())
        stop, failures = threading.Event(), []
        def heartbeat():
            try:
                while not stop.wait(0.05): self.gateway.save_health()
            except Exception: failures.append('heartbeat failed')
        worker = threading.Thread(target=heartbeat); worker.start()
        try:
            proc = subprocess.run([shutil.which('node'), str(ROOT/'tests/attachment_client_pipe.mjs'),
                sys.executable, str(self.root), json.dumps(self.job), 'schema7'], cwd=ROOT, capture_output=True, timeout=15)
        finally: stop.set(); worker.join(timeout=8)
        self.assertFalse(worker.is_alive()); self.assertEqual(failures, [])
        self.assertEqual(proc.returncode, 0); self.assertEqual(proc.stderr, b'')
        result = json.loads(proc.stdout); self.assertEqual(result['state'], 'READY'); self.assertEqual(len(result['files']), 3)
        self.assertTrue(self.gateway.poll_once()); self.assertFalse(self.gateway.poll_once())
        self.assertEqual(len(self.transport.items), 2); self.assert_review_notice('SENT')
        self.assert_preserved('NEEDS_REVIEW')
        with AttachmentHostSession(self.repo) as host: self.assertEqual(host.status['recovered_tasks'], 0)
