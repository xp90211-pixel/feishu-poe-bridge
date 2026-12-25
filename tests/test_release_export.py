import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


spec = importlib.util.spec_from_file_location('release_export', Path(__file__).resolve().parents[1] / 'scripts/export-release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseExportTests(unittest.TestCase):
    def test_both_production_packages_exclude_legacy_workflows_and_include_injected_assets(self):
        root=Path(__file__).resolve().parents[1]/'extension'
        ordinary=json.loads((root/'manifest.json').read_text(encoding='utf-8'))
        dedicated={**ordinary,'background':{'service_worker':'daily-headless-worker.mjs'},
                   'action':{'default_popup':'daily-headless-popup.html'}}
        for manifest in (ordinary,dedicated):
            names=release.extension_files(root,manifest)
            self.assertIn('daily-page-bundle.js',names)
            self.assertIn('daily-login-page.mjs',names)
            self.assertIn('daily-transfer.mjs',names)
            self.assertFalse(set(names)&{'browser-mock.mjs','poe-client.mjs','poe-text-client.mjs',
                'attachment-acceptance-client.mjs','extension-dev-control.mjs','poe-video-workflow.mjs'})
            with tempfile.TemporaryDirectory() as directory:
                target=Path(directory)/'extension'
                release.copy_extension(root,target,manifest)
                self.assertEqual({p.name for p in target.iterdir()},set(names)|{'manifest.json','LICENSE'})
                self.assertEqual((target/'LICENSE').read_bytes(),(root.parent/'LICENSE').read_bytes())
                self.assertEqual(release.extension_files(target,manifest),names)
        self.assertNotIn('background.js',release.extension_files(root,dedicated))

    def test_extension_export_rejects_missing_dependency_and_path_escape(self):
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory)
            for name in ('worker.mjs','popup.html','daily-page-bundle.js'):
                (root/name).write_text('',encoding='utf-8')
            manifest={'background':{'service_worker':'worker.mjs'},'action':{'default_popup':'popup.html'}}
            for source in ("import './missing.mjs';", "import '../private.mjs';", "import 'https://example.invalid/remote.mjs';"):
                (root/'worker.mjs').write_text(source,encoding='utf-8')
                with self.assertRaisesRegex(ValueError,'DEPENDENCY_INVALID'):
                    release.extension_files(root,manifest)

    def test_repository_export_uses_tracked_source_not_local_files_or_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.git').mkdir()
            listing = ['bridge/app.py', '.local/secret.json', 'docs/old-report.md',
                       '.agents/skills/private.md', 'outputs/screenshot.png',
                       'extension/manifest.json', '.env', 'tests/__pycache__/cache.py',
                       'release/README.md', 'README.md', 'LICENSE', 'nested/LICENSE']
            with patch.object(release.subprocess, 'check_output', return_value='\0'.join(listing).encode()):
                self.assertEqual(release.source_names(root), ['LICENSE', 'bridge/app.py', 'extension/manifest.json', 'release/README.md'])

    def test_release_requires_license_before_writing_any_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            output = root / 'output'
            with self.assertRaisesRegex(ValueError, 'RELEASE_LICENSE_MISSING'):
                release.export(root, output, 'a' * 40)
            self.assertFalse(output.exists())

    def test_material_credential_in_admitted_source_stops_export(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / 'bad.py').write_text('token = ' + repr('ghp_' + 'a' * 32), encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'CONTENT_REVIEW_REQUIRED'):
                release.audit(root, ['bad.py'])

    def test_path_escape_is_rejected_even_for_text_file(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'; root.mkdir()
            (root.parent / 'outside.py').write_text('value = 1', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'LINK_REJECTED'):
                release.audit(root, ['../outside.py'])
            self.assertFalse(release.allowed('../bridge/file.py'))

    def test_archive_is_reproducible_and_rejects_runtime_directory(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / 'source'; root.mkdir()
            (root / 'file.py').write_text('value = 1\n', encoding='utf-8')
            first, second = root.parent / 'one.zip', root.parent / 'two.zip'
            release.archive(root, first, 'source')
            release.archive(root, second, 'source')
            self.assertEqual(first.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(first) as archive:
                self.assertEqual(archive.namelist(), ['source/file.py'])
            (root / '.local').mkdir()
            (root / '.local' / 'config.json').write_text('{}', encoding='utf-8')
            with self.assertRaisesRegex(ValueError, 'ARCHIVE_PATH_REJECTED'):
                release.archive(root, root.parent / 'blocked.zip', 'source')


if __name__ == '__main__':
    unittest.main()
