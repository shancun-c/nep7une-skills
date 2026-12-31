import contextlib
import io
import importlib.util
import json
import os
from pathlib import Path
import subprocess
from process_helper import run as run_test_process
import shutil
import sys
import tempfile
import unittest
from unittest.mock import patch

REPO = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('safe_install', REPO / 'installers/safe-install.py')
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class InstallSafety(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.repo = self.base / 'repo'
        self.source = self.repo / 'skills/demo-skill'
        self.source.mkdir(parents=True)
        (self.repo / 'registry.yaml').write_text('skills:\n  - slug: demo-skill\n')
        (self.source / 'SKILL.md').write_text('v1')
        (self.source / 'references').mkdir()
        (self.source / 'references/canvas-state.md').write_text('example')
        self.root = self.base / 'skills space 中文'
        self.target = self.root / 'collection/demo-skill'

    def install(self, **kw):
        opts = dict(repo=self.repo, source=self.source, target=self.target,
                    root=self.root, skill='demo-skill', collection='collection')
        opts.update(kw)
        return mod.install(**opts)

    def test_nonportable_package_names_refuse_before_copy(self):
        # Build a synthetic source package. Windows itself refuses most of
        # these spellings; case-sensitive hosts must refuse them at preview,
        # not ship an installation that cannot be used on Windows.
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            repo = base / 'repo'
            source = repo / 'skills' / 'demo-skill'
            source.mkdir(parents=True)
            (repo / 'registry.yaml').write_text('skills:\n  - slug: demo-skill\n', encoding='utf-8')
            (source / 'SKILL.md').write_text('synthetic', encoding='utf-8')
            root = base / 'installed'
            target = root / 'demo-skill'
            command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                       '--repo', str(repo), '--source', str(source),
                       '--target', str(target), '--root', str(root),
                       '--skill', 'demo-skill', '--collection', 'collection']
            if os.name == 'nt':
                self.skipTest('Windows cannot safely create these reserved path fixtures')
            for name, directory in [('con.txt', False), ('LPT1', True),
                                    ('CONIN$', False), ('COM².log', False),
                                    ('ends.', False), ('ends ', True),
                                    ('bad:name', False), ('bad?name', True),
                                    ('bad\x01name', False)]:
                with self.subTest(name=name):
                    entry = source / name
                    if directory:
                        entry.mkdir()
                        (entry / 'sample.md').write_text('example', encoding='utf-8')
                    else:
                        entry.write_text('example', encoding='utf-8')
                    for dry_run in (True, False):
                        with self.subTest(dry_run=dry_run):
                            result = run_test_process(command + (['--dry-run'] if dry_run else []),
                                                      capture_output=True)
                            self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                            self.assertIn(b'Nonportable package path', result.stderr)
                            self.assertNotIn(b'COPY:', result.stdout)
                            self.assertFalse(target.exists())
                    # Baseline can unexpectedly create the target. Separate
                    # fixture per name is unnecessary after the refusal fix.
                    if directory:
                        (entry / 'sample.md').unlink()
                        entry.rmdir()
                    else:
                        entry.unlink()
            (source / 'console.txt').write_text('valid', encoding='utf-8')
            result = run_test_process(command, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((target/'console.txt').read_text(encoding='utf-8'), 'valid')

    def test_cli_case_aliases_refuse_before_copy(self):
        # Exercise a real colliding tree on case-sensitive hosts. Native
        # rule tests independently cover these paths on macOS/Windows.
        source = self.source.resolve()
        first = source / 'Examples'
        first.mkdir()
        if (source / 'examples').exists():
            self.skipTest('case-insensitive temporary filesystem')
        (first / 'a.md').write_bytes(b'a')
        second = source / 'examples'
        second.mkdir()
        (second / 'b.md').write_bytes(b'b')
        before = mod.snapshot(self.base)
        for flags in (['--dry-run'], []):
            with self.subTest(flags=flags):
                result = run_test_process(
                    [sys.executable, str(REPO / 'installers/safe-install.py'),
                     '--repo', str(self.repo), '--source', str(source),
                     '--target', str(self.target), '--root', str(self.root),
                     '--skill', 'demo-skill', '--collection', 'collection', *flags],
                    capture_output=True)
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(b'path alias', result.stderr)
                self.assertNotIn(b'COPY:', result.stdout)
                self.assertEqual(mod.snapshot(self.base), before)

    def test_reserved_marker_namespace_refused_before_planning_or_staging(self):
        # A package may not claim the installer's own top-level metadata
        # pathname, including directory entries and portable case aliases.
        for name in (mod.MARKER, mod.MARKER.upper()):
            for kind in ('file', 'empty directory', 'populated directory'):
                with self.subTest(name=name, kind=kind):
                    entry = self.source / name
                    if kind == 'file':
                        entry.write_bytes(b'synthetic')
                    else:
                        entry.mkdir()
                        if kind == 'populated directory':
                            (entry / 'nested.md').write_bytes(b'synthetic')
                    before = mod.snapshot(self.base)
                    try:
                        for dry_run in (True, False):
                            with self.subTest(dry_run=dry_run), \
                                    patch.object(mod.tempfile, 'mkdtemp', side_effect=AssertionError('unexpected staging')), \
                                    self.assertRaisesRegex(ValueError, 'reserved ownership marker'):
                                self.install(dry_run=dry_run)
                            self.assertEqual(mod.snapshot(self.base), before)
                    finally:
                        if entry.is_dir():
                            shutil.rmtree(entry)
                        else:
                            entry.unlink()

    def test_cli_refuses_reserved_marker_directory_on_preview_and_update(self):
        self.install()
        entry = self.source / mod.MARKER
        entry.mkdir()
        (entry / 'nested.md').write_bytes(b'synthetic')
        before = mod.snapshot(self.base)
        for flags in (['--dry-run'], []):
            with self.subTest(flags=flags):
                result = run_test_process(
                    [sys.executable, str(REPO / 'installers/safe-install.py'),
                     '--repo', str(self.repo), '--source', str(self.source),
                     '--target', str(self.target), '--root', str(self.root),
                     '--skill', 'demo-skill', '--collection', 'collection', *flags],
                     capture_output=True, text=True, encoding='utf-8')
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn('reserved ownership marker', result.stderr)
                self.assertNotIn('COPY:', result.stdout)
                self.assertEqual(mod.snapshot(self.base), before)

    def test_marker_name_in_nested_package_directory_is_not_reserved(self):
        nested = self.source / 'references' / mod.MARKER
        nested.write_bytes(b'ordinary nested fixture')
        self.install(dry_run=True)
        self.install()
        self.assertEqual((self.target / 'references' / mod.MARKER).read_bytes(),
                         b'ordinary nested fixture')

    def test_dry_run_creates_nothing(self):
        before = mod.snapshot(self.base)
        self.install(dry_run=True)
        self.assertEqual(before, mod.snapshot(self.base))

    def test_fresh_install_and_reinstall_preserve_user_files_and_state(self):
        self.install()
        (self.target / 'notes.txt').write_text('mine')
        (self.target / 'references/canvas-state.md').write_text('current state')
        (self.source / 'SKILL.md').write_text('v2')
        self.install()
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v2')
        self.assertEqual((self.target / 'notes.txt').read_text(), 'mine')
        self.assertEqual((self.target / 'references/canvas-state.md').read_text(), 'current state')
        backups = list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'SKILL.md').read_text(), 'v1')
        before = mod.snapshot(self.target)
        self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def test_snapshot_hashes_bounded_chunks_and_rejects_replacement(self):
        file = self.source / 'SKILL.md'
        raw = b'x' * (128 * 1024 + 1)
        file.write_bytes(raw)
        real_read = os.read
        def bounded(fd, size):
            self.assertLessEqual(size, 64 * 1024)
            return real_read(fd, size)
        with patch.object(mod.os, 'read', bounded):
            self.assertEqual(mod.snapshot(self.source)['SKILL.md'][0], mod.digest(raw))
        real_open = os.open
        def replace(path, flags, *args, **kwargs):
            if Path(path) == file:
                replacement = file.with_name('replacement')
                replacement.write_bytes(b'y' * len(raw))
                os.replace(replacement, file)
            return real_open(path, flags, *args, **kwargs)
        with patch.object(mod.os, 'open', replace):
            with self.assertRaisesRegex(ValueError, 'File changed before snapshot read'):
                mod.snapshot(self.source)

    def test_snapshot_detects_growth_and_closes_descriptor(self):
        file = self.source / 'SKILL.md'
        file.write_bytes(b'x' * 65537)
        real_read = os.read
        descriptors = []
        def grow(fd, size):
            if not descriptors:
                descriptors.append(fd)
                with file.open('ab') as stream:
                    stream.write(b'extra')
            return real_read(fd, size)
        with patch.object(mod.os, 'read', grow):
            with self.assertRaisesRegex(ValueError, 'File changed during snapshot read'):
                mod.snapshot_digest(file, mod.checked_lstat(file))
        self.assertEqual(len(descriptors), 1)
        with self.assertRaises(OSError):
            os.fstat(descriptors[0])

    def test_snapshot_of_extension_specific_execute_modes(self):
        self.install()
        raw = b'synthetic user-owned file, never executed'
        for extension in ('.exe', '.bat', '.cmd', '.com'):
            (self.target / ('helper' + extension)).write_bytes(raw)
        before = mod.snapshot(self.target)
        for extension in ('.exe', '.bat', '.cmd', '.com'):
            self.assertEqual(before['helper' + extension][0], mod.digest(raw))
        (self.source / 'SKILL.md').write_text('v2')
        self.install()
        after = mod.snapshot(self.target)
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v2')
        for extension in ('.exe', '.bat', '.cmd', '.com'):
            self.assertEqual(after['helper' + extension], before['helper' + extension])

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'POSIX FIFO fixture')
    def test_snapshot_refuses_fifo_replacing_regular_before_read(self):
        file = self.source / 'SKILL.md'
        real_stat, real_read = mod.checked_lstat, Path.read_bytes
        def swap(path):
            value = real_stat(path)
            if path == file and not path.is_fifo():
                path.unlink()
                os.mkfifo(path)
            return value
        def guard(path):
            if path == file and path.is_fifo():
                self.fail('unsafe pathname read of substituted FIFO')
            return real_read(path)
        with patch.object(mod, 'checked_lstat', swap), patch.object(Path, 'read_bytes', guard):
            with self.assertRaisesRegex(ValueError, 'File changed before snapshot read'):
                mod.snapshot(self.source)
        self.assertTrue(file.is_fifo())

    def test_generated_source_cache_is_not_installed_or_claimed(self):
        cache = self.source / 'scripts/__pycache__'
        cache.mkdir(parents=True)
        (cache / 'helper.cpython-312.pyc').write_bytes(b'synthetic generated cache')
        (cache.parent / 'helper.py').write_text('pass')
        self.install()
        self.assertTrue((self.target / 'scripts/helper.py').is_file())
        self.assertFalse((self.target / 'scripts/__pycache__').exists())
        marker = json.loads((self.target / mod.MARKER).read_text(encoding='utf-8'))
        self.assertEqual(set(marker['files']), {
            'SKILL.md', 'references/canvas-state.md', 'scripts/helper.py',
        })

    def test_source_cache_does_not_overwrite_or_prune_installed_cache(self):
        relative = 'scripts/__pycache__/helper.cpython-312.pyc'
        cache = self.source / relative
        cache.parent.mkdir(parents=True)
        self.install()
        installed = self.target / relative
        installed.parent.mkdir(parents=True)
        installed.write_bytes(b'previously installed bytes')
        marker_path = self.target / mod.MARKER
        marker = json.loads(marker_path.read_text(encoding='utf-8'))
        marker['files'][relative] = mod.digest(installed.read_bytes())
        marker_path.write_text(json.dumps(marker), encoding='utf-8')
        cache.write_bytes(b'newly generated source bytes')
        with patch.object(mod.os, 'rename', side_effect=AssertionError('unexpected swap')):
            self.install()
        (self.source / 'SKILL.md').write_text('v2')
        self.install()
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v2')
        self.assertEqual(installed.read_bytes(), b'previously installed bytes')
        after = json.loads(marker_path.read_text(encoding='utf-8'))
        self.assertEqual(after['files'][relative], marker['files'][relative])

    def test_malformed_ownership_marker_has_clean_refusal_and_leaves_tree_unchanged(self):
        self.install()
        marker = self.target / mod.MARKER
        valid = json.loads(marker.read_text(encoding='utf-8'))
        (self.source / 'SKILL.md').write_text('v2')
        for value in (None, [], True, "not an object", dict(valid, schema=True),
                      dict(valid, schema=1.0)):
            with self.subTest(value=value):
                marker.write_text(json.dumps(value), encoding='utf-8')
                before = mod.snapshot(self.base)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), patch.object(sys, 'argv', [
                    'safe-install.py', '--repo', str(self.repo), '--source', str(self.source),
                    '--target', str(self.target), '--root', str(self.root),
                    '--skill', 'demo-skill', '--collection', 'collection',
                ]):
                    self.assertEqual(mod.main(), 1)
                self.assertIn('Installation refused: Invalid ownership marker.', stderr.getvalue())
                self.assertEqual(before, mod.snapshot(self.base))

    def test_marker_bytes_must_match_planned_snapshot(self):
        self.install()
        marker = self.target / mod.MARKER
        original = marker.read_bytes()
        (self.target / 'SKILL.md').write_text('local edit')
        (self.source / 'SKILL.md').write_text('v2')
        forged = json.loads(original)
        forged['files']['SKILL.md'] = mod.digest(b'local edit')
        real_snapshot = mod.snapshot

        def substitute_after_snapshot(path, **kwargs):
            result = real_snapshot(path, **kwargs)
            if path == self.target:
                marker.write_text(json.dumps(forged), encoding='utf-8')
            return result

        for dry_run in (True, False):
            marker.write_bytes(original)
            with patch.object(mod, 'snapshot', substitute_after_snapshot):
                with self.assertRaisesRegex(ValueError, 'Ownership marker changed'):
                    self.install(dry_run=dry_run)
            self.assertEqual((self.target / 'SKILL.md').read_text(), 'local edit')
        marker.write_bytes(original)

    def test_planned_marker_byte_limit_matches_preview_and_install(self):
        # Use a reduced byte cap to exercise the same production boundary
        # without constructing a package containing hundreds of thousands of files.
        for dry_run in (True, False):
            with self.subTest(fresh=True, dry_run=dry_run), patch.object(mod, 'MAX_MARKER_BYTES', 1):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    with self.assertRaisesRegex(ValueError, 'Ownership marker exceeds byte limit'):
                        self.install(dry_run=dry_run)
                self.assertNotIn('COPY:', output.getvalue())
                self.assertFalse(self.root.exists())
        self.install()
        marker = self.target / mod.MARKER
        original = marker.read_bytes()
        (self.source / 'extra.md').write_bytes(b'new')
        before = mod.snapshot(self.root)
        for dry_run in (True, False):
            with self.subTest(fresh=False, dry_run=dry_run), patch.object(
                    mod, 'MAX_MARKER_BYTES', len(original)):
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    with self.assertRaisesRegex(ValueError, 'Ownership marker exceeds byte limit'):
                        self.install(dry_run=dry_run)
                self.assertNotIn('COPY:', output.getvalue())
                self.assertEqual(mod.snapshot(self.root), before)
                self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())
        self.install()
        self.assertEqual((self.target / 'extra.md').read_bytes(), b'new')

    def test_cli_marker_budget_and_compact_noop(self):
        argv = ['safe-install.py', '--repo', str(self.repo), '--source', str(self.source),
                '--target', str(self.target), '--root', str(self.root),
                '--skill', 'demo-skill', '--collection', 'collection']
        with patch.object(mod, 'MAX_MARKER_BYTES', 1), patch.object(sys, 'argv', argv + ['--dry-run']):
            output, error = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(error):
                self.assertEqual(mod.main(), 1)
            self.assertIn('Ownership marker exceeds byte limit', error.getvalue())
            self.assertNotIn('COPY:', output.getvalue())
            self.assertFalse(self.root.exists())
        self.install()
        marker = self.target / mod.MARKER
        compact = json.dumps(json.loads(marker.read_bytes()), separators=(',', ':')).encode('utf-8')
        marker.write_bytes(compact)
        before = mod.snapshot(self.root)
        with patch.object(mod, 'MAX_MARKER_BYTES', len(compact)):
            for flags in (['--dry-run'], []):
                with patch.object(sys, 'argv', argv + flags):
                    self.assertEqual(mod.main(), 0)
                self.assertEqual(mod.snapshot(self.root), before)
                self.assertEqual(marker.read_bytes(), compact)

    def test_marker_capture_refuses_oversize_before_open_and_deep_json(self):
        self.install()
        marker = self.target / mod.MARKER
        original = marker.read_bytes()
        with patch.object(mod, 'MAX_MARKER_BYTES', len(original) - 1):
            with patch.object(mod.os, 'open', side_effect=AssertionError('unexpected open')):
                with self.assertRaisesRegex(ValueError, 'Ownership marker exceeds byte limit'):
                    mod.read_marker(marker, mod.digest(original))
            for dry_run in (True, False):
                with self.assertRaisesRegex(ValueError, 'Ownership marker exceeds byte limit'):
                    self.install(dry_run=dry_run)
        marker.write_bytes(b'[' * 2000 + b']' * 2000)
        with self.assertRaisesRegex(ValueError, 'Ownership marker nesting is too deep|Invalid ownership marker'):
            self.install(dry_run=True)
        marker.write_bytes(original)
        self.install()

    def test_duplicate_ownership_keys_refused_in_preview_and_install(self):
        self.install()
        marker = self.target / mod.MARKER
        valid = json.loads(marker.read_text(encoding='utf-8'))
        (self.source / 'SKILL.md').write_text('v2')
        raw = json.dumps(valid)
        cases = (
            raw.replace('"schema": 1', '"schema": 2, "schema": 1'),
            raw.replace('"schema": 1', '"schema": 1, "schema": 1'),
            raw.replace('"SKILL.md":', '"SKILL.md": "conflicting digest", "SKILL.md":'),
        )
        for payload in cases:
            self.assertNotEqual(payload, raw)
            marker.write_text(payload, encoding='utf-8')
            before = mod.snapshot(self.base)
            for dry_run in (True, False):
                with self.subTest(payload=payload, dry_run=dry_run), patch.object(
                        mod.os, 'rename', side_effect=AssertionError('unexpected swap')):
                    with self.assertRaisesRegex(ValueError, 'Duplicate ownership marker key'):
                        self.install(dry_run=dry_run)
                    self.assertEqual(before, mod.snapshot(self.base))
        # A unique marker remains usable for an ordinary managed update.
        marker.write_text(raw, encoding='utf-8')
        self.install()
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v2')

    def test_unchanged_reinstall_does_not_swap_or_create_backup(self):
        self.install()
        (self.target / 'notes.txt').write_text('user notes')
        (self.target / 'references/canvas-state.md').write_text('mutable state')
        before = mod.snapshot(self.target)
        marker = self.target / mod.MARKER
        marker_stat = marker.stat()
        with patch.object(mod.os, 'rename', side_effect=AssertionError('unexpected swap')):
            self.install()
            self.install()
        self.assertEqual(before, mod.snapshot(self.target))
        self.assertEqual(marker.stat().st_mtime_ns, marker_stat.st_mtime_ns)
        self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())
        self.assertFalse(self.target.with_name('.demo-skill.install-lock').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits are not supported on Windows')
    def test_permission_only_edit_remains_noop(self):
        self.install()
        installed = self.target / 'SKILL.md'
        mode = (installed.stat().st_mode & 0o777) ^ 0o100
        installed.chmod(mode)
        before = mod.snapshot(self.target)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                output = io.StringIO()
                with contextlib.redirect_stdout(output), patch.object(
                        mod.os, 'rename', side_effect=AssertionError('unexpected swap')):
                    self.install(dry_run=dry_run)
                self.assertIn('KEEP: SKILL.md', output.getvalue().splitlines())
                self.assertNotIn('COPY: SKILL.md', output.getvalue().splitlines())
                self.assertEqual(before, mod.snapshot(self.target))
        self.assertEqual(installed.stat().st_mode & 0o777, mode)
        self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())

    def test_missing_managed_file_is_restored(self):
        self.install()
        (self.target / 'SKILL.md').unlink()
        self.install()
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v1')
        self.assertEqual(len(list((self.root.parent / '.nep7une-skill-backups')
                                 .glob('demo-skill-*'))), 1)

    def test_noop_rechecks_target_after_planning(self):
        self.install()
        original_validate = mod.validate
        calls = 0
        def changed_after_planning(*args, **kwargs):
            nonlocal calls
            original_validate(*args, **kwargs)
            calls += 1
            if calls == 2:
                (self.target / 'SKILL.md').write_text('concurrent user edit')
        with patch.object(mod, 'validate', side_effect=changed_after_planning):
            with self.assertRaisesRegex(ValueError, 'changed during planning'):
                self.install()
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'concurrent user edit')
        self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())

    def test_new_package_file_still_updates_and_backs_up(self):
        self.install()
        (self.source / 'new.txt').write_text('new package file')
        self.install()
        self.assertEqual((self.target / 'new.txt').read_text(), 'new package file')
        backups = list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))
        self.assertEqual(len(backups), 1)
        self.assertFalse((backups[0] / 'new.txt').exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits are not supported on Windows')
    def test_local_mode_preserved(self):
        self.install()
        (self.target / 'SKILL.md').chmod(0o600)
        (self.source / 'SKILL.md').write_text('v2')
        self.install()
        self.assertEqual((self.target / 'SKILL.md').stat().st_mode & 0o777, 0o600)

    def test_backup_outside_discovery_root(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        self.install()
        discovered = list(self.root.rglob('SKILL.md'))
        self.assertEqual(discovered, [self.target / 'SKILL.md'])

    def test_preview_and_update_reject_backup_directory_obstruction(self):
        self.install()
        backup_root = self.root.parent / '.nep7une-skill-backups'
        backup_root.write_bytes(b'unrelated maintenance note')
        before = mod.snapshot(self.base)
        # An unchanged reinstall has no backup or replacement to plan.
        self.install(dry_run=True)
        self.install()
        self.assertEqual(mod.snapshot(self.base), before)

        (self.source / 'SKILL.md').write_text('v2')
        before = mod.snapshot(self.base)
        for dry_run in (True, False):
            with self.subTest(dry_run=dry_run):
                with self.assertRaisesRegex(ValueError, 'Backup location is not a directory'):
                    self.install(dry_run=dry_run)
                self.assertEqual(mod.snapshot(self.base), before)

    def test_no_prune(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        (self.source / 'references/canvas-state.md').unlink()
        self.install()
        self.assertTrue((self.target / 'references/canvas-state.md').exists())

    def test_state_directory_collision_refuses_noop_and_update(self):
        self.install()
        state = self.target / 'references/canvas-state.md'
        state.unlink()
        state.mkdir()
        (state / 'user-note.txt').write_text('keep directory content')
        for version in ('v1', 'v2'):
            with self.subTest(version=version):
                (self.source / 'SKILL.md').write_text(version)
                before = mod.snapshot(self.target)
                with self.assertRaisesRegex(ValueError, 'File/directory conflict'):
                    self.install()
                self.assertEqual(before, mod.snapshot(self.target))
                self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())
                self.assertFalse(self.target.with_name('.demo-skill.install-lock').exists())
                self.assertFalse(list(self.target.parent.glob('.demo-skill.stage-*')))

    def test_state_directory_conflict_cli_refuses_dry_run_and_install(self):
        self.install()
        state = self.target / 'references/canvas-state.md'
        state.unlink()
        state.mkdir()
        (state / 'user-note.txt').write_text('keep directory content')
        (self.source / 'SKILL.md').write_text('v2')
        command = [sys.executable, str(REPO / 'installers/safe-install.py'),
                   '--repo', str(self.repo), '--source', str(self.source),
                   '--target', str(self.target), '--root', str(self.root),
                   '--skill', 'demo-skill', '--collection', 'collection']
        before = mod.snapshot(self.base)
        for extra in (['--dry-run'], []):
            with self.subTest(extra=extra):
                result = run_test_process(command + extra, text=True)
                self.assertEqual(result.returncode, 1)
                self.assertIn('Installation refused: File/directory conflict', result.stderr)
                self.assertNotIn('Traceback', result.stderr)
                self.assertEqual(before, mod.snapshot(self.base))

    def test_existing_unowned_target_refused(self):
        self.target.mkdir(parents=True)
        (self.target / 'mine').write_text('keep')
        before = mod.snapshot(self.target)
        with self.assertRaises(ValueError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def test_modified_managed_file_refused_without_change(self):
        self.install()
        (self.target / 'SKILL.md').write_text('local')
        (self.source / 'SKILL.md').write_text('upstream')
        before = mod.snapshot(self.target)
        with self.assertRaises(ValueError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def test_unmanaged_collision_refused(self):
        self.install()
        (self.target / 'extra').write_text('local')
        (self.source / 'extra').write_text('upstream')
        before = mod.snapshot(self.target)
        with self.assertRaises(ValueError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def test_dangerous_and_traversal_paths(self):
        for target in (Path('/'), Path.home(), self.repo, self.source, self.root):
            with self.subTest(target=target), self.assertRaises(ValueError):
                self.install(target=target)
        for skill in ('../demo-skill', 'unknown', '/tmp/demo-skill'):
            with self.subTest(skill=skill), self.assertRaises(ValueError):
                self.install(skill=skill)
        with self.assertRaises(ValueError): self.install(collection='../escape')

    def make_symlink(self, link, target, directory=False):
        try:
            link.symlink_to(target, target_is_directory=directory)
        except OSError as exc:
            if os.name == 'nt' and getattr(exc, 'winerror', None) == 1314:
                self.skipTest('Windows symlink creation privilege unavailable')
            raise

    def test_symlink_destination_and_source_refused(self):
        self.root.mkdir()
        outside = self.base / 'outside'
        outside.mkdir()
        self.make_symlink(self.root / 'collection', outside, directory=True)
        with self.assertRaises(ValueError): self.install()
        self.assertEqual(list(outside.iterdir()), [])
        (self.root / 'collection').unlink()
        self.make_symlink(self.source / 'linked', outside, directory=True)
        with self.assertRaises(ValueError): self.install()

    def test_generated_source_cache_does_not_relax_link_refusal(self):
        cache = self.source / '__pycache__'
        outside = self.base / 'local'
        outside.mkdir()
        self.make_symlink(cache, outside, directory=True)
        with self.assertRaisesRegex(ValueError, 'Link or reparse'):
            self.install()
        cache.unlink()
        cache.mkdir()
        self.make_symlink(cache / 'linked', outside, directory=True)
        with self.assertRaisesRegex(ValueError, 'Link or reparse'):
            self.install()
        self.assertFalse(self.root.exists())

    def test_target_file_symlink_refused(self):
        self.install()
        self.make_symlink(self.target / 'link', self.source / 'SKILL.md')
        with self.assertRaises(ValueError): self.install()

    def test_mismatched_manifest(self):
        self.install()
        marker = self.target / mod.MARKER
        meta = json.loads(marker.read_text()); meta['skill'] = 'wrong'
        marker.write_text(json.dumps(meta))
        with self.assertRaises(ValueError): self.install()

    def test_failed_stage_preserves_original(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        before = mod.snapshot(self.target)
        with patch.object(mod.shutil, 'copy2', side_effect=OSError('disk full')):
            with self.assertRaises(OSError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def assert_bad_stage_refused(self, before):
        with self.assertRaisesRegex(ValueError, 'Staged installation does not match'):
            self.install()
        self.assertEqual(before, mod.snapshot(self.target))
        self.assertFalse((self.root.parent / '.nep7une-skill-backups').exists())
        self.assertFalse(self.target.with_name('.demo-skill.install-lock').exists())
        self.assertFalse(list(self.target.parent.glob('.demo-skill.stage-*')))

    def test_corrupt_fresh_copy_is_not_installed(self):
        real_copy = mod.shutil.copy2
        def corrupt_copy(src, dst):
            result = real_copy(src, dst)
            if Path(src).name == 'SKILL.md':
                Path(dst).write_bytes(b'truncated')
            return result
        with patch.object(mod.shutil, 'copy2', side_effect=corrupt_copy):
            self.assert_bad_stage_refused({})
        self.assertFalse(self.target.exists())

    def test_corrupt_update_copy_preserves_original(self):
        self.install()
        before = mod.snapshot(self.target)
        (self.source / 'SKILL.md').write_text('v2')
        real_copy = mod.shutil.copy2
        def corrupt_copy(src, dst):
            result = real_copy(src, dst)
            if Path(src).name == 'SKILL.md':
                Path(dst).write_bytes(b'truncated')
            return result
        with patch.object(mod.shutil, 'copy2', side_effect=corrupt_copy):
            self.assert_bad_stage_refused(before)

    def test_missing_staged_file_is_not_installed(self):
        real_copy = mod.shutil.copy2
        def skip_copy(src, dst):
            if Path(src).name != 'SKILL.md':
                return real_copy(src, dst)
        with patch.object(mod.shutil, 'copy2', side_effect=skip_copy):
            self.assert_bad_stage_refused({})
        self.assertFalse(self.target.exists())

    def test_corrupt_preserved_user_file_refuses_update(self):
        self.install()
        (self.target / 'notes.txt').write_bytes(b'user data')
        before = mod.snapshot(self.target)
        (self.source / 'SKILL.md').write_text('v2')
        real_copy = mod.shutil.copytree
        def corrupt_copy(src, dst, *args, **kwargs):
            result = real_copy(src, dst, *args, **kwargs)
            if Path(src) == self.target:
                (Path(dst) / 'notes.txt').write_bytes(b'truncated')
            return result
        with patch.object(mod.shutil, 'copytree', side_effect=corrupt_copy):
            self.assert_bad_stage_refused(before)

    def test_extra_staged_file_refuses_update(self):
        self.install()
        before = mod.snapshot(self.target)
        (self.source / 'SKILL.md').write_text('v2')
        real_copy = mod.shutil.copytree
        def extra_copy(src, dst, *args, **kwargs):
            result = real_copy(src, dst, *args, **kwargs)
            if Path(src) == self.target:
                (Path(dst) / 'unexpected.txt').write_bytes(b'not in plan')
            return result
        with patch.object(mod.shutil, 'copytree', side_effect=extra_copy):
            self.assert_bad_stage_refused(before)

    def test_lost_preserved_empty_directory_refuses_update(self):
        self.install()
        (self.target / 'user-empty-directory').mkdir()
        before = mod.snapshot(self.target)
        (self.source / 'SKILL.md').write_text('v2')
        real_copy = mod.shutil.copytree
        def incomplete_copy(src, dst, *args, **kwargs):
            result = real_copy(src, dst, *args, **kwargs)
            if Path(src) == self.target:
                (Path(dst) / 'user-empty-directory').rmdir()
            return result
        with patch.object(mod.shutil, 'copytree', side_effect=incomplete_copy):
            self.assert_bad_stage_refused(before)

    def test_corrupt_staged_manifest_is_not_installed(self):
        real_write = Path.write_bytes
        def corrupt_marker(path, data):
            if path.name == mod.MARKER:
                data = b'{}'
            return real_write(path, data)
        with patch.object(Path, 'write_bytes', corrupt_marker):
            self.assert_bad_stage_refused({})
        self.assertFalse(self.target.exists())

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits are not supported on Windows')
    def test_changed_staged_file_mode_is_not_installed(self):
        (self.source / 'SKILL.md').chmod(0o640)
        real_copy = mod.shutil.copy2
        def wrong_mode_copy(src, dst):
            result = real_copy(src, dst)
            if Path(src).name == 'SKILL.md':
                Path(dst).chmod(0o600)
            return result
        with patch.object(mod.shutil, 'copy2', side_effect=wrong_mode_copy):
            self.assert_bad_stage_refused({})
        self.assertFalse(self.target.exists())

    def test_nested_new_files_and_preserved_entries_match_stage_plan(self):
        self.install()
        (self.target / 'user-empty-directory').mkdir()
        (self.target / 'notes.txt').write_bytes(b'user data')
        (self.target / 'references/canvas-state.md').write_bytes(b'current state')
        (self.source / 'new/nested').mkdir(parents=True)
        (self.source / 'new/nested/content.txt').write_bytes(b'new file')
        self.install()
        self.assertEqual((self.target / 'new/nested/content.txt').read_bytes(), b'new file')
        self.assertTrue((self.target / 'user-empty-directory').is_dir())
        self.assertEqual((self.target / 'notes.txt').read_bytes(), b'user data')
        self.assertEqual((self.target / 'references/canvas-state.md').read_bytes(), b'current state')

    def test_failed_swap_restores_original(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        before = mod.snapshot(self.target)
        real = os.rename
        def fail_stage(src, dst):
            if '.stage-' in str(src): raise OSError('injected rename failure')
            return real(src, dst)
        with patch.object(mod.os, 'rename', side_effect=fail_stage):
            with self.assertRaises(OSError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))

    def test_rename_failure_cli_reports_phase_and_restoration(self):
        rename = os.rename
        lock = self.target.with_name('.demo-skill.install-lock')
        args = ['safe-install.py', '--repo', str(self.repo), '--source', str(self.source),
                '--target', str(self.target), '--root', str(self.root),
                '--skill', 'demo-skill', '--collection', 'collection']
        for phase, expected in (
                ('fresh', 'Fresh installation promotion failed; no installation promoted'),
                ('backup', 'Backup rename failed; original installation not moved'),
                ('update', 'Update promotion failed; original installation restored')):
            with self.subTest(phase=phase):
                if phase == 'backup':
                    self.install()
                    (self.target / 'notes.txt').write_text('local')
                    (self.source / 'SKILL.md').write_text('v2')
                before = mod.snapshot(self.target)
                def fail(src, dst):
                    is_stage = '.stage-' in Path(src).name
                    is_backup = Path(src) == self.target
                    if (phase == 'backup' and is_backup or
                            phase != 'backup' and is_stage):
                        raise PermissionError(13, 'injected access denied', str(src))
                    return rename(src, dst)
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr), patch.object(sys, 'argv', args), \
                        patch.object(mod.os, 'rename', side_effect=fail):
                    self.assertEqual(mod.main(), 1)
                message = stderr.getvalue()
                self.assertIn(expected, message)
                self.assertIn('injected access denied', message)
                self.assertIn(str(self.target), message)
                self.assertEqual(mod.snapshot(self.target), before)
                self.assertFalse(lock.exists())
                self.assertFalse(list(self.target.parent.glob('.demo-skill.stage-*')))

    def test_failed_backup_rename_cleanup_does_not_report_phantom_backup(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        before = mod.snapshot(self.target)
        with patch.object(mod.os, 'rename', side_effect=OSError('injected backup failure')), \
                patch.object(mod.shutil, 'rmtree', side_effect=OSError('injected cleanup failure')):
            with self.assertRaisesRegex(mod.CleanupError, 'Backup rename failed.*backup: None') as error:
                self.install()
        self.assertIn('injected backup failure', str(error.exception))
        self.assertEqual(mod.snapshot(self.target), before)
        self.assertFalse(list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*')))

    def test_concurrent_edit_detected_before_swap(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        real = mod.shutil.copytree
        def concurrent(*args, **kwargs):
            result = real(*args, **kwargs)
            (self.target / 'mine').write_text('concurrent edit')
            return result
        with patch.object(mod.shutil, 'copytree', side_effect=concurrent):
            with self.assertRaises(ValueError): self.install()
        self.assertEqual((self.target / 'mine').read_text(), 'concurrent edit')
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v1')

    def test_stage_cleanup_failure_reports_original_refusal_and_preserves_lock(self):
        self.install()
        (self.target / 'notes.txt').write_text('local')
        (self.source / 'SKILL.md').write_text('v2')
        with patch.object(mod, 'verify_stage', side_effect=ValueError('injected stage refusal')), \
                patch.object(mod.shutil, 'rmtree', side_effect=OSError('injected cleanup failure')):
            with self.assertRaisesRegex(OSError, 'No installation promoted.*cleanup failure.*stage refusal') as error:
                self.install()
        lock = self.target.with_name('.demo-skill.install-lock')
        stages = list(self.target.parent.glob('.demo-skill.stage-*'))
        self.assertTrue(lock.is_dir())
        self.assertEqual(len(stages), 1)
        self.assertIn(str(lock), str(error.exception))
        self.assertIn(str(stages[0]), str(error.exception))
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v1')
        self.assertEqual((self.target / 'notes.txt').read_text(), 'local')

    def test_lock_cleanup_failure_after_promotion_reports_committed_state(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        lock = self.target.with_name('.demo-skill.install-lock')
        rmdir = Path.rmdir
        def fail_lock(path):
            if path == lock:
                raise OSError('injected lock cleanup failure')
            return rmdir(path)
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr), \
                patch.object(Path, 'rmdir', fail_lock), patch.object(sys, 'argv', [
                    'safe-install.py', '--repo', str(self.repo), '--source', str(self.source),
                    '--target', str(self.target), '--root', str(self.root),
                    '--skill', 'demo-skill', '--collection', 'collection']):
            self.assertEqual(mod.main(), 1)
        self.assertNotIn('Installed:', stdout.getvalue())
        self.assertNotIn('Installation refused:', stderr.getvalue())
        self.assertRegex(stderr.getvalue(), 'Installation cleanup incomplete: Installation promoted.*lock cleanup failure')
        self.assertEqual((self.target / 'SKILL.md').read_text(), 'v2')
        backups = list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'SKILL.md').read_text(), 'v1')
        self.assertIn(str(backups[0]), stderr.getvalue())
        self.assertTrue(lock.is_dir())

    def test_failed_promotion_and_rollback_preserve_recovery_state(self):
        self.install()
        (self.target / 'notes.txt').write_text('local')
        (self.source / 'SKILL.md').write_text('v2')
        rename = os.rename
        def fail_rename(src, dst):
            if '.stage-' in str(src):
                raise OSError('injected promotion failure')
            if '.nep7une-skill-backups' in str(src):
                raise OSError('injected rollback failure')
            return rename(src, dst)
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr), patch.object(sys, 'argv', [
                'safe-install.py', '--repo', str(self.repo), '--source', str(self.source),
                '--target', str(self.target), '--root', str(self.root),
                '--skill', 'demo-skill', '--collection', 'collection']), \
                patch.object(mod.os, 'rename', side_effect=fail_rename):
            self.assertEqual(mod.main(), 1)
        backups = list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))
        stages = list(self.target.parent.glob('.demo-skill.stage-*'))
        lock = self.target.with_name('.demo-skill.install-lock')
        self.assertFalse(self.target.exists())
        self.assertEqual(len(backups), 1)
        self.assertEqual((backups[0] / 'SKILL.md').read_text(), 'v1')
        self.assertEqual((backups[0] / 'notes.txt').read_text(), 'local')
        self.assertEqual(len(stages), 1)
        self.assertEqual((stages[0] / 'SKILL.md').read_text(), 'v2')
        self.assertTrue(lock.is_dir())
        message = stderr.getvalue()
        for detail in ('Recovery required', 'injected promotion failure', 'injected rollback failure',
                       str(backups[0]), str(stages[0]), str(lock)):
            self.assertIn(detail, message)
        with self.assertRaisesRegex(ValueError, 'lock already exists'):
            self.install(dry_run=True)

    def test_failed_promotion_never_overwrites_reappeared_target(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        rename = os.rename
        def reappeared(src, dst):
            if '.stage-' in str(src):
                self.target.mkdir()
                (self.target / 'unrelated.txt').write_text('do not overwrite')
                raise OSError('injected promotion failure')
            return rename(src, dst)
        with patch.object(mod.os, 'rename', side_effect=reappeared):
            with self.assertRaisesRegex(OSError, 'Recovery required.*target exists'):
                self.install()
        self.assertEqual((self.target / 'unrelated.txt').read_text(), 'do not overwrite')
        self.assertEqual(len(list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))), 1)
        self.assertEqual(len(list(self.target.parent.glob('.demo-skill.stage-*'))), 1)
        self.assertTrue(self.target.with_name('.demo-skill.install-lock').is_dir())

    @unittest.skipIf(os.name == 'nt', 'POSIX dangling symlink fixture')
    def test_failed_promotion_does_not_replace_dangling_target(self):
        self.install()
        (self.source / 'SKILL.md').write_text('v2')
        rename = os.rename
        def reappeared(src, dst):
            if '.stage-' in str(src):
                self.target.symlink_to(self.base / 'missing-target', target_is_directory=True)
                raise OSError('injected promotion failure')
            return rename(src, dst)
        with patch.object(mod.os, 'rename', side_effect=reappeared):
            with self.assertRaisesRegex(OSError, 'Recovery required.*target exists'):
                self.install()
        self.assertTrue(self.target.is_symlink())
        self.assertFalse(self.target.exists())
        self.assertTrue(self.target.with_name('.demo-skill.install-lock').is_dir())
        self.assertEqual(len(list((self.root.parent / '.nep7une-skill-backups').glob('demo-skill-*'))), 1)
        self.assertEqual(len(list(self.target.parent.glob('.demo-skill.stage-*'))), 1)

    def test_lock_refuses_second_install(self):
        self.install()
        lock = self.target.with_name('.demo-skill.install-lock'); lock.mkdir()
        before = mod.snapshot(self.target)
        with self.assertRaises(FileExistsError): self.install()
        self.assertEqual(before, mod.snapshot(self.target))
        self.assertTrue(lock.exists())

    def test_utf8_manifest_and_registry_ignore_locale(self):
        # Ensure required file reads choose UTF-8 even under non-UTF-8 locales.
        original_read = Path.read_text
        def strict_read(path, *args, **kwargs):
            if path.name in ('registry.yaml', mod.MARKER):
                self.assertEqual(kwargs.get('encoding'), 'utf-8')
            return original_read(path, *args, **kwargs)
        (self.repo / 'registry.yaml').write_text(
            '# 中文注册表\nskills:\n  - slug: demo-skill\n', encoding='utf-8')
        with patch.object(Path, 'read_text', strict_read):
            self.install()
            self.install()

    @unittest.skipUnless(shutil.which('bash'), 'Bash executable is required for shell integration')
    def test_missing_required_dependency_refuses_without_target(self):
        for runtime in ('codex', 'hermes', 'openclaw'):
            with self.subTest(runtime=runtime):
                root = self.base / runtime
                result = run_test_process(['bash', str(REPO / f'installers/install-{runtime}.sh'),
                    '--skills-dir', str(root)], capture_output=True, text=True)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn('Missing required skill dependencies', result.stderr)
                self.assertFalse(root.exists())

    @unittest.skipUnless(shutil.which('bash'), 'Bash executable is required for shell integration')
    def test_all_real_packages_roundtrip_and_installed_canvas_cli(self):
        import sys
        deps = ('obsidian', 'obsidian-markdown', 'obsidian-cli', 'obsidian-bases',
                'json-canvas', 'defuddle', 'anysearch', 'obsidian-canvas-creator')
        for runtime in ('codex', 'hermes', 'openclaw'):
            root = self.base / runtime
            for dep in deps:
                folder = root / dep
                folder.mkdir(parents=True)
                (folder / 'SKILL.md').write_text('---\nname: ' + dep + '\n---\n')
            for skill in ('obsidian-wiki-skill', 'knowledge-canvas-sync', 'server-ops-skill'):
                with self.subTest(runtime=runtime, skill=skill):
                    cmd = ['bash', str(REPO / f'installers/install-{runtime}.sh'),
                           '--skill', skill, '--skills-dir', str(root)]
                    for _ in range(2):
                        result = run_test_process(cmd, capture_output=True, text=True)
                        self.assertEqual(result.returncode, 0, result.stderr)
                    installed = root / 'nep7une-skills' / skill
                    for source in (REPO / 'skills' / skill).rglob('*'):
                        if source.is_file() and '__pycache__' not in source.parts:
                            self.assertEqual(source.read_bytes(),
                                (installed / source.relative_to(REPO / 'skills' / skill)).read_bytes())
            scripts = root / 'nep7une-skills/knowledge-canvas-sync/scripts'
            canvas = self.base / (runtime + '.canvas')
            canvas.write_text(json.dumps({'nodes': [{'id': 'g', 'type': 'group',
                'x': 0, 'y': 0, 'width': 100, 'height': 100, 'color': '5'}], 'edges': []}))
            original = canvas.read_bytes()
            for script, args in [('fix-canvas-colors.py', ['--dry-run']),
                                 ('fix-canvas-colors.py', []),
                                 ('verify-canvas-colors.py', [])]:
                result = run_test_process([sys.executable, str(scripts / script), *args, str(canvas)],
                                        capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                if args:
                    self.assertEqual(canvas.read_bytes(), original)
            self.assertEqual(len(list(self.base.glob(runtime + '.canvas.backup-*'))), 1)

    @unittest.skipUnless(shutil.which('bash'), 'Bash executable is required for shell integration')
    def test_all_shell_entrypoints_use_safe_helper(self):
        for runtime in ('codex', 'hermes', 'openclaw'):
            with self.subTest(runtime=runtime):
                root = self.base / runtime
                cmd = ['bash', str(REPO / f'installers/install-{runtime}.sh'),
                       '--skill', 'server-ops-skill', '--skills-dir', str(root), '--skip-deps']
                result = run_test_process(cmd + ['--dry-run'], capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertFalse(root.exists())
                result = run_test_process(cmd, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertTrue((root / 'nep7une-skills/server-ops-skill' / mod.MARKER).exists())
                result = run_test_process(cmd, capture_output=True, text=True)
                self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
