#!/usr/bin/env python3
"""Compare a GitHub-style source ZIP to a specific trusted Git commit."""
import argparse
import hashlib
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BLOCK = 64 * 1024


def git(*args):
    return subprocess.check_output(['git', *args], cwd=ROOT, timeout=15)


def expected_files(commit):
    algorithm = git('rev-parse', '--show-object-format').decode('ascii').strip()
    if algorithm not in ('sha1', 'sha256'):
        raise ValueError('unsupported Git object format')
    size = hashlib.new(algorithm).digest_size * 2
    if not re.fullmatch('[a-f0-9]{%d}' % size, commit):
        raise ValueError('--commit must be a full lowercase commit hash')
    if git('rev-parse', '--verify', commit + '^{commit}').strip().decode('ascii') != commit:
        raise ValueError('--commit must identify a commit, not a tag')
    expected = {}
    for entry in git('ls-tree', '-rlz', commit).split(b'\0'):
        if not entry:
            continue
        metadata, path = entry.split(b'\t', 1)
        mode, kind, digest, length = metadata.split()
        name = path.decode('utf-8')
        if kind != b'blob' or mode not in (b'100644', b'100755'):
            raise ValueError('unsupported tracked entry: ' + ascii(name))
        expected[name] = (int(mode, 8), digest.decode('ascii'), int(length))
    if not expected:
        raise ValueError('commit contains no files')
    return algorithm, expected


def verify(archive, algorithm, expected):
    files, seen, root = set(), set(), None
    directories = {
        '/'.join(parts[:i])
        for name in expected
        for parts in [name.split('/')]
        for i in range(1, len(parts))
    }
    for member in archive.infolist():
        name = member.orig_filename
        path = name[:-1] if member.is_dir() else name
        parts = path.split('/')
        if (name != member.filename or '\\' in name or ':' in name
                or any(p in ('', '.', '..') for p in parts)):
            raise ValueError('invalid ZIP path: ' + ascii(name))
        if path in seen:
            raise ValueError('duplicate ZIP path: ' + ascii(name))
        seen.add(path)
        if root is None:
            root = parts[0]
        if parts[0] != root:
            raise ValueError('ZIP must use one common root directory')
        relative = '/'.join(parts[1:])
        mode = member.external_attr >> 16
        if member.is_dir():
            if relative and relative not in directories:
                raise ValueError('unexpected ZIP directory: ' + ascii(relative))
            if stat.S_IFMT(mode) not in (0, stat.S_IFDIR):
                raise ValueError('non-directory ZIP entry: ' + ascii(relative))
            continue
        if relative not in expected:
            raise ValueError('unexpected ZIP file: ' + ascii(relative))
        expected_mode, digest, size = expected[relative]
        normal_modes = (0o644, 0o664) if expected_mode == 0o100644 else (0o755, 0o775)
        unix_mode = (member.create_system == 3 and stat.S_IFMT(mode) in (0, stat.S_IFREG)
                     and stat.S_IMODE(mode) in normal_modes)
        # git archive and GitHub store ordinary files without Unix mode metadata.
        implicit_non_executable = (expected_mode == 0o100644 and member.create_system == 0
                                   and mode == 0 and not member.external_attr & 0x10)
        if not (unix_mode or implicit_non_executable):
            raise ValueError('ZIP file mode differs: ' + ascii(relative))
        if member.file_size != size:
            raise ValueError('ZIP file size differs: ' + ascii(relative))
        h = hashlib.new(algorithm)
        h.update(('blob %d\0' % size).encode('ascii'))
        total = 0
        with archive.open(member) as f:
            for block in iter(lambda: f.read(BLOCK), b''):
                total += len(block)
                if total > size:
                    raise ValueError('ZIP file exceeds its expected size: ' + ascii(relative))
                h.update(block)
        if total != size or h.hexdigest() != digest:
            raise ValueError('ZIP file bytes differ: ' + ascii(relative))
        files.add(relative)
    missing = expected.keys() - files
    if missing:
        raise ValueError('ZIP is missing tracked files: ' + ascii(sorted(missing)[:5]))
    return len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commit', required=True, help='full trusted commit hash available in this checkout')
    parser.add_argument('zip_path', type=Path)
    args = parser.parse_args()
    try:
        algorithm, expected = expected_files(args.commit)
        with args.zip_path.open('rb') as f:
            with zipfile.ZipFile(f) as z:
                count = verify(z, algorithm, expected)
            f.seek(0)
            h = hashlib.sha256()
            for block in iter(lambda: f.read(BLOCK), b''):
                h.update(block)
            digest = h.hexdigest()
    except (OSError, ValueError, RuntimeError, NotImplementedError,
            subprocess.SubprocessError, zipfile.BadZipFile) as error:
        print('ZIP verification failed: ' + str(error), file=sys.stderr)
        return 1
    print('Verified {} tracked files at {}. ZIP SHA-256: {}'.format(count, args.commit, digest))
    return 0


if __name__ == '__main__':
    sys.exit(main())
