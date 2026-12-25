"""Synthetic metadata must consume exactly the bounded, identified bytes."""
from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from tools import qmd_generation as generation
from tools import qmd_index_experiment as q


class MetadataCaptureTests(unittest.TestCase):
    def test_exact_budget_and_duplicate_json(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            raw = b'{"key":1}'
            path.write_bytes(raw)
            with patch.object(q, 'METADATA_MAX_BYTES', len(raw)):
                stamp, value = q.load_metadata(path)
                self.assertEqual(stamp, q.identity(path))
                self.assertEqual(value, {'key': 1})
                path.write_bytes(raw+b' ')
                with self.assertRaisesRegex(ValueError, 'byte budget'):
                    q.load_metadata(path)
            path.write_bytes(b'{"outer":{"key":1,"key":2}}')
            with self.assertRaisesRegex(ValueError, 'duplicate JSON key'):
                q.load_metadata(path)

    def test_digest_of_consumed_bytes_not_just_path_before_after(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'manifest.json'
            path.write_bytes(b'{"key":1}')
            stamp = q.identity(path)
            real_open = q.open_regular
            @contextmanager
            def substituted(target):
                # The checked path remains unchanged while the actual capture
                # sees different same-size bytes (a deterministic race seam).
                yield io.BytesIO(b'{"key":2}'), path.stat()
            with patch.object(q, 'metadata_identity', return_value=stamp), \
                    patch.object(q, 'open_regular', substituted):
                with self.assertRaisesRegex(ValueError,'changed while capturing'):
                    q.load_metadata(path,expected=stamp,label='manifest')
            self.assertEqual(q.identity(path),stamp)
            self.assertIs(q.open_regular,real_open)

    def test_expected_stamp_required_before_read(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'config.yml'
            path.write_bytes(b'first')
            stamp = q.identity(path)
            path.write_bytes(b'other')
            with self.assertRaisesRegex(ValueError,'config replaced'):
                q.capture_metadata(path,expected=stamp,label='config')

    def test_activate_binds_validated_attestation_not_fresh_path_hash(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            root = directory / 'synthetic'
            root.mkdir()
            state = directory / 'private'
            state.mkdir()
            attestation = state / 'attestation.json'
            attestation.write_bytes(b'original')
            stamp = q.identity(attestation)
            value = dict(generation='test',root=str(root.resolve()))
            def validated(*args,**kwargs):
                attestation.write_bytes(b'replaced')
                return stamp,value
            with patch.object(generation, '_validate_attestation', validated):
                with self.assertRaisesRegex(ValueError,'changed before selection'):
                    generation.activate_synthetic(attestation,state_dir=state,root=root,collection='test')
            self.assertFalse((state/'active-synthetic.json').exists())
            attestation.write_bytes(b'original')
            stamp = q.identity(attestation)
            real_write = generation.atomic_json
            def replace_before_write(path,pointer):
                attestation.write_bytes(b'replaced')
                real_write(path,pointer)
            with patch.object(generation, '_validate_attestation', return_value=(stamp,value)), \
                    patch.object(generation, 'atomic_json', replace_before_write):
                self.assertEqual(generation.activate_synthetic(attestation,state_dir=state,
                    root=root,collection='test'),'test')
            pointer = json.loads((state/'active-synthetic.json').read_text(encoding='utf-8'))
            self.assertEqual(pointer['attestation'],stamp)
            with self.assertRaisesRegex(ValueError,'attestation replaced'):
                generation.verify_active(state_dir=state,root=root,collection='test',
                                         expected_generation='test')

    @unittest.skipUnless(hasattr(os,'mkfifo') and hasattr(os,'O_NONBLOCK'), 'POSIX FIFO only')
    def test_fifo_after_identity_is_refused_without_writer(self):
        code = """
from pathlib import Path
import os,sys
from tools import qmd_index_experiment as q
p=Path(sys.argv[1]);p.write_bytes(b'{}')
original=q.metadata_identity
def replace(path):
    stamp=original(path)
    p.unlink();os.mkfifo(p)
    return stamp
q.metadata_identity=replace
try:
    q.load_metadata(p)
except ValueError as error:
    assert 'regular file' in str(error)
else:
    raise AssertionError('FIFO accepted')
"""
        with tempfile.TemporaryDirectory() as tmp:
            proc = subprocess.run([sys.executable,'-c',code,str(Path(tmp)/'manifest.json')],
                                  cwd=Path(__file__).resolve().parents[1],capture_output=True,timeout=10)
            self.assertEqual(proc.returncode,0,proc.stderr)


if __name__ == '__main__':
    unittest.main()
