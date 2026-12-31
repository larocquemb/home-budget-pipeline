"""Bounded numeric stock/name/printed-price columns, including wrapped OCR rows."""
import re
from decimal import Decimal, ROUND_HALF_UP

PRICE = re.compile(r'\s*\$?(-?\d[\d,]*\.\d{2})\s*[/ ]*([A-Z]{0,3})\s*',re.I)
WEIGHT = re.compile(r'(\d+(?:\.\d+)?)\s*(kg|lb)\s*@\s*\$?(\d+\.\d{2})\s*/\s*\2\s*(.*)',re.I)
META = re.compile(r'^(?:sub\s*total|total|tax|gst|pst|rst|hst|qst|payment|visa|mastercard|debit|credit|acct|card|auth|reference|transaction|receipt|invoice|order|ticket|terminal|operator|register|change|balance|amount|tender|member|loyalty|tc\s*#|st\s*#)\b',re.I)


def split_reading(text):
    text=text.rstrip(' .§|,:;_-')
    prefix=re.fullmatch(r'(\d{3,14})\s+(.+)',text)
    if prefix:
        if re.match(r'^(?:g|kg|mg|ml|l|oz|lb|lbs)\b',prefix[2],re.I):return None
        return prefix[1],prefix[2]
    suffix=re.search(r'(?<!\d)(\d{3,14})\s*$',text)
    if suffix:
        name=text[:suffix.start()].rstrip(' .§|,:;_-')
        if name:
            return suffix[1],name
    return None


def rows(text):
    lines=text.splitlines();found=[]
    def product(name):
        return bool(re.search(r'[A-Za-z]{2}',name) and not META.search(name.strip()))
    def price_at(index):
        if index>=len(lines):return None
        price=PRICE.fullmatch(lines[index])
        if price:return price,index
        weight=WEIGHT.fullmatch(lines[index].strip())
        if weight:
            price=PRICE.fullmatch(weight[4]) if weight[4] else (PRICE.fullmatch(lines[index+1]) if index+1<len(lines) else None)
            if price and (Decimal(weight[1])*Decimal(weight[3])).quantize(Decimal('.01'),rounding=ROUND_HALF_UP)==Decimal(price[1].replace(',','')):
                return price,index if weight[4] else index+1
        return None
    for i,line in enumerate(lines):
        if META.search(line.strip()):continue
        inline=re.fullmatch(r'\s*(.+?)\s+\$?(-?\d[\d,]*\.\d{2})\s*[/ ]*([A-Z]{0,3})\s*',line,re.I)
        candidate=split_reading(inline[1]) if inline else None
        if candidate and product(candidate[1]):
            found.append(dict(code=candidate[0],name=candidate[1],reading=inline[1],amount=Decimal(inline[2].replace(',','')),tax=inline[3],currency='$' in line[inline.start(2)-1:inline.end(2)],start=i,end=i,money_line=i+1));continue
        candidate=split_reading(line.strip());start=i;reading=line.strip()
        if not candidate and re.fullmatch(r'\s*\d{5,14}\s*',line) and i and product(lines[i-1]):
            candidate=(line.strip(),lines[i-1].strip());start=i-1;reading=lines[i-1].strip()
        if candidate and product(candidate[1]):
            priced=price_at(i+1)
            if priced:
                price,end=priced
                found.append(dict(code=candidate[0],name=candidate[1],reading=reading,amount=Decimal(price[1].replace(',','')),tax=price[2],currency='$' in price[0],start=start,end=end,money_line=end+1))
    long_codes={r['code'] for r in found if len(r['code'])>=8}
    return [r for r in found if len(r['code'])>=8 or (r['tax'] and
        (len(long_codes)>=2 or re.match(r'^\d{1,3}\s*-\s*[A-Za-z]',r['name'])))]


def normalize(lines):
    result=list(lines);details={};occupied=set()
    for row in rows('\n'.join(lines)):
        if any(i in occupied for i in range(row['start'],row['end']+1)):continue
        if row['start']==row['end']:
            details[row['start']+1]={'money_line_number':row['money_line'],'kind':'printed_stock_column','product_code':row['code']}
            continue
        for i in range(row['start'],row['end']+1):result[i]='';occupied.add(i)
        currency='$' if row['currency'] else ''
        result[row['start']]=f"{row['reading']} {currency}{row['amount']:.2f} {row['tax']}".strip()
        details[row['start']+1]={'money_line_number':row['money_line'],'kind':'printed_stock_column','product_code':row['code']}
    return result,details
