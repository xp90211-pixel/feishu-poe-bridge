import json
import os
from pathlib import Path
import subprocess
import sys

from bridge.domain import BridgeError
from attachment_refresh_fixture import RefreshFixture


class AttachmentRefreshProcessTests(RefreshFixture):
    def test_exit_after_activation_before_claim_keeps_one_binding_and_one_new_task(self):
        self.create_intent(); self.dispatch(); self.observe(); self.ack()
        used = self.used()
        script = (
            'import os,sys\n'
            'from pathlib import Path\n'
            'from bridge.attachment_refresh_cycle import locked\n'
            'locked(Path(sys.argv[1]),lambda tx:tx.activate(*sys.argv[2:5]))\n'
            'os._exit(23)\n'
        )
        run = subprocess.run([sys.executable, '-X', 'utf8', '-c', script, str(self.root),
            self.origin_id, self.refresh_id, self.command_id], cwd=Path(__file__).resolve().parents[1],
            capture_output=True, text=True, encoding='utf-8', timeout=15,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
        self.assertEqual(run.returncode, 23, run.stdout + run.stderr)
        stages = self.stages()
        self.assertEqual(tuple(stages), ('INTENT', 'OBSERVED', 'ACTIVE'))
        self.assertEqual(self.used(), used)
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_REFRESH_ALREADY_RECORDED'):
            self.activate()
        self.runtime = self.ready()
        self.refreshed_host()
        first = self.send('synthetic continuation after activation process exit', mid='refresh-after-exit')
        duplicate = self.send('synthetic continuation after activation process exit', mid='refresh-after-exit')
        self.assertTrue(first['ok'], first)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(duplicate['task_id'], first['task_id'])
        self.assertEqual(self.used(), used + 1)
        request = self.request('claim')
        claimed = self.host.respond(request)
        self.job = claimed['job']
        self.assertEqual(self.job['task_id'], first['task_id'])
        frozen = self.store.task(first['task_id'])
        self.assertEqual(self.host.respond(request), claimed)
        self.assertEqual(self.store.task(first['task_id']), frozen)
        self.assertEqual(self.job['attachment_followup']['binding_id'], self.refresh_id)
        self.assertEqual(self.job['attachment_followup']['document_id'], 'synthetic-refreshed-document')
        self.finish('synthetic answer after activation process exit')
        self.assertEqual(self.store.task(first['task_id'])['state'], 'SUCCEEDED')
        self.assertEqual(self.used(), used + 1)
        self.assertEqual(self.stages(), stages)
        self.assert_origin_retained()

    def execute(self, scenario='success'):
        self.create_intent();self.dispatch()
        run=subprocess.run(['node','tests/attachment_refresh_process_client.mjs'],cwd=Path(__file__).resolve().parents[1],
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':scenario,
                              'link':self.page_job['args']['attachment_followup'],'command':self.command})+'\n',
            capture_output=True,text=True,encoding='utf-8',timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(run.returncode,0,run.stdout+'\n'+run.stderr)
        value=json.loads(run.stdout)
        self.assertEqual((value['clicks'],value['file_events']),(0,0))
        self.assertTrue(all(value['native_diagnostic']['ends'].values()),value)
        self.assert_origin_retained();self.assertEqual(self.used(),2)
        return value

    def test_real_native_inspection_then_refreshed_followup_preserves_upload_once(self):
        value=self.execute()
        self.assertTrue(value['result']['ok'],value)
        self.assertEqual(value['native_diagnostic']['exit'],{'code':0,'signal':None},value)
        self.assertEqual(value['requests'],['hello','observe'])
        self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
        self.ack();self.activate();self.runtime=self.ready()
        result=self.send('synthetic refreshed Native followup');self.assertTrue(result['ok'],result)
        snap=json.loads(self.store.task(result['task_id'])['snapshot'])
        run=subprocess.run(['node','tests/attachment_followup_process_client.mjs'],cwd=Path(__file__).resolve().parents[1],
            input=json.dumps({'root':str(self.root),'python':sys.executable,'scenario':'success',
                'link':snap['attachment_followup'],'answer':'refreshed answer','user_id':'message-8201',
                'assistant_id':'message-8202','prior':[]})+'\n',capture_output=True,text=True,encoding='utf-8',timeout=35,
            creationflags=subprocess.CREATE_NO_WINDOW if os.name=='nt' else 0)
        self.assertEqual(run.returncode,0,run.stdout+'\n'+run.stderr)
        follow=json.loads(run.stdout);self.assertEqual(follow['status']['completed'],1,follow)
        self.assertEqual((follow['clicks'],follow['file_events']),(1,0))
        self.assertEqual(self.store.task(result['task_id'])['state'],'SUCCEEDED');self.assert_origin_retained()
        self.assertEqual(self.used(),3)

    def test_lost_last_native_reply_keeps_observed_but_cannot_activate(self):
        value=self.execute('lost_ack')
        self.assertFalse(value['result']['ok']);self.assertEqual(tuple(self.stages()),('INTENT','OBSERVED'))
        self.assertEqual(value['native_diagnostic']['exit'],{'code':0,'signal':None},value)
        with self.assertRaises(BridgeError):self.activate()
        self.assertFalse(self.send('no automatic continuation')['ok']);self.assertEqual(self.used(),2)

    def test_missing_page_file_closes_native_and_keeps_only_original_intent(self):
        value=self.execute('missing_card')
        self.assertFalse(value['result']['ok']);self.assertEqual(tuple(self.stages()),('INTENT',))
        self.assertEqual(value['native_diagnostic']['exit'],{'code':2,'signal':None},value)
        self.assertEqual(value['requests'],['hello'])
        with self.assertRaises(BridgeError):self.activate()
