import io
import json
import logging
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
import yaml

from home_budget_pipeline import telemetry
from home_budget_pipeline.receipts import evidence, ingest, ocr_results


ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def in_memory_telemetry(monkeypatch):
    pytest.importorskip("opentelemetry.sdk")
    from opentelemetry.sdk.trace import TracerProvider
    from opentelemetry.sdk.trace.export import SimpleSpanProcessor
    from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    monkeypatch.setattr(telemetry, "_tracer", provider.get_tracer("test"))
    monkeypatch.setattr(telemetry, "_receipt_counter", None)
    monkeypatch.setattr(telemetry, "_receipt_duration", None)
    monkeypatch.setattr(telemetry, "_cache_lookup_counter", None)
    monkeypatch.setattr(telemetry, "_ocr_pass_counter", None)
    monkeypatch.setattr(telemetry, "_ocr_pass_duration", None)
    monkeypatch.setattr(telemetry, "_ocr_selected_counter", None)
    yield exporter
    provider.shutdown()


def test_receipt_trace_exports_ocr_before_root_finishes(in_memory_telemetry):
    exporter = in_memory_telemetry
    run_uuid = "11111111-1111-1111-1111-111111111111"
    with telemetry.receipt_process("2026/receipt.pdf", "a" * 64, run_uuid=run_uuid) as receipt:
        with telemetry.span("receipt.cache.lookup"):
            pass
        page = telemetry.start_operation("receipt.page.processing", {"receipt.page.number": 1})
        pass_span = telemetry.start_ocr_pass({"run_uuid": run_uuid, "pass_id": 7})
        telemetry.finish_ocr_pass(pass_span, {
            "run_uuid": run_uuid,
            "pass_id": 7,
            "page_number": 1,
            "engine": "tesseract",
            "engine_type": "traditional_ocr",
            "dpi": 300,
            "psm": "6",
            "variant": "enhanced",
            "seconds": 0.25,
            "status": "success",
            "selected_base": True,
            "structural_score": 8,
            "consensus_line_coverage": 10,
            "consensus_coverage_ratio": 0.91,
        })

        # The in-memory exporter stands in for the Collector/backend boundary:
        # this pass is queryable while receipt.process is still open.
        finished = exporter.get_finished_spans()
        ocr_span = next(item for item in finished if item.name == "receipt.ocr.pass")
        assert all(item.name != "receipt.process" for item in finished)
        assert ocr_span.attributes["run_uuid"] == run_uuid
        assert ocr_span.attributes["pass_id"] == 7
        assert ocr_span.attributes["ocr.selected_base"] is True
        assert ocr_span.attributes["ocr.structural_score"] == 8
        assert ocr_span.attributes["ocr.consensus.coverage_ratio"] == 0.91

        telemetry.finish_operation(page, {"receipt.page.status": "completed"})
        for name in (
            "receipt.consensus.selection",
            "receipt.parsing",
            "receipt.reconciliation",
            "receipt.persistence",
        ):
            with telemetry.span(name):
                pass
        receipt.finish("succeeded")

    spans = exporter.get_finished_spans()
    root = next(item for item in spans if item.name == "receipt.process")
    required = {
        "receipt.cache.lookup",
        "receipt.page.processing",
        "receipt.ocr.pass",
        "receipt.consensus.selection",
        "receipt.parsing",
        "receipt.reconciliation",
        "receipt.persistence",
    }
    assert required <= {item.name for item in spans}
    assert all(
        item.context.trace_id == root.context.trace_id
        for item in spans
        if item.name != "receipt.process.failure"
    )


