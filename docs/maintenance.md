# Installation maintenance and recovery

These instructions apply to the repository's Bash/Python installers, not to
third-party tap managers. Keep a separate backup of personal data. Installation
backups are not a substitute for a vault backup.

## Before any update

1. Stop the host runtime, editor, and sync client. No noncooperating process may
   write the target during the update.
2. Record the current source commit and intended skills root/target. Review the
   new source before executing it. Do not blindly replace it with a moving ref.
3. Run the same installer with the same explicit skill and target plus
   `--dry-run`. Inspect the reported target. Dry run writes no target files/locks.
   When an existing target needs replacement, dry run rejects a known backup
   path obstruction (such as a file in place of the backup directory). It does
   not test write permissions or whether a directory rename will succeed.
   Preview also refuses an existing installation lock, even for unchanged packages.
   It leaves the lock untouched and does not determine whether it is active or stale.
   A successful preview does not reserve the target; installation still acquires
   its lock atomically and may refuse if another installer takes it meanwhile.
4. Remove `--dry-run` only after the preview succeeds and the target is correct.
5. Confirm installed files, local configuration/state, and runtime discovery.
   Validate in a test vault before using personal data.

## What the installer preserves or refuses

- A fresh target may be absent or an empty dedicated directory.
- A nonempty target must have a valid `.nep7une-install.json` ownership manifest.
  Do not create or edit a manifest to bypass ownership protection.
  A replacement manifest is checked against the 16 MiB byte limit before
  printing the copy plan or staging, in both preview and installation. An
  unchanged installation retains its existing marker without rewriting it.
- Locally modified managed files cause refusal rather than silent overwrite.
  Permission-only edits are preserved. Unrelated files and legacy
  `references/canvas-state.md` are retained.
- Package paths must be portable to Windows even when prepared on macOS
  or Linux. Source names containing reserved DOS devices, forbidden
  characters, control characters, or trailing dots/spaces are refused
  before preview or staging. Distinct source entries that collide after Unicode
  NFC normalization and case folding (including file/directory and ancestor
  aliases) are also refused on every host. Nested ordinary filenames remain supported.
- Generated Python `__pycache__` directories in the source are not copied or
  added to the ownership manifest. Existing installed cache files, like other
  obsolete or unrelated files, are retained.
- Obsolete package files are retained, not pruned. Use a new dedicated directory
  if an upgrade requires removal of obsolete files. Retention does not transfer
  ownership to the user: the manifest keeps the previous package hash. If a later
  package reintroduces that path with exactly the installed bytes, installation
  records those bytes as the new package baseline; subsequent upgrades can update
  it. To retain your content independently, save a separate copy outside this
  managed skill directory, in a user-managed location not used as an installer
  target. Do not edit the manifest or delete the installation to detach a file.
- Existing target file and directory aliases with a different spelling from the
  package (for example on case-insensitive filesystems) are refused during both
  preview and installation, before staging. Review the dedicated target rather
  than renaming or overwriting user files automatically.
- Symlink paths/trees are refused. Use an explicitly selected real directory;
  do not change system permissions to get around a refusal.
- Content-changing updates stage a complete copy and preserve the old installation in a
  `SKILL-UUID` directory within `.nep7une-skill-backups` beside the skills root,
  outside skill discovery. Backups may include private configuration/state.
  Keep them private; never upload them to a public repository.
- Before any directory swap, the staged tree must match the planned package bytes,
  preserved local files/directories, ownership manifest, and copied permission bits.
  A missing, corrupt, or unexpected staged entry refuses the update while keeping
  the live target unchanged. This is a point-in-time check, not protection against
  concurrent writers or storage failures after verification.
- A custom target must not contain the skills discovery root or overlap the
  private backup namespace (including case and Unicode-normalization aliases).
  Both preview and first installation reject these layouts before writing files,
  even when no backup is needed yet.
- Custom targets on another filesystem may be refused when directory rename
  cannot cross filesystems. Keep staging/backup/target on a compatible filesystem.

## Migrating a legacy install

Older installs without this installer's manifest are not automatically adopted.
Install into a **new** dedicated skills root, verify it, and compare your old
configuration and state with the new copy. Migrate only reviewed local data,
then update the runtime's discovery configuration using its documented process.
Keep the old installation until the new one is validated; avoid discovering both
versions simultaneously. This guide does not perform the migration for you.

## Interrupted update or rollback

