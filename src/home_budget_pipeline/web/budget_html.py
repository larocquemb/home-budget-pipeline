"""Show paid-cost budget allocations separately from original receipt prices."""
from .render import money


def budget_amount(item):
    value = item.get('budget_total', item.get('line_total'))
    result = money(value) if value is not None else '—'
    if item.get('budget_allocation_requires_review'):
        result += '<br><small>Allocation needs review</small>'
    elif item.get('budget_allocation_basis') == 'proportional_receipt_tax':
        result += '<br><small>Proportional tax/adjustments</small>'
    return result


def explanation():
    return ('<p>Budget amounts include allocated receipt tax and adjustments. '
            'Shares are proportional where item-level detail is unavailable; '
            'original receipt amounts are shown separately. Unresolved allocations need review.</p>')
