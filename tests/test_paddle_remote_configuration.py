import json
from pathlib import Path
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import configure_paddle_remote as config
sys.path.pop(0)


def values():
    return {'HOME_BUDGET_PADDLE_URL': 'http://private.test:11436',
            'HOME_BUDGET_PADDLE_TOKEN': 'a' * 64, 'HOME_BUDGET_PADDLE_TIMEOUT': '120'}


def test_configuration_excludes_unrelated_financial_credentials():
    result = config.client_values({**values(), 'DATABASE_URL': 'private', 'RABBITMQ_URL': 'private'})
    assert set(result) == set(values()) | {'HOME_BUDGET_PADDLE_OCR'}
    assert 'private' not in json.dumps({k:v for k,v in result.items() if k != 'HOME_BUDGET_PADDLE_URL'})


def test_production_activation_refuses_old_manifests_before_secret_write(monkeypatch):
    class Cluster:
        def __init__(self, values):
            pass
        def get(self, resource):
            return {'items': []}
        def run(self, *args, **kwargs):
            pytest.fail('Secret mutation must not happen')
    monkeypatch.setattr(config, 'Cluster', Cluster)
    with pytest.raises(ValueError, match='before activation'):
        config.configure_prod({'KUBE_NAMESPACE': 'test'}, config.client_values(values()))


def test_activation_checks_restart_authorization_before_secret_mutation(monkeypatch):
    calls = []
    deployment = {'metadata': {'name': 'worker'}, 'spec': {'template': {'spec': {'containers': [
        {'envFrom': [{'secretRef': {'name': 'paddle-remote', 'optional': True}}]}]}}}}
    class Cluster:
        def __init__(self, values):
            pass
        def get(self, resource):
            return {'items': [deployment]}
        def prepare_restarts(self, names):
            calls.append(('authorize', names))
        def run(self, *args, payload=None):
            secret = json.loads(payload)
            assert secret['kind'] == 'Secret'
            assert secret['stringData'] == config.client_values(values())
            calls.append(('write',))
        def restart_deployment(self, name):
            calls.append(('restart', name))
    monkeypatch.setattr(config, 'Cluster', Cluster)
    config.configure_prod({'KUBE_NAMESPACE': 'test'}, config.client_values(values()))
    assert calls == [('authorize', ['worker']), ('write',), ('restart', 'worker')]