def test_receipt_is_searchable_from_progress_before_parent_or_page_finishes(in_memory_telemetry):
    exporter=in_memory_telemetry
    request='22222222-2222-4222-8222-222222222222'
    with telemetry.receipt_process('synthetic/example.pdf','d'*64,request_id=request) as receipt:
        marker=exporter.get_finished_spans()[0]
        assert marker.name=='receipt.progress'
        assert marker.attributes['receipt.phase']=='claimed'
        assert marker.attributes['receipt.source_reference']=='synthetic/example.pdf'
        assert marker.attributes['receipt.request_id']==request
        page=telemetry.start_operation('receipt.page.processing')
        ocr=telemetry.start_ocr_pass({'pass_id':1})
        telemetry.record_ocr_pass_completion(ocr,{'pass_id':1,'engine':'paddle','seconds':2.5,'status':'success'})
        finished=exporter.get_finished_spans()
        assert all(s.name not in {'receipt.process','receipt.page.processing','receipt.ocr.pass'} for s in finished)
        progress=finished[-1]
        assert progress.attributes['receipt.phase']=='ocr_pass_completed'
        assert progress.attributes['ocr.engine']=='paddle'
        assert progress.attributes['ocr.pass.duration']==2.5
        assert progress.context.trace_id==marker.context.trace_id
        record=logging.LogRecord('test',logging.INFO,__file__,1,'OCR progress',(),None)
        payload=json.loads(telemetry.JsonLogFormatter().format(record))
        assert payload['source_reference']=='synthetic/example.pdf' and payload['request_id']==request
        telemetry.finish_operation(ocr)
        telemetry.finish_operation(page)
        receipt.finish('succeeded')
    with telemetry.span('unrelated'):
        pass
    assert 'receipt.source_reference' not in exporter.get_finished_spans()[-1].attributes
    assert 'source_reference' not in json.loads(telemetry.JsonLogFormatter().format(record))


def test_structured_ocr_log_has_trace_and_database_correlation(in_memory_telemetry):
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(telemetry.JsonLogFormatter())
    logger = telemetry.LOG
    previous = (logger.level, logger.propagate, list(logger.handlers))
    logger.handlers = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    run_uuid = "22222222-2222-2222-2222-222222222222"
    try:
        with telemetry.receipt_process("receipt.pdf", "b" * 64, run_uuid=run_uuid) as receipt:
            pass_span = telemetry.start_ocr_pass({"run_uuid": run_uuid, "pass_id": 3})
            telemetry.finish_ocr_pass(pass_span, {
                "run_uuid": run_uuid,
                "pass_id": 3,
                "engine": "tesseract",
                "engine_type": "traditional_ocr",
                "dpi": 200,
                "psm": "4",
                "variant": "raw",
                "seconds": 0.1,
                "status": "success",
                "selected_base": False,
                "structural_score": 4,
                "consensus_line_coverage": 5,
                "consensus_coverage_ratio": 0.5,
            })
            receipt.finish("succeeded")
    finally:
        logger.level, logger.propagate, logger.handlers = previous

    record = json.loads(stream.getvalue().splitlines()[0])
    assert record["trace_id"] and len(record["trace_id"]) == 32
    assert record["span_id"] and len(record["span_id"]) == 16
    assert record["run_uuid"] == run_uuid
    assert record["pass_id"] == 3


def test_late_failure_emits_independent_error_trace(in_memory_telemetry):
    exporter = in_memory_telemetry
    with pytest.raises(RuntimeError, match="database unavailable"):
        with telemetry.receipt_process(
            "receipt.pdf",
            "d" * 64,
            run_uuid="44444444-4444-4444-4444-444444444444",
        ):
            raise RuntimeError("database unavailable")

    spans = exporter.get_finished_spans()
    root = next(item for item in spans if item.name == "receipt.process")
    failure = next(item for item in spans if item.name == "receipt.process.failure")
    assert failure.context.trace_id != root.context.trace_id
    assert failure.status.status_code.name == "ERROR"
    assert failure.attributes["run_uuid"] == root.attributes["run_uuid"]


def test_worker_trace_context_parents_collector_persistence_span(in_memory_telemetry):
    exporter = in_memory_telemetry
    with telemetry.receipt_process(
        "receipt.pdf",
        "9" * 64,
        run_uuid="99999999-9999-4999-8999-999999999999",
    ) as receipt_trace:
        carrier = ocr_results.current_trace_context()
        receipt_trace.finish("results_published")

    with telemetry.span(
        "ocr.results.persist",
        context=telemetry.extract_trace_context(carrier),
    ):
        pass

    spans = exporter.get_finished_spans()
    worker = next(item for item in spans if item.name == "receipt.process")
    collector = next(item for item in spans if item.name == "ocr.results.persist")
    assert collector.context.trace_id == worker.context.trace_id
    assert collector.parent.span_id == worker.context.span_id


