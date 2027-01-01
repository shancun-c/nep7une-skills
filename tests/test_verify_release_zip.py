"""Exercise actual ZIP receipt CLI in a disposable directory."""
import hashlib
import json
import os
from pathlib import Path
import subprocess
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


if __name__ == '__main__':
    unittest.main()
