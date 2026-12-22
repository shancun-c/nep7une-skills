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
