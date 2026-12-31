from home_budget_pipeline.receipts.item_order import source_order


def test_restored_first_product_uses_source_order_without_changing_item_identity():
    old={'id':5,'item_name':'Second product','line_total':'2.50','budget_category':'Gifts'}
    restored={'id':99,'item_name':'First product','line_total':'7.25'}
    sources=[{'item_name':'First product','line_total':7.25},{'item_name':'Second product','line_total':2.50}]
    assert source_order([old,restored],sources)==[restored,old]
    assert old['id']==5 and old['budget_category']=='Gifts'


def test_partial_or_changed_source_associations_keep_current_order():
    items=[{'id':1,'item_name':'Same','line_total':5},{'id':2,'item_name':'Same','line_total':5}]
    assert source_order(items,[{'item_name':'Same','line_total':5}]) is items
    assert source_order(items,[{'item_name':'Other','line_total':5}]) is items
    assert source_order(items,[{'item_name':'Same','line_total':5}]*2)==items
