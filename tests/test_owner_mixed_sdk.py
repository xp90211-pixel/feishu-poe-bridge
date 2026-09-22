import json
import threading
import time
from types import SimpleNamespace
from unittest.mock import patch

from bridge.attachment_acceptance import FORMAT
from bridge.attachment_runtime import AttachmentPreviewRuntime
from bridge.owner_text_gateway7 import OwnerTextGatewayStore7
from bridge.poe_test import BOT, ENTRY, fingerprint
from test_attachment_sdk_session import SdkSessionFixture, tearDownModule
from test_m1 import event


class MixedSdkTests(SdkSessionFixture):
    fresh_attachment_topic=True

    def setUp(self):
        super().setUp()
        self.store=OwnerTextGatewayStore7(self.store.path)
        draft=next(r for r in self.rows('attachment_drafts') if r['id']==self.draft_id)
        manifest=json.loads(draft['manifest'])
        case={'format':FORMAT,'case_id':'c'*32,'scope':self.policy['scope'],'grant_id':self.policy['grant_id'],
            'policy_sha256':fingerprint(self.policy),'bot_id':BOT,'entry_url':ENTRY,'created_at':time.time(),
            'expires_at':min(time.time()+600,self.policy['expires_at']),'max_questions':1,
            'purpose':'synthetic mixed SDK lifecycle','question':manifest['question'],
            'files':[{k:f[k] for k in ('name','size','sha256','mime')} for f in manifest['files']],
            'synthetic':True,'stop_on_unknown':True}
        (self.root/'.local/attachment-acceptance.json').write_text(json.dumps(case),encoding='utf-8')

    def runtime(self,**options):
        runtime=AttachmentPreviewRuntime(self.store,self.catalog,self.config,self.transport,
            resource_source=self.source,owner_mixed=True,poll_interval=.02,heartbeat_interval=.05,
            startup_timeout=2,shutdown_timeout=.5,**options)
        self.addCleanup(runtime.close,5)
        return runtime

    def test_actual_sdk_frames_reach_mixed_commands_and_original_durable_reply(self):
        session=self.connected()
        self.assertEqual(session.runtime.status['workers_alive'],3)
        self.inbound(session,event('/files clear','alice','mixed-sdk-clear'))
        self.until(lambda:len(self.sockets[0].acks)==1)
        self.inbound(session,event('/settings','alice','mixed-sdk-settings'))
        self.until(lambda:len(self.sockets[0].acks)==2 and any('schema7_owner_mixed' in r['content'] for r in self.transport.items))
        self.inbound(session,event('synthetic mixed SDK question','alice','mixed-sdk-text'))
        self.until(lambda:len(self.sockets[0].acks)==3 and any(r['state']=='QUEUED' for r in self.rows('tasks')))
        self.assertTrue(all(ack['code']==200 for ack in self.sockets[0].acks))
        self.assertTrue(all(r['chat_id']=='chat-alice' for r in self.transport.items));self.assertEqual(self.used(),2)
        # This test verifies SDK frame delivery and complete cleanup, not the
        # fixture's shortened 0.5-second close deadline. Keep the same bounded
        # drain allowance used by SdkSessionFixture's cleanup and settled check.
        self.assertTrue(session.close(6));self.settled(session)
        self.assertFalse(self.health_value()['poe_send_enabled'])

    def test_pending_mixed_shutdown_keeps_queued_work_until_cleanup_completes(self):
        session=self.connected()
        self.inbound(session,event('/files clear','alice','mixed-close-clear'))
        self.until(lambda:len(self.sockets[0].acks)==1)
        self.inbound(session,event('synthetic queued work during cleanup','alice','mixed-close-question'))
        self.until(lambda:len(self.sockets[0].acks)==2 and any(r['state']=='QUEUED' for r in self.rows('tasks')))
        self.assertTrue(all(ack['code']==200 for ack in self.sockets[0].acks))
        tasks,grants=self.rows('tasks'),self.rows('poe_text_grants')
        self.assertEqual(sum(r['state']=='QUEUED' for r in tasks),1);self.assertEqual(self.used(),2)
        connection=self.sockets[0]
        release=threading.Event();connection.close_release=release;self.addCleanup(release.set)
        reserved=threading.Event();original_executor=session.runtime._executor
        def reserve(**kwargs):
            executor=original_executor(**kwargs);reserved.set();return executor
        with patch.object(session.runtime,'_executor',reserve):
            try:
                self.assertFalse(session.close(.05))
                self.assertTrue(connection.close_started.wait(3));self.assertTrue(reserved.wait(3))
                self.assertFalse(session.wait_closed(0));self.assertFalse(connection.closed)
                self.assertFalse(session.status['sdk_cleanup_complete'])
                self.assertFalse(session.runtime.status['poe_send_enabled'])
                self.lock_busy();self.lock_busy('browser-executor')
                self.assertEqual(self.rows('tasks'),tasks);self.assertEqual(self.rows('poe_text_grants'),grants)
            finally:release.set()
            self.assertTrue(session.close(6));self.settled(session)
        self.assertTrue(connection.closed);self.assertFalse(self.health_value()['poe_send_enabled'])
        self.assertEqual(self.rows('tasks'),tasks);self.assertEqual(self.rows('poe_text_grants'),grants)

    def test_both_capabilities_stay_off_until_sdk_connection_is_ready(self):
        self.connect_release=threading.Event();self.addCleanup(self.connect_release.set)
        session=self.make_session();errors=[]
        def start():
            try:session.__enter__()
            except Exception as e:errors.append(type(e).__name__)
        thread=threading.Thread(target=start);thread.start();self.assertTrue(self.connect_started.wait(3))
        self.assertEqual(session.runtime.status['state'],'PREPARED')
        health=self.health_value();self.assertFalse(health['owner_text_enabled']);self.assertFalse(health['poe_attachment_upload_support'])
        self.connect_release.set();thread.join(4);self.assertFalse(thread.is_alive());self.assertEqual(errors,[])
        self.assertTrue(self.health_value()['owner_text_enabled']);self.assertTrue(self.health_value()['poe_attachment_upload_support'])
        self.assertTrue(session.close(6));self.settled(session);self.assertEqual(self.used(),1)

    def test_disconnect_and_gateway_restart_preserve_one_queued_text_and_its_quota(self):
        session=self.connected();run_id=self.health_value()['run_id']
        self.inbound(session,event('/files clear','alice','mixed-reconnect-clear'))
        self.until(lambda:len(self.sockets[0].acks)==1)
        payload=event('synthetic mixed reconnect question','alice','mixed-reconnect-question')
        self.inbound(session,payload)
        self.until(lambda:len(self.sockets[0].acks)==2 and any(r['state']=='QUEUED' for r in self.rows('tasks')))
        tasks=self.rows('tasks');grants=self.rows('poe_text_grants')
        self.assertEqual(sum(r['state']=='QUEUED' for r in tasks),1);self.assertEqual(self.used(),2)
        first=self.sockets[0]
        self.connect_release=threading.Event();self.addCleanup(self.connect_release.set)
        session._loop.call_soon_threadsafe(first.inbox.put_nowait,RuntimeError('synthetic mixed disconnection'))
        self.until(lambda:session.status['state']=='RECONNECTING')
        self.assertTrue(first.closed);self.assertEqual(self.rows('tasks'),tasks)
        self.connect_release.set()
        self.until(lambda:len(self.sockets)==2 and session.status['state']=='CONNECTED')
        self.inbound(session,payload)
        self.until(lambda:len(self.sockets[-1].acks)==1)
        self.assertEqual(self.health_value()['run_id'],run_id)
        self.assertEqual(self.rows('tasks'),tasks);self.assertEqual(self.rows('poe_text_grants'),grants)
        self.assertTrue(session.close(6));self.settled(session)
        restarted=self.connected()
        self.assertNotEqual(self.health_value()['run_id'],run_id)
        self.inbound(restarted,payload)
        self.until(lambda:len(self.sockets[-1].acks)==1)
        self.assertEqual(self.rows('tasks'),tasks);self.assertEqual(self.rows('poe_text_grants'),grants)
        health=self.health_value()
        self.assertTrue(health['owner_text_enabled']);self.assertTrue(health['poe_attachment_upload_support'])
        task_id=next(r['id'] for r in tasks if r['state']=='QUEUED')
        notices=[r for r in self.rows('outbox') if r['content'].startswith('已排队（Poe /') and task_id in r['content']]
        self.assertEqual(len(notices),1);self.assertEqual(notices[0]['chat_id'],'chat-alice')
        self.assertTrue(restarted.close(6));self.settled(restarted)

    def expire_clock(self, now):
        for module in ('bridge.owner_mixed', 'bridge.poe_text', 'bridge.attachment_acceptance'):
            guard=patch(module+'.time', SimpleNamespace(time=lambda:now))
            guard.start();self.addCleanup(guard.stop)

    def check_expected_expiry(self, deadline):
        session=self.connected();before=self.rows('poe_text_grants')
        self.expire_clock(deadline)
        self.assertTrue(session.wait_closed(6))
        self.settled(session)
        self.assertEqual(session.runtime.status['code'],'MIXED_AUTHORIZATION_EXPIRED')
        health=self.health_value()
        self.assertEqual((health['gateway'],health['worker']),('stopped','stopped'))
        self.assertFalse(health['owner_text_enabled']);self.assertFalse(health['poe_attachment_upload_support'])
        self.assertEqual(self.rows('poe_text_grants'),before)
        self.assertEqual(self.transport.items,[])

    def test_unchanged_policy_expiry_drains_sdk_and_preserves_budget(self):
        self.check_expected_expiry(self.policy['expires_at'])

    def test_earlier_case_expiry_drains_sdk_and_preserves_budget(self):
        case=json.loads((self.root/'.local/attachment-acceptance.json').read_text(encoding='utf-8'))
        self.assertLess(case['expires_at'],self.policy['expires_at'])
        self.check_expected_expiry(case['expires_at'])

    def test_changed_case_at_expiry_is_still_a_runtime_failure(self):
        session=self.connected();before=self.rows('poe_text_grants')
        path=self.root/'.local/attachment-acceptance.json'
        case=json.loads(path.read_text(encoding='utf-8'))
        path.write_text(json.dumps({**case,'purpose':'changed at expiry'}),encoding='utf-8')
        self.expire_clock(self.policy['expires_at'])
        self.assertTrue(session.wait_closed(6))
        self.settled(session,'ATTACHMENT_SDK_RUNTIME_FAILED')
        self.assertEqual(session.runtime.status['code'],'ATTACHMENT_RUNTIME_HEARTBEAT_FAILED')
        self.assertEqual(self.rows('poe_text_grants'),before)
