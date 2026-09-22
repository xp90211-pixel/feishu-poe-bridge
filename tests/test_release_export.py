import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile


spec = importlib.util.spec_from_file_location('release_export', Path(__file__).resolve().parents[1] / 'scripts/export-release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


class ReleaseExportTests(unittest.TestCase):
    def test_repository_export_uses_tracked_source_not_local_files_or_history(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / '.git').mkdir()
            listing = ['bridge/app.py', '.local/secret.json', 'docs/old-report.md',
                       '.agents/skills/private.md', 'outputs/screenshot.png',
                       'extension/manifest.json', '.env', 'tests/__pycache__/cache.py',
                       'release/README.md', 'README.md']
            with patch.object(release.subprocess, 'check_output', return_value='\0'.join(listing).encode()):
                self.assertEqual(release.source_names(root), ['bridge/app.py', 'extension/manifest.json', 'release/README.md'])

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
