import errno
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import qmd_generation as g


class MetadataPublicationTests(unittest.TestCase):
    def test_wrapper_failure_closes_descriptor_and_keeps_old_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'active-synthetic.json'
            path.write_bytes(b'old pointer')
            real_mkstemp = g.tempfile.mkstemp
            created = []

            def capture(*args, **kwargs):
                result = real_mkstemp(*args, **kwargs)
                created.append(result)
                return result

            try:
                with patch.object(g.tempfile, 'mkstemp', capture), patch.object(
                        g.os, 'fdopen', side_effect=RuntimeError('synthetic wrapper failure')):
                    with self.assertRaisesRegex(RuntimeError, 'synthetic wrapper failure'):
                        g.atomic_json(path, {'generation': 'new'})
                self.assertEqual(len(created), 1)
                with self.assertRaises(OSError) as err:
                    os.fstat(created[0][0])
                self.assertEqual(err.exception.errno, errno.EBADF)
                self.assertEqual(path.read_bytes(), b'old pointer')
                self.assertEqual(list(Path(tmp).iterdir()), [path])
            finally:
                for fd, name in created:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    if Path(name).exists():
                        Path(name).unlink()

    def test_failed_sync_and_replace_preserve_pointer(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'active-synthetic.json'
            path.write_bytes(b'old pointer')
            for name in ('fsync', 'replace'):
                with self.subTest(name=name):
                    with patch.object(g.os, name, side_effect=OSError('synthetic failure')):
                        with self.assertRaisesRegex(OSError, 'synthetic failure'):
                            g.atomic_json(path, {'generation': 'new'})
                    self.assertEqual(path.read_bytes(), b'old pointer')
                    self.assertEqual(list(Path(tmp).iterdir()), [path])
            g.atomic_json(path, {'generation': 'new'})
            self.assertEqual(g.json.loads(path.read_text(encoding='utf-8')),
                             {'generation': 'new'})