def test_trace_pass_identity_matches_persisted_ocr_row(in_memory_telemetry):
    exporter = in_memory_telemetry
    run_uuid = "55555555-5555-5555-5555-555555555555"
    metrics = []
    with telemetry.receipt_process("receipt.pdf", "e" * 64, run_uuid=run_uuid) as receipt_trace:
        candidate, tracked = ingest._run_traced_ocr_pass(
            lambda: ingest.OCRCandidate(
                "TOTAL $10.00",
                (ingest.OCRLine("TOTAL $10.00", 99.0),),
                300,
                "6",
            ),
            metrics,
            run_uuid=run_uuid,
            page=1,
            engine="tesseract",
            dpi=300,
            psm="6",
            variant="raw",
        )
        assert candidate.text == "TOTAL $10.00"
        metrics[0].update({
            "selected_base": True,
            "consensus_line_coverage": 1,
            "consensus_coverage_ratio": 1.0,
        })
        telemetry.finish_ocr_pass(*tracked)
        receipt_trace.finish("succeeded")

    ocr_span = next(
        item for item in exporter.get_finished_spans() if item.name == "receipt.ocr.pass"
    )
    conn = MagicMock()
    receipt = SimpleNamespace(
        source_sha256="e" * 64,
        source_reference="receipt.pdf",
        merchant="Test",
        extraction_status="complete",
        extraction_confidence=1.0,
        worker_host="worker-1",
        worker_pid=1,
        ocr_run={
            "run_uuid": run_uuid,
            "cache_version": 13,
            "processed_at": "2026-09-14T00:00:00+00:00",
            "processing_seconds": 1.0,
            "timings": {},
            "ocr_passes": metrics,
        },
    )
    assert evidence.persist_ocr_run(conn, 9, receipt) == 1
    cursor = conn.cursor.return_value.__enter__.return_value
    pass_insert = next(
        call for call in cursor.execute.call_args_list
        if "INSERT INTO budget.receipt_ocr_passes" in call.args[0]
    )
    assert pass_insert.args[1][0:2] == (
        ocr_span.attributes["run_uuid"],
        ocr_span.attributes["pass_id"],
    )


def test_metric_dimensions_exclude_run_and_pass_identifiers(monkeypatch):
    class Instrument:
        def __init__(self):
            self.calls = []

        def add(self, value, attributes):
            self.calls.append((value, attributes))

        def record(self, value, attributes):
            self.calls.append((value, attributes))

    counter = Instrument()
    duration = Instrument()
    monkeypatch.setattr(telemetry, "_ocr_pass_counter", counter)
    monkeypatch.setattr(telemetry, "_ocr_pass_duration", duration)
    metric = {
        "run_uuid": "33333333-3333-3333-3333-333333333333",
        "pass_id": 11,
        "engine": "paddle",
        "engine_type": "traditional_ocr",
        "dpi": 200,
        "psm": "paddle",
        "variant": "raw",
        "seconds": 1.2,
        "status": "success",
        "selected_base": True,
    }
    telemetry.record_ocr_pass_completion(telemetry._NoopSpan(), metric)
    telemetry.finish_ocr_pass(telemetry._NoopSpan(), metric)
    for _, attributes in counter.calls + duration.calls:
        assert "run_uuid" not in attributes
        assert "pass_id" not in attributes
        assert attributes["engine"] == "paddle"


