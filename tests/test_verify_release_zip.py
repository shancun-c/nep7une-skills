"""Exercise actual ZIP receipt CLI in a disposable directory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import shutil
import stat
import sys
import tempfile
import unittest
import warnings
import zipfile

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / 'tools' / 'verify_release_zip.py'


class ReleaseZipTests(unittest.TestCase):
    def test_git_archive_and_mutants(self):
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}

        def git(*args):
            return subprocess.check_output(['git', '-C', str(ROOT), *args],
                                           timeout=30, env=env)

        commit = git('rev-parse', 'HEAD').strip().decode('ascii')
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / 'candidate.zip'
            git('-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
                'archive', '--format=zip', '--output=' + str(source), commit)
            before = source.read_bytes()
            cmd = [sys.executable, *['-O'] * sys.flags.optimize, str(CLI)]

            def verify(path, revision=commit):
                return subprocess.run([*cmd, str(path), '--commit', revision],
                                      capture_output=True, timeout=30, env=env)

            result = verify(source)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report['commit'], commit)
            self.assertEqual(report['sha256'], hashlib.sha256(before).hexdigest())
            self.assertEqual(report['bytes'], len(before))
            self.assertEqual(report['files'], len(git('ls-tree', '-r', '-z', commit).split(b'\0')) - 1)
            self.assertIn('installers/install-codex.sh', report['executable_files'])
            self.assertEqual(source.read_bytes(), before)
            self.assertNotEqual(verify(source, commit[:7]).returncode, 0)
            for variant, expected in (
                ('content', b'Blob mismatch'), ('omitted', b'Missing files'),
                ('extra', b'Unexpected file'), ('mode', b'Wrong regular/executable mode'),
                ('duplicate', b'Duplicate'), ('comment', b'ZIP commit comment'),
                ('traversal', b'Unexpected file')):
                with self.subTest(variant=variant):
                    dest = Path(tmp) / (variant + '.zip')
                    with zipfile.ZipFile(source) as z, zipfile.ZipFile(dest, 'w') as out:
                        out.comment = b'wrong' if variant == 'comment' else z.comment
                        for i in z.infolist():
                            data = z.read(i)
                            # zipfile fills a zero external_attr with default mode.
                            if i.external_attr == 0:
                                i.create_system = 3
                                i.external_attr = 0o100644 << 16
                            if i.filename == 'README.md':
                                if variant == 'omitted':
                                    continue
                                if variant == 'content':
                                    data = bytes([data[0] ^ 1]) + data[1:]
                                if variant == 'duplicate':
                                    with warnings.catch_warnings():
                                        warnings.simplefilter('ignore', UserWarning)
                                        out.writestr(i, data)
                                        out.writestr(i, data)
                                    continue
                            if variant == 'mode' and i.filename == 'installers/install-codex.sh':
                                i.external_attr = 0o100644 << 16
                            out.writestr(i, data)
                        if variant in ('extra', 'traversal'):
                            out.writestr('surprise.txt' if variant == 'extra' else '../outside.txt', b'x')
                    invalid = verify(dest)
                    self.assertEqual(invalid.returncode, 1, invalid.stderr)
                    self.assertEqual(invalid.stdout, b'')
                    self.assertIn(expected, invalid.stderr)


    def test_verified_archive_install_reinstall_matrix(self):
        # Exercise the delivered package, not files from the checkout.
        # This ZIP is produced locally from our fixed Git tree, verified first,
        # and materialized only into a new disposable directory.
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        def git(*args):
            return subprocess.check_output(['git', '-C', str(ROOT), *args],
                                           timeout=30, env=env)
        commit = git('rev-parse', 'HEAD').strip().decode('ascii')
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            archive = base / 'candidate.zip'
            git('-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
                'archive', '--format=zip', '--output=' + str(archive), commit)
            receipt = subprocess.run([sys.executable, str(CLI), str(archive), '--commit', commit],
                                     capture_output=True, timeout=30, env=env, check=True)
            report = json.loads(receipt.stdout)
            self.assertEqual(report['sha256'], hashlib.sha256(archive.read_bytes()).hexdigest())
            package = base / 'extracted package'
            with zipfile.ZipFile(archive) as z:
                z.extractall(package)
                if os.name != 'nt':
                    for member in z.infolist():
                        if not member.is_dir():
                            path = package / member.filename
                            path.chmod(stat.S_IMODE(member.external_attr >> 16) or 0o644)
                    for name in report['executable_files']:
                        self.assertTrue((package / name).stat().st_mode & stat.S_IXUSR)
            self.assertFalse((package / '.git').exists())

            def snapshot(root):
                return {p.relative_to(root).as_posix(): p.read_bytes()
                        for p in root.rglob('*') if p.is_file()}
            original = snapshot(package)
            env['HOME'] = str(base / 'isolated home')
            env['USERPROFILE'] = str(base / 'isolated home')
            env['CODEX_HOME'] = str(base / 'isolated codex')
            env['HERMES_HOME'] = str(base / 'isolated hermes')
            env['PYTHONDONTWRITEBYTECODE'] = '1'
            bash = shutil.which('bash')
            modes = ('native-python',) if os.name == 'nt' else ('codex', 'hermes', 'openclaw')
            if os.name != 'nt':
                self.assertIsNotNone(bash)
                self.assertIsNotNone(shutil.which('python3'))
            sources = sorted(p for p in (package / 'skills').iterdir()
                             if (p / 'SKILL.md').is_file())
            self.assertEqual({p.name for p in sources}, {'obsidian-wiki-skill',
                             'knowledge-canvas-sync', 'server-ops-skill'})
            for runtime in modes:
                root = base / runtime / 'skills space'
                for source in sources:
                    skill = source.name
                    with self.subTest(runtime=runtime, skill=skill):
                        target = root / 'nep7une-skills' / skill
                        if runtime == 'native-python':
                            cmd = [sys.executable, str(package / 'installers/safe-install.py'),
                                   '--repo', str(package), '--source', str(source),
                                   '--root', str(root), '--target', str(target),
                                   '--collection', 'nep7une-skills', '--skill', skill]
                        else:
                            cmd = [bash, str(package / 'installers' / ('install-' + runtime + '.sh')),
                                   '--skills-dir', str(root), '--skill', skill, '--skip-deps']
                        def invoke(*args):
                            return subprocess.run(cmd + list(args), cwd=base, env=env,
                                                  capture_output=True, timeout=30)
                        preview = invoke('--dry-run')
                        self.assertEqual(preview.returncode, 0, preview.stderr)
                        self.assertFalse(target.exists())
                        first = invoke()
                        self.assertEqual(first.returncode, 0, first.stderr)
                        installed = snapshot(target)
                        raw_marker = installed.pop('.nep7une-install.json')
                        self.assertEqual(installed, snapshot(source))
                        if os.name != 'nt':
                            for name in installed:
                                self.assertEqual(stat.S_IMODE((target / name).stat().st_mode),
                                                 stat.S_IMODE((source / name).stat().st_mode))
                        marker = json.loads(raw_marker)
                        self.assertEqual(marker['skill'], skill)
                        self.assertEqual(marker['files'], {k: hashlib.sha256(v).hexdigest()
                                                           for k, v in installed.items()})
                        sentinel = target / 'local-retained.txt'
                        sentinel.write_bytes(b'local fixture only')
                        before = snapshot(target)
                        repeat = invoke()
                        self.assertEqual(repeat.returncode, 0, repeat.stderr)
                        self.assertIn(b'Already up to date', repeat.stdout)
                        self.assertEqual(snapshot(target), before)
            self.assertEqual(snapshot(package), original)
            self.assertEqual(hashlib.sha256(archive.read_bytes()).hexdigest(), report['sha256'])


if __name__ == '__main__':
    unittest.main()
