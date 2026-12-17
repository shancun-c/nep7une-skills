"""Offline fixtures for the release archive acceptance gate."""
import hashlib
import io
from pathlib import Path
import stat
import sys
import unittest
import warnings
import zipfile

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
from verify_release_zip import verify


def blob(data):
    return hashlib.sha1(('blob %d\0' % len(data)).encode('ascii') + data).hexdigest()


class ReleaseZipTests(unittest.TestCase):
    expected = {
        'README.md': (0o100644, blob(b'docs'), 4),
        'installers/install.sh': (0o100755, blob(b'run'), 3),
    }
    valid = [('release/README.md', 0o100664, b'docs'),
             ('release/installers/install.sh', 0o100775, b'run')]

    def check(self, entries):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, 'w') as z, warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            for name, mode, data in entries:
                info = zipfile.ZipInfo(name)
                info.create_system = 3 if mode else 0
                info.external_attr = (mode << 16) if mode else 0x20
                z.writestr(info, data)
        with zipfile.ZipFile(buf) as z:
            return verify(z, 'sha1', self.expected)

    def test_exact_git_archive_files(self):
        dirs = [('release/', stat.S_IFDIR | 0o775, b''),
                ('release/installers/', stat.S_IFDIR | 0o775, b'')]
        self.assertEqual(self.check(dirs + self.valid), 2)
        self.assertEqual(self.check([('release/README.md', 0, b'docs'), self.valid[1]]), 2)

    def test_same_size_different_bytes(self):
        with self.assertRaisesRegex(ValueError, 'bytes differ'):
            self.check([('release/README.md', 0o100644, b'fake'), self.valid[1]])

    def test_rejects_missing_and_duplicate(self):
        with self.assertRaisesRegex(ValueError, 'missing tracked files'):
            self.check(self.valid[:1])
        with self.assertRaisesRegex(ValueError, 'duplicate ZIP path'):
            self.check(self.valid + self.valid[1:])

    def test_rejects_injected_and_unsafe_paths(self):
        for path, error in [('release/untracked', 'unexpected ZIP file'),
                            ('release/../untracked', 'invalid ZIP path'),
                            ('other/untracked', 'common root')]:
            with self.subTest(path=path), self.assertRaisesRegex(ValueError, error):
                self.check(self.valid + [(path, 0o100644, b'extra')])

    def test_script_cannot_lose_executable_bit_or_become_symlink(self):
        for mode in (0, 0o100644, stat.S_IFLNK | 0o777):
            with self.subTest(mode=mode), self.assertRaisesRegex(ValueError, 'mode differs'):
                self.check([self.valid[0], ('release/installers/install.sh', mode, b'run')])


if __name__ == '__main__':
    unittest.main()
