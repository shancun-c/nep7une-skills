import os
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from tools import qmd_index_experiment as q


class SidecarScopeTests(unittest.TestCase):
    def test_all_sidecar_entries_refused_without_following(self):
        with tempfile.TemporaryDirectory() as tmp:
            index = Path(tmp) / 'index.sqlite'
            index.write_bytes(b'synthetic')
            for suffix in ('-wal', '-shm', '-journal'):
                with self.subTest(suffix=suffix):
                    sidecar = Path(str(index) + suffix)
                    q.reject_sidecars(index)
                    sidecar.mkdir()
                    try:
                        with self.assertRaisesRegex(ValueError, 'SQLite sidecar present'):
                            q.reject_sidecars(index)
                    finally:
                        sidecar.rmdir()

    def test_uninspectable_sidecar_not_treated_as_absent(self):
        with patch.object(Path, 'lstat', side_effect=PermissionError('synthetic')):
            with self.assertRaises(PermissionError):
                q.reject_sidecars(Path('index.sqlite'))

    @unittest.skipUnless(os.name == 'nt', 'Windows junction semantics')
    def test_dangling_sidecar_junction_blocks_snapshot(self):
        import _winapi
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            index = root / 'index.sqlite'
            with sqlite3.connect(index) as db:
                db.execute('CREATE TABLE fixture (id INT)')
            db.close()
            manifest = {'index': q.index_identity(index)}
            for suffix in ('-wal', '-shm', '-journal'):
                with self.subTest(suffix=suffix):
                    target = root / 'target'
                    target.mkdir()
                    sidecar = Path(str(index) + suffix)
                    _winapi.CreateJunction(str(target), str(sidecar))
                    target.rmdir()
                    try:
                        self.assertFalse(sidecar.exists())
                        self.assertFalse(sidecar.is_symlink())
                        with patch.object(q, 'index_identity', wraps=q.index_identity) as inspect:
                            with self.assertRaisesRegex(ValueError, 'SQLite sidecar present'):
                                with q.checked_index_snapshot(manifest):
                                    self.fail('sidecar escaped snapshot admission')
                            inspect.assert_not_called()
                    finally:
                        os.rmdir(sidecar)
            with q.checked_index_snapshot(manifest) as db:
                self.assertEqual(db.execute('SELECT count(*) FROM fixture').fetchone(), (0,))
