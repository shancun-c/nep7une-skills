# Isolated test suite

Run from the repository root with Python 3.8 or newer:

```sh
python -m unittest discover -s tests -v
```

All filesystem and Git behavior fixtures use temporary directories. These tests do not certify a real Obsidian vault, agent runtime integration, or external companion skill behavior.

## Prerequisites and skips

- Shell entrypoint and dependency checks need `bash` on PATH. They are explicitly **skipped**, not passed, when Bash is absent.
- The disposable Git test needs Git on PATH and is skipped when it is absent.
- POSIX permission-bit assertions are skipped on Windows. Windows ACL preservation is not covered.
- Installer symlink tests skip only when Windows reports missing symlink-creation privilege (WinError 1314); other setup errors still fail. No privilege escalation is attempted.
- Canvas symlink coverage reports a skip when symlink creation is unavailable.

Always report both passing and skipped tests. A successful run with skips is not evidence that the skipped features work. Bash being present also does not prove that its path conventions interoperate with native Windows Python.

## Native Python smoke coverage

`test_python_install_smoke.py` runs without Bash. It installs all three real packages into isolated directories, repeats installation, checks installed bytes and ownership markers, then runs the installed Canvas repair/verification CLI on a synthetic file. It invokes the internal Python installer directly, so it does **not** exercise shell dependency checks or certify the public shell entrypoints.

For just these smoke tests:

```sh
python -m unittest discover -s tests -p test_python_install_smoke.py -v
```

## Optional workflow acceptance preparation

[Synthetic acceptance preparation](../docs/optional-workflow-experiments.md)
provides deterministic DOCX/canary fixtures and bounded output checks for future
MarkItDown/Gitleaks experiments. The unit tests exercise only the generator and
checker; they do not run, install, or certify either external tool. A matching
synthetic output is not proof of tool execution, network isolation, or real-data
readiness.

## QMD source snapshot races

`test_qmd_source_snapshot.py` exercises the public literal-search reader using
synthetic file and parent-directory replacements, symlink substitutions, and
changes during reading. A POSIX-only FIFO substitution check verifies that a
replacement special file does not block opening; it is skipped on Windows.
The reader compares path and descriptor identities before returning content and
rejects symlinks/reparse points. These are bounded snapshot checks, not a lock or
an isolation guarantee against a malicious concurrent filesystem writer.

## Experimental QMD runner startup failure

The runner-budget suite injects stdout-reader construction/start failures after
launching a disposable Python child. The experiment must fall back to literal
search and reap the child and close the otherwise unowned stdout pipe. This is
direct-child cleanup, not arbitrary descendant process management. Temporary
source fixtures use canonical roots for private path helpers; the public search
also accepts the original temporary pathname (including OS path aliases).

## Installer rename failure diagnostics

The safety suite distinguishes synthetic access-denied failures during fresh
promotion, moving the previous installation to backup, and update promotion
with successful restoration. It checks the CLI status, original bytes and
cleanup; a failed backup move must not be reported as a completed backup.
Inspect the named phase and original OS error; a permission error alone does
not identify a locking process or antivirus product. Failed rollback or
cleanup still requires manual recovery using the reported paths and lock.

## Installer path-entry checks

`test_install_reparse.py` verifies conservative rejection of Windows reparse
attributes before directory descent. A native Windows junction fixture checks
refusal through a parent path and confirms the synthetic destination stays empty.
That native check skips on non-Windows; mocked attribute checks run everywhere.
The installer refuses all reparse points, including legitimate cloud placeholders,
rather than guessing their semantics. Use ordinary local directories. This does
not exclude concurrent non-cooperating filesystem writers; stop runtimes and sync
and use a trusted workspace. No real vault or machine settings are touched.

## Reusable checkout validation

From any working directory, use an absolute path to the standard-library runner:

```sh
python3 /path/to/checkout/tools/validate_checkout.py --profile posix
```

On native Windows, use the installed native Python interpreter:

```powershell
py -3 C:\path\to\checkout\tools\validate_checkout.py --profile windows
```

The runner prints the platform, Python version, source commit, working-tree
changes and test/skip counts. Git identity and status checks ignore inherited
`GIT_*` variables, so they describe this source checkout. `passed` counts successful test methods; failures
and skips can be recorded for subtests and are not additive to that total.
Expected failures are not counted as passes. Both profiles fail if no test
method passes. Review the source and use a disposable checkout.
The POSIX profile requires existing Git, Bash and python3, checks all four shell
files, and runs the full existing suite. Skips remain visible and are not passes.
The Windows profile requires Git and runs only the reparse and native Python
installation smoke slices; any skip fails this acceptance profile. It does not
run Bash, the full Windows suite, or certify Windows Bash path interoperability.
A mismatched profile fails before tests run; WSL is not native Windows evidence.

The [pull-request workflow](../.github/workflows/validate.yml) runs these same
profiles with preinstalled tools: POSIX on Ubuntu 24.04 and macOS 15, and the
native Python slices on Windows Server 2022. See the
[passing run for PR #44](https://github.com/shancun-c/nep7une-skills/actions/runs/47492853344)
for an example. The workflow does not run the Windows Bash installers or prove
real host discovery, activation, or companion and vault compatibility. See the
[acceptance guide](../docs/support-and-acceptance.md) for evidence and limits.
