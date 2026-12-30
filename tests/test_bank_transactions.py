from decimal import Decimal
import pytest

from home_budget_pipeline.transactions.cibc import parse_cibc
from home_budget_pipeline.transactions.workflows import normalize_allocations


def csv_row(day='2026-03-12', description='Market, Main', debit='12.34', credit='', card='1234********5678'):
    return f'{day},"{description}",{debit},{credit},{card}\r\n'.encode()


def test_cibc_headerless_first_row_bom_quotes_and_signed_credits():
    rows = parse_cibc(b'\xef\xbb\xbf' + csv_row() + csv_row(debit='', credit='8.12', description='REFUND'), 'Card account')
    assert len(rows) == 2
    assert rows[0].description == 'Market, Main'
    assert rows[0].amount == Decimal('12.34')
    assert rows[1].amount == Decimal('-8.12')
    assert rows[1].kind == 'credit'
    assert rows[0].raw[4] == '1234********5678'


def test_overlap_fingerprints_preserve_identical_occurrences_and_card_identity():
    a = parse_cibc(csv_row()*2 + csv_row(card='1234********9012'), 'Card account')
    b = parse_cibc(csv_row(card='1234********9012') + csv_row()*2, 'Card account')
    assert len({r.fingerprint for r in a}) == 3
    assert {r.fingerprint for r in a} == {r.fingerprint for r in b}
    assert parse_cibc(csv_row(), 'different account')[0].fingerprint != a[0].fingerprint


@pytest.mark.parametrize('data', [b'', b'Date,Description,Debit,Credit,Card\n', csv_row(day='2026-02-30'),
    csv_row(debit='NaN'), csv_row(debit='-1.00'), csv_row(debit='1.001'),
    csv_row(debit='0.00'), csv_row(debit='1.00',credit='1.00'),
    csv_row(debit='',credit=''), csv_row(card='1234567890123456'), csv_row(description='')])
def test_cibc_rejects_invalid_rows_without_partial_import(data):
    with pytest.raises(ValueError):
        parse_cibc(data, 'Card account')


def test_payment_is_separate_from_refund():
    row = parse_cibc(csv_row(description='PAYMENT THANK YOU', debit='',credit='75.00'), 'Card account')[0]
    assert row.kind == 'payment'


def test_full_account_number_is_not_an_allowed_account_reference():
    with pytest.raises(ValueError,match='full account number'):
        parse_cibc(csv_row(),'1234567890123456')


def test_accounting_connection_never_falls_back_to_receipt_database(monkeypatch):
    from home_budget_pipeline.transactions.database import connect
    monkeypatch.delenv('ACCOUNTING_DATABASE_URL',raising=False)
    with pytest.raises(ValueError,match='required'):
        connect()
    monkeypatch.setenv('DATABASE_URL','postgresql://user:password@example.invalid/receipts')
    monkeypatch.setenv('ACCOUNTING_DATABASE_URL','postgresql://user:password@example.invalid/receipts')
    with pytest.raises(ValueError,match='separate databases'):
        connect()


def test_deposit_export_uses_account_identifier_without_inventing_a_payment_card():
    data=b'2026-03-12,WITHDRAWAL,25.00,\n2026-03-13,DEPOSIT,,40.00\n'
    rows=parse_cibc(data,'Example chequing x1234',account_type='chequing',account_last4='1234')
    assert [(r.amount,r.kind,r.card_last4) for r in rows]==[(Decimal('25.00'),'withdrawal',None),(Decimal('-40.00'),'deposit',None)]
    assert len(rows[0].raw)==4
    other=parse_cibc(data,'Example savings x5678',account_type='savings',account_last4='5678')
    assert rows[0].fingerprint!=other[0].fingerprint
    with pytest.raises(ValueError,match='account-last4'):
        parse_cibc(data,'Example chequing',account_type='chequing')


def test_long_bank_references_are_redacted_in_parsed_fields():
    data=b'2026-03-12,TRANSFER TO 123456789012,25.00,\n'
    row=parse_cibc(data,'Example chequing x1234',account_type='chequing',account_last4='1234')[0]
    assert row.description=='TRANSFER TO ****9012'
    assert '123456789012' not in str(row)


def test_import_audit_identity_defaults_from_configuration_or_os_user(monkeypatch):
    from home_budget_pipeline.cli import build_parser
    from home_budget_pipeline.transactions import commands
    monkeypatch.setenv('LEDGER_ACTOR','Configured reviewer')
    args=build_parser().parse_args(['transactions','import-tree','/private/raw','--apply'])
    assert args.actor=='Configured reviewer'
    monkeypatch.delenv('LEDGER_ACTOR')
    monkeypatch.setattr(commands.getpass,'getuser',lambda:'local-operator')
    args=build_parser().parse_args(['transactions','import-tree','/private/raw','--apply'])
    assert args.actor=='local-operator'
    args=build_parser().parse_args(['transactions','import-tree','/private/raw','--apply','--actor','Explicit reviewer'])
    assert args.actor=='Explicit reviewer'


@pytest.mark.parametrize('failure', [KeyError('unmapped UID'), OSError('identity unavailable')])
def test_unmapped_container_user_does_not_break_receipt_cli(monkeypatch, failure):
    from home_budget_pipeline.cli import build_parser
    from home_budget_pipeline.transactions import commands
    monkeypatch.delenv('LEDGER_ACTOR', raising=False)
    def missing_user():
        raise failure
    monkeypatch.setattr(commands.getpass, 'getuser', missing_user)
    parser = build_parser()
    args = parser.parse_args(['receipts', 'publish', '/data/receipts/raw/scanned'])
    assert args.receipt_command == 'publish'
    args = parser.parse_args(['transactions', 'import-tree', '/private/raw', '--apply'])
    assert args.actor is None  # Never invent an audit actor for the container.
    args = parser.parse_args(['transactions', 'import-tree', '/private/raw', '--apply', '--actor', 'Operator'])
    assert args.actor == 'Operator'


def test_balanced_split_and_refund_use_decimal_cents():
    rows = normalize_allocations([{'amount':'0.10','category':'Food'}, {'amount':'0.20','category':'Home','expense_pk':5}], Decimal('.30'))
    assert sum(r['amount'] for r in rows) == Decimal('.30')
    assert normalize_allocations([{'amount':'-5.25','category':'Refund'}], Decimal('-5.25'))[0]['amount'] == Decimal('-5.25')


@pytest.mark.parametrize('rows', [[], [{'amount':'1.00','category':'Food'}],
    [{'amount':'-2.00','category':'Food'}], [{'amount':'2.001','category':'Food'}],
    [{'amount':'NaN','category':'Food'}], [{'amount':'2.00','category':''}],
    [{'amount':'2.00','category':'Food','expense_pk':True}],
    [{'amount':'2.00','category':'Food','extra':'ignored?'}]])
def test_split_rejects_unbalanced_or_invalid_values(rows):
    with pytest.raises(ValueError):
        normalize_allocations(rows, Decimal('2.00'))
