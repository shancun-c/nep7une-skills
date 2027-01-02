#!/usr/bin/env python3
"""Make a deterministic stored Git ZIP and rehearse or aggregate it offline."""
import argparse
import json
import hashlib
import re
from pathlib import Path
import subprocess
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True
from verify_release_zip import git, require
from rehearse_release_zip import rehearse
from aggregate_release_receipts import aggregate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--aggregate', nargs='+', type=Path, metavar='RECEIPT')
    args = parser.parse_args()
    try:
        algorithm = git('rev-parse', '--show-object-format').strip().decode('ascii')
        require(algorithm in ('sha1', 'sha256'), 'Unsupported Git object format')
        length = hashlib.new(algorithm).digest_size * 2
        require(re.fullmatch('[0-9a-f]{%d}' % length, args.commit), 'Full lowercase commit ID required')
        require(git('rev-parse', '--verify', args.commit + '^{commit}').strip().decode('ascii') == args.commit,
                'Commit identity differs')
        # -0 stores entries, avoiding cross-runner differences in Deflate.
        # Verify the archive against the exact commit before extracting it.
        with tempfile.TemporaryDirectory() as temp:
            archive = Path(temp).resolve() / 'candidate.zip'
            git('-c', 'core.autocrlf=false', '-c', 'core.eol=lf',
                'archive', '--format=zip', '-0', '--output=' + str(archive), args.commit)
            with zipfile.ZipFile(archive) as z:
                require(all(m.compress_type == zipfile.ZIP_STORED for m in z.infolist()),
                        'Expected stored ZIP entries')
            report = (aggregate(archive, args.commit, args.aggregate)
                      if args.aggregate else rehearse(archive, args.commit))
            print(json.dumps(report, sort_keys=True, allow_nan=False))
            return 2 if args.aggregate and not report['complete'] else 0
    except (ValueError, OSError, KeyError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print('Checkout rehearsal failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
