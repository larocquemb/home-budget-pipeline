"""General payment/date layouts and competing original readings, without OCR."""
import pytest

from home_budget_pipeline.receipts import ingest, parallel_ingest, summary_evidence
from home_budget_pipeline.receipts.datetime import extract_transaction_datetime
from home_budget_pipeline.receipts.payment import extract_payment_provenance


def observation(text, pass_id=1, **extra):
    return dict(run_uuid='11111111-1111-1111-1111-111111111111', pass_id=pass_id,
                engine='tesseract', page_number=1, status='success',
                provenance={'lines': [{'text': line} for line in text.splitlines()]}, **extra)


@pytest.mark.parametrize('middle', ['*x\n24.60', 'RF\n$24.60', 'CHIP\nRCPT 123456'])
def test_numbered_card_mask_uses_bounded_terminal_block(middle):
    text = 'Mastercard TENDER 24.60\nCARD MC\n' + middle + '\nNO. ********7654'
    assert extract_payment_provenance(text).card_last4 == '7654'


@pytest.mark.parametrize('middle', ['MEMBER NUMBER', 'PRODUCT 24.60', 'Customer address',
                                  'RF\nRF\nRF\nRF\nRF\nRF'])
def test_card_context_never_crosses_unrelated_rows_or_bound(middle):
    assert extract_payment_provenance('CARD MC\n' + middle + '\nNO. ********7654').card_last4 is None


def test_split_terminal_date_and_time_have_equal_quality_to_inline():
    split = 'DATE 07/12/2031\nRESP 001\nAUTH 12345\nTIME 09:42:13'
    assert extract_transaction_datetime(split) == '2031-07-12T09:42:13'
    assert ingest._has_literal_valid_timestamp(split)
    assert ingest._has_literal_valid_timestamp('DATE 07/12/2031 TIME 09:42:13')
    assert extract_transaction_datetime('DATE 07/12/2031\nITEM 12.00\nTIME 09:42:13') == '2031-07-12'


@pytest.mark.parametrize('reverse', [False, True])
def test_competing_years_review_without_majority_or_engine_guess(reverse):
    readings = [observation('DATE 07/12/2091 TIME 09:42:13', i) for i in range(1, 7)]
    readings += [observation('DATE 07/12/2031\nRESP 001\nAUTH 12345\nTIME 09:42:13', 7)]
    if reverse:
        readings.reverse()
    result = summary_evidence.resolve('', readings)['transaction_datetime']
    assert result['value'] is None and result['status'] == 'conflict'
    assert {c['value'][:10] for c in result['candidates']} == {'2091-07-12', '2031-07-12'}
    assert {c['source']['pass_id'] for c in result['candidates']} == set(range(1, 8))


@pytest.mark.parametrize('reverse', [False, True])
def test_repeated_printed_date_resolves_single_glyph_year_error(reverse):
    readings = [observation('DATE 07/12/2091 TIME 09:42:13\nApproved\nStore Oper 07/12/31', i)
                for i in range(1, 7)]
    readings += [observation('DATE 07/12/2031\nRESP 001\nAUTH 12345\nTIME 09:42:13\nApproved\n07/12/31', 7)]
    if reverse:
        readings.reverse()
    result = summary_evidence.resolve('', readings)['transaction_datetime']
    assert result['value'] == '2031-07-12T09:42:13'
    assert result['status'] == 'selected'
    assert result['reason'] == 'full_year_supported_by_separately_printed_short_date'
    assert any(c['value'].startswith('2091') for c in result['candidates'])


@pytest.mark.parametrize('other', [
    'DATE 08/12/2091 TIME 09:42:13',
    'DATE 07/12/2099 TIME 09:42:13',
    'DATE 07/12/2091 TIME 09:44:13',
    'DATE 07/12/2091 TIME 09:42:13\nApproved\n07/12/91',
])
def test_repeated_date_does_not_resolve_different_day_multiple_glyphs_time_or_short_year_conflict(other):
    readings = [observation(other), observation('DATE 07/12/2031 TIME 09:42:13\nApproved\n07/12/31', 2)]
    assert summary_evidence.resolve('', readings)['transaction_datetime']['status'] == 'conflict'


