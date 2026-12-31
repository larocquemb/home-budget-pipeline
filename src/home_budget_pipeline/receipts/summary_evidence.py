"""Resolve summary fields across retained OCR readings without majority guesses."""
import json
import math
from datetime import date

from .. import telemetry
from .datetime import transaction_datetime_evidence
from .payment import card_last4_evidence

POLICY = 'cross-pass-summary-evidence-v13'


def _line_confidence(reading, candidate, provenance):
    """Use the candidate's actual row, never the confidence of a nearby label."""
    rows = reading.splitlines()
    index = candidate['line_number'] - 1
    if not 0 <= index < len(rows):
        return None
    normalize = lambda value: ' '.join(value.split()).casefold()
    indexes={index,*[n-1 for n in candidate.get('time_line_numbers',[])]}
    if any(not 0<=n<len(rows) for n in indexes):
        return None
    targets={normalize(rows[n]) for n in indexes}
    values = [line.get('confidence') for line in provenance.get('lines', [])
              if isinstance(line.get('text'), str) and normalize(line['text']) in targets]
    observed={normalize(line['text']) for line in provenance.get('lines',[])
              if isinstance(line.get('text'),str)}
    if not targets.issubset(observed) or not values or any(isinstance(v, bool) or not isinstance(v, (int, float))
                         or not math.isfinite(v) or not 0 <= v <= 100 for v in values):
        return None
    return min(values)


def _clear_receipt_clock(eligible):
    """A clear original checkout clock corroborated by another engine.

    Only receipt-role timestamps qualify. Opposing confident readings remain
    unresolved; repeated passes cannot supply the second independent engine.
    """
    groups={}
    for c in eligible:
        s=c['source']
        if (c['purpose_rank']!=0 or 'T' not in c['value']
                or any(s.get(k) is None for k in ('run_uuid','page_number','engine'))):
            continue
        groups.setdefault((s['run_uuid'],s['page_number'],c['value']),{}).setdefault(s['engine'],[]).append(c)
    winners=set()
    for (run,page,value),engines in groups.items():
        quality=[max((c.get('recognition_confidence') or 0) for c in readings) for readings in engines.values()]
        if len(quality)<2 or sorted(quality)[-2]<90 or max(quality)<98:
            continue
        opponents=[c for c in eligible if 'T' in c['value'] and c['value']!=value]
        if any(c.get('recognition_confidence') is None or c['recognition_confidence']>=90
               or c['source'].get('run_uuid')!=run or c['source'].get('page_number')!=page for c in opponents):
            continue
        winners.add(value)
    return next(iter(winners)) if len(winners)==1 else None


def _meridiem_clock(eligible):
    """Explicit AM/PM read by two engines can disambiguate a missing suffix."""
    from datetime import datetime
    groups={}
    for c in eligible:
        s=c['source']
        if not c.get('meridiem') or 'T' not in c['value'] or any(s.get(k) is None for k in ('run_uuid','page_number','engine')):
            continue
        groups.setdefault((s['run_uuid'],s['page_number'],c['value']),set()).add(s['engine'])
    supported=set()
    for (run,page,value),engines in groups.items():
        if len(engines)<2:
            continue
        target=datetime.fromisoformat(value)
        others=[c for c in eligible if 'T' in c['value'] and c['value']!=value]
        if all(not c.get('meridiem') and c['source'].get('run_uuid')==run
               and c['source'].get('page_number')==page
               and abs((datetime.fromisoformat(c['value'])-target).total_seconds())==43200
               for c in others):
            supported.add(value)
    return next(iter(supported)) if len(supported)==1 else None


def _scan_supported_date(eligible, scan_date):
    """Propose an observed date using recognition quality and scan chronology.

    The scanner timestamp is supporting context, not the purchase date. Only a
    unique, strongly read full-year original within 31 days before scanning can
    win over known weak alternatives. Preserve review and every candidate.
    Historical receipts and missing/strong conflicting evidence remain unresolved.
    """
    if scan_date is None or any(c.get('recognition_confidence') is None for c in eligible):
        return None
    strong = [c for c in eligible if c['recognition_confidence'] >= 95
              and c.get('year_digits') == 4 and c['purpose_rank'] <= 2
              and c['source'].get('variant') == 'raw'
              and 0 <= (scan_date - date.fromisoformat(c['value'][:10])).days <= 31]
    dates = {c['value'][:10] for c in strong}
    if len(dates) != 1:
        return None
    target = next(iter(dates))
    if any(c['value'][:10] != target and c['recognition_confidence'] >= 90 for c in eligible):
        return None
    return target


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


