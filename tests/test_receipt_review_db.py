"""Native approval history and staleness on isolated PostgreSQL only."""
import os,uuid
from pathlib import Path
import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import pytest
from home_budget_pipeline.web.receipt_review import read,save,ReviewConflict

pytestmark=pytest.mark.integration


@pytest.fixture
def receipt():
    connect=lambda:psycopg.connect(os.environ['TEST_DATABASE_URL'],row_factory=dict_row)
    sha=uuid.uuid4().hex*2
    with connect() as conn:
        conn.execute(Path('sql/analytics_views.sql').read_text())
        payload={'items':[{'item_name':'Example Widget 123456789010','line_total':10}],
                 'ocr_text':'Example Widget 123456789010 $10.00 E'}
        expense=conn.execute('''INSERT INTO budget.expenses(source,order_id,store_name,receipt_item_subtotal,
            receipt_gst,receipt_pst,expense_total,extraction_status,raw_payload)
            VALUES ('scanned',%s,'Example Shop',10,.50,.70,11.20,'review',%s) RETURNING id''',(sha,Jsonb(payload))).fetchone()['id']
        item=conn.execute('''INSERT INTO budget.expense_items(expense_pk,item_name,line_total)
            VALUES (%s,'Example Widget 123456789010',10) RETURNING id''',(expense,)).fetchone()['id']
        conn.execute('''INSERT INTO budget.receipt_evidence(expense_pk,evidence_type,source_sha256,source_reference,
            merchant,total,raw_text,extraction_status,raw_payload) VALUES (%s,'scanned',%s,'review.pdf',
            'Example Shop',11.20,%s,'review',%s)''',
            (expense,sha,payload['ocr_text'],Jsonb({'review_reasons':['conflicting_ocr_items']})))
    try:yield connect,sha,expense,item
    finally:
        with connect() as conn:
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.expenses WHERE id=%s',(expense,))


def test_approval_is_audited_idempotent_and_does_not_clear_financial_warnings(receipt):
    connect,sha,expense,item=receipt
    with connect() as conn:
        before=conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(expense,)).fetchone()
        original=conn.execute('SELECT * FROM budget.expense_items WHERE id=%s',(item,)).fetchone()
    state=read(connect,sha);assert state['status']=='unreviewed'
    approved=save(connect,sha,state['version'],True,actor_user='test-reviewer',actor_email='reviewer@example.com')
    assert approved['approved'] and approved['reviewed_by']=='reviewer@example.com' and approved['reviewed_at']
    repeated=save(connect,sha,state['version'],True,actor_user='test-reviewer')
    assert repeated['unchanged'] and repeated['review_id']==approved['review_id']
    with connect() as conn:
        assert conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(expense,)).fetchone()==before
        assert conn.execute('SELECT * FROM budget.expense_items WHERE id=%s',(item,)).fetchone()==original
        evidence=conn.execute('SELECT * FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,)).fetchone()
        assert evidence['extraction_status']=='review' and evidence['raw_payload']['review_reasons']==['conflicting_ocr_items']
        assert conn.execute("SELECT count(*) AS n FROM lineage.receipt_events WHERE source_sha256=%s AND payload->>'operation'='receipt.review.v1'",(sha,)).fetchone()['n']==1
        conn.execute("UPDATE budget.receipt_evidence SET source_reference='filed/review.pdf' WHERE source_sha256=%s",(sha,))
    assert read(connect,sha)['approved'] # A physical filing move does not change reviewed content.


def test_changed_details_stale_approval_and_revoke_preserves_history(receipt):
    connect,sha,expense,item=receipt;state=read(connect,sha)
    first=save(connect,sha,state['version'],True,actor_user='test-reviewer')
    with connect() as conn:conn.execute("UPDATE budget.expense_items SET product_description='Verified product' WHERE id=%s",(item,))
    current=read(connect,sha)
    assert current['status']=='stale' and not current['approved']
    with pytest.raises(ReviewConflict):save(connect,sha,state['version'],True,actor_user='test-reviewer')
    second=save(connect,sha,current['version'],True,actor_user='test-reviewer')
    assert second['review_id']!=first['review_id']
    assert save(connect,sha,current['version'],False,actor_user='test-reviewer')['status']=='unreviewed'
    with connect() as conn:
        events=conn.execute("SELECT payload FROM lineage.receipt_events WHERE source_sha256=%s AND payload->>'operation'='receipt.review.v1' ORDER BY occurred_at,id",(sha,)).fetchall()
        assert [row['payload']['approved'] for row in events]==[True,True,False]
        conn.execute("UPDATE budget.expenses SET raw_payload=raw_payload||'{\"receipt_deleted\":true}'::jsonb WHERE id=%s",(expense,))
    with pytest.raises(LookupError):read(connect,sha)


@pytest.mark.parametrize('change', ['quantity','source_contact','fallback_contact'])
def test_quantity_and_visible_contact_changes_invalidate_approval(receipt,change):
    connect,sha,expense,item=receipt
    state=read(connect,sha)
    save(connect,sha,state['version'],True,actor_user='test-reviewer')
    with connect() as conn:
        if change=='quantity':
            conn.execute('UPDATE budget.expense_items SET unit_qty=2 WHERE id=%s',(item,))
        elif change=='source_contact':
            conn.execute("UPDATE budget.receipt_evidence SET raw_payload=raw_payload||%s WHERE source_sha256=%s",
                         (Jsonb({'store_phone':'204-555-0123'}),sha))
        else:
            conn.execute('UPDATE budget.expenses SET raw_payload=raw_payload||%s WHERE id=%s',
                         (Jsonb({'store_phone':'204-555-0123'}),expense))
    assert read(connect,sha)['status']=='stale'
    with pytest.raises(ReviewConflict):
        save(connect,sha,state['version'],True,actor_user='test-reviewer')


def test_archived_sources_cannot_be_approved(receipt):
    connect,sha,expense,item=receipt
    state=read(connect,sha)
    with connect() as conn:
        conn.execute('UPDATE budget.receipt_evidence SET raw_payload=raw_payload||%s WHERE source_sha256=%s',
                     (Jsonb({'source_archived':True}),sha))
    with pytest.raises(LookupError):read(connect,sha)
    with pytest.raises(LookupError):
        save(connect,sha,state['version'],True,actor_user='test-reviewer')