def test_short_year_in_another_pass_is_not_independent_printed_corroboration():
    readings = [observation('DATE 07/12/2091'), observation('DATE 07/12/2031', 2),
                observation('07/12/31', 3)]
    assert summary_evidence.resolve('', readings)['transaction_datetime']['status'] == 'conflict'


@pytest.mark.parametrize('value,decision,updates', [(None, {}, False),
    (None, {'transaction_datetime': {'value': None, 'status': 'conflict'}}, True),
    ('2031-07-12T09:42:13', {'transaction_datetime': {'value': '2031-07-12T09:42:13', 'status': 'selected'}}, True)])
def test_canonical_datetime_replaces_stale_ocr_value_but_preserves_audited_correction(value, decision, updates):
    receipt = ingest.ScannedReceipt(path='', source_reference='', source_sha256='a' * 64,
        merchant='Example Shop', transaction_date=None, receipt_id=None, subtotal=None, tax=None, total=None,
        field_decisions=decision)
    receipt.transaction_datetime = value
    calls = []
    class Connection:
        def cursor(self): return self
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def execute(self, sql, params): calls.append((sql, params))
    parallel_ingest._persist_transaction_datetime(Connection(), receipt, 'budget')
    assert bool(calls) is updates
    if updates:
        assert calls[0][1][0] == value
        assert "NOT (COALESCE(raw_payload,'{}'::jsonb) ? 'receipt_date_correction')" in calls[0][0]


def test_purchase_purpose_outranks_print_and_payment_dates_across_passes():
    readings = [observation('Printed 08/13/2031\nPayment date 07/13/2031', 1),
                observation('Purchase date 07/12/2031', 2)]
    decision = summary_evidence.resolve('', readings)['transaction_datetime']
    assert decision['value'] == '2031-07-12'
    assert decision['status'] == 'selected'


def test_single_day_with_conflicting_times_keeps_date_and_reviews_time():
    decisions = summary_evidence.resolve('', [observation('07/12/2031 09:42:13'),
        observation('07/12/2031 09:44:13', 2)])
    assert decisions['transaction_datetime']['value'] == '2031-07-12'
    assert decisions['transaction_datetime']['status'] == 'conflict'


def test_failed_pass_and_metadata_do_not_supply_date_or_card():
    readings = [observation('DATE 07/12/2031\nCARD MC\n*x\n24.60\nNO. ****7654')]
    bad = observation('DATE 07/12/2091\nVISA ****2222', 2)
    bad['status'] = 'failed'
    readings += [bad, observation('Printed 08/13/2031', 3)]
    decisions = summary_evidence.resolve('', readings)
    assert decisions['transaction_datetime']['value'] == '2031-07-12'
    assert decisions['card_last4']['value'] == '7654'
    assert decisions['card_last4']['candidates'][0]['line_numbers'] == [2, 3, 4, 5]


def test_flattened_engine_metadata_is_not_transaction_evidence():
    metadata = 'level page_num block_num par_num line_num word_num left top width height conf text\nDATE 07/12/2091\nVisa ****2222'
    decisions = summary_evidence.resolve('', [observation(metadata),
        observation('DATE 07/12/2031\nVisa ****7654', 2)])
    assert decisions['transaction_datetime']['value'] == '2031-07-12'
    assert decisions['card_last4']['value'] == '7654'


def test_conflicting_cards_never_choose_first():
    assert extract_payment_provenance('Visa ****7654\nVisa ****2222').card_last4 is None
    decision = summary_evidence.resolve('', [observation('Visa ****7654'),
                                             observation('Visa ****2222', 2)])['card_last4']
    assert decision['status'] == 'conflict' and decision['value'] is None


