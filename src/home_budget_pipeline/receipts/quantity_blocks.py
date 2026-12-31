"""Associate printed quantity extensions with their bounded product groups."""
from decimal import Decimal
import re


AMOUNT = r'-?\$?\s*\d+[.,]\d{2}'
PRICE = re.compile(AMOUNT+r'\s*[A-Z]{0,3}', re.I)
CODE = re.compile(r'^\s*(?:\((\d+)\))?\s*(\d{5,14})\s*(.*)$')
QUANTITY = re.compile(r'^(\d+)\s*@\s*\$?(\d+[.,]\d{2})(?:[^\d\n$-]{0,20}|\s+88)?(?:\s*('+AMOUNT+r'))?\s*$', re.I)
TAX = re.compile(r'[A-Z]{1,3}')


def normalize(text):
    """Keep original row numbers; never choose values using a receipt subtotal.

    Group allocation requires explicit per-product quantities, a matching total
    quantity and a printed extension equal to quantity times unit price. All
    source rows remain available in the original OCR artifact.
    """
    from .net_price_blocks import normalize as normalize_net_prices
    from .stock_blocks import normalize as normalize_stock_blocks
    from .stock_columns import normalize as normalize_stock_columns
    from .merchant_profiles import normalize as normalize_profile
    text, profile = normalize_profile(text)
    lines,details=normalize_net_prices(text.split('\n'))
    if profile:
        for rewrite in profile['rewrites']:
            details.setdefault(rewrite['start_line'], {
                'money_line_number': rewrite['end_line'], 'kind': 'literal',
                'layout_rule': rewrite['rule'], 'layout_profile': profile['value'],
            })
    lines,stock_details=normalize_stock_blocks(lines);details.update(stock_details)
    lines,column_details=normalize_stock_columns(lines);details.update(column_details);original=list(lines)
    def money(value):
        return Decimal(re.sub(r'[^\d.,-]','',value).replace(',','.'))
    def header(index):
        match=CODE.fullmatch(original[index].strip().lstrip(".'‘’ ;:|"))
        if not match or re.search(AMOUNT,match[3]):return None
        name=match[3].strip();end=index
        if not name and index+1<len(original):
            name=original[index+1].strip();end=index+1
        if not re.search(r'[A-Za-z]{2}',name) or TAX.fullmatch(name) or CODE.fullmatch(name):return None
        return dict(line=index,end=end,count=int(match[1]) if match[1] else None,
                    name=match[2]+' '+name)
    def extension(index,inline=None):
        if inline:return money(inline),index
        for j in range(index+1,min(index+4,len(original))):
            row=original[j].strip()
            if PRICE.fullmatch(row):return money(re.sub(r'\s*[A-Z]{1,3}$','',row)),j
            if row and not TAX.fullmatch(row):break
        return None,None
    occupied=set()
    for start in range(len(original)):
        if start in occupied:continue
        first=header(start)
        if not first:continue
        group=[first];cursor=first['end']+1
        while cursor<min(start+24,len(original)):
            row=original[cursor].strip();next_header=header(cursor)
            if next_header:
                group.append(next_header);cursor=next_header['end']+1;continue
            quantity=QUANTITY.fullmatch(row)
            if quantity:
                count=int(quantity[1]);unit=money(quantity[2]);total,end=extension(cursor,quantity[3])
                if total is None or count<=0 or unit*count!=total:break
                if len(group)>1 and (any(g['count'] is None for g in group)
                                      or sum(g['count'] for g in group)!=count):break
                if len(group)==1 and group[0]['count'] not in (None,count):break
                for k in range(start,end+1):lines[k]='';occupied.add(k)
                for g in group:
                    value=total if len(group)==1 else unit*g['count']
                    lines[g['line']]=g['name']+f' {value:.2f}'
                    details[g['line']+1]={'money_line_number':end+1,'kind':'printed_quantity_extension' if len(group)==1 else 'printed_group_quantity_allocation',
                                         'quantity':str(g['count'] or count),'unit_price':str(unit)}
                break
            if (not row or TAX.fullmatch(row) or re.match(r'^\$?\d+[.,]\d{2}\s+[l1I][mn][t1]\b',row,re.I)):
                cursor+=1;continue
            break
    # Retain an independently printed product code when OCR splits its name
    # and amount onto subsequent rows. Do not cross unit offers or quantities.
    for i in range(len(original)):
        if i in occupied:continue
        item=header(i)
        if not item:continue
        for j in range(item['end']+1,min(item['end']+4,len(original))):
            row=original[j].strip()
            if PRICE.fullmatch(row):
                lines[i]=item['name']+' '+row
                for k in range(i+1,j+1):lines[k]='';occupied.add(k)
                details[i+1]={'money_line_number':j+1,'kind':'literal'};break
            if row and not TAX.fullmatch(row):break
    # Fees and signed adjustments may have their amount separated by a tax
    # marker or unit-fee detail. A unit rate alone never supplies an extension.
    for i,line in enumerate(original):
        if i in occupied or not re.fullmatch(r'(?:RECYCLING\s+FEE|(?:P[HM]\s+)?BOGO\s+SET\s+PRICE)',line.strip().rstrip(' .:;'),re.I):continue
        for j in range(i+1,min(i+5,len(original))):
            row=original[j].strip()
            unit_prefix=re.match(r'^\d+\s*[@a0]\s*[$g]?\s*\d+[., ]\d{2}',row,re.I)
            fee_detail=re.search(r'('+AMOUNT+r')\s*$',row,re.I) if unit_prefix else None
            if fee_detail and fee_detail.start()<unit_prefix.end():fee_detail=None
            if fee_detail:
                lines[i]=line+' '+fee_detail[1]
                for k in range(i+1,j+1):lines[k]=''
                details[i+1]={'money_line_number':j+1,'kind':'literal'};break
            if PRICE.fullmatch(row):
                lines[i]=line+' '+row
                for k in range(i+1,j+1):lines[k]=''
                details[i+1]={'money_line_number':j+1,'kind':'literal'};break
            if row and not (TAX.fullmatch(row) or re.fullmatch(r'\d+\s*[@a0]\s*\$?\d+[.,]\d{2}(?:\s+[A-Z]{1,3})?',row,re.I)):break
    return '\n'.join(lines),details
