#!/usr/bin/env python3
"""Read-only verification of a root-layout Git archive ZIP against a commit."""
import argparse
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path, PurePosixPath

LIMIT = 64 * 1024 * 1024
ROOT = Path(__file__).resolve().parents[1]


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(*args):
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
    return subprocess.check_output(['git', '-C', str(ROOT), *args], env=env, timeout=30)


def digest(stream):
    h = hashlib.sha256()
    stream.seek(0)
    total = 0
    for block in iter(lambda: stream.read(65536), b''):
        total += len(block)
        require(total <= LIMIT, 'Archive exceeds 64 MiB')
        h.update(block)
    return h.hexdigest(), total


def verify(archive, commit):
    algorithm = git('rev-parse', '--show-object-format').strip().decode('ascii')
    require(algorithm in ('sha1', 'sha256'), 'Unsupported Git object format')
    length = hashlib.new(algorithm).digest_size * 2
    require(re.fullmatch('[0-9a-f]{%d}' % length, commit), 'Full lowercase commit ID required')
    require(git('rev-parse', '--verify', commit + '^{commit}').strip().decode('ascii') == commit,
            'Commit identity differs')
    files, directories = {}, set()
    for row in git('ls-tree', '-r', '-l', '-z', commit).split(b'\0'):
        if not row:
            continue
        metadata, raw_path = row.split(b'\t', 1)
        mode, kind, oid, size = metadata.decode('ascii').split()
        name = raw_path.decode('utf-8', errors='strict')
        require(kind == 'blob' and mode in ('100644', '100755'), 'Unsupported tree entry')
        require(name and '\\' not in name and all(
            p not in ('', '.', '..') for p in name.split('/')), 'Unsupported tree path')
        files[name] = (mode, oid, int(size))
        directories.update(str(p) + '/' for p in PurePosixPath(name).parents if str(p) != '.')
    require(files and sum(n for _, _, n in files.values()) <= LIMIT, 'Tree empty or exceeds 64 MiB')
    with open(archive, 'rb') as stream:
        before, size = digest(stream)
        with zipfile.ZipFile(stream) as z:
            require(z.comment == commit.encode('ascii'), 'ZIP commit comment does not match')
            seen, file_names, executables = set(), set(), []
            for member in z.infolist():
                name = member.filename
                require(name == member.orig_filename and name not in seen, 'Duplicate or altered ZIP path')
                seen.add(name)
                mode = member.external_attr >> 16
                if member.is_dir():
                    require(name in directories and member.file_size == 0 and
                            not (member.flag_bits & 1) and
                            (mode == 0 or (member.create_system == 3 and stat.S_ISDIR(mode))),
                            'Unexpected directory: ' + name)
                    with z.open(member) as entry:
                        require(entry.read(1) == b'', 'Directory has data')
                    continue
                require(name in files, 'Unexpected file: ' + name)
                expected_mode, oid, expected_size = files[name]
                require(member.file_size == expected_size and not (member.flag_bits & 1),
                        'Wrong size or encrypted member: ' + name)
                require(not (member.external_attr & 0x10) and
                        (member.create_system == 0 and mode == 0 and expected_mode == '100644'
                         or member.create_system == 3 and mode == int(expected_mode, 8)),
                        'Wrong regular/executable mode: ' + name)
                h = hashlib.new(algorithm)
                h.update(('blob %d\0' % expected_size).encode('ascii'))
                read = 0
                with z.open(member) as entry:
                    for block in iter(lambda: entry.read(65536), b''):
                        read += len(block)
                        require(read <= expected_size, 'Member exceeds expected size')
                        h.update(block)
                require(read == expected_size and h.hexdigest() == oid, 'Blob mismatch: ' + name)
                file_names.add(name)
                if expected_mode == '100755':
                    executables.append(name)
            require(file_names == set(files), 'Missing files: ' + ', '.join(sorted(set(files) - file_names)))
        require(digest(stream) == (before, size), 'Archive changed during verification')
    return dict(commit=commit, sha256=before, bytes=size, files=len(files),
                executable_files=sorted(executables))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--commit', required=True, help='full reviewed commit ID')
    args = parser.parse_args()
    try:
        print(json.dumps(verify(args.archive, args.commit), ensure_ascii=True, sort_keys=True))
        return 0
    except (ValueError, OSError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print('Archive verification failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
