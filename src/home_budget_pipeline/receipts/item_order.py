"""Use complete source associations for display, preserving canonical item IDs."""
from collections import defaultdict,deque
from decimal import Decimal,InvalidOperation


def source_order(items,source_items):
    def key(name,amount):
        try:return str(name or ''),Decimal(str(amount))
        except InvalidOperation:return None
    available=defaultdict(deque)
    for item in items:
        available[key(item.get('item_name'),item.get('line_total'))].append(item)
    ordered=[]
    for source in source_items or ():
        if not isinstance(source,dict):return items
        match=key(source.get('item_name') or source.get('item'),source.get('line_total',source.get('amount_cad')))
        if match is None or not available[match]:return items
        ordered.append(available[match].popleft())
    return ordered if len(ordered)==len(items) else items
