"""Experimental QMD keyword prototype; public activation is blocked pending verified indexing."""
from __future__ import annotations
import hashlib
import json
import math
import os
from pathlib import Path
import subprocess
import stat
import queue
import re
import threading
import time
from types import SimpleNamespace
from typing import Dict, List, Optional
from urllib.parse import unquote, urlsplit

MAX_BYTES = 1_000_000
EXPERIMENT_MAX_DOCUMENTS = 2048
EXPERIMENT_MAX_SOURCE_BYTES = 2_000_000


def _bounded_run(argv, *, env=None, cwd=None, timeout=10, max_bytes=MAX_BYTES):
    """Bound stdout in bytes while reading; discard stderr rather than retaining it.

    No shell. Trusted executable only; this is not a hostile process sandbox.
    """
    if (type(timeout) not in (int, float) or timeout <= 0
            or timeout > threading.TIMEOUT_MAX or not math.isfinite(timeout)):
        raise ValueError('invalid timeout budget')
    if type(max_bytes) is not int or max_bytes < 0:
        raise ValueError('invalid output byte budget')
    env = dict(os.environ if env is None else env)
    for key in ['NODE_OPTIONS', 'NODE_PATH']:
        env.pop(key, None)
    chunks = queue.Queue(maxsize=2)
    stop = threading.Event()
    p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL, env=env, cwd=cwd)
    def read_stdout():
        try:
            while not stop.is_set():
                part = p.stdout.read(4096)
                while not stop.is_set():
                    try:
                        chunks.put(part, timeout=0.05)
                        break
                    except queue.Full:
                        pass
                if not part:
                    break
        finally:
            p.stdout.close()
    worker = None
    try:
        try:
            worker = threading.Thread(target=read_stdout, daemon=True)
            worker.start()
        except RuntimeError as error:
            # Thread-resource failure is an unavailable runner, not a source
            # parsing failure. The child is already owned by this scope.
            raise OSError('unable to start stdout reader') from error
        end, data = time.monotonic() + timeout, bytearray()
        while True:
            remaining = end - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            try:
                chunk = chunks.get(timeout=remaining)
            except queue.Empty:
                raise subprocess.TimeoutExpired(argv, timeout)
            if not chunk:
                break
            if len(data) + len(chunk) > max_bytes:
                raise ValueError('stdout limit exceeded')
            data.extend(chunk)
        code = p.wait(timeout=max(0.001, end-time.monotonic()))
        if code:
            raise subprocess.CalledProcessError(code, argv)
        return SimpleNamespace(stdout=data.decode('utf-8', errors='strict'))
    finally:
        stop.set()
        if p.poll() is None:
            p.kill()
        p.wait(timeout=5)
        if worker is not None and worker.ident is not None:
            worker.join(timeout=1)
        else:
            # No reader took ownership of stdout.
            p.stdout.close()


def search(query: str, **kwargs) -> dict:
    """Public adapter: QMD execution blocked pending trusted index binding workflow.

    Enabling QMD is not supported yet. Only explicit-scope literal fallback runs.
    _search_experiment is test-only, never a production activation mechanism.
    """
    requested = kwargs.pop('enabled', False)
    result = _search_experiment(query, enabled=False, **kwargs)
    if requested:
        result['reason'] = 'qmd-experimental-index-binding-unimplemented'
    return result


def _is_within(path: Path, root: Path) -> bool:
    """Lexical containment for already-canonical paths, compatible with Python 3.8."""
    try:
        path.relative_to(root)
    except ValueError:
        return False
    return True


