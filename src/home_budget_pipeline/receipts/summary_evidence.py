"""Resolve summary fields across retained OCR readings without majority guesses."""
import json

from .. import telemetry
from .datetime import transaction_datetime_evidence
from .payment import card_last4_evidence

POLICY = 'cross-pass-summary-evidence-v7'


def _corroborated_weekday_date(eligible):
    """A shared printed weekday is a calendar constraint, not an OCR vote."""
    from datetime import datetime
    pages = {(c['source'].get('run_uuid'),c['source'].get('page_number')) for c in eligible}
    if len(pages) != 1 or any(None in page for page in pages):
        return None
    observed = {c['printed_weekday'] for c in eligible if c.get('printed_weekday') is not None}
    if len(observed) != 1:
        return None
    weekday = next(iter(observed))
    groups = {}
    for candidate in eligible:
        source = candidate['source']
        if (candidate.get('printed_weekday') != weekday
                or any(source.get(k) is None for k in ('run_uuid','page_number','engine'))):
            continue
        groups.setdefault((source['run_uuid'],source['page_number']),set()).add(source['engine'])
    if not any(len(engines) >= 2 for engines in groups.values()):
        return None
    dates = {c['value'][:10] for c in eligible
             if datetime.fromisoformat(c['value']).weekday() == weekday}
    return next(iter(dates)) if len(dates) == 1 else None


def _corroborated_payment_date(eligible, candidates):
    """Two separate printed timestamps, independently read by two engines.

    Only year-first short payment dates can use an unambiguous four-digit
    merchant timestamp on another row in the same original page/pass. Require
    matching calendar dates and clocks within one minute; return the date, not
    an invented common timestamp. Repeated passes from one engine are not votes.
    """
    from datetime import datetime
    if not eligible or min(c['purpose_rank'] for c in eligible) != 2:
        return None
    keys = ('run_uuid','pass_id','page_number','engine')
    supported = {}
    for payment in eligible:
        source = payment['source']
        if (payment.get('year_digits') != 2 or payment.get('format_rank') != 3
                or 'T' not in payment['value'] or any(source.get(k) is None for k in keys)):
            continue
        for merchant in candidates:
            if (merchant.get('year_digits') != 4 or merchant.get('format_rank') not in (0,1,4)
                    or merchant['purpose_rank'] != 3 or 'T' not in merchant['value']
                    or any(merchant['source'].get(k) != source[k] for k in keys)
                    or abs(merchant['line_number']-payment['line_number']) < 2
                    or merchant['value'][:10] != payment['value'][:10]):
                continue
            if abs((datetime.fromisoformat(merchant['value'])-datetime.fromisoformat(payment['value'])).total_seconds()) > 60:
                continue
            identity = (source['run_uuid'],source['page_number'],payment['value'][:10])
            supported.setdefault(identity,set()).add(source['engine'])
    dates = {identity[2] for identity, engines in supported.items() if len(engines) >= 2}
    return next(iter(dates)) if len(dates) == 1 else None


def _independently_corroborated_date(eligible, candidates):
    """Require two printed date rows and agreement from a different OCR engine.

    Repeated passes are not votes. Only a full timed reading supported by a
    separate short date in its own page/pass and a full date from another engine
    on that same page/run can resolve otherwise conflicting timestamps.
    """
    supported = set()
    for candidate in eligible:
        if candidate.get('year_digits') != 4 or 'T' not in candidate['value']:
            continue
        source = candidate['source']
        keys = ('run_uuid', 'pass_id', 'page_number', 'engine')
        if any(source.get(k) is None for k in keys):
            continue
        date = candidate['value'][:10]
        printed = any(other.get('year_digits') == 2
            and other['value'][:10] == date
            and all(other['source'].get(k) == source[k] for k in keys)
            and abs(other['line_number'] - candidate['line_number']) >= 2
            for other in candidates)
        independent = any(other.get('year_digits') == 4
            and other['value'][:10] == date
            and other['source'].get('engine') not in (None, source['engine'])
            and other['source'].get('run_uuid') == source['run_uuid']
            and other['source'].get('page_number') == source['page_number']
            for other in eligible)
        if printed and independent:
            supported.add(date)
    return next(iter(supported)) if len(supported) == 1 else None


def _corroborated_printed_date(eligible, candidates):
    """A timed full date and separate printed short date can disambiguate one glyph."""
    clocks = {c['value'][11:] for c in eligible if 'T' in c['value']}
    if len(clocks) != 1:
        return None
    supported = set()
    for candidate in eligible:
        if candidate.get('year_digits') != 4 or 'T' not in candidate['value']:
            continue
        source = candidate['source']
        if source.get('pass_id') is None:
            continue
        identity = tuple(source.get(k) for k in ('run_uuid','pass_id','page_number'))
        if any(other.get('year_digits') == 2 and other['value'][:10] == candidate['value'][:10]
               and tuple(other['source'].get(k) for k in ('run_uuid','pass_id','page_number')) == identity
               and abs(candidate['line_number']-other['line_number']) >= 2 for other in candidates):
            supported.add(candidate['value'][:10])
    if len(supported) != 1:
        return None
    target = supported.pop()
    if any(sum(a != b for a,b in zip(c['value'][:10],target)) > 1 for c in eligible):
        return None
    return target


