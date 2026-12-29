"""Disposable local fixtures only; no real vaults or network writes."""
import contextlib
import copy
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
from process_helper import run as run_test_process
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

SCRIPTS = Path(__file__).resolve().parents[1] / "skills/knowledge-canvas-sync/scripts"
sys.path.insert(0, str(SCRIPTS))
import canvas_safety as safety


def module(name, file):
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / file)
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


fixer = module("fixer", "fix-canvas-colors.py")
verifier = module("verifier", "verify-canvas-colors.py")


def fixture():
    return {"nodes": [
        {"id": "g", "type": "group", "x": 0, "y": 0, "width": 100, "height": 100, "color": "5"},
        {"id": "n", "type": "text", "x": 1, "y": 1, "width": 10, "height": 10, "text": "中文", "color": "3"}],
        "edges": [{"id": "e", "fromNode": "n", "toNode": "g", "color": "3"}]}


class CanvasSafetyTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path = Path(self.tmp.name) / "知识.canvas"
        self.original = (json.dumps(fixture(), ensure_ascii=False) + "\n").encode()
        self.path.write_bytes(self.original)
        self.env = patch.dict(os.environ, {"STALE_YELLOW_IDS": ""})
        self.env.start()
        self.addCleanup(self.env.stop)

    def test_dry_run_checks_candidate_without_writes(self):
        result = fixer.fix_and_verify(self.path, True)
        self.assertFalse(result["errors"])
        self.assertFalse(result["saved"])
        self.assertTrue(result["fixes"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_legacy_console_can_report_unicode_repair_and_validation(self):
        # An ASCII redirected console must not conceal a committed repair.
        data = fixture()
        data["nodes"][0]["id"] = "知识"
        data["edges"][0]["toNode"] = "知识"
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.path.write_bytes(raw)
        env = dict(os.environ, PYTHONIOENCODING="ascii:strict",
                   PYTHONDONTWRITEBYTECODE="1")
        def cli(script, *options):
            return run_test_process([sys.executable, str(SCRIPTS / script),
                                     *options, str(self.path)],
                                    capture_output=True, env=env)
        preview = cli("fix-canvas-colors.py", "--dry-run")
        self.assertEqual(preview.returncode, 0, preview.stderr)
        self.assertIn(b"PREVIEW", preview.stdout)
        self.assertEqual(self.path.read_bytes(), raw)
        applied = cli("fix-canvas-colors.py")
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertIn(b"SAVED", applied.stdout)
        backups = list(self.path.parent.glob("*.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), raw)
        self.assertEqual(json.loads(self.path.read_bytes())["nodes"][0]["color"], "4")
        invalid = json.loads(self.path.read_bytes())
        invalid["nodes"][1]["id"] = "知识"
        self.path.write_bytes(json.dumps(invalid).encode("utf-8"))
        check = cli("verify-canvas-colors.py")
        self.assertEqual(check.returncode, 1, check.stderr)
        self.assertIn(b"duplicate id", check.stdout)
        self.assertNotIn(b"Traceback", check.stderr)

    def test_success_backup_and_idempotence(self):
        result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["saved"])
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)
        after = self.path.read_bytes()
        result = fixer.fix_and_verify(self.path)
        self.assertFalse(result["saved"])
        self.assertEqual(after, self.path.read_bytes())
        self.assertEqual(len(list(self.path.parent.iterdir())), 2)
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertTrue(verifier.verify(self.path))

    def assert_rejected_unchanged(self, content):
        self.path.write_bytes(content)
        result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["errors"])
        self.assertFalse(result["saved"])
        self.assertEqual(self.path.read_bytes(), content)
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    def test_invalid_color_blocks_other_fixes(self):
        data = fixture()
        data["nodes"][1]["color"] = "1"
        self.assert_rejected_unchanged(json.dumps(data).encode())

    def test_malformed_and_duplicate_fields(self):
        for raw in (b'{', b'[]', b'{"nodes": [], "nodes": [], "edges": []}',
                    b'{"nodes": {}, "edges": []}', b'{"nodes": [null], "edges": []}'):
            with self.subTest(raw=raw):
                self.assert_rejected_unchanged(raw)

    def test_duplicate_ids_orphan_edges_and_wrong_types(self):
        for case in ("duplicate", "orphan", "type", "edge", "dimension"):
            data = fixture()
            if case == "duplicate":
                data["nodes"][1]["id"] = "g"
            elif case == "orphan":
                data["edges"][0]["fromNode"] = "missing"
            elif case == "type":
                data["nodes"][1]["type"] = []
            elif case == "edge":
                data["edges"][0]["fromNode"] = []
            else:
                data["nodes"][1]["width"] = False
            with self.subTest(case=case):
                self.assert_rejected_unchanged(json.dumps(data).encode())

    def test_green_and_missing_text_colors_are_supported(self):
        for color in (None, "4"):
            data = fixture()
            data["nodes"][0]["color"] = "4"
            if color is None:
                del data["nodes"][1]["color"]
            else:
                data["nodes"][1]["color"] = color
            self.path.write_text(json.dumps(data))
            self.assertFalse(fixer.fix_and_verify(self.path)["errors"])
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertTrue(verifier.verify(self.path))

    def test_explicit_stale_ids_only(self):
        with patch.dict(os.environ, {"STALE_YELLOW_IDS": "n"}):
            result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["saved"])
        data = json.loads(self.path.read_text(encoding='utf-8'))
        self.assertEqual(data["nodes"][1]["color"], "5")
        self.assertEqual(data["edges"][0]["color"], "5")

    def run_color_cli(self, ids, *options):
        return run_test_process(
            [sys.executable, str(SCRIPTS / "fix-canvas-colors.py"), *options, str(self.path)],
            capture_output=True, text=True, encoding="utf-8",
            env=dict(os.environ, STALE_YELLOW_IDS=ids, PYTHONDONTWRITEBYTECODE="1"),
        )

    def test_invalid_stale_ids_block_all_changes_in_cli(self):
        data = fixture()
        data["nodes"].append(dict(data["nodes"][1], id="practice", color="4"))
        original = json.dumps(data).encode("utf-8")
        for ids, diagnostic in (
            ("n,typo", "unknown node"),
            ("n,g", "not a text node"),
            ("n,practice", "not color 3 or 5"),
        ):
            for options in (("--dry-run",), ()):
                with self.subTest(ids=ids, options=options):
                    # Reset each baseline subtest even when the old CLI writes.
                    for file in self.path.parent.glob("*.backup-*"):
                        file.unlink()
                    self.path.write_bytes(original)
                    result = self.run_color_cli(ids, *options)
                    self.assertEqual(
                        (result.returncode, self.path.read_bytes(), sorted(self.path.parent.iterdir())),
                        (1, original, [self.path]),
                        result.stdout + result.stderr,
                    )
                    self.assertIn(diagnostic, result.stdout)

    def test_stale_id_remains_valid_after_apply_in_cli(self):
        result = self.run_color_cli("n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        after = self.path.read_bytes()
        canvas = json.loads(after)
        self.assertEqual(canvas["nodes"][1]["color"], "5")
        self.assertEqual(canvas["edges"][0]["color"], "5")
        self.assertEqual(len(list(self.path.parent.glob("*.backup-*"))), 1)
        result = self.run_color_cli("n")
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual(self.path.read_bytes(), after)
        self.assertEqual(len(list(self.path.parent.glob("*.backup-*"))), 1)

    def test_failed_replace_preserves_original_and_backup(self):
        with patch.object(safety.os, "replace", side_effect=OSError("injected failure")):
            result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["errors"])
        self.assertEqual(self.path.read_bytes(), self.original)
        backups = list(self.path.parent.glob("*.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_bytes(), self.original)
        self.assertEqual(Path(result["backup"]), backups[0])
        self.assertFalse(list(self.path.parent.glob(".*.repair-*")))
        self.assertFalse(list(self.path.parent.glob("*.repair.lock")))

    def test_write_wrapper_failure_closes_descriptor_and_classifies_backup(self):
        real_mkstemp, real_fdopen = safety.tempfile.mkstemp, safety.os.fdopen
        for fail_at in ("backup", "temporary"):
            with self.subTest(fail_at=fail_at):
                created = {}
                def create(*args, **kwargs):
                    fd, name = real_mkstemp(*args, **kwargs)
                    created[fd] = name
                    return fd, name
                def wrap(fd, mode, *args, **kwargs):
                    if mode == "wb" and fd in created:
                        name = Path(created[fd]).name
                        if (".backup-" in name) == (fail_at == "backup"):
                            raise OSError("injected write wrapper failure")
                    return real_fdopen(fd, mode, *args, **kwargs)
                try:
                    with patch.object(safety.tempfile, "mkstemp", side_effect=create), \
                            patch.object(safety.os, "fdopen", side_effect=wrap):
                        result = fixer.fix_and_verify(self.path)
                    self.assertFalse(result["saved"])
                    self.assertIn("injected write wrapper failure", " ".join(result["errors"]))
                    self.assertEqual(self.path.read_bytes(), self.original)
                    for fd in created:
                        with self.assertRaises(OSError):
                            os.fstat(fd)
                    if fail_at == "backup":
                        self.assertNotIn("backup", result)
                        self.assertEqual(list(self.path.parent.iterdir()), [self.path])
                    else:
                        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)
                        self.assertFalse(list(self.path.parent.glob(".*.repair-*")))
                finally:
                    # Safely release test-owned descriptors even on the old
                    # implementation that leaks them after wrapper failure.
                    for fd in created:
                        try:
                            os.fstat(fd)
                        except OSError:
                            continue
                        os.close(fd)
                    for name in created.values():
                        Path(name).unlink(missing_ok=True)

    def test_backup_sync_failure_leaves_no_misleading_backup(self):
        with patch.object(safety.os, "fsync", side_effect=OSError("backup sync failed")):
            result = fixer.fix_and_verify(self.path)
        self.assertFalse(result["saved"])
        self.assertIn("backup sync failed", " ".join(result["errors"]))
        self.assertNotIn("backup", result)
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(list(self.path.parent.iterdir()), [self.path])

    def test_incomplete_backup_cleanup_failure_reports_path_not_recovery_copy(self):
        unlink = safety.os.unlink
        def fail_backup(path, *args, **kwargs):
            if ".backup-" in Path(path).name:
                raise OSError("backup cleanup blocked")
            return unlink(path, *args, **kwargs)
        with patch.object(safety.os, "fsync", side_effect=OSError("backup sync failed")), \
                patch.object(safety.os, "unlink", side_effect=fail_backup):
            result = fixer.fix_and_verify(self.path)
        self.assertFalse(result["saved"])
        self.assertNotIn("backup", result)
        self.assertEqual(self.path.read_bytes(), self.original)
        backups = list(self.path.parent.glob("*.backup-*"))
        self.assertEqual(len(backups), 1)
        self.assertFalse(list(self.path.parent.glob("*.repair.lock")))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(fixer.print_report(result), 1)
        self.assertIn("backup sync failed", output.getvalue())
        self.assertIn("incomplete backup cleanup failed", output.getvalue())
        self.assertIn(str(backups[0]), output.getvalue())
        self.assertNotIn("Original-byte backup:", output.getvalue())

    def test_temp_cleanup_failure_does_not_hide_replace_error_or_skip_unlock(self):
        unlink = safety.os.unlink
        def fail_temp(path, *args, **kwargs):
            if ".repair-" in Path(path).name:
                raise OSError("temp delete denied")
            return unlink(path, *args, **kwargs)
        with patch.object(safety.os, "replace", side_effect=OSError("replace denied")), \
                patch.object(safety.os, "unlink", side_effect=fail_temp):
            result = fixer.fix_and_verify(self.path)
        self.assertFalse(result["saved"])
        self.assertIn("replace denied", " ".join(result["errors"]))
        self.assertIn("temporary file cleanup failed", " ".join(result["errors"]))
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)
        self.assertEqual(len(list(self.path.parent.glob(".*.repair-*"))), 1)
        self.assertFalse(list(self.path.parent.glob("*.repair.lock")))

    def test_lock_cleanup_failure_after_replace_reports_saved_and_backup(self):
        unlink = safety.os.unlink
        lock = self.path.with_name(self.path.name + ".repair.lock")
        def fail_lock(path, *args, **kwargs):
            if Path(path) == lock:
                raise OSError("lock delete denied")
            return unlink(path, *args, **kwargs)
        with patch.object(safety.os, "unlink", side_effect=fail_lock):
            result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["saved"])
        self.assertIn("repair lock cleanup failed", " ".join(result["errors"]))
        self.assertEqual(Path(result["backup"]).read_bytes(), self.original)
        self.assertEqual(json.loads(self.path.read_bytes())["nodes"][0]["color"], "4")
        self.assertTrue(lock.exists())
        self.assertFalse(list(self.path.parent.glob(".*.repair-*")))
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.assertEqual(fixer.print_report(result), 1)
        self.assertIn("SAVED:", output.getvalue())
        self.assertIn("Original-byte backup:", output.getvalue())
        self.assertIn("ERROR:", output.getvalue())

    def test_concurrent_change_before_final_check_is_preserved(self):
        changed = b'{"nodes":[],"edges":[]}\n'
        original_check = safety.assert_unchanged
        count = 0
        def concurrent(path, raw, st):
            nonlocal count
            count += 1
            if count == 2:
                self.path.write_bytes(changed)
            original_check(path, raw, st)
        with patch.object(safety, "assert_unchanged", side_effect=concurrent):
            result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["errors"])
        self.assertEqual(self.path.read_bytes(), changed)

    def test_replacement_between_lstat_and_open_is_rejected(self):
        replacement = self.path.with_name("replacement.canvas")
        replacement.write_bytes(self.original)
        original_open = os.open
        def swapped(path, *args, **kwargs):
            if path == self.path:
                os.replace(replacement, self.path)
            return original_open(path, *args, **kwargs)
        with patch.object(safety.os, "open", swapped):
            with self.assertRaises(safety.CanvasError):
                safety.snapshot(self.path)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_mutation_between_lstat_and_open_is_rejected(self):
        original_open = os.open
        changed = self.original + b" "
        def mutated(path, *args, **kwargs):
            if path == self.path:
                with path.open("wb") as handle:
                    handle.write(changed)
            return original_open(path, *args, **kwargs)
        with patch.object(safety.os, "open", mutated):
            with self.assertRaises(safety.CanvasError):
                safety.snapshot(self.path)
        self.assertEqual(self.path.read_bytes(), changed)

    @unittest.skipUnless(hasattr(os, 'mkfifo') and hasattr(os, 'O_NONBLOCK'), 'requires POSIX FIFO support')
    def test_fifo_substituted_after_lstat_is_refused_without_writer(self):
        code = """
import os, sys, pathlib
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
import canvas_safety
path = pathlib.Path(sys.argv[2])
original = pathlib.Path.lstat
first = True
def swapped(target, *args, **kwargs):
    global first
    info = original(target, *args, **kwargs)
    if target == path and first:
        first = False
        target.rename(target.with_suffix('.old'))
        os.mkfifo(target)
    return info
with patch.object(pathlib.Path, 'lstat', swapped):
    try:
        canvas_safety.snapshot(path)
    except canvas_safety.CanvasError as exc:
        print(str(exc))
        sys.exit(1)
"""
        proc = subprocess.run([sys.executable, '-B', '-c', code, str(SCRIPTS), str(self.path)],
                              capture_output=True, timeout=5)
        self.assertEqual(proc.returncode, 1, proc.stderr)
        self.assertIn(b'Canvas must be a regular file', proc.stdout)
        self.assertEqual(self.path.with_suffix('.old').read_bytes(), self.original)
        self.assertFalse(list(self.path.parent.glob('*.backup-*')))
        self.assertFalse(list(self.path.parent.glob('*.repair.lock')))

    def test_reparse_point_metadata_refused_before_open(self):
        info = SimpleNamespace(st_mode=self.path.stat().st_mode,
                               st_file_attributes=0x400, st_size=len(self.original))
        with patch.object(safety.stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0x400, create=True), \
                patch.object(Path, 'lstat', return_value=info), \
                patch.object(safety.os, 'open') as opened:
            with self.assertRaisesRegex(safety.CanvasError, 'reparse-point'):
                safety.snapshot(self.path)
            opened.assert_not_called()
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_failed_descriptor_wrapper_closes_opened_file(self):
        original_close = os.close
        closed = []
        def tracked(fd):
            closed.append(fd)
            return original_close(fd)
        with patch.object(safety.os, 'fdopen', side_effect=OSError('wrapper failed')), \
                patch.object(safety.os, 'close', side_effect=tracked):
            with self.assertRaisesRegex(OSError, 'wrapper failed'):
                safety.snapshot(self.path)
        self.assertEqual(len(closed), 1)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_path_replacement_after_read_is_rejected(self):
        replacement = self.path.with_name("replacement.canvas")
        replacement.write_bytes(self.original)
        original_lstat = Path.lstat
        calls = 0
        def replaced(path, *args, **kwargs):
            nonlocal calls
            if path == self.path:
                calls += 1
                if calls == 2:
                    os.replace(replacement, self.path)
            return original_lstat(path, *args, **kwargs)
        with patch.object(Path, "lstat", replaced):
            with self.assertRaises(safety.CanvasError):
                safety.snapshot(self.path)
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_path_file_fingerprint_handles_windows_ctime(self):
        a = SimpleNamespace(st_dev=1, st_ino=2, st_size=3, st_mtime_ns=4, st_ctime_ns=5)
        b = SimpleNamespace(st_dev=1, st_ino=2, st_size=3, st_mtime_ns=4, st_ctime_ns=6)
        with patch.object(safety.os, "name", "nt"):
            self.assertEqual(safety.path_file_fingerprint(a), safety.path_file_fingerprint(b))
        with patch.object(safety.os, "name", "posix"):
            self.assertNotEqual(safety.path_file_fingerprint(a), safety.path_file_fingerprint(b))
        self.assertNotEqual(safety.fingerprint(a), safety.fingerprint(b))
        for field in ("st_dev", "st_ino", "st_size", "st_mtime_ns"):
            changed = SimpleNamespace(**vars(a))
            setattr(changed, field, getattr(changed, field) + 1)
            for platform in ("nt", "posix"):
                with patch.object(safety.os, "name", platform):
                    self.assertNotEqual(safety.path_file_fingerprint(a),
                                        safety.path_file_fingerprint(changed))

    def test_existing_lock_blocks_write(self):
        lock = self.path.with_name(self.path.name + ".repair.lock")
        lock.write_text("another writer")
        result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["errors"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(lock.read_text(encoding='utf-8'), "another writer")

    @unittest.skipUnless(hasattr(os, "symlink"), "symlinks unsupported")
    def test_symlink_is_rejected(self):
        link = self.path.parent / "link.canvas"
        try:
            link.symlink_to(self.path)
        except OSError:
            self.skipTest("symlink privilege unavailable")
        result = fixer.fix_and_verify(link)
        self.assertTrue(result["errors"])
        self.assertEqual(self.path.read_bytes(), self.original)

    def test_backup_failure_preserves_original(self):
        with patch.object(safety.tempfile, "mkstemp", side_effect=OSError("disk full")):
            result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["errors"])
        self.assertEqual(self.path.read_bytes(), self.original)
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    @unittest.skipIf(os.name == 'nt', 'POSIX permission bits are not supported on Windows')
    def test_mode_is_preserved(self):
        self.path.chmod(0o640)
        result = fixer.fix_and_verify(self.path)
        self.assertTrue(result["saved"])
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)

    def test_vault_working_directory_does_not_replace_explicit_selection(self):
        vault = Path(self.tmp.name)
        canvas = vault / "99 System" / "Knowledge Canvas.canvas"
        canvas.parent.mkdir()
        original = b'{"nodes":[],"edges":[]}\n'
        canvas.write_bytes(original)
        env = os.environ.copy()
        env.pop("OBSIDIAN_VAULT_PATH", None)
        for script in ("fix-canvas-colors.py", "verify-canvas-colors.py"):
            with self.subTest(script=script):
                args = [sys.executable, str(SCRIPTS / script)]
                options = dict(cwd=vault, capture_output=True, text=True)
                result = run_test_process(args, env=env, **options)
                self.assertEqual(result.returncode, 1)
                self.assertIn("Pass a canvas path", result.stderr)
                self.assertNotIn("Traceback", result.stderr)
                for invocation, selected_env in (
                    (args + [str(canvas)], env),
                    (args, dict(env, OBSIDIAN_VAULT_PATH=str(vault))),
                ):
                    result = run_test_process(invocation, env=selected_env, **options)
                    self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
                self.assertEqual(canvas.read_bytes(), original)


if __name__ == "__main__":
    unittest.main()