def _corroborated_payment_date(eligible, candidates, *, exact_time=False):
    """Two separate printed timestamps, independently read by two engines.

    Only year-first short payment dates can use an unambiguous four-digit
    merchant timestamp on another row in the same original page/pass. Require
    matching calendar dates and clocks within one minute. Exact-time selection
    additionally requires the identical payment timestamp in both engines;
    never average clocks. Repeated passes from one engine are not votes.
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
            identity = (source['run_uuid'],source['page_number'],
                        payment['value'] if exact_time else payment['value'][:10])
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
        if (candidate.get('year_digits') not in (2,4) or 'T' not in candidate['value']
                or candidate.get('year_digits')==2 and candidate.get('format_rank')!=2):
            continue
        source = candidate['source']
        keys = ('run_uuid', 'pass_id', 'page_number', 'engine')
        if any(source.get(k) is None for k in keys):
            continue
        date = candidate['value'][:10]
        counterpart = 4 if candidate.get('year_digits')==2 else 2
        printed = any(other.get('year_digits') == counterpart
            and other['value'][:10] == date
            and all(other['source'].get(k) == source[k] for k in keys)
            and abs(other['line_number'] - candidate['line_number']) >= 2
            for other in candidates)
        independent = any(other.get('year_digits') == 4
            and other['value'][:10] == date
            and other['source'].get('engine') not in (None, source['engine'])
            and other['source'].get('run_uuid') == source['run_uuid']
            and other['source'].get('page_number') == source['page_number']
            for other in (candidates if counterpart==4 else eligible))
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


def resolve(text, observations, *, scan_date=None):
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
                            ('run_uuid', 'pass_id', 'page_number', 'engine', 'variant')}, provenance))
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
        candidates = [{**candidate, 'source': source,
                       **({'recognition_confidence': _line_confidence(reading, candidate, provenance)}
                          if field == 'transaction_datetime' else {})}
                      for reading, source, provenance in sources for candidate in extractor(reading)]
        if not candidates:
            continue
        eligible = candidates
        reason = 'unambiguous_original_readings'
        provisional = False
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
            if len(dates) > 1:
                proposed = _scan_supported_date(eligible, scan_date)
                if proposed:
                    eligible = [c for c in eligible if c['value'][:10] == proposed
                                and c['recognition_confidence'] >= 95
                                and c['source'].get('variant') == 'raw']
                    dates = {proposed}
                    provisional = True
                    reason = 'strong_original_reading_supported_by_scan_chronology'
            timed = {c['value'] for c in eligible if 'T' in c['value']}
            if len(dates) == 1 and len(timed) > 1:
                meridiem_clock = _meridiem_clock(eligible)
                clock = meridiem_clock or _clear_receipt_clock(eligible) or _corroborated_payment_date(eligible, candidates, exact_time=True)
                if clock:
                    eligible = [c for c in eligible if c['value'] == clock]
                    timed = {clock}
                    reason = ('explicit_meridiem_supported_by_independent_engines' if meridiem_clock
                              else 'clear_receipt_timestamp_supported_by_independent_engines'
                              if eligible[0]['purpose_rank']==0
                              else 'payment_timestamp_supported_by_separate_timestamp_and_independent_engines')
            value = next(iter(timed)) if len(dates) == 1 and len(timed) == 1 else (
                next(iter(dates)) if len(dates) == 1 else None)
            conflict = provisional or len(dates) > 1 or len(timed) > 1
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
        from pathlib import Path
        from .inbox_filing import dated_reference
        reference = dated_reference(Path(receipt.path).name)
        scan_date = date.fromisoformat(reference.split('/')[0]) if reference else None
        decisions = resolve(receipt.text, observations, scan_date=scan_date)
        if scan_date and 'transaction_datetime' in decisions:
            decisions['transaction_datetime']['scan_context'] = {
                'date': scan_date.isoformat(), 'source': 'scanner_filename_timestamp',
                'role': 'supporting_context_only'}
        for name, decision in decisions.items():
            span.set_attribute('extraction.' + name + '.status', decision['status'])
            span.set_attribute('extraction.' + name + '.candidate_count', len(decision['candidates']))
    receipt.field_decisions = decisions
    from .merchant_profiles import record as record_profile
    record_profile(receipt)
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
