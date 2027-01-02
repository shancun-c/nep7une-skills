#!/usr/bin/env python3
"""Rehearse the exact reviewed ZIP in disposable native installer targets."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import stat
import subprocess
import sys
import tempfile
import zipfile

sys.dont_write_bytecode = True
from verify_release_zip import LIMIT, digest, require, verify


def snapshot(root):
    return {p.relative_to(root).as_posix(): p.read_bytes()
            for p in root.rglob('*') if p.is_file()}


def rehearse(archive, commit):
    # Copy first, then verify and extract only the private snapshot. A replacement
    # of the caller's path cannot substitute different installer code afterward.
    with tempfile.TemporaryDirectory() as temp:
        base = Path(temp).resolve()
        candidate = base / 'candidate.zip'
        with archive.open('rb') as source, candidate.open('xb') as target:
            total = 0
            for block in iter(lambda: source.read(65536), b''):
                total += len(block)
                require(total <= LIMIT, 'Archive exceeds 64 MiB')
                target.write(block)
        receipt = verify(candidate, commit)
        package = base / 'extracted package'
        package.mkdir()
        with zipfile.ZipFile(candidate) as z:
            names = set()
            for member in z.infolist():
                if member.is_dir():
                    continue
                path = package / member.filename
                path.parent.mkdir(parents=True, exist_ok=True)
                # Exclusive creation rejects native path aliases rather than
                # overwriting earlier verified members.
                with path.open('xb') as dst, z.open(member) as src:
                    shutil.copyfileobj(src, dst)
                if os.name != 'nt':
                    path.chmod(stat.S_IMODE(member.external_attr >> 16) or 0o644)
                names.add(member.filename)
        original = snapshot(package)
        require(set(original) == names, 'Extracted paths differ from verified ZIP')
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith('GIT_')}
        for key, name in (('HOME', 'isolated home'), ('USERPROFILE', 'isolated home'),
                          ('CODEX_HOME', 'isolated codex'), ('HERMES_HOME', 'isolated hermes')):
            env[key] = str(base / name)
        env['PYTHONDONTWRITEBYTECODE'] = '1'
        modes = ('native-python',) if os.name == 'nt' else ('codex', 'hermes', 'openclaw')
        bash = shutil.which('bash')
        if os.name != 'nt':
            require(bash and shutil.which('python3'), 'POSIX requires Bash and python3')
        sources = sorted(p for p in (package / 'skills').iterdir()
                         if (p / 'SKILL.md').is_file())
        require({p.name for p in sources} == {'obsidian-wiki-skill',
                'knowledge-canvas-sync', 'server-ops-skill'}, 'Unexpected skill set')
        checks = []
        for runtime in modes:
            root = base / runtime / 'skills space'
            for source in sources:
                skill = source.name
                target = root / 'nep7une-skills' / skill
                if runtime == 'native-python':
                    cmd = [sys.executable, str(package / 'installers/safe-install.py'),
                           '--repo', str(package), '--source', str(source),
                           '--root', str(root), '--target', str(target),
                           '--collection', 'nep7une-skills', '--skill', skill]
                else:
                    cmd = [bash, str(package / 'installers' / ('install-' + runtime + '.sh')),
                           '--skills-dir', str(root), '--skill', skill, '--skip-deps']

                def invoke(stage, *args):
                    result = subprocess.run(cmd + list(args), cwd=base, env=env,
                                            capture_output=True, timeout=30)
                    require(result.returncode == 0,
                            '{} / {} {} failed (exit {})'.format(
                                runtime, skill, stage, result.returncode))
                    return result.stdout

                invoke('preview', '--dry-run')
                require(not target.exists(), 'Preview created target')
                invoke('install')
                installed = snapshot(target)
                marker = json.loads(installed.pop('.nep7une-install.json'))
                require(installed == snapshot(source), 'Installed bytes differ')
                if os.name != 'nt':
                    require(all(stat.S_IMODE((target / name).stat().st_mode) ==
                                stat.S_IMODE((source / name).stat().st_mode)
                                for name in installed), 'Installed modes differ')
                require(marker['skill'] == skill and marker['files'] ==
                        {k: hashlib.sha256(v).hexdigest() for k, v in installed.items()},
                        'Ownership receipt differs')
                (target / 'local-retained.txt').write_bytes(b'local fixture only')
                before = snapshot(target)
                require(b'Already up to date' in invoke('reinstall') and
                        snapshot(target) == before, 'Reinstall changed installed bytes')
                checks.append(dict(installer=runtime, skill=skill, files=len(installed),
                                   preview=True, install=True, reinstall=True))
        require(snapshot(package) == original, 'Extracted source changed')
        with candidate.open('rb') as stream:
            require(digest(stream) == (receipt['sha256'], receipt['bytes']), 'Snapshot changed')
        with archive.open('rb') as stream:
            require(digest(stream) == (receipt['sha256'], receipt['bytes']), 'Input ZIP changed')
        return dict(schema=1, archive=receipt, platform=platform.system(),
                    python=platform.python_version(), checks=checks,
                    dependencies_checked=False, runtime_activation_checked=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--commit', required=True, help='full trusted reviewed commit ID')
    args = parser.parse_args()
    try:
        print(json.dumps(rehearse(args.archive, args.commit), sort_keys=True))
        return 0
    except (ValueError, KeyError, OSError, RuntimeError, NotImplementedError,
            zipfile.BadZipFile, subprocess.SubprocessError) as exc:
        print('Archive rehearsal failed: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
