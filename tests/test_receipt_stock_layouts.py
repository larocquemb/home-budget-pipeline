"""General source associations behind printed product columns and repeated rows."""
from decimal import Decimal
import copy

import pytest
from home_budget_pipeline.receipts import item_evidence, summary_evidence
from home_budget_pipeline.receipts.ingest import extract_items
from home_budget_pipeline.receipts.item_codes import item_identity
from home_budget_pipeline.receipts.header_evidence import resolve as header
from home_budget_pipeline.receipts.quantity_blocks import normalize
from home_budget_pipeline.web.app import _post_ocr_text


def observation(text,engine,pass_id=1):
    return {'run_uuid':'synthetic-run','pass_id':pass_id,'page_number':1,'status':'success','engine':engine,
            'text':text,'quality':{'mean_confidence':99 if engine=='paddle' else 80},
            'provenance':{'lines':[{'text':line,'confidence':99} for line in text.splitlines()]}}


@pytest.mark.parametrize('text', [
    'Example Juice 1.89L 123456789010\n$3.47 D',
    'Example Juice 1.89L 123456789010 $3.47 D',
    'Example Juice 1.89L\n123456789010\n$3.47 D'])
def test_stock_columns_use_the_printed_price_not_embedded_package_size(text):
    derived,details=normalize(text)
    items=extract_items(derived)
    assert len(items)==1 and items[0].line_total==3.47
    assert normalize(derived)[0]==derived
    identity=item_identity({'item_name':items[0].item_name,'line_total':3.47},'Example',receipt_text=text)
    assert identity['product_code']=='123456789010'
    assert identity['receipt_item_name']=='Example Juice 1.89L'


def test_weight_extension_requires_both_printed_extension_and_matching_math():
    text='Fresh Pears\n123456789010\n1.250 kg @ $4.00 /kg\n$5.00 D'
    assert [i.line_total for i in extract_items(text)]==[5.00]
    derived,_=normalize(text.replace('$5.00','$6.00'))
    assert 'Fresh Pears $6.00' not in derived


def test_code_grouping_ignores_ocr_spelling_and_column_noise_but_keeps_different_prices():
    readings=['GLASS CONTATNER 123456789010','GLASS CONTAINER . 123456789010',
              'OTHER PRODUCT 987654321010','SHOP BAG 1234']
    prices=['2.50','2.50','3.00','0.50']
    items=[{'item_name':name,'line_total':price} for name,price in zip(readings,prices)]
    text='\n'.join(f'{name} {price} FP' for name,price in zip(readings,prices))
    evidence={'merchant':'Example','raw_text':text,'raw_payload':{'items':copy.deepcopy(items)}}
    before=copy.deepcopy(items)
    result=_post_ocr_text(evidence,{'items':items})
    assert '[123456789010] GLASS CONTATNER: 5.00 (2 entries combined)' in result
    assert '[1234] SHOP BAG: 0.50' in result
    assert items==before
    items.append({'item_name':readings[0],'line_total':'1.00'})
    evidence['raw_text']+='\n'+readings[0]+' 1.00 FP'
    result=_post_ocr_text(evidence,{'items':items})
    assert '[123456789010] GLASS CONTATNER: 1.00' in result


def test_separate_brand_and_directional_branch_require_two_engines():
    text='Seasonal\nEXAMPLE SHOP\nRIVER-SOUTH\n100 OAK ROAD\nPhone 204-555-0123'
    readings=[observation(text,'tesseract'),observation(text,'paddle',2)]
    result=header(readings)
    assert result['merchant']['value']=='EXAMPLE SHOP'
    assert result['store']['value']=='RIVER-SOUTH'
    assert header(readings[:1])=={}
    assert header([readings[0],observation(text.replace('EXAMPLE SHOP','OTHER SHOP'),'paddle',2)])=={}


def test_register_header_ends_contest_context_and_closing_clock_has_its_own_role():
    text='Contest rules and entry details\nST# 10 OP# 20 TE# 30 TR# 40\nProduct $5.00\nTOTAL $5.00\nTERMINAL ID TEST123\n07/15/26\n09:10:11\nGST/HST 123456789 RT0001\n07/15/26\n09:10:13'
    result=summary_evidence.resolve(text,[observation(text,'tesseract'),observation(text,'paddle',2)])
    assert result['transaction_datetime']['value']=='2026-07-15T09:10:11'
    assert result['transaction_datetime']['status']=='selected'
    contest='Contest rules and entry details\nRespond by\n07/15/26'
    assert 'transaction_datetime' not in summary_evidence.resolve(contest,[observation(contest,'paddle')])


def test_repeated_stock_rows_can_corroborate_quantity_without_assigning_ambiguous_ordinals():
    row='BLUE WIDGET 123456789010'
    selected='\n'.join([row+' $2.00 A']*2)
    clear='\n'.join([row+' $2.00 A']*3)
    damaged='\n'.join([row+' $2.00 A',row+' $?.?? A',row+' $2.00 A'])
    result,_=item_evidence.resolve([selected],[observation(clear,'paddle'),observation(damaged,'tesseract',2)])
    assert len(result)==3 and sum(Decimal(str(i.line_total)) for i in result)==Decimal('6.00')
    fewer='\n'.join([row+' $2.00 A']*2)
    result,_=item_evidence.resolve([selected],[observation(clear,'paddle'),observation(fewer,'tesseract',2)])
    assert len(result)==2


def test_conflicting_printed_stock_numbers_do_not_match_even_with_equal_names_and_prices():
    a={'name':'EXAMPLE WIDGET','amount':Decimal('5.00'),'product_code':'123456789010'}
    b={**a,'product_code':'987654321010'}
    assert item_evidence.contextual_matches([a],[b])=={}


def test_full_repeated_page_body_beyond_sixteen_rows_collapses_once():
    decisions=[]
    for page in [1,2]:
        for index in range(20):
            decisions.append({'page_number':page,'line_number':index+1,'included':True,
                'item_name':f'Synthetic purchase {index}','gross_value':'1.00','value':'1.00',
                'status':'selected','candidates':[]})
    result=item_evidence.collapse_page_overlap(decisions)
    assert len(result)==20 and sum(i.line_total for i in result)==20


def test_complete_independent_originals_remove_a_spliced_unit_price_despite_small_name_variants():
    selected='Example Coffee Grinder $7.50\nBlue\n$7.50\nOther Espresso $2.50'
    first='Example Coffee Grinder $7.50\nBlue\n1 x $7.50\nOther Espresso $2.50\n1 x $2.50'
    second=first.replace('Coffee','Cofee').replace('Espresso','Expresso')
    result,_=item_evidence.resolve([selected],[observation(first,'paddle'),observation(second,'tesseract',2)])
    assert len(result)==2 and sum(i.line_total for i in result)==10
    assert all(i.item_name!='Blue' for i in result)


def test_department_name_stock_price_columns_can_establish_a_short_retailer_sku():
    item={'item_name':'42 - GIFT ITEM 123456','line_total':'9.99'}
    identity=item_identity(item,'Example',receipt_text='42 - GIFT ITEM 123456 $9.99 GP')
    assert identity['product_code']=='123456' and identity['receipt_item_name']=='42 - GIFT ITEM'
    assert item_identity({'item_name':'GIFT ITEM 123456','line_total':'9.99'},'Example',receipt_text='GIFT ITEM 123456 $9.99 GP')['product_code'] is None
