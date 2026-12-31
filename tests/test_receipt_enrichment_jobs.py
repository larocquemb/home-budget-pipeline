from contextlib import contextmanager
from uuid import uuid4
import pytest
from home_budget_pipeline.web import enrichment_jobs
from home_budget_pipeline import model_collaboration_queue as queue


def test_explicit_enrichment_dispatches_only_valid_receipt_items(monkeypatch):
    calls=[]
    class Service:
        def _fetch(self,sql,params):return [{'id':12,'store_name':'Bass Pro Shops'},{'id':13,'store_name':'Bass Pro Shops'}]
    class Store:
        def __init__(self,dsn):pass
        def add(self,*args):calls.append(args)
        def close(self):pass
    class Connection:
        is_open=True
        def channel(self):return object()
        def close(self):pass
    from home_budget_pipeline.receipts import queue_ingest
    monkeypatch.setattr(queue,'Store',Store)
    monkeypatch.setattr(queue_ingest,'connect_broker',lambda url:Connection())
    monkeypatch.setattr(queue,'declare',lambda *a,**kw:None)
    published=[]
    monkeypatch.setattr(queue,'notification',lambda *a:published.append(a[2]))
    monkeypatch.setenv('DATABASE_URL','test');monkeypatch.setenv('RABBITMQ_URL','test')
    request=uuid4()
    result=enrichment_jobs.enqueue(Service(),'a'*64,[13],request,{'user':'Test reviewer'})
    assert result['item_ids']==[13] and published==[request]
    assert calls[0][3]['kind']=='receipt_enrichment' and calls[0][3]['reply'] is None
    with pytest.raises(ValueError):enrichment_jobs.enqueue(Service(),'a'*64,[99],uuid4(),{})
    assert len(calls)==1


def test_enrichment_worker_uses_existing_pipeline_and_rechecks_source(monkeypatch):
    from home_budget_pipeline import product_enrichment
    import psycopg
    class Connection:
        def execute(self,*args):return self
        def fetchall(self):return [(12,)]
    @contextmanager
    def connect(dsn):yield Connection()
    monkeypatch.setattr(psycopg,'connect',connect)
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY','test-key')
    calls=[]
    monkeypatch.setattr(product_enrichment,'run',lambda **kw:calls.append(kw) or {'accepted':1})
    result=queue.execute_task({'kind':'receipt_enrichment','item_ids':[12],'source_sha256':'a'*64},'test')
    assert result['stats']['accepted']==1 and calls[0]['item_ids']==(12,) and calls[0]['write_db']
    with pytest.raises(ValueError):queue.execute_task({'kind':'receipt_enrichment','item_ids':[13],'source_sha256':'a'*64},'test')
    assert len(calls)==1
