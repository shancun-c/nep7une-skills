"""Exercise checkout detection against real, isolated Git directories."""
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "checkout_validation", Path(__file__).resolve().parents[1] / "tools" / "validate_checkout.py"
)
validation = importlib.util.module_from_spec(spec)
spec.loader.exec_module(validation)


class CheckoutRootTests(unittest.TestCase):
    def test_parent_git_repository_is_not_a_checkout(self):
        original_cwd = Path.cwd()
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp)
            child = parent / 'extracted source'
            child.mkdir()
            # Ignore Git-specific environment overrides inherited from CI or hooks.
            env = {key: value for key, value in os.environ.items()
                   if not key.upper().startswith('GIT_')}
            with patch.dict(os.environ, env, clear=True):
                subprocess.run(['git', 'init', '--quiet', str(parent)],
                               check=True, timeout=10)
                try:
                    os.chdir(child)
                    with self.assertRaisesRegex(RuntimeError, 'Git checkout root'):
                        validation.require_checkout_root()
                    subprocess.run(['git', 'init', '--quiet'], check=True, timeout=10)
                    validation.require_checkout_root()
                finally:
                    os.chdir(original_cwd)

    def test_foreign_git_environment_cannot_validate_nested_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            parent = Path(tmp) / 'parent'
            child = parent / 'source archive'
            tools = child / 'tools'
            tools.mkdir(parents=True)
            foreign = Path(tmp) / 'foreign'
            env = validation.checkout_git_env()
            for directory in (parent, foreign):
                subprocess.run(['git', 'init', '--quiet', str(directory)],
                               env=env, check=True, timeout=10)
            subprocess.run(['git', '-C', str(foreign), '-c', 'user.name=Fixture',
                            '-c', 'user.email=fixture@example.invalid', 'commit',
                            '--allow-empty', '-qm', 'fixture'], env=env, check=True, timeout=10)
            script = tools / 'validate_checkout.py'
            shutil.copyfile(validation.__file__, script)
            env.update(GIT_DIR=str(foreign / '.git'), GIT_WORK_TREE=str(child))
            profile = 'windows' if os.name == 'nt' else 'posix'
            result = subprocess.run([sys.executable, str(script), '--profile', profile],
                                    cwd=parent, env=env, capture_output=True, timeout=30)
            self.assertEqual(result.returncode, 1)
            self.assertIn(b'Git checkout root', result.stderr)

    def test_release_candidate_gate_at_actual_cli(self):
        # Small disposable repo with the real runner and a real test child.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            tools = root / 'tools'
            tests = root / 'tests'
            installers = root / 'installers'
            for directory in (tools, tests, installers):
                directory.mkdir()
            shutil.copyfile(validation.__file__, tools / 'validate_checkout.py')
            names = ('test_install_reparse.py', 'test_python_install_smoke.py',
                     'test_validate_checkout_root.py', 'test_qmd_runtime_scope.py',
                     'test_qmd_sidecar_scope.py', 'test_qmd_path_scope.py',
                     'test_install_path_aliases.py', 'test_qmd_staging_aliases.py',
                     'test_qmd_metadata_publication.py', 'test_qmd_active_content_scope.py',
                     'test_qmd_stored_content_budget.py', 'test_qmd_fts_schema.py',
                     'test_qmd_private_state_scope.py', 'test_verify_release_zip.py')
            for name in names:
                (tests / name).write_text('import unittest\nclass Fixture(unittest.TestCase):\n    def test_ok(self): pass\n', encoding='utf-8')
            for name in ('install-codex.sh', 'install-hermes.sh', 'install-openclaw.sh', 'lib.sh'):
                (installers / name).write_text('#!/bin/bash\n', encoding='utf-8')
            env = validation.checkout_git_env()
            env.update(GIT_CONFIG_NOSYSTEM='1', GIT_CONFIG_GLOBAL=os.devnull)
            def git(*args):
                return subprocess.check_output(['git', '-C', str(root), *args],
                                               env=env, timeout=10).strip()
            git('init', '--quiet')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-qm', 'initial fixture')
            head = git('rev-parse', 'HEAD')
            profile = 'windows' if os.name == 'nt' else 'posix'
            cmd = [sys.executable, str(tools / 'validate_checkout.py'), '--profile', profile]
            def run(*args):
                return subprocess.run([*cmd, *args], cwd=root, env=env, capture_output=True, timeout=60)
            if os.name != 'nt' and (not shutil.which('bash') or not shutil.which('python3')):
                self.skipTest('POSIX checkout tools unavailable')
            clean = run('--release-candidate')
            self.assertEqual(clean.returncode, 0, clean.stderr)
            self.assertIn(b'Release candidate verified: ' + head, clean.stdout)
            scratch = root / 'unexpected.txt'
            scratch.write_text('locally changed', encoding='utf-8')
            dirty = run('--release-candidate')
            self.assertNotEqual(dirty.returncode, 0)
            self.assertIn(b'clean checkout', dirty.stderr)
            self.assertNotIn(b'Profile ', dirty.stdout)
            scratch.unlink()
            mutator = tests / names[0]
            mutator.write_text(
                'import unittest\nfrom pathlib import Path\n'
                'class Fixture(unittest.TestCase):\n'
                '    def test_ok(self):\n'
                '        Path("unexpected.txt").write_text("changed during tests")\n',
                encoding='utf-8')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-qm', 'test mutation')
            changed = run('--release-candidate')
            self.assertNotEqual(changed.returncode, 0)
            self.assertIn(b'clean checkout', changed.stderr)
            self.assertNotIn(b'Release candidate verified:', changed.stdout)
            self.assertTrue(scratch.is_file())

            scratch.unlink()
            mutator.write_text(
                'import subprocess, unittest\n'
                'class Fixture(unittest.TestCase):\n'
                '    def test_ok(self):\n'
                '        subprocess.run(["git","-c","user.name=Fixture","-c",'
                '"user.email=fixture@example.invalid","commit","--allow-empty","-qm",'
                '"different revision"],check=True)\n', encoding='utf-8')
            git('add', '.')
            git('-c', 'user.name=Fixture', '-c', 'user.email=fixture@example.invalid',
                'commit', '-qm', 'test clean HEAD change')
            moved = run('--release-candidate')
            self.assertNotEqual(moved.returncode, 0)
            self.assertIn(b'HEAD changed', moved.stderr)
            self.assertNotIn(b'Release candidate verified:', moved.stdout)
            self.assertFalse(git('status', '--porcelain'))
