"""Metadata refresh is audited/idempotent and cannot rewrite financial history."""
import json
import os
from types import SimpleNamespace
import uuid

import psycopg
from psycopg.rows import dict_row
import pytest

from home_budget_pipeline.receipts import identities
from home_budget_pipeline.receipts import identity_review
from home_budget_pipeline.receipt_model_providers import Profile
from home_budget_pipeline.web.queries import LedgerQueryService

pytestmark=pytest.mark.integration


def test_missing_address_refresh_preserves_existing_addresses_and_other_fields(capsys):
    dsn=os.environ['TEST_DATABASE_URL'];sha=uuid.uuid4().hex+uuid.uuid4().hex
    with psycopg.connect(dsn,row_factory=dict_row) as conn:
        pk=conn.execute("INSERT INTO budget.expenses(source,order_id,store_name,expense_total) VALUES ('scanned',%s,'Reviewed brand',12.34) RETURNING id",(sha,)).fetchone()['id']
        ev=conn.execute('''INSERT INTO budget.receipt_evidence(expense_pk,evidence_type,source_reference,source_sha256,merchant,card_last4,raw_text,raw_payload)
            VALUES (%s,'scanned',%s,%s,'Reviewed brand','9876','Weak header\n45 Example Street - Unit 7\n[Visa 1234]','{"store_phone":"verified"}') RETURNING id''',
            (pk,sha+'.pdf',sha)).fetchone()['id']
        before=conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()
    args=SimpleNamespace(db_dsn=dsn,source_reference=sha+'.pdf',fields=['store_address'],missing_only=True,apply=False,expected_version=None)
    try:
        identities.run(args);plan=json.loads(capsys.readouterr().out)
        assert len(plan['changes'])==1
        args.apply=True;args.expected_version=plan['version'];identities.run(args);capsys.readouterr()
        args.apply=False;identities.run(args);assert json.loads(capsys.readouterr().out)['scanned']==0
        with psycopg.connect(dsn,row_factory=dict_row) as conn:
            assert conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()==before
            e=conn.execute('SELECT * FROM budget.receipt_evidence WHERE id=%s',(ev,)).fetchone()
            assert e['merchant']=='Reviewed brand' and e['card_last4']=='9876'
            assert e['raw_payload']=={'store_phone':'verified','store_address':'45 Example Street - Unit 7'}
            event=conn.execute('SELECT payload FROM lineage.receipt_events WHERE source_sha256=%s',(sha,)).fetchone()['payload']
            assert event['fields']==['store_address']
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.expenses WHERE id=%s',(pk,))


@pytest.mark.parametrize('manual',[False,True])
def test_image_identity_review_is_versioned_and_preserves_finances(monkeypatch,capsys,manual):
    dsn=os.environ['TEST_DATABASE_URL'];sha=uuid.uuid4().hex+uuid.uuid4().hex
    with psycopg.connect(dsn,row_factory=dict_row) as conn:
        pk=conn.execute('''INSERT INTO budget.expenses(source,order_id,store_name,expense_total,transaction_datetime,raw_payload)
            VALUES ('scanned',%s,'Old header',24.60,'2031-07-12 09:42:13','{"retained":true}') RETURNING id''',('scan:'+sha,)).fetchone()['id']
        conn.execute("INSERT INTO budget.expense_items(expense_pk,item_name,line_total) VALUES (%s,'Original product',24.60)",(pk,))
        ev=conn.execute('''INSERT INTO budget.receipt_evidence(expense_pk,evidence_type,source_reference,source_sha256,merchant,raw_text,raw_payload,transaction_datetime)
            VALUES (%s,'scanned',%s,%s,'Old header','Original OCR text','{"retained":true}','2031-07-12 09:42:13') RETURNING id''',
            (pk,sha+'.pdf',sha)).fetchone()['id']
        before=conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()
        items=conn.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()
    monkeypatch.setattr(identity_review,'profiles',lambda:([Profile('test','openai','test',vision=True)],[]))
    monkeypatch.setattr(identity_review,'render_images',lambda *a,**k:([{'id':'image:1:1','data':'test','sha256':sha}],[]))
    monkeypatch.setattr(identity_review,'request',lambda *a,**k:{'output':{
        'merchant':'Example Mart','store':None,'seller':None,'evidence':['EXAMPLE MART']},'input_tokens':10,'output_tokens':20})
    args=SimpleNamespace(db_dsn=dsn,expense=[pk],profile='test',reviewer='test reviewer',receipt_root='/unused',
        manual_merchant='Reviewed note' if manual else None,reason='Explicit user label' if manual else '',
        apply=False,review_id=None,expected_version=None)
    try:
        identity_review.run(args);preview=json.loads(capsys.readouterr().out.splitlines()[-1])
        args.expense=None;args.manual_merchant=None;args.apply=True;args.review_id=preview['review_id'];args.expected_version='stale'
        with pytest.raises(ValueError):identity_review.run(args)
        args.expected_version=preview['version'];identity_review.run(args);capsys.readouterr()
        identity_review.run(args);assert json.loads(capsys.readouterr().out)['unchanged']
        with psycopg.connect(dsn,row_factory=dict_row) as conn:
            after=conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()
            assert after['store_name']==('Reviewed note' if manual else 'Example Mart')
            for key in before.keys()-{'store_name','updated_at','raw_payload'}:assert after[key]==before[key]
            assert after['raw_payload']['retained'] and sha in after['raw_payload']['merchant_review']['source_sha256s']
            assert conn.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()==items
            evidence=conn.execute('SELECT * FROM budget.receipt_evidence WHERE id=%s',(ev,)).fetchone()
            assert evidence['raw_text']=='Original OCR text' and evidence['raw_payload']['retained']
            assert evidence['transaction_datetime']==before['transaction_datetime']
            assert conn.execute('SELECT count(*) AS n FROM lineage.receipt_events WHERE source_sha256=%s',(sha,)).fetchone()['n']>=3
        # Re-reading unchanged original material must not reinstate a weak OCR
        # merchant over an identity extracted/reviewed from that same source.
        from home_budget_pipeline.receipts import ingest
        from home_budget_pipeline.receipts.evidence import upsert_evidence
        r=ingest.ScannedReceipt('synthetic.pdf',sha+'.pdf',sha,'Weak OCR label','2031-07-12',None,24.60,0,24.60,
                               items=[ingest.ScannedItem('Original product',24.60)])
        with psycopg.connect(dsn) as conn:
            ingest.upsert_receipt(conn,r)
            upsert_evidence(conn,r,expense_pk=pk)
        with psycopg.connect(dsn,row_factory=dict_row) as conn:
            assert conn.execute('SELECT store_name FROM budget.expenses WHERE id=%s',(pk,)).fetchone()['store_name']==after['store_name']
            assert conn.execute('SELECT merchant FROM budget.receipt_evidence WHERE id=%s',(ev,)).fetchone()['merchant']==after['store_name']
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.expenses WHERE id=%s',(pk,))


