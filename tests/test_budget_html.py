from home_budget_pipeline.web.budget_html import budget_amount


def test_budget_amount_keeps_original_price_separate_and_marks_proportional_basis():
    item={'line_total':'10.00','budget_total':'11.20','budget_allocation_basis':'proportional_receipt_tax'}
    assert budget_amount(item)=='$11.20<br><small>Proportional tax/adjustments</small>'
    assert item['line_total']=='10.00'


def test_unresolved_budget_amount_never_claims_to_include_unallocated_tax():
    item={'line_total':'10.00','budget_total':'10.00','budget_allocation_requires_review':True}
    assert 'Allocation needs review' in budget_amount(item)
    assert 'Proportional' not in budget_amount(item)
