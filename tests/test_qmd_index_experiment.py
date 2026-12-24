import importlib.util
import json
from pathlib import Path
import sys
import tempfile
import unittest
import sqlite3
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).parents[1]/'tools'))
import qmd_index_experiment as m

class IndexEvidenceTests(unittest.TestCase):
    def test_requires_explicit_synthetic_scope(self):
        with self.assertRaises(ValueError):
            m.build_synthetic(root='unused',files=[],collection='x',command='unused',state_dir='unused')
    def test_manifest_never_enables_and_detects_replacement(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Path(tmp);source=r/'source';stage=r/'stage';source.mkdir();stage.mkdir()
            for d in [source,stage]:(d/'a.md').write_text('中文',encoding='utf-8')
            for f in ['index','config','exe']:(r/f).write_bytes(b'fixture')
            manifest={'status':'content-verified-experimental-NOT-search-ready','root':str(source),'staging_root':str(stage),'sources':{'a.md':m._hash('中文')},'index':m.identity(r/'index'),'config':m.identity(r/'config'),'executable':m.identity(r/'exe')}
            p=r/'manifest.json';p.write_text(json.dumps(manifest),encoding='utf-8')
            self.assertIs(m.verify_unchanged(p),False)
            (r/'index').unlink();(r/'index').write_bytes(b'fixture')
            with self.assertRaises(ValueError):m.verify_unchanged(p)
    def test_detects_config_and_source_changes(self):
        with tempfile.TemporaryDirectory() as tmp:
            r=Path(tmp);(r/'data').write_bytes(b'original');stamp=m.identity(r/'data')
            (r/'data').write_bytes(b'changed');self.assertNotEqual(stamp,m.identity(r/'data'))
    def test_successful_index_command_cannot_hide_coverage_mismatch(self):
        fixtures = {'top.md': 'CM2705 示例', 'nested/other.md': 'CM2706 示例'}
        scenarios = (
            ('complete', [('synthetic', name, body) for name, body in fixtures.items()], None),
            ('omitted', [('synthetic', 'top.md', fixtures['top.md'])],
             'missing=1, unexpected=0, changed=0, duplicate=0'),
            ('wrong-path', [('synthetic', 'top.md', fixtures['top.md']),
                            ('synthetic', 'wrong.md', fixtures['nested/other.md'])],
             'missing=1, unexpected=1, changed=0, duplicate=0'),
            ('wrong-collection', [('synthetic', 'top.md', fixtures['top.md']),
                                  ('other', 'nested/other.md', fixtures['nested/other.md'])],
             'missing=1, unexpected=1, changed=0, duplicate=0'),
            ('changed-body', [('synthetic', 'top.md', 'not the authorized text'),
                              ('synthetic', 'nested/other.md', fixtures['nested/other.md'])],
             'missing=0, unexpected=0, changed=1, duplicate=0'),
            ('duplicate', [('synthetic', name, body) for name, body in fixtures.items()] +
                          [('synthetic', 'top.md', fixtures['top.md'])],
             'missing=0, unexpected=0, changed=0, duplicate=1'),
        )
        for label, documents, diagnostic in scenarios:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                workspace = Path(tmp)
                root, state = workspace / 'notes', workspace / 'state'
                root.mkdir()
                state.mkdir()
                command = workspace / 'qmd-fixture'
                command.write_bytes(b'not executable; subprocess is mocked')
                for name, body in fixtures.items():
                    path = root / name
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(body, encoding='utf-8')
                (root / 'excluded.md').write_text('outside the explicit scope', encoding='utf-8')

                def simulated_qmd(argv, *, env, cwd, timeout=None):
                    if argv[1:] == ['--version']:
                        return SimpleNamespace(stdout='qmd 2.8.3 (facd35e)')
                    self.assertEqual(argv[1:3], ['collection', 'add'])
                    self.assertEqual(argv[-2:], ['--name', 'synthetic'])
                    stage = Path(argv[3])
                    self.assertEqual(sorted(p.relative_to(stage).as_posix()
                                            for p in stage.rglob('*.md')), sorted(fixtures))
                    (Path(env['QMD_CONFIG_DIR']) / 'index.yml').write_text(
                        'synthetic fixture', encoding='utf-8')
                    with closing(sqlite3.connect(env['INDEX_PATH'])) as db, db:
                        db.executescript("""
                            CREATE TABLE store_collections(name, path, pattern, update_command);
                            CREATE TABLE documents(collection, path, hash, active);
                            CREATE TABLE content(hash PRIMARY KEY, doc);
                            CREATE TABLE documents_fts(filepath);
                        """)
                        db.execute('INSERT INTO store_collections VALUES (?, ?, ?, NULL)',
                                   ('synthetic', str(stage), '**/*.md'))
                        for col, name, body in documents:
                            digest = m._hash(body)
                            db.execute('INSERT OR IGNORE INTO content VALUES (?, ?)', (digest, body))
                            db.execute('INSERT INTO documents VALUES (?, ?, ?, 1)',
                                       (col, name, digest))
                            db.execute('INSERT INTO documents_fts VALUES (?)', (col + '/' + name,))
                    return SimpleNamespace(stdout='')

                args = dict(root=root, files=list(fixtures), collection='synthetic',
                            command=command, state_dir=state, synthetic_data_confirmed=True)
                with patch.object(m, '_bounded_run', side_effect=simulated_qmd):
                    if diagnostic is None:
                        manifest = m.build_synthetic(**args)
                        self.assertEqual(set(json.loads(manifest.read_text(encoding='utf-8'))
                                             ['sources']), set(fixtures))
                    else:
                        with self.assertRaisesRegex(ValueError, diagnostic) as error:
                            m.build_synthetic(**args)
                        self.assertNotIn('top.md', str(error.exception))
                        self.assertNotIn('not the authorized text', str(error.exception))
                        self.assertEqual(list(state.rglob('manifest.json')), [])

    def test_build_source_budget_refuses_before_staging_or_process(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)/'notes';root.mkdir()
            state=Path(tmp)/'private';state.mkdir()
            command=Path(tmp)/'qmd';command.write_bytes(b'synthetic placeholder')
            files=['a.md','b.md','c.md']
            for name in files:
                (root/name).write_bytes(b'x'*10)
            args=dict(root=root,files=files,collection='synthetic',command=command,
                      state_dir=state,synthetic_data_confirmed=True)
            for key,limit in [('BUILD_MAX_DOCUMENTS',2),('BUILD_MAX_SOURCE_BYTES',41)]:
                with self.subTest(key=key), patch.object(m,key,limit), patch.object(m,'_bounded_run') as run:
                    with self.assertRaisesRegex(ValueError,'budget exceeded'):
                        m.build_synthetic(**args)
                    run.assert_not_called()
                    self.assertEqual(list(state.iterdir()),[])
                    self.assertTrue(all((root/name).read_bytes()==b'x'*10 for name in files))

    def test_join_budget_stops_without_fetchall(self):
        with closing(sqlite3.connect(':memory:')) as db, db:
            db.executescript('CREATE TABLE documents(collection,path,hash,active);CREATE TABLE content(hash,doc);')
            db.execute('INSERT INTO content VALUES (?,?)',('h','body'))
            db.executemany('INSERT INTO documents VALUES (?,?,?,1)',
                           [('synthetic',f'{i}.md','h') for i in range(30)])
            seen=[]
            class Cursor:
                def __init__(self,cursor):
                    self.cursor=cursor
                def __iter__(self):
                    for row in self.cursor:
                        seen.append(row[1])
                        yield row
                def fetchall(self):
                    raise AssertionError('full join materialized')
            class Connection:
                def execute(self,query):
                    return Cursor(db.execute(query))
            with patch.object(m,'BUILD_MAX_DOCUMENTS',2):
                with self.assertRaisesRegex(ValueError,'indexed document budget'):
                    m.inspect_content_scope(Connection(),{'0.md':'body'},'synthetic')
            self.assertEqual(seen,['0.md','1.md','2.md'])

    def test_snapshot_connection_closed_on_success_and_error(self):
        class Tracked(sqlite3.Connection):
            was_closed=False
            def close(self):
                self.was_closed=True
                return super().close()
        with tempfile.TemporaryDirectory() as tmp:
            index=Path(tmp)/'index.sqlite'
            with closing(sqlite3.connect(index)) as db, db:
                db.execute('CREATE TABLE fixture(value TEXT)')
                db.execute("INSERT INTO fixture VALUES ('synthetic')")
            manifest={'index':m.identity(index)}
            connect=sqlite3.connect
            for fail in [False,True]:
                seen=[]
                def tracked(*args,**kwargs):
                    c=connect(*args,**kwargs,factory=Tracked);seen.append(c);return c
                with patch.object(m.sqlite3,'connect',side_effect=tracked):
                    try:
                        with m.checked_index_snapshot(manifest) as snapshot:
                            self.assertEqual(snapshot.execute('SELECT value FROM fixture').fetchone()[0],'synthetic')
                            if fail:raise RuntimeError('injected inspection failure')
                    except RuntimeError:
                        if not fail:raise
                self.assertEqual(len(seen),1)
                self.assertTrue(seen[0].was_closed)
                with self.assertRaises(sqlite3.ProgrammingError):seen[0].execute('SELECT 1')
if __name__=='__main__':unittest.main()
