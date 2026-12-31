import io
from types import SimpleNamespace

from fastapi.testclient import TestClient
from PIL import Image
import pytest

from home_budget_pipeline.receipts import ingest, paddle_remote as remote, paddle_service as service


def runtime(**changes):
    return {'device': 'gpu:0', 'tensor_place': 'Place(gpu:0)', 'enable_mkldnn': False,
            'model_hashes': {'weights': 'baseline'}, 'cache_schema': 1, **changes}


def image_bytes(color='white'):
    buffer = io.BytesIO()
    Image.new('RGB', (20, 20), color).save(buffer, format='PNG')
    return buffer.getvalue()


def test_remote_routing_avoids_local_paddle_import(monkeypatch):
    monkeypatch.setenv('HOME_BUDGET_PADDLE_OCR', 'true')
    monkeypatch.setenv('HOME_BUDGET_PADDLE_URL', 'http://private.test:11436')
    candidate = ingest.OCRCandidate('A', (), 300, 'paddle', 'paddle', runtime=runtime())
    monkeypatch.setattr(remote, 'recognize', lambda image, *, dpi: candidate)
    monkeypatch.setattr(ingest, '_run_local_paddle_candidate', lambda *a, **k: pytest.fail('Local inference invoked'))
    assert ingest._run_paddle_candidate(None, dpi=300) is candidate


def test_remote_outage_is_recorded_without_disguised_cpu_inference(monkeypatch):
    monkeypatch.setenv('HOME_BUDGET_PADDLE_OCR', 'true')
    monkeypatch.setenv('HOME_BUDGET_PADDLE_URL', 'http://private.test:11436')
    def fail(*a, **k):
        raise TimeoutError('unavailable')
    monkeypatch.setattr(remote, 'recognize', fail)
    result = ingest._run_paddle_candidate(None, dpi=200)
    assert result.status == 'failed' and result.error_type == 'TimeoutError'
    assert result.runtime['device'] == 'unverified'


def test_disabled_engine_does_not_contact_service(monkeypatch):
    monkeypatch.delenv('HOME_BUDGET_PADDLE_OCR', raising=False)
    monkeypatch.setenv('HOME_BUDGET_PADDLE_URL', 'http://private.test:11436')
    monkeypatch.setattr(remote, 'recognize', lambda *a, **k: pytest.fail('Unexpected network request'))
    assert ingest._run_paddle_candidate(None, dpi=200).status == 'disabled'


def test_remote_preserves_geometry_and_provenance():
    payload = {'schema_version': 1, 'runtime': runtime(), 'cache_hit': True,
               'lines': [{'text': 'ITEM', 'confidence': 98.5, 'x': 10, 'y': 20, 'width': 50, 'height': 15}]}
    result = remote.decode_result(payload, dpi=300)
    assert result.lines[0] == ingest.OCRLine('ITEM', 98.5, 10, 20, 50, 15)
    metric = ingest._ocr_pass_metric(result, page=1, variant='raw', seconds=.1)
    assert metric['engine_options']['device'] == 'gpu:0'
    assert metric['engine_options']['shared_cache_hit'] is True


@pytest.mark.parametrize('changes', [{'device': 'cpu'}, {'tensor_place': 'Place(cpu)'}, {'enable_mkldnn': True}])
def test_remote_rejects_unverified_device(changes):
    with pytest.raises(ValueError):
        remote.decode_result({'schema_version': 1, 'runtime': runtime(**changes), 'lines': []}, dpi=200)


@pytest.mark.parametrize('url', ['file:///tmp/a', 'http://user:password@host', 'http://host?q=token'])
def test_unsafe_endpoint_configuration_is_rejected(url):
    with pytest.raises(ValueError):
        remote.validate_url(url)


@pytest.fixture
def endpoint(monkeypatch, tmp_path):
    monkeypatch.setenv('HOME_BUDGET_PADDLE_TOKEN', 'a' * 64)
    monkeypatch.setenv('HOME_BUDGET_PADDLE_RESULT_CACHE', str(tmp_path))
    service.app.state.runtime = runtime()
    calls = []
    def infer(image, *, dpi):
        calls.append(image.size)
        return ingest.OCRCandidate('ITEM', (ingest.OCRLine('ITEM', 99, 1, 2, 3, 4),), dpi, 'paddle', 'paddle')
    monkeypatch.setattr(ingest, '_run_local_paddle_candidate', infer)
    # Skip CUDA startup only in unit tests; deployment startup always runs it.
    return TestClient(service.app), calls, tmp_path


def post(client, content):
    return client.post('/v1/ocr', content=content, headers={'Authorization': 'Bearer ' + 'a' * 64})


def test_service_requires_authentication_before_accepting_images(endpoint):
    client, calls, _ = endpoint
    assert client.post('/v1/ocr', content=image_bytes()).status_code == 401
    assert calls == []


def test_shared_cache_reuses_inference_and_invalidates_changed_image_or_model(endpoint):
    client, calls, directory = endpoint
    first = post(client, image_bytes()).json()
    second = post(client, image_bytes()).json()
    assert first['cache_hit'] is False and second['cache_hit'] is True
    assert first['lines'] == second['lines'] and len(calls) == 1
    assert post(client, image_bytes('black')).json()['cache_hit'] is False
    service.app.state.runtime = runtime(model_hashes={'weights': 'new revision'})
    assert post(client, image_bytes()).json()['cache_hit'] is False
    assert len(calls) == 3 and len(list(directory.glob('*.json'))) == 3


def test_corrupt_cache_evidence_is_preserved_before_recomputation(endpoint):
    client, calls, directory = endpoint
    post(client, image_bytes())
    next(directory.glob('*.json')).write_text('{broken')
    assert post(client, image_bytes()).json()['cache_hit'] is False
    assert len(calls) == 2
    assert next(directory.glob('*.corrupt.*.json')).read_text() == '{broken'


def test_bad_image_is_rejected_before_inference(endpoint):
    client, calls, _ = endpoint
    assert post(client, b'not an image').status_code == 422
    assert calls == []


def test_http_client_and_service_share_results_without_local_paddle(endpoint, monkeypatch):
    client, calls, _ = endpoint
    monkeypatch.setenv('HOME_BUDGET_PADDLE_URL', 'http://private.test:11436')
    def open_request(request, *, timeout):
        assert timeout == 120
        response = client.post('/v1/ocr', content=request.data, headers=dict(request.header_items()))
        assert response.status_code == 200
        return io.BytesIO(response.content)
    monkeypatch.setattr(remote, 'build_opener', lambda *args: SimpleNamespace(open=open_request))
    image = Image.new('RGB', (20, 20), 'white')
    first = remote.recognize(image, dpi=300)
    second = remote.recognize(image, dpi=300)
    assert first.text == second.text == 'ITEM' and len(calls) == 1
    assert first.runtime['shared_cache_hit'] is False
    assert second.runtime['shared_cache_hit'] is True


def test_failed_inference_is_not_cached(endpoint, monkeypatch):
    client, calls, directory = endpoint
    monkeypatch.setattr(ingest, '_run_local_paddle_candidate', lambda *a, **k:
                        ingest.OCRCandidate('', (), 200, 'paddle', 'paddle', 'failed', 'RuntimeError'))
    assert post(client, image_bytes()).status_code == 503
    assert list(directory.iterdir()) == []
