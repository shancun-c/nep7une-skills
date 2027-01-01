import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import sys
import unittest
from unittest import mock
from types import SimpleNamespace

spec = importlib.util.spec_from_file_location('qmd_keyword', Path(__file__).parents[1] / 'tools/qmd_keyword.py')
m = importlib.util.module_from_spec(spec)
spec.loader.exec_module(m)

class QmdTests(unittest.TestCase):
    def test_python38_containment_preserves_boundaries(self):
        self.assertTrue(m._is_within(self.root, self.root))
        self.assertTrue(m._is_within(self.root / 'a.md', self.root))
        self.assertFalse(m._is_within(self.root.parent, self.root))
        self.assertFalse(m._is_within(self.root.with_name(self.root.name + '-other'), self.root))
        self.assertEqual(m._read(self.root, 'a.md'), '# Synthetic\n关键词 keyword\n')

    def test_public_search_accepts_original_and_canonical_temp_root(self):
        raw_root = Path(self.tmp.name) / 'synthetic'
        expected = m.search('keyword', root=self.root, files=['a.md'])
        self.assertEqual(expected['hits'][0]['line'], 2)
        self.assertEqual(m.search('keyword', root=raw_root, files=['a.md']), expected)

    def test_public_search_owns_source_descriptor_on_wrapper_failure_and_success(self):
        real_open, real_close, real_fdopen = m.os.open, m.os.close, m.os.fdopen
        for fails in (True, False):
            with self.subTest(wrapper_fails=fails):
                descriptors = []
                def track_open(*args, **kwargs):
                    fd = real_open(*args, **kwargs)
                    descriptors.append(fd)
                    return fd
                try:
                    with mock.patch.object(m.os, 'open', side_effect=track_open), \
                            mock.patch.object(m.os, 'close', wraps=real_close) as close, \
                            mock.patch.object(m.os, 'fdopen', side_effect=(
                                OSError('synthetic wrapper failure') if fails else real_fdopen)) as wrap:
                        result = m.search('keyword', root=self.root, files=['a.md'])
                    self.assertEqual(len(descriptors), 1)
                    close.assert_called_once_with(descriptors[0])
                    wrap.assert_called_once_with(descriptors[0], 'rb', closefd=False)
                    with self.assertRaises(OSError):
                        m.os.fstat(descriptors[0])
                    self.assertEqual(result, {
                        'mode': 'literal', 'reason': 'qmd-disabled',
                        'hits': [] if fails else [{'file': 'a.md', 'line': 2,
                                                  'text': '# Synthetic\n关键词 keyword'}],
                        'unavailable': ['a.md'] if fails else [],
                    })
                finally:
                    # Keep the regression safe even against the leaking baseline.
                    for fd in descriptors:
                        try:
                            m.os.fstat(fd)
                        except OSError:
                            continue
                        real_close(fd)

    def test_no_python39_path_api_in_qmd_modules(self):
        import ast
        for name in ['qmd_keyword.py', 'qmd_index_experiment.py', 'qmd_generation.py']:
            source = Path(__file__).parents[1] / 'tools' / name
            tree = ast.parse(source.read_text(encoding='utf-8'))
            self.assertFalse(any(isinstance(node, ast.Attribute) and node.attr == 'is_relative_to'
                                 for node in ast.walk(tree)), name)

    def test_pr_python38_syntax_and_known_api_regressions(self):
        # A focused guard, not a substitute for running the actual 3.8 CI matrix.
        import ast
        root = Path(__file__).parents[1]
        files = ['tools/qmd_keyword.py', 'tools/qmd_index_experiment.py',
                 'tools/qmd_generation.py', 'tests/test_qmd_keyword.py',
                 'tests/test_qmd_index_experiment.py', 'tests/test_qmd_generation.py',
                 'tests/run_qmd_sealed_experiment.py', 'tests/process_helper.py',
                 'tests/test_subprocess_limits.py', 'tests/test_canvas_safety.py',
                 'tests/test_dependencies.py', 'tests/test_git_policy.py',
                 'tests/test_install_safety.py', 'tests/test_python_install_smoke.py']
        forbidden = {'is_relative_to', 'removeprefix', 'removesuffix', 'is_junction'}
        for name in files:
            tree = ast.parse((root / name).read_text(encoding='utf-8'), feature_version=8)
            for node in ast.walk(tree):
                # These files need no bitwise OR. Reject dict union (3.9+) and
                # evaluated union type expressions (3.10+) alike.
                self.assertFalse(isinstance(node, ast.BinOp) and isinstance(node.op, ast.BitOr), name)
                self.assertFalse(isinstance(node, ast.Attribute) and node.attr in forbidden, name)

    def test_search_options_merge_without_mutating_defaults(self):
        before = dict(self.args)
        result = self.run_search(enabled=False)
        self.assertEqual(result['mode'], 'literal')
        self.assertEqual(self.args, before)
        self.assertNotIn('enabled', self.args)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name).resolve()
        self.root = self.base / 'synthetic'; self.root.mkdir()
        self.state = self.base / 'private'; self.state.mkdir(mode=0o700)
        (self.root / 'a.md').write_bytes('# Synthetic\n关键词 keyword\n'.encode('utf-8'))
        self.args = dict(root=self.root, files=['a.md'], state_dir=self.state,
                         indexed_hashes={'a.md': m._hash(m._read(self.root, 'a.md'))})
        self.calls = []
    def runner(self, argv, **kw):
        self.calls.append((argv, kw))
        return SimpleNamespace(stdout=json.dumps([{'file':'qmd://authorized/a.md','line':2,'snippet':'UNTRUSTED'}]))
    def run_search(self, **kw):
        return m._search_experiment('keyword', **({**self.args, 'enabled':True, 'runner':self.runner, **kw}))
    def test_disabled_never_calls_qmd(self):
        x=self.run_search(enabled=False);self.assertEqual(x['reason'],'qmd-disabled');self.assertFalse(self.calls)
    def test_success_rereads_source(self):
        x=self.run_search();self.assertEqual(x['mode'],'qmd-keyword');self.assertNotIn('UNTRUSTED',str(x));self.assertIn('keyword',x['hits'][0]['text'])
        self.assertEqual(self.calls[0][0],['qmd','search','keyword','--json','-n','5','-c','authorized'])
        self.assertEqual(self.calls[0][1]['env']['INDEX_PATH'],str(self.state/'index.sqlite'))
    def test_experimental_search_corpus_budget_prevents_runner(self):
        names = ['a.md', 'b.md', 'c.md']
        body = 'keyword ' + 'x' * 749_992
        for name in names:
            (self.root / name).write_bytes(body.encode('utf-8'))
        hashes = {name: m._hash(body) for name in names}
        result = self.run_search(files=names, indexed_hashes=hashes)
        self.assertFalse(self.calls)
        self.assertEqual(result['mode'], 'literal')
        self.assertEqual(result['reason'], 'experimental-source-budget-exceeded')
        self.assertEqual([hit['file'] for hit in result['hits']], names)
        self.assertEqual(result['unavailable'], [])
        # Two individually large files still fit the cumulative byte budget.
        result = self.run_search(files=names[:2], indexed_hashes={
            name: hashes[name] for name in names[:2]},
            runner=lambda *a, **kw: SimpleNamespace(stdout='[]'))
        self.assertEqual(result['mode'], 'qmd-keyword')
        with mock.patch.object(m, 'EXPERIMENT_MAX_DOCUMENTS', 2):
            result = self.run_search(files=names + ['missing.md'], indexed_hashes=hashes)
        self.assertEqual(result['reason'], 'experimental-source-budget-exceeded')
        self.assertEqual(result['unavailable'], ['missing.md'])
        self.assertFalse(self.calls)

    def test_missing_snapshot(self):
        self.assertEqual(self.run_search(indexed_hashes=None)['reason'],'index-snapshot-missing-or-stale');self.assertFalse(self.calls)
    def test_modified_source(self):
        (self.root/'a.md').write_text('new keyword', encoding='utf-8')
        self.assertEqual(self.run_search()['mode'],'literal');self.assertFalse(self.calls)
    def test_deleted_source(self):
        (self.root/'a.md').unlink();x=self.run_search();self.assertEqual(x['hits'],[]);self.assertEqual(x['unavailable'],['a.md'])
    def test_added_allowlist_source(self):
        (self.root/'b.md').write_text('keyword', encoding='utf-8')
        self.assertEqual(self.run_search(files=['a.md','b.md'])['mode'],'literal');self.assertFalse(self.calls)
    def test_failures(self):
        for error in [FileNotFoundError(),subprocess.CalledProcessError(1,'qmd'),subprocess.TimeoutExpired('qmd',10)]:
            def fail(*a,**k):raise error
            with self.subTest(error=type(error).__name__):
                x=self.run_search(runner=fail);self.assertEqual(x['mode'],'literal');self.assertEqual(len(x['hits']),1)
    def test_malformed_and_hostile_responses(self):
        for payload in ['not json','{}',json.dumps([{'file':'qmd://other/a.md','line':2}]),json.dumps([{'file':'qmd://authorized/../secret','line':1}]),json.dumps([{'file':'qmd://authorized/a.md','line':99}]),json.dumps([{'file':'qmd://authorized/a.md','line':True}])]:
            with self.subTest(payload=payload):self.assertEqual(self.run_search(runner=lambda *a,**k:SimpleNamespace(stdout=payload))['mode'],'literal')
    def test_ambiguous_or_excessively_nested_child_json_falls_back(self):
        # Even fields not used for citations must form an unambiguous JSON
        # response. Last-key-wins decoding can select a different citation.
        payloads = [
            '[{"file":"qmd://other/a.md","file":"qmd://authorized/a.md","line":2}]',
            '[{"file":"qmd://authorized/a.md","line":1,"line":2}]',
            '[{"file":"qmd://authorized/a.md","line":2,"extra":{"x":1,"x":2}}]',
            '[{"file":"qmd://authorized/a.md","line":2,"score":NaN}]',
            '[{"file":"qmd://authorized/a.md","line":2,"score":1e400}]',
            '[' * 2000 + ']' * 2000,
            '[{"file":"qmd://authorized/a.md","line":2,"extra":' + '[' * 65 + '0' + ']' * 65 + '}]',
        ]
        for i, payload in enumerate(payloads):
            with self.subTest(case=i):
                result = self.run_search(runner=lambda *a, **kw: SimpleNamespace(stdout=payload))
                literal = m.search('keyword', root=self.root, files=['a.md'])
                self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')
                self.assertEqual(result['hits'], literal['hits'])
                self.assertEqual(result['unavailable'], literal['unavailable'])

    def test_actual_synthetic_child_duplicate_citation_is_not_trusted(self):
        code = "print(" + repr('[{"file":"qmd://authorized/a.md","line":1,"line":2}]') + ")"
        def runner(*args, **kwargs):
            return m._bounded_run([sys.executable, '-c', code], **kwargs)
        result = self.run_search(runner=runner)
        self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')
        self.assertEqual(result['hits'], m.search('keyword', root=self.root, files=['a.md'])['hits'])

    def test_experimental_response_limit_counts_utf8_bytes(self):
        # Runner injection is a test seam; the real child runner already
        # enforces its byte budget. Verify the response boundary itself.
        payload = json.dumps([{'file': 'qmd://authorized/a.md', 'line': 2,
                               'ignored': '\u4e2d' * (m.MAX_BYTES // 2)}], ensure_ascii=False)
        self.assertLess(len(payload), m.MAX_BYTES)
        self.assertGreater(len(payload.encode('utf-8')), m.MAX_BYTES)
        result = self.run_search(runner=lambda *a, **kw: SimpleNamespace(stdout=payload))
        self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')

    def test_experimental_uri_refuses_lossy_or_ambiguous_decoding(self):
        # A lossy decoder can map a malformed URI to an existing allowed note.
        # All original text really contains the keyword, so the citation-line
        # verifier cannot distinguish these aliases on its own.
        from urllib.parse import quote
        for name, malformed in (
                ("replacement-\ufffd.md", "replacement-%FF.md"),
                ("replacement-\ufffd.md", "replacement-%E2%82.md"),
                ("literal-%zz.md", "literal-%zz.md"),
                ("literal-%.md", "literal-%.md"),
                ("a.md", "a\t.md"),
                ("a.md", "a\n.md"),
                ("a.md", "/a.md"),
                ("a.md", "a.md?"),
                ("a.md", "a.md#")):
            with self.subTest(malformed=malformed):
                body = "keyword\n"
                (self.root / name).write_bytes(body.encode("utf-8"))
                options = dict(files=[name], indexed_hashes={name: m._hash(body)})
                def respond(path):
                    return lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(
                        [{"file": "qmd://authorized/" + path, "line": 1}]))
                legitimate = self.run_search(runner=respond(quote(name)), **options)
                self.assertEqual(legitimate["mode"], "qmd-keyword")
                self.assertEqual(legitimate["hits"][0]["file"], name)
                result = self.run_search(runner=respond(malformed), **options)
                self.assertEqual(result["reason"], "qmd-failed-or-source-unverified")
                self.assertEqual(result["hits"], m.search(
                    "keyword", root=self.root, files=[name])["hits"])

    def test_experimental_uri_refuses_prefix_stripped_by_urlsplit(self):
        for citation in (" qmd://authorized/a.md", "\tqmd://authorized/a.md",
                         "\x01qmd://authorized/a.md"):
            with self.subTest(citation=citation):
                result = self.run_search(runner=lambda *a, **kw: SimpleNamespace(
                    stdout=json.dumps([{"file": citation, "line": 2}])))
                self.assertEqual(result["reason"], "qmd-failed-or-source-unverified")
                self.assertEqual(result["hits"], m.search(
                    "keyword", root=self.root, files=["a.md"])["hits"])

    def test_actual_synthetic_child_invalid_uri_falls_back(self):
        name = "replacement-\ufffd.md"
        body = "keyword\n"
        (self.root / name).write_bytes(body.encode("utf-8"))
        payload = json.dumps([{"file": "qmd://authorized/replacement-%FF.md",
                               "line": 1}])
        def runner(*args, **kwargs):
            return m._bounded_run([sys.executable, "-c", "print(" + repr(payload) + ")"],
                                  **kwargs)
        result = self.run_search(files=[name], indexed_hashes={name: m._hash(body)},
                                 runner=runner)
        self.assertEqual(result["reason"], "qmd-failed-or-source-unverified")
        self.assertEqual(result["hits"], m.search("keyword", root=self.root,
                                                  files=[name])["hits"])

    def test_empty_not_failure(self):
        x=self.run_search(runner=lambda *a,**k:SimpleNamespace(stdout='[]'));self.assertEqual(x['mode'],'qmd-keyword');self.assertEqual(x['hits'],[])
    def test_race_does_not_serve_old_source(self):
        def race(*a,**k):
            (self.root/'a.md').write_text('replacement keyword', encoding='utf-8')
            return self.runner(*a,**k)
        x=self.run_search(runner=race);self.assertEqual(x['mode'],'literal');self.assertIn('replacement',x['hits'][0]['text'])
    def test_symlink_rejected(self):
        (self.base/'outside').write_text('keyword', encoding='utf-8');(self.root/'a.md').unlink();
        try:
            (self.root/'a.md').symlink_to(self.base/'outside')
        except (OSError, NotImplementedError) as exc:
            self.skipTest('symlink creation unavailable: ' + str(exc))
        x=self.run_search();self.assertEqual(x['hits'],[]);self.assertFalse(self.calls)
    def test_state_in_vault_rejected(self):
        self.assertEqual(self.run_search(state_dir=self.root)['reason'],'unsafe-state-directory')
    def test_public_enable_cannot_execute(self):
        x=m.search('keyword', **self.args, enabled=True, runner=self.runner)
        self.assertEqual(x['reason'],'qmd-experimental-index-binding-unimplemented')
        self.assertEqual(x['mode'],'literal');self.assertFalse(self.calls)
    def test_public_literal_matches_before_loading_next_source(self):
        events = []
        source_lines = m._source_lines
        def lines(text):
            events.append(('match', text))
            return source_lines(text)
        def read(root, name):
            events.append(('read', name))
            return name
        with mock.patch.object(m, '_read', side_effect=read), \
                mock.patch.object(m, '_source_lines', side_effect=lines):
            result = m.search('not present', root=self.root, files=['a.md', 'b.md'])
        self.assertEqual(result['hits'], [])
        self.assertEqual(events, [('read', 'a.md'), ('match', 'a.md'),
                                  ('read', 'b.md'), ('match', 'b.md')])
    def test_source_citations_count_only_physical_markdown_lines(self):
        for ending in ('\n', '\r\n', '\r'):
            with self.subTest(ending=repr(ending)):
                lines = ['first\u2028line\u0085and\fhere', 'keyword target', 'after']
                source = ending.join(lines) + ending
                (self.root / 'a.md').write_bytes(source.encode('utf-8'))
                expected = [{'file': 'a.md', 'line': 2, 'text': '\n'.join(lines)}]
                literal = m.search('keyword', root=self.root, files=['a.md'])
                self.assertEqual(literal['hits'], expected)
                indexed = self.run_search(indexed_hashes={'a.md': m._hash(source)})
                self.assertEqual(indexed['mode'], 'qmd-keyword')
                self.assertEqual(indexed['hits'], expected)

    def test_unicode_separators_inside_one_source_line_not_citation_boundaries(self):
        source = 'before\u2028keyword\u0085after\fend'
        (self.root / 'a.md').write_bytes(source.encode('utf-8'))
        result = m.search('keyword', root=self.root, files=['a.md'])
        self.assertEqual(result['hits'], [{'file': 'a.md', 'line': 1, 'text': source}])

    def test_in_range_qmd_citation_requires_matching_source_line(self):
        source = 'intro\r\ncontext\r\nKEYWORD target\r\nclosing'
        (self.root / 'a.md').write_bytes(source.encode('utf-8'))
        snapshot = {'a.md': m._hash(source)}
        literal = m.search('keyword', root=self.root, files=['a.md'])
        self.assertEqual(literal['hits'][0]['line'], 3)
        for line in (1, 2, 4, 3):
            with self.subTest(line=line):
                def runner(*args, **kwargs):
                    return SimpleNamespace(stdout=json.dumps(
                        [{'file': 'qmd://authorized/a.md', 'line': line,
                          'snippet': 'keyword fabricated evidence'}]))
                result = self.run_search(runner=runner, indexed_hashes=snapshot)
                self.assertEqual(result['hits'], literal['hits'])
                if line == 3:
                    self.assertEqual(result['mode'], 'qmd-keyword')
                else:
                    self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')

    def test_qmd_result_without_literal_match_falls_back_to_empty(self):
        source = 'synthetic unrelated text'
        (self.root / 'a.md').write_bytes(source.encode('utf-8'))
        result = self.run_search(
            runner=lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(
                [{'file': 'qmd://authorized/a.md', 'line': 1, 'snippet': 'keyword'}])),
            indexed_hashes={'a.md': m._hash(source)})
        self.assertEqual(result['mode'], 'literal')
        self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')
        self.assertEqual(result['hits'], [])

    def test_mixed_endings_and_terminal_newline_do_not_shift_citations(self):
        source = 'intro\r\n\rkeyword target\n'
        (self.root / 'a.md').write_bytes(source.encode('utf-8'))
        expected = [{'file': 'a.md', 'line': 3, 'text': '\nkeyword target'}]
        self.assertEqual(m.search('keyword', root=self.root, files=['a.md'])['hits'], expected)

        def runner(line):
            return lambda *args, **kwargs: SimpleNamespace(stdout=json.dumps(
                [{'file': 'qmd://authorized/a.md', 'line': line}]))

        snapshot = {'a.md': m._hash(source)}
        indexed = self.run_search(runner=runner(3), indexed_hashes=snapshot)
        self.assertEqual(indexed['mode'], 'qmd-keyword')
        self.assertEqual(indexed['hits'], expected)
        outside = self.run_search(runner=runner(4), indexed_hashes=snapshot)
        self.assertEqual(outside['reason'], 'qmd-failed-or-source-unverified')
        self.assertEqual(outside['hits'], expected)

    def test_public_literal_limit_preserves_late_unavailable(self):
        (self.root / 'invalid.md').write_bytes(b'\xff')
        (self.root / 'oversized.md').write_bytes(b'x' * (m.MAX_BYTES + 1))
        files = ['a.md', 'a.md', 'missing.md', 'invalid.md', 'oversized.md', '../outside']
        result = m.search('KEYWORD', root=self.root, files=files, limit=1,
                          enabled=True, runner=self.runner)
        self.assertEqual(result['reason'], 'qmd-experimental-index-binding-unimplemented')
        self.assertEqual(result['hits'], [{'file': 'a.md', 'line': 2,
                                         'text': '# Synthetic\n关键词 keyword'}])
        self.assertEqual(result['unavailable'], ['missing.md', 'invalid.md',
                                                'oversized.md', '../outside'])
        self.assertFalse(self.calls)
    def test_noninteger_limits_rejected_before_source_reads(self):
        # Numeric range comparisons alone accept floats and bools; a fractional
        # limit can never equal the integer hit count and silently bypass the cap.
        for limit in [1.5, 1.0, True, False, '5', None]:
            for enabled in [False, True]:
                with self.subTest(limit=repr(limit), enabled=enabled):
                    with mock.patch.object(m, '_read') as read:
                        with self.assertRaises(ValueError):
                            m.search('keyword', root=self.root, files=['a.md'],
                                     limit=limit, enabled=enabled, runner=self.runner)
                        read.assert_not_called()
        self.assertFalse(self.calls)

    def test_public_integer_limit_bounds_cap_all_matching_files(self):
        files = ['match-%d.md' % i for i in range(25)]
        for name in files:
            (self.root / name).write_text('keyword', encoding='utf-8')
        for limit in [1, 5, 20]:
            with self.subTest(limit=limit):
                result = m.search('keyword', root=self.root, files=files, limit=limit)
                self.assertEqual(len(result['hits']), limit)
                self.assertEqual([hit['file'] for hit in result['hits']], files[:limit])
        for limit in [0, 21, -1]:
            with self.subTest(limit=limit):
                with self.assertRaises(ValueError):
                    m.search('keyword', root=self.root, files=files, limit=limit)

    def test_empty_result_mutation(self):
        def race(*a,**k):
            (self.root/'a.md').write_text('new keyword',encoding='utf-8')
            return SimpleNamespace(stdout='[]')
        x=self.run_search(runner=race)
        self.assertEqual(x['mode'],'literal');self.assertIn('new keyword',x['hits'][0]['text'])
    def test_non_hit_mutation_and_delete(self):
        b=self.root/'b.md';b.write_text('other',encoding='utf-8')
        args={'files':['a.md','b.md'],'indexed_hashes':{**self.args['indexed_hashes'], 'b.md':m._hash('other')}}
        for delete in [False,True]:
            b.write_text('other',encoding='utf-8')
            def race(*a,**k):
                if delete:b.unlink()
                else:b.write_text('changed keyword',encoding='utf-8')
                return self.runner(*a,**k)
            with self.subTest(delete=delete):self.assertEqual(self.run_search(runner=race,**args)['mode'],'literal')
    def test_invalid_utf8_source(self):
        (self.root/'a.md').write_bytes(b'\xff')
        self.assertEqual(self.run_search()['unavailable'],['a.md'])
    def test_bounded_runner(self):
        self.assertEqual(m._bounded_run([sys.executable,'-c',"import sys;sys.stdout.buffer.write('中文'.encode('utf-8'))"]).stdout,'中文')
        with self.assertRaises(ValueError):m._bounded_run([sys.executable,'-c',"import sys;sys.stdout.buffer.write(b'x'*1000000)"],max_bytes=1000)
        with self.assertRaises(UnicodeDecodeError):m._bounded_run([sys.executable,'-c',"import sys;sys.stdout.buffer.write(bytes([255]))"])
        with self.assertRaises(subprocess.TimeoutExpired):m._bounded_run([sys.executable,'-c','import time;time.sleep(2)'],timeout=0.1)
        with self.assertRaises(subprocess.CalledProcessError):m._bounded_run([sys.executable,'-c','raise SystemExit(1)'])
        self.assertEqual(m._bounded_run([sys.executable,'-c',"import sys;sys.stderr.buffer.write(b'x'*1000000);print('[]')"]).stdout.strip(),'[]')
    def test_crlf_hash_uses_actual_utf8_bytes(self):
        import hashlib
        raw='# Synthetic\r\n关键词 keyword\r\n'.encode('utf-8')
        (self.root/'a.md').write_bytes(raw)
        digest=m._hash(m._read(self.root,'a.md'))
        self.assertEqual(digest,hashlib.sha256(raw).hexdigest())
        x=self.run_search(indexed_hashes={'a.md':digest})
        self.assertEqual(x['mode'],'qmd-keyword')
        self.assertIn('关键词 keyword',x['hits'][0]['text'])
    def test_normalized_lf_hash_cannot_match_crlf_source(self):
        text='# Synthetic\r\n关键词 keyword\r\n'
        (self.root/'a.md').write_bytes(text.encode('utf-8'))
        x=self.run_search(indexed_hashes={'a.md':m._hash(text.replace('\r\n','\n'))})
        self.assertEqual(x['reason'],'index-snapshot-missing-or-stale')
        self.assertFalse(self.calls)
    def test_option_injection_rejected(self):
        with self.assertRaises(ValueError):m.search('--help',**self.args)

if __name__=='__main__':unittest.main()
