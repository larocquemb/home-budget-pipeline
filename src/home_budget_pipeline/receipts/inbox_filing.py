"""File completed scans by scanner timestamp, retaining SHA identity and history."""
from datetime import datetime
from pathlib import Path
import fcntl
import hashlib
import json
import os
import re
import shutil
import uuid


def dated_reference(name):
    match = re.fullmatch(r'\d+_(\d{12})_\d+\.(?:pdf|tif|tiff)', name, re.I)
    if not match:
        return None
    try:
        day = datetime.strptime(match[1], '%y%m%d%H%M%S').date()
    except ValueError:
        return None
    return f'{day.isoformat()}/{name}'


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(block)
    return h.hexdigest()


def verified_copy(source, destination, sha):
    """Exclusive destination creation; retries accept only identical content."""
    destination.parent.mkdir(parents=True, exist_ok=True)
    if destination.is_symlink():
        raise ValueError('Refusing symlink destination')
    if not destination.exists():
        try:
            with destination.open('xb') as target, source.open('rb') as original:
                shutil.copyfileobj(original, target)
                target.flush()
                os.fsync(target.fileno())
        except FileExistsError:
            pass
    if digest(source) != sha or digest(destination) != sha:
        raise ValueError('Source changed or destination has different content')


def file_completed(conn, root, cache_root, *, actor='receipt-intake'):
    """Called under the normal-intake session lock, before publication planning.

    Copy and verify before committing metadata; unlink the inbox source only
    after commit. Retries recover a committed move or a matching staged copy.
    Old OCR caches stay available to historical artifact references.
    """
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    root, cache_root = Path(root).resolve(), Path(cache_root).resolve()
    inbox = root / 'inbox'
    result = {'filed': 0, 'skipped': 0}
    if not inbox.is_dir():
        return result
    if inbox.is_symlink() or not actor.strip():
        raise ValueError('A real inbox directory and audit actor are required')
    for source in sorted(inbox.iterdir()):
        new = dated_reference(source.name)
        if not new or source.is_symlink() or not source.is_file():
            result['skipped'] += 1
            continue
        old = source.relative_to(root).as_posix()
        sha = digest(source)
        lock_dir = cache_root / '.rebuild-locks'
        lock_dir.mkdir(parents=True, exist_ok=True)
        with (lock_dir / f'{sha}.lock').open('a') as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                result['skipped'] += 1
                continue
            with conn.transaction():
                with conn.cursor(row_factory=dict_row) as cur:
                    cur.execute("SELECT pg_advisory_xact_lock(hashtext('budget.receipt-duplicates'))")
                    cur.execute('''SELECT status,completed_at FROM ingest.receipt_processing_status
                        WHERE source_sha256=%s FOR UPDATE''', (sha,))
                    state = cur.fetchone()
                    if not state or state['status'] not in ('succeeded', 'review_required') or not state['completed_at']:
                        result['skipped'] += 1
                        continue
                    cur.execute('''SELECT 1 FROM lineage.receipt_events WHERE source_sha256=%s
                        AND occurred_at > %s AND payload->>'status' IN
                        ('queued','intake_reserved','heartbeat','running','started') LIMIT 1''', (sha,state['completed_at']))
                    if cur.fetchone():
                        result['skipped'] += 1
                        continue
                    before = {}
                    for table in ('ingest.receipts','budget.receipt_evidence','budget.expenses'):
                        cur.execute('SELECT * FROM '+table+' WHERE source_sha256=%s FOR UPDATE', (sha,))
                        before[table] = cur.fetchall()
                    evidence = before['budget.receipt_evidence']
                    if not evidence or not before['ingest.receipts'] or any(
                        (r.get('raw_payload') or {}).get(k) for r in evidence
                        for k in ('receipt_deleted','duplicate_merge','source_archived')):
                        result['skipped'] += 1
                        continue
                    if any(r['source_reference'] not in (old,new) for rows in before.values() for r in rows):
                        raise ValueError('SHA is registered at an unexpected source location')
                    destination = root / new
                    if destination.parent.is_symlink():
                        raise ValueError('Refusing symlink date folder')
                    old_cache, new_cache = cache_root/(old+'.json'), cache_root/(new+'.json')
                    if old_cache.is_file():
                        if old_cache.is_symlink() or new_cache.parent.is_symlink():
                            raise ValueError('Refusing symlink cache location')
                        verified_copy(old_cache,new_cache,digest(old_cache))
                    elif not new_cache.is_file() and not (cache_root/(sha+'.json')).is_file():
                        result['skipped'] += 1
                        continue
                    verified_copy(source,destination,sha)
                    changed = any(r['source_reference'] != new for rows in before.values() for r in rows)
                    if changed:
                        for table in before:
                            cur.execute('UPDATE '+table+' SET source_reference=%s,updated_at=NOW() WHERE source_sha256=%s AND source_reference=%s',(new,sha,old))
                        payload = {'event':'receipt_source_relocated','actor_user':actor,
                                   'reason':'Completed inbox scan filed by scanner timestamp; SHA-256 verified',
                                   'before':before,'after_reference':new,'source_sha256':sha,
                                   'original_ocr_cache_retained':True}
                        cur.execute('INSERT INTO lineage.receipt_events(id,source_sha256,source_reference,payload) VALUES (%s,%s,%s,%s)',
                            (str(uuid.uuid4()),sha,old,Jsonb(json.loads(json.dumps(payload,default=str)))))
            # Metadata has committed. A crash here leaves an identical inbox
            # copy, safely removed by the next run without another audit.
            if digest(source) != sha:
                raise ValueError('Inbox source changed before retirement')
            source.unlink()
            result['filed'] += 1
    return result


