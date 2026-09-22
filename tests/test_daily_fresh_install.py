from contextlib import closing, redirect_stdout
import io
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from bridge import daily_entry


class DailyFreshInstallTests(unittest.TestCase):
    def test_fresh_config_initialize_migrate_offline_and_existing_data_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            with patch.object(daily_entry, '__file__', str(root/'bridge/daily_entry.py')):
                def run(args):
                    with redirect_stdout(io.StringIO()) as output:
                        code = daily_entry.main(args)
                    self.assertEqual(code, 0, output.getvalue())
                run(['configure', '--app-id', 'app_release_test', '--tenant-key', 'tenant_release_test',
                     '--extension-id', 'a'*32])
                self.assertFalse((root/'.local/state.sqlite3').exists())
                run(['initialize'])
                run(['migrate'])
                database = root/'.local/state.sqlite3'
                with closing(sqlite3.connect(database)) as c:
                    self.assertEqual(dict(c.execute('select * from meta'))['daily_schema'], '2')
                    self.assertEqual(c.execute('select count(*) from tasks').fetchone()[0], 0)
                    c.execute("insert into meta values('release_test_preserve','present')")
                    c.commit()
                before = database.read_bytes()
                with redirect_stdout(io.StringIO()) as output:
                    code = daily_entry.main(['initialize'])
                self.assertEqual(code, 2)
                self.assertIn('DAILY_DATABASE_ALREADY_EXISTS', output.getvalue())
                self.assertEqual(database.read_bytes(), before)
                run(['migrate'])
                self.assertTrue(list((root/'.local/backups').glob('before-daily-*.sqlite3')))
                self.assertFalse((root/'.local/credentials').exists())


if __name__ == '__main__':
    unittest.main()
