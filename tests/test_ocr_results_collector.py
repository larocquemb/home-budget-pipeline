import json
import sys
from contextlib import contextmanager
from pathlib import Path
from threading import Event, Thread
from types import SimpleNamespace

import pytest

from home_budget_pipeline.receipts import ingest, ocr_collector, ocr_results
from home_budget_pipeline.receipts import queue_ingest as queue
from home_budget_pipeline.receipts.message import ReceiptMessage


RUN_UUID = "11111111-1111-1111-1111-111111111111"


def result_receipt(path: Path) -> ingest.ScannedReceipt:
    receipt = ingest.ScannedReceipt(
        path=str(path),
        source_reference=path.name,
        source_sha256=queue.backlog.scan.sha256_file(path),
        merchant="Test Shop",
        transaction_date="2026-09-16",
        receipt_id="r-1",
        subtotal=9.0,
        tax=1.0,
        total=10.0,
        payment_method="credit",
        card_last4="1234",
        items=[ingest.ScannedItem("Tea", 10.0)],
        text="Tea 10.00\nTOTAL 10.00",
        extraction_confidence=0.95,
        extraction_status="complete",
    )
    receipt.transaction_datetime = "2026-09-16T12:30:00"
    receipt.ocr_run = {
        "run_uuid": RUN_UUID,
        "cache_version": 13,
        "processed_at": "2026-09-16T17:30:00+00:00",
        "processing_seconds": 0.4,
        "timings": {"text_extraction_seconds": 0.3},
        "ocr_passes": [{
            "schema_version": 1,
            "run_uuid": RUN_UUID,
            "pass_id": 1,
            "page_number": 1,
            "engine": "tesseract",
            "engine_type": "traditional_ocr",
            "dpi": 300,
            "psm": "6",
            "variant": "raw",
            "seconds": 0.3,
            "status": "success",
            "error_type": None,
            "line_count": 2,
            "character_count": 22,
            "structural_score": 12,
            "summary_score": 100,
            "valid_timestamp": True,
            "selected_base": True,
            "consensus_line_coverage": 2,
            "consensus_coverage_ratio": 1.0,
            "quality": {"line_count": 2},
            "engine_options": {"psm": "6"},
            "usage": {},
            "provenance": {},
            "text": "alternate full OCR text",
        }],
    }
    return receipt


def test_field_decisions_survive_worker_collector_round_trip(tmp_path):
    source = tmp_path / 'receipt.pdf'
    source.write_bytes(b'receipt')
    receipt = result_receipt(source)
    receipt.field_decisions = {'card_last4': {'policy': 'test-policy', 'value': '1234',
        'status': 'selected', 'candidates': [{'value': '1234', 'source': {'pass_id': 7}}]}}
    receipt.field_decisions['layout_profile'] = {
        'policy': 'merchant-layout-profiles-v1', 'status': 'selected',
        'value': 'costco/v1/warehouse-stock',
        'candidates': [{'profile': 'costco', 'version': 1, 'header_lines': [1]}],
        'rewrites': [{'start_line': 4, 'end_line': 5, 'rule': 'referenced-stock-discount'}],
    }
    event = ocr_results.result_messages_for_receipt(receipt)[0]
    restored = ocr_results.receipt_from_message(event)
    assert restored.field_decisions == receipt.field_decisions
    # Retained older messages remain readable without the optional evidence.
    event.payload['receipt'].pop('field_decisions')
    assert ocr_results.receipt_from_message(event).field_decisions == {}


