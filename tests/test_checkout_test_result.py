"""The checkout summary counts successful methods, not subtest diagnostics."""
import importlib.util
import io
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    'validate_checkout', ROOT / 'tools' / 'validate_checkout.py')
VALIDATE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VALIDATE)


class CheckoutTestResultTests(unittest.TestCase):
    def run_fixture(self, case):
        suite = unittest.TestLoader().loadTestsFromTestCase(case)
        return unittest.TextTestRunner(
            stream=io.StringIO(), resultclass=VALIDATE.CheckoutTestResult
        ).run(suite)

    def test_multiple_failed_subtests_do_not_subtract_from_other_passes(self):
        class Fixture(unittest.TestCase):
            def test_matrix(self):
                for value in range(3):
                    with self.subTest(value=value):
                        self.assertEqual(value, 0)

            def test_independent_success(self):
                self.assertTrue(True)

        result = self.run_fixture(Fixture)
        self.assertEqual(result.testsRun, 2)
        self.assertEqual(len(result.failures), 2)
        self.assertEqual(result.passed, 1)
        self.assertFalse(result.wasSuccessful())

    def test_only_real_success_counts_as_passed(self):
        class Fixture(unittest.TestCase):
            @unittest.expectedFailure
            def test_expected_failure(self):
                self.fail('synthetic expected failure')

            @unittest.skip('synthetic skip')
            def test_skip(self):
                self.fail('not run')

            def test_successful_matrix(self):
                for value in range(3):
                    with self.subTest(value=value):
                        self.assertLess(value, 3)

        result = self.run_fixture(Fixture)
        self.assertEqual(result.testsRun, 3)
        self.assertEqual(len(result.expectedFailures), 1)
        self.assertEqual(len(result.skipped), 1)
        self.assertEqual(result.passed, 1)
        self.assertTrue(result.wasSuccessful())
