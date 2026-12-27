import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from tools import qmd_index_experiment as b


class StagingAliases(unittest.TestCase):
    def check_refusal(self, alias):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, state = root / 'source', root / 'state'
            source.mkdir()
            state.mkdir()
            note = source / 'note.md'
            note.write_bytes(b'keyword')
            if not (source / alias).is_file():
                self.skipTest('native filesystem does not resolve alias')
            with patch.object(b, '_bounded_run', side_effect=AssertionError('unexpected runner')) as runner:
                with self.assertRaisesRegex(ValueError, 'staging path collision'):
                    b.build_synthetic(root=source, files=['note.md', alias], collection='test',
                                      command=note, state_dir=state, synthetic_data_confirmed=True)
                runner.assert_not_called()
            self.assertEqual(note.read_bytes(), b'keyword')
            staged = list(state.glob('generation-*/source/*.md'))
            self.assertEqual(len(staged), 1)
            self.assertEqual(staged[0].read_bytes(), b'keyword')

    def test_dot_component_alias_refused_before_runner(self):
        self.check_refusal('./note.md')

    @unittest.skipUnless(os.name == 'nt', 'Windows case aliases')
    def test_native_case_alias_refused_before_runner(self):
        self.check_refusal('NOTE.md')


if __name__ == '__main__':
    unittest.main()