def test_versioned_run_and_pass_contract_round_trip_with_artifact(tmp_path):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    cache = tmp_path / "cache"
    cache.mkdir()
    cache_path = cache / "receipt.pdf.json"
    cache_path.write_text('{"large":"artifact"}', encoding="utf-8")

    events = ocr_results.result_messages_for_receipt(
        result_receipt(source),
        cache_path=cache_path,
        cache_root=cache,
        trace_context={"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"},
    )

    assert [event.event_type for event in events] == [
        ocr_results.RUN_COMPLETED,
        ocr_results.PASS_COMPLETED,
    ]
    assert events[0].pass_id is None
    assert events[1].pass_id == 1
    assert events[0].source_sha256 == events[1].source_sha256
    assert events[0].worker == events[1].worker
    assert events[0].trace_context == events[1].trace_context
    assert events[0].artifacts[0].uri.endswith("/receipt.pdf.json")
    assert events[0].artifacts[0].size_bytes == cache_path.stat().st_size
    assert "text" not in events[1].payload["pass"]
    assert events[0].payload["receipt"]["text"].endswith("TOTAL 10.00")
    assert [ocr_results.OcrResultMessage.from_bytes(event.to_bytes()) for event in events] == events


def test_configured_object_store_is_written_before_event_publication(tmp_path, monkeypatch):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    cache = tmp_path / "cache"
    cache.mkdir()
    cache_path = cache / "receipt.pdf.json"
    cache_path.write_bytes(b'{"large":"artifact"}')
    calls = []
    client = SimpleNamespace(put_object=lambda **kwargs: calls.append(kwargs))
    monkeypatch.setitem(
        sys.modules,
        "boto3",
        SimpleNamespace(client=lambda **kwargs: client),
    )
    monkeypatch.setenv("OCR_ARTIFACT_S3_BUCKET", "ledger-artifacts")
    monkeypatch.setenv("OCR_ARTIFACT_S3_PREFIX", "receipts/ocr")
    monkeypatch.setenv("OCR_ARTIFACT_S3_ENDPOINT", "https://objects.example")
    monkeypatch.setenv("OCR_ARTIFACT_S3_REGION", "ca-central-1")

    artifact = ocr_results.artifact_reference(cache_path, cache)

    assert artifact.uri == "s3://ledger-artifacts/receipts/ocr/receipt.pdf.json"
    assert calls == [{
        "Bucket": "ledger-artifacts",
        "Key": "receipts/ocr/receipt.pdf.json",
        "Body": b'{"large":"artifact"}',
        "ContentType": "application/json",
        "Metadata": {"sha256": artifact.sha256},
    }]


@pytest.mark.parametrize("mutation", [
    lambda value: value.update(schema_version=2),
    lambda value: value.update(run_uuid="bad"),
    lambda value: value.update(source_reference="../escape.pdf"),
    lambda value: value.update(trace_context={}),
    lambda value: value.update(pass_id=4),
])
def test_result_contract_rejects_invalid_or_inconsistent_messages(tmp_path, mutation):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    event = ocr_results.result_messages_for_receipt(
        result_receipt(source),
        trace_context={"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"},
    )[1]
    value = json.loads(event.to_bytes())
    mutation(value)
    with pytest.raises(ocr_results.InvalidOcrResultMessage):
        ocr_results.OcrResultMessage.from_bytes(json.dumps(value).encode())


def test_result_topology_is_quorum_bounded_retry_and_dlq():
    declarations = []
    channel = SimpleNamespace(**{
        name: lambda _name=name, **kwargs: declarations.append((_name, kwargs))
        for name in ("exchange_declare", "queue_declare", "queue_bind", "confirm_delivery")
    })
    topology = ocr_collector.ResultTopology()
    ocr_collector.declare_result_topology(channel, topology)
    queues = {kwargs["queue"]: kwargs for method, kwargs in declarations if method == "queue_declare"}
    assert queues[topology.work]["arguments"]["x-queue-type"] == "quorum"
    assert queues[topology.retry]["arguments"]["x-message-ttl"] == 60000
    assert queues[topology.retry]["arguments"]["x-dead-letter-exchange"] == topology.work
    assert queues[topology.work]["arguments"]["x-dead-letter-exchange"] == topology.dead


@pytest.fixture
def channel(monkeypatch):
    monkeypatch.setitem(sys.modules, "pika", SimpleNamespace(BasicProperties=SimpleNamespace))
    events = []
    return SimpleNamespace(
        events=events,
        basic_publish=lambda **kwargs: events.append(("publish", kwargs)),
        basic_ack=lambda **kwargs: events.append(("ack", kwargs)),
    )