def test_metric_cardinality_is_bounded_as_receipt_volume_grows(monkeypatch):
    class Instrument:
        def __init__(self):
            self.calls = []

        def add(self, value, attributes):
            self.calls.append((value, attributes))

        def record(self, value, attributes):
            self.calls.append((value, attributes))

    ocr_counter = Instrument()
    ocr_duration = Instrument()
    selected_counter = Instrument()
    cache_counter = Instrument()
    monkeypatch.setattr(telemetry, "_ocr_pass_counter", ocr_counter)
    monkeypatch.setattr(telemetry, "_ocr_pass_duration", ocr_duration)
    monkeypatch.setattr(telemetry, "_ocr_selected_counter", selected_counter)
    monkeypatch.setattr(telemetry, "_cache_lookup_counter", cache_counter)

    for index in range(1000):
        metric = {
            "run_uuid": f"run-{index}",
            "pass_id": index,
            "engine": ("tesseract", "paddle")[index % 2],
            "engine_type": "traditional_ocr",
            "dpi": (200, 300)[index % 2],
            "psm": ("4", "6")[index % 2],
            "variant": ("raw", "enhanced")[index % 2],
            "seconds": 0.1,
            "status": ("success", "failed")[index % 2],
            "selected_base": index % 2 == 0,
        }
        telemetry.record_ocr_pass_completion(telemetry._NoopSpan(), metric)
        telemetry.finish_ocr_pass(telemetry._NoopSpan(), metric)
        telemetry.record_cache_lookup(index % 2 == 0)

    ocr_attributes = {
        tuple(sorted(attributes.items()))
        for instrument in (ocr_counter, ocr_duration, selected_counter)
        for _, attributes in instrument.calls
    }
    cache_attributes = {
        tuple(sorted(attributes.items())) for _, attributes in cache_counter.calls
    }
    assert len(ocr_attributes) == 2
    assert cache_attributes == {(('result', 'hit'),), (('result', 'miss'),)}
    assert all("run_uuid" not in dict(item) for item in ocr_attributes)
    assert all("pass_id" not in dict(item) for item in ocr_attributes)


def test_metric_failure_does_not_change_receipt_outcome(monkeypatch):
    class BrokenInstrument:
        def add(self, value, attributes):
            raise ConnectionError("collector unavailable")

    monkeypatch.setattr(telemetry, "_receipt_counter", BrokenInstrument())
    monkeypatch.setattr(telemetry, "_receipt_duration", None)
    with telemetry.receipt_process("receipt.pdf", "c" * 64) as receipt:
        receipt.finish("succeeded")
    assert receipt.status == "succeeded"


def test_resource_attributes_include_bounded_kubernetes_metadata(monkeypatch):
    monkeypatch.setenv("OTEL_SERVICE_NAME", "receipt-worker")
    monkeypatch.setenv("OTEL_SERVICE_VERSION", "1.2.3")
    monkeypatch.setenv("OTEL_DEPLOYMENT_ENVIRONMENT", "test")
    monkeypatch.setenv("K8S_NAMESPACE", "home-budget")
    monkeypatch.setenv("K8S_POD_NAME", "receipt-worker-abc")
    monkeypatch.setenv("K8S_POD_UID", "pod-uid")
    monkeypatch.setenv("K8S_NODE_NAME", "k3s1")
    attributes = telemetry.resource_attributes()
    assert attributes["service.name"] == "receipt-worker"
    assert attributes["service.version"] == "1.2.3"
    assert attributes["deployment.environment.name"] == "test"
    assert attributes["k8s.namespace.name"] == "home-budget"
    assert attributes["k8s.pod.name"] == "receipt-worker-abc"
    assert attributes["k8s.pod.uid"] == "pod-uid"
    assert attributes["k8s.node.name"] == "k3s1"


def test_telemetry_overlay_has_mtls_resiliency_and_worker_configuration():
    if not shutil.which("kubectl"):
        pytest.skip("kubectl is not installed")
    rendered = subprocess.check_output(
        ["kubectl", "kustomize", str(ROOT / "deploy/rabbitmq-private-telemetry")],
        text=True,
    )
    resources = {
        (item["kind"], item["metadata"]["name"]): item
        for item in yaml.safe_load_all(rendered)
    }
    collector = resources[("Deployment", "otel-collector")]
    assert collector["spec"]["replicas"] == 1
    assert collector["spec"]["strategy"]["type"] == "Recreate"
    image = collector["spec"]["template"]["spec"]["containers"][0]["image"]
    assert image == "otel/opentelemetry-collector-contrib:0.160.0"
    assert resources[("PersistentVolumeClaim", "otel-collector-storage")]

    config_resource = next(
        item for (kind, name), item in resources.items()
        if kind == "ConfigMap" and name.startswith("otel-collector-config-")
    )
    config = config_resource["data"]["collector.yaml"]
    assert "client_ca_file:" in config
    assert "tail_sampling:" in config
    assert "name: retain-errors" in config
    assert "type: status_code" in config
    assert "sampling_percentage: ${env:OTEL_TAIL_SAMPLING_PERCENTAGE}" in config
    assert "storage: file_storage" in config
    assert "queue_size: 2048" in config
    assert "max_elapsed_time: 0s" in config
    assert "job_name: otel-collector" in config
    assert "targets: [127.0.0.1:8888]" in config
    assert "job_name: fluent-bit" in config
    assert "targets: [fluent-bit:2020]" in config
    assert "job_name: rabbitmq" in config
    assert "targets: [rabbitmq:15692]" in config
    assert "receivers: [otlp, prometheus]" in config
    assert "queue_delivery_metrics" in config

    worker = resources[("Deployment", "receipt-worker-arsene")]["spec"]["template"]["spec"]
    container = next(item for item in worker["containers"] if item["name"] == "receipt-worker")
    env = {item["name"]: item for item in container["env"]}
    assert env["HOME_BUDGET_TELEMETRY_ENABLED"]["value"] == "true"
    assert env["OTEL_EXPORTER_OTLP_ENDPOINT"]["value"].startswith("https://")
    assert env["OTEL_TRACES_SAMPLER"]["value"] == "parentbased_always_on"
    assert env["K8S_POD_UID"]["valueFrom"]["fieldRef"]["fieldPath"] == "metadata.uid"
    assert any(item["name"] == "telemetry-client-tls" for item in worker["volumes"])
    assert not any(kind == "Secret" for kind, _ in resources)


