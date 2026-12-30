"""Printed POS roles and clock precision, without retailer-specific fixtures."""
import pytest

from home_budget_pipeline.receipts.datetime import extract_transaction_datetime, transaction_datetime_evidence
from home_budget_pipeline.receipts.summary_evidence import resolve


def reading(text,engine,number,confidence=99):
    return dict(text=text,engine=engine,pass_id=number,page_number=1,run_uuid='synthetic',status='success',
                provenance={'lines':[dict(line_number=i+1,text=line,confidence=confidence)
                                     for i,line in enumerate(text.splitlines())]})


@pytest.mark.parametrize('text,expected',[
    ('Store: 123 Register: 2\nDate: 08/14/30 Time: 13:20\nTicket: 456\nDate/Time: 08/14/2030 01:22 PM','2030-08-14T13:20:00'),
    ('APPLICATION LABEL Credit\n123 1234567 14-08-2030 11:20:01\nAPPROVED\n12345 2 5678 14/08/2030 12:20:02\nCustomer Copy','2030-08-14T12:20:02'),
    ('APPROVED - PURCHASE\nAMOUNT: $24.60\n08/14/2030 18:20 123456789\nREPORT 08/14/2030 06:20','2030-08-14T18:20:00'),
    ('1234 00002 12345 14/08/30 02:27 p.m.\nSALE CASHIER CLERK','2030-08-14T14:27:00'),
    ('DATE 2030/08/14\nTIME\n14:27:03','2030-08-14T14:27:03'),
    ('Transaction: 4567\nDate: 2030/08/14\nRegister/Caisse: 2\nTime/Heure: 1:33 PM','2030-08-14T13:33:00'),
    ('Transaction: 4567 Date: 2030/08/14\nRegister/Caisse: 2 Time/Heure;: 1:33 PM :','2030-08-14T13:33:00'),
    ('DATE 2030/08/14\nTransaction Type: Sale\nAuth Time: 7:02 PM','2030-08-14T19:02:00'),
    ('08/14/2030\nPOLICY EXPIRES ON\nA\n1\n90\n11/12/2030','2030-08-14'),
])
def test_printed_clock_roles_and_split_labels(text,expected):
    assert extract_transaction_datetime(text)==expected


def test_split_time_does_not_cross_an_unrelated_product():
    assert extract_transaction_datetime('DATE 2030/08/14\nITEM 24.60\nTIME\n14:27:03')=='2030-08-14'


def test_separate_date_and_time_line_references_are_retained():
    candidate=transaction_datetime_evidence('DATE 2030/08/14\nTIME\n14:27:03')[0]
    assert candidate['line_number']==1 and candidate['time_line_numbers']==[2,3]


def test_only_explicit_meridiem_with_independent_support_resolves_missing_suffix():
    good='Transaction: 4567\nDate: 2030/08/14\nRegister/Caisse: 2\nTime/Heure: 1:33 PM'
    bad=good.replace('1:33 PM','1:33')
    observations=[reading(good,'one',1,99),reading(good,'two',2,78),reading(bad,'two',3,65)]
    d=resolve('',observations)['transaction_datetime']
    assert d['value']=='2030-08-14T13:33:00' and d['status']=='selected'
    observations[1]['engine']='one'
    assert resolve('',observations)['transaction_datetime']['status']=='conflict'


def test_high_quality_receipt_clock_abstains_on_confident_opposition():
    good='#REG-001 08/14/2030 13:20:30 LANE 2\nInv#: 123 Trs#: 456'
    bad=good.replace('13:20','18:20')
    readings=[reading(good,'one',1,99),reading(good,'two',2,94),reading(bad,'two',3,85)]
    assert resolve('',readings)['transaction_datetime']['value']=='2030-08-14T13:20:30'
    readings[-1]=reading(bad,'two',3,95)
    assert resolve('',readings)['transaction_datetime']['status']=='conflict'


def test_split_checkout_clock_requires_unique_original_printed_date():
    text='1234 00002 12345\nunreadable date\n02:27 p.m.\nSALE CASHIER CLERK\n1234 2 12345 14/08/2030'
    candidates=transaction_datetime_evidence(text)
    assert any(c.get('association')=='checkout_clock_with_unique_printed_date' and c['value']=='2030-08-14T14:27:00' for c in candidates)
    assert not any(c.get('association') for c in transaction_datetime_evidence(text+'\n09/10/2030'))
