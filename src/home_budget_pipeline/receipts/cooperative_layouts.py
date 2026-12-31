"""Literal fuel/shop columns and food-store sections used by co-operative POS."""
from decimal import Decimal, ROUND_HALF_UP
import re

MONEY = r'-?\$?\s*\d[\d,]*\.\d{2}-?'
PRICE = re.compile(rf'^\s*(.*?)\s+({MONEY})\s*([A-Z]{{0,3}})\s*$', re.I)
TABLE = re.compile(r'^\s*qty\s+name\s+price\s+total\s*$', re.I)
PUMP = re.compile(r'^\s*pump\s+lit(?:er|re)s\s+price\s*/\s*l\s*$', re.I)
ROW = re.compile(rf'^\s*(\d+)\s+(.+?[A-Za-z].*?)\s+\$\s*(\d+\.\d{{2,3}})\s+(?:[$¢]\s*)?(-?\d[\d,]*\.\d{{2}}-?)\s*([A-Z]{{0,3}})\s*$', re.I)
FUEL = re.compile(r'^(?:regular|premium|diesel|unleaded)(?:\s+(?:gasoline|fuel))?$', re.I)
WEIGHT = re.compile(rf'^\s*(\d+\.\d+)\s*(kg|lb)\s*@\s*\$?(\d+\s*\.\s*\d{{2}})\s*/\s*\2\s+({MONEY})\s*([A-Z]{{0,3}})\s*$', re.I)
OFFER = re.compile(rf'^\s*(\d+)\s*@\s*(\d+)\s*for\s*\$?(\d+\s*\.\s*\d{{2}})\s+({MONEY})\s*([A-Z]{{0,3}})\s*$', re.I)
TRANSACTION = re.compile(r'^[-_\s]*transaction\s+record[-_\s]*$', re.I)
META = re.compile(r'^(?:qty|pump|litres?|liters?|price|product|sub\s*total|total|member|cash|payment|card|acct|reference|auth|receipt|gst|pst|tax|advertised|special)\b', re.I)


def amount(text):
    value = re.sub(r'[\s$,]', '', text)
    return -Decimal(value[:-1]) if value.endswith('-') else Decimal(value)


def analyze(lines, end, rewrite):
    """Recognize printed variants and retain arithmetic disagreements for review."""
    signatures, unresolved, checks = [], [], []
    variant = None
    transaction = next((i for i, line in enumerate(lines[:end]) if TRANSACTION.fullmatch(line)), end)
    end = min(end, transaction)
    table = next((i for i,line in enumerate(lines[:end]) if TABLE.fullmatch(line)), None)

    def check(line, quantity, unit, extension, rule):
        valid = (quantity*unit).quantize(Decimal('.01'),rounding=ROUND_HALF_UP) == extension
        checks.append({'line':line+1,'quantity':str(quantity),'unit_price':str(unit),
                       'printed_total':str(extension),'status':'matched' if valid else 'conflict'})
        if not valid:
            unresolved.append({'line':line+1,'rule':rule})
        return valid

    if table is not None:
        variant = 'quantity-unit-total'
        for i in range(table+1,end):
            row = ROW.fullmatch(lines[i])
            if not row or META.match(row[2]):
                continue
            count,name,unit,extension,tax = row.groups()
            signatures.append(i+1)
            unit,extension = Decimal(unit),amount(extension)
            if FUEL.fullmatch(name):
                # Fuel's Qty column counts fills, not litres. Use the literal
                # extension and validate a separately printed volume if present.
                following = lines[i+1:min(i+5,end)]
                volume = next((m for line in following if (m := re.fullmatch(
                    r'\s*lit(?:er|re)s\s*:\s*(\d+\s*[.,]\s*\d{3})\s*',line,re.I))),None)
                if volume:
                    quantity=Decimal(re.sub(r'\s','',volume[1]).replace(',','.'))
                    check(i,quantity,unit,extension,'fuel-volume-extension')
                rewrite(i,i,f'{name} {extension:.2f} {tax}'.strip(),'printed-fuel-extension')
            elif check(i,Decimal(count),unit,extension,'quantity-unit-extension'):
                rewrite(i,i,f'{name} {extension:.2f} {tax}'.strip(),'printed-shop-extension')
    elif any(PUMP.fullmatch(line) for line in lines[:end]):
        variant = 'pump-product-amount'
        pump = next(i for i,line in enumerate(lines[:end]) if PUMP.fullmatch(line))
        volume = re.fullmatch(r'\s*\d+\s+(\d+\.\d{3})\s+\$?(\d+\s*\.\s*\d{3})\s*',lines[pump+1]) if pump+1<end else None
        product = next((i for i in range(pump+2,end) if re.fullmatch(r'\s*product\s+amount\s*',lines[i],re.I)),None)
        row = PRICE.fullmatch(lines[product+1]) if product is not None and product+1<end else None
        if volume and row and FUEL.fullmatch(row[1]):
            signatures.append(product+2)
            check(product+1,Decimal(volume[1]),amount(volume[2]),amount(row[2]),'fuel-volume-extension')
    elif (any(re.fullmatch(r'\s*cash\s+sale\s*',line,re.I) for line in lines[:end])
          and any(re.match(r'\s*member\s*#\s*:',line,re.I) for line in lines[:end])):
        variant = 'food-store'
        for i,line in enumerate(lines[:end]):
            if PRICE.fullmatch(line) and not META.match(line):
                signatures.append(i+1)
            if not i:
                continue
            name=lines[i-1].strip()
            if (not re.search(r'[A-Za-z]{2}',name) or META.match(name)
                    or PRICE.fullmatch(name)):
                continue
            weighted,offer=WEIGHT.fullmatch(line),OFFER.fullmatch(line)
            if weighted:
                quantity,unit=Decimal(weighted[1]),amount(weighted[3])
                extension=amount(weighted[4])
                if check(i,quantity,unit,extension,'weight-unit-extension'):
                    signatures.append(i)
                    rewrite(i-1,i,f'{name} {extension:.2f} {weighted[5]}'.strip(),'printed-weight-extension')
            elif offer and int(offer[2])>0:
                quantity,unit=Decimal(offer[1]),amount(offer[3])/Decimal(offer[2])
                extension=amount(offer[4])
                if check(i,quantity,unit,extension,'offer-unit-extension'):
                    signatures.append(i)
                    rewrite(i-1,i,f'{name} {extension:.2f} {offer[5]}'.strip(),'printed-offer-extension')
    return {'signatures':signatures,'unresolved':unresolved,'quantity_checks':checks,
            'variant':variant,'item_table_end_line':end+1}
