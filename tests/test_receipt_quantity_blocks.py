"""General printed quantity groups, fee extensions and receipt summary layouts."""
import pytest

from home_budget_pipeline.receipts.ingest import extract_items, extract_totals, extract_merchant_store
from home_budget_pipeline.receipts.quantity_blocks import normalize
from home_budget_pipeline.receipts.datetime import extract_transaction_datetime, transaction_datetime_evidence


def test_group_quantities_allocate_only_a_matching_printed_extension():
    text='(2)12345678901 ALPHA PRODUCT\n(1)12345678902 BETA PRODUCT\n$1.25 lmt 4, $2.00 ea\n3 @ $1.25 ea\n3.75'
    derived,evidence=normalize(text)
    assert [i.line_total for i in extract_items(derived)]==[2.50,1.25]
    assert evidence[1]['kind']=='printed_group_quantity_allocation'
    assert evidence[1]['money_line_number']==5
    assert normalize(derived)[0]==derived
    assert normalize(text.replace('3.75','3.74'))[0]==text.replace('3.75','3.74')


def test_unit_rate_is_not_a_recycling_fee_extension():
    text='RECYCLING FEE\n3@$0.02\nG\n0.06'
    assert [i.line_total for i in extract_items(text)]==[.06]
    assert not extract_items('RECYCLING FEE\n3@$0.02')


def test_product_code_survives_split_name_tax_and_price_rows():
    items=extract_items('12345678901\nEXAMPLE PRODUCT\nAB\n3.50')
    assert [(i.item_name,i.line_total) for i in items]==[('12345678901 EXAMPLE PRODUCT',3.50)]


def test_signed_discount_and_numbered_department_are_not_purchases():
    items=extract_items('21-GROCERY\n12345678901 EXAMPLE PRODUCT 4.00\nPH BOGO Set Price\nAB\n-1.50')
    assert [i.line_total for i in items]==[4.00,-1.50]


def test_mismatched_group_counts_and_negative_extensions_remain_unmodified():
    for tail in ('4 @ $1.25 ea\n5.00','3 @ $1.25 ea\n-3.75'):
        text='(2)12345678901 ALPHA PRODUCT\n(1)12345678902 BETA PRODUCT\n'+tail
        assert normalize(text)[0]==text


def test_headline_receipt_total_does_not_invent_a_tax_breakdown():
    text='Receipt details\n$31.50\n#AB12\n2030-08-14-13:20\nEXAMPLE PRODUCT $30.00\nPurchase Subtotal $30.00'
    assert extract_totals(text)==(30,None,31.50)
    assert extract_totals(text.replace('#AB12','Product AB12'))[2] is None
    assert extract_totals(text.replace('2030-08-14','2030-88-14'))[2] is None


def test_email_timestamp_is_metadata_and_iso_clock_is_not_a_short_date():
    text='From: Example Shop\nSubject: Receipt from Example Shop #AB12\nDate: Aug 15, 2030 at 10:00 AM\nTo: customer@example.test\n#AB12\n2030-08-14-13:20'
    assert extract_transaction_datetime(text)=='2030-08-14T13:20:00'
    assert {c['value'][:10] for c in transaction_datetime_evidence(text)}=={'2030-08-14'}
    assert extract_merchant_store(text)[0]=='Example Shop'
    assert extract_transaction_datetime(text.replace('#AB12\n2030-08-14-13:20','Example Shop\nDate: 2030/08/14 Time: 13:20'))=='2030-08-14T13:20:00'
