"""Parameter persistence and Native Messaging checks, using synthetic identities."""
from contextlib import closing
import json
import queue
import subprocess
import sys
import threading
import time

from test_owner_text import TextFixture, ROOT
from bridge.domain import BridgeError, Scope
from bridge.native_protocol import read_message, write_message
from bridge.poe_parameters import DEFAULTS, CAPABILITY, values_valid
from bridge.poe_text import OwnerTextService
from bridge.store import Store


class ParameterTests(TextFixture):
    def setUp(self):
        super().setUp()
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.health['parameter_support'] = True
        self.store.set_health(self.health)

    def call(self, action, **extra):
        if action == 'hello':
            extra.setdefault('capabilities', [CAPABILITY])
        return super().call(action, **extra)

    def readback(self):
        return {'parameters': self.job['parameters'], 'parameter_version': self.job['parameter_version']}

    def checked(self):
        return self.call('parameters_checked', **self.base(), **self.readback())

    def intent(self):
        return self.call('submit_intent', **self.base(), target_url=self.job['target_url'], question=self.job['question'], **self.readback())

    def finish(self, answer='普通回答'):
        self.prepare(); self.checked(); self.intent(); self.submit()
        return self.call('complete', **self.completion(answer))

    def settings(self):
        return json.loads(self.send('/settings')['text'])['web_parameters']

    def rejected(self, action, code, **extra):
        with self.assertRaisesRegex(BridgeError, code):
            self.call(action, **extra)
        self.seq -= 1

    def test_commands_save_desired_values_without_spending_or_altering_mock_settings(self):
        original_policy = self.path.read_bytes()
        with closing(self.store.connect()) as c:
            principal = dict(c.execute('SELECT * FROM principals').fetchone())
        self.assertEqual(self.settings()['saved'], DEFAULTS)
        self.assertIsNone(self.settings()['last_readback_before_send'])
        for text in ('/params', '/set web_search false', '/set verbosity "low"', '/set reasoning_effort "low"'):
            self.assertTrue(self.send(text)['ok'])
        settings = self.settings()
        self.assertEqual(settings['version'], 4)
        self.assertEqual(settings['saved'], {'web_search': False, 'verbosity': 'low', 'reasoning_effort': 'low'})
        self.assertFalse(settings['saved_matches_last_readback'])
        self.assertEqual(self.used(), 0)
        self.assertEqual(self.path.read_bytes(), original_policy)
        with closing(self.store.connect()) as c:
            self.assertEqual(dict(c.execute('SELECT * FROM principals').fetchone()), principal)
            self.assertEqual(c.execute('SELECT COUNT(*) FROM tasks').fetchone()[0], 0)

    def test_invalid_names_types_values_and_json_never_persist_or_spend(self):
        for text in ('/set', '/set web_search', '/set temperature 1', '/set response_style "short"',
                     '/set web_search 0', '/set web_search "false"', '/set verbosity false',
                     '/set verbosity "short"', '/set reasoning_effort "extreme"',
                     '/set web_search NaN', '/set web_search {}', '/set web_search null',
                     '/set verbosity low', '/set web_search false trailing'):
            self.assertFalse(self.send(text)['ok'], text)
        self.assertEqual(self.settings()['version'], 1)
        self.assertEqual(self.settings()['saved'], DEFAULTS)
        self.assertEqual(self.used(), 0)
        self.assertFalse(values_valid({**DEFAULTS, 'web_search': 1}))

    def test_dedup_same_value_new_topic_and_restart_preserve_version_and_authorization(self):
        receipt = self.send('/set web_search false', mid='same-change')
        self.assertTrue(self.send('/set web_search false', mid='same-change')['duplicate'])
        self.assertTrue(receipt['ok'])
        self.send('/set web_search false'); self.send('/new')
        self.service = OwnerTextService(self.store, self.catalog, self.allowed, self.policy, parameters_enabled=True)
        self.assertEqual(self.settings()['version'], 2)
        self.assertEqual(self.used(), 0)
        with self.assertRaises(BridgeError):
            self.send('/set web_search true', scope=Scope('app', 'tenant', 'alice', 'other-chat'))
        self.assertFalse(self.settings()['saved']['web_search'])

    def test_queued_questions_freeze_versions_and_later_changes_do_not_retarget(self):
        self.send('第一题')
        self.send('/set verbosity "high"')
        self.send('追问')
        self.claim()
        self.assertEqual(self.job['parameters'], DEFAULTS)
        self.assertEqual(self.job['parameter_version'], 1)
        self.finish('第一答')
        report = self.settings()
        self.assertEqual(report['last_readback_before_send']['values'], DEFAULTS)
        self.assertEqual(report['last_readback_before_send']['task_state'], 'SUCCEEDED')
        self.assertFalse(report['saved_matches_last_readback'])
        self.claim()
        self.assertEqual(self.job['parameter_version'], 2)
        self.assertEqual(self.job['parameters']['verbosity'], 'high')
        self.assertEqual(len(self.job['history']), 1)
        self.finish('第二答')
        self.assertTrue(self.settings()['saved_matches_last_readback'])
        self.assertEqual(self.used(), 2)

    def test_old_extension_is_rejected_before_any_task_claim(self):
        result = self.send('排队')
        with self.assertRaisesRegex(BridgeError, 'EXTENSION_UPDATE_REQUIRED'):
            self.host.respond(self.request('hello'))
        self.assertEqual(self.store.task(result['task_id'])['state'], 'QUEUED')

    def test_new_client_sees_old_gateway_without_silent_feature_promise(self):
        self.health.pop('parameter_support'); self.store.set_health(self.health)
        reply = self.call('hello')
        self.assertIs(reply['parameter_support'], False)

    def test_unknown_capability_does_not_connect(self):
        self.rejected('hello', 'CAPABILITY_INVALID', capabilities=[CAPABILITY, 'unknown'])
        self.assertIsNone(self.host.session)

    def test_prepare_and_matching_readback_are_mandatory_before_intent(self):
        self.claim('问题')
        self.rejected('parameters_checked', 'POE_', **self.base(), **self.readback())
        self.prepare()
        self.rejected('submit_intent', 'NOT_VERIFIED', **self.base(), target_url=self.job['target_url'], question=self.job['question'], **self.readback())
        self.checked()
        self.assertIsNone(self.settings()['last_readback_before_send'])
        self.intent()
        self.assertIsNotNone(self.settings()['last_readback_before_send'])

    def test_readback_mismatch_version_type_document_and_extra_fields_cannot_grant_intent(self):
        self.claim('问题'); self.prepare()
        for patch in ({'parameters': {**DEFAULTS, 'web_search': False}}, {'parameters': {**DEFAULTS, 'web_search': 1}},
                      {'parameter_version': True}, {'parameter_version': 2}, {'document_id': 'other-document'},
                      {'parameters': {**DEFAULTS, 'temperature': 1}}):
            self.rejected('parameters_checked', 'POE_', **{**self.base(), **self.readback(), **patch})
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM poe_text_parameter_checks').fetchone()[0], 0)
            self.assertEqual(c.execute('SELECT phase FROM poe_execution').fetchone()[0], 'PREPARED')

    def test_readback_replay_is_idempotent_but_new_sequence_cannot_overwrite_evidence(self):
        self.claim('问题'); self.prepare()
        obj = self.request('parameters_checked', **self.base(), **self.readback())
        response = self.host.respond(obj)
        self.assertEqual(self.host.respond(obj), response)
        self.rejected('parameters_checked', 'ALREADY_VERIFIED', **self.base(), **self.readback())
        with closing(self.store.connect()) as c:
            self.assertEqual(c.execute('SELECT COUNT(*) FROM poe_text_parameter_checks').fetchone()[0], 1)

    def test_stale_or_mutated_readback_and_snapshot_stop_before_send(self):
        self.claim('问题'); self.prepare(); self.checked()
        with self.store.transaction() as c:
            c.execute('UPDATE poe_text_parameter_checks SET checked_at=?', (time.time()-151,))
        self.rejected('submit_intent', 'NOT_VERIFIED', **self.base(), target_url=self.job['target_url'], question=self.job['question'], **self.readback())
        with self.store.transaction() as c:
            snap = json.loads(c.execute('SELECT snapshot FROM tasks').fetchone()[0])
            snap['settings']['web_search'] = False
            c.execute('UPDATE tasks SET snapshot=?', (json.dumps(snap),))
        self.rejected('submit_intent', 'TASK_CHANGED', **self.base(), target_url=self.job['target_url'], question=self.job['question'], **self.readback())

    def test_schema_four_migration_preserves_existing_rows_and_policy(self):
        self.send('旧数据')
        original = self.path.read_bytes()
        with self.store.transaction() as c:
            before = {table: [dict(r) for r in c.execute('SELECT * FROM '+table)]
                      for table in ('principals', 'tasks', 'outbox', 'poe_text_grants', 'poe_text_jobs')}
            c.execute('DROP TABLE poe_text_parameter_checks')
            c.execute('DROP TABLE poe_text_settings')
            c.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
        Store(self.store.path)
        with closing(self.store.connect()) as c:
            for table, rows in before.items():
                self.assertEqual([dict(r) for r in c.execute('SELECT * FROM '+table)], rows)
            self.assertEqual(c.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], '6')
        self.assertEqual(self.path.read_bytes(), original)

    def test_native_pipe_persists_readback_and_completes_same_original_chat(self):
        command = [sys.executable, '-c', 'import sys; from pathlib import Path; from bridge.native_host import main; raise SystemExit(main(Path(sys.argv[1])))', str(self.root)]
        process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0))
        responses = queue.Queue()
        def read():
            while True:
                value = read_message(process.stdout)
                if value is None:
                    return
                responses.put(value)
        thread = threading.Thread(target=read, daemon=True); thread.start()
        def exchange(action, **extra):
            if action == 'hello':
                extra['capabilities'] = [CAPABILITY]
            write_message(process.stdin, self.request(action, **extra))
            reply = responses.get(timeout=10)
            self.assertTrue(reply.get('ok'), reply)
            if action == 'hello':
                self.session = reply['session']; self.run_id = reply['run_id']
            return reply
        self.call = exchange
        try:
            self.send('/set web_search false'); self.claim('十一加七')
            self.finish('18')
            self.assertTrue(self.settings()['saved_matches_last_readback'])
            self.assertEqual(self.used(), 1)
            process.stdin.close()
            self.assertEqual(process.wait(timeout=10), 0)
            self.assertEqual(process.stderr.read(), b'')
        finally:
            if process.poll() is None:
                process.kill(); process.wait(timeout=10)
            if not process.stdin.closed:
                process.stdin.close()
            thread.join(timeout=2); process.stdout.close(); process.stderr.close()
