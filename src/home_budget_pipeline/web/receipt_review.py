"""Version-bound human receipt approval, independent of extraction warnings."""
import hashlib
import json
import uuid

from psycopg.types.json import Jsonb
from ..receipts.item_codes import item_identity

OPERATION='receipt.review.v1'


class ReviewConflict(ValueError):
    pass


def _pick(row,fields):
    return {field:row.get(field) for field in fields}


def _snapshot(cur,sha,lock=False):
    cur.execute('SELECT * FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
    evidence=cur.fetchone()
    if not evidence or not evidence.get('expense_pk'):
        raise LookupError('Receipt has no active accounting record')
    suffix=' FOR UPDATE' if lock else ''
    cur.execute('SELECT * FROM budget.expenses WHERE id=%s'+suffix,(evidence['expense_pk'],))
    expense=cur.fetchone()
    if not expense:
        raise LookupError('Receipt has no active accounting record')
    cur.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s ORDER BY id'+suffix,(expense['id'],))
    items=cur.fetchall()
    # Lock and reread evidence after the canonical rows; all mutation paths
    # serialize their source changes with the same advisory lock.
    cur.execute('SELECT * FROM budget.receipt_evidence WHERE source_sha256=%s'+suffix,(sha,))
    evidence=cur.fetchone()
    if any(marker in (row.get('raw_payload') or {}) for row in (evidence,expense)
           for marker in ('receipt_deleted','duplicate_merge')):
        raise LookupError('Only active receipts can be approved')
    if any(str((row.get('raw_payload') or {}).get('source_archived','false')).lower()=='true'
           for row in (evidence,expense)):
        raise LookupError('Only active receipts can be approved')
    if evidence['expense_pk']!=expense['id']:
        raise ReviewConflict('Receipt linkage changed; reload before reviewing')
    cur.execute('''SELECT b.expense_item_id,b.allocated_tax,b.allocated_adjustment,b.budget_total,
        b.budget_allocation_basis,b.budget_allocation_requires_review,b.budget_allocation_policy,
        a.budget_category AS displayed_category,a.category_group_name
        FROM budget.analytics_budget_items b JOIN budget.analytics_expense_items a
          ON a.expense_item_id=b.expense_item_id
        WHERE b.expense_pk=%s ORDER BY b.expense_item_id''',(expense['id'],))
    budget=cur.fetchall()
    payload=expense.get('raw_payload') or {};ep=evidence.get('raw_payload') or {}
    snapshot={'source_sha256':sha,
        'expense':_pick(expense,('id','store_name','order_date','transaction_datetime','payment_method','card_last4',
            'receipt_item_subtotal','receipt_gst','receipt_pst','receipt_discount_total','receipt_tip',
            'receipt_service_fee','receipt_recycling_fee','receipt_service_fee_tax','expense_total','extraction_status')),
        'evidence':_pick(evidence,('merchant','transaction_datetime','receipt_id','total','payment_method','card_last4','extraction_status')),
        'contact':_pick(ep,('store','store_address','store_phone','tax_registration_number')),
        'expense_contact':_pick(payload,('store','store_address','store_phone','tax_registration_number')),
        'review_reasons':ep.get('review_reasons') or [],
        'field_statuses':{k:_pick(v,('value','status')) for k,v in (ep.get('field_decisions') or {}).items() if isinstance(v,dict)},
        'ocr_text_sha256':hashlib.sha256((evidence.get('raw_text') or '').encode()).hexdigest(),
        'items':[{**_pick(item,('id','item_name','line_total','product_description','product_url','budget_category',
                    'category_source','category_requires_review','tax_code','original_line_total',
                    'unit_qty','unit_cost','weight_qty','weight_unit')),
                  **item_identity(item,evidence.get('merchant') or expense.get('store_name'),payload.get('items'),payload.get('ocr_text') or evidence.get('raw_text'))}
                 for item in items], 'budget':budget}
    version=hashlib.sha256(json.dumps(snapshot,default=str,sort_keys=True,separators=(',',':')).encode()).hexdigest()
    return snapshot,version,evidence


def _state(cur,sha,version):
    cur.execute('''SELECT id,occurred_at,payload FROM lineage.receipt_events
        WHERE source_sha256=%s AND payload->>'operation'=%s ORDER BY occurred_at DESC,id DESC LIMIT 1''',(sha,OPERATION))
    latest=cur.fetchone();payload=latest['payload'] if latest else {}
    approved=payload.get('approved') is True
    stale=approved and payload.get('version')!=version
    return {'version':version,'status':'stale' if stale else 'approved' if approved else 'unreviewed',
        'approved':approved and not stale,'review_id':str(latest['id']) if latest else None,
        'reviewed_by':payload.get('actor_email') or payload.get('actor_user'),
        'reviewed_at':latest['occurred_at'] if latest else None}


def read(connect,sha):
    conn=connect()
    try:
        with conn.cursor() as cur:
            cur.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            _,version,_=_snapshot(cur,sha)
            return _state(cur,sha,version)
    finally:
        conn.close()


def save(connect,sha,expected_version,approved,*,actor_user,actor_email=None):
    conn=connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('budget.receipt-duplicates'))")
            snapshot,version,evidence=_snapshot(cur,sha,lock=True)
            if version!=expected_version:
                raise ReviewConflict('Receipt details changed; review the current version before approving')
            current=_state(cur,sha,version)
            if current['approved']==approved and current['status']!='stale':
                return {**current,'unchanged':True}
            review_id=uuid.uuid4()
            cur.execute('''INSERT INTO lineage.receipt_events(id,source_sha256,source_reference,payload)
                VALUES (%s,%s,%s,%s)''',(review_id,sha,evidence['source_reference'],Jsonb(json.loads(json.dumps({
                    'operation':OPERATION,'status':'review_approved' if approved else 'review_revoked',
                    'approved':approved,'version':version,'actor_user':actor_user,'actor_email':actor_email,
                    'previous_review_id':current['review_id'],'snapshot':snapshot},default=str)))))
            result=_state(cur,sha,version)
        conn.commit()
        return result
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