def test_collector_ack_follows_commit_and_retry_publish_precedes_ack(tmp_path, channel):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    event = ocr_results.result_messages_for_receipt(
        result_receipt(source),
        trace_context={"traceparent": "00-" + "a" * 32 + "-" + "b" * 16 + "-01"},
    )[0]
    topology = ocr_collector.ResultTopology()

    def commit(message):
        channel.events.append(("commit", message.message_id))
        return "succeeded"

    ocr_collector.handle_result_delivery(channel, 7, event.to_bytes(), commit, topology)
    assert [item[0] for item in channel.events] == ["commit", "ack"]

    channel.events.clear()
    ocr_collector.handle_result_delivery(
        channel,
        8,
        event.to_bytes(),
        lambda message: (_ for _ in ()).throw(RuntimeError("database unavailable")),
        topology,
    )
    assert [item[0] for item in channel.events] == ["publish", "ack"]
    publication = channel.events[0][1]
    assert publication["exchange"] == topology.retry
    retried = ocr_results.OcrResultMessage.from_bytes(publication["body"])
    assert retried.attempt == 2
    assert publication["properties"].headers == {
        "error_type": "RuntimeError",
        "error_message": "database unavailable",
    }


@pytest.mark.parametrize('cache_hits', [0, 1])
def test_ocr_worker_produces_results_without_opening_database(tmp_path, monkeypatch, cache_hits):
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    receipt = result_receipt(source)
    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "receipt.pdf.json").write_text("{}", encoding="utf-8")
    monkeypatch.setattr(queue.backlog, "parse_scans_parallel", lambda *args, **kwargs: ([receipt], cache_hits))
    monkeypatch.setattr(
        queue.backlog.scan,
        "_db_connect",
        lambda *args, **kwargs: pytest.fail("OCR worker opened PostgreSQL"),
    )
    args = SimpleNamespace(receipt_root=str(tmp_path), ocr_cache=str(cache))

    result = queue.produce_result_messages(
        ReceiptMessage(receipt.source_sha256, source.name), args,
    )
    status, events = result

    assert result.cache_hit is bool(cache_hits)
    assert status == "results_published"
    assert len(events) == 2
    assert events[0].payload["persistence_mode"] == "normal"


def test_duplicate_cache_request_reuses_locked_valid_artifact(tmp_path, monkeypatch, caplog):
    monkeypatch.setenv("K8S_NODE_NAME", "receipt-node-2")
    source = tmp_path / "receipt.pdf"
    source.write_bytes(b"receipt")
    receipt = result_receipt(source)
    cache = tmp_path / "cache"
    cache.mkdir()
    cache_path = cache / "receipt.pdf.json"
    refreshes = []

    def parse(*args, **kwargs):
        refresh = args[4]
        refreshes.append(refresh)
        if refresh:
            cache_path.write_text('{"cache":"rebuilt"}', encoding="utf-8")
        return [receipt], 0 if refresh else 1

    monkeypatch.setattr(queue.backlog, "parse_scans_parallel", parse)
    caplog.set_level("INFO", logger=queue.__name__)
    args = SimpleNamespace(receipt_root=str(tmp_path), ocr_cache=str(cache))
    message = ReceiptMessage(
        receipt.source_sha256,
        source.name,
        version=3,
        request_id="740023b1-a078-4914-b074-81bd7129bb75",
        batch_id="840023b1-a078-4914-b074-81bd7129bb75",
        batch_index=1,
        batch_total=1,
    )

    first_result = queue.produce_result_messages(message, args)
    duplicate_result = queue.produce_result_messages(message, args)
    cache_path.unlink()
    repaired_result = queue.produce_result_messages(message, args)
    first, _ = first_result
    duplicate, _ = duplicate_result
    repaired, _ = repaired_result
    assert [result.cache_hit for result in (first_result, duplicate_result, repaired_result)] == [False, True, False]

    assert (first, duplicate, repaired) == (
        "cache_results_published",
        "cache_results_republished",
        "cache_results_published",
    )
    assert refreshes == [True, False, True]
    marker = queue._cache_rebuild_marker(cache, message)
    assert marker.is_file()
    assert "worker_host=" in caplog.text
    assert "worker_pid=" in caplog.text
    assert "worker_node=receipt-node-2" in caplog.text
    assert "source_reference=receipt.pdf" in caplog.text
    assert f"request_id={message.request_id}" in caplog.text
    assert "status=cache_ready" in caplog.text
    assert "completed=1/1" in caplog.text


