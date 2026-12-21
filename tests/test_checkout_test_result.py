"""The checkout summary counts successful methods, not subtest diagnostics."""
from contextlib import redirect_stderr, redirect_stdout
import importlib.util
import io
import os
from pathlib import Path
import unittest
from unittest import mock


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

    def run_validation(self, case):
        profile = 'windows' if os.name == 'nt' else 'posix'
        stdout = io.StringIO()
        stderr = io.StringIO()
        with (
            mock.patch.object(VALIDATE.sys, 'argv', ['validate_checkout.py', '--profile', profile]),
            mock.patch.object(VALIDATE.sys, 'dont_write_bytecode', True),
            mock.patch.dict(os.environ),
            mock.patch.object(VALIDATE.os, 'chdir'),
            mock.patch.object(VALIDATE.shutil, 'which', return_value='unused'),
            mock.patch.object(VALIDATE, 'require_checkout_root'),
            mock.patch.object(VALIDATE.subprocess, 'run'),
            mock.patch.object(
                unittest.defaultTestLoader, 'discover',
                side_effect=lambda *_: unittest.TestLoader().loadTestsFromTestCase(case),
            ),
            redirect_stdout(stdout),
            redirect_stderr(stderr),
        ):
            status = VALIDATE.main()
        return status, stdout.getvalue(), stderr.getvalue()

    def test_validation_fails_when_no_method_passes(self):
        class Fixture(unittest.TestCase):
            @unittest.expectedFailure
            def test_expected_failure(self):
                self.fail('synthetic expected failure')

        status, stdout, stderr = self.run_validation(Fixture)
        self.assertEqual(status, 1)
        self.assertIn('passed=0', stdout)
        self.assertIn('no test methods passed', stderr)

    def test_validation_accepts_a_real_pass(self):
        class Fixture(unittest.TestCase):
            def test_pass(self):
                self.assertTrue(True)

        status, stdout, stderr = self.run_validation(Fixture)
        self.assertEqual(status, 0)
        self.assertIn('passed=', stdout)
        self.assertNotIn('no test methods passed', stderr)
