"""End-to-end smoke tests for the public Bash installer entrypoints."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest

from process_helper import run as run_test_process


REPO = Path(__file__).resolve().parents[1]
BASH = shutil.which('bash')
SKILL = 'knowledge-canvas-sync'
COLLECTION = 'nep7une-skills'


@unittest.skipIf(os.name == 'nt', 'native Windows Bash path interoperability is not covered')
@unittest.skipUnless(BASH and shutil.which('python3'), 'installer requires Bash and python3')
class PublicInstallerSmoke(unittest.TestCase):
    def test_install_and_reinstall_through_public_wrappers(self):
        for runtime in ('codex', 'hermes', 'openclaw'):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                if runtime == 'openclaw':
                    workspace = root / 'isolated workspace'
                    target = workspace / 'skills' / COLLECTION / SKILL
                    args = ['--target', str(workspace)]
                else:
                    skills_root = root / 'isolated skills root'
                    target = skills_root / 'explicit package parent' / SKILL
                    args = ['--skills-dir', str(skills_root), '--target', str(target)]

                sibling = target.parent / 'unrelated package'
                sibling.mkdir(parents=True)
                sentinel = sibling / 'keep.txt'
                sentinel.write_bytes(b'leave this alone\n')
                home = root / 'isolated home'
                env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(home),
                       'CODEX_HOME': str(root / 'codex home'),
                       'HERMES_HOME': str(root / 'hermes home')}
                command = [BASH, str(REPO / 'installers' / f'install-{runtime}.sh'),
                           *args, '--skill', SKILL, '--skip-deps']
                self.assertFalse(target.exists())
                marker_path = target / '.nep7une-install.json'
                initial_marker = None
                for expected in ('Installed', 'Already up to date'):
                    with self.subTest(step=expected):
                        result = run_test_process(command, cwd=root, env=env, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                        self.assertIn(f'{expected}: {target}', result.stdout.splitlines())
                        self.assertIn('Dependency check: skipped', result.stdout.splitlines())
                        raw_marker = marker_path.read_bytes()
                        marker = json.loads(raw_marker)
                        self.assertEqual((marker['schema'], marker['skill'], marker['collection']),
                                         (1, SKILL, COLLECTION))
                        for relative in ('SKILL.md', 'scripts/verify-canvas-colors.py'):
                            self.assertIn(relative, marker['files'])
                            self.assertEqual((target / relative).read_bytes(),
                                             (REPO / 'skills' / SKILL / relative).read_bytes())
                        self.assertEqual(list(sibling.iterdir()), [sentinel])
                        self.assertEqual(sentinel.read_bytes(), b'leave this alone\n')
                        if initial_marker is not None:
                            self.assertEqual(raw_marker, initial_marker)
                        initial_marker = raw_marker

    def test_preview_and_reinstall_refuse_existing_lock_without_writes(self):
        for runtime in ('codex', 'hermes', 'openclaw'):
            with self.subTest(runtime=runtime), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp).resolve()
                skills_root = root / 'isolated skills'
                target = skills_root / COLLECTION / SKILL
                env = {'PATH': os.environ.get('PATH', os.defpath),
                       'HOME': str(root / 'home'), 'CODEX_HOME': str(root / 'codex'),
                       'HERMES_HOME': str(root / 'hermes')}
                command = [BASH, str(REPO / 'installers' / f'install-{runtime}.sh'),
                           '--skills-dir', str(skills_root), '--skill', SKILL, '--skip-deps']
                def snapshot():
                    return {p.relative_to(root).as_posix():
                            (p.stat().st_mode, p.read_bytes() if p.is_file() else None)
                            for p in root.rglob('*')}
                result = run_test_process(command, cwd=root, env=env, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                before = snapshot()
                result = run_test_process(command + ['--dry-run'], cwd=root, env=env, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(snapshot(), before)
                lock = target.with_name('.' + target.name + '.install-lock')
                lock.mkdir()
                (lock / 'owner-note').write_bytes(b'leave lock alone')
                before = snapshot()
                results = [run_test_process(command + extra, cwd=root, env=env, text=True)
                           for extra in (['--dry-run'], [])]
                self.assertEqual(snapshot(), before)
                for result in results:
                    self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                    self.assertIn('install-lock', result.stderr)
                    self.assertNotIn('Traceback', result.stderr)

    def test_equal_reintroduced_file_becomes_current_package_baseline(self):
        # One public wrapper represents the shared Python ownership policy.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            repo = root / 'source'
            shutil.copytree(REPO / 'installers', repo / 'installers')
            shutil.copy2(REPO / 'registry.yaml', repo / 'registry.yaml')
            source = repo / 'skills' / SKILL
            source.mkdir(parents=True)
            (source / 'SKILL.md').write_bytes(b'synthetic package')
            relative = 'retired.txt'
            package_file = source / relative
            package_file.write_bytes(b'v1')
            skills_root = root / 'skills'
            target = skills_root / COLLECTION / SKILL
            env = {'PATH': os.environ.get('PATH', os.defpath),
                   'HOME': str(root / 'home'), 'CODEX_HOME': str(root / 'codex')}
            command = [BASH, str(repo / 'installers/install-codex.sh'),
                       '--skills-dir', str(skills_root), '--skill', SKILL, '--skip-deps']

            def install():
                result = run_test_process(command, cwd=root, env=env, text=True)
                self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

            def marker():
                return json.loads((target / '.nep7une-install.json').read_bytes())

            install()
            old_hash = marker()['files'][relative]
            installed = target / relative
            installed.write_bytes(b'user content')
            package_file.unlink()
            (source / 'SKILL.md').write_bytes(b'synthetic v2')
            install()
            self.assertEqual(installed.read_bytes(), b'user content')
            self.assertEqual(marker()['files'][relative], old_hash)

            package_file.write_bytes(b'user content')
            before = {str(p.relative_to(target)): p.read_bytes()
                      for p in target.rglob('*') if p.is_file()}
            preview = run_test_process(command + ['--dry-run'], cwd=root, env=env, text=True)
            self.assertEqual(preview.returncode, 0, preview.stderr)
            self.assertEqual(before, {str(p.relative_to(target)): p.read_bytes()
                                      for p in target.rglob('*') if p.is_file()})
            install()
            self.assertEqual(installed.read_bytes(), b'user content')
            self.assertEqual(marker()['files'][relative],
                             hashlib.sha256(b'user content').hexdigest())

            package_file.write_bytes(b'v4')
            install()
            self.assertEqual(installed.read_bytes(), b'v4')
            self.assertEqual(marker()['files'][relative], hashlib.sha256(b'v4').hexdigest())