def test_project_declares_python_opentelemetry_dependencies():
    project = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    assert "opentelemetry-api>=1.44,<2" in project
    assert "opentelemetry-sdk>=1.44,<2" in project
    assert "opentelemetry-exporter-otlp-proto-grpc>=1.44,<2" in project


def test_ci_validates_collector_configuration_with_deployed_version():
    workflow = (ROOT / ".github/workflows/ci.yml").read_text()
    validator = (ROOT / "scripts/validate_observability_configs.sh").read_text()
    assert "make test-observability" in workflow
    assert "otel/opentelemetry-collector-contrib:0.160.0" in validator
    assert "validate --config=/etc/otelcol-contrib/config.yaml" in validator


def test_telemetry_secret_example_targets_managed_backend():
    resources = list(
        yaml.safe_load_all(
            (ROOT / "deploy/opentelemetry/secrets.example.yaml").read_text()
        )
    )
    backend = next(
        item for item in resources if item["metadata"]["name"] == "otel-backend"
    )

    assert backend["stringData"] == {
        "endpoint": "monitoring.idc.brownrook.net:4317",
        "server-name": "monitoring.idc.brownrook.net",
    }


def test_otlp_protocol_selection_and_signal_override(monkeypatch):
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_PROTOCOL', raising=False)
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_TRACES_PROTOCOL', raising=False)
    monkeypatch.delenv('OTEL_EXPORTER_OTLP_METRICS_PROTOCOL', raising=False)
    assert '.grpc.' in telemetry._otlp_exporter_class('traces').__module__
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_PROTOCOL', 'http/protobuf')
    assert '.http.' in telemetry._otlp_exporter_class('traces').__module__
    assert '.http.' in telemetry._otlp_exporter_class('metrics').__module__
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_TRACES_PROTOCOL', 'grpc')
    assert '.grpc.' in telemetry._otlp_exporter_class('traces').__module__
    assert '.http.' in telemetry._otlp_exporter_class('metrics').__module__
    monkeypatch.setenv('OTEL_EXPORTER_OTLP_METRICS_PROTOCOL', 'invalid')
    with pytest.raises(ValueError, match='Unsupported OTLP protocol'):
        telemetry._otlp_exporter_class('metrics')


