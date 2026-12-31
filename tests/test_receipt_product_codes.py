"""Retailer item identity is separate from description and financial allocation."""
import copy
import pytest
from home_budget_pipeline.receipts.item_codes import item_identity
from home_budget_pipeline.product_enrichment import candidate_evidence, product_query
from home_budget_pipeline.web.queries import LedgerQueryService


@pytest.mark.parametrize('reading,code,label',[
    ('321 5 DOZ EGGS','321','5 DOZ EGGS'),
    ('1234567 VASELINE DSR','1234567','VASELINE DSR'),
    ('001281 1% MILK','001281','1% MILK'),
    ('98765432 CETAPHIL','98765432','CETAPHIL'),
])
def test_costco_prefix_is_a_code_not_part_of_product_name(reading,code,label):
    row={'item_name':reading,'line_total':12.34}
    before=copy.deepcopy(row)
    assert item_identity(row,'Costco')=={'product_code':code,'receipt_item_name':label,'discount_for_product_code':None}
    assert row==before


def test_other_merchant_numeric_names_are_not_reinterpreted():
    assert item_identity({'item_name':'500 ML WATER'},'ExampleMart')['product_code'] is None
    assert item_identity({'item_name':'2 X MILK'},'Costco')['product_code'] is None
    assert item_identity({'item_name':'500 ML WATER'},'Costco')['product_code'] is None


def test_existing_separate_sku_supported():
    assert item_identity({'item_name':'MILK','sku':'12345'},'Costco')['product_code']=='12345'


def test_discount_own_code_and_referenced_product_are_distinct():
    result=item_identity({'item_name':'7654321 TPD/1234567','line_total':-4},'Costco')
    assert result=={'product_code':'7654321','receipt_item_name':'TPD/1234567','discount_for_product_code':'1234567'}
    assert product_query('7654321 TPD/1234567','Costco') is None
    assert product_query('87654321 TPD/1234567','Costco') is None
    evidence=candidate_evidence('87654321 TPD/1234567','costco.ca',
        'Vaseline Item #87654321','https://www.costco.ca/vaseline.product.87654321.html')
    assert evidence['confidence']==0 and evidence['reason']=='discount_adjustment'


def test_matching_searches_code_and_name_together():
    assert product_query('321 5 DOZ EGGS','Costco')=='site:costco.ca "321" 5 DOZ EGGS'
    assert product_query('001281 1% MILK','Costco')=='site:costco.ca "001281" 1% MILK'


def test_matching_code_requires_product_name_and_product_page_evidence():
    url='https://www.costco.ca/lotion.product.100000.html'
    exact=candidate_evidence('1234567 CETAPHIL','costco.ca','Cetaphil Moisturizing Lotion Item #1234567',url)
    assert exact['product_code']=='1234567' and exact['product_code_matched'] is True
    assert exact['confidence']==.95
    unrelated=candidate_evidence('1234567 CETAPHIL','costco.ca','Eggs Item #1234567',url)
    assert unrelated['confidence']<.9
    conflict=candidate_evidence('1234567 CETAPHIL','costco.ca','Cetaphil Lotion Item #7654321',url)
    assert conflict['product_code_conflict'] is True and conflict['confidence']==0
    category=candidate_evidence('1234567 CETAPHIL','costco.ca','Cetaphil Item #1234567','https://www.costco.ca/categories/lotion')
    assert category['confidence']==0


def test_api_adds_separate_identity_without_rewriting_stored_reading():
    stored={'expense_item_id':1,'item_name':'321 5 DOZ EGGS','line_total':19.89}
    class Service(LedgerQueryService):
        def _fetch(self,sql,params=()):
            if 'analytics_expenses a' in sql:return ({'expense_pk':1,'store_name':'Costco'},)
            if 'analytics_expense_items a' in sql:return (stored,)
            return ()
    result=Service().expense_detail(1)
    assert result['items'][0]['product_code']=='321'
    assert result['items'][0]['receipt_item_name']=='5 DOZ EGGS'
    assert result['items'][0]['item_name']==stored['item_name']
    assert 'product_code' not in stored


def test_legacy_electronic_metadata_requires_exact_item_amount_and_unambiguous_code():
    from home_budget_pipeline.receipts.item_codes import matching_item_name
    item={'item_name':'CETAPHIL','line_total':19.99}
    sources=[{'item':'CETAPHIL','amount_cad':19.99,'sku':'0123456'}]
    assert item_identity(item,'Costco',sources)['product_code']=='0123456'
    assert matching_item_name(item,'Costco',sources)=='0123456 CETAPHIL'
    assert item_identity({**item,'line_total':9.99},'Costco',sources)['product_code'] is None
    assert item_identity(item,'Costco',sources+[{**sources[0],'sku':'7654321'}])['product_code'] is None


