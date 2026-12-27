import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import qmd_keyword as q
from tools import qmd_index_experiment as b


class PathScopeTests(unittest.TestCase):
    @unittest.skipUnless(os.name == 'nt', 'Windows path anchors')
    def test_rooted_relative_and_drive_relative_not_source_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source = root / 'source'
            source.mkdir()
            target = source / 'note.md'
            target.write_bytes(b'keyword')
            rooted = str(target)[len(target.drive):]
            drive_relative = target.drive + 'note.md'
            for name in (rooted, drive_relative):
                with self.subTest(name=name):
                    self.assertFalse(Path(name).is_absolute())
                    self.assertTrue(Path(name).anchor)
                    # Unsafe anchors must fail before any source stat or open.
                    with patch.object(Path, 'lstat', side_effect=AssertionError('unexpected source stat')):
                        with self.assertRaisesRegex(ValueError, 'unsafe path'):
                            q._read(source, name)
                    report = q.search('keyword', root=source, files=[name])
                    self.assertEqual(report['hits'], [])
                    self.assertEqual(report['unavailable'], [name])
            self.assertEqual(q.search('keyword', root=source, files=['note.md'])['hits'][0]['file'], 'note.md')

    @unittest.skipUnless(os.name == 'nt', 'Windows path anchors')
    def test_builder_refuses_rooted_source_before_staging_or_execution(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, state = root / 'source', root / 'state'
            source.mkdir()
            state.mkdir()
            target = source / 'note.md'
            target.write_bytes(b'keyword')
            before = target.stat()
            rooted = str(target)[len(target.drive):]
            with patch.object(Path, 'write_bytes', side_effect=AssertionError('unexpected staging write')), \
                    patch.object(b, '_bounded_run', side_effect=AssertionError('unexpected runner')):
                with self.assertRaisesRegex(ValueError, 'unsafe path'):
                    b.build_synthetic(root=source, files=[rooted], collection='test',
                                      command=target, state_dir=state,
                                      synthetic_data_confirmed=True)
            self.assertEqual(target.read_bytes(), b'keyword')
            self.assertEqual(target.stat().st_mtime_ns, before.st_mtime_ns)
            self.assertEqual(list(state.iterdir()), [])


if __name__ == '__main__':
    unittest.main()
