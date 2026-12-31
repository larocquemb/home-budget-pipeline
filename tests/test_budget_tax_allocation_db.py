"""Budget cost shares on explicitly isolated PostgreSQL; source values stay intact."""
import os
import uuid
from decimal import Decimal
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
import pytest

pytestmark = pytest.mark.integration
D = Decimal


@pytest.fixture
def db():
    with psycopg.connect(os.environ['TEST_DATABASE_URL'], row_factory=dict_row) as conn:
        try:
            # Existing-db upgrades are repeatable and preserve dependent views.
            for _ in range(2):
                conn.execute(Path('sql/analytics_views.sql').read_text())
            yield conn
        finally:
            conn.rollback()


def purchase(db, prices, *, subtotal, gst, pst, total, tip=0, fee=0, discount=0, codes=()):
    pk=db.execute('''INSERT INTO budget.expenses(source,order_id,order_date,receipt_item_subtotal,
        receipt_gst,receipt_pst,receipt_tip,receipt_service_fee,receipt_discount_total,expense_total)
        VALUES ('scanned',%s,'2099-01-02',%s,%s,%s,%s,%s,%s,%s) RETURNING id''',
        (uuid.uuid4().hex,subtotal,gst,pst,tip,fee,discount,total)).fetchone()['id']
    ids=[]
    for index,price in enumerate(prices):
        ids.append(db.execute('''INSERT INTO budget.expense_items(expense_pk,item_name,line_total,tax_code)
            VALUES (%s,%s,%s,%s) RETURNING id''',
            (pk,f'Synthetic product {index}',price,codes[index] if codes else None)).fetchone()['id'])
    before=db.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(pk,)).fetchall()
    rows=db.execute('SELECT * FROM budget.analytics_budget_items WHERE expense_pk=%s ORDER BY expense_item_id',(pk,)).fetchall()
    assert db.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(pk,)).fetchall()==before
    return pk,ids,rows


def test_recorded_receipt_tax_is_included_in_category_spending(db):
    pk,ids,rows=purchase(db,['10.00','20.00'],subtotal=30,gst='1.50',pst='2.10',total='33.60')
    assert [r['allocated_tax'] for r in rows]==[D('1.20'),D('2.40')]
    assert [r['budget_total'] for r in rows]==[D('11.20'),D('22.40')]
    assert all(r['budget_allocation_basis']=='proportional_receipt_tax' for r in rows)
    group=uuid.uuid4().hex
    gid=db.execute('INSERT INTO budget.category_groups(group_key,group_name) VALUES (%s,%s) RETURNING id',(group,group)).fetchone()['id']
    for item_id in ids:
        cat=uuid.uuid4().hex
        db.execute('INSERT INTO budget.expense_categories(category_name,group_id) VALUES (%s,%s)',(cat,gid))
        db.execute('UPDATE budget.expense_items SET budget_category=%s WHERE id=%s',(cat,item_id))
    spend=db.execute('SELECT * FROM budget.analytics_category_spend WHERE category_group_id=%s',(gid,)).fetchall()
    assert sum(r['category_amount'] for r in spend)==D('33.60')
    assert sum(r['item_amount'] for r in spend)==D('30.00')
    assert sum(r['allocated_tax'] for r in spend)==D('3.60')
    assert all(r['allocation_review_count']==0 for r in spend)
    # Reassigning categories never changes item cost shares.
    assert db.execute('SELECT * FROM budget.analytics_budget_items WHERE expense_pk=%s ORDER BY expense_item_id',(pk,)).fetchall()==rows


@pytest.mark.parametrize('sign',[1,-1])
def test_largest_remainders_conserve_positive_and_refund_cents(db,sign):
    _,_,rows=purchase(db,[D('.01')*sign]*3,subtotal=D('.03')*sign,gst=D('.01')*sign,pst=0,total=D('.04')*sign)
    assert sum(r['allocated_tax'] for r in rows)==D('.01')*sign
    assert sum(r['budget_total'] for r in rows)==D('.04')*sign
    assert max(r['allocated_tax'] for r in rows)-min(r['allocated_tax'] for r in rows)==D('.01')
    if sign==1:assert rows[0]['allocated_tax']==D('.01')


@pytest.mark.parametrize('gst',[None,D('1.20')])
def test_tax_already_in_item_amounts_is_never_added_again(db,gst):
    _,_,rows=purchase(db,['11.20'],subtotal=10,gst=gst,pst=0,total='11.20')
    assert rows[0]['budget_total']==D('11.20') and rows[0]['allocated_tax']==0
    assert rows[0]['budget_allocation_basis']=='item_amounts_match_total'


def test_explicit_exemption_excludes_item_from_tax_weight(db):
    _,_,rows=purchase(db,[10,20],subtotal=30,gst=1,pst=0,total=31,codes=['exempt',None])
    assert [r['allocated_tax'] for r in rows]==[D(0),D(1)]
    assert [r['budget_total'] for r in rows]==[D(10),D(21)]


def test_receipt_fees_tips_and_discounts_are_separate_budget_shares(db):
    _,_,rows=purchase(db,[10,20],subtotal=30,gst='1.50',pst='2.10',tip=3,fee=1,discount=2,total='35.60')
    assert sum(r['allocated_tax'] for r in rows)==D('3.60')
    assert sum(r['allocated_adjustment'] for r in rows)==D('2.00')
    assert sum(r['budget_total'] for r in rows)==D('35.60')


@pytest.mark.parametrize('prices,subtotal,gst,total', [([10,15],30,D('3.60'),D('33.60')),
    ([10,20],30,None,D('33.60')),([10,-10],0,1,1)])
def test_missing_items_unknown_tax_and_zero_net_weights_stay_unresolved(db,prices,subtotal,gst,total):
    _,_,rows=purchase(db,prices,subtotal=subtotal,gst=gst,pst=0,total=total)
    assert all(r['budget_allocation_requires_review'] for r in rows)
    assert all(r['allocated_tax'] is None for r in rows)
    assert sum(r['budget_total'] for r in rows)==sum(map(D,prices))


@pytest.mark.parametrize('marker',['receipt_deleted','duplicate_merge'])
def test_inactive_purchases_never_contribute_budget_allocations(db,marker):
    pk,_,_=purchase(db,[10],subtotal=10,gst=1,pst=0,total=11)
    db.execute('UPDATE budget.expenses SET raw_payload=jsonb_build_object(%s::text,true) WHERE id=%s',(marker,pk))
    assert not db.execute('SELECT * FROM budget.analytics_budget_items WHERE expense_pk=%s',(pk,)).fetchall()