def test_identity_refresh_preserves_canonical_and_items_and_exposes_store(capsys):
    dsn=os.environ['TEST_DATABASE_URL'];sha=uuid.uuid4().hex+uuid.uuid4().hex
    with psycopg.connect(dsn,row_factory=dict_row) as conn:
        pk=conn.execute('''INSERT INTO budget.expenses(source,order_id,store_name,expense_total,raw_payload)
            VALUES ('scanned',%s,'ExampleMart',12.34,'{"item_allocation_correction":{"verified":true}}') RETURNING id''',(sha,)).fetchone()['id']
        conn.execute("INSERT INTO budget.expense_items(expense_pk,item_name,line_total) VALUES (%s,'Verified product',12.34)",(pk,))
        conn.execute('''INSERT INTO budget.receipt_evidence(expense_pk,evidence_type,source_reference,source_sha256,merchant,raw_text,raw_payload)
            VALUES (%s,'electronic',%s,%s,'NORTHVILLE #987',%s,'{"retained":true}')''',
            (pk,sha+'.pdf',sha,'NORTHVILLE #987\nCHIP\nXXXXXXXX4321\nMastercard 12.34'))
        before=conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()
        items=conn.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()
    args=SimpleNamespace(db_dsn=dsn,source_reference=sha+'.pdf',apply=False,expected_version=None)
    try:
        identities.run(args);plan=json.loads(capsys.readouterr().out)
        assert len(plan['changes'])==1
        args.apply=True;args.expected_version='stale'
        with pytest.raises(ValueError):identities.run(args)
        args.expected_version=plan['version'];identities.run(args);capsys.readouterr()
        args.apply=False;identities.run(args);assert not json.loads(capsys.readouterr().out)['changes']
        with psycopg.connect(dsn,row_factory=dict_row) as conn:
            assert conn.execute('SELECT * FROM budget.expenses WHERE id=%s',(pk,)).fetchone()==before
            assert conn.execute('SELECT * FROM budget.expense_items WHERE expense_pk=%s',(pk,)).fetchall()==items
            ev=conn.execute('SELECT * FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,)).fetchone()
            assert ev['merchant']=='ExampleMart' and ev['raw_payload']['store']=='NORTHVILLE #987'
            assert ev['raw_payload']['retained'] and ev['card_last4']=='4321'
            assert conn.execute('SELECT count(*) FROM lineage.receipt_events WHERE source_sha256=%s',(sha,)).fetchone()['count']==1
        service=LedgerQueryService(lambda:psycopg.connect(dsn,row_factory=dict_row))
        detail=service.expense_detail(pk)
        assert detail['merchant']=='ExampleMart' and detail['store']=='NORTHVILLE #987'
        assert service.receipt_evidence(ev['id'])['store']=='NORTHVILLE #987'
    finally:
        with psycopg.connect(dsn) as conn:
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.expenses WHERE id=%s',(pk,))
