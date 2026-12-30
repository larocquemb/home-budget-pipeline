from pathlib import Path
import hashlib
import json
import os
import uuid

import pytest

from home_budget_pipeline.receipts.inbox_filing import dated_reference, verified_copy, file_completed, location_plan, reconcile_locations


def test_scanner_date_ignores_purchase_and_filesystem_dates():
    assert dated_reference('0107_261230104922_001.pdf') == '2026-12-30/0107_261230104922_001.pdf'
    assert dated_reference('2_260229120000_001.pdf') is None
    assert dated_reference('receipt.pdf') is None
    assert dated_reference('../2_261230120000_001.pdf') is None


def test_copy_refuses_different_destination_and_keeps_original(tmp_path):
    source=tmp_path/'source'; target=tmp_path/'date'/'copy'
    source.write_bytes(b'original'); sha=hashlib.sha256(source.read_bytes()).hexdigest()
    verified_copy(source,target,sha)
    verified_copy(source,target,sha)
    target.write_bytes(b'other')
    with pytest.raises(ValueError): verified_copy(source,target,sha)
    assert source.read_bytes()==b'original' and target.read_bytes()==b'other'


@pytest.mark.integration
@pytest.mark.parametrize('state',['succeeded','review_required','processing','failed'])
def test_filing_preserves_purchase_cache_history_and_is_idempotent(tmp_path,state,monkeypatch):
    import psycopg
    from psycopg.rows import dict_row
    root=tmp_path/'scanned'; cache=tmp_path/'cache'; (root/'inbox').mkdir(parents=True)
    name='7_261230120000_001.pdf'; old='inbox/'+name; new='2026-12-30/'+name
    source=root/old; source.write_bytes(uuid.uuid4().bytes); sha=hashlib.sha256(source.read_bytes()).hexdigest()
    old_cache=cache/(old+'.json'); old_cache.parent.mkdir(parents=True); old_cache.write_text('{"retained":"original OCR"}')
    conn=psycopg.connect(os.environ['TEST_DATABASE_URL'],row_factory=dict_row)
    expense=None
    try:
        with conn.transaction():
            expense=conn.execute("INSERT INTO budget.expenses(source,order_id,source_sha256,source_reference,expense_total) VALUES ('scanned',%s,%s,%s,12.34) RETURNING id",(str(uuid.uuid4()),sha,old)).fetchone()['id']
            conn.execute('INSERT INTO ingest.receipts(source_sha256,source_reference) VALUES (%s,%s)',(sha,old))
            conn.execute("INSERT INTO ingest.receipt_processing_status(source_sha256,status,completed_at) VALUES (%s,%s,NOW())",(sha,state))
            conn.execute("INSERT INTO budget.receipt_evidence(expense_pk,evidence_type,source_sha256,source_reference,raw_text) VALUES (%s,'scanned',%s,%s,'original OCR')",(expense,sha,old))
            before=conn.execute('SELECT id,expense_total,transaction_datetime FROM budget.expenses WHERE id=%s',(expense,)).fetchone()
        if state == 'succeeded':
            original_unlink = Path.unlink
            def fail_after_commit(path, *args, **kwargs):
                if path == source:
                    raise OSError('simulated crash after metadata commit')
                return original_unlink(path, *args, **kwargs)
            with monkeypatch.context() as patch:
                patch.setattr(Path, 'unlink', fail_after_commit)
                with pytest.raises(OSError, match='simulated crash'):
                    file_completed(conn,root,cache,actor='Test intake')
            assert source.exists() and (root/new).exists()
        result=file_completed(conn,root,cache,actor='Test intake')
        done=state in ('succeeded','review_required')
        assert result['filed']==int(done)
        assert source.exists() != done
        if done:
            assert hashlib.sha256((root/new).read_bytes()).hexdigest()==sha
            assert (cache/(new+'.json')).read_bytes()==old_cache.read_bytes()
            assert file_completed(conn,root,cache)['filed']==0
        with conn.transaction():
            assert conn.execute('SELECT id,expense_total,transaction_datetime FROM budget.expenses WHERE id=%s',(expense,)).fetchone()==before
            for table in ('ingest.receipts','budget.receipt_evidence','budget.expenses'):
                assert conn.execute('SELECT source_reference FROM '+table+' WHERE source_sha256=%s',(sha,)).fetchone()['source_reference']==(new if done else old)
            events=conn.execute('SELECT payload FROM lineage.receipt_events WHERE source_sha256=%s',(sha,)).fetchall()
            assert len(events)==int(done)
            if done: assert events[0]['payload']['before']['budget.receipt_evidence'][0]['raw_text']=='original OCR'
        if done:
            relocated=root/'2026-12-31'/'renamed.pdf'
            relocated.parent.mkdir()
            (root/new).rename(relocated)
            report=reconcile_locations(conn,root,cache,actor='Test intake')
            assert any(m['sha256']==sha for m in report['applied_moves'])
            assert (cache/'2026-12-31/renamed.pdf.json').read_bytes()==old_cache.read_bytes()
            duplicate=root/'identical.pdf'
            duplicate.write_bytes(relocated.read_bytes())
            report=reconcile_locations(conn,root,cache)
            assert any(d['sha256']==sha for d in report['duplicates'])
            assert not any(m['sha256']==sha for m in report['applied_moves'])
            assert duplicate.exists() and relocated.exists()
    finally:
        conn.rollback()
        with conn.transaction():
            conn.execute('DELETE FROM lineage.receipt_events WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM budget.receipt_evidence WHERE source_sha256=%s',(sha,))
            conn.execute('DELETE FROM ingest.receipts WHERE source_sha256=%s',(sha,))
            if expense: conn.execute('DELETE FROM budget.expenses WHERE id=%s',(expense,))
        conn.close()


def test_sha_location_plan_reports_missing_and_ambiguous_without_deletion():
    plan=location_plan({"a":["old.pdf"],"b":["gone.pdf"],"c":["unknown.pdf"]},{"moved.pdf":"a","one.pdf":"c","two.pdf":"c"})
    assert plan["moves"]==[{"sha256":"a","old_references":["old.pdf"],"new_reference":"moved.pdf"}]
    assert plan["missing"][0]["sha256"]=="b"
    assert plan["duplicates"][0]["sha256"]=="c"
