"""Private synthetic generation verification. Not a production enablement API."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import stat
import tempfile
import time
from contextlib import closing
from .qmd_index_experiment import (identity, index_identity, verify_unchanged, reject_sidecars,
                                   checked_index_snapshot, metadata_identity, capture_metadata,
                                   load_metadata, BUILD_MAX_DOCUMENTS)
from .qmd_keyword import _bounded_run, _read, _hash, _is_within

# Matches the pinned 2.8.3 normalization contract, using JS Unicode Script
# properties rather than incomplete Python CJK ranges. No upstream JS is loaded.
NORMALIZER = r"""const fs=require('fs');const xs=JSON.parse(fs.readFileSync(process.argv[1],'utf8'));const re=/[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]+/gu;process.stdout.write(JSON.stringify(xs.map(x=>x.replace(re,s=>' '+Array.from(s).join(' ')+' '))));"""


def runtime_digest(root):
    """Hash every regular file and safe link in an explicitly supplied runtime tree."""
    root=Path(root).resolve(strict=True)
    out=[]
    # rglob follows Windows junctions that are not reported as symlinks.
    # Inspect each entry before listing descendants or hashing its bytes.
    directories=[root]
    while directories:
        for p in directories.pop().iterdir():
            info=p.lstat()
            name=p.relative_to(root).as_posix()
            if stat.S_ISLNK(info.st_mode):
                target=p.resolve(strict=True)
                if not _is_within(target, root):raise ValueError('runtime link escapes root')
                out.append([name,'symlink',os.readlink(p)])
            elif getattr(info,'st_file_attributes',0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
                raise ValueError('runtime reparse point forbidden')
            elif stat.S_ISREG(info.st_mode):
                out.append([name,'file',identity(p)['sha256']])
            elif stat.S_ISDIR(info.st_mode):
                directories.append(p)
            else:raise ValueError('unsupported runtime entry')
    # Preserve prior deterministic path ordering for ordinary trees.
    out.sort(key=lambda entry:Path(entry[0]))
    return {'root':str(root),'entries':len(out),'sha256':hashlib.sha256(json.dumps(out,ensure_ascii=True,separators=(',',':')).encode()).hexdigest()}



# Fixed experimental budgets, not caller-controlled production tuning.
NORMALIZER_BATCH_BYTES = 200000
NORMALIZER_TOTAL_BYTES = 2000000
NORMALIZER_TOTAL_OUTPUT_BYTES = 8000000
NORMALIZER_MAX_ROWS = 2048
NORMALIZER_MAX_BATCHES = 32
NORMALIZER_SECONDS = 10


def _normalize_rows(rows, node):
    """Bound whole-row batches, cumulative input/output, process count and deadline."""
    if len(rows) > NORMALIZER_MAX_ROWS:
        raise ValueError('normalizer row budget exceeded')
    batches, batch, batch_bytes, total = [], [], 2, 0
    for _, col, path, title, body in rows:
        values = [col+'/'+path, title, body]
        encoded = json.dumps(values, ensure_ascii=False).encode('utf-8')
        if len(encoded) > NORMALIZER_BATCH_BYTES:
            raise ValueError('normalizer single row exceeds batch budget')
        total += len(encoded)
        if total > NORMALIZER_TOTAL_BYTES:
            raise ValueError('normalizer cumulative input budget exceeded')
        extra = len(encoded)-2 + (2 if batch else 0)
        if batch and batch_bytes+extra > NORMALIZER_BATCH_BYTES:
            batches.append(batch)
            batch, batch_bytes = [], 2
            extra = len(encoded)-2
        batch.extend(values); batch_bytes += extra
    if batch:
        batches.append(batch)
    if len(batches) > NORMALIZER_MAX_BATCHES:
        raise ValueError('normalizer process budget exceeded')
    deadline = time.monotonic()+NORMALIZER_SECONDS
    normalized, output_bytes = [], 0
    with tempfile.TemporaryDirectory(prefix='qmd-normalize-') as tmp:
        p = Path(tmp)/'input.json'
        for values in batches:
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                raise ValueError('normalizer cumulative deadline exceeded')
            payload = json.dumps(values, ensure_ascii=False).encode('utf-8')
            if len(payload) > NORMALIZER_BATCH_BYTES:
                raise ValueError('normalizer batch budget exceeded')
            p.write_bytes(payload)
            result = _bounded_run([str(node), '-e', NORMALIZER, str(p)],
                timeout=remaining, max_bytes=min(1000000, NORMALIZER_TOTAL_OUTPUT_BYTES-output_bytes))
            output_bytes += len(result.stdout.encode('utf-8'))
            if output_bytes > NORMALIZER_TOTAL_OUTPUT_BYTES or time.monotonic() > deadline:
                raise ValueError('normalizer cumulative output/deadline exceeded')
            norm = json.loads(result.stdout)
            if not isinstance(norm, list) or len(norm) != len(values) or any(not isinstance(v, str) for v in norm):
                raise ValueError('normalizer response mismatch')
            normalized.extend(norm)
    return normalized


def verify_fts(manifest, node):
    """Compare exact normalized FTS stored rows and check FTS index structure in RAM."""
    index=Path(manifest['index']['path'])
    with checked_index_snapshot(manifest) as db:
        db.execute('BEGIN')
        # A regular table can imitate these rows and even accept the
        # integrity-check INSERT as ordinary data. Require a main-schema
        # virtual table with the FTS5 hidden command/rank columns before
        # treating the command as evidence of an actual full-text index.
        tables = list(db.execute("PRAGMA main.table_list('documents_fts')"))
        columns = list(db.execute("PRAGMA main.table_xinfo('documents_fts')"))
        hidden = {column[1] for column in columns if column[6] == 1}
        if (len(tables) != 1 or tables[0][:3] != ('main', 'documents_fts', 'virtual')
                or not {'documents_fts', 'rank'} <= hidden):
            raise ValueError('documents_fts must be an FTS5 virtual table')
        # A small DB can expand into many repeated document bodies in a join.
        # Enforce the normalization budgets before retaining each row in Python,
        # including an early scope check for duplicate or unexpected paths.
        sources=manifest['sources']
        if len(sources)>NORMALIZER_MAX_ROWS:
            raise ValueError('normalizer row budget exceeded')
        rows, observed, total = [], {}, 0
        for row in db.execute('SELECT d.id,d.collection,d.path,d.title,c.doc FROM documents d LEFT JOIN content c ON d.hash=c.hash WHERE d.active=1 ORDER BY d.id'):
            identifier,col,path,title,body=row
            if body is None:
                raise ValueError("active document missing content")
            if type(identifier) is not int or any(not isinstance(v,str) for v in (col,path,title,body)):
                raise ValueError('invalid indexed row')
            if (len(rows)>=len(sources) or col!=manifest['collection']
                    or path not in sources or path in observed):
                raise ValueError('indexed source scope mismatch')
            values=[col+'/'+path,title,body]
            if sum(len(v) for v in values)>NORMALIZER_BATCH_BYTES:
                raise ValueError('normalizer single row exceeds batch budget')
            size=len(json.dumps(values,ensure_ascii=False).encode('utf-8'))
            if size>NORMALIZER_BATCH_BYTES:
                raise ValueError('normalizer single row exceeds batch budget')
            total+=size
            if total>NORMALIZER_TOTAL_BYTES:
                raise ValueError('normalizer cumulative input budget exceeded')
            rows.append(row)
            observed[path]=body
        if set(observed)!=set(sources):
            raise ValueError('indexed source scope mismatch')
        # Ground expected content in authorized originals/manifest, NOT content.doc
        # alone: coherent modifications of content + FTS must still be rejected.
        for name,body in observed.items():
            if _hash(body)!=sources[name] or body!=_read(Path(manifest['root']),name) or body!=_read(Path(manifest['staging_root']),name):
                raise ValueError('indexed body differs from authorized source')
        expected_content=set(observed.values())
        stored=set()
        for i,(body,) in enumerate(db.execute('SELECT doc FROM content'),1):
            # The build audit limits stored rows too. Duplicate body values
            # under different hash keys must not bypass the count budget.
            if i>BUILD_MAX_DOCUMENTS:
                raise ValueError('synthetic stored content budget exceeded')
            if not isinstance(body,str) or body not in expected_content:
                raise ValueError('unexpected stored source content')
            stored.add(body)
        if stored!=expected_content:
            raise ValueError('unexpected stored source content')
        norm = _normalize_rows(rows, node)
        # Compare one FTS row at a time, including an explicit extra-row check;
        # do not materialize an unbounded list of mismatching results.
        actual=iter(db.execute('SELECT rowid,filepath,title,body FROM documents_fts ORDER BY rowid'))
        for i,row in enumerate(rows):
            if next(actual,None)!=(row[0],*norm[i*3:i*3+3]):
                raise ValueError('FTS normalized content mismatch')
        if next(actual,None) is not None:
            raise ValueError('FTS normalized content mismatch')
        # integrity-check is an INSERT command, so run only on an in-memory copy.
        copy=sqlite3.connect(':memory:')
        try:
            db.backup(copy)
            copy.execute("INSERT INTO documents_fts(documents_fts) VALUES('integrity-check')")
        finally:copy.close()
    # Recheck every original and staged source after all batches, including
    # documents verified before a concurrent writer changed them.
    for name, expected_hash in manifest['sources'].items():
        if (_hash(_read(Path(manifest['root']), name)) != expected_hash or
                _hash(_read(Path(manifest['staging_root']), name)) != expected_hash):
            raise ValueError('source changed during FTS check')
    if index_identity(index)!=manifest['index']:raise ValueError('index changed during FTS check')


def atomic_json(path,data):
    path=Path(path)
    fd,tmp=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        # The outer scope retains descriptor ownership even if fdopen fails.
        # Close before replacement or cleanup (Windows refuses to unlink open files).
        try:
            with os.fdopen(fd,'w',encoding='utf-8',closefd=False) as f:
                json.dump(data,f,ensure_ascii=False,indent=2);f.flush();os.fsync(f.fileno())
        finally:
            os.close(fd)
        os.replace(tmp,path)
    finally:
        if os.path.exists(tmp):os.unlink(tmp)


def attest(manifest_path, *, runtime_root):
    """Create evidence only. Does not select a generation or enable public search."""
    p=Path(manifest_path).resolve(strict=True)
    original,m=load_metadata(p,label='manifest')
    verify_unchanged(p,expected=original)
    runtime=runtime_digest(runtime_root)
    if not _is_within(Path(m['executable']['path']), Path(runtime['root'])):
        raise ValueError('QMD executable outside bound runtime')
    node=Path(shutil.which('node') or '').resolve(strict=True)
    node_id=identity(node)
    verify_fts(m,node)
    verify_unchanged(p,expected=original)
    if metadata_identity(p)!=original or runtime_digest(runtime_root)!=runtime or identity(node)!=node_id:
        raise ValueError('verification inputs changed')
    att={'schema':1,'status':'verified-synthetic-generation-only','generation':m['generation'],
         'manifest':original,'root':m['root'],'collection':m['collection'],
         'runtime':runtime,'node':node_id,'normalizer_sha256':hashlib.sha256(NORMALIZER.encode()).hexdigest()}
    result=p.parent/'attestation.json';atomic_json(result,att)
    return result


def _validate_attestation(path, *, root, collection, expected=None):
    p=Path(path)
    stamp,a=load_metadata(p,expected=expected,label='attestation')
    if a['status']!='verified-synthetic-generation-only' or a['root']!=str(Path(root).resolve(strict=True)) or a['collection']!=collection:
        raise ValueError('generation scope mismatch')
    if a['normalizer_sha256']!=hashlib.sha256(NORMALIZER.encode()).hexdigest():raise ValueError('normalizer changed')
    _,m=load_metadata(a['manifest']['path'],expected=a['manifest'],label='manifest')
    if a['generation']!=m['generation'] or a['root']!=m['root'] or a['collection']!=m['collection']:
        raise ValueError('manifest binding mismatch')
    verify_unchanged(a['manifest']['path'],expected=a['manifest'])
    if identity(a['node']['path'])!=a['node'] or runtime_digest(a['runtime']['root'])!=a['runtime']:
        raise ValueError('runtime changed')
    verify_fts(m,Path(a['node']['path']))
    verify_unchanged(a['manifest']['path'],expected=a['manifest'])
    if metadata_identity(p)!=stamp:raise ValueError('attestation changed during verification')
    return stamp,a


def validate_attestation(path, *, root, collection):
    return _validate_attestation(path,root=root,collection=collection)[1]


def activate_synthetic(attestation, *, state_dir, root, collection):
    """Explicitly select validated synthetic generation; no QMD search activation."""
    state=Path(state_dir).resolve(strict=True);p=Path(attestation).resolve(strict=True)
    if not _is_within(p, state) or _is_within(state, Path(root).resolve(strict=True)):
        raise ValueError('generation outside private state')
    stamp,a=_validate_attestation(p,root=root,collection=collection)
    if metadata_identity(p)!=stamp:raise ValueError('attestation changed before selection')
    pointer={'schema':1,'generation':a['generation'],'attestation':stamp,'root':a['root'],'collection':collection}
    atomic_json(state/'active-synthetic.json',pointer)
    return pointer['generation']


def verify_active(*,state_dir,root,collection,expected_generation,_expected_pointer=None):
    state=Path(state_dir).resolve(strict=True)
    if _is_within(state, Path(root).resolve(strict=True)):
        raise ValueError('private state must be outside source root')
    p=state/'active-synthetic.json'
    stamp,pointer=load_metadata(p,expected=_expected_pointer,label='active pointer')
    if pointer['generation']!=expected_generation:raise ValueError('active generation switched')
    ap=Path(pointer['attestation']['path'])
    if not _is_within(ap, state):raise ValueError('active attestation changed')
    _,a=_validate_attestation(ap,root=root,collection=collection,expected=pointer['attestation'])
    if pointer['root']!=a['root'] or pointer['collection']!=a['collection'] or pointer['generation']!=a['generation']:
        raise ValueError('pointer binding mismatch')
    if metadata_identity(p)!=stamp:raise ValueError('active pointer changed during verification')
    return a


def search_active_synthetic(query, *, state_dir, root, collection, expected_generation):
    """Experimental E2E path: reject unverifiable generations before/after search.

    No fallback on invalid generation: caller may separately request literal search.
    This function never changes the active pointer or authorizes a real vault.
    """
    raise ValueError('synthetic live-index query disabled: no verified writer exclusion; use literal search')


def search_sealed_synthetic(query, *, state_dir, root, collection, expected_generation,
                            _runner=None):
    """Experimental query against a new private COPY, never the live generation DB.

    Scope: protects against writers of the original index, not a malicious process
    able to discover/change this process's private temporary files. Public search
    stays disabled. _runner is a test seam, not an untrusted plugin interface.
    """
    from .qmd_keyword import _search_experiment
    root=Path(root).resolve(strict=True)
    state=Path(state_dir).resolve(strict=True)
    if _is_within(state, root):
        raise ValueError('private state must be outside source root')
    pointer_path=state/'active-synthetic.json'
    pointer_stamp,pointer=load_metadata(pointer_path,label='active pointer')
    a=verify_active(state_dir=state,root=root,collection=collection,expected_generation=expected_generation,
                    _expected_pointer=pointer_stamp)
    if metadata_identity(pointer_path)!=pointer_stamp:raise ValueError('generation changed before capture')
    astamp=pointer['attestation'];ap=Path(astamp['path'])
    mp=Path(a['manifest']['path'])
    _,m=load_metadata(mp,expected=a['manifest'],label='manifest')
    with tempfile.TemporaryDirectory(prefix='sealed-query-',dir=state) as tmp:
        work=Path(tmp);(work/'config').mkdir(mode=0o700);(work/'cache').mkdir(mode=0o700)
        index=work/'index.sqlite'
        # Copy a verified immutable DB view; no live WAL is consumed.
        with checked_index_snapshot(m) as source:
            with closing(sqlite3.connect(index)) as dest:
                source.backup(dest)
                dest.execute('PRAGMA journal_mode=DELETE')
        config=Path(m['config']['path'])
        _,raw=capture_metadata(config,expected=m['config'],label='config')
        (work/'config'/'index.yml').write_bytes(raw)
        sealed=dict(m,index=index_identity(index))
        verify_fts(sealed,Path(a['node']['path']))
        captured_digest=sealed['index']['sha256']
        def pinned(argv,**kwargs):
            # Explicit Node bypasses PATH-based interpreter changes.
            return (_runner or _bounded_run)([a['node']['path'],*argv],**kwargs)
        result=_search_experiment(query,root=Path(root),files=list(m['sources']),
            enabled=True,indexed_hashes=m['sources'],collection=collection,
            command=m['executable']['path'],state_dir=work,runner=pinned)
        # QMD may update metadata in its private copy. Verify effective content,
        # not unchanged physical bytes, after the process exits and closes SQLite.
        reject_sidecars(index)
        sealed['index']=index_identity(index)
        verify_fts(sealed,Path(a['node']['path']))
        if {n:_hash(_read(Path(root),n)) for n in m['sources']}!=m['sources']:
            raise ValueError('original source changed during sealed query')
        if metadata_identity(pointer_path)!=pointer_stamp or metadata_identity(ap)!=astamp or metadata_identity(mp)!=a['manifest']:
            raise ValueError('generation selection/evidence changed during sealed query')
        if runtime_digest(a['runtime']['root'])!=a['runtime'] or identity(a['node']['path'])!=a['node']:
            raise ValueError('runtime changed during sealed query')
        result['experimental_generation']=expected_generation
        result['snapshot_sha256']=captured_digest
        result['snapshot_semantics']='captured generation; original sources reverified after query'
        return result
