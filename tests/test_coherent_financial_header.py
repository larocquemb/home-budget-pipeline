"""Printed financial headers outrank inferred balancing values."""
from types import SimpleNamespace
import pytest
from home_budget_pipeline.receipts import ingest
from home_budget_pipeline.receipts.financial_header import apply


def observation(text,engine,number):
    return dict(text=text,engine=engine,pass_id=number,page_number=2,run_uuid='synthetic',status='success')


def test_printed_tax_is_not_increased_to_hide_a_subtotal_mismatch():
    assert ingest.extract_totals('SUBTOTAL 81.00\nGST 1.20\nTOTAL 91.20')==(81.00,1.20,91.20)


@pytest.mark.parametrize('tax',['5% CST $1.20','5% CST\n$1.20'])
def test_percentage_header_with_ocr_tax_label_confusion_keeps_printed_amount(tax):
    assert ingest.extract_totals('SUBTOTAL $90.00\n'+tax+'\nTOTAL $91.20',infer_tax=False)==(90.,1.20,91.20)


def test_coherent_original_header_supported_by_two_engines_replaces_bad_summary():
    r=SimpleNamespace(subtotal=890.,tax=1.2,total=91.20,field_decisions={})
    good='SUBTOTAL\n90.00\n5% CST\n1.20\nTOTAL\n91.20'
    apply(r,[observation(good,'paddle',1),observation(good,'tesseract',2)])
    assert (r.subtotal,r.tax,r.total)==(90.,1.20,91.20)
    assert r.field_decisions['financial_header']['status']=='selected'


def test_incoherent_or_competing_headers_are_not_solved_by_choosing_a_target_total():
    r=SimpleNamespace(subtotal=81.,tax=1.2,total=91.20,field_decisions={})
    bad='SUBTOTAL 81.00\nGST 1.20\nTOTAL 91.20'
    apply(r,[observation(bad,'paddle',1),observation(bad,'tesseract',2)])
    assert r.subtotal==81. and not r.field_decisions
    a='SUBTOTAL 90.00\nGST 1.20\nTOTAL 91.20'
    b='SUBTOTAL 91.00\nGST 1.20\nTOTAL 92.20'
    apply(r,[observation(t,e,i) for i,(t,e) in enumerate([(a,'paddle'),(a,'tesseract'),(b,'paddle'),(b,'tesseract')])])
    assert r.subtotal==81. and not r.field_decisions


def test_original_split_tax_header_with_independent_endpoints_retains_components():
    from home_budget_pipeline.receipts.financial_header import tax_components_for
    good='SUBTOIAL\n$51.00\n5% G81\n$1.25\n7% PS1\n$0.75\nTOTAL\n$53.00'
    partial='SUBTOTAL $51.00\nUnreadable tax\nMasterCard TENDER $53.00'
    r=SimpleNamespace(subtotal=51.,tax=None,total=83.,text=partial,field_decisions={})
    apply(r,[observation(good,'engine-a',1),observation(partial,'engine-b',2)])
    assert (r.subtotal,r.tax,r.total)==(51.,2.,53.)
    assert tax_components_for(r)=={'gst':1.25,'pst':.75}


@pytest.mark.parametrize('other,engine',[
    ('SUBTOTAL $51.00\nMasterCard TENDER $54.00','engine-b'),
    ('SUBTOTAL $51.00\nMasterCard TENDER $53.00','engine-a'),
])
def test_partial_header_does_not_invent_tax_or_count_repeated_engine(other,engine):
    r=SimpleNamespace(subtotal=51.,tax=None,total=83.,field_decisions={})
    good='SUBTOTAL $51.00\nGST $2.00\nTOTAL $53.00'
    apply(r,[observation(good,'engine-a',1),observation(other,engine,2)])
    assert r.total==83. and not r.field_decisions


def test_ocr_summary_label_does_not_become_a_product_or_rewrite_product_names():
    text='Soup $4.20\nSUBTON AL $4.20\n5% G81 $0.21\nTOTAL $4.41'
    assert [(i.item_name,i.line_total) for i in ingest.extract_items(text)]==[('Soup',4.2)]
    assert ingest.extract_totals(text,infer_tax=False)==(4.2,.21,4.41)
    assert ingest.normalize_summary_label('Subtotal Crackers $4.20')=='Subtotal Crackers $4.20'


def test_partial_independent_subtotal_and_tax_corroborate_printed_header():
    r=SimpleNamespace(subtotal=1.,tax=99.,total=None,field_decisions={})
    complete='SUBTOTAL 40.00\nGST 2.00\nTOTAL 42.00'
    partial='SUBTOTAL 40.00\nGST 2.00'
    apply(r,[observation(complete,'one',1),observation(partial,'two',2)])
    assert (r.subtotal,r.tax,r.total)==(40.,2.,42.)


def test_one_matching_field_cannot_corroborate_a_financial_header():
    r=SimpleNamespace(subtotal=1.,tax=99.,total=None,field_decisions={})
    apply(r,[observation('SUBTOTAL 40.00\nGST 2.00\nTOTAL 42.00','one',1),
             observation('SUBTOTAL 40.00','two',2)])
    assert r.total is None
