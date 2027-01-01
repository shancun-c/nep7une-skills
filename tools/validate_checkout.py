#!/usr/bin/env python3
"""Run existing offline checks; never install dependencies or configure CI."""
import argparse
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]


class CheckoutTestResult(unittest.TextTestResult):
    """Count actual successful test methods, not diagnostic entries."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.passed = 0

    def addSuccess(self, test):
        super().addSuccess(test)
        self.passed += 1


def checkout_git_env():
    # Resolve identity from this checkout, not from a caller's Git context.
    return {key: value for key, value in os.environ.items()
            if not key.upper().startswith('GIT_')}


def require_checkout_root():
    # Git otherwise walks up and may identify a source archive as its parent repo.
    prefix = subprocess.check_output(['git', 'rev-parse', '--show-prefix'],
                                     env=checkout_git_env(), timeout=10)
    if prefix.rstrip(b'\r\n'):
        raise RuntimeError('Validation must run from the Git checkout root, not a nested directory.')


def candidate_head():
    """Observe a clean checkout identity, without changing the checkout."""
    require_checkout_root()
    head = subprocess.check_output(
        ['git', 'rev-parse', '--verify', 'HEAD'], env=checkout_git_env(),
        timeout=10).strip()
    dirty = subprocess.check_output(
        ['git', 'status', '--porcelain=v1', '-z', '--untracked-files=all',
         '--ignore-submodules=none'], env=checkout_git_env(), timeout=10)
    if dirty:
        raise RuntimeError('Release candidate requires a clean checkout (tracked and untracked files).')
    return head


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--profile', choices=('posix', 'windows'), required=True)
    parser.add_argument('--release-candidate', action='store_true',
                        help='require a clean, unchanged Git HEAD before and after tests')
    args = parser.parse_args()
    if (args.profile == 'windows') != (os.name == 'nt'):
        parser.error('profile must match the native operating system')
    os.chdir(ROOT)
    sys.dont_write_bytecode = True
    os.environ['PYTHONDONTWRITEBYTECODE'] = '1'
    print(platform.platform(), sys.version, flush=True)
    try:
        if not shutil.which('git'):
            raise RuntimeError('Git is required to identify the checkout')
        require_checkout_root()
        candidate = candidate_head() if args.release_candidate else None
        subprocess.run(['git', 'rev-parse', 'HEAD'], check=True,
                       env=checkout_git_env(), timeout=10)
        subprocess.run(['git', 'status', '--short'], check=True,
                       env=checkout_git_env(), timeout=10)
        if args.profile == 'posix':
            bash = shutil.which('bash')
            if not bash or not shutil.which('python3'):
                raise RuntimeError('POSIX checks require Bash and python3 on PATH')
            for name in ('install-codex.sh', 'install-hermes.sh',
                         'install-openclaw.sh', 'lib.sh'):
                subprocess.run([bash, '-n', str(ROOT / 'installers' / name)],
                               check=True, timeout=10)
        patterns = ('test_*.py',) if args.profile == 'posix' else (
            'test_install_reparse.py', 'test_python_install_smoke.py', 'test_validate_checkout_root.py',
            'test_qmd_runtime_scope.py', 'test_qmd_sidecar_scope.py', 'test_qmd_path_scope.py', 'test_install_path_aliases.py', 'test_qmd_staging_aliases.py', 'test_qmd_metadata_publication.py', 'test_qmd_active_content_scope.py', 'test_qmd_stored_content_budget.py', 'test_qmd_fts_schema.py', 'test_qmd_private_state_scope.py', 'test_verify_release_zip.py')
        suite = unittest.TestSuite()
        for pattern in patterns:
            discovered = unittest.defaultTestLoader.discover(str(ROOT / 'tests'), pattern)
            if not discovered.countTestCases():
                raise RuntimeError('No tests collected for ' + pattern)
            suite.addTests(discovered)
        result = unittest.TextTestRunner(verbosity=2, resultclass=CheckoutTestResult).run(suite)
        print('Profile {}: collected={}, passed={}, skipped={}'.format(
            args.profile, result.testsRun, result.passed, len(result.skipped)), flush=True)
        if candidate is not None and candidate_head() != candidate:
            raise RuntimeError('Release candidate HEAD changed during validation.')
        if not result.testsRun or not result.wasSuccessful():
            return 1
        if not result.passed:
            print('Validation failed: no test methods passed.', file=sys.stderr)
            return 1
        if args.profile == 'windows' and result.skipped:
            print('Windows acceptance requires all selected tests without skips.', file=sys.stderr)
            return 1
        if candidate is not None:
            print('Release candidate verified: ' + candidate.decode('ascii'), flush=True)
        return 0
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print('Validation failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
