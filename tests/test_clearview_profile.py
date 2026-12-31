"""Synthetic variants of fuel and food-store co-operative receipt layouts."""
from decimal import Decimal
from types import SimpleNamespace

import pytest

from home_budget_pipeline.receipts.ingest import extract_items, extract_totals, review_reasons_for
from home_budget_pipeline.receipts.merchant_profiles import normalize, record
from home_budget_pipeline.receipts.quantity_blocks import normalize as quantities


@pytest.mark.parametrize('brand',['CLEARVIEW COOP','Clearview Co-op','Clearview Co Op'])
def test_fuel_unit_price_is_not_the_charged_amount_and_included_tax_is_not_added(brand):
    text=(f'{brand}\nQty Name Price Total\n1 REGULAR GASOLINE $ 1.400 $ 70.00\n'
          'Pump: 3\nLitres: 50,000\nPrice / Litre: $ 1.400\nSubtotal $ 70.00\n'
          'GST [Inc Pumps] $ 3.33\nTotal $ 70.00')
    derived,decision=normalize(text)
    assert decision['value']=='clearview-coop/v1/cooperative-pos'
    assert decision['variant']=='quantity-unit-total'
    assert [(i.item_name,i.line_total) for i in extract_items(text)]==[('REGULAR GASOLINE',70.00)]
    assert extract_totals(text)==(70.00,0.00,70.00)
    assert decision['quantity_checks'][0]['status']=='matched'
    assert decision['quantity_checks'][0]['quantity']=='50.000'
    assert len(derived.splitlines())==len(text.splitlines())
    assert normalize(derived)[0]==derived


def test_mixed_fuel_and_shop_columns_preserve_literal_extensions_and_added_tax():
    text=('CLEARVIEW COOP\nQty Name Price Total\n2 EXAMPLE SNACK $ 2.500 $ 5.00 G\n'
          '1 PREMIUM GASOLINE $ 1.400 70.00\nPump:\nLitres: 50.000\n'
          'Price / Litre: $ 1.400\nSubtotal $ 75.00\nGST $ 0.25\n'
          'GST [Inc Pumps] $ 3.33\nTotal $ 75.25')
    items=extract_items(text)
    assert [(i.item_name,i.line_total) for i in items]==[('EXAMPLE SNACK',5.00),('PREMIUM GASOLINE',70.00)]
    assert extract_totals(text)==(75.00,0.25,75.25)
    assert normalize(text)[1]['unresolved']==[]
    assert quantities(text)[1][3]['money_line_number']==3


def test_quantity_conflict_is_flagged_without_recomputing_a_printed_fuel_charge():
    text=('CLEARVIEW COOP\nQty Name Price Total\n1 REGULAR GASOLINE $ 1.400 $ 99.00\n'
          'Pump: 3\nLitres: 50.000\nSubtotal $ 99.00\nTotal $ 99.00')
    assert extract_items(text)[0].line_total==99.00
    issues=[]
    extract_items(text,issues=issues)
    assert issues==['unresolved_profile_quantity']
    decision=normalize(text)[1]
    assert decision['quantity_checks'][0]['status']=='conflict'
    receipt=SimpleNamespace(text=text,items=extract_items(text),total=99.00,subtotal=99.00,tax=0.00,
        merchant='Clearview Co-op',transaction_date='2026-01-02',extraction_confidence=1,
        field_decisions={},ocr_run={})
    assert 'unresolved_profile_quantity' in review_reasons_for(receipt)


def test_pump_slip_requires_both_volume_table_and_product_amount():
    text=('CLEARVIEW COOP\nPump Liters Price/L\n4 40.000 $1 .400\n'
          'Product Amount\nPremium $56.00\nTotal $56.00\nGST (Inc Pumps) $2.67')
    derived,decision=normalize(text)
    assert decision['variant']=='pump-product-amount'
    assert decision['quantity_checks'][0]['status']=='matched'
    assert [(i.item_name,i.line_total) for i in extract_items(text)]==[('Premium',56.00)]
    assert extract_totals(text)==(56.00,0.00,56.00)
    assert derived==text
    unsupported=text.replace('Product Amount','Unlabelled Amount')
    assert normalize(unsupported)==(unsupported,None)


