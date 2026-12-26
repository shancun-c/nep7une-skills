"""Pre-spawn budget checks use mocks, never unbounded child processes."""
import io
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tools import qmd_keyword as qmd


class RunnerBudgets(unittest.TestCase):
    def test_invalid_timeout_refused_before_spawn(self):
        for value in (None, '1', True, 0, -1, float('nan'), float('inf'), -float('inf'),
                      qmd.threading.TIMEOUT_MAX * 2, 10 ** 400):
            with self.subTest(value=value), patch.object(
                    qmd.subprocess, 'Popen', side_effect=AssertionError('spawn attempted')) as spawn:
                with self.assertRaisesRegex(ValueError, 'timeout'):
                    qmd._bounded_run(['unused'], timeout=value)
                spawn.assert_not_called()

    def test_invalid_output_budget_refused_before_spawn(self):
        for value in (None, '1', True, -1, 1.5, float('nan'), float('inf')):
            with self.subTest(value=value), patch.object(
                    qmd.subprocess, 'Popen', side_effect=AssertionError('spawn attempted')) as spawn:
                with self.assertRaisesRegex(ValueError, 'output byte budget'):
                    qmd._bounded_run(['unused'], max_bytes=value)
                spawn.assert_not_called()

    def test_valid_finite_budgets_keep_exact_output_limit(self):
        for timeout, budget, payload in ((1, 0, b''), (0.5, 2, b'ok')):
            process = SimpleNamespace(stdout=io.BytesIO(payload),
                                      wait=Mock(return_value=0), poll=Mock(return_value=0))
            with self.subTest(timeout=timeout, budget=budget), patch.object(
                    qmd.subprocess, 'Popen', return_value=process) as spawn:
                result = qmd._bounded_run(['unused'], timeout=timeout, max_bytes=budget)
                self.assertEqual(result.stdout, payload.decode())
                spawn.assert_called_once()

    def test_reader_start_failure_reaps_actual_child_and_falls_back(self):
        real_spawn = qmd.subprocess.Popen
        for phase in ('construct', 'start'):
            children = []
            def spawn(*args, **kwargs):
                child = real_spawn(*args, **kwargs)
                children.append(child)
                return child
            def runner(*args, **kwargs):
                return qmd._bounded_run([sys.executable, '-c',
                                         'import time; time.sleep(30)'])
            with self.subTest(phase=phase), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp).resolve()
                root = base / 'root'; root.mkdir()
                state = base / 'state'; state.mkdir()
                body = 'keyword original'
                (root / 'a.md').write_bytes(body.encode())
                target = qmd.threading if phase == 'construct' else qmd.threading.Thread
                field = 'Thread' if phase == 'construct' else 'start'
                try:
                    with patch.object(qmd.subprocess, 'Popen', side_effect=spawn), \
                            patch.object(target, field, side_effect=RuntimeError('injected thread failure')):
                        result = qmd._search_experiment('keyword', root=root, files=['a.md'],
                            enabled=True, indexed_hashes={'a.md': qmd._hash(body)},
                            state_dir=state, runner=runner)
                    self.assertEqual(result['mode'], 'literal')
                    self.assertEqual(result['reason'], 'qmd-failed-or-source-unverified')
                    self.assertEqual(result['hits'], [{'file': 'a.md', 'line': 1, 'text': body}])
                    self.assertEqual(len(children), 1)
                    self.assertIsNotNone(children[0].poll())
                    self.assertTrue(children[0].stdout.closed)
                finally:
                    # Reap even on the known leaking baseline.
                    for child in children:
                        if child.poll() is None:
                            child.kill()
                        child.wait(timeout=5)
                        child.stdout.close()


if __name__ == '__main__':
    unittest.main()
