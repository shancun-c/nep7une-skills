"""Synthetic contract tests only: no MarkItDown or Gitleaks is executed."""

import hashlib
import importlib.util
import io
import json
from pathlib import Path
import os
import stat
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import patch
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "optional_acceptance", ROOT / "tools/optional_workflow_acceptance.py")
ACCEPTANCE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(ACCEPTANCE)


def markdown():
    return ("\n\n".join(ACCEPTANCE.REQUIRED_TEXT) + "\n\n"
            "| Year | Revenue | Unit |\n| --- | --- | --- |\n"
            "| 2025 | 12.50 | USD million |\n| 2026 | 13.75 | USD million |\n").encode("utf-8")


def finding():
    return {"RuleID": ACCEPTANCE.RULE_ID, "File": "canary.txt",
            "StartLine": 2, "EndLine": 2, "Secret": "REDACTED", "Match": "REDACTED"}


def check(value, returncode=10, case="canary", **kwargs):
    return ACCEPTANCE.check_gitleaks(json.dumps(value).encode("utf-8"),
                                    returncode=returncode, case=case, **kwargs)


class OptionalWorkflowAcceptanceTests(unittest.TestCase):
    def assert_pass(self, result):
        self.assertEqual(result["status"], "synthetic_contract_passed")
        self.assertEqual(result["tool_execution"], "not_verified")
        self.assertEqual(result["network_isolation"], "not_verified")
        self.assertEqual(result["real_data_readiness"], "not_verified")

    def assert_unverified(self, result):
        self.assertEqual(result["status"], "not_verified")

    def test_markdown_preserves_text_and_table(self):
        self.assert_pass(ACCEPTANCE.check_markdown(markdown()))

    def test_markdown_table_requires_actual_markdown_line_endings(self):
        prose, table = markdown().decode("utf-8").split("| Year", 1)
        # Python splitlines also accepts these characters, but none is a
        # Markdown line ending. A visually wrapped single line is not a table.
        for separator in ("\v", "\f", "\x1c", "\x85", "\u2028", "\u2029"):
            content = (prose + ("| Year" + table).replace("\n", separator)).encode("utf-8")
            with self.subTest(separator=repr(separator)):
                self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                                 "table_requires_review")
        for separator in ("\n", "\r\n", "\r"):
            with self.subTest(separator=repr(separator)):
                self.assert_pass(ACCEPTANCE.check_markdown(
                    markdown().decode("utf-8").replace("\n", separator).encode("utf-8")))

    def test_verbatim_markdown_dumps_do_not_count_as_conversion(self):
        for content in (
            b"```markdown\n" + markdown() + b"```\n",
            b"~~~md\n" + markdown() + b"~~~\n",
            b"   ````markdown\n```\n" + markdown() + b"   ````\n",
            b"```markdown\n" + markdown(),
            b"~~~markdown\n```\n" + markdown() + b"~~~\n",
            b"~~~markdown\n~~~ not a closer\n" + markdown() + b"~~~\n",
        ):
            with self.subTest(content=content[:32]):
                self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_fenced_table_cannot_satisfy_prose_only_output(self):
        prose, table = markdown().split(b"| Year", 1)
        content = prose + b"~~~markdown\n| Year" + table + b"~~~\n"
        self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                         "table_requires_review")

    def test_indented_code_table_does_not_count_as_rendered_table(self):
        prose, table = markdown().split(b"| Year", 1)
        for indent in (b"    ", b"\t", b"   \t"):
            content = prose + b"\n".join(
                indent + line if line else line
                for line in (b"| Year" + table).split(b"\n"))
            with self.subTest(indent=indent):
                self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                                 "table_requires_review")
        # Up to three spaces still permit a top-level Markdown table.
        for indent in (b"", b" ", b"   "):
            content = prose + b"\n".join(
                indent + line if line else line
                for line in (b"| Year" + table).split(b"\n"))
            with self.subTest(indent=indent):
                self.assert_pass(ACCEPTANCE.check_markdown(content))

    def test_fenced_source_text_cannot_satisfy_table_only_output(self):
        prose, table = markdown().split(b"| Year", 1)
        content = b"```markdown\n" + prose + b"```\n\n| Year" + table
        self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                         "missing_source_text")

    def test_unrelated_code_blocks_do_not_invalidate_visible_conversion(self):
        content = (b"~~~text\n" + markdown() + b"~~~\n\n" + markdown()
                   + b"\n\n```text\nexample\n```\n")
        self.assert_pass(ACCEPTANCE.check_markdown(content))

    def test_indented_prose_in_visible_list_is_not_blanket_discarded(self):
        prose, table = markdown().split(b"| Year", 1)
        visible_prose = b"1. Summary\n" + b"\n".join(
            b"    " + line if line else line for line in prose.split(b"\n"))
        self.assert_pass(ACCEPTANCE.check_markdown(visible_prose + b"| Year" + table))

    def test_comment_blocks_cannot_supply_source_text_or_table(self):
        prose, table = markdown().split(b"| Year", 1)
        for content in (
            b"<!--\n" + markdown() + b"-->\n",
            b"   <!--\n" + markdown(),
            prose + b"<!--\n| Year" + table + b"-->\n",
            b"<!--\n" + prose + b"-->\n\n| Year" + table,
        ):
            with self.subTest(content=content[:40]):
                self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_inline_html_comments_cannot_supply_hidden_fixture_markers(self):
        marker = ACCEPTANCE.REQUIRED_TEXT[0].encode("utf-8")
        for hidden in (
            b"Visible prose <!-- " + marker + b" -->",
            b"Visible prose <!--\n" + marker + b"\n-->",
            b"Visible prose <!-- first --> <!--\n" + marker + b"\n-->",
            b"Visible prose <!-- first\n--> <!--\n" + marker + b"\n-->",
        ):
            with self.subTest(hidden=hidden):
                content = markdown().replace(marker, hidden)
                self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                                 "missing_source_text")
        # Unrelated comments on separate prose lines do not invalidate
        # otherwise visible fixture evidence.
        self.assert_pass(ACCEPTANCE.check_markdown(
            b"Visible prose <!-- ignored -->\n\n" + markdown()))
        self.assert_pass(ACCEPTANCE.check_markdown(
            b"Visible prose <!-- ignored\n" + markdown() + b"-->\n" + markdown()))

    def test_comment_and_fence_markers_do_not_escape_each_other(self):
        for content in (
            b"<!--\n```\n-->\n" + markdown(),
            b"```text\n<!--\n```\n" + markdown(),
            b"<!-- ignored -->\n\n" + markdown(),
        ):
            with self.subTest(content=content[:40]):
                self.assert_pass(ACCEPTANCE.check_markdown(content))
        content = b"<!--\n```\n" + markdown() + b"```\n-->\n"
        self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_comment_gap_does_not_join_table_rows(self):
        content = markdown().replace(b"| 2026", b"<!-- hidden gap -->\n| 2026")
        self.assertEqual(ACCEPTANCE.check_markdown(content)["reason"],
                         "table_requires_review")

    def test_missing_unicode_source_text(self):
        self.assert_unverified(ACCEPTANCE.check_markdown(markdown().replace(
            ACCEPTANCE.REQUIRED_TEXT[1].encode("utf-8"), b"")))

    def test_table_row_value_swap_requires_review(self):
        content = markdown().replace(b"2025 | 12.50", b"2025 | 13.75").replace(
            b"2026 | 13.75", b"2026 | 12.50")
        self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_missing_units_and_flattened_table_require_review(self):
        for content in (markdown().replace(b"USD million", b"USD"),
                        markdown().replace(b"|", b" ")):
            self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_duplicate_or_extended_tables_require_review(self):
        for content in (markdown() + markdown(), markdown() + b"| 2027 | 42 | USD million |\n",
                        markdown() + b"\n| Year | Revenue | Unit |\n"):
            self.assert_unverified(ACCEPTANCE.check_markdown(content))

    def test_payload_encoding_and_size_limits(self):
        for content in (b"\xff", b"\x00", b"x" * (ACCEPTANCE.MAX_BYTES + 1), "not bytes"):
            self.assert_unverified(ACCEPTANCE.check_markdown(content))
            self.assert_unverified(ACCEPTANCE.check_gitleaks(content, returncode=0, case="clean"))

    def test_clean_report_contract(self):
        self.assert_pass(check([], returncode=0, case="clean"))

    def test_redacted_canary_contract(self):
        self.assert_pass(check([finding()]))

    def test_error_exit_codes_never_pass(self):
        for code in (1, 2, 126, -9, True, "0"):
            self.assert_unverified(check([], returncode=code, case="clean"))

    def test_exit_and_finding_must_agree(self):
        for report, code, case in (([], 10, "canary"), ([finding()], 0, "canary"),
                                    ([finding()], 0, "clean"), ([], 10, "clean")):
            self.assert_unverified(check(report, returncode=code, case=case))

    def test_unredacted_canary_anywhere_rejected(self):
        for field in ("Secret", "Match", "Description", "Message", "Email", "extra"):
            record = finding()
            record[field] = ACCEPTANCE.CANARY
            result = check([record])
            self.assertEqual(result["reason"], "unredacted_synthetic_canary")
            self.assertNotIn(ACCEPTANCE.CANARY, json.dumps(result))

    def test_json_escaped_canary_rejected(self):
        text = json.dumps([dict(finding(), Description=ACCEPTANCE.CANARY)])
        escaped = "".join("\\u%04x" % ord(c) for c in ACCEPTANCE.CANARY)
        text = text.replace(ACCEPTANCE.CANARY, escaped)
        result = ACCEPTANCE.check_gitleaks(text.encode(), returncode=10, case="canary")
        self.assertEqual(result["reason"], "unredacted_synthetic_canary")

    def test_wrong_rule_file_or_lines_rejected(self):
        for field, value in (("RuleID", "unknown"), ("File", "../other.txt"),
                             ("StartLine", True), ("EndLine", "2"), ("EndLine", 3)):
            self.assert_unverified(check([dict(finding(), **{field: value})]))

    def test_exact_external_file_label_can_be_selected_but_never_echoed(self):
        label = "C:\\private-synthetic-folder\\canary.txt"
        result = check([dict(finding(), File=label)], expected_file=label)
        self.assert_pass(result)
        self.assertNotIn(label, json.dumps(result))

    def test_partial_redaction_and_fragment_rejected(self):
        for value in (dict(finding(), Secret="..."), dict(finding(), Match="token=REDACTED"),
                      dict(finding(), Fragment={"Raw": "unreviewed source"})):
            self.assert_unverified(check([value]))

    def test_unknown_metadata_is_not_echoed(self):
        value = dict(finding(), Author="DO_NOT_ECHO", Message="DO_NOT_ECHO",
                     Email="DO_NOT_ECHO", extra={"raw": "DO_NOT_ECHO"})
        result = check([value])
        self.assert_pass(result)
        self.assertNotIn("DO_NOT_ECHO", json.dumps(result))

    def test_duplicate_keys_nonfinite_and_malformed_reports_rejected(self):
        for payload in (b'[{"Secret":"raw","Secret":"REDACTED"}]', b'[NaN]',
                        b'[{"Entropy":Infinity}]', b'not json', b'null', b'{}', b'[1]'):
            self.assert_unverified(ACCEPTANCE.check_gitleaks(payload, returncode=10, case="canary"))

    def test_escaped_unpaired_surrogates_are_not_valid_report_text(self):
        for metadata in ({"extra": "\ud800"}, {"extra": {"\udfff": "value"}},
                         {"extra": ["\udfff"]}):
            with self.subTest(metadata=metadata):
                payload = json.dumps([dict(finding(), **metadata)]).encode("utf-8")
                result = ACCEPTANCE.check_gitleaks(payload, returncode=10, case="canary")
                self.assertEqual(result["reason"], "invalid_report")
        # Paired escapes must decode to an ordinary Unicode scalar, not be
        # rejected just because the JSON serializer emitted surrogate escapes.
        payload = json.dumps([dict(finding(), extra="😀")]).encode("utf-8")
        self.assert_pass(ACCEPTANCE.check_gitleaks(payload, returncode=10, case="canary"))

    def test_overflow_numbers_cannot_hide_in_otherwise_valid_report(self):
        for value in ("1e999", "-1e999", "9" * 200):
            payload = json.dumps([dict(finding(), Entropy="REPLACE_NUMBER")]).replace(
                '"REPLACE_NUMBER"', value).encode()
            self.assert_unverified(ACCEPTANCE.check_gitleaks(payload, returncode=10, case="canary"))

    def test_too_many_and_deep_findings_rejected(self):
        self.assert_unverified(check([finding()] * 101))
        deep = b"[" * 2000 + b"0" + b"]" * 2000
        self.assert_unverified(ACCEPTANCE.check_gitleaks(deep, returncode=10, case="canary"))

    def test_docx_is_deterministic_and_contains_the_expected_evidence(self):
        payload = ACCEPTANCE.synthetic_docx()
        self.assertEqual(payload, ACCEPTANCE.synthetic_docx())
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            self.assertIsNone(archive.testzip())
            document = ET.fromstring(archive.read("word/document.xml"))
            ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
            text = "\n".join(element.text or "" for element in document.findall(".//w:t", ns))
            for expected in ACCEPTANCE.REQUIRED_TEXT:
                self.assertIn(expected, text)
            rows = [["".join(cell.itertext()) for cell in row.findall("w:tc", ns)]
                    for row in document.findall(".//w:tr", ns)]
            self.assertEqual(rows, ACCEPTANCE.EXPECTED_ROWS)

    def test_fixture_manifest_matches_exact_bytes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "bundle"
            result = ACCEPTANCE.write_fixture_bundle(root)
            self.assertEqual(result["tool_execution"], "not_run")
            for name, metadata in result["files"].items():
                content = (root / name).read_bytes()
                self.assertEqual(metadata["bytes"], len(content))
                self.assertEqual(metadata["sha256"], hashlib.sha256(content).hexdigest())
            self.assertNotIn(ACCEPTANCE.CANARY.encode(), (root / "clean/clean.txt").read_bytes())
            self.assertIn(ACCEPTANCE.CANARY.encode(), (root / "canary/canary.txt").read_bytes())
            self.assertEqual(json.loads((root / "manifest.json").read_text()), result)

    def test_existing_output_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "existing"
            root.mkdir()
            sentinel = root / "keep.txt"
            sentinel.write_bytes(b"preserve")
            with self.assertRaises(FileExistsError):
                ACCEPTANCE.write_fixture_bundle(root)
            self.assertEqual(sentinel.read_bytes(), b"preserve")
            self.assertEqual(list(root.iterdir()), [sentinel])

    def test_symlink_parent_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target, link = root / "target", root / "link"
            target.mkdir()
            try:
                link.symlink_to(target, target_is_directory=True)
            except OSError as exc:
                if getattr(exc, "winerror", None) == 1314:
                    self.skipTest("Windows symlink creation privilege unavailable")
                raise
            with self.assertRaises(ValueError):
                ACCEPTANCE.write_fixture_bundle(link / "bundle")
            self.assertFalse((target / "bundle").exists())

    def test_reparse_parent_refused_before_descendant_inspection(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            alias = base / "alias"
            alias.mkdir()
            root = alias / "bundle"
            original = Path.lstat
            def checked(path):
                self.assertNotEqual(path, root, "must not inspect descendant of reparse point")
                value = original(path)
                if path == alias:
                    return SimpleNamespace(st_mode=stat.S_IFDIR, st_file_attributes=0x400)
                return value
            with patch.object(Path, "lstat", checked):
                with self.assertRaisesRegex(ValueError, "reparse"):
                    ACCEPTANCE.write_fixture_bundle(root)
            self.assertEqual(list(alias.iterdir()), [])

    @unittest.skipUnless(os.name == "nt", "Windows junction semantics")
    def test_native_junction_cli_refused_without_writing_target(self):
        import _winapi
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            target, alias = base / "target", base / "alias"
            target.mkdir()
            _winapi.CreateJunction(str(target), str(alias))
            try:
                result = subprocess.run(
                    [sys.executable, *(['-O'] * sys.flags.optimize),
                     str(ROOT / "tools/optional_workflow_acceptance.py"),
                     "--write-fixtures", str(alias / "bundle")],
                    capture_output=True, timeout=20)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertEqual(list(target.iterdir()), [])
            finally:
                # Remove the disposable junction itself, not the referent.
                os.rmdir(alias)


if __name__ == "__main__":
    unittest.main()
