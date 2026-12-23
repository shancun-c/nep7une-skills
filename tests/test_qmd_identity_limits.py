"""Identity checks use synthetic regular files and never open special devices."""
import hashlib
import os
from pathlib import Path
import stat
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from tools import qmd_index_experiment as q


class IdentityLimits(unittest.TestCase):
    def test_nonregular_identity_refuses_before_open(self):
        for mode in (stat.S_IFIFO, stat.S_IFDIR, stat.S_IFSOCK,
                     stat.S_IFCHR, stat.S_IFBLK):
            with self.subTest(mode=mode), \
                    patch.object(Path, 'is_symlink', return_value=False), \
                    patch.object(Path, 'stat', return_value=SimpleNamespace(st_mode=mode)), \
                    patch.object(q.os, 'open') as opened:
                with self.assertRaisesRegex(ValueError, 'regular file'):
                    q.identity(Path('synthetic-special-file'))
                opened.assert_not_called()

    def test_exact_size_limit_keeps_identity_and_rejects_larger_before_open(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input'
            path.write_bytes(b'12345678')
            self.assertEqual(q.identity(path, max_bytes=8), q.identity(path))
            with patch.object(q.os, 'open') as opened:
                with self.assertRaisesRegex(ValueError, 'byte budget'):
                    q.identity(path, max_bytes=7)
                opened.assert_not_called()

    def test_index_limit_applies_before_manifest_identity_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'index.sqlite'
            path.write_bytes(b'123456789')
            manifest = {'index': {'path': str(path)}}
            with patch.object(q, 'INDEX_MAX_BYTES', 8), patch.object(q.os, 'open') as opened:
                with self.assertRaisesRegex(ValueError, 'byte budget'):
                    with q.checked_index_snapshot(manifest):
                        self.fail('oversized index was yielded')
                opened.assert_not_called()

    def test_replacement_between_stat_and_open_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path, replacement = Path(tmp) / 'input', Path(tmp) / 'replacement'
            path.write_bytes(b'original')
            replacement.write_bytes(b'replaced')
            original_open = os.open
            def replace_then_open(target, *args, **kwargs):
                os.replace(replacement, path)
                return original_open(target, *args, **kwargs)
            with patch.object(q.os, 'open', replace_then_open):
                with self.assertRaisesRegex(ValueError, 'changed before inspection'):
                    q.identity(path)

    def test_growth_during_read_stops_at_one_byte_over_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input'
            path.write_bytes(b'12345678')
            original_open = os.fdopen
            read_sizes = []
            class GrowingReader:
                def __init__(self, handle):
                    self.handle = handle
                def __enter__(self):
                    return self
                def __exit__(self, *args):
                    self.handle.close()
                def fileno(self):
                    return self.handle.fileno()
                def read(self, size):
                    read_sizes.append(size)
                    if len(read_sizes) == 1:
                        with path.open('ab') as writer:
                            writer.write(b'x' * 100)
                    return self.handle.read(size)
            def growing_open(target, *args, **kwargs):
                return GrowingReader(original_open(target, *args, **kwargs))
            with patch.object(q.os, 'fdopen', growing_open):
                with self.assertRaisesRegex(ValueError, 'byte budget'):
                    q.identity(path, max_bytes=8)
            self.assertEqual(read_sizes, [9])

    def test_windows_ctime_semantics_keep_same_source_mutation_checks(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input'
            path.write_bytes(b'content')
            baseline = path.stat()
            names = ('st_mode', 'st_dev', 'st_ino', 'st_size',
                     'st_mtime_ns', 'st_ctime_ns')
            def snapshot(ctime):
                values = {name: getattr(baseline, name) for name in names}
                values.update(st_ctime_ns=ctime, st_birthtime_ns=100)
                return SimpleNamespace(**values)
            # Path stat reports creation time; fstat reports change time.
            for path_changed, descriptor_changed, birth_changed in (
                    (False, False, False), (True, False, False),
                    (False, True, False), (False, False, True)):
                opened = snapshot(200)
                if birth_changed:
                    opened.st_birthtime_ns += 1
                with self.subTest(path_changed=path_changed,
                                  descriptor_changed=descriptor_changed), \
                        patch.object(q, 'os', SimpleNamespace(name='nt', O_RDONLY=os.O_RDONLY,
                            open=os.open, fdopen=os.fdopen, close=os.close)), \
                        patch.object(Path, 'stat', side_effect=[snapshot(100),
                            snapshot(101 if path_changed else 100)]), \
                        patch.object(Path, 'is_symlink', return_value=False), \
                        patch.object(Path, 'resolve', return_value=path), \
                        patch.object(q.os, 'fstat', create=True, side_effect=[opened,
                            snapshot(201 if descriptor_changed else 200)]):
                    if birth_changed:
                        with self.assertRaisesRegex(ValueError, 'changed before'):
                            q.identity(path)
                    elif path_changed or descriptor_changed:
                        with self.assertRaisesRegex(ValueError, 'changed during'):
                            q.identity(path)
                    else:
                        self.assertEqual(q.identity(path)['sha256'],
                                         hashlib.sha256(b'content').hexdigest())

    @unittest.skipUnless(hasattr(os, 'mkfifo') and hasattr(os, 'O_NONBLOCK'),
                         'POSIX FIFO only')
    def test_fifo_substitutions_never_wait_for_a_writer(self):
        for scenario in ('identity', 'snapshot'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / 'index.sqlite'
                path.write_bytes(b'index bytes')
                stamp = q.index_identity(path)
                def swap():
                    path.rename(path.with_suffix('.old'))
                    os.mkfifo(path)
                original_stat, original_open, original_os_open = Path.stat, Path.open, os.open
                def stat_then_swap(target, *a, **k):
                    result = original_stat(target, *a, **k)
                    if target == path and k.get('follow_symlinks', True) and stat.S_ISREG(result.st_mode):
                        swap()
                    return result
                def identity_then_swap(target):
                    swap()
                    return stamp
                def guard_path_open(target, *args, **kwargs):
                    if target == path and stat.S_ISFIFO(target.lstat().st_mode):
                        self.fail('blocking Path.open on substituted FIFO')
                    return original_open(target, *args, **kwargs)
                def guard_os_open(target, flags, *args, **kwargs):
                    if Path(target) == path and stat.S_ISFIFO(path.lstat().st_mode):
                        self.assertTrue(flags & os.O_NONBLOCK, 'FIFO open must not block')
                    return original_os_open(target, flags, *args, **kwargs)
                with patch.object(Path, 'open', guard_path_open), \
                        patch.object(q.os, 'open', guard_os_open):
                    if scenario == 'identity':
                        with patch.object(Path, 'stat', stat_then_swap):
                            with self.assertRaisesRegex(ValueError, 'regular file|changed before'):
                                q.index_identity(path)
                    else:
                        with patch.object(q, 'index_identity', identity_then_swap):
                            with self.assertRaisesRegex(ValueError, 'regular file|changed before'):
                                with q.checked_index_snapshot({'index': stamp}):
                                    self.fail('FIFO yielded')
                self.assertEqual(path.with_suffix('.old').read_bytes(), b'index bytes')

    def test_reparse_descriptor_refused_before_wrapping(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input'
            path.write_bytes(b'original')
            info = SimpleNamespace(st_mode=stat.S_IFREG, st_file_attributes=0x400)
            close = os.close
            with patch.object(q.stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400, create=True), \
                    patch.object(q.os, 'fstat', return_value=info), \
                    patch.object(q.os, 'fdopen') as wrapped, \
                    patch.object(q.os, 'close', wraps=close) as closed:
                with self.assertRaisesRegex(ValueError, 'reparse point'):
                    q.identity(path)
                wrapped.assert_not_called()
                closed.assert_called_once()
            self.assertEqual(path.read_bytes(), b'original')

    def test_wrapper_failure_closes_owned_descriptor(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'input'
            path.write_bytes(b'original')
            close = os.close
            with patch.object(q.os, 'fdopen', side_effect=OSError('wrapper failed')), \
                    patch.object(q.os, 'close', wraps=close) as closed:
                with self.assertRaisesRegex(OSError, 'wrapper failed'):
                    q.identity(path)
                closed.assert_called_once()
            self.assertEqual(path.read_bytes(), b'original')

    def test_empty_file_and_invalid_limits(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'empty'
            path.write_bytes(b'')
            self.assertEqual(q.identity(path, max_bytes=0)['sha256'],
                             hashlib.sha256(b'').hexdigest())
            for limit in (-1, True, 1.5, '8'):
                with self.subTest(limit=limit), self.assertRaises(ValueError):
                    q.identity(path, max_bytes=limit)


if __name__ == '__main__':
    unittest.main()