def test_cached_parser_uses_original_passes_and_keeps_source_text(tmp_path, monkeypatch):
    source = tmp_path / 'receipt.png'
    source.write_bytes(b'unchanged source')
    text = 'EXAMPLE SHOP\nDATE 07/12/2091\nPRODUCT 24.60\nTOTAL 24.60\nMastercard'
    readings = [observation('DATE 07/12/2091'), observation(
        'DATE 07/12/2031\nCARD MC\n*x\n24.60\nNO. ****7654', 2)]
    monkeypatch.setattr(parallel_ingest, '_read_or_create_pages', lambda *a, **kw: ([text], True))
    monkeypatch.setattr(parallel_ingest, '_ocr_run_metadata', lambda *a: {'ocr_passes': readings})
    monkeypatch.setattr(parallel_ingest, '_structured_layout', lambda *a: [])
    receipt, hit = parallel_ingest._parse_scan_cached(source, tmp_path, tmp_path / 'cache', False)
    assert hit and receipt.card_last4 == '7654'
    assert receipt.transaction_date is None and receipt.transaction_datetime is None
    assert 'conflicting_ocr_transaction_datetime' in receipt.review_reasons
    assert receipt.extraction_status == 'review'
    assert receipt.text == text and source.read_bytes() == b'unchanged source'
    assert receipt.field_decisions['transaction_datetime']['candidates'][1]['source']['pass_id'] == 2


def test_direct_parser_uses_same_field_evidence_as_cached_parser(tmp_path, monkeypatch):
    source = tmp_path / 'receipt.png'
    source.write_bytes(b'unchanged source')
    text = 'EXAMPLE SHOP\nDATE 07/12/2091\nPRODUCT 24.60\nTOTAL 24.60\nMastercard'
    readings = [observation('DATE 07/12/2031\nCARD MC\n*x\n24.60\nNO. ****7654')]
    def extract(path, metrics):
        metrics.extend(readings)
        return [text]
    monkeypatch.setattr(ingest, 'extract_page_text', extract)
    direct = ingest.parse_scan(source, tmp_path)
    monkeypatch.setattr(parallel_ingest, '_read_or_create_pages', lambda *a, **kw: ([text], True))
    monkeypatch.setattr(parallel_ingest, '_ocr_run_metadata', lambda *a: {'ocr_passes': readings})
    monkeypatch.setattr(parallel_ingest, '_structured_layout', lambda *a: [])
    cached, _ = parallel_ingest._parse_scan_cached(source, tmp_path, tmp_path / 'cache', False)
    assert direct.card_last4 == cached.card_last4 == '7654'
    assert direct.transaction_date == cached.transaction_date == '2031-07-12'
    assert direct.field_decisions == cached.field_decisions


def test_financial_persistence_keeps_cross_pass_card_instead_of_reparsing_consensus(monkeypatch):
    from home_budget_pipeline.receipts.payment import PaymentProvenance
    receipt = ingest.ScannedReceipt(path='', source_reference='receipt.png', source_sha256='a' * 64,
        merchant='EXAMPLE SHOP', transaction_date=None, receipt_id=None, subtotal=24.60, tax=0., total=24.60,
        text='EXAMPLE SHOP\nMastercard\nTOTAL 24.60', card_last4='7654',
        field_decisions={'card_last4': {'value': '7654', 'status': 'selected'}})
    seen = []
    monkeypatch.setattr(ingest, 'resolve_owner_from_db', lambda conn, payment, *a: seen.append(payment))
    class Connection:
        def cursor(self): return self
        def __enter__(self): return self
        def __exit__(self, *a): pass
        def execute(self, *a): pass
        def fetchall(self): return []
        def fetchone(self): return (123,)
    assert ingest.upsert_receipt(Connection(), receipt) == 123
    assert seen == [PaymentProvenance('Mastercard', '7654')]
    assert receipt.card_last4 == '7654'


def paired_timestamp_reading(engine, pass_id, *, short="30/11/23", full="2030-11-23", clock="09:17:43", footer_clock="09:17:47", page=1, metadata=False):
    prefix = "Printed " if metadata else ""
    text=f"DATE/TIME: {short} {clock}\nREFERENCE 12345\n01/027 APPROVED\nTHANK YOU\n{prefix}{full} {footer_clock}"
    return {**observation(text,pass_id),"engine":engine,"page_number":page}


