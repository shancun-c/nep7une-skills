import importlib.util
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('safe_install', REPO / 'installers/safe-install.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)


class InstallPathAliases(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        repo = self.base / 'repo'
        self.source = repo / 'skills' / 'demo-skill'
        self.source.mkdir(parents=True)
        (repo / 'registry.yaml').write_text('skills:\n  - slug: demo-skill\n')
        (self.source / 'SKILL.md').write_text('v1')
        self.root = self.base / 'skills'
        self.target = self.root / 'collection' / 'demo-skill'
        self.opts = dict(repo=repo, source=self.source, target=self.target,
                         root=self.root, skill='demo-skill', collection='collection')
        m.install(**self.opts)
        if not (self.target / 'skill.md').exists():
            self.skipTest('case-sensitive temporary filesystem')

    def check_refusal(self):
        before = m.snapshot(self.base)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                with patch.object(m.tempfile, 'mkdtemp', side_effect=AssertionError('unexpected staging')), \
                        self.assertRaisesRegex(ValueError, 'path alias'):
                    m.install(**self.opts, dry_run=dry_run)
                self.assertEqual(m.snapshot(self.base), before)

    def test_directory_alias_refuses_before_previewing_copy(self):
        (self.target / 'Extra').mkdir()
        (self.target / 'Extra' / 'mine.txt').write_text('mine')
        (self.source / 'extra').mkdir()
        (self.source / 'extra' / 'file.md').write_text('new')
        self.check_refusal()

    def test_file_alias_is_clean_refusal_not_missing_snapshot_key(self):
        (self.target / 'Local.md').write_text('mine')
        (self.source / 'local.md').write_text('new')
        self.check_refusal()


if __name__ == '__main__':
    unittest.main()
