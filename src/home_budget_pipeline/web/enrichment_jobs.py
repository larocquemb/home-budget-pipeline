"""On-demand receipt enrichment through the existing durable worker queue."""
import os
from datetime import datetime,timedelta,timezone
from uuid import UUID


def enqueue(service, source_sha256, item_ids, request_id, actor):
    from ..product_enrichment import retailer_domain
    from ..model_collaboration_queue import Store,declare,notification,queue_name
    from ..receipts.queue_ingest import connect_broker
    rows=service._fetch('''SELECT i.id,e.store_name FROM budget.expense_items i
        JOIN budget.expenses e ON e.id=i.expense_pk JOIN budget.receipt_evidence re ON re.expense_pk=e.id
        WHERE re.source_sha256=%s AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
        AND NOT (COALESCE(e.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
        AND NOT (COALESCE(re.raw_payload,'{}'::jsonb) ? 'receipt_deleted')
        AND NOT (COALESCE(re.raw_payload,'{}'::jsonb) ? 'duplicate_merge')
        ORDER BY i.id''',(source_sha256,))
    if not rows:raise LookupError('No active receipt items found')
    available={r['id'] for r in rows}
    selected=sorted(set(item_ids or available))
    if not selected or len(selected)>500 or not set(selected)<=available:
        raise ValueError('Select up to 500 items from this receipt')
    if not retailer_domain(rows[0]['store_name']):
        raise ValueError('Product search is not configured for this merchant')
    task_id=UUID(str(request_id))
    payload={'kind':'receipt_enrichment','stage':'receipt_enrichment','reply':None,
             'source_sha256':source_sha256,'item_ids':selected,'actor':actor}
    store=Store(os.environ['DATABASE_URL'])
    connection=None
    try:
        store.add(task_id,task_id,'openai',payload,datetime.now(timezone.utc)+timedelta(minutes=30))
        connection=connect_broker(os.environ['RABBITMQ_URL']);channel=connection.channel()
        declare(channel,provider='openai');notification(channel,queue_name('openai'),task_id)
    finally:
        if connection and connection.is_open:connection.close()
        store.close()
    return {'request_id':str(task_id),'status':'queued','item_ids':selected}


def status(service,source_sha256,request_id):
    rows=service._fetch("""SELECT id,result,completed_at FROM enrichment.model_collaboration_tasks
        WHERE id=%s AND input->>'kind'='receipt_enrichment' AND input->>'source_sha256'=%s""",(UUID(str(request_id)),source_sha256))
    if not rows:raise LookupError('Enrichment request not found')
    row=rows[0]
    return {'request_id':str(row['id']),'status':('failed' if (row['result'] or {}).get('status')=='error' else 'completed')
            if row['completed_at'] else 'running','result':row['result']}
