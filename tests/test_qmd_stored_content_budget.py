"""Actual SQLite rows exercise the content-table budget in both verification paths."""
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


class StoredContentBudgetTests(unittest.TestCase):
    def test_fts_attestation_does_not_accept_content_beyond_build_budget(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, stage = root / 'source', root / 'stage'
            for directory in (source, stage):
                directory.mkdir()
                (directory / 'a.md').write_bytes(b'keyword')
            index = root / 'index.sqlite'
            with closing(sqlite3.connect(index)) as db, db:
                db.executescript("""
                    CREATE TABLE documents(id INTEGER, collection, path, title, hash, active);
                    CREATE TABLE content(hash PRIMARY KEY, doc);
                    CREATE VIRTUAL TABLE documents_fts USING fts5(filepath,title,body);
                    INSERT INTO content VALUES ('h', 'keyword');
                    INSERT INTO documents VALUES (1,'test','a.md','a','h',1);
                    INSERT INTO documents_fts(rowid,filepath,title,body) VALUES (1,'test/a.md','a','keyword');
                """)
                # Distinct hash keys can duplicate identical content. Set-based
                # comparison alone cannot establish the stored-row count.
                db.executemany('INSERT INTO content VALUES (?,?)',
                               [(f'alias{i}', 'keyword') for i in range(q.BUILD_MAX_DOCUMENTS - 1)])
            manifest = dict(root=str(source), staging_root=str(stage), collection='test',
                            sources={'a.md': q._hash('keyword')})
            def inspect():
                with closing(sqlite3.connect(index)) as db:
                    q.inspect_content_scope(db, {'a.md': 'keyword'}, 'test')
            def verify():
                manifest['index'] = q.index_identity(index)
                g.verify_fts(manifest, 'unused')
            with patch.object(g, '_normalize_rows', return_value=['test/a.md', 'a', 'keyword']):
                inspect()
                verify()  # Exact limit remains supported.
            with closing(sqlite3.connect(index)) as db, db:
                db.execute('INSERT INTO content VALUES (?,?)', ('over-budget', 'keyword'))
            with self.assertRaisesRegex(ValueError, 'stored content budget'):
                inspect()
            with patch.object(g, '_normalize_rows', return_value=['test/a.md', 'a', 'keyword']) as normalize:
                with self.assertRaisesRegex(ValueError, 'stored content budget'):
                    verify()
                normalize.assert_not_called()
