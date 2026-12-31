import pytest
from home_budget_pipeline.receipts.ingest import extract_merchant,extract_items
from home_budget_pipeline.receipts.payment import extract_payment_provenance
from home_budget_pipeline.receipts.store_contact import phone_evidence


def test_booking_issuer_is_bound_to_receipt_heading_identifier_and_purchase_date():
    text='Powered by\nReceipt\nExample Travel itinerary: A12345678\nPurchase date: Sep 2, 2031\nBooking details\nOther Hotel'
    assert extract_merchant(text)=='Example Travel'
    assert extract_merchant(text.replace('Purchase date:','Arrival:'))!='Example Travel'


def test_split_stock_product_money_allows_only_one_short_damaged_currency_row():
    text='123-4567-8\nOFFICE PEN BLUE\n円8\n4.50\n234-5678-9\nPAPER PAD\n2.00\nSUBTOTAL 6.50'
    assert [(i.item_name,i.line_total) for i in extract_items(text)]==[('OFFICE PEN BLUE',4.5),('PAPER PAD',2)]
    for replacement in ['Other product','12','Thank you']:
        assert not any(i.item_name=='OFFICE PEN BLUE' for i in extract_items(text.replace('円8',replacement)))


def test_labeled_masked_card_never_accepts_an_unmasked_pan_or_incomplete_tail():
    assert extract_payment_provenance('VISA #: ************4321').card_last4=='4321'
    for value in ['VISA #: 1234567890123456','VISA #: 4321','VISA #: ******321','VISA #: ******54321']:
        assert extract_payment_provenance(value).card_last4 is None


def test_local_header_phone_and_manager_suffix_are_printed_evidence():
    assert phone_evidence('Example Shop\n123 Example Road\n234-5678')['value']=='234-5678'
    assert phone_evidence('Example Shop\n234-5678')['value'] is None
    assert phone_evidence('Phone:234-5678')['value']=='234-5678'
    assert phone_evidence('Example Shop\n204-234-5678, Mgr: Example')['value']=='204-234-5678'
    assert phone_evidence('Order: 204-234-5678, Mgr: Example')['value'] is None
    assert phone_evidence('Example Shop\n123 Example Road\n2042345678')['value']=='204-234-5678'
    assert phone_evidence('Example Shop\n2042345678')['value'] is None


def test_printed_amount_column_already_contains_its_discount_breakdown():
    text='Item Qty Price Amount\nCOTTON BLUE SHIRT\n12345678 1 ea 25.00 12.50\n40% Off -10.00\nLoyalty coupon $5 -2.50\nSUBTOTAL 12.50'
    assert [(i.item_name,i.line_total) for i in extract_items(text)]==[('COTTON BLUE SHIRT',12.5)]
    from home_budget_pipeline.receipts.net_price_blocks import normalize
    broken=text.replace('-2.50','-1.50').splitlines()
    assert normalize(broken)[0]==broken
