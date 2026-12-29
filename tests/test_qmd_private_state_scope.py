"""Private state must not overlap a synthetic source root."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import qmd_generation as g
from tools import qmd_index_experiment as q


class PrivateStateScopeTests(unittest.TestCase):
    def test_nested_state_refused_before_verification_or_sealed_copy(self):
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            root = base / "source"
            state = root / "state"
            stage = state / "stage"
            runtime = base / "runtime"
            for directory in (stage, runtime):
                directory.mkdir(parents=True)
            for directory in (root, stage):
                (directory / "a.md").write_bytes(b"keyword")
            command = runtime / "qmd"
            command.write_bytes(b"synthetic executable placeholder")
            config = state / "config.yml"
            config.write_bytes(b"synthetic config")
            index = state / "index.sqlite"
            with closing(sqlite3.connect(index)) as db, db:
                db.executescript("""
                    CREATE TABLE documents(id INTEGER, collection, path, title, hash, active);
                    CREATE TABLE content(hash PRIMARY KEY, doc);
                    CREATE VIRTUAL TABLE documents_fts USING fts5(filepath,title,body);
                    INSERT INTO content VALUES ('h', 'keyword');
                    INSERT INTO documents VALUES (1,'test','a.md','a','h',1);
                    INSERT INTO documents_fts(rowid,filepath,title,body) VALUES (1,'test/a.md','a','keyword');
                """)
            manifest = state / "manifest.json"
            g.atomic_json(manifest, dict(schema=1, generation="abc",
                status="content-verified-experimental-NOT-search-ready",
                root=str(root), staging_root=str(stage), collection="test",
                sources={"a.md": q._hash("keyword")}, index=q.index_identity(index),
                config=q.metadata_identity(config), executable=q.identity(command)))
            with patch.object(g.shutil, "which", return_value=sys.executable), \
                 patch.object(g, "_normalize_rows", return_value=["test/a.md", "a", "keyword"]):
                att = g.attest(manifest, runtime_root=runtime)
                with self.assertRaisesRegex(ValueError, "private state"):
                    g.activate_synthetic(att, state_dir=state, root=root, collection="test")
                # A coherent pointer may be handed to verification without activation.
                g.atomic_json(state / "active-synthetic.json", dict(schema=1,
                    generation="abc", attestation=q.metadata_identity(att),
                    root=str(root), collection="test"))
                with self.subTest(entry="verify_active"):
                    with self.assertRaisesRegex(ValueError, "outside source"):
                        g.verify_active(state_dir=state, root=root, collection="test",
                                        expected_generation="abc")
                with self.subTest(entry="sealed_query"):
                    with patch.object(g, "load_metadata", wraps=g.load_metadata) as load:
                        with self.assertRaisesRegex(ValueError, "outside source"):
                            g.search_sealed_synthetic("keyword", state_dir=state, root=root,
                                collection="test", expected_generation="abc",
                                _runner=lambda *args, **kwargs: self.fail("unexpected query launch"))
                        load.assert_not_called()
                self.assertEqual(list(state.glob("sealed-query-*")), [])
