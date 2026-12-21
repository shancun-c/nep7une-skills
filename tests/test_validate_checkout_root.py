"""Exercise checkout detection against real, isolated Git directories."""
import importlib.util
import os
from pathlib import Path
import subprocess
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