def test_http_telemetry_exports_both_signals_without_loading_grpc():
    import sys
    # A fresh interpreter represents an OCR worker and avoids global SDK state.
    script = '''
import os,sys,subprocess
from unittest.mock import MagicMock
import requests
posts=[]
class Session(requests.Session):
    def request(self,method,url,**kwargs):
        assert method.upper() == 'POST'
        posts.append((url,kwargs['data']))
        response=requests.Response()
        response.status_code=200
        response._content=b''
        return response
os.environ.update(HOME_BUDGET_TELEMETRY_ENABLED='true',
    OTEL_EXPORTER_OTLP_PROTOCOL='http/protobuf',
    OTEL_EXPORTER_OTLP_ENDPOINT='http://127.0.0.1:4318',
    OTEL_METRIC_EXPORT_INTERVAL='60000')
for signal in ('TRACES','METRICS'):
    for key in ('PROTOCOL','ENDPOINT'):
        os.environ.pop(f'OTEL_EXPORTER_OTLP_{signal}_{key}',None)
from home_budget_pipeline import telemetry
from opentelemetry import metrics
# Inject the public session argument: newer exporters may choose a different
# default HTTP transport, so patching requests.Session does not intercept it.
exporter_class = telemetry._otlp_exporter_class
def exporter_with_session(signal):
    exporter = exporter_class(signal)
    return lambda **kwargs: exporter(session=Session(), **kwargs)
telemetry._otlp_exporter_class = exporter_with_session
assert telemetry.configure_telemetry()
with telemetry.span('receipt.test'):
    subprocess.run([sys.executable,'-c','pass'],check=True)
metrics.get_meter('test').create_counter('test.counter').add(1)
telemetry.shutdown_telemetry()
assert {url for url,payload in posts} == {'http://127.0.0.1:4318/v1/traces','http://127.0.0.1:4318/v1/metrics'}, posts
assert all(isinstance(payload,bytes) and payload for url,payload in posts)
assert 'grpc' not in sys.modules
'''
    result = subprocess.run([sys.executable, '-c', script], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert 'FD from fork parent' not in result.stderr


def test_foreground_output_is_forwarded_and_terminal_streams_restored(tmp_path, monkeypatch, capsys):
    import sys
    monkeypatch.setenv('HOME_BUDGET_LOCAL_LOG_DIR', str(tmp_path))
    stdout, stderr = sys.stdout, sys.stderr
    with telemetry.local_command_logging('enrichment'):
        print('first item selected')
        print('search progress', file=sys.stderr)
        telemetry.LOG.info('item completed')
    captured = capsys.readouterr()
    assert captured.out == 'first item selected\n'
    assert 'search progress' in captured.err
    assert 'item completed' in captured.err
    text = (tmp_path / 'enrichment.log').read_text()
    assert text.count('first item selected') == 1
    assert text.count('item completed') == 1
    assert 'search progress' in text
    assert sys.stdout is stdout and sys.stderr is stderr
    assert (tmp_path / 'enrichment.log').stat().st_mode & 0o777 == 0o600


def test_local_command_failure_is_saved_and_raised(tmp_path, monkeypatch):
    from home_budget_pipeline import cli
    monkeypatch.setenv('HOME_BUDGET_LOCAL_LOG_DIR', str(tmp_path))
    monkeypatch.setenv('DATABASE_URL', 'postgresql://unused')
    monkeypatch.setenv('BRAVE_SEARCH_API_KEY', 'test-key')
    monkeypatch.setattr(cli.receipt_enrichment, 'resolve_item_ids', lambda *args: (1,))
    def fail(**kwargs): raise TimeoutError('test search timeout')
    monkeypatch.setattr(cli.receipt_enrichment, 'run', fail)
    with pytest.raises(TimeoutError, match='test search timeout'):
        cli.main(['receipts', 'enrich', '--receipt', '1', '--limit', '1'])
    rows = [json.loads(line) for line in (tmp_path / 'enrichment.log').read_text().splitlines()]
    assert any('command_started' in row['message'] for row in rows)
    failure = next(row for row in rows if row['level'] == 'ERROR')
    assert 'command_failed' in failure['message']
    assert 'TimeoutError: test search timeout' in failure['exception']


def test_local_web_wrapper_captures_output_and_preserves_failure(tmp_path, arsene_development_environment):
    import sys
    root = tmp_path / 'repo'
    (root / 'scripts').mkdir(parents=True)
    script = root / 'scripts/run_local_web.sh'
    script.write_text((ROOT / 'scripts/run_local_web.sh').read_text())
    (root / '.env.dev').write_text('LEDGER_PROXY_SECRET=test\n')
    (root / '.venv/bin').mkdir(parents=True)
    (root / '.venv/bin/python').symlink_to(sys.executable)
    uvicorn = root / '.venv/bin/uvicorn'
    uvicorn.write_text('#!/bin/sh\necho "test access log"\necho "test web error" >&2\nexit 7\n')
    uvicorn.chmod(0o700)
    import os
    env = os.environ.copy()
    env.update(arsene_development_environment)
    env['PYTHONPATH'] = str(ROOT / 'src')
    env.pop('HOME_BUDGET_LOCAL_LOG_DIR', None)
    result = subprocess.run(['bash', str(script)], env=env, capture_output=True, text=True)
    assert result.returncode == 7
    text = (root / '.local-services/web.log').read_text()
    assert 'test access log' in text and 'test web error' in text
    assert 'test access log' in result.stdout


@pytest.mark.parametrize('fails', [False, True])
def test_publisher_command_logs_share_exported_trace_and_flush_after_completion(
    tmp_path, monkeypatch, in_memory_telemetry, fails,
):
    from home_budget_pipeline import cli, receipt_lineage
    from opentelemetry import trace

    monkeypatch.setenv('HOME_BUDGET_LOCAL_LOG_DIR', str(tmp_path))
    monkeypatch.setattr(telemetry, 'configure_telemetry', lambda: True)
    monkeypatch.setattr(receipt_lineage, 'record', lambda *args, **kwargs: None)
    flushes = []

    class Provider:
        def force_flush(self, **kwargs):
            # Export must happen after the root span ends, including failures.
            assert not trace.get_current_span().get_span_context().is_valid
            flushes.append(len(in_memory_telemetry.get_finished_spans()))

        def shutdown(self):
            pass

    monkeypatch.setattr(telemetry, '_tracer_provider', Provider())
    monkeypatch.setattr(telemetry, '_meter_provider', None)

    def publish(args):
        receipt_lineage.start_batch(SimpleNamespace(), 'synthetic-batch', 2, 'receipts.v1.work')
        telemetry.shutdown_telemetry()  # Existing handler cleanup must defer.
        assert not flushes
        if fails:
            raise RuntimeError('synthetic publication failure')
        return 0

    monkeypatch.setattr(cli, '_process_receipts', publish)
    if fails:
        with pytest.raises(RuntimeError, match='synthetic publication failure'):
            cli.main(['receipts', 'process'])
    else:
        assert cli.main(['receipts', 'process']) == 0
    rows = [json.loads(line) for line in (tmp_path / 'publisher.log').read_text().splitlines()]
    batch = next(row for row in rows if row.get('event') == 'batch_started')
    final_event = 'command_failed' if fails else 'command_completed'
    completed = next(row for row in rows if final_event in row['message'])
    started = next(row for row in rows if 'command_started' in row['message'])
    spans = in_memory_telemetry.get_finished_spans()
    root = next(s for s in spans if s.name == 'ledger.command')
    assert root.attributes['ledger.operation'] == 'receipts process'
    assert {row['trace_id'] for row in (started, batch, completed)} == {f'{root.context.trace_id:032x}'}
    assert {row['span_id'] for row in (started, batch, completed)} == {f'{root.context.span_id:016x}'}
    assert flushes == [1]


@pytest.mark.parametrize('configured', [False, True])
def test_resume_retained_alloy_does_not_restart_receipt_workers(tmp_path, monkeypatch, configured):
    import runpy
    import sys
    root = tmp_path / 'repo'
    script = root / 'scripts/local_telemetry.py'
    script.parent.mkdir(parents=True)
    script.write_text((ROOT / 'scripts/local_telemetry.py').read_text())
    if configured:
        agent = root / '.local-services/telemetry/agent.env'
        agent.parent.mkdir(parents=True)
        agent.write_text('retained configuration')
    calls = []
    services = SimpleNamespace(NAMES=None)
    services.main = lambda: calls.append((services.NAMES, tuple(sys.argv[1:])))
    monkeypatch.setitem(sys.modules, 'receipt_services', services)
    # Resume must not read monitoring secrets, rewrite settings or recopy PKI.
    def unexpected_prepare(*args):
        pytest.fail('resume attempted to reconfigure telemetry')
    monkeypatch.setitem(sys.modules, 'postgres_credentials', SimpleNamespace(read_env=unexpected_prepare))
    monkeypatch.setattr(sys, 'argv', [str(script), 'resume'])
    if configured:
        runpy.run_path(str(script), run_name='__main__')
        assert calls == [(('alloy',), ('start',))]
        assert agent.read_text() == 'retained configuration'
    else:
        with pytest.raises(SystemExit) as error:
            runpy.run_path(str(script), run_name='__main__')
        assert error.value.code == 2
        assert calls == []