def test_cache_rebuild_lock_serializes_the_same_source(tmp_path, caplog):
    caplog.set_level('INFO', logger=queue.__name__)
    first_acquired = Event()
    release_first = Event()
    second_attempting = Event()
    second_acquired = Event()
    source_sha256 = "a" * 64

    def hold_first_lock():
        with queue.cache_rebuild_lock(tmp_path, source_sha256):
            first_acquired.set()
            release_first.wait(timeout=2)

    def wait_for_same_lock():
        second_attempting.set()
        with queue.cache_rebuild_lock(tmp_path, source_sha256):
            second_acquired.set()

    first = Thread(target=hold_first_lock)
    second = Thread(target=wait_for_same_lock)
    first.start()
    try:
        assert first_acquired.wait(timeout=1)
        second.start()
        assert second_attempting.wait(timeout=1)
        assert not second_acquired.wait(timeout=0.1)
    finally:
        release_first.set()
        first.join(timeout=1)
    second.join(timeout=1)

    assert not first.is_alive()
    assert not second.is_alive()
    assert second_acquired.is_set()
    events = [r for r in caplog.records if getattr(r,'event','').startswith('cache_lock_')]
    assert [r.event for r in events].count('cache_lock_waiting') == 1
    acquired = [r for r in events if r.event == 'cache_lock_acquired']
    assert len(acquired) == 2
    assert all(r.source_sha256 == source_sha256 and r.lock_wait_seconds >= 0 for r in acquired)
    from home_budget_pipeline.telemetry import JsonLogFormatter
    waiting = next(r for r in events if r.event == 'cache_lock_waiting')
    assert json.loads(JsonLogFormatter().format(waiting))['processing_phase'] == 'waiting_for_cache_lock'


def test_cache_lock_logs_request_identity_and_releases_after_failure(tmp_path, caplog):
    caplog.set_level('INFO', logger=queue.__name__)
    message = ReceiptMessage('b'*64, 'example.pdf', version=2,
                             request_id='740023b1-a078-4914-b074-81bd7129bb75')
    with pytest.raises(RuntimeError):
        with queue.cache_rebuild_lock(tmp_path, message.source_sha256, message=message):
            raise RuntimeError('synthetic parser failure')
    with queue.cache_rebuild_lock(tmp_path, message.source_sha256, message=message):
        pass
    assert not any(getattr(r,'event',None)=='cache_lock_waiting' for r in caplog.records)
    acquired = [r for r in caplog.records if getattr(r,'event',None)=='cache_lock_acquired']
    assert len(acquired)==2
    assert all(r.request_id==message.request_id and r.source_reference=='example.pdf' for r in acquired)


def test_cli_exposes_dedicated_collector(monkeypatch):
    from home_budget_pipeline.cli import build_parser

    monkeypatch.setenv("DATABASE_URL", "dbname=test")
    monkeypatch.setenv("RABBITMQ_URL", "amqp://example/")
    args = build_parser().parse_args(["receipts", "collect"])
    assert args.handler is ocr_collector.run_collector
    assert args.db_dsn == "dbname=test"


