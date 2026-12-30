"""Identity model output requires source evidence and rejects contact metadata."""
import pytest
from home_budget_pipeline.receipts.identity_review import valid_output, version


def result(name):
    return {'merchant':name,'store':None,'seller':None,'evidence':['Printed issuer header']}


@pytest.mark.parametrize('name',['Example Mart','A&B Supplies','Example Optical',None])
def test_source_supported_names_and_explicit_unknowns(name):
    assert valid_output(result(name))['merchant']==name


@pytest.mark.parametrize('name',['204-555-1234','https://example.test','Invoice','Winnipeg MB R3X 0N3'])
def test_contact_location_and_document_labels_are_not_names(name):
    with pytest.raises(ValueError):valid_output(result(name))


def test_missing_source_evidence_is_rejected_and_version_is_order_independent():
    output=result('Example Mart');output['evidence']=[]
    with pytest.raises(ValueError):valid_output(output)
    assert version({'a':1,'b':2})==version({'b':2,'a':1})
    assert version({'a':1})!=version({'a':2})