def location_plan(rows, files):
    """Resolve known SHA identities only; never guess across ambiguous copies."""
    report = {'moves': [], 'missing': [], 'duplicates': []}
    for sha, references in rows.items():
        matches = sorted(ref for ref, value in files.items() if value == sha)
        if not matches:
            report['missing'].append({'sha256':sha, 'references':references})
            continue
        if len(matches) > 1:
            report['duplicates'].append({'sha256':sha, 'references':matches})
        desired = next((ref for ref in references if ref in matches), None)
        if desired is None and len(matches) == 1:
            desired = matches[0]
        if desired is not None and any(ref != desired for ref in references):
            report['moves'].append({'sha256':sha,'old_references':references,'new_reference':desired})
    return report


def reconcile_locations(conn, root, cache_root, *, actor='receipt-intake'):
    """Metadata-only reconciliation across configured roots; no OCR or archives."""
    from psycopg.rows import dict_row
    from psycopg.types.json import Jsonb
    from .sources import source_roots
    cache_root = Path(cache_root).resolve()
    files, paths = {}, {}
    for prefix, physical in source_roots(Path(root)):
        if not physical.is_dir():
            raise ValueError('Receipt mount unavailable; refusing reconciliation')
        for path in physical.rglob('*'):
            relative = path.relative_to(physical)
            if path.is_symlink() or not path.is_file() or any(p.startswith('.') for p in relative.parts):
                continue
            if path.suffix.lower() not in ('.pdf','.tif','.tiff','.png','.jpg','.jpeg'):
                continue
            reference = prefix + relative.as_posix()
            paths[reference] = path
            files[reference] = digest(path)
    with conn.transaction():
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('budget.receipt-duplicates'))")
            rows = {}
            # Registry first: preserve its existing path when identical copies
            # exist. Evidence/expense history can then use that same live path.
            for table in ('ingest.receipts','budget.receipt_evidence','budget.expenses'):
                cur.execute('SELECT source_sha256,source_reference FROM '+table+' WHERE source_sha256 IS NOT NULL ORDER BY source_sha256 FOR UPDATE')
                for row in cur.fetchall():
                    refs = rows.setdefault(row['source_sha256'], [])
                    if row['source_reference'] and row['source_reference'] not in refs:
                        refs.append(row['source_reference'])
            cur.execute("""SELECT source_sha256 FROM budget.receipt_evidence GROUP BY source_sha256
                HAVING bool_and(COALESCE(raw_payload,'{}'::jsonb) ?| ARRAY['receipt_deleted','duplicate_merge']
                    OR COALESCE(raw_payload->>'source_archived','false')='true')""")
            for retired in cur.fetchall():
                rows.pop(retired['source_sha256'],None)
            report = location_plan(rows,files)
            applied = []
            for move in report['moves']:
                sha, new = move['sha256'],move['new_reference']
                cur.execute('''SELECT 1 FROM ingest.receipt_processing_status WHERE source_sha256=%s AND status='processing'
                    UNION ALL SELECT 1 FROM lineage.receipt_events e WHERE e.source_sha256=%s
                    AND e.payload->>'status' IN ('queued','intake_reserved','heartbeat','running','started')
                    AND e.occurred_at > COALESCE((SELECT completed_at FROM ingest.receipt_processing_status WHERE source_sha256=%s),'epoch') LIMIT 1''',(sha,sha,sha))
                if cur.fetchone():
                    continue
                if digest(paths[new]) != sha:
                    raise ValueError('Source changed during location reconciliation')
                new_cache = cache_root/(new+'.json')
                if not new_cache.is_file():
                    for old in move['old_references']:
                        cache = cache_root/(old+'.json')
                        if cache.is_file() and not cache.is_symlink():
                            verified_copy(cache,new_cache,digest(cache))
                            break
                before = {}
                for table in ('ingest.receipts','budget.receipt_evidence','budget.expenses'):
                    cur.execute('SELECT * FROM '+table+' WHERE source_sha256=%s FOR UPDATE',(sha,))
                    before[table] = cur.fetchall()
                    cur.execute('UPDATE '+table+' SET source_reference=%s,updated_at=NOW() WHERE source_sha256=%s AND source_reference IS DISTINCT FROM %s',(new,sha,new))
                payload = {'event':'receipt_source_relocated','actor_user':actor,
                           'reason':'Metadata-only SHA-256 location reconciliation; original sources and OCR retained',
                           'before':before,'after_reference':new,'source_sha256':sha}
                cur.execute('INSERT INTO lineage.receipt_events(id,source_sha256,source_reference,payload) VALUES (%s,%s,%s,%s)',
                    (str(uuid.uuid4()),sha,move['old_references'][0],Jsonb(json.loads(json.dumps(payload,default=str)))))
                applied.append(move)
            report['applied_moves'] = applied
    return report
