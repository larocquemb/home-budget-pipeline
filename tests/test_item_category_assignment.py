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


def test_receipt_category_chooser_requires_an_explicit_all_item_action():
    from home_budget_pipeline.web.item_categories import category_toolbar
    html=category_toolbar(['Gifts','Groceries'])
    assert 'Receipt category' in html
    assert '<option value="" selected disabled>Choose receipt category</option>' in html
    assert 'id="apply-receipt-category" type="button" disabled>Apply to all items' in html
    assert 'including items already categorized' in html
    assert 'id="receipt-category"' not in category_toolbar()


def test_displayed_automatic_category_is_not_an_unsaved_edit_on_initial_load():
    from home_budget_pipeline.web.item_categories import category_control
    html=category_control({'expense_item_id':12,'item_name':'Example','budget_category':'Groceries',
                           'stored_budget_category':None},['Gifts','Groceries'])
    assert 'data-initial-category="Groceries"' in html
    assert 'data-previous-category="null"' in html
