"""Synthetic-only index build/inspection experiment; NEVER enables public QMD search.

Content-table verification is not complete FTS verification. No readiness claim.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import tempfile
import uuid
from contextlib import contextmanager, closing
try:
    from .qmd_keyword import (_read, _hash, _bounded_run, _is_within,
                              EXPERIMENT_MAX_DOCUMENTS, EXPERIMENT_MAX_SOURCE_BYTES)
except ImportError:
    from qmd_keyword import (_read, _hash, _bounded_run, _is_within,
                             EXPERIMENT_MAX_DOCUMENTS, EXPERIMENT_MAX_SOURCE_BYTES)


INDEX_MAX_BYTES = 64 * 1024 * 1024
BUILD_MAX_DOCUMENTS = EXPERIMENT_MAX_DOCUMENTS
BUILD_MAX_SOURCE_BYTES = EXPERIMENT_MAX_SOURCE_BYTES


def require_regular(info):
    if (not stat.S_ISREG(info.st_mode) or
            getattr(info, 'st_file_attributes', 0) & getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)):
        raise ValueError('identity requires a regular file (not a reparse point)')


@contextmanager
def open_regular(path):
    # A substituted FIFO must not wait for another process to open it.
    # NOFOLLOW is a POSIX leaf safeguard, not parent-directory writer exclusion.
    flags = (os.O_RDONLY + getattr(os, 'O_BINARY', 0) + getattr(os, 'O_NONBLOCK', 0)
             + getattr(os, 'O_NOFOLLOW', 0))
    fd = os.open(path, flags)
    try:
        opened = os.fstat(fd)
        require_regular(opened)
        with os.fdopen(fd, 'rb', closefd=False) as stream:
            yield stream, opened
    finally:
        os.close(fd)


def identity(path, *, max_bytes=None):
    """Hash a regular file, optionally with an enforced streaming byte budget.

    Stat and descriptor checks detect ordinary replacement/growth. They do not
    make opening paths safe against a malicious concurrent filesystem writer.
    """
    if max_bytes is not None and (type(max_bytes) is not int or max_bytes < 0):
        raise ValueError('invalid identity byte budget')
    path = Path(path)
    if path.is_symlink():
        raise ValueError('symlink identity forbidden')
    before = path.stat()
    require_regular(before)
    if max_bytes is not None and before.st_size > max_bytes:
        raise ValueError('identity byte budget exceeded')
    fields = lambda s: (s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns)
    # Windows path stat and descriptor fstat can give st_ctime different
    # meanings (creation versus change time). Compare birth time across APIs,
    # but retain ctime in each API's before/after mutation check below.
    def cross_fields(s):
        values = fields(s)
        if os.name == 'nt' and hasattr(s, 'st_birthtime_ns'):
            return values[:-1] + (s.st_birthtime_ns,)
        return values
    digest = hashlib.sha256()
    total = 0
    with open_regular(path) as (f, opened):
        if cross_fields(opened) != cross_fields(before):
            raise ValueError('file changed before inspection')
        while True:
            read_size = 65536 if max_bytes is None else min(65536, max_bytes-total+1)
            block = f.read(read_size)
            if not block:
                break
            total += len(block)
            if max_bytes is not None and total > max_bytes:
                raise ValueError('identity byte budget exceeded')
            digest.update(block)
        finished = os.fstat(f.fileno())
    after = path.stat()
    require_regular(after)
    if path.is_symlink() or fields(opened) != fields(finished) or fields(before) != fields(after):
        raise ValueError('file changed during inspection')
    return {'path': str(path.resolve()), 'stat': list(fields(after)), 'sha256': digest.hexdigest()}


# Includes JSON escaping of explicitly scoped filenames; not an OS memory bound.
METADATA_MAX_BYTES = 16 * 1024 * 1024


def metadata_identity(path):
    return identity(path, max_bytes=METADATA_MAX_BYTES)


def capture_metadata(path, *, expected=None, label='metadata'):
    """Bind bounded, regular-file bytes actually consumed to their identity.

    Identity checks alone followed by a pathname read can block on a newly
    substituted FIFO, or parse bytes not represented by the checked digest.
    This is not writer exclusion or authentication against a rewritten stamp.
    """
    stamp = metadata_identity(path)
    if expected is not None and stamp != expected:
        raise ValueError(label+' replaced or changed')
    with open_regular(path) as (source, opened):
        if opened.st_size > METADATA_MAX_BYTES:
            raise ValueError(label+' byte budget exceeded')
        raw = source.read(METADATA_MAX_BYTES+1)
    if len(raw) > METADATA_MAX_BYTES:
        raise ValueError(label+' byte budget exceeded')
    if (len(raw) != stamp['stat'][2] or hashlib.sha256(raw).hexdigest() != stamp['sha256']
            or metadata_identity(path) != stamp):
        raise ValueError(label+' changed while capturing')
    return stamp, raw


def load_metadata(path, *, expected=None, label='metadata'):
    stamp, raw = capture_metadata(path, expected=expected, label=label)
    def unique_pairs(pairs):
        obj = {}
        for key, value in pairs:
            if key in obj:
                raise ValueError(label+' duplicate JSON key')
            obj[key] = value
        return obj
    try:
        value = json.loads(raw.decode('utf-8'), object_pairs_hook=unique_pairs)
    except RecursionError as error:
        raise ValueError(label+' nesting exceeds supported depth') from error
    if not isinstance(value, dict):
        raise ValueError(label+' must be a JSON object')
    return stamp, value


def index_identity(path):
    """Apply the synthetic SQLite size ceiling before and during every hash."""
    return identity(path, max_bytes=INDEX_MAX_BYTES)


def reject_sidecars(index):
    """Never treat main-file identity as complete when ANY SQLite sidecar exists."""
    for suffix in ['-wal', '-shm', '-journal']:
        p=Path(str(index)+suffix)
        # exists() follows the target; on Windows a dangling junction is
        # neither existent by that test nor an ordinary symlink. Only a missing
        # directory entry is acceptable. Other inspection errors propagate.
        try:
            p.lstat()
        except FileNotFoundError:
            continue
        raise ValueError('SQLite sidecar present: '+suffix)


@contextmanager
def checked_index_snapshot(manifest):
    """Inspect copied main bytes immutably; never let SQLite merge an unbound WAL.

    This verifies a bounded snapshot, not a lock on live writer processes.
    """
    index=Path(manifest['index']['path'])
    reject_sidecars(index)
    if index_identity(index)!=manifest['index']:raise ValueError('index identity mismatch')
    with open_regular(index) as (source, opened):
        if opened.st_size > INDEX_MAX_BYTES:raise ValueError('synthetic index grew beyond 64 MiB')
        raw=source.read(INDEX_MAX_BYTES+1)
    if len(raw)>INDEX_MAX_BYTES:raise ValueError('synthetic index grew beyond 64 MiB')
    if hashlib.sha256(raw).hexdigest()!=manifest['index']['sha256']:
        raise ValueError('copied index does not match manifest')
    reject_sidecars(index)
    if index_identity(index)!=manifest['index']:raise ValueError('index changed during copy')
    with tempfile.TemporaryDirectory(prefix='qmd-checked-index-') as tmp:
        copy=Path(tmp)/'snapshot.sqlite';copy.write_bytes(raw)
        with closing(sqlite3.connect(copy.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
            yield db
    reject_sidecars(index)
    if index_identity(index)!=manifest['index']:raise ValueError('index changed during verification')


def inspect_content_scope(db, before, collection):
    """Bound rows before retaining names; count ordinary small coverage gaps."""
    observed, changed = set(), set()
    count = unexpected = duplicate = 0
    for col,name,body in db.execute('SELECT d.collection,d.path,c.doc FROM documents d LEFT JOIN content c ON d.hash=c.hash WHERE d.active=1'):
        if body is None:
            raise ValueError("active document missing content")
        count+=1
        if count>BUILD_MAX_DOCUMENTS:
            raise ValueError('synthetic indexed document budget exceeded')
        if col!=collection:
            unexpected+=1
            continue
        if name not in before:
            unexpected+=1
        if name in observed:
            duplicate+=1
        observed.add(name)
        if name in before and before[name]!=body:
            changed.add(name)
    missing=len(before.keys()-observed)
    if missing or unexpected or changed or duplicate or count!=len(before):
        # No paths or text are returned from the index audit.
        raise ValueError('actual indexed content differs from authorized snapshot '
                         f'(missing={missing}, unexpected={unexpected}, '
                         f'changed={len(changed)}, duplicate={duplicate})')
    expected_content=set(before.values())
    stored=set()
    for i,(body,) in enumerate(db.execute('SELECT doc FROM content'),1):
        if i>BUILD_MAX_DOCUMENTS:
            raise ValueError('synthetic stored content budget exceeded')
        if body not in expected_content:
            raise ValueError('unexpected stored content')
        stored.add(body)
    if stored!=expected_content:
        raise ValueError('unexpected stored content')
    remaining={collection+'/'+name for name in before}
    for (path,) in db.execute('SELECT filepath FROM documents_fts'):
        if path not in remaining:
            raise ValueError('unexpected FTS scope (non-ASCII names unsupported in this prototype)')
        remaining.remove(path)
    if remaining:
        raise ValueError('unexpected FTS scope (non-ASCII names unsupported in this prototype)')


def build_synthetic(*, root, files, collection, command, state_dir,
                    synthetic_data_confirmed=False):
    """Explicit developer harness only, fail closed unless synthetic scope confirmed.

    Fresh generation avoids old/untrusted config and hooks. No update, models or server.
    Failure leaves generation for diagnosis; never activates or silently reuses it.
    """
    if not synthetic_data_confirmed:
        raise ValueError('this experimental builder accepts synthetic fixtures only')
    if not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', collection):
        raise ValueError('invalid collection')
    root = Path(root).resolve(strict=True)
    command = Path(command).resolve(strict=True)
    state = Path(state_dir).resolve(strict=True)
    if _is_within(state, root):
        raise ValueError('state must be outside source root')
    if len(files)>BUILD_MAX_DOCUMENTS:
        raise ValueError('synthetic build document budget exceeded')
    if len(files) != len(set(files)) or not files:
        raise ValueError('nonempty unique allowlist required')
    before, total = {}, 0
    for name in files:
        if not name.endswith('.md'):
            raise ValueError('only explicit Markdown fixtures supported')
        text=_read(root,name)
        total+=len(name.encode('utf-8'))+len(text.encode('utf-8'))
        if total>BUILD_MAX_SOURCE_BYTES:
            raise ValueError('synthetic build cumulative source byte budget exceeded')
        before[name]=text
    generation = uuid.uuid4().hex
    work = Path(tempfile.mkdtemp(prefix='generation-'+generation+'-',dir=state))
    stage = work/'source';stage.mkdir(mode=0o700)
    for name,text in before.items():
        target=stage/name;target.parent.mkdir(parents=True,exist_ok=True)
        # Distinct allowlist strings can resolve to the same staged file
        # (dot components, case or filesystem normalization). Never overwrite
        # an earlier fixture or launch QMD on a collapsed allowlist.
        try:
            with target.open('xb') as stream:
                stream.write(text.encode('utf-8'))
        except FileExistsError as error:
            raise ValueError('synthetic staging path collision') from error
    for name in ['config','cache']:(work/name).mkdir(mode=0o700)
    index=work/'index.sqlite'
    env=dict(os.environ,INDEX_PATH=str(index),QMD_CONFIG_DIR=str(work/'config'),XDG_CACHE_HOME=str(work/'cache'))
    executable=identity(command)
    version=_bounded_run([str(command),'--version'],env=env,cwd=str(work)).stdout.strip()
    if version != 'qmd 2.8.3 (facd35e)':
        raise ValueError('unverified QMD version')
    _bounded_run([str(command),'collection','add',str(stage),'--name',collection],env=env,cwd=str(work),timeout=60)
    if any(_read(root,name)!=text for name,text in before.items()):
        raise ValueError('source changed while building')
    reject_sidecars(index)
    index_snapshot={'index':index_identity(index)}
    with checked_index_snapshot(index_snapshot) as db:
        db.execute('BEGIN')
        if db.execute('PRAGMA integrity_check').fetchone()!=('ok',):
            raise ValueError('SQLite integrity failure')
        cols=iter(db.execute('SELECT name,path,pattern,update_command FROM store_collections'))
        if next(cols,None)!=(collection,str(stage),'**/*.md',None) or next(cols,None) is not None:
            raise ValueError('collection scope/config mismatch')
        inspect_content_scope(db, before, collection)
    if identity(command)!=executable:
        raise ValueError('executable changed')
    # Closed-QMD experimental generations must have no live/journal sidecars.
    reject_sidecars(index)
    manifest={'schema':1,'generation':generation,'root':str(root),'staging_root':str(stage),
        'collection':collection,'qmd_version':version,'executable':executable,
        'sources':{n:_hash(t) for n,t in before.items()},'index':index_identity(index),
        'config':metadata_identity(work/'config'/'index.yml'),
        'status':'content-verified-experimental-NOT-search-ready',
        'unverified':['FTS normalized body/token equivalence','dependency tree identity','atomic source filesystem snapshot']}
    temp=work/'manifest.tmp'
    with temp.open('x',encoding='utf-8') as f:
        json.dump(manifest,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
    os.replace(temp,work/'manifest.json')
    return work/'manifest.json'


def verify_unchanged(manifest_path, *, expected=None):
    """Detect changes against one trusted manifest; does not authenticate a malicious manifest."""
    p=Path(manifest_path)
    _, m=load_metadata(p, expected=expected, label='manifest')
    if m['status']!='content-verified-experimental-NOT-search-ready':
        raise ValueError('unsupported acceptance status')
    reject_sidecars(m['index']['path'])
    for key in ['index','config','executable']:
        inspect = {'index': index_identity, 'config': metadata_identity, 'executable': identity}[key]
        if inspect(m[key]['path']) != m[key]:
            raise ValueError(key+' replaced or changed')
    if {n:_hash(_read(Path(m['root']),n)) for n in m['sources']} != m['sources']:
        raise ValueError('original source changed')
    if {n:_hash(_read(Path(m['staging_root']),n)) for n in m['sources']} != m['sources']:
        raise ValueError('staged source changed')
    reject_sidecars(m['index']['path'])
    return False  # Even intact experimental evidence is never production readiness.
