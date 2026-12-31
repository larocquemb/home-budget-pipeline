"""Cgroup accounting distinguishes host RAM/CPU from CUDA utilization."""
import importlib.util
import json
from pathlib import Path

PATH = Path(__file__).resolve().parents[1] / 'deploy/opentelemetry/paddle-container-metrics.py'
spec = importlib.util.spec_from_file_location('paddle_container_metrics', PATH)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def fixture(root, current=4096, inactive=1024):
    ident='a'*64
    group=root/('libpod-'+ident+'.scope')/'container'
    group.mkdir(parents=True)
    for name,value in {'cpu.stat':'usage_usec 2500000\nuser_usec 2000000\nsystem_usec 500000\n',
                       'memory.current':str(current),'memory.stat':f'inactive_file {inactive}\nanon 1234\n',
                       'pids.current':'68'}.items():
        (group/name).write_text(value)
    metadata=root/'status.json'
    metadata.write_text(json.dumps({'name':'home-budget-paddle-gpu','container_id':ident}))
    return metadata, group


def test_cpu_seconds_and_working_set_are_cgroup_values(tmp_path):
    metadata, _=fixture(tmp_path)
    assert module.read_snapshot(metadata,tmp_path)=={
        'available':1,'cpu_seconds':2.5,'memory_current_bytes':4096,
        'memory_working_set_bytes':3072,'pids':68}


def test_missing_or_unexpected_container_is_unavailable(tmp_path):
    metadata, group=fixture(tmp_path)
    (group/'cpu.stat').unlink()
    assert module.read_snapshot(metadata,tmp_path)=={'available':0}
    metadata.write_text(json.dumps({'name':'home-budget-paddle-gpu','container_id':'../other'}))
    assert module.read_snapshot(metadata,tmp_path)=={'available':0}


def test_working_set_never_becomes_negative(tmp_path):
    metadata, _=fixture(tmp_path,current=1024,inactive=2048)
    assert module.read_snapshot(metadata,tmp_path)['memory_working_set_bytes']==0


def test_symlink_cannot_select_another_host_cgroup(tmp_path):
    metadata, group=fixture(tmp_path)
    other=tmp_path.parent/(tmp_path.name+'-other');other.mkdir()
    for p in group.iterdir():p.unlink()
    group.rmdir();group.symlink_to(other,target_is_directory=True)
    assert module.read_snapshot(metadata,tmp_path)=={'available':0}
