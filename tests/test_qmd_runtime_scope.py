import os
from pathlib import Path
import stat
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import qmd_generation as g


class RuntimeScopeTests(unittest.TestCase):
    def test_ordinary_runtime_files_are_bound(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            (root / 'nested').mkdir()
            (root / 'qmd').write_bytes(b'executable')
            asset = root / 'nested' / 'asset'
            asset.write_bytes(b'first')
            before = g.runtime_digest(root)
            self.assertEqual(before['entries'], 2)
            asset.write_bytes(b'second')
            self.assertNotEqual(before, g.runtime_digest(root))

    def test_reparse_directory_rejected_before_listing(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            child = root / 'nested'
            child.mkdir()
            (child / 'asset').write_bytes(b'synthetic')
            lstat, iterdir = Path.lstat, Path.iterdir

            def fake_stat(p):
                if p == child:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                return lstat(p)

            def guarded_iter(p):
                self.assertNotEqual(p, child, 'must not list reparse directory')
                return iterdir(p)

            with patch.object(Path, 'lstat', fake_stat), patch.object(Path, 'iterdir', guarded_iter):
                with self.assertRaisesRegex(ValueError, 'runtime reparse'):
                    g.runtime_digest(root)

    @unittest.skipUnless(os.name == 'nt', 'Windows junction semantics')
    def test_native_external_junction_rejected_before_hash(self):
        import _winapi
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root, external = base / 'runtime', base / 'external'
            root.mkdir()
            external.mkdir()
            (root / 'qmd').write_bytes(b'executable')
            (external / 'asset').write_bytes(b'outside synthetic runtime')
            alias = root / 'nested'
            _winapi.CreateJunction(str(external), str(alias))
            try:
                self.assertFalse(alias.is_symlink())
                with patch.object(g, 'identity', wraps=g.identity) as hashed:
                    with self.assertRaisesRegex(ValueError, 'runtime reparse'):
                        g.runtime_digest(root)
                    self.assertNotIn(alias / 'asset', [call.args[0] for call in hashed.call_args_list])
            finally:
                os.rmdir(alias)


if __name__ == '__main__':
    unittest.main()