def _read(root: Path, relative: str) -> str:
    """Return a bounded stable regular-file snapshot, or refuse it.

    Path/descriptor checks detect replacement and ordinary concurrent writes.
    They are not writer exclusion against a malicious filesystem actor.
    """
    reference = Path(relative)
    parts = reference.parts
    # Windows rooted-relative and drive-relative paths are not is_absolute(),
    # but can reset the root when joined (including during synthetic staging).
    if reference.anchor or '..' in parts or not parts:
        raise ValueError('unsafe path')
    p = root / relative

    def fields(s):
        return (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns)

    def cross_fields(s):
        values = fields(s)
        # Windows path and descriptor ctime can mean creation/change time.
        if os.name == 'nt' and hasattr(s, 'st_birthtime_ns'):
            return values[:-1] + (s.st_birthtime_ns,)
        return values

    def checked_stat(path, directory=False):
        value = path.lstat()
        # Reject Windows junctions and other reparse points as well as symlinks.
        reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
        if stat.S_ISLNK(value.st_mode) or getattr(value, 'st_file_attributes', 0) & reparse:
            raise ValueError('symlink or reparse point')
        if not (stat.S_ISDIR(value.st_mode) if directory else stat.S_ISREG(value.st_mode)):
            raise ValueError('unavailable source')
        return value

    parents = [root] + [root.joinpath(*parts[:i]) for i in range(1, len(parts))]
    parent_ids = [(s.st_dev, s.st_ino) for s in
                  (checked_stat(parent, directory=True) for parent in parents)]
    before = checked_stat(p)
    if before.st_size > MAX_BYTES:
        raise ValueError('oversized source')
    if not _is_within(p.resolve(strict=True), root):
        raise ValueError('unavailable source')
    # Nonblocking avoids waiting on a FIFO substituted after the regular-file
    # check. NOFOLLOW adds a POSIX leaf safeguard; identity checks also run on
    # Windows, where these optional flags may not exist.
    flags = os.O_RDONLY + getattr(os, 'O_BINARY', 0)
    flags += getattr(os, 'O_NONBLOCK', 0) + getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(p, flags)
    # The outer scope owns fd even if wrapping it fails.
    try:
        with os.fdopen(fd, 'rb', closefd=False) as f:
            opened = os.fstat(f.fileno())
            if not stat.S_ISREG(opened.st_mode) or cross_fields(opened) != cross_fields(before):
                raise ValueError('source changed before read')
            raw = f.read(MAX_BYTES + 1)
            finished = os.fstat(f.fileno())
    finally:
        os.close(fd)
    after = checked_stat(p)
    final_parent_ids = [(s.st_dev, s.st_ino) for s in
                        (checked_stat(parent, directory=True) for parent in parents)]
    if (fields(opened) != fields(finished) or fields(before) != fields(after)
            or parent_ids != final_parent_ids):
        raise ValueError('source changed during read')
    if len(raw) > MAX_BYTES:
        raise ValueError('oversized source')
    return raw.decode('utf-8')


_SOURCE_LINE_ENDING = re.compile(r'\r\n|[\r\n]')


def _source_lines(text: str) -> List[str]:
    """Split physical Markdown lines, preserving Unicode separators in content."""
    lines = _SOURCE_LINE_ENDING.split(text)
    if lines[-1] == '':
        lines.pop()
    return lines


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode('utf-8')).hexdigest()


def _parse_response(payload: str):
    """Strict bounded JSON response; never accept ambiguous citation fields."""
    if not isinstance(payload, str) or len(payload) > MAX_BYTES or len(payload.encode('utf-8')) > MAX_BYTES:
        raise ValueError('oversized or invalid response')

    def unique_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError('duplicate response key')
            obj[key] = value
        return obj

    def finite_float(token):
        value = float(token)
        if not math.isfinite(value):
            raise ValueError('nonfinite response number')
        return value

    def reject_constant(token):
        raise ValueError('invalid JSON constant')

    def check_depth(value, depth=0):
        if depth > 64:
            raise ValueError('response nesting exceeds supported depth')
        if isinstance(value, dict):
            for child in value.values():
                check_depth(child, depth + 1)
        elif isinstance(value, list):
            for child in value:
                check_depth(child, depth + 1)

    try:
        rows = json.loads(payload, object_pairs_hook=unique_pairs,
                          parse_float=finite_float, parse_constant=reject_constant)
        check_depth(rows)
    except RecursionError as error:
        raise ValueError('response nesting exceeds supported depth') from error
    return rows


