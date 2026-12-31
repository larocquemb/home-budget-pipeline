"""Adaptive OCR orchestration checks use synthetic readings, never live receipts."""
from dataclasses import replace
from pathlib import Path

from PIL import Image
import pytest

from home_budget_pipeline.receipts import ingest as scan, parallel_ingest as parallel
from home_budget_pipeline.receipts.ocr_policy import fallback_reasons, search_policy

TEXT = 'Example Market\n2026-11-20 12:30\nWidget 6.00\nGadget 4.00\nSUBTOTAL 10.00\nGST 0.50\nTOTAL 10.50'


def candidate(text=TEXT, *, engine='paddle', confidence=99, dpi=200, psm='paddle'):
    lines = tuple(scan.OCRLine(line, confidence, 10, 20 + i * 30, 200, 20)
                  for i, line in enumerate(text.splitlines()))
    return scan.OCRCandidate(text, lines, dpi, psm, engine)


@pytest.fixture
def setup(monkeypatch):
    from home_budget_pipeline.receipts import deskew
    monkeypatch.setenv('HOME_BUDGET_OCR_POLICY', 'paddle-first')
    monkeypatch.setattr(scan, '_paddle_ocr_enabled', lambda: True)
    monkeypatch.setattr(deskew, 'apply', lambda image, decision=None:
                        (image, {'angle_degrees': 0, 'status': 'unchanged'}))
    calls = []
    renders = []
    monkeypatch.setattr(scan, '_run_paddle_candidate', lambda image, *, dpi:
                        calls.append(('paddle', dpi)) or candidate())
    def tess(path, *, dpi, psm):
        calls.append(('tesseract', dpi, psm))
        return candidate(engine='tesseract', dpi=dpi, psm=psm)
    monkeypatch.setattr(scan, '_run_tesseract_candidate', tess)
    def render(index, dpi):
        renders.append((index, dpi))
        return Image.new('RGB', (300, 600), 'white')
    return calls, renders, render


def test_complete_high_confidence_reading_skips_cpu_search_and_extra_renders(setup):
    calls, renders, render = setup
    metrics = []
    assert scan._ocr_rendered_pages(render, 1, metrics) == [TEXT]
    assert calls == [('paddle', 200)] and renders == [(0, 200)]
    assert metrics[0]['quality']['fallback_reasons'] == []
    assert metrics[0]['quality']['search_policy'] == 'paddle-first'
    assert metrics[0]['selected_base'] is True


def test_targeted_fallback_stops_after_validating_missing_fields(setup, monkeypatch):
    calls, renders, render = setup
    monkeypatch.setattr(scan, '_run_paddle_candidate', lambda image, *, dpi:
                        calls.append(('paddle', dpi)) or candidate(TEXT.replace('GST 0.50', 'GST unreadable')))
    metrics = []
    assert 'TOTAL 10.50' in scan._ocr_rendered_pages(render, 1, metrics)[0]
    assert calls == [('paddle', 200), ('paddle', 300), ('tesseract', 200, '6')]
    assert 'incomplete_financial_header' in metrics[0]['quality']['initial_fallback_reasons']
    assert all(not m['quality']['fallback_reasons'] for m in metrics)


def test_higher_resolution_gpu_recovery_can_skip_tesseract(setup, monkeypatch):
    calls, renders, render = setup
    def paddle(image, *, dpi):
        calls.append(('paddle', dpi))
        return candidate(TEXT.replace('GST 0.50', 'GST unreadable') if dpi == 200 else TEXT, dpi=dpi)
    monkeypatch.setattr(scan, '_run_paddle_candidate', paddle)
    metrics = []
    pages = scan._ocr_rendered_pages(render, 1, metrics)
    assert calls == [('paddle', 200), ('paddle', 300)]
    assert renders == [(0, 200), (0, 300)]
    assert next(m for m in metrics if m['selected_base'])['dpi'] == 300
    reused, metadata = scan.observed_paddle_layouts(pages, metrics)
    assert len(reused) == 1 and metadata[0]['dpi'] == 300


def test_unresolved_totals_bound_cpu_fallback_and_retain_review_reasons(setup, monkeypatch):
    calls, renders, render = setup
    monkeypatch.setattr(scan, '_run_paddle_candidate', lambda image, *, dpi:
                        calls.append(('paddle', dpi)) or candidate(TEXT.replace('TOTAL 10.50', 'TOTAL 10.60')))
    metrics = []
    scan._ocr_rendered_pages(render, 1, metrics)
    tess = [m for m in metrics if m['engine'] == 'tesseract']
    assert len(tess) == 3
    assert len({(m['dpi'], m['psm'], m['variant']) for m in tess}) == len(tess)
    assert 'conflicting_totals' in metrics[0]['quality']['fallback_reasons']
    assert metrics[0]['quality']['search_exhausted'] is True


def test_explicit_exhaustive_policy_preserves_original_search(setup, monkeypatch):
    calls, _, render = setup
    monkeypatch.setenv('HOME_BUDGET_OCR_POLICY', 'exhaustive')
    metrics = []
    scan._ocr_rendered_pages(render, 1, metrics)
    tess = [m for m in metrics if m['engine'] == 'tesseract']
    assert len(tess) == len(scan.OCR_RENDER_DPIS) * 2 * len(scan.OCR_PAGE_SEGMENTATION_MODES) + 1


