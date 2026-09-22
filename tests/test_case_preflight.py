import copy
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from bridge.attachment_acceptance import (FORMAT, PDF_FORMAT, PNG_FORMAT, SPEC_FIELDS,
    load_case, validate_case_spec)
from bridge.attachment_transfer import canonical, sha256
from bridge.case_preflight import inspect_case_spec
from bridge.domain import BridgeError
from bridge.poe_test import BOT, ENTRY

ROOT = Path(__file__).resolve().parents[1]


def spec():
    return {'format': FORMAT, 'bot_id': BOT, 'entry_url': ENTRY, 'max_questions': 1,
        'purpose': 'Synthetic local specification check', 'question': 'Only return the synthetic code.',
        'files': [{'name': 'sample.txt', 'size': 109, 'sha256': 'a' * 64, 'mime': 'text/plain'}],
        'synthetic': True, 'stop_on_unknown': True}


class CaseSpecTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'spec.json'

    def inspect(self, value):
        self.path.write_bytes(canonical(value))
        return inspect_case_spec(self.root, self.path)

    def test_static_spec_needs_no_policy_database_credentials_or_file_bytes(self):
        value = spec(); before = copy.deepcopy(value)
        with patch.object(sqlite3, 'connect', side_effect=AssertionError('No database')):
            result = self.inspect(value)
        self.assertEqual(value, before)
        self.assertEqual(set(self.root.iterdir()), {self.path})
        self.assertTrue(result['ok']); self.assertTrue(result['read_only'])
        self.assertEqual(result['spec_sha256'], sha256(canonical(value)))
        for key in ('authorization_created', 'gateway_started', 'file_bytes_verified', 'poe_send_enabled'):
            self.assertFalse(result[key])
        self.assertNotIn(value['purpose'], json.dumps(result))
        self.assertNotIn(value['question'], json.dumps(result))
        self.assertNotIn('sample.txt', json.dumps(result))

    def test_observed_276_character_purpose_fails_before_touching_existing_authorization(self):
        policy = self.root / 'poe-text-policy.json'; policy.write_text('sentinel existing authorization', encoding='utf-8')
        value = spec(); value['purpose'] = 'x' * 276
        result = self.inspect(value)
        self.assertEqual(result['code'], 'ATTACHMENT_CASE_PURPOSE_INVALID')
        self.assertFalse(result['authorization_created'])
        self.assertEqual(policy.read_text(encoding='utf-8'), 'sentinel existing authorization')
        self.assertEqual(set(self.root.iterdir()), {self.path, policy})
        value['purpose'] = '鲸' * 256
        self.assertTrue(self.inspect(value)['ok'])
        value['purpose'] += '鲸'
        self.assertEqual(self.inspect(value)['code'], 'ATTACHMENT_CASE_PURPOSE_INVALID')

    def test_invalid_question_text_and_excessive_question_budget_are_refused(self):
        for question in ('', ' \t', 'a' * 2001, 'a\x00b'):
            with self.subTest(question_length=len(question)):
                value = spec(); value['question'] = question
                self.assertEqual(self.inspect(value)['code'], 'ATTACHMENT_CASE_QUESTION_INVALID')
        value = spec(); value['max_questions'] = 2
        self.assertEqual(self.inspect(value)['code'], 'ATTACHMENT_CASE_SPEC_INVALID')
        value = spec(); value['max_questions'] = True
        self.assertFalse(self.inspect(value)['ok'])

    def test_format_count_size_hash_and_scope_constraints_apply_before_grants(self):
        mutations = [lambda v: v.update(bot_id='another-bot'), lambda v: v.update(entry_url='https://example.com'),
            lambda v: v.update(synthetic=False), lambda v: v.update(stop_on_unknown=False),
            lambda v: v['files'][0].update(size=True), lambda v: v['files'][0].update(size=65537),
            lambda v: v['files'][0].update(sha256='bad'), lambda v: v['files'][0].update(name='../sample.txt'),
            lambda v: v['files'][0].update(mime='application/pdf'), lambda v: v['files'].append(copy.deepcopy(v['files'][0])),
            lambda v: v.update(grant_id='b' * 32)]
        for mutate in mutations:
            with self.subTest(mutation=mutations.index(mutate)):
                value = spec(); mutate(value)
                self.assertFalse(self.inspect(value)['ok'])
        value = spec()
        value['files'] = [dict(value['files'][0], name=f'file-{i}.txt', size=65536) for i in range(3)]
        self.assertFalse(self.inspect(value)['ok'])

    def test_pdf_and_png_remain_single_file_profiles_without_parsing_or_upload_claims(self):
        for fmt, mime, name, profile in [(PDF_FORMAT, 'application/pdf', 'sample.pdf', 'pdf_single_v1'),
                                       (PNG_FORMAT, 'image/png', 'sample.png', 'png_single_v1')]:
            value = spec(); value.update(format=fmt)
            value['files'][0].update(name=name, mime=mime)
            with patch('subprocess.run', side_effect=AssertionError('No parser or process')):
                result = self.inspect(value)
            self.assertTrue(result['ok']); self.assertEqual(result['file_profile'], profile)
            self.assertFalse(result['file_bytes_verified'])
            value['files'].append(dict(value['files'][0], name='second' + Path(name).suffix))
            self.assertFalse(self.inspect(value)['ok'])

    def test_duplicate_nested_fields_oversize_missing_and_outside_files_do_not_echo_input(self):
        self.path.write_text('{"purpose":"first","purpose":"private second"}', encoding='utf-8')
        result = inspect_case_spec(self.root, self.path)
        self.assertEqual(result['code'], 'ATTACHMENT_CASE_SPEC_DUPLICATE_FIELD')
        self.assertNotIn('private second', json.dumps(result))
        value = canonical(spec()).decode().replace('"size":109', '"size":109,"size":110')
        self.path.write_text(value, encoding='utf-8')
        self.assertEqual(inspect_case_spec(self.root, self.path)['code'], 'ATTACHMENT_CASE_SPEC_DUPLICATE_FIELD')
        self.path.write_bytes(b'x' * 8193)
        self.assertEqual(inspect_case_spec(self.root, self.path)['code'], 'ATTACHMENT_CASE_SPEC_TOO_LARGE')
        self.assertFalse(inspect_case_spec(self.root, self.root / 'missing.json')['ok'])
        self.assertEqual(inspect_case_spec(self.root, self.root.parent / 'outside.json')['code'], 'ATTACHMENT_CASE_SPEC_OUTSIDE_PROJECT')

    def test_runtime_loader_uses_the_same_static_rules_and_preserves_original_case_error_codes(self):
        value = spec(); now = time.time()
        case = {**value, 'case_id': 'a' * 32, 'grant_id': 'b' * 32, 'scope': 'c' * 64,
            'policy_sha256': 'd' * 64, 'created_at': now, 'expires_at': now + 600}
        (self.root / '.local').mkdir()
        path = self.root / '.local/attachment-acceptance.json'
        path.write_bytes(canonical(case))
        loaded, _ = load_case(self.root)
        self.assertTrue(validate_case_spec({k: loaded[k] for k in SPEC_FIELDS})['ok'])
        case['purpose'] = 'x' * 276; path.write_bytes(canonical(case))
        with self.assertRaisesRegex(BridgeError, 'ATTACHMENT_ACCEPTANCE_CASE_INVALID'):
            load_case(self.root)
        self.assertEqual(json.loads(path.read_text(encoding='utf-8')), case)