def _corroborated_year(eligible, candidates):
    """Resolve a one-glyph year disagreement only with a separately printed date.

    A full-year reading must agree with a short-year reading on another row in
    the same pass. All short dates and observed clock times must agree; neither
    pass counts nor a preferred engine can invent a winning value.
    """
    short = [c for c in candidates if c.get('year_digits') == 2]
    dates = {c['value'][:10] for c in short}
    if len(dates) != 1:
        return None
    target = next(iter(dates))
    clocks = {c['value'][11:] for c in eligible if 'T' in c['value']}
    if len(clocks) > 1:
        return None
    for candidate in eligible:
        date = candidate['value'][:10]
        if candidate.get('year_digits') == 2 and date == target:
            continue
        if (candidate.get('year_digits') != 4 or date[4:] != target[4:]
                or sum(a != b for a, b in zip(date[:4], target[:4])) > 1):
            return None
    for candidate in eligible:
        if (candidate.get('year_digits') != 4 or candidate['value'][:10] != target
                or candidate['source'].get('pass_id') is None):
            continue
        identity = tuple(candidate['source'].get(k) for k in ('run_uuid', 'pass_id', 'page_number'))
        if any(tuple(other['source'].get(k) for k in ('run_uuid', 'pass_id', 'page_number')) == identity
               and abs(candidate['line_number'] - other['line_number']) >= 2 for other in short):
            return target
    return None


def resolve(text, observations):
    """Keep field candidates and pass/line references; equal-purpose conflicts review."""
    sources = []
    from .ingest import _looks_like_tesseract_tsv
    for observation in observations:
        if observation.get('status') not in (None, 'success'):
            continue
        provenance = observation.get('provenance') or {}
        if isinstance(provenance, str):
            provenance = json.loads(provenance)
        reading = observation.get('text') or observation.get('extracted_text') or '\n'.join(
            line['text'] for line in provenance.get('lines', []) if isinstance(line.get('text'), str))
        if reading and not _looks_like_tesseract_tsv(reading):
            sources.append((reading, {k: observation.get(k) for k in
                            ('run_uuid', 'pass_id', 'page_number', 'engine', 'variant')}))
    # The consensus can contain spliced errors. Prefer original observations
    # whenever available; legacy/text-only inputs retain their ordinary parser.
    if not sources:
        return {}
    result = {}
    from .store_contact import phone_evidence, registration_evidence
    phone=phone_evidence(text, observations)
    if phone['candidates']:
        result['store_phone']=phone
    registration=registration_evidence(text, observations)
    if registration['candidates']:
        result['tax_registration_number']=registration
    from .header_evidence import resolve as resolve_header
    result.update(resolve_header(observations))
    for field, extractor in [('transaction_datetime', transaction_datetime_evidence),
                             ('card_last4', card_last4_evidence)]:
        candidates = [{**candidate, 'source': source} for reading, source in sources
                      for candidate in extractor(reading)]
        if not candidates:
            continue
        eligible = candidates
        reason = 'unambiguous_original_readings'
        if field == 'transaction_datetime':
            rank = min(c['purpose_rank'] for c in candidates)
            eligible = [c for c in candidates if c['purpose_rank'] == rank]
            # Same-day time disagreements preserve the date, but remain review.
            dates = {c['value'][:10] for c in eligible}
            if len(dates) > 1:
                independent = _independently_corroborated_date(eligible, candidates)
                year = _corroborated_year(eligible, candidates)
                payment = _corroborated_payment_date(eligible, candidates)
                weekday = _corroborated_weekday_date(eligible)
                corroborated = weekday or independent or year or payment or _corroborated_printed_date(eligible, candidates)
                if corroborated:
                    eligible = [c for c in eligible if c['value'][:10] == corroborated]
                    dates = {corroborated}
                    reason = ('date_supported_by_printed_weekday_and_independent_engines'
                              if weekday else 'timed_date_supported_by_printed_date_and_independent_engine'
                              if independent else 'full_year_supported_by_separately_printed_short_date'
                              if year else 'payment_date_supported_by_separate_timestamp_and_independent_engines'
                              if payment
                              else 'timed_date_supported_by_separately_printed_short_date')
            timed = {c['value'] for c in eligible if 'T' in c['value']}
            value = next(iter(timed)) if len(dates) == 1 and len(timed) == 1 else (
                next(iter(dates)) if len(dates) == 1 else None)
            conflict = len(dates) > 1 or len(timed) > 1
        else:
            values = {c['value'] for c in eligible}
            value = next(iter(values)) if len(values) == 1 else None
            conflict = len(values) > 1
        result[field] = {'policy': POLICY, 'value': value,
                         'status': 'conflict' if conflict else 'selected',
                         'reason': 'conflicting_original_readings' if conflict else reason,
                         'candidates': candidates}
        if field == 'transaction_datetime' and reason != 'unambiguous_original_readings':
            result[field]['date_resolution_reason'] = reason
    return result


def apply(receipt, observations):
    from .datetime import date_part
    # Trace outcomes without placing card digits or receipt dates in logs.
    with telemetry.span('receipt.summary.field_selection', {'extraction.field_policy': POLICY}) as span:
        decisions = resolve(receipt.text, observations)
        for name, decision in decisions.items():
            span.set_attribute('extraction.' + name + '.status', decision['status'])
            span.set_attribute('extraction.' + name + '.candidate_count', len(decision['candidates']))
    receipt.field_decisions = decisions
    if 'transaction_datetime' in decisions:
        value = decisions['transaction_datetime']['value']
        receipt.transaction_datetime = value
        receipt.transaction_date = date_part(value)
    if 'card_last4' in decisions:
        receipt.card_last4 = decisions['card_last4']['value']
    for field in ('merchant','store','store_phone','tax_registration_number'):
        if field in decisions:
            setattr(receipt,field,decisions[field]['value'])
    from .financial_header import apply as apply_financial_header
    apply_financial_header(receipt, observations)
