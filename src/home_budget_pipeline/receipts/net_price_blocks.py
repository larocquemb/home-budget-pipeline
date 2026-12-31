"""Read printed net amounts without subtracting their discount breakdown twice."""
import re
from decimal import Decimal

MONEY=r'\$?\d+[.,]\d{2}'
ROW=re.compile(r'\s*(?P<stock>\d{5,14})\s+(?P<quantity>\d+|[Il])\s*ea\s+(?P<unit>'+MONEY+r')\s+(?P<net>'+MONEY+r')\s*',re.I)


def normalize(lines):
    result=list(lines);details={}
    if not any(re.search(r'\bQty\b.*\bPrice\b.*\bAmount\b',line,re.I) for line in lines):
        return result,details
    def money(value):return Decimal(value.replace('$','').replace(',','.'))
    for i,line in enumerate(lines):
        match=ROW.fullmatch(line)
        if not match or not i:continue
        name=lines[i-1].strip()
        if len(re.findall(r'[A-Za-z]{2,}',name))<2 or re.search(r'\d+[.,]\d{2}|\b(?:total|tax|loyalty|discount|off)\b',name,re.I):continue
        qty=int(match['quantity']) if match['quantity'].isdigit() else 1
        unit,net=money(match['unit']),money(match['net'])
        discounts=[]
        for j in range(i+1,min(i+5,len(lines))):
            adjustment=re.search(r'[-~]\s*('+MONEY+r')\s*$',lines[j])
            if adjustment and re.search(r'\b(?:off|discount|loyalty|coupon)\b',lines[j],re.I):
                discounts.append((j,money(adjustment[1])))
            elif lines[j].strip():break
        if qty<=0 or qty*unit-sum((amount for _,amount in discounts),Decimal(0))!=net:continue
        result[i-1]=name+f' {net:.2f}';result[i]=''
        for j,_ in discounts:result[j]=''
        details[i]={'money_line_number':i+1,'kind':'printed_net_price','quantity':str(qty),'unit_price':str(unit),'product_code':match['stock']}
    return result,details
