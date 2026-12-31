import pytest

from home_budget_pipeline.receipts.ingest import extract_receipt_id


@pytest.mark.parametrize('text', ['Transaction Type: Sale', 'Receipt from Example Shop',
    'Invoice Date: 2030-08-14', 'Receipt notes for customer', 'Order number: TYPE'])
def test_document_labels_are_not_receipt_identifiers(text):
    assert extract_receipt_id(text) is None


@pytest.mark.parametrize('text,expected', [('Ticket: 8765','8765'),
    ('Receipt No. AB123','AB123'),('Invoice: XY123','XY123'),('Transaction 123456','123456')])
def test_explicit_and_numeric_identifier_labels(text,expected):
    assert extract_receipt_id(text)==expected


def test_labeled_pos_fields_require_matching_printed_barcode():
    footer='whse: 321 Trm: 456 Trn: 78 OPT: 901'
    assert extract_receipt_id(footer+'\n22032145600783008141320')=='321-456-78'
    assert extract_receipt_id(footer.replace('Trn','Trr')+'\n22032145600783008141320')=='321-456-78'
    assert extract_receipt_id(footer) is None
    assert extract_receipt_id(footer+'\n22032145600793008141320') is None


@pytest.mark.parametrize('text,expected', [
    ('TC# 1234 5678 9012 3456 7890', '12345678901234567890'),
    ('tc # 1234-5678-9012', '123456789012'),
    ('TC# 1234 5678\nReceipt # INV98765', 'INV98765'),
    ('TRANS ID 9876543210\nTC# 1234 5678 9012 3456 7890', '12345678901234567890'),
    ('TRANS ID 9876543210\nTC 6B90A35033E627ED', '9876543210'),
    ('TC 6B90A35033E627ED', None),
    ('TC 1234567890123456', None),
    ('TC# 1234 ABCD 5678', None),
    ('TC# 123', None),
    ('TC# 1234 5678 APPROVAL 9999', None),
])
def test_receipt_transaction_code_is_not_a_payment_cryptogram(text, expected):
    assert extract_receipt_id(text) == expected


@pytest.mark.parametrize('text', [
    'https://example.test/ordersandpurchases',
    'Orders & Purchases | ExampleMart',
    'Receipts available online',
])
def test_page_navigation_is_not_a_receipt_identifier(text):
    assert extract_receipt_id(text) is None


def test_unlabeled_pos_groups_require_date_and_independent_barcode():
    header='Aug 14, 2026 1:20 PM\n4321 206 765432 900004 2'
    barcode='888014321206007654329'
    assert extract_receipt_id(header+'\nTOTAL 18.00\n'+barcode)=='4321-206-765432'
    assert extract_receipt_id(header) is None
    assert extract_receipt_id('4321 206 765432 900004 2\nTOTAL 18.00\n'+barcode) is None
    assert extract_receipt_id(header+'\nTOTAL 18.00\n888014321206007654339') is None
    assert extract_receipt_id(header+'\nReceipt # ABC123\n'+barcode)=='ABC123'


def test_conflicting_barcode_corroborated_pos_headers_abstain():
    text='Aug 14, 2026\n4321 206 765432\nTOTAL 18.00\n888014321206007654329\nAug 15, 2026\n4321 206 765433\nTOTAL 19.00\n888014321206007654339'
    assert extract_receipt_id(text) is None
