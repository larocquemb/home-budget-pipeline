"""Retail layout behaviour uses synthetic receipts, never production IDs."""
from dataclasses import asdict
from decimal import Decimal
from types import SimpleNamespace

import pytest

from home_budget_pipeline.receipts.ingest import extract_items, extract_totals
from home_budget_pipeline.receipts.item_codes import item_identity
from home_budget_pipeline.receipts.merchant_profiles import normalize, record
from home_budget_pipeline.receipts.quantity_blocks import normalize as quantities


@pytest.mark.parametrize(('text', 'key'), [
    ('Walmart\nExample Soap 123456789010 $4.00 E\nSUBTOTAL 4.00', 'walmart'),
    ('SURVEY.WALMART.CA\nExample Soap 123456789010\n$4.00 E\nSUBTOTAL 4.00', 'walmart'),
    ('Sobeys Example\nGROCERY\nExample Bread 4.00 C\nSUBTOTAL 4.00', 'sobeys'),
    ('CANADIAN TIRE #321\n123-4567-8\nEXAMPLE TOOL $\n4.00\nSUBTOTAL 4.00', 'canadian-tire'),
    ('COSTCO WHOLESALE\n456789 EXAMPLE TOOL\n4.00 GP\nSUBTOTAL 4.00', 'costco'),
    ('SHOPPERS\nDRUG MART\nEXAMPLE SOAP\n4.00 N\n4.00\nSUBTOTAL 4.00', 'shoppers-drug-mart'),
])
def test_header_and_supported_layout_are_required(text, key):
    derived, decision = normalize(text)
    assert decision['value'].startswith(key+'/v1/')
    assert decision['candidates'][0]['signature_lines']
    assert len(derived.splitlines()) == len(text.splitlines())
    assert normalize(derived)[0] == derived


@pytest.mark.parametrize('header', [
    'EXAMPLE SHOP', 'Visit Costco for great deals', 'Walmart gift cards available',
    'COSTCO\nCANADIAN TIRE', '',
])
def test_unknown_ambiguous_and_advertising_headers_keep_generic_parser(header):
    text=header+'\n345678 EXAMPLE SOAP\n4.00\n1234567890/345678\n1.00-\nSUBTOTAL 3.00'
    assert normalize(text) == (text, None)


def test_brand_only_in_footer_does_not_activate_profile():
    text='Example Soap 4.00\nSUBTOTAL 4.00\nCOSTCO\n345678 EXAMPLE SOAP\n4.00'
    assert normalize(text) == (text, None)


def test_known_brand_with_unsupported_layout_does_not_claim_a_match():
    text='CANADIAN TIRE\nEXAMPLE TOOL 4.00\nSUBTOTAL 4.00'
    assert normalize(text) == (text, None)
    assert asdict(extract_items(text)[0])['line_total'] == 4.00


def test_warehouse_reference_discounts_preserve_repeated_purchases_and_exact_amounts():
    text=('COSTCO\n345678 EXAMPLE SOAP\n8.00 GP\n1234567890/345678\n2.00-GP\n'
          '345678 EXAMPLE SOAP\n8.00 GP\n1234567890/345678\n2.00-GP\nSUBTOTAL 12.00\nTAX 1.00\nTOTAL 13.00')
    items=extract_items(text)
    assert [i.line_total for i in items] == [8.00,-2.00,8.00,-2.00]
    assert sum(Decimal(str(i.line_total)) for i in items) == Decimal('12.00')
    assert [i.item_name for i in items if i.line_total<0] == ['TPD/345678']*2
    identity=item_identity(asdict(items[1]),'Costco',receipt_text=text)
    assert identity['discount_for_product_code']=='345678'
    assert extract_totals(text) == (12.00,1.00,13.00)
    derived,details=quantities(text)
    assert details[4]['money_line_number']==5
    assert details[4]['layout_rule']=='referenced-stock-discount'


@pytest.mark.parametrize('reference,price', [('999999','2.00-'),('345678','2.00'),('345678','unreadable')])
def test_coupon_requires_an_earlier_matching_stock_and_explicit_negative_price(reference, price):
    text=f'COSTCO\n345678 EXAMPLE SOAP\n8.00\n1234567890/{reference}\n{price}\nSUBTOTAL 6.00'
    derived, decision=normalize(text)
    assert derived==text
    assert decision['unresolved']
    issues=[]
    extract_items(text,issues=issues)
    assert 'unresolved_profile_adjustment' in issues


def test_reference_after_subtotal_is_never_used_as_a_discount():
    text='COSTCO\n345678 EXAMPLE SOAP\n8.00\nSUBTOTAL 8.00\n1234567890/345678\n2.00-'
    assert normalize(text)[1]['rewrites']==[]
    assert [i.line_total for i in extract_items(text)]==[8.00]


def test_segmented_codes_stay_separate_and_wrapped_literal_price_is_traceable():
    text='CANADIAN TIRE\n123-4567-8\nEXAMPLE TOOL $\n4.00\n123-4567-8\nEXAMPLE TOOL $\n4.00\nSUBTOTAL 8.00'
    items=extract_items(text)
    assert len(items)==2
    for item in items:
        identity=item_identity(asdict(item),'Canadian Tire',receipt_text=text)
        assert identity['product_code']=='123-4567-8'
        assert identity['receipt_item_name']=='EXAMPLE TOOL'
        assert item.line_total==4.00
    assert quantities(text)[1][2]['money_line_number']==4


def test_checkout_equal_price_columns_are_not_part_of_the_description():
    text="SHOPPERS\nEXAMPLE SOAP 4.00 GP 4.00\nEXAMPLE SOAP 4.00 GP 4.00\nSUBTOTAL 8.00"
    items=extract_items(text)
    assert [i.item_name for i in items]==['EXAMPLE SOAP']*2
    assert [i.line_total for i in items]==[4.00]*2
    assert normalize(text)[1]['rewrites'][0]['rule']=='equal-unit-and-line-price'


def test_different_unit_and_line_prices_are_not_silently_rewritten():
    text='SHOPPERS\nEXAMPLE SOAP 4.00 GP 8.00\nSUBTOTAL 8.00'
    assert normalize(text)[0]==text
    assert normalize(text)[1]['rewrites']==[]


def test_profile_record_does_not_accept_receipt_or_overwrite_other_decisions():
    text='COSTCO\n345678 EXAMPLE SOAP\n8.00\nSUBTOTAL 99.00'
    receipt=SimpleNamespace(text=text,field_decisions={'items':{'status':'conflict'}},extraction_status='review')
    record(receipt)
    assert receipt.field_decisions['layout_profile']['status']=='selected'
    assert receipt.field_decisions['items']=={'status':'conflict'}
    assert receipt.extraction_status=='review'
    assert receipt.text==text
