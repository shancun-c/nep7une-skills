"""The integrity command must target a real FTS5 table, not stored row facsimiles."""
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


class FtsSchemaTests(unittest.TestCase):
    def test_ordinary_table_cannot_supply_fts_integrity_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, stage = root / 'source', root / 'stage'
            for directory in (source, stage):
                directory.mkdir()
                (directory / 'a.md').write_bytes(b'keyword')
            for real in (True, False):
                with self.subTest(real=real):
                    index = root / ('real.sqlite' if real else 'ordinary.sqlite')
                    with closing(sqlite3.connect(index)) as db, db:
                        db.executescript("""
                            CREATE TABLE documents(id INTEGER, collection, path, title, hash, active);
                            CREATE TABLE content(hash PRIMARY KEY, doc);
                            INSERT INTO content VALUES ('h', 'keyword');
                            INSERT INTO documents VALUES (1,'test','a.md','a','h',1);
                        """)
                        db.execute('CREATE VIRTUAL TABLE documents_fts USING fts5(filepath,title,body)' if real
                                   else 'CREATE TABLE documents_fts(filepath,title,body,documents_fts,rank)')
                        db.execute("INSERT INTO documents_fts(rowid,filepath,title,body) VALUES (1,'test/a.md','a','keyword')")
                    manifest = dict(root=str(source), staging_root=str(stage), collection='test',
                                    sources={'a.md': q._hash('keyword')}, index=q.index_identity(index))
                    with patch.object(g, '_normalize_rows', return_value=['test/a.md', 'a', 'keyword']) as normalize:
                        if real:
                            g.verify_fts(manifest, 'unused')
                        else:
                            # On the ordinary table, the integrity command is
                            # just an INSERT of text; it cannot inspect an index.
                            with self.assertRaisesRegex(ValueError, 'FTS5 virtual table'):
                                g.verify_fts(manifest, 'unused')
                            normalize.assert_not_called()
