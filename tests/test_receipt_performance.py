import pytest
from home_budget_pipeline.receipts.performance import cache_phases, receipt_phases, finish


def test_cache_phase_accounting_counts_selected_observation_once():
    observations = [{'selected_base': selected, 'quality': {'phase_timings':
                     {'paddle_request_seconds': 2., 'ocr_checks_seconds': 8.}}}
                    for selected in (True, False, False)]
    phases = cache_phases(observations, layout_seconds=5., layout_tesseract_seconds=3., elapsed=20.)
    assert phases['paddle_request_seconds'] == 2.
    assert phases['tesseract_layout_seconds'] == 3.
    assert phases['layout_other_seconds'] == 2.
    assert sum(phases.values()) == pytest.approx(20.)


def test_fresh_receipt_phases_sum_to_worker_duration():
    metadata = {'phase_timings': {'paddle_request_seconds': 2., 'tesseract_recognition_seconds': 6.}}
    phases = receipt_phases(metadata, False, cache_access_seconds=10., field_seconds=7.)
    complete = finish(phases, 20.)
    assert complete['cache_access_seconds'] == 2.
    assert complete['field_extraction_seconds'] == 7.
    assert complete['worker_other_seconds'] == 3.
    assert sum(complete.values()) == pytest.approx(20.)


def test_cache_hit_never_replays_historical_ocr_cost_as_current_work():
    metadata = {'phase_timings': {'paddle_request_seconds': 200., 'tesseract_recognition_seconds': 600.}}
    phases = finish(receipt_phases(metadata, True, .2, 1.), 1.5)
    assert phases['paddle_request_seconds'] == phases['tesseract_recognition_seconds'] == 0.
    assert phases['cache_access_seconds'] == .2
    assert sum(phases.values()) == pytest.approx(1.5)