def _search_experiment(query: str, *, root: Path, files: List[str], enabled: bool = False,
           indexed_hashes: Optional[Dict[str, str]] = None, collection: str = 'authorized',
           command: str = 'qmd', state_dir: Optional[Path] = None, limit: int = 5,
           runner=None) -> dict:
    """No installation, indexing, mutation, models or server. Root is explicit consent scope.

    indexed_hashes must come from a trusted successfully completed indexing workflow,
    not freshly computed and falsely labelled as indexed. Missing/stale snapshots fail
    closed to literal matching. Empty QMD results stay empty.
    """
    if not isinstance(query, str) or not query.strip() or len(query) > 512 or query.startswith('-'):
        raise ValueError('nonempty keyword query required; no option-like input')
    if type(limit) is not int or not 1 <= limit <= 20 or not collection or '/' in collection:
        raise ValueError('invalid limit or collection')
    root = Path(root).resolve(strict=True)
    documents, unavailable = {}, []
    def read_sources():
        for name in dict.fromkeys(files):
            try:
                yield name, _read(root, name)
            except (OSError, ValueError, UnicodeError):
                unavailable.append(name)
    def literal(reason, source_items=None):
        hits = []
        folded_query = query.casefold()
        for name, text in documents.items() if source_items is None else source_items:
            # Still consume every requested source after the hit limit so missing,
            # oversized, invalid-UTF-8 and unsafe paths keep their diagnostics.
            if len(hits) == limit:
                continue
            lines = _source_lines(text)
            for i, line in enumerate(lines):
                if folded_query in line.casefold():
                    hits.append({'file': name, 'line': i + 1, 'text': '\n'.join(lines[max(0,i-1):i+2])})
                    break
        return {'mode': 'literal', 'reason': reason, 'hits': hits, 'unavailable': unavailable}
    if not enabled:
        # The public adapter always takes this path. Stream source contents instead
        # of retaining the complete corpus; the per-file byte limit still applies.
        return literal('qmd-disabled', read_sources())
    def fresh_literal(reason):
        # Release the captured experimental corpus before streaming fresh source
        # contents. Preserve the public literal path and its diagnostics.
        documents.clear()
        unavailable.clear()
        return literal(reason, read_sources())

    if len(files) > EXPERIMENT_MAX_DOCUMENTS:
        return fresh_literal('experimental-source-budget-exceeded')
    total = 0
    for name, source in read_sources():
        total += len(name.encode('utf-8')) + len(source.encode('utf-8'))
        if total > EXPERIMENT_MAX_SOURCE_BYTES:
            return fresh_literal('experimental-source-budget-exceeded')
        documents[name] = source
    hashes = {name: _hash(text) for name, text in documents.items()}
    if unavailable or hashes != indexed_hashes:
        return literal('index-snapshot-missing-or-stale')
    if state_dir is None:
        return literal('private-state-not-configured')
    state = Path(state_dir).resolve()
    if _is_within(state, root) or not state.is_dir():
        return literal('unsafe-state-directory')
    env = dict(os.environ, INDEX_PATH=str(state / 'index.sqlite'),
               QMD_CONFIG_DIR=str(state / 'config'), XDG_CACHE_HOME=str(state / 'cache'))
    try:
        p = (runner or _bounded_run)([command, 'search', query, '--json', '-n', str(limit), '-c', collection],
                   timeout=10, env=env, cwd=str(state))
        rows = _parse_response(p.stdout)
        if not isinstance(rows, list) or len(rows) > limit:
            raise ValueError('invalid response')
        hits, seen = [], set()
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get('file'), str):
                raise ValueError('invalid result')
            citation = row['file']
            # urlsplit silently removes some raw control characters and
            # unquote defaults to replacement decoding for invalid UTF-8.
            # Neither may turn malformed evidence into an authorized name.
            if (citation[:6].lower() != 'qmd://'
                    or any(ord(char) < 32 or ord(char) == 127 for char in citation)
                    or '?' in citation or '#' in citation):
                raise ValueError('invalid citation URI')
            uri = urlsplit(citation)
            if (uri.scheme != 'qmd' or uri.netloc != collection
                    or not uri.path.startswith('/') or uri.path.startswith('//')
                    or re.search(r'%(?![0-9a-fA-F]{2})', uri.path)):
                raise ValueError('invalid citation URI')
            name = unquote(uri.path[1:], errors='strict')
            if name not in documents:
                raise ValueError('out-of-scope result')
            line = row.get('line')
            if type(line) is not int or line < 1:
                raise ValueError('invalid source line')
            original = _read(root, name)
            if _hash(original) != hashes[name]:
                raise ValueError('source changed during search')
            lines = _source_lines(original)
            if line > len(lines):
                raise ValueError('source line unavailable')
            # A valid index hash and in-range line alone do not establish
            # that the citation actually supports a literal keyword query.
            # Do not guess at another line or trust search-engine snippets.
            if query.casefold() not in lines[line - 1].casefold():
                raise ValueError('source line does not contain literal query')
            if name not in seen:
                hits.append({'file': name, 'line': line, 'text': '\n'.join(lines[max(0,line-2):line+1])})
                seen.add(name)
        # Check EVERY authorized source even for empty results or non-hit changes.
        if {name: _hash(_read(root, name)) for name in dict.fromkeys(files)} != hashes:
            raise ValueError('authorized source set changed during search')
        return {'mode': 'qmd-keyword', 'reason': None, 'hits': hits, 'unavailable': unavailable}
    except (OSError, subprocess.SubprocessError, ValueError, UnicodeError, TypeError):
        # Re-read sources so fallback does not serve the pre-search snapshot after a race.
        return fresh_literal('qmd-failed-or-source-unverified')
