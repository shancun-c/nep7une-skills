"""Native Python helper smoke tests; not shell/runtime integration certification."""
import json
import importlib.util
import os
from pathlib import Path
import subprocess
from process_helper import run as run_test_process
import sys
import tempfile
import unittest

REPO = Path(__file__).resolve().parents[1]


class NativePythonInstallation(unittest.TestCase):
    def test_real_packages_install_and_reinstall_without_bash(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'skills space'
            for skill in ('obsidian-wiki-skill', 'knowledge-canvas-sync', 'server-ops-skill'):
                with self.subTest(skill=skill):
                    target = root / 'nep7une-skills' / skill
                    command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                               '--repo', str(REPO), '--source', str(REPO / 'skills' / skill),
                               '--target', str(target), '--root', str(root),
                               '--skill', skill, '--collection', 'nep7une-skills']
                    result = run_test_process(command + ['--dry-run'], capture_output=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertFalse(target.exists())
                    for _ in range(2):
                        result = run_test_process(command, capture_output=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                    for source in (REPO / 'skills' / skill).rglob('*'):
                        if source.is_file() and '__pycache__' not in source.parts:
                            self.assertEqual(source.read_bytes(), (target / source.relative_to(
                                REPO / 'skills' / skill)).read_bytes())
                    marker = json.loads((target / '.nep7une-install.json').read_text(encoding='utf-8'))
                    self.assertEqual(marker['skill'], skill)

    def test_custom_target_cannot_overlap_skills_or_backup_namespace(self):
        # A custom target remains supported, but cannot contain the discovery
        # root or collide with the private backup tree. Use only disposable
        # paths and exercise the same helper the shell entrypoints call.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            skill = 'server-ops-skill'
            normal_root = base / 'skills'
            backup_root = base / '.nep7une-skill-backups'
            cases = (
                (base / skill, base / skill / 'skills'),
                (backup_root / skill, normal_root),
                (normal_root / skill, normal_root / skill / 'discovery' / 'skills'),
                (backup_root / skill, backup_root),
                (base / '.NEP7UNE-SKILL-BACKUPS' / skill, normal_root),
                (base / skill, base / skill.upper() / 'skills'),
            )
            def invoke(target, root, dry_run=False):
                command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                           '--repo', str(REPO), '--source', str(REPO / 'skills' / skill),
                           '--target', str(target), '--root', str(root),
                           '--skill', skill, '--collection', 'nep7une-skills']
                return run_test_process(command + (['--dry-run'] if dry_run else []),
                                        capture_output=True)
            for candidate, discovery in cases:
                for dry_run in (True, False):
                    with self.subTest(target=candidate, root=discovery, dry_run=dry_run), \
                            tempfile.TemporaryDirectory(dir=base) as scratch:
                        scope = Path(scratch)
                        target = scope / candidate.relative_to(base)
                        root = scope / discovery.relative_to(base)
                        result = invoke(target, root, dry_run)
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn(b'Installation refused:', result.stderr)
                        self.assertIn(b'namespace', result.stderr)
                        self.assertEqual(list(scope.iterdir()), [])

            # Explicit, separate custom targets remain valid.
            target = base / 'custom' / skill
            result = invoke(target, normal_root, True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(target.exists())
            for _ in range(2):
                result = invoke(target, normal_root)
                self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((target / 'SKILL.md').is_file())

    def test_portable_package_path_rules_on_native_host(self):
        spec = importlib.util.spec_from_file_location(
            'safe_install', REPO / 'installers/safe-install.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for rel in ('con.txt', 'nested/AUX.md', 'COM².log', 'LPT9/',
                    'CONOUT$', 'NUL .txt', 'ends.', 'ends /file.md',
                    'bad:name', 'bad?name', 'bad\\name', 'bad\x01name'):
            with self.subTest(rel=rel), self.assertRaisesRegex(ValueError, 'Nonportable package path'):
                mod.validate_package_paths({rel: None})
        mod.validate_package_paths({rel: None for rel in
            ('console.txt', '.env.example', 'COM10.txt', '中文.md', 'nested/space here.md')})

    def test_portable_package_namespace_collision_rules(self):
        spec = importlib.util.spec_from_file_location(
            'safe_install', REPO / 'installers/safe-install.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # Model real snapshot entries independently of the host filesystem.
        for paths in (('A.md', 'a.md'), ('A/', 'a/'), ('A/', 'a'),
                      ('nested/', 'nested/été.md', 'nested/e\u0301te\u0301.md'),
                      ('A/', 'A/a.md', 'a/', 'a/b.md')):
            with self.subTest(paths=paths), self.assertRaisesRegex(ValueError, 'path alias'):
                mod.validate_package_paths(dict.fromkeys(paths))
        mod.validate_package_paths(dict.fromkeys(('A/', 'A/a.md', 'B/', 'B/a.md', '中文.md')))

    def test_portable_update_aliases_without_native_fs_assumptions(self):
        spec = importlib.util.spec_from_file_location(
            'safe_install', REPO / 'installers/safe-install.py')
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        for existing, new in (('Local.md', 'local.md'),
                              ('Examples/', 'examples/new.md'),
                              ('Mixed', 'mixed/new.md'),
                              ('Café.md', 'Cafe\u0301.md'),
                              ('Example/', 'example')):
            with self.subTest(existing=existing, new=new), self.assertRaisesRegex(ValueError, 'path alias'):
                mod.validate_update_aliases({existing: None}, {new: None})
        # Exact match, unused source empty directory, and unrelated pre-existing
        # aliases do not justify discarding or refusing local user files.
        mod.validate_update_aliases(dict.fromkeys(('same.md', 'unused/', 'Old.md', 'old.md')),
                                    dict.fromkeys(('same.md', 'Unused/', 'new.md')))

    def test_update_refuses_portable_alias_with_preserved_local_path(self):
        # Source and target each contain only valid filenames; the collision
        # appears when a non-pruning update combines both trees.
        for local, incoming in (('Local.md', 'local.md'),
                                ('Examples/own.md', 'examples/new.md'),
                                ('Mixed', 'mixed/new.md'),
                                ('Café.md', 'Cafe\u0301.md')):
            with self.subTest(local=local, incoming=incoming), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                repo = base / 'repo'
                source = repo / 'skills' / 'demo-skill'
                source.mkdir(parents=True)
                (repo / 'registry.yaml').write_text('skills:\n  - slug: demo-skill\n', encoding='utf-8')
                (source / 'SKILL.md').write_bytes(b'v1')
                root = base / 'skills'
                target = root / 'demo-skill'
                command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                           '--repo', str(repo), '--source', str(source),
                           '--target', str(target), '--root', str(root),
                           '--skill', 'demo-skill', '--collection', 'collection']
                self.assertEqual(run_test_process(command, capture_output=True).returncode, 0)
                existing = target / local
                existing.parent.mkdir(parents=True, exist_ok=True)
                existing.write_bytes(b'local')
                new = source / incoming
                new.parent.mkdir(parents=True, exist_ok=True)
                new.write_bytes(b'incoming')
                (source / 'SKILL.md').write_bytes(b'v2')
                marker = (target / '.nep7une-install.json').read_bytes()
                for flags in (['--dry-run'], []):
                    with self.subTest(flags=flags):
                        result = run_test_process(command + flags, capture_output=True)
                        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                        self.assertIn(b'path alias', result.stderr)
                        self.assertNotIn(b'COPY:', result.stdout)
                        self.assertEqual(existing.read_bytes(), b'local')
                        self.assertEqual((target / 'SKILL.md').read_bytes(), b'v1')
                        self.assertEqual((target / '.nep7une-install.json').read_bytes(), marker)
                        self.assertFalse((base / '.nep7une-skill-backups').exists())
                        self.assertEqual(list(root.iterdir()), [target])

    def test_install_status_survives_legacy_output_encoding(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = 'skills-\u6280\u80fd-\U0001f680'
            root = Path(tmp) / folder
            skill = 'knowledge-canvas-sync'
            target = root / 'nep7une-skills' / skill
            command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                       '--repo', str(REPO), '--source', str(REPO / 'skills' / skill),
                       '--target', str(target), '--root', str(root),
                       '--skill', skill, '--collection', 'nep7une-skills']
            env = dict(os.environ, PYTHONIOENCODING='cp1252:strict')
            def run(extra=(), child_env=env):
                # This direct offline helper does not spawn any descendants.
                return subprocess.run(command + list(extra), env=child_env,
                                      capture_output=True, timeout=30, check=False)
            installed = run()
            self.assertEqual(installed.returncode, 0, installed.stderr)
            self.assertIn(b'Installed: ', installed.stdout)
            self.assertIn(b'skills-\\u6280\\u80fd-\\U0001f680', installed.stdout)
            marker = target / '.nep7une-install.json'
            original = marker.read_bytes()
            repeated = run()
            self.assertEqual(repeated.returncode, 0, repeated.stderr)
            self.assertIn(b'Already up to date: ', repeated.stdout)
            self.assertEqual(marker.read_bytes(), original)
            self.assertFalse(target.with_name('.' + target.name + '.install-lock').exists())

            utf8 = run(child_env=dict(env, PYTHONIOENCODING='utf-8:strict'))
            self.assertEqual(utf8.returncode, 0, utf8.stderr)
            self.assertIn(folder.encode('utf-8'), utf8.stdout)
            lock = target.with_name('.' + target.name + '.install-lock')
            lock.mkdir()
            refused = run(('--dry-run',))
            self.assertEqual(refused.returncode, 1)
            self.assertIn(b'Installation refused: Installation lock already exists:', refused.stderr)
            self.assertIn(b'skills-\\u6280\\u80fd-\\U0001f680', refused.stderr)
            self.assertTrue(lock.is_dir())
            self.assertEqual(marker.read_bytes(), original)

    def test_installed_canvas_cli_on_synthetic_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / 'skills'
            skill = 'knowledge-canvas-sync'
            target = root / 'nep7une-skills' / skill
            result = run_test_process([sys.executable, str(REPO / 'installers/safe-install.py'),
                '--repo', str(REPO), '--source', str(REPO / 'skills' / skill),
                '--target', str(target), '--root', str(root), '--skill', skill,
                '--collection', 'nep7une-skills'], capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            canvas = Path(tmp) / 'sample.canvas'
            canvas.write_text(json.dumps({'nodes': [{'id': 'g', 'type': 'group',
                'x': 0, 'y': 0, 'width': 100, 'height': 100, 'color': '5'}], 'edges': []}), encoding='utf-8')
            original = canvas.read_bytes()
            for script, flags in [('fix-canvas-colors.py', ['--dry-run']),
                                  ('fix-canvas-colors.py', []), ('verify-canvas-colors.py', [])]:
                result = run_test_process([sys.executable, str(target / 'scripts' / script),
                                         *flags, str(canvas)], capture_output=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                if flags:
                    self.assertEqual(canvas.read_bytes(), original)
            backups = list(canvas.parent.glob('sample.canvas.backup-*'))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
