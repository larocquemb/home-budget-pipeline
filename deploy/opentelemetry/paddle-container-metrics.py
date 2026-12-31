"""Read-only rootless Paddle cgroup metrics; no model or receipt data access."""
import json
import os
from pathlib import Path
import re
import signal
import threading
import time


def read_snapshot(metadata, root):
    try:
        status = json.loads(Path(metadata).read_text())
        container_id = status['container_id']
        if status['name'] != 'home-budget-paddle-gpu' or not re.fullmatch('[0-9a-f]{64}', container_id):
            raise ValueError('Unexpected container identity')
        root = Path(root).resolve()
        group = (root / ('libpod-' + container_id + '.scope') / 'container').resolve()
        if not group.is_relative_to(root):
            raise ValueError('Cgroup escapes read-only root')
        def number(name):
            return int((group/name).read_text().strip())
        def fields(name):
            return dict(line.split() for line in (group/name).read_text().splitlines())
        cpu = fields('cpu.stat')
        memory = number('memory.current')
        inactive = int(fields('memory.stat').get('inactive_file', 0))
        return {'available': 1, 'cpu_seconds': int(cpu['usage_usec']) / 1_000_000,
                'memory_current_bytes': memory, 'memory_working_set_bytes': max(0, memory-inactive),
                'pids': number('pids.current')}
    except (OSError, ValueError, KeyError, TypeError):
        # Missing telemetry is unavailable, never a fabricated idle measurement.
        return {'available': 0}


def main():
    from home_budget_pipeline import telemetry
    from opentelemetry import metrics
    from opentelemetry.metrics import Observation
    telemetry.configure_logging()
    if not telemetry.configure_telemetry():
        raise RuntimeError('Cannot configure existing OTLP telemetry')
    metadata = os.getenv('PADDLE_CONTAINER_METADATA', '/observer-status/container.json')
    root = os.getenv('PADDLE_CGROUP_ROOT', '/host-paddle-cgroups')
    state = {'at': 0., 'value': {}}
    def sample():
        now = time.monotonic()
        if now-state['at'] > 1:
            state.update(at=now, value=read_snapshot(metadata, root))
        return state['value']
    attrs = {'container': 'home-budget-paddle-gpu', 'host': 'arsene'}
    def callback(key):
        def observe(options):
            value = sample().get(key)
            return [] if value is None else [Observation(value, attrs)]
        return observe
    meter = metrics.get_meter('home-budget-paddle-container')
    meter.create_observable_counter('brownrook.paddle.container.cpu', callbacks=[callback('cpu_seconds')], unit='s', description='CPU seconds; rate times 100 is percent of one logical core.')
    for name, key, unit in [('available','available','1'),('memory.current','memory_current_bytes','By'),('memory.working_set','memory_working_set_bytes','By'),('pids','pids','')]:
        meter.create_observable_gauge('brownrook.paddle.container.'+name, callbacks=[callback(key)], unit=unit)
    stop = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    while not stop.wait(1):
        pass
    telemetry.shutdown_telemetry()


if __name__ == '__main__':
    main()
