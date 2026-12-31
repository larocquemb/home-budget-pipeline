from types import SimpleNamespace

import pytest
from home_budget_pipeline.receipts import ocr_smoke, ingest


@pytest.mark.parametrize('status,text,expected',[
    ('success','BROWNROOK OCR CHECK\nTOTAL 12.34',0),
    ('failed','',1),
    ('success','',1),
    ('success','TOTAL 12.34',1),
])
def test_runtime_check_requires_actual_recognized_content(monkeypatch,status,text,expected):
    def run(image,*,dpi):
        assert image.size==(900,350) and dpi==200
        return SimpleNamespace(status=status,text=text,lines=(),error_type=None)
    monkeypatch.setattr(ocr_smoke,'_run_paddle_candidate',run)
    assert ocr_smoke.main()==expected


def test_paddle_run_records_actual_acceleration_setting():
    candidate=ingest.OCRCandidate('CHECK', (ingest.OCRLine('CHECK',99),),200,'paddle','paddle')
    metric=ingest._ocr_pass_metric(candidate,page=1,variant='raw',seconds=1)
    assert metric['engine_options']['enable_mkldnn'] == ingest.paddle_mkldnn_enabled()


@pytest.mark.parametrize('system,machine,enabled',[
    ('Linux','x86_64',False),('Darwin','arm64',False),('Linux','aarch64',False),
])
def test_acceleration_policy_matches_supported_runtime(monkeypatch,system,machine,enabled):
    monkeypatch.setattr(ingest.platform,'system',lambda:system)
    monkeypatch.setattr(ingest.platform,'machine',lambda:machine)
    assert ingest.paddle_mkldnn_enabled() is enabled


def test_dependency_pins_match_across_development_and_production():
    import tomllib
    from pathlib import Path
    from packaging.requirements import Requirement
    requirements=tomllib.loads(Path('pyproject.toml').read_text())['project']['optional-dependencies']['paddle']
    for system,machine in [('Linux','x86_64'),('Darwin','arm64'),('Linux','aarch64')]:
        active={r.name:r for value in requirements if (r:=Requirement(value)).marker is None
                or r.marker.evaluate({'platform_system':system,'platform_machine':machine})}
        assert str(active['paddlepaddle'].specifier)=='==3.4.0'
        assert str(active['paddleocr'].specifier)=='==3.8.0'
        assert str(active['paddlex'].specifier)=='==3.8.0'
