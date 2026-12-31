#!/usr/bin/env python3
"""Conservative, non-pruning installation into a dedicated skill directory.

No network calls. Run only while the runtime using this installation is stopped.
The lock coordinates our installers; arbitrary editors do not honor it.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import sys
import tempfile
import unicodedata
import uuid

MARKER = '.nep7une-install.json'
MAX_MARKER_BYTES = 16 * 1024 * 1024
STATE = {'references/canvas-state.md'}  # Legacy mutable state: preserve on updates.
SLUG = re.compile(r'[a-z0-9]+(?:-[a-z0-9]+)*\Z')


class CleanupError(OSError):
    """The installation state requires inspection after cleanup failed."""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def unique_marker_pairs(pairs):
    """A managed-file ownership claim must not depend on JSON key order."""
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('Duplicate ownership marker key.')
        result[key] = value
    return result


def checked_lstat(path):
    """Reject links and Windows reparse points without following the entry."""
    value = path.lstat()
    if (stat.S_ISLNK(value.st_mode)
            or getattr(value, 'st_file_attributes', 0) & 0x400):
        # FILE_ATTRIBUTE_REPARSE_POINT also covers junctions and mount points.
        raise ValueError(f'Link or reparse paths are not supported: {path}')
    return value


def no_symlinks(path):
    for p in (path, *path.parents):
        try:
            checked_lstat(p)
        except FileNotFoundError:
            # Fresh installation paths need not exist; inspect their parents.
            pass


def file_identity(value, *, cross=False):
    # Windows descriptor and pathname ctime can mean creation/change time.
    stamp = (value.st_birthtime_ns if cross and os.name == 'nt'
             and hasattr(value, 'st_birthtime_ns') else value.st_ctime_ns)
    # Windows pathname stat adds execute bits based on the extension whereas
    # descriptor stat does not. Retain full modes for same-API change detection.
    mode = value.st_mode & ~0o111 if cross and os.name == 'nt' else value.st_mode
    return (value.st_dev, value.st_ino, value.st_size, mode,
            value.st_mtime_ns, stamp)


def snapshot_digest(path, before, *, capture=None):
    """Hash one verified regular descriptor; optionally capture bounded bytes."""
    if capture is not None and before.st_size > MAX_MARKER_BYTES:
        raise ValueError("Ownership marker exceeds byte limit.")
    flags = os.O_RDONLY + getattr(os, 'O_BINARY', 0)
    flags += getattr(os, 'O_NONBLOCK', 0) + getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        if (not stat.S_ISREG(opened.st_mode)
                or getattr(opened, 'st_file_attributes', 0) & 0x400
                or file_identity(opened, cross=True) != file_identity(before, cross=True)):
            raise ValueError(f'File changed before snapshot read: {path}')
        h = hashlib.sha256()
        remaining = opened.st_size
        while remaining:
            part = os.read(fd, min(remaining, 64 * 1024))
            if not part:
                raise ValueError(f'File changed during snapshot read: {path}')
            h.update(part)
            if capture is not None:
                capture.extend(part)
            remaining -= len(part)
        if os.read(fd, 1) or file_identity(os.fstat(fd)) != file_identity(opened):
            raise ValueError(f'File changed during snapshot read: {path}')
    finally:
        os.close(fd)
    if file_identity(checked_lstat(path)) != file_identity(before):
        raise ValueError(f'File changed during snapshot read: {path}')
    return h.hexdigest()


def snapshot(root, *, source_package=False):
    """Hash planned files; inspect but do not package generated source caches."""
    result = {}
    no_symlinks(root)
    try:
        root_stat = checked_lstat(root)
    except FileNotFoundError:
        return result
    if not stat.S_ISDIR(root_stat.st_mode):
        raise ValueError('Snapshot root must be a directory.')

    def visit(directory, included=True):
        for p in sorted(directory.iterdir()):
            rel = p.relative_to(root).as_posix()
            value = checked_lstat(p)
            if stat.S_ISREG(value.st_mode):
                if included:
                    result[rel] = [snapshot_digest(p, value), value.st_mode & 0o777]
            elif stat.S_ISDIR(value.st_mode):
                include_subtree = included and not (source_package and p.name == '__pycache__')
                if include_subtree:
                    result[rel + '/'] = ['directory', value.st_mode & 0o777]
                # Keep checking filesystem entries, even in excluded caches.
                # Never expand a directory before checking its type.
                visit(p, include_subtree)
            else:
                raise ValueError(f'Unsupported filesystem object: {rel}')
    visit(root)
    return result


def portable_path_key(rel):
    return tuple(unicodedata.normalize('NFC', part).casefold()
                 for part in rel.rstrip('/').split('/'))


def validate_package_paths(package):
    """Check source entries against Windows filename rules on every host."""
    devices = {'CON', 'PRN', 'AUX', 'NUL', 'CONIN$', 'CONOUT$'}
    devices.update(prefix + number for prefix in ('COM', 'LPT')
                   for number in '123456789¹²³')
    seen = {}
    for rel in package:
        # Source snapshots include directory entries, so aliases in ancestor
        # components are caught even when their leaf filenames differ.
        key = portable_path_key(rel)
        if key in seen:
            raise ValueError(f'Nonportable package path alias: {seen[key]!r} and {rel!r}')
        seen[key] = rel
        for part in rel.rstrip('/').split('/'):
            # A DOS device remains reserved with an extension. Win32 also
            # ignores spaces immediately before that extension.
            stem = part.split('.', 1)[0].rstrip(' ').upper()
            if (part.endswith((' ', '.')) or stem in devices
                    or any(ord(c) < 32 or c in '<>:"\\|?*' for c in part)):
                raise ValueError(f'Nonportable package path: {rel!r}')


def validate_update_aliases(before, package):
    """Check new files and necessary parent directories against retained paths.

    Native Path.exists checks cannot detect portable aliases on case-sensitive
    filesystems. Do not reject unrelated existing local content that the
    non-pruning installer does not touch.
    """
    retained = {}
    for rel in before:
        retained.setdefault(portable_path_key(rel), []).append(rel)
    planned = set()
    for rel in package:
        if rel.endswith('/') or rel == '.DS_Store':
            continue
        planned.add(rel)
        for parent in Path(rel).parents:
            if parent == Path('.'):
                break
            planned.add(parent.as_posix() + '/')
    for rel in sorted(planned):
        for existing in retained.get(portable_path_key(rel), ()):
            if existing != rel and existing.rstrip('/') != rel.rstrip('/'):
                raise ValueError(f'Target path alias: {existing!r} conflicts with {rel!r}')


def read_marker(path, expected):
    """Interpret only the ownership bytes hashed into the installation plan."""
    no_symlinks(path)
    raw = bytearray()
    value = checked_lstat(path)
    if not stat.S_ISREG(value.st_mode):
        raise ValueError('Ownership marker is not a regular file.')
    if snapshot_digest(path, value, capture=raw) != expected:
        raise ValueError('Ownership marker changed after planning.')
    try:
        return json.loads(raw.decode('utf-8'), object_pairs_hook=unique_marker_pairs)
    except RecursionError as error:
        raise ValueError('Ownership marker nesting is too deep.') from error


def verify_stage(stage, before, package, writes, marker_bytes):
    """Check the actual replacement, not just unchanged source/target trees.

    Copy operations can fail silently or produce unexpected output. Build the
    expected tree from the plan so neither corrupt package bytes nor lost local
    files can be promoted. New directory/marker modes follow the local umask;
    modes on copied files and preexisting entries must remain as planned.
    """
    expected = dict(before)
    for rel in writes:
        expected[rel] = [package[rel][0], before.get(rel, package[rel])[1]]
        for parent in Path(rel).parents:
            if parent == Path('.'):
                break
            expected.setdefault(parent.as_posix() + '/', ['directory', None])
    expected[MARKER] = [digest(marker_bytes), before.get(MARKER, [None, None])[1]]
    actual = snapshot(stage)
    if (actual.keys() != expected.keys() or any(
            actual[rel][0] != value[0]
            or (value[1] is not None and actual[rel][1] != value[1])
            for rel, value in expected.items())):
        raise ValueError('Staged installation does not match the plan; original retained.')


def namespace_contains(parent, child):
    # Treat case/Unicode-normalization aliases conservatively even on a
    # case-sensitive host: custom roots may live on a case-insensitive volume.
    def parts(path):
        return tuple(unicodedata.normalize('NFC', part).casefold()
                     for part in path.parts)
    prefix = parts(parent)
    return parts(child)[:len(prefix)] == prefix


def validate_namespaces(root, target):
    backup = root.parent / '.nep7une-skill-backups'
    if namespace_contains(target, root):
        raise ValueError('Target must not contain the skills root namespace.')
    if (namespace_contains(root, backup) or namespace_contains(backup, root)
            or namespace_contains(target, backup) or namespace_contains(backup, target)):
        raise ValueError('Backup namespace must be separate from skills root and target.')
    return backup


def validate(repo, source, target, root, skill, collection):
    if not SLUG.fullmatch(skill) or not SLUG.fullmatch(collection):
        raise ValueError('Skill and collection must be simple lowercase slugs.')
    # Match the registry's deliberately narrow top-level skill-list syntax only.
    # Do not parse arbitrary YAML, execute tags, or infer a filesystem path from input.
    registered = re.findall(r'^  - slug: ([a-z0-9-]+)\s*$',
                            (repo / 'registry.yaml').read_text(encoding='utf-8'), re.M)
    if skill not in registered:
        raise ValueError(f'Unregistered skill: {skill}')
    for path in (source, target, root):
        no_symlinks(path)
    if source.resolve() != repo / 'skills' / skill or not (source / 'SKILL.md').is_file():
        raise ValueError('Skill source does not match the registered directory.')
    if target.name != skill:
        raise ValueError(f'Target must be a dedicated directory named {skill}.')
    if target in (Path('/'), Path.home().resolve(), root, repo) or target in repo.parents or repo in target.parents:
        raise ValueError('Refusing a broad target or a path within the source checkout.')
    validate_namespaces(root, target)
    if target.exists() and not target.is_dir():
        raise ValueError('Target is not a directory.')


def check_backup_root(root, target):
    backup_root = validate_namespaces(root, target)
    no_symlinks(backup_root)
    if backup_root.exists() and not backup_root.is_dir():
        raise ValueError(f'Backup location is not a directory: {backup_root}')
    return backup_root


def install(repo, source, target, root, skill, collection, dry_run=False):
    repo = Path(repo).resolve()
    source = Path(os.path.abspath(source))
    target = Path(os.path.abspath(target))
    root = Path(os.path.abspath(root))
    validate(repo, source, target, root, skill, collection)
    before = snapshot(target)
    package = snapshot(source, source_package=True)
    validate_package_paths(package)
    # Reserve the top-level metadata namespace in both file and directory
    # form, regardless of case: the package may be installed on a
    # case-insensitive filesystem even if built on a case-sensitive one.
    if any(rel.split('/', 1)[0].casefold() == MARKER.casefold()
           for rel in package):
        raise ValueError('Source contains reserved ownership marker.')
    old = {}
    if before:
        marker = target / MARKER
        if MARKER not in before:
            raise ValueError('Nonempty target is not managed. Choose a new directory; migrate user files manually.')
        meta = read_marker(marker, before[MARKER][0])
        if not isinstance(meta, dict) or type(meta.get('schema')) is not int:
            raise ValueError('Invalid ownership marker.')
        if (meta.get('schema'), meta.get('skill'), meta.get('collection')) != (1, skill, collection):
            raise ValueError('Ownership marker does not match this skill/collection.')
        old = meta.get('files')
        if not isinstance(old, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in old.items()):
            raise ValueError('Invalid managed-file manifest.')
    validate_update_aliases(before, package)
    files = dict(old)
    writes = []
    messages = []
    for rel, value in package.items():
        if rel.endswith('/') or rel == '.DS_Store':
            continue
        dest = target / rel
        if dest.exists():
            if not dest.is_file():
                raise ValueError(f'File/directory conflict: {rel}')
            if rel not in before:
                raise ValueError(f'Target path alias differs from planned file: {rel}')
            if rel in STATE:
                messages.append(f'PRESERVE state: {rel}')
                continue
            current = before[rel][0]
            if current != value[0] and (rel not in old or old[rel] != current):
                raise ValueError(f'Locally modified or unmanaged file would be overwritten: {rel}')
        for parent in dest.parents:
            if parent == target:
                break
            if parent.exists():
                if not parent.is_dir():
                    raise ValueError(f'Parent is not a directory: {parent}')
                # Native case/normalization aliases may resolve despite having
                # a different spelling in the actual target directory entries.
                # Refuse at planning rather than discover this only in staging.
                if parent.relative_to(target).as_posix() + '/' not in before:
                    raise ValueError(f'Target path alias differs from planned directory: {parent}')
        writes.append(rel)
        files[rel] = value[0]
        messages.append(f'{"KEEP" if before.get(rel, [None])[0] == value[0] else "COPY"}: {rel}')
    up_to_date = bool(before) and files == old and all(
        before.get(rel, [None])[0] == package[rel][0] for rel in writes)
    # Validate the bytes of the planned ownership manifest before promising
    # COPY operations or creating staging/lock directories. A no-op reinstall
    # retains the existing marker, so it need not serialize a replacement.
    marker_bytes = None
    if not up_to_date:
        marker_bytes = (json.dumps({'schema': 1, 'skill': skill,
            'collection': collection, 'files': files}, indent=2) + '\n').encode('utf-8')
        if len(marker_bytes) > MAX_MARKER_BYTES:
            raise ValueError('Ownership marker exceeds byte limit.')
    for message in messages:
        print(message)
    print('Deletion policy: none. Unrelated and obsolete files are retained.')
    if target.exists() and not up_to_date:
        # An obstructed backup path makes this replacement impossible even
        # before any staging. Validate the same path during preview and install.
        check_backup_root(root, target)
    lock = target.with_name('.' + target.name + '.install-lock')
    if dry_run:
        if os.path.lexists(lock):
            raise ValueError(f'Installation lock already exists: {lock}')
        print('Dry run: no files, locks or directories written.')
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    stage = None
    backup = None
    recovery_required = False
    promoted = False
    lock.mkdir()  # Exclusive; stale locks require manual inspection, never auto-delete.
    try:
        validate(repo, source, target, root, skill, collection)
        if snapshot(target) != before or snapshot(source, source_package=True) != package:
            raise ValueError('Source or target changed during planning; no installation performed.')
        # Reinstalling the same package must not rename the active installation
        # or accumulate full backups. Preserve mutable state and permission-only
        # edits exactly as an ordinary update would. Recheck under our lock first.
        if up_to_date:
            print(f'Already up to date: {target}')
            return
        stage = Path(tempfile.mkdtemp(prefix='.' + skill + '.stage-', dir=target.parent))
        if target.exists():
            shutil.copytree(target, stage, dirs_exist_ok=True)
        for rel in writes:
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source / rel, dest)
            if rel in before:
                os.chmod(dest, before[rel][1])  # Preserve local permission-only edits.
        (stage / MARKER).write_bytes(marker_bytes)
        verify_stage(stage, before, package, writes, marker_bytes)
        if snapshot(target) != before or snapshot(source, source_package=True) != package:
            raise ValueError('Source or target changed during staging; original retained.')
        no_symlinks(target)
        if target.exists():
            backup_root = check_backup_root(root, target)
            backup_root.mkdir(parents=True, exist_ok=True)
            candidate = backup_root / (skill + '-' + uuid.uuid4().hex)
            try:
                os.rename(target, candidate)
            except OSError as error:
                raise OSError(
                    f'Backup rename failed; original installation not moved: {target}; '
                    f'attempted backup: {candidate}; OS error: {error}'
                ) from error
            backup = candidate  # Record a completed backup move, not a proposed path.
        try:
            os.rename(stage, target)
            stage = None
            promoted = True
        except BaseException as promotion_error:
            if backup is not None:
                # The original has already been moved out of its live path.
                # Keep the lock and staging evidence unless restoration succeeds.
                recovery_required = True
                try:
                    if os.path.lexists(target):
                        raise OSError('target exists; refusing automatic restoration')
                    os.rename(backup, target)
                except BaseException as rollback_error:
                    raise OSError(
                        f'Recovery required: promotion failed ({promotion_error}); '
                        f'rollback failed ({rollback_error}). Inspect target: {target}; '
                        f'backup: {backup}; stage: {stage}; lock: {lock}. '
                        'Do not retry or remove the lock before reviewing recovery state.'
                    ) from promotion_error
                recovery_required = False
                backup = None
                outcome = 'Update promotion failed; original installation restored'
            else:
                outcome = 'Fresh installation promotion failed; no installation promoted'
            if isinstance(promotion_error, OSError):
                raise OSError(
                    f'{outcome}: {target}; attempted stage: {stage}; '
                    f'OS error: {promotion_error}'
                ) from promotion_error
            raise
    finally:
        if not recovery_required:
            primary = sys.exc_info()[1]
            try:
                if stage is not None:
                    shutil.rmtree(stage)
                lock.rmdir()
            except OSError as cleanup_error:
                # Keep the lock if stage deletion fails. A successful swap
                # must be distinguished from a refused, uncommitted update.
                outcome = 'Installation promoted' if promoted else 'No installation promoted'
                original = f'; original error ({primary})' if primary is not None else ''
                raise CleanupError(
                    f'{outcome}; cleanup failed ({cleanup_error}){original}. '
                    f'Inspect target: {target}; backup: {backup}; stage: {stage}; lock: {lock}. '
                    'Do not retry or remove the lock before reviewing recovery state.'
                ) from (primary if primary is not None else cleanup_error)
    print(f'Installed: {target}')
    if backup is not None:
        print(f'Previous installation retained at: {backup}')


def main():
    # A redirected legacy-encoded console may not represent a valid path.
    # Preserve its encoding, but never let path formatting turn a completed
    # installation into a refusal or obscure the original refusal reason.
    for stream in (sys.stdout, sys.stderr):
        if getattr(stream, 'errors', None) == 'strict':
            stream.reconfigure(errors='backslashreplace')
    p = argparse.ArgumentParser(description=__doc__)
    for arg in ('repo', 'source', 'target', 'root', 'skill', 'collection'):
        p.add_argument('--' + arg, required=True)
    p.add_argument('--dry-run', action='store_true')
    args = p.parse_args()
    try:
        install(**vars(args))
    except CleanupError as e:
        print(f'Installation cleanup incomplete: {e}', file=sys.stderr)
        return 1
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(f'Installation refused: {e}', file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