@pytest.mark.parametrize('existing', [False, True])
def test_cache_only_saves_independent_run_without_creating_receipt_or_expenses(tmp_path, monkeypatch, existing):
    source = tmp_path / 'receipt.pdf'
    source.write_bytes(b'receipt')
    event = ocr_results.result_messages_for_receipt(
        result_receipt(source), persistence_mode='cache_only',
        request_id='740023b1-a078-4914-b074-81bd7129bb75',
        trace_context={'traceparent': '00-' + 'a' * 32 + '-' + 'b' * 16 + '-01'},
    )[0]
    class Connection:
        def __init__(self):
            self.exists = existing
            self.calls = []
        def cursor(self): return self
        def __enter__(self): return self
        def __exit__(self, *args): pass
        def execute(self, sql, params=()):
            self.calls.append((sql, params))
            if 'INSERT INTO budget.receipt_evidence' in sql:
                self.exists = True
        def fetchone(self): return (42,) if self.exists else None
    conn = Connection()
    runs = []
    monkeypatch.setattr(ocr_collector, 'persist_ocr_run', lambda c, evidence_id, receipt, schema: runs.append(evidence_id))
    for _ in range(2):
        ocr_collector._persist_cache_only(conn, event, result_receipt(source), 'budget')
    inserts = [q for q, _ in conn.calls if 'INSERT INTO budget.receipt_evidence' in q]
    assert inserts == []
    assert runs == ([42, 42] if existing else [None, None])
    for query, _ in conn.calls:
        assert 'budget.expenses' not in query
        assert 'receipt_processing_status' not in query
        assert 'UPDATE budget.receipt_evidence' not in query


@pytest.mark.parametrize('worker_status,balanced,expected', [
    ('complete',False,'review'),('complete',True,'complete'),('review',True,'review'),
])
def test_collector_rechecks_current_rules_without_promoting_worker_review(tmp_path,worker_status,balanced,expected):
    source=tmp_path/'synthetic.pdf'
    source.write_bytes(b'synthetic')
    receipt=result_receipt(source)
    receipt.extraction_status=worker_status
    if balanced:
        receipt.items[0].line_total=receipt.subtotal
    event=ocr_results.result_messages_for_receipt(receipt)[0]
    restored=ocr_results.receipt_from_message(event)
    assert restored.extraction_status == expected
    assert event.payload['receipt']['extraction_status'] == worker_status
    if not balanced:
        assert 'item_total_mismatch' in restored.review_reasons


def test_separate_page_text_survives_worker_collector_contract_and_legacy_messages(tmp_path):
    source=tmp_path/'receipt.png';source.write_bytes(b'synthetic source')
    receipt=result_receipt(source)
    receipt.page_text=['First Sauce $4.20','Bread Rolls $3.20\nSUBTOTAL $7.40']
    event=ocr_results.result_messages_for_receipt(receipt)[0]
    restored=ocr_results.receipt_from_message(ocr_results.OcrResultMessage.from_bytes(event.to_bytes()))
    assert restored.page_text==receipt.page_text
    import json
    legacy=json.loads(event.to_bytes())
    legacy['payload']['receipt'].pop('page_text')
    decoded=ocr_results.OcrResultMessage.from_bytes(json.dumps(legacy).encode())
    assert ocr_results.receipt_from_message(decoded).page_text==[]
    legacy['payload']['receipt']['page_text']='not an array'
    with pytest.raises(ocr_results.InvalidOcrResultMessage,match='page_text'):
        ocr_results.OcrResultMessage.from_bytes(json.dumps(legacy).encode())


@pytest.mark.parametrize('mode,expected_refresh',[('auto',False),('fresh',True)])
def test_reprocess_mode_is_decided_in_worker_and_stays_on_result_pipeline(tmp_path,monkeypatch,mode,expected_refresh):
    source=tmp_path/'receipt.pdf';source.write_bytes(b'receipt')
    receipt=result_receipt(source);cache=tmp_path/'cache';cache.mkdir()
    (cache/'receipt.pdf.json').write_text('{}')
    def parse(*args,**kwargs):
        assert args[4] is expected_refresh
        return [receipt],int(not expected_refresh)
    monkeypatch.setattr(queue.backlog,'parse_scans_parallel',parse)
    message=ReceiptMessage(receipt.source_sha256,source.name,version=2,
                           request_id='740023b1-a078-4914-b074-81bd7129bb75',ocr_mode=mode)
    result=queue.produce_result_messages(message,SimpleNamespace(receipt_root=str(tmp_path),ocr_cache=str(cache)))
    assert result.cache_hit is (not expected_refresh)
    assert result[1][0].payload['persistence_mode']=='reprocess'