def test_payment_date_uses_two_printed_rows_and_independent_engines_not_votes():
    observations=[paired_timestamp_reading("tesseract",1),paired_timestamp_reading("paddle",2)]
    observations += [paired_timestamp_reading("tesseract",i,short="90/11/23") for i in range(3,12)]
    for readings in (observations,list(reversed(observations))):
        decision=summary_evidence.resolve("",readings)["transaction_datetime"]
        assert decision["value"]=="2030-11-23T09:17:43"
        assert decision["date_resolution_reason"]=="payment_date_supported_by_separate_timestamp_and_independent_engines"
        assert any(c["value"].startswith("2090") for c in decision["candidates"])


@pytest.mark.parametrize("case",["one_engine","different_pages","metadata","distant_clock","different_runs"])
def test_payment_date_corroboration_rejects_weak_or_unrelated_support(case):
    one=paired_timestamp_reading("tesseract",1)
    two=paired_timestamp_reading("paddle",2)
    bad=paired_timestamp_reading("tesseract",3,short="90/11/23")
    if case=="one_engine": two["engine"]="tesseract"
    if case=="different_pages": two["page_number"]=2
    if case=="different_runs": two["run_uuid"]="22222222-2222-2222-2222-222222222222"
    if case in ("metadata","distant_clock"):
        one=paired_timestamp_reading("tesseract",1,metadata=case=="metadata",footer_clock="09:25:47" if case=="distant_clock" else "09:17:47")
        two=paired_timestamp_reading("paddle",2,metadata=case=="metadata",footer_clock="09:25:47" if case=="distant_clock" else "09:17:47")
    decision=summary_evidence.resolve("",[one,two,bad])["transaction_datetime"]
    assert decision["value"] is None and decision["status"]=="conflict"


def test_corroborated_calendar_date_does_not_invent_common_clock():
    observations=[paired_timestamp_reading("tesseract",1,clock="09:17"),paired_timestamp_reading("paddle",2),paired_timestamp_reading("tesseract",3,short="90/11/23")]
    decision=summary_evidence.resolve("",observations)["transaction_datetime"]
    assert decision["value"]=="2030-11-23" and decision["status"]=="conflict"
    assert decision["date_resolution_reason"]=="payment_date_supported_by_separate_timestamp_and_independent_engines"


def test_exact_payment_clock_requires_two_engines_and_separate_printed_timestamp():
    readings=[paired_timestamp_reading('tesseract',1),paired_timestamp_reading('paddle',2),
              paired_timestamp_reading('tesseract',3,clock='09:20:43')]
    for observations in (readings,list(reversed(readings))):
        decision=summary_evidence.resolve('',observations)['transaction_datetime']
        assert decision['value']=='2030-11-23T09:17:43'
        assert decision['status']=='selected'
        assert decision['reason']=='payment_timestamp_supported_by_separate_timestamp_and_independent_engines'
        assert any(c['value'].endswith('09:20:43') for c in decision['candidates'])


@pytest.mark.parametrize('case',['one_engine','no_second_timestamp','two_supported_clocks'])
def test_clock_corroboration_abstains_without_unique_independent_printed_support(case):
    readings=[paired_timestamp_reading('tesseract',1),paired_timestamp_reading('paddle',2),
              paired_timestamp_reading('tesseract',3,clock='09:17:53')]
    if case=='one_engine':
        readings[1]['engine']='tesseract'
    if case=='no_second_timestamp':
        for r in readings:r['provenance']['lines']=r['provenance']['lines'][:-1]
    if case=='two_supported_clocks':
        readings.append(paired_timestamp_reading('paddle',4,clock='09:17:53'))
    decision=summary_evidence.resolve('',readings)['transaction_datetime']
    assert decision['value']=='2030-11-23' and decision['status']=='conflict'


def test_two_independently_supported_payment_dates_remain_unresolved():
    observations=[paired_timestamp_reading(engine,i,short=short,full=full) for i,(engine,short,full) in enumerate([("tesseract","30/11/23","2030-11-23"),("paddle","30/11/23","2030-11-23"),("tesseract","30/11/24","2030-11-24"),("paddle","30/11/24","2030-11-24")],1)]
    decision=summary_evidence.resolve("",observations)["transaction_datetime"]
    assert decision["value"] is None and decision["status"]=="conflict"


