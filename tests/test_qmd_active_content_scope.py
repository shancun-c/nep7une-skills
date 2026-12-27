import sqlite3
from contextlib import closing
from pathlib import Path
import tempfile
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import qmd_generation as g
from tools import qmd_index_experiment as q


class ActiveContentScopeTests(unittest.TestCase):
    def test_active_document_without_content_never_disappears_from_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            source, stage = root / 'source', root / 'stage'
            source.mkdir()
            stage.mkdir()
            for path in (source, stage):
                (path / 'a.md').write_bytes(b'keyword')
            index = root / 'index.sqlite'
            with closing(sqlite3.connect(index)) as db, db:
                db.executescript("""
                    CREATE TABLE documents(id INTEGER, collection, path, title, hash, active);
                    CREATE TABLE content(hash PRIMARY KEY, doc);
                    CREATE VIRTUAL TABLE documents_fts USING fts5(filepath,title,body);
                    INSERT INTO content VALUES ('h', 'keyword');
                    INSERT INTO documents VALUES (1,'test','a.md','a','h',1);
                    INSERT INTO documents_fts(rowid,filepath,title,body) VALUES (1,'test/a.md','a','keyword');
                    INSERT INTO documents VALUES (2,'test','extra.md','extra','missing',0);
                """)
            manifest = dict(root=str(source), staging_root=str(stage), collection='test',
                            sources={'a.md': q._hash('keyword')})
            def verify():
                manifest['index'] = q.index_identity(index)
                with patch.object(g, '_normalize_rows', return_value=['test/a.md', 'a', 'keyword']):
                    g.verify_fts(manifest, 'unused')
            with closing(sqlite3.connect(index)) as db:
                q.inspect_content_scope(db, {'a.md': 'keyword'}, 'test')
            verify()  # Inactive orphan does not affect active-only scope.
            for path in ('extra.md', 'a.md'):
                with self.subTest(path=path):
                    with closing(sqlite3.connect(index)) as db, db:
                        db.execute('UPDATE documents SET active=1,path=? WHERE id=2', (path,))
                    with self.subTest(check='content'), closing(sqlite3.connect(index)) as db:
                        with self.assertRaisesRegex(ValueError, 'active document missing content'):
                            q.inspect_content_scope(db, {'a.md': 'keyword'}, 'test')
                    with self.subTest(check='FTS'):
                        with self.assertRaisesRegex(ValueError, 'active document missing content'):
                            verify()
