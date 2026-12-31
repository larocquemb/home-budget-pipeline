import importlib.util
from pathlib import Path
from unittest.mock import patch
import json

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('worker_counts', ROOT / 'deploy/opentelemetry/receipt-worker-counts.py')
observer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(observer)


def pod(node='longbow', phase='Running', ready='True', deleting=False):
    return {'metadata': {'deletionTimestamp': 'now'} if deleting else {},
            'spec': {'nodeName': node},
            'status': {'phase': phase, 'conditions': [{'type': 'Ready', 'status': ready}]}}


def test_counts_exclude_terminating_pending_and_unready_workers():
    pods = [pod(), pod(), pod(ready='False'), pod(deleting=True), pod(phase='Pending'),
            pod(node=None), pod(node='new-node'), {'status': {'phase': 'Running'}}]
    assert observer.count_ready(pods, ['arsene', 'longbow', 'k3s1']) == {
        'arsene': 0, 'longbow': 2, 'k3s1': 0, 'new-node': 1}


def test_list_workers_retains_all_pages_and_scopes_namespace_and_selector():
    from io import BytesIO
    responses = [BytesIO(json.dumps({'items': [pod()], 'metadata': {'continue': 'next page'}}).encode()),
                 BytesIO(json.dumps({'items': [pod()], 'metadata': {}}).encode())]
    with patch.object(observer.ssl, 'create_default_context'), patch.object(observer.Path, 'read_text', return_value='token'), patch.object(observer, 'urlopen', side_effect=responses) as fetch:
        assert len(observer.list_workers('home-budget')) == 2
    urls = [call.args[0].full_url for call in fetch.call_args_list]
    assert all('/namespaces/home-budget/pods?' in url and 'labelSelector=workload%3Dreceipt-worker' in url for url in urls)
    assert 'continue=next+page' in urls[1]


def test_failed_inventory_is_not_a_successful_empty_result():
    import pytest
    with patch.object(observer.ssl, 'create_default_context'), patch.object(observer.Path, 'read_text', return_value='token'), patch.object(observer, 'urlopen', side_effect=OSError('unavailable')):
        with pytest.raises(OSError):
            observer.list_workers('home-budget')
