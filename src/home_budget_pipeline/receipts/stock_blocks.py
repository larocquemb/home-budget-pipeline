"""Conservative stock/name/damaged-currency/amount column associations."""
import re


def normalize(lines):
    result=list(lines);details={}
    for i in range(len(lines)-3):
        if not re.fullmatch(r'\s*\d{3}-\d{4}-\d\s*',lines[i]):continue
        name,noise,amount=(line.strip() for line in lines[i+1:i+4])
        if (len(re.findall(r'[A-Za-z]{2,}',name))<2 or re.search(r'\d+[.,]\d{2}|\b(?:total|tax|payment)\b',name,re.I)
                or not 0<len(noise)<=3 or re.search(r'[A-Za-z]',noise) or noise.isdigit()
                or not (noise in {'$','€','£','¥'} or re.search(r'[^\x00-\x7f]',noise))
                or not re.fullmatch(r'\$?\s*\d[\d,]*\.\d{2}',amount)):
            continue
        result[i+1]=name+' '+amount;result[i+2]=result[i+3]=''
        details[i+2]={'money_line_number':i+4,'kind':'literal'}
    return result,details