def test_food_store_weights_offers_and_tender_boundary_keep_payments_out_of_items():
    text=('Welcome\nClearview Co-op\nCASH SALE\nMEMBER#:7\n'
          'EXAMPLE APPLES\n0.500 kg @ $10.00/kg $5.00 N\n'
          'EXAMPLE BARS\n3@ 2 FOR $6.00 $9.00 GP\n'
          'ADVERTISED SPECIAL\nEXAMPLE BREAD $2.00 N\n'
          '-TRANSACTION RECORD-\nTYPE: Purchase Amount\nACCT: GIFTCARD $10.00\n'
          'CARD NUMBER: xxxxx1234\nBALANCE DUE\ngiftcard 10.00\n'
          '-TRANSACTION RECORD-\nACCT: VISA $6.00\nEXAMPLE BREAD $2.00 N')
    items=extract_items(text)
    assert [(i.item_name,i.line_total) for i in items]==[
        ('EXAMPLE APPLES',5.00),('EXAMPLE BARS',9.00),('EXAMPLE BREAD',2.00)]
    assert sum(Decimal(str(i.line_total)) for i in items)==Decimal('16.00')
    decision=normalize(text)[1]
    assert decision['variant']=='food-store'
    assert decision['item_table_end_line']==11
    assert all(c['status']=='matched' for c in decision['quantity_checks'])
    assert quantities(text)[1][5]['money_line_number']==6
    assert quantities(text)[1][7]['money_line_number']==8


def test_conflicting_weight_and_offer_prices_are_not_repaired_to_fit_a_total():
    text=('Clearview Co-op\nCASH SALE\nMEMBER#:7\nEXAMPLE APPLES\n'
          '0.500 kg @ $10.00/kg $9.00 N\nEXAMPLE BARS\n3@ 2 FOR $6.00 $4.00 GP\n'
          '-TRANSACTION RECORD-\nACCT: VISA $13.00')
    derived,decision=normalize(text)
    assert derived==text
    assert len(decision['unresolved'])==2
    assert decision['rewrites']==[]


@pytest.mark.parametrize('brand',['Red River Co-op','CO-OP','Visit Clearview Co-op','CLEARVIEM COOP'])
def test_other_cooperatives_advertising_and_uncorroborated_ocr_names_use_fallback(brand):
    text=f'{brand}\nQty Name Price Total\n1 REGULAR GASOLINE $ 1.400 $ 70.00\nSubtotal $70.00'
    assert normalize(text)==(text,None)


def test_profile_preserves_original_reading_and_existing_review_decisions():
    text='CLEARVIEW COOP\nQty Name Price Total\n2 EXAMPLE SNACK $ 2.500 $5.00 G\nSubtotal $5.00'
    receipt=SimpleNamespace(text=text,field_decisions={'transaction_datetime':{'status':'conflict'}},extraction_status='review')
    record(receipt)
    assert receipt.text==text
    assert receipt.field_decisions['transaction_datetime']['status']=='conflict'
    assert receipt.extraction_status=='review'
    assert receipt.field_decisions['layout_profile']['rewrites'][0]['rule']=='printed-shop-extension'


@pytest.mark.parametrize('boundary', [
    '-TRANSACTION RECORD-', '___TRANSACTION RECORD___',
    'TYPE: Purchase\nACCT: GIFTCARD $10.00',
    'TYPE: Purchase Amount\nACCT: VISA $10.00',
])
def test_headerless_payment_sections_cannot_become_independent_item_evidence(boundary):
    from home_budget_pipeline.receipts.item_evidence import rows,unit_price_rows
    text='EXAMPLE SOAP 4.00 G\n'+boundary+'\ngiftcard 10.00\nEXAMPLE SOAP 4.00 G'
    assert [(i.item_name,i.line_total) for i in extract_items(text)]==[('EXAMPLE SOAP',4.00)]
    assert [(r['name'],r['amount']) for r in rows(text)]==[('EXAMPLE SOAP',Decimal('4.00'))]
    assert len(unit_price_rows(text))==1
    assert extract_items(boundary+'\ngiftcard 10.00')==[]


def test_gift_card_product_and_transaction_record_book_are_not_payment_headers():
    text='EXAMPLE GIFT CARD 10.00\nTRANSACTION RECORD BOOK 4.00\nSUBTOTAL 14.00'
    assert [i.line_total for i in extract_items(text)]==[10.00,4.00]
    from home_budget_pipeline.receipts.payment import item_section_text
    customer_header='TYPE: Purchase\nACCT: Example Customer\nEXAMPLE SOAP 4.00'
    assert item_section_text(customer_header)==customer_header