def test_following_barcode_requires_matching_product_price_and_checksum():
    item={'item_name':'Example Widget','line_total':14.50}
    text='Example Widget CA$14.50\n4006381333931\nTOTAL 14.50\n012345678905'
    assert item_identity(item,'Example retailer',receipt_text=text)['product_code']=='4006381333931'
    for broken in [text.replace('14.50','14.51',1),text.replace('3931','3932'),text.replace('Widget','Other'),text.replace('\n4006','\nTransaction record\n4006')]:
        assert item_identity(item,'Example retailer',receipt_text=broken)['product_code'] is None
    conflict=text+'\nExample Widget 14.50\n012345678905'
    assert item_identity(item,'Example retailer',receipt_text=conflict)['product_code'] is None
    assert item_identity({'item_name':'Total','line_total':14.50},'Example retailer',receipt_text=text)['product_code'] is None


def test_generic_barcode_survives_display_and_uses_bass_pro_product_pages():
    from home_budget_pipeline.product_enrichment import retailer_domain
    code='012345678905'
    assert item_identity({'item_name':code+' Example Widget'},'Example')['product_code']==code
    assert retailer_domain('Bass Pro Shops Outpost')=='basspro.com'
    assert product_query(code+' Example Widget','Bass Pro Shops')=='site:basspro.com "'+code+'"'
    evidence=candidate_evidence(code+' Example Widget','basspro.com','Example Widget SKU: 123456','https://www.basspro.com/p/example-widget')
    assert evidence['confidence']>=.9 and not evidence['product_code_conflict']
    assert candidate_evidence(code+' Example Widget','basspro.com','Example Widget','https://www.basspro.com/l/widgets')['confidence']==0
    conflict=candidate_evidence(code+' Example Widget','basspro.com','Example Widget UPC:4006381333931','https://www.basspro.com/p/example-widget')
    assert conflict['confidence']==0 and conflict['product_code_conflict']


def test_api_recovers_adjacent_barcode_without_renaming_reviewed_item():
    class Service(LedgerQueryService):
        def _fetch(self,sql,params=()):
            if 'analytics_expenses a' in sql:
                return ({'expense_pk':1,'store_name':'Example shop','source_text':'Example Widget 14.50\n4006381333931'},)
            if 'analytics_expense_items a' in sql:
                return ({'expense_item_id':1,'item_name':'Example Widget','line_total':14.50,'budget_category':'Gifts'},)
            return ()
    item=Service().expense_detail(1)['items'][0]
    assert item['product_code']=='4006381333931'
    assert item['item_name']=='Example Widget' and item['budget_category']=='Gifts'


@pytest.mark.parametrize('text', [
    '123-4567-8 Example Widget $12.34',
    '123-4567-8\nExample Widget 12.34',
    '123-4567-8\nExample Widget\n12.34',
    '123-4567-8\nExample Widget\n$\n12.34',
    '123-4567-8\nExample Widget\n分8\n12.34',
])
def test_segmented_stock_columns_require_exact_name_and_printed_price(text):
    from home_budget_pipeline.receipts.item_codes import matching_item_name
    item={'item_name':'Example Widget','line_total':'12.34','budget_category':'Gifts'}
    before=copy.deepcopy(item)
    identity=item_identity(item,'Example shop',receipt_text=text)
    assert identity['product_code']=='123-4567-8'
    assert identity['receipt_item_name']=='Example Widget'
    assert matching_item_name(item,'Example shop',receipt_text=text)=='123-4567-8 Example Widget'
    assert item==before


@pytest.mark.parametrize('text', [
    '123-4567-8\nOther Widget\n12.34',
    '123-4567-8\nExample Widget\n12.35',
    '123-4567-8\nTransaction record\nExample Widget 12.34',
    '123-4567-8\nExample Widget\nTotal\n12.34',
    '123-4567-8 Example Widget 12.34\n987-6543-2 Example Widget 12.34',
    '123-4567-8\nExample Widget\n111-2222-3\n12.34',
    '2026-12-29\nExample Widget\n12.34',
    '204-555-1234\nExample Widget\n12.34',
    'Example Widget 12.34\n123-4567-8',
])
def test_segmented_stock_association_rejects_unmatched_ambiguous_or_footer_numbers(text):
    assert item_identity({'item_name':'Example Widget','line_total':'12.34'},'Example',receipt_text=text)['product_code'] is None


def test_multiple_segmented_products_keep_each_own_code():
    text='123-4567-8\nExample Widget\n$\n12.34\n987-6543-2\nAnother Product\n5.67\nTOTAL\n18.01'
    assert item_identity({'item_name':'Example Widget','line_total':'12.34'},'Example',receipt_text=text)['product_code']=='123-4567-8'
    assert item_identity({'item_name':'Another Product','line_total':'5.67'},'Example',receipt_text=text)['product_code']=='987-6543-2'
    assert item_identity({'item_name':'TOTAL','line_total':'18.01'},'Example',receipt_text=text)['product_code'] is None


