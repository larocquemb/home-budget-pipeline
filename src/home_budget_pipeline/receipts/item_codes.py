"""Interpret retailer item codes while retaining the original receipt reading."""
import re
from decimal import Decimal, InvalidOperation

SEGMENTED_STOCK_CODE = r'\d{3}-\d{4}-\d'


def segmented_product_code(item, receipt_text):
    """Read a stock column only beside an exact product name and price.

    OCR may retain a row inline or split stock/name/currency/amount into
    successive lines. Never cross another product or a transaction/footer row.
    Conflicting codes for an otherwise identical product remain unresolved.
    """
    from .stock_blocks import normalize

    name = ' '.join(str(item.get('item_name') or '').casefold().split())
    try:
        amount = Decimal(str(item.get('line_total')))
    except InvalidOperation:
        return None
    lines, _ = normalize((receipt_text or '').splitlines())
    lines = [line.strip() for line in lines if line.strip()]
    codes = set()
    for index, line in enumerate(lines):
        stock = re.fullmatch(r'(' + SEGMENTED_STOCK_CODE + r')(?:\s+(.+))?', line)
        if not stock:
            continue
        product = stock[2]
        if product is None and index + 1 < len(lines):
            product = lines[index + 1]
            if index + 2 < len(lines) and re.fullmatch(r'\$?\s*\d[\d,]*\.\d{2}', lines[index + 2]):
                product += ' ' + lines[index + 2]
        match = re.fullmatch(r'(.+?)\s+\$?(-?\d[\d,]*\.\d{2})\s*[A-Z]?', product or '', re.I)
        if (match and not re.match(r'^(?:sub\s*total|total|tax|payment|balance)\b', match[1], re.I)
                and ' '.join(match[1].casefold().split()) == name
                and Decimal(match[2].replace(',', '')) == amount):
            codes.add(stock[1])
    return codes.pop() if len(codes) == 1 else None


def valid_gtin(code):
    """Recognize complete printed EAN/UPC/GTIN values, retaining leading zeros."""
    if not isinstance(code, str) or not re.fullmatch(r'(?:\d{8}|\d{12,14})', code) or len(set(code)) == 1:
        return False
    total = sum(int(digit) * (3 if index % 2 == 0 else 1)
                for index, digit in enumerate(reversed(code[:-1])))
    return (total + int(code[-1])) % 10 == 0


def adjacent_product_code(item, receipt_text):
    """Associate only a following barcode with an exact product/price row.

    Different barcodes for the same name/amount are ambiguous. Never search a
    footer for a nearby number or infer a missing check digit.
    """
    name = ' '.join(str(item.get('item_name') or '').casefold().split())
    try:
        amount = Decimal(str(item.get('line_total')))
    except InvalidOperation:
        return None
    lines = [line.strip() for line in (receipt_text or '').splitlines() if line.strip()]
    codes = set()
    for line, following in zip(lines, lines[1:]):
        if re.match(r'^(?:sub\s*total|total|tax|gst|pst|payment|balance|transaction|receipt|auth|terminal|tender)\b', line, re.I):
            continue
        match = re.fullmatch(r'(.+?)\s+(?:(?:CA|CAD|CAS)\$?)?\$?(-?\d[\d,]*\.\d{2})\s*[A-Z]?', line, re.I)
        if (match and ' '.join(match[1].casefold().split()) == name
                and Decimal(match[2].replace(',', '')) == amount and valid_gtin(following)):
            codes.add(following)
    return codes.pop() if len(codes) == 1 else None


def item_identity(item, merchant, source_items=(), receipt_text=None):
    original = str(item.get('item_name') or '')
    result = {'product_code': None, 'receipt_item_name': original,
              'discount_for_product_code': None}
    stock_prefix = re.fullmatch(r'\s*(' + SEGMENTED_STOCK_CODE + r')\s+(\S.*)', original)
    if stock_prefix and re.search(r'[A-Za-z]{2}', stock_prefix[2]):
        return {**result, 'product_code': stock_prefix[1], 'receipt_item_name': stock_prefix[2]}
    prefix = re.fullmatch(r'\s*(\d{8,14})\s+(\S.*)', original)
    if prefix and valid_gtin(prefix[1]) and not (len(prefix[1]) == 8 and re.search(r'\bcostco\b', merchant or '', re.I)):
        return {**result, 'product_code': prefix[1], 'receipt_item_name': prefix[2]}
    code = item.get('product_code')
    if valid_gtin(code) or (isinstance(code, str) and re.fullmatch(SEGMENTED_STOCK_CODE, code)):
        return {**result, 'product_code': code}
    stock = segmented_product_code(item, receipt_text)
    if stock:
        return {**result, 'product_code': stock}
    adjacent = adjacent_product_code(item, receipt_text)
    if adjacent:
        return {**result, 'product_code': adjacent}
    # Costco warehouse item numbers are separate from quantities/package sizes.
    # This layout rule applies to all its receipts, never an individual SKU.
    if not re.search(r'\bcostco\b', merchant or '', re.I):
        return result
    match = re.fullmatch(r'\s*(\d{3,8})\s+(\S.*)', original)
    if match and not re.match(r'^(?:g|kg|mg|ml|l|oz|lb|lbs)\b', match[2], re.I):
        result.update(product_code=match[1], receipt_item_name=match[2])
    else:
        code = item.get('product_code') or item.get('sku')
        if isinstance(code, str) and re.fullmatch(r'\d{3,8}', code):
            result['product_code'] = code
    if not result['product_code']:
        codes = set()
        for source in source_items or ():
            if not isinstance(source, dict) or source.get('item') != original:
                continue
            try:
                if Decimal(str(source.get('amount_cad'))) != Decimal(str(item.get('line_total'))):
                    continue
            except InvalidOperation:
                continue
            code = str(source.get('sku') or '')
            if re.fullmatch(r'\d{3,8}', code):
                codes.add(code)
        if len(codes) == 1:
            result['product_code'] = codes.pop()
    discount = re.fullmatch(r'TPD\s*/\s*(\d{3,8})', result['receipt_item_name'], re.I)
    if discount:
        result['discount_for_product_code'] = discount[1]
    return result


def matching_item_name(item, merchant, source_items=(), receipt_text=None):
    identity = item_identity(item, merchant, source_items, receipt_text)
    if identity['product_code']:
        return identity['product_code'] + ' ' + identity['receipt_item_name']
    return str(item.get('item_name') or '')
