"""Audited datetime-only extraction from an unchanged original OCR cache."""
import hashlib
import json
from pathlib import Path
from datetime import date

from psycopg.rows import dict_row
from . import ingest
from .date_correction import correct
from .parallel_ingest import _cached_pages
from .sources import resolve_reference
from .summary_evidence import resolve


def run(args):
    import psycopg
    connect=lambda:psycopg.connect(args.db_dsn,row_factory=dict_row)
    with connect() as conn:
        row=conn.execute('''SELECT * FROM budget.receipt_evidence WHERE source_reference=%s
                              AND NOT (COALESCE(raw_payload,'{}'::jsonb) ? 'duplicate_merge')
                              AND NOT (COALESCE(raw_payload,'{}'::jsonb) ? 'receipt_deleted')
                              AND COALESCE(raw_payload->>'source_archived','false')<>'true' ''',(args.source_reference,)).fetchall()
    if len(row)!=1:raise ValueError('One active evidence source is required')
    evidence=row[0];root=Path(args.receipt_root);source=resolve_reference(args.source_reference,root)
    if ingest.sha256_file(source)!=evidence['source_sha256']:raise ValueError('Original source hash changed')
    cache_root=Path(args.ocr_cache).resolve();cache=(cache_root/(args.source_reference+'.json')).resolve()
    if not cache.is_relative_to(cache_root):raise ValueError('Cache reference escapes configured root')
    raw=cache.read_bytes();cache_sha=hashlib.sha256(raw).hexdigest();data=json.loads(raw)
    if data.get('metadata',{}).get('source_sha256')!=evidence['source_sha256']:raise ValueError('OCR cache source hash mismatch')
    pages=_cached_pages(data)
    if pages is None:raise ValueError('Current original OCR cache is required')
    try:scan_date=date.fromisoformat(args.source_reference.split('/')[0])
    except ValueError:scan_date=None
    decision=resolve(ingest.merge_page_text(pages),data.get('metadata',{}).get('ocr_passes',[]),scan_date=scan_date).get('transaction_datetime',{})
    value=decision.get('value')
    if not value:
        print(json.dumps({'applied':False,'unresolved':True,'source_reference':args.source_reference,'decision':decision},default=str));return 0
    if cache.read_bytes()!=raw or ingest.sha256_file(source)!=evidence['source_sha256']:raise ValueError('Source/cache changed during extraction')
    artifact={'source_sha256':evidence['source_sha256'],'cache_sha256':cache_sha,'policy':decision['policy']}
    preview=correct(connect,evidence['source_sha256'],value,'Datetime extracted from retained original OCR evidence',actor_user=args.reviewer)
    version=hashlib.sha256(json.dumps({'database':preview['version'],'artifact':artifact,'decision':decision},sort_keys=True).encode()).hexdigest()
    if args.apply:
        if args.expected_version!=version:raise ValueError('Source/extraction inputs changed; preview again')
        result=correct(connect,evidence['source_sha256'],value,'Datetime extracted from retained original OCR evidence',
                       actor_user=args.reviewer,expected_version=preview['version'],apply=True,source_decision=decision,source_artifact=artifact)
    else:result={'apply':False}
    print(json.dumps({**result,'version':version,'value':value,'source_reference':args.source_reference,'decision':decision,'artifact':artifact},default=str))
    return 0