def test_segmented_stock_code_is_kept_in_search_and_conflicting_candidate_rejected():
    name='123-4567-8 Example Widget'
    assert product_query(name,'Canadian Tire')=='site:canadiantire.ca "123-4567-8"'
    evidence=candidate_evidence(name,'canadiantire.ca','Example Widget Item #123-4567-8','https://www.canadiantire.ca/en/pdp/example-widget-1234567p.html')
    assert evidence['product_code_matched'] and evidence['confidence']>=.95
    conflict=candidate_evidence(name,'canadiantire.ca','Example Widget SKU:987-6543-2','https://www.canadiantire.ca/en/pdp/example-widget.html')
    assert conflict['product_code_conflict'] and conflict['confidence']==0


@pytest.mark.parametrize('suffix', ['1234567p.html', '1234567p.1234567.html'])
def test_canadian_tire_product_path_correlates_stock_body_with_name_evidence(suffix):
    evidence=candidate_evidence('123-4567-8 EXMPL WDGT','canadiantire.ca','Example Widget',
                                'https://www.canadiantire.ca/en/pdp/example-widget-'+suffix)
    assert evidence['product_code_matched'] and evidence['confidence']>=.95
    unrelated=candidate_evidence('123-4567-8 Other Product','canadiantire.ca','Example Widget',
                                 'https://www.canadiantire.ca/en/pdp/example-widget-'+suffix)
    assert unrelated['confidence']==0


def test_canadian_tire_path_code_conflict_and_query_injection_cannot_match():
    name='123-4567-8 Example Widget'
    conflict=candidate_evidence(name,'canadiantire.ca','Example Widget',
        'https://www.canadiantire.ca/en/pdp/example-widget-9876543p.html?rq=123-4567-8')
    assert conflict['product_code_conflict'] and conflict['confidence']==0
    other=candidate_evidence(name,'walmart.ca','Example Widget',
        'https://www.walmart.ca/en/ip/example-widget-1234567p.html')
    assert not other['product_code_matched']
    query=candidate_evidence(name,'canadiantire.ca','Example Widget',
        'https://www.canadiantire.ca/en/pdp/example-widget.html?rq=123-4567-8')
    assert not query['product_code_matched']


def test_api_recovers_segmented_stock_code_without_changing_item_or_category():
    stored={'expense_item_id':1,'item_name':'Example Widget','line_total':'12.34','budget_category':'Gifts'}
    class Service(LedgerQueryService):
        def _fetch(self,sql,params=()):
            if 'analytics_expenses a' in sql:
                return ({'expense_pk':1,'store_name':'Example shop','source_text':'123-4567-8\nExample Widget\n12.34'},)
            if 'analytics_expense_items a' in sql:return (stored,)
            return ()
    item=Service().expense_detail(1)['items'][0]
    assert item['product_code']=='123-4567-8'
    assert item['item_name']=='Example Widget' and item['budget_category']=='Gifts'
    assert 'product_code' not in stored


def test_stock_code_from_verified_quantity_net_columns_is_separate_from_gtin():
    item={'item_name':'Example Cardigan','line_total':'12.00'}
    text='Item Qty Price Amount\nExample Cardigan\n12345678 1 ea 30.00 12.00\n60% Off -18.00'
    identity=item_identity(item,'Example',receipt_text=text)
    assert identity['product_code']=='12345678' and identity['product_code_kind']=='printed_stock'
    assert item_identity({**item,**identity},'Example')['product_code']=='12345678'
    assert item_identity(item,'Example',receipt_text=text.replace('18.00','17.00'))['product_code'] is None


@pytest.mark.parametrize('reading', ['Example Widget 123456789010','123456789010 Example Widget'])
def test_printed_stock_column_is_price_bound_without_repairing_barcode_digits(reading):
    item={'item_name':reading,'line_total':'5.00'}
    identity=item_identity(item,'Example',receipt_text=reading+' $5.00 E')
    assert identity['product_code']=='123456789010'
    assert identity['product_code_kind']=='printed_stock'
    assert identity['receipt_item_name']=='Example Widget'
    assert item_identity({**item,**identity},'Example')['receipt_item_name']=='Example Widget'
    assert item_identity(item,'Example',receipt_text=reading+' $6.00 E')['product_code'] is None
    assert item['item_name']==reading


def test_valid_trailing_gtin_is_preserved_without_source_text():
    identity=item_identity({'item_name':'Example Widget 4006381333931'},'Example')
    assert identity['product_code']=='4006381333931' and identity['receipt_item_name']=='Example Widget'


@pytest.mark.parametrize('field,code',[('sku','AB-1234'),('asin','B012345678'),('item_code','0012345'),('product_code','P/1234')])
def test_explicit_electronic_codes_work_across_merchants_with_exact_association(field,code):
    item={'item_name':'Example Widget','line_total':'5.00'}
    source={'item_name':'Example Widget','line_total':5,field:code}
    assert item_identity(item,'Example',source_items=[source])['product_code']==code
    assert item_identity({**item,'line_total':6},'Example',source_items=[source])['product_code'] is None
    conflict={**source,field:'OTHER-123'}
    assert item_identity(item,'Example',source_items=[source,conflict])['product_code'] is None
