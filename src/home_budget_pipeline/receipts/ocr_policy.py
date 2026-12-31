"""General, evidence-based OCR search gates; never receipt-specific answers."""
import math
import os
import re
from contextlib import contextmanager
import time


@contextmanager
def measure(phases, name):
    started = time.perf_counter()
    try:
        yield
    finally:
        phases[name] = phases.get(name, 0.0) + time.perf_counter() - started


def search_policy():
    configured = os.getenv('HOME_BUDGET_OCR_POLICY', '').strip()
    if not configured:
        configured = 'paddle-first' if os.getenv('HOME_BUDGET_PADDLE_URL', '').strip() else 'exhaustive'
    if configured not in {'paddle-first', 'exhaustive'}:
        raise ValueError('HOME_BUDGET_OCR_POLICY must be paddle-first or exhaustive')
    return configured


def fallback_reasons(candidates):
    from . import ingest as scan
    readable = [c for c in candidates if c.status == 'success' and c.text.strip()]
    if not readable:
        return ['no_readable_ocr']
    text = scan.select_ocr_page(readable)
    base = scan._select_ocr_candidate(readable)
    reasons = []
    if not scan.extract_merchant(text):
        reasons.append('missing_merchant')
    if not scan.extract_date(text):
        reasons.append('missing_date')
    subtotal, tax, total = scan.extract_totals(text, infer_tax=False)
    if None in (subtotal, tax, total):
        reasons.append('incomplete_financial_header')
    elif abs(round(subtotal + tax - total, 2)) > .01:
        reasons.append('inconsistent_financial_header')
    issues = []
    items = scan.extract_items(text, issues=issues)
    if not items or subtotal is None or abs(round(sum(i.line_total for i in items) - subtotal, 2)) > .01:
        reasons.append('unreconciled_items')
    if issues:
        reasons.append('unresolved_item_adjustments')
    if not base.lines or any(not math.isfinite(line.confidence) for line in base.lines):
        reasons.append('missing_confidence')
    else:
        if sum(line.confidence for line in base.lines) / len(base.lines) < 97:
            reasons.append('low_average_confidence')
        # Exact independent agreement can corroborate uncertain codes/dates/
        # amounts. Fuzzy matching must not certify a one-digit disagreement.
        def key(value):
            return re.sub(r'\s+', '', value).casefold()
        alternatives = {key(line.text) for c in readable if c is not base for line in c.lines}
        if any(line.confidence < (95 if re.search(r'\d', line.text) else 90)
               and key(line.text) not in alternatives for line in base.lines):
            reasons.append('uncorroborated_low_confidence_line')
    # Conflicting independently observed totals must not be short-circuited.
    totals = {round(value, 2) for c in readable
              if (value := scan.extract_totals(c.text, infer_tax=False)[2]) is not None}
    if len(totals) > 1:
        reasons.append('conflicting_totals')
    # Independent readings of the same uniquely identifiable line must not
    # certify different dates, product codes or amounts solely on confidence.
    numeric_readings = {}
    for observation in readable:
        grouped = {}
        for line in observation.lines:
            if re.search(r'\d', line.text):
                signature = re.sub(r'\d+', '#', re.sub(r'\s+', '', line.text).casefold())
                grouped.setdefault(signature, []).append(tuple(re.findall(r'\d+', line.text)))
        for signature, values in grouped.items():
            if len(values) == 1:
                numeric_readings.setdefault(signature, set()).add(values[0])
    if any(len(readings) > 1 for readings in numeric_readings.values()):
        reasons.append('conflicting_numeric_readings')
    return reasons
