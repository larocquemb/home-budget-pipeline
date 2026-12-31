"""Namespace-scoped Kubernetes worker inventory, exported through existing OTLP."""
import json
import logging
import os
from pathlib import Path
import signal
import ssl
import threading
import time
from urllib.parse import urlencode
from urllib.request import Request, urlopen


def count_ready(pods, nodes):
    counts = dict.fromkeys(nodes, 0)
    for pod in pods:
        if pod.get('metadata', {}).get('deletionTimestamp'):
            continue
        node = pod.get('spec', {}).get('nodeName')
        if not node:
            continue
        counts.setdefault(node, 0)
        status = pod.get('status', {})
        ready = any(c.get('type') == 'Ready' and c.get('status') == 'True'
                    for c in status.get('conditions', []))
        if status.get('phase') == 'Running' and ready:
            counts[node] += 1
    return counts


def list_workers(namespace):
    account = Path('/var/run/secrets/kubernetes.io/serviceaccount')
    context = ssl.create_default_context(cafile=str(account / 'ca.crt'))
    token = (account / 'token').read_text().strip()
    base = 'https://kubernetes.default.svc/api/v1/namespaces/' + namespace + '/pods'
    pods = []
    continuation = ''
    while True:
        query = {'labelSelector': 'workload=receipt-worker', 'limit': '100'}
        if continuation:
            query['continue'] = continuation
        request = Request(base + '?' + urlencode(query), headers={'Authorization': 'Bearer ' + token})
        with urlopen(request, context=context, timeout=10) as response:
            page = json.load(response)
        pods.extend(page['items'])
        continuation = page.get('metadata', {}).get('continue', '')
        if not continuation:
            return pods


def main():
    from home_budget_pipeline import telemetry
    from opentelemetry import metrics
    from opentelemetry.metrics import Observation
    telemetry.configure_logging()
    if not telemetry.configure_telemetry():
        raise RuntimeError('Cannot configure existing OTLP telemetry')
    namespace = os.environ['K8S_NAMESPACE']
    nodes = os.environ['WORKER_NODES'].split(',')
    state = {'counts': None, 'checked': 0}
    lock = threading.Lock()
    attrs = {'environment': 'production'}
    def ready(options):
        with lock:
            counts = state['counts']
        return [] if counts is None else [Observation(n, dict(attrs, worker_node=node)) for node, n in counts.items()]
    def available(options):
        with lock:
            valid = state['counts'] is not None
        return [Observation(int(valid), attrs)]
    def checked(options):
        with lock:
            stamp = state['checked']
        return [Observation(stamp, attrs)]
    meter = metrics.get_meter('home-budget-worker-inventory')
    meter.create_observable_gauge('brownrook.receipt.worker.inventory.checked', callbacks=[checked], unit='s')
    meter.create_observable_gauge('brownrook.receipt.workers.ready', callbacks=[ready], description='Running, Ready receipt worker pods, excluding terminating pods.')
    meter.create_observable_gauge('brownrook.receipt.worker.inventory.available', callbacks=[available], unit='1')
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.is_set():
        try:
            counts = count_ready(list_workers(namespace), nodes)
        except Exception as error:
            # Never publish stale or fabricated zero worker counts after an API failure.
            logging.getLogger(__name__).warning('Worker inventory unavailable: %s', type(error).__name__)
            counts = None
        with lock:
            state.update(counts=counts, checked=time.time())
        stop.wait(15)
    telemetry.shutdown_telemetry()


if __name__ == '__main__':
    main()