def test_independent_printed_weekday_resolves_calendar_incompatible_ocr_dates():
    texts=["DATE 01/01/2024 MON TIME 09:42","DATE 01/01/2024 MON TIME 09:42","DATE 01/01/2025 MON TIME 09:42","DATE 01/02/2024 MON TIME 09:42"]
    readings=[{**observation(text,i),"engine":"paddle" if i==2 else "tesseract"} for i,text in enumerate(texts,1)]
    decision=summary_evidence.resolve("",readings)["transaction_datetime"]
    assert decision["value"]=="2024-01-01T09:42:00"
    assert decision["date_resolution_reason"]=="date_supported_by_printed_weekday_and_independent_engines"
    assert len({c["value"][:10] for c in decision["candidates"]})==3


@pytest.mark.parametrize("case",["one_engine","weekday_conflict","two_valid_dates","different_pages","unrelated_page_date"])
def test_weekday_does_not_guess_without_unique_independent_support(case):
    first={**observation("DATE 01/01/2024 MON TIME 09:42",1),"engine":"tesseract"}
    second={**observation("DATE 01/01/2024 MON TIME 09:42",2),"engine":"paddle"}
    other=observation("DATE 01/01/2025 MON TIME 09:42",3)
    if case=="one_engine": second["engine"]="tesseract"
    if case=="different_pages": second["page_number"]=2
    if case=="weekday_conflict": second={**observation("DATE 01/01/2024 TUE TIME 09:42",2),"engine":"paddle"}
    if case=="unrelated_page_date": other["page_number"]=2
    if case=="two_valid_dates": other=observation("DATE 01/08/2024 MON TIME 09:42",3)
    decision=summary_evidence.resolve("",[first,second,other])["transaction_datetime"]
    assert decision["value"] is None and decision["status"]=="conflict"


def test_scan_chronology_supports_strong_original_without_erasing_review():
    from datetime import date
    strong = observation('DATE 07/12/2031', 1, variant='raw')
    weak = observation('DATE 07/12/2021', 2, variant='raw')
    strong['provenance']['lines'][0]['confidence'] = 96
    weak['provenance']['lines'][0]['confidence'] = 70
    decision = summary_evidence.resolve('', [strong, weak], scan_date=date(2031, 7, 13))['transaction_datetime']
    assert decision['value'] == '2031-07-12'
    assert decision['status'] == 'conflict'
    assert len(decision['candidates']) == 2
    assert decision['date_resolution_reason'] == 'strong_original_reading_supported_by_scan_chronology'


@pytest.mark.parametrize('change', ['old_scan', 'future_purchase', 'unknown_confidence', 'strong_conflict', 'enhanced_only', 'ambiguous'])
def test_scan_context_cannot_invent_or_force_purchase_date(change):
    from datetime import date
    strong = observation('DATE 07/12/2031', 1, variant='raw')
    weak = observation('DATE 07/12/2021', 2, variant='raw')
    strong['provenance']['lines'][0]['confidence'] = 96
    weak['provenance']['lines'][0]['confidence'] = 70
    scan = date(2031, 7, 13)
    if change == 'old_scan': scan = date(2031, 12, 13)
    if change == 'future_purchase': scan = date(2031, 7, 11)
    if change == 'unknown_confidence': weak['provenance']['lines'][0].pop('confidence')
    if change == 'strong_conflict': weak['provenance']['lines'][0]['confidence'] = 93
    if change == 'enhanced_only': strong['variant'] = 'enhanced'
    if change == 'ambiguous':
        strong['provenance']['lines'][0]['text'] = 'DATE 07-12-2031'
        scan = date(2031, 12, 8)
    decision = summary_evidence.resolve('', [strong, weak], scan_date=scan)['transaction_datetime']
    assert decision['value'] is None
    assert decision['status'] == 'conflict'