There is no automated rollback command in this version. If installation is
interrupted between directory renames, preserve the target, staging directory,
backup, and reported diagnostics. Confirm no installer or other writer is still
running before investigating a stale lock. Do not simply delete a lock to retry.
If promotion fails after the original directory has moved, the installer tries
to restore it only when the target entry is absent. If that restoration fails,
or a target entry reappears (including a dangling link), it reports both errors
and the target, backup, stage and lock paths. It deliberately leaves the
remaining evidence and lock in place, exits nonzero, and does not overwrite a
reappeared target. Inspect the reported paths before any recovery or retry.
An ordinary promotion failure with successful restoration retains the prior
behavior: remove the temporary stage and release the installer lock.
If stage or lock cleanup itself fails, the diagnostic retains the original
failure (if any), identifies whether promotion took place, and lists recovery
paths. A failed stage cleanup deliberately retains the lock; a failed lock
cleanup after promotion does not claim that the old installation is active.

Inspect the recorded backup and compare its manifest/content with the intended
previous version. Restore a reviewed previous directory only after isolating the
current one and stopping all writers. Validate local state and discovery again.
Snapshot hashing reads regular files in bounded chunks from checked descriptors
and refuses a changed file or substituted FIFO. This does not bound total
tree size or make the later copy operations race-free.
A directory swap is not a fully atomic multi-file transaction, and final snapshot
checks cannot prevent a writer from modifying files immediately afterwards.

## Uninstalling

There is no uninstall command. First stop the runtime and remove or disable its
discovery of this collection using the runtime's own supported procedure.
Inspect the exact installed skill directory and save any local state or private
configuration before manually removing that directory. Do not remove the whole
skills root: it may contain unrelated skills. Preserve required companions used
by other workflows. Backup removal is a separate, deliberate action after
validation, not an automatic part of uninstalling.

## Troubleshooting

| Symptom | Meaning / safe next step |
| --- | --- |
| Required dependency missing | Install the trusted required companion in the selected skills root; check the dependency table. Do not use bypass as proof of readiness. |
| Missing ownership manifest | Legacy or unrelated nonempty target; use a new dedicated root and review migration. |
| Managed file changed | Preserve local edits and compare with source before deciding how to migrate. |
| Staged installation does not match the plan | The replacement copy failed verification. The live target was not swapped; check the source, storage, and other writers before retrying. |
| Invalid target name / symlink | Check skill name and use a real dedicated target directory. |
| Lock or backup/stage remains | Confirm no active writer, preserve evidence, and inspect recovery state before any retry. |
| Install succeeds but runtime cannot see skill | Files copied successfully does not imply runtime discovery; check the runtime's documented search paths and nested collection support. |
| Canvas check fails | Read the exact JSON/structural/color errors; it is not a full schema/layout check. Preview any repair on a copy first. |

### Canvas JSON limits

Verification and repair reject non-finite numbers (including overflowing JSON
exponents such as `1e999`) and unpaired Unicode surrogates throughout the
document, including extension metadata and object keys. Valid Unicode, including
escaped surrogate pairs representing supplementary characters, is retained.

JSON object/array nesting is limited to 64 containers, counting the root object
as one. Brackets inside strings do not count. This limit is checked before JSON
decoding, and the same limits apply to programmatic validation and save
candidates. Invalid input is refused before color repair, backups, locks, or
replacement files are created. A rejected file must be corrected or flattened
in a reviewed copy rather than silently losing its extension data.

Canvas input and formatted repair output are each limited to **16 MiB
(16,777,216 UTF-8 bytes)**. Whitespace and the output's final newline count.
File size is checked before opening and again on the opened file; the read
itself stops after the limit plus one byte to detect growth. Direct parsing
uses the same input limit. Repair serializes incrementally and stops if the
formatted output would exceed the limit, before creating a lock or backup.
Dry-run repairs enforce the same output limit as writes.

A compact file may fit the input limit but exceed the output limit after
indentation. In that case, preview and repair refuse the write and leave the
original intact. An already-correct compact canvas is not reformatted. Split
or reduce an oversized canvas in a separate reviewed copy; these tools do not
truncate data or offer a bypass flag.

These are byte and nesting budgets, not a process-memory/RSS cap, full JSON
Canvas schema audit, or protection against concurrent editors. Parsed objects,
repair copies, and encoder chunks still use additional memory. Existing backup
and concurrent-writer limitations still apply.

Canvas snapshots compare the initial path metadata, opened file, and final path
metadata. A replacement or modification detected across these checks aborts
verification/repair. This is a best-effort race detector, not a filesystem CAS
or a hostile-filesystem sandbox; editors and sync writers must still be stopped.

The package root reserves `.nep7une-install.json` for installer metadata.
Neither files nor directories with this name (including case variants) may
be packaged at the root; preview and install refuse before staging. Nested
files with the same basename do not occupy that metadata pathname.
