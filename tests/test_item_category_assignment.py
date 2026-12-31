import pytest
from fastapi import HTTPException
from home_budget_pipeline.web.app import ItemCategoryRequest, api_item_category
from home_budget_pipeline.web.receipt_app import _category_control


def test_item_category_action_is_authenticated_and_explicit():
    class Service:
        def set_item_category(self,item,category,**kwargs):
            assert item==12 and category=='Gifts'
            assert kwargs=={'expected_category':None,'actor_user':'Paul','actor_email':'paul@example.com'}
            return {'affected_items':1}
    request=ItemCategoryRequest(expense_item_id=12,category='Gifts',expected_category=None)
    with pytest.raises(HTTPException) as exc:
        api_item_category(request,x_ledger_action=None,service=Service(),identity={'user':'Paul'})
    assert exc.value.status_code==403
    assert api_item_category(request,x_ledger_action='item-category',service=Service(),identity={'user':'Paul','email':'paul@example.com'})=={'affected_items':1}


def test_receipt_category_button_sets_only_one_item_and_retains_previous_value():
    html=_category_control({'expense_item_id':12,'item_name':'Example','budget_category':'Gifts'},['Gifts','Groceries'])
    assert '>Set category<' in html and 'data-previous-category="&quot;Gifts&quot;"' in html
    assert 'rule' not in html
