#!/usr/bin/env python3
"""Compare native installer rehearsal receipts against one reviewed ZIP."""
import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
import sys
import zipfile

sys.dont_write_bytecode = True
from verify_release_zip import digest, git, require, verify

SKILLS = ('knowledge-canvas-sync', 'obsidian-wiki-skill', 'server-ops-skill')
MODES = {'Darwin': ('codex', 'hermes', 'openclaw'),
         'Linux': ('codex', 'hermes', 'openclaw'), 'Windows': ('native-python',)}
MAX_RECEIPT = 65536


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, 'Duplicate JSON key: ' + key)
        obj[key] = value
    return obj


def encoded(obj):
    return json.dumps(obj, sort_keys=True, allow_nan=False)


def aggregate(archive, commit, paths):
    identity = verify(archive, commit)
    tree = git('ls-tree', '-r', '--name-only', '-z', commit).decode('utf8').split('\0')
    counts = {s: sum(p.startswith('skills/' + s + '/') for p in tree) for s in SKILLS}
    require(all(counts.values()), 'Missing skill in reviewed tree')
    accepted = {}
    for path in paths:
        with path.open('rb') as stream:
            raw = stream.read(MAX_RECEIPT + 1)
        require(len(raw) <= MAX_RECEIPT, 'Receipt exceeds size limit')
        receipt = json.loads(raw.decode('utf8'), object_pairs_hook=unique_object)
        require(isinstance(receipt, dict) and set(receipt) == {
            'schema', 'archive', 'checks', 'platform', 'python',
            'dependencies_checked', 'runtime_activation_checked'}, 'Invalid receipt fields')
        require(type(receipt['schema']) is int and receipt['schema'] == 1, 'Unexpected receipt schema')
        require(encoded(receipt['archive']) == encoded(identity), 'Receipt archive identity differs')
        require(receipt['dependencies_checked'] is False and receipt['runtime_activation_checked'] is False,
                'Unsupported runtime or dependency claim')
        platform = receipt['platform']
        require(isinstance(platform, str) and platform in MODES, 'Unsupported receipt platform')
        require(platform not in accepted, 'Duplicate platform receipt: ' + platform)
        require(isinstance(receipt['python'], str) and re.fullmatch(r'\d+\.\d+\.\d+', receipt['python']),
                'Invalid Python version')
        expected = {(mode, skill) for mode in MODES[platform] for skill in SKILLS}
        rows = receipt['checks']
        require(isinstance(rows, list) and len(rows) == len(expected), 'Incomplete installer matrix')
        for row in rows:
            require(isinstance(row, dict) and set(row) == {
                'installer', 'skill', 'files', 'preview', 'install', 'reinstall'}, 'Invalid check fields')
            require(isinstance(row['installer'], str) and isinstance(row['skill'], str), 'Invalid check identity')
            check = (row['installer'], row['skill'])
            require(check in expected, 'Unexpected or duplicate installer check')
            require(type(row['files']) is int and row['files'] == counts[row['skill']], 'Installed file count differs')
            require(all(row[k] is True for k in ('preview', 'install', 'reinstall')), 'Installer check failed')
            expected.remove(check)
        require(not expected, 'Incomplete installer matrix')
        accepted[platform] = dict(python=receipt['python'], combinations=len(rows),
                                  receipt_sha256=hashlib.sha256(raw).hexdigest())
    with archive.open('rb') as stream:
        require(digest(stream) == (identity['sha256'], identity['bytes']), 'Archive changed during aggregation')
    missing = sorted(set(MODES) - set(accepted))
    return dict(schema=1, archive=identity, platforms=accepted, missing_platforms=missing,
                complete=not missing, combinations=sum(v['combinations'] for v in accepted.values()),
                dependencies_checked=False, runtime_activation_checked=False,
                native_execution_authenticated=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('receipts', nargs='+', type=Path)
    args = parser.parse_intermixed_args()
    try:
        report = aggregate(args.archive, args.commit, args.receipts)
        print(encoded(report))
        return 0 if report['complete'] else 2
    except (ValueError, OSError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print('Receipt aggregation failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