def test_gpu_outage_runs_tesseract_recovery(setup, monkeypatch):
    calls, renders, render = setup
    monkeypatch.setattr(scan, '_run_paddle_candidate', lambda image, *, dpi:
                        scan.OCRCandidate('', (), dpi, 'paddle', 'paddle', 'failed', 'TimeoutError'))
    metrics = []
    assert scan._ocr_rendered_pages(render, 1, metrics) == [TEXT]
    assert calls == [('tesseract', 200, '6')]
    assert metrics[0]['status'] == 'failed'


@pytest.mark.parametrize('text,reason', [
    (TEXT.replace('2026-11-20 12:30', 'DATE unreadable'), 'missing_date'),
    (TEXT.replace('Gadget 4.00', 'Gadget 3.00'), 'unreconciled_items'),
    (TEXT.replace('TOTAL 10.50', 'TOTAL 10.80'), 'inconsistent_financial_header'),
])
def test_financial_and_date_guards_prevent_early_exit(text, reason):
    assert reason in fallback_reasons([candidate(text)])


def test_high_average_does_not_hide_uncertain_product_code():
    original = candidate(TEXT.replace('Widget', '123456789 Widget'))
    lines = list(original.lines)
    lines[2] = replace(lines[2], confidence=60)
    original = replace(original, lines=tuple(lines))
    other = candidate(TEXT.replace('Widget', '123456788 Widget'), engine='tesseract')
    assert 'uncorroborated_low_confidence_line' in fallback_reasons([original])
    assert 'conflicting_numeric_readings' in fallback_reasons([original, other])


def test_accepted_paddle_geometry_is_reused_without_rendering(setup, monkeypatch):
    calls, renders, render = setup
    metrics = []
    pages = scan._ocr_rendered_pages(render, 1, metrics)
    result = scan.extract_page_layout(Path('unused.pdf'), pages, observations=metrics)
    assert [line.text for line in result[0]] == TEXT.splitlines()
    assert result.preprocessing[0]['geometry_source'] == 'paddle'
    assert calls == [('paddle', 200)]


def test_missing_selected_text_geometry_does_not_claim_layout_reuse(setup):
    _, _, render = setup
    metrics = []
    pages = scan._ocr_rendered_pages(render, 1, metrics)
    reused, _ = scan.observed_paddle_layouts([pages[0] + '\nAdditional content'], metrics)
    assert reused == {}


def test_cache_records_actual_reused_geometry_engine_and_policy(setup, monkeypatch, tmp_path):
    calls, _, render = setup
    def extract(path, metrics, *, run_uuid):
        return scan._ocr_rendered_pages(render, 1, metrics, run_uuid=run_uuid)
    monkeypatch.setattr(scan, 'extract_page_text', extract)
    path = tmp_path / 'source.pdf'
    path.write_bytes(b'no rendering needed for retained GPU geometry')
    cache = tmp_path / 'cache'
    pages, hit = parallel._read_or_create_pages(path, 'generic-hash', cache, True, 'source.pdf')
    import json
    metadata = json.loads((cache / 'source.pdf.json').read_text())['metadata']
    geometry = next(p for p in metadata['ocr_passes'] if p['variant'] == 'geometry')
    assert metadata['search_policy'] == 'paddle-first'
    assert geometry['engine'] == 'paddle' and geometry['dpi'] == 200
    assert geometry['engine_options']['geometry_reused_pages'] == [1]
    assert geometry['engine_options']['tesseract_pages'] == []
    assert not hit and pages == [TEXT] and calls == [('paddle', 200)]


def test_exhausted_numeric_conflict_requires_review_without_field_overrides():
    receipt = scan.ScannedReceipt('generic.pdf', 'generic.pdf', 'hash', 'Example Market',
                                  '2026-11-20', None, 10, .5, 10.5,
                                  items=scan.extract_items(TEXT), text=TEXT,
                                  extraction_confidence=.99)
    receipt.ocr_run = {'ocr_passes': [{'quality': {'search_policy': 'paddle-first',
                        'fallback_reasons': ['conflicting_numeric_readings']}}]}
    assert 'ocr_search_conflicting_numeric_readings' in scan.review_reasons_for(receipt)
    assert scan.status_for(receipt) == 'review'
    assert receipt.total == 10.5 and receipt.merchant == 'Example Market'


def test_policy_defaults_only_to_remote_gpu_and_can_preserve_baseline(monkeypatch):
    monkeypatch.delenv('HOME_BUDGET_OCR_POLICY', raising=False)
    monkeypatch.delenv('HOME_BUDGET_PADDLE_URL', raising=False)
    assert search_policy() == 'exhaustive'
    monkeypatch.setenv('HOME_BUDGET_PADDLE_URL', 'http://private.test')
    assert search_policy() == 'paddle-first'
    monkeypatch.setenv('HOME_BUDGET_OCR_POLICY', 'exhaustive')
    assert search_policy() == 'exhaustive'
