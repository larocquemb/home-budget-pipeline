import os
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from home_budget_pipeline.receipts import ingest
from home_budget_pipeline.web.queries import LedgerQueryService


pytestmark = pytest.mark.integration

TEST_DATABASE_URL = os.getenv("TEST_DATABASE_URL")
if not TEST_DATABASE_URL:
    pytest.skip("TEST_DATABASE_URL is not set", allow_module_level=True)


def test_set_category_is_item_only_audited_and_survives_rules():
    import psycopg
    from psycopg.rows import dict_row
    from uuid import uuid4
    tag=uuid4().hex
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        group=conn.execute('INSERT INTO budget.category_groups(group_key,group_name) VALUES (%s,%s) RETURNING id',(tag,tag)).fetchone()[0]
        cats=[tag+'A',tag+'B']
        for cat in cats:conn.execute('INSERT INTO budget.expense_categories(category_name,group_id) VALUES (%s,%s)',(cat,group))
        expense=conn.execute("INSERT INTO budget.expenses(source,order_id,store_name) VALUES ('scanned',%s,%s) RETURNING id",(tag,tag)).fetchone()[0]
        ids=[conn.execute('INSERT INTO budget.expense_items(expense_pk,item_name,budget_category,line_total) VALUES (%s,%s,%s,5) RETURNING id',(expense,tag,cats[0])).fetchone()[0] for _ in range(2)]
        before_rules=conn.execute('SELECT count(*) FROM budget.expense_category_mappings').fetchone()[0]
        conn.commit()
    service=LedgerQueryService(connect=lambda:psycopg.connect(TEST_DATABASE_URL,row_factory=dict_row))
    rule=None
    try:
        saved=service.set_item_category(ids[0],cats[1],expected_category=cats[0],actor_user='Test reviewer',actor_email='test@example.com')
        assert saved['affected_items']==1
        with pytest.raises(ValueError,match='Category changed'):
            service.set_item_category(ids[0],cats[0],expected_category=cats[0],actor_user='Stale reviewer')
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            assert conn.execute('SELECT count(*) FROM budget.expense_category_mappings').fetchone()[0]==before_rules
            assert conn.execute('SELECT id,budget_category,category_source FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(expense,)).fetchall()==[(ids[0],cats[1],'manual'),(ids[1],cats[0],None)]
            assert conn.execute('SELECT expense_item_id,old_category,new_category,actor_user FROM budget.expense_item_category_audit WHERE id=%s',(saved['audit_id'],)).fetchone()==(ids[0],cats[0],cats[1],'Test reviewer')
        rule=service.save_category_rule(rule_id=None,source='scanned',merchant=tag,match_type='exact',match_text=tag,category=cats[0],priority=10,is_active=True,actor_user='Test reviewer')
        assert rule['affected_items']==1
        with pytest.raises(ValueError,match='Category changed'):
            service.set_item_categories([
                {'expense_item_id':ids[0],'category':cats[0],'expected_category':cats[1]},
                {'expense_item_id':ids[1],'category':cats[1],'expected_category':cats[1]}],actor_user='Test reviewer')
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            assert conn.execute('SELECT budget_category,category_source FROM budget.expense_items WHERE id=%s',(ids[0],)).fetchone()==(cats[1],'manual')
            assert conn.execute('SELECT count(*) FROM budget.expense_item_category_audit WHERE expense_item_id=ANY(%s)',(ids,)).fetchone()==(1,)
        batch=service.set_item_categories([
            {'expense_item_id':ids[0],'category':cats[1],'expected_category':cats[1]},
            {'expense_item_id':ids[1],'category':cats[1],'expected_category':cats[0]}],actor_user='Test reviewer')
        assert batch['affected_items']==2
    finally:
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute('DELETE FROM budget.expense_item_category_audit WHERE expense_item_id=ANY(%s)',(ids,))
            if rule:
                conn.execute('DELETE FROM budget.expense_category_mapping_audit WHERE mapping_id=%s',(rule['mapping_id'],))
                conn.execute('DELETE FROM budget.expense_category_mappings WHERE id=%s',(rule['mapping_id'],))
            conn.execute('DELETE FROM budget.expense_items WHERE expense_pk=%s',(expense,));conn.execute('DELETE FROM budget.expenses WHERE id=%s',(expense,))
            conn.execute('DELETE FROM budget.expense_categories WHERE category_name=ANY(%s)',(cats,));conn.execute('DELETE FROM budget.category_groups WHERE id=%s',(group,))


def test_ocr_refresh_categorizes_and_preserves_reviewed_item_identity():
    import psycopg
    from uuid import uuid4

    receipt = ingest.ScannedReceipt('example.png','example.png',str(uuid4()),
        'Example Shop',None,None,10,0,10,items=[
            ingest.ScannedItem('Unknown product',5,'BAKERY'),
            ingest.ScannedItem('Unknown product',5,'BAKERY')])
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        try:
            # This test owns its taxonomy; a fresh CI database need not contain
            # categories seeded by another test or a developer's budget.
            group = conn.execute("INSERT INTO budget.category_groups(group_key,group_name) VALUES ('ocr-refresh-test','OCR refresh test') ON CONFLICT(group_key) DO UPDATE SET group_name=EXCLUDED.group_name RETURNING id").fetchone()[0]
            for name in ('Groceries', 'Indoor Supplies'):
                conn.execute('INSERT INTO budget.expense_categories(category_name,group_id) VALUES (%s,%s) ON CONFLICT(category_name) DO UPDATE SET is_active=TRUE', (name, group))
            with patch.object(ingest,'resolve_owner_from_db',return_value=None):
                pk = ingest.upsert_receipt(conn,receipt)
                rows = conn.execute('SELECT id,budget_category FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(pk,)).fetchall()
                assert len(rows) == 2 and all(row[1] == 'Groceries' for row in rows)
                conn.execute("UPDATE budget.expense_items SET budget_category='Indoor Supplies',category_source='manual' WHERE id=%s",(rows[0][0],))
                assert ingest.upsert_receipt(conn,receipt) == pk
                refreshed = conn.execute('SELECT id,budget_category FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(pk,)).fetchall()
                assert refreshed == [(rows[0][0],'Indoor Supplies'),(rows[1][0],'Groceries')]
                receipt.items = [ingest.ScannedItem('Changed OCR text',10,'BAKERY')]
                assert ingest.upsert_receipt(conn,receipt) == pk
                assert conn.execute('SELECT id,budget_category FROM budget.expense_items WHERE expense_pk=%s ORDER BY id',(pk,)).fetchall() == refreshed
        finally:
            conn.rollback()


def test_manual_merchant_edit_is_audited_version_checked_and_survives_refresh():
    import psycopg
    from psycopg.rows import dict_row
    from uuid import uuid4
    from home_budget_pipeline.receipts.evidence import upsert_evidence
    tag=uuid4().hex;sha=tag+uuid4().hex
    receipt=ingest.ScannedReceipt('example.pdf','integration/'+tag+'.pdf',sha,
        'Original Retailer','2030-08-14',None,10,0,10,items=[ingest.ScannedItem('Example item',10)])
    with psycopg.connect(TEST_DATABASE_URL) as conn,patch.object(ingest,'resolve_owner_from_db',return_value=None):
        pk=ingest.upsert_receipt(conn,receipt)
        upsert_evidence(conn,receipt,expense_pk=pk)
        items_before=conn.execute('SELECT id,item_name,line_total FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()
        conn.commit()
    service=LedgerQueryService(connect=lambda:psycopg.connect(TEST_DATABASE_URL,row_factory=dict_row))
    try:
        saved=service.set_receipt_merchant(sha,'Reviewed Retailer',expected_merchant='Original Retailer',actor_user='Test reviewer')
        with pytest.raises(ValueError,match='Merchant changed'):
            service.set_receipt_merchant(sha,'Stale Retailer',expected_merchant='Original Retailer',actor_user='Test reviewer')
        with psycopg.connect(TEST_DATABASE_URL) as conn,patch.object(ingest,'resolve_owner_from_db',return_value=None):
            ingest.upsert_receipt(conn,receipt);upsert_evidence(conn,receipt,expense_pk=pk)
            assert conn.execute('SELECT store_name,expense_total FROM budget.expenses WHERE id=%s',(pk,)).fetchone()==('Reviewed Retailer',Decimal('10'))
            assert conn.execute('SELECT merchant FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,)).fetchone()==('Reviewed Retailer',)
            assert conn.execute('SELECT id,item_name,line_total FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()==items_before
            event=conn.execute("SELECT payload FROM lineage.receipt_events WHERE payload->>'review_id'=%s",(saved['review_id'],)).fetchone()[0]
            assert event['actor']=='Test reviewer' and event['before']['expenses'][0]['store_name']=='Original Retailer'
    finally:
        with psycopg.connect(TEST_DATABASE_URL) as conn:
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.expense_items WHERE expense_pk=%s',(pk,))
            conn.execute('DELETE FROM budget.expenses WHERE id=%s',(pk,))


def test_uncategorized_ocr_item_satisfies_real_postgres_schema():
    import psycopg

    receipt = ingest.ScannedReceipt(
        path="receipt.pdf",
        source_reference="integration/receipt.pdf",
        source_sha256="integration-category-source-001",
        merchant="Sobeys",
        transaction_date="2026-08-20",
        receipt_id="integration-r1",
        subtotal=5.0,
        tax=0.0,
        total=5.0,
        items=[ingest.ScannedItem("Mystery object", 5.0)],
        text="Sobeys\nMystery object 5.00\nTOTAL 5.00",
        extraction_confidence=1.0,
        extraction_status="complete",
    )
    payment = SimpleNamespace(payment_method=None, card_last4=None)

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with patch.object(ingest, "extract_payment_provenance", return_value=payment), patch.object(
            ingest, "resolve_owner_from_db", return_value=None
        ):
            expense_pk = ingest.upsert_receipt(conn, receipt)
        conn.commit()

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT budget_category, category_source
                FROM budget.expense_items
                WHERE expense_pk = %s
                """,
                (expense_pk,),
            )
            assert cur.fetchone() == (None, None)


def test_identical_receipt_lines_are_preserved():
    import psycopg

    receipt = ingest.ScannedReceipt(
        path="duplicate-lines.pdf",
        source_reference="integration/duplicate-lines.pdf",
        source_sha256="integration-duplicate-lines-001",
        merchant="Sobeys",
        transaction_date="2026-08-20",
        receipt_id="integration-r2",
        subtotal=10.98,
        tax=0.0,
        total=10.98,
        items=[
            ingest.ScannedItem("CGOLD HASH BROWNS", 5.49),
            ingest.ScannedItem("CGOLD HASH BROWNS", 5.49),
        ],
        text="Sobeys\nCGOLD HASH BROWNS 5.49\nCGOLD HASH BROWNS 5.49\nTOTAL 10.98",
        extraction_confidence=1.0,
        extraction_status="complete",
    )
    payment = SimpleNamespace(payment_method=None, card_last4=None)

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with patch.object(ingest, "extract_payment_provenance", return_value=payment), patch.object(
            ingest, "resolve_owner_from_db", return_value=None
        ):
            expense_pk = ingest.upsert_receipt(conn, receipt)
        conn.commit()

        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT item_name, unit_qty, unit_cost, line_total
                FROM budget.expense_items
                WHERE expense_pk = %s
                ORDER BY id
                """,
                (expense_pk,),
            )
            rows = cur.fetchall()

    expected = (
        "CGOLD HASH BROWNS",
        Decimal("1.000"),
        Decimal("5.49"),
        Decimal("5.49"),
    )
    assert rows == [expected, expected]


def test_web_category_override_creates_rule_and_updates_scoped_exact_matches():
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO budget.category_groups (group_key, group_name)
                VALUES ('household', 'Household')
                RETURNING id
                """
            )
            group_id = cur.fetchone()[0]
            cur.execute(
                """
                INSERT INTO budget.expense_categories (category_name, group_id)
                VALUES ('Groceries', %s), ('Indoor Supplies', %s)
                ON CONFLICT (category_name) DO NOTHING
                """,
                (group_id, group_id),
            )
            cur.execute(
                """
                INSERT INTO budget.expenses (source, order_id, store_name)
                VALUES ('costco', 'override-costco-1', 'Costco'),
                       ('costco', 'override-costco-2', 'Costco'),
                       ('scanned', 'override-scanned-1', 'Other Store')
                RETURNING id
                """
            )
            expense_ids = [row[0] for row in cur.fetchall()]
            cur.execute(
                """
                INSERT INTO budget.expense_items (
                    expense_pk, item_name, budget_category, category_source, line_total
                )
                VALUES (%s, 'BATH-TOWEL', 'Groceries', 'unresolved', 19.99),
                       (%s, 'Bath Towel', 'Groceries', 'unresolved', 24.99),
                       (%s, 'Bath Towel', 'Groceries', 'unresolved', 14.99)
                RETURNING id
                """,
                tuple(expense_ids),
            )
            selected_item_id = cur.fetchone()[0]
        conn.commit()

    service = LedgerQueryService(
        connect=lambda: psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row)
    )
    result = service.save_category_override(
        selected_item_id,
        'Indoor Supplies',
        actor_user='Paul',
        actor_email='paul@example.com',
    )

    assert result['affected_items'] == 2
    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT source, merchant, match_type, match_text, category_name,
                       provenance, is_approved
                  FROM budget.expense_category_mappings
                 WHERE id = %s
                """,
                (result['mapping_id'],),
            )
            assert cur.fetchone() == (
                'costco', 'Costco', 'exact', 'bath towel', 'Indoor Supplies',
                'manual', True,
            )
            cur.execute(
                """
                SELECT mapping_id, expense_item_id, actor_user, actor_email, action,
                       item_name, match_text, source, merchant, old_category,
                       new_category, affected_item_count
                  FROM budget.expense_category_mapping_audit
                 WHERE id = %s
                """,
                (result['audit_id'],),
            )
            assert cur.fetchone() == (
                result['mapping_id'], selected_item_id, 'Paul', 'paul@example.com',
                'created', 'BATH-TOWEL', 'bath towel', 'costco', 'Costco',
                'Groceries', 'Indoor Supplies', 2,
            )
            cur.execute(
                """
                SELECT budget_category, category_source, category_requires_review
                  FROM budget.expense_items
                 ORDER BY id
                """
            )
            assert cur.fetchall()[-3:] == [
                ('Indoor Supplies', 'rule', False),
                ('Indoor Supplies', 'rule', False),
                ('Groceries', 'unresolved', False),
            ]


def test_web_rule_manager_creates_applies_disables_and_audits_rule():
    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO budget.category_groups (group_key, group_name) VALUES ('managed', 'Managed') RETURNING id"
            )
            group_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO budget.expense_categories (category_name, group_id) VALUES ('Managed Category', %s)",
                (group_id,),
            )
            cur.execute(
                "INSERT INTO budget.expenses (source, order_id, store_name) VALUES ('costco', 'managed-rule-1', 'Costco') RETURNING id"
            )
            expense_id = cur.fetchone()[0]
            cur.execute(
                "INSERT INTO budget.expense_items (expense_pk, item_name, line_total) VALUES (%s, 'BLUE MANAGED WIDGET', 9.99)",
                (expense_id,),
            )
        conn.commit()

    service = LedgerQueryService(connect=lambda: psycopg.connect(TEST_DATABASE_URL, row_factory=dict_row))
    created = service.save_category_rule(
        rule_id=None, source='costco', merchant='Costco', match_type='contains',
        match_text='managed widget', category='Managed Category', priority=20,
        is_active=True, actor_user='Paul', actor_email='paul@example.com',
    )
    assert created['affected_items'] == 1

    disabled = service.save_category_rule(
        rule_id=created['mapping_id'], source='costco', merchant='Costco',
        match_type='contains', match_text='managed widget', category='Managed Category',
        priority=20, is_active=False, actor_user='Paul', actor_email='paul@example.com',
    )
    assert disabled['affected_items'] == 0

    with psycopg.connect(TEST_DATABASE_URL) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT is_active FROM budget.expense_category_mappings WHERE id = %s", (created['mapping_id'],))
            assert cur.fetchone() == (False,)
            cur.execute(
                "SELECT action FROM budget.expense_category_mapping_audit WHERE mapping_id = %s ORDER BY id",
                (created['mapping_id'],),
            )
            assert cur.fetchall() == [('created',), ('disabled',)]