class CaseSpecCommandTests(unittest.TestCase):
    def test_project_cli_and_windows_wrapper_report_fixed_results_without_business_state(self):
        (ROOT / '.local').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(prefix='case-spec-test-', dir=ROOT / '.local') as folder:
            path = Path(folder) / 'spec with spaces.json'
            value = spec(); path.write_bytes(canonical(value))
            commands = [[sys.executable, '-X', 'utf8', '-m', 'bridge.case_preflight', '--spec', str(path)]]
            if os.name == 'nt' and (ROOT / '.venv/Scripts/python.exe').exists():
                commands.append(['powershell.exe', '-NoProfile', '-File', str(ROOT / 'scripts/preflight-case.ps1'), '-SpecPath', str(path)])
            for command in commands:
                good = subprocess.run(command, cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=20,
                    creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
                self.assertEqual(good.returncode, 0, good.stderr)
                self.assertEqual(json.loads(good.stdout)['code'], 'ATTACHMENT_CASE_SPEC_VALID')
            value['purpose'] = 'x' * 276; path.write_bytes(canonical(value))
            bad = subprocess.run(commands[0], cwd=ROOT, capture_output=True, text=True, encoding='utf-8', timeout=20,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0)
            self.assertEqual(bad.returncode, 2); self.assertEqual(bad.stderr, '')
            self.assertEqual(json.loads(bad.stdout)['code'], 'ATTACHMENT_CASE_PURPOSE_INVALID')
            self.assertEqual(set(Path(folder).iterdir()), {path})
