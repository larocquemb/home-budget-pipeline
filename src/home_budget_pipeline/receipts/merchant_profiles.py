"""Versioned, source-bound retail layouts; never supply missing field values.

A brand in the header and a supported item-table signature are both required.
All rewrites retain line positions and literal printed prices. Original OCR is
kept by the caller; these are parsing views, not corrections to source evidence.
"""
from dataclasses import dataclass
from decimal import Decimal
import re

POLICY = 'merchant-layout-profiles-v1'
MONEY = r'-?\$?\d[\d,]*\.\d{2}-?'
PRICE = re.compile(rf'^\s*({MONEY})\s*([A-Z]{{0,3}})\s*$', re.I)
PRICED = re.compile(rf'^\s*(.*?)\s+({MONEY})\s*([A-Z]{{0,3}})\s*$', re.I)
BOUNDARY = re.compile(r'^\s*(?:sub\s*total|total|tax\s+summary)\b', re.I)
DEPARTMENT = re.compile(r'^(?:GROCERY|PRODUCE|DELI|BAKERY|BULK|MEAT|SEAFOOD|DAIRY|FROZEN)\s*$', re.I)
SEGMENTED = re.compile(r'^\s*(\d{3}-\d{4}-\d)\s*$')
WAREHOUSE = re.compile(r'^\s*(\d{3,8})\s+(.+?[A-Za-z].*)$')
COUPON = re.compile(r'^\s*(\d{8,12})\s*/\s*(\d{3,8})\s*$')
META = re.compile(r'^(?:sub\s*total|total|tax|payment|card|member|terminal|receipt|invoice|order|auth|reference|gst|pst|hst|rst)\b', re.I)


@dataclass(frozen=True)
class Profile:
    key: str
    header: str
    layout: str
    version: int = 1


PROFILES = (
    Profile('walmart', r'(?:walmart(?:\s+(?:supercentre|supercenter|canada))?(?:\s*#\s*\d+)?|(?:https?://)?(?:www\.)?(?:survey\.)?walmart\.ca/?)', 'suffix-stock'),
    Profile('sobeys', r'sobey[\'’]?s(?:\s+[A-Za-z][A-Za-z\'’.-]*){0,4}', 'departments'),
    Profile('canadian-tire', r'canadian\s+tire(?:\s*#?\s*\d+)?', 'segmented-stock'),
    Profile('costco', r'costco(?:\s+(?:e?wholesale))?', 'warehouse-stock'),
    Profile('shoppers-drug-mart', r'shopper[\'’]?s(?:\s+drug\s+mart)?', 'checkout-prices'),
    Profile('clearview-coop', r'clearview\s+co[\s-]?op', 'cooperative-pos'),
)


def _amount(value):
    value = value.replace('$', '').replace(',', '')
    return -Decimal(value[:-1]) if value.endswith('-') else Decimal(value)


def _header(lines):
    matches = {}
    # Footer brand advertising never activates a profile. Stop before products.
    for number, line in enumerate(lines[:40]):
        if BOUNDARY.match(line) or PRICED.fullmatch(line):
            break
        clean = line.strip(' \t\"\'“”‘’~_=|.,:;-')
        for profile in PROFILES:
            if re.fullmatch(profile.header, clean, re.I):
                matches.setdefault(profile.key, (profile, []))[1].append(number + 1)
    return next(iter(matches.values())) if len(matches) == 1 else None


def normalize(text):
    """Return a layout parsing view plus auditable selection, or generic fallback."""
    lines = (text or '').splitlines()
    selected = _header(lines)
    if not selected:
        return text, None
    profile, header_lines = selected
    end = next((i for i, line in enumerate(lines) if BOUNDARY.match(line)), len(lines))
    body = lines[:end]
    result = list(lines)
    signatures, rewrites, unresolved = [], [], []
    layout_details = {}

    def rewrite(start, stop, replacement, rule):
        result[start] = replacement
        for index in range(start + 1, stop + 1):
            result[index] = ''
        rewrites.append({'rule': rule, 'start_line': start + 1, 'end_line': stop + 1})

    if profile.layout == 'cooperative-pos':
        from .cooperative_layouts import analyze
        details = analyze(lines,end,rewrite)
        signatures,unresolved = details.pop('signatures'),details.pop('unresolved')
        layout_details = details
    elif profile.layout == 'suffix-stock':
        from .stock_columns import rows
        signatures = [row['start']+1 for row in rows('\n'.join(body)) if len(row['code']) >= 8]
    elif profile.layout == 'departments':
        for i, line in enumerate(body[:-1]):
            if DEPARTMENT.fullmatch(line.strip()) and any(PRICED.fullmatch(row) for row in body[i+1:i+5]):
                signatures.append(i + 1)
    elif profile.layout == 'segmented-stock':
        for i, line in enumerate(body):
            stock = SEGMENTED.fullmatch(line)
            if not stock or i + 2 >= end:
                continue
            name = body[i+1].strip().rstrip('$').strip()
            price = PRICE.fullmatch(body[i+2])
            if (not price or not re.search(r'[A-Za-z]{2}', name)
                    or META.match(name) or PRICED.fullmatch(name)):
                continue
            signatures.append(i + 1)
            rewrite(i, i+2, f'{stock[1]} {name} {price[1]} {price[2]}'.strip(), 'segmented-stock-price')
    elif profile.layout == 'warehouse-stock':
        seen = set()
        for i, line in enumerate(body):
            product = WAREHOUSE.fullmatch(line)
            if product and not META.match(product[2]):
                if PRICED.fullmatch(line) or (i+1 < end and PRICE.fullmatch(body[i+1])):
                    seen.add(product[1])
                    signatures.append(i + 1)
            coupon = COUPON.fullmatch(line)
            if not coupon:
                continue
            price = PRICE.fullmatch(body[i+1]) if i+1 < end else None
            if coupon[2] in seen and price and _amount(price[1]) < 0:
                rewrite(i, i+1, f'TPD/{coupon[2]} {price[1]} {price[2]}'.strip(), 'referenced-stock-discount')
            else:
                unresolved.append({'rule': 'referenced-stock-discount', 'line': i+1})
    elif profile.layout == 'checkout-prices':
        echoed = re.compile(rf'^\s*(.+?[A-Za-z].*?)\s+({MONEY})\s+([A-Z]{{1,3}})\s+({MONEY})\s*$', re.I)
        for i, line in enumerate(body):
            match = echoed.fullmatch(line)
            if match and _amount(match[2]) == _amount(match[4]) and not META.match(match[1]):
                signatures.append(i+1)
                rewrite(i, i, f'{match[1]} {match[4]} {match[3]}', 'equal-unit-and-line-price')
            elif PRICED.fullmatch(line) and not META.match(line):
                signatures.append(i+1)
            elif (i+1 < end and PRICE.fullmatch(body[i+1])
                  and len(re.findall(r'[A-Za-z]{2,}', line)) >= 2 and not META.match(line)):
                signatures.append(i+1)
    if not signatures:
        return text, None
    decision = {
        'policy': POLICY, 'status': 'selected',
        'value': f'{profile.key}/v{profile.version}/{profile.layout}',
        'candidates': [{'profile': profile.key, 'version': profile.version,
                        'layout': profile.layout, 'header_lines': header_lines,
                        'signature_lines': signatures}],
        'rewrites': rewrites, 'unresolved': unresolved,
        **layout_details,
    }
    return '\n'.join(result), decision


def record(receipt):
    """Record the applied layout without changing receipt fields or acceptance."""
    _, decision = normalize(receipt.text)
    if decision:
        receipt.field_decisions['layout_profile'] = decision
