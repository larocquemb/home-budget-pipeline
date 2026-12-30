"""Associate skewed receipt columns using repeated printed unit/extended prices."""
import json
from statistics import median


def align_columns(text, provenance):
    """Return a derived reading and original amount-line associations.

    Three distinct repeated prices establish the slope between two printed
    columns. No subtotal or expected answer participates in selecting a row.
    Original line count and source coordinates remain unchanged.
    """
    from . import ingest as scan
    from .item_evidence import PRICE_ONLY, product_name
    if isinstance(provenance,str):
        provenance=json.loads(provenance)
    lines=text.splitlines()
    bounds={r.get('line_number'):r for r in (provenance or {}).get('lines',[])
            if all(isinstance(r.get(k),(float,int)) for k in ('x','y','width','height'))
            and r['width']>0 and r['height']>0}
    prices={i:scan.parse_money(line) for i,line in enumerate(lines)
            if i+1 in bounds and PRICE_ONLY.fullmatch(line.strip())
            and scan.parse_money(line) is not None}
    def center(i):
        r=bounds[i+1]
        return r['x']+r['width']/2,r['y']+r['height']/2
    slopes=[]
    values=set()
    for i,amount in prices.items():
        for j,other in prices.items():
            if i>=j or amount!=other:
                continue
            x,y=center(i);xx,yy=center(j)
            if abs(xx-x)<3*max(bounds[i+1]['height'],bounds[j+1]['height']):
                continue
            slope=(yy-y)/(xx-x)
            if abs(slope)<=.3:
                slopes.append(slope);values.add(amount)
    if len(values)<3:
        return text,{}
    slope=median(slopes)
    if median(abs(s-slope) for s in slopes)>.02:
        return text,{}
    def vertical(i):
        x,y=center(i)
        return y-slope*x
    proposed={}
    groups={}
    for i,line in enumerate(lines):
        if i+1 not in bounds or scan.parse_money(line) is not None:
            continue
        label=scan.normalize_summary_label(line.strip())
        if not (product_name(label) or scan.TOTAL_WORDS.search(label)):
            continue
        matches=[]
        r=bounds[i+1]
        for j,amount in prices.items():
            q=bounds[j+1]
            if q['x']<r['x']+r['width']-5:
                continue
            distance=abs(vertical(i)-vertical(j))/min(r['height'],q['height'])
            if distance<=.4:
                matches.append((distance,j,amount))
        if not matches:
            continue
        matches.sort()
        if any(amount!=matches[0][2] for _,_,amount in matches):
            continue
        # Prefer the extended-price column when identical unit prices are
        # printed alongside it, retaining both original observations.
        chosen=max(matches,key=lambda m:bounds[m[1]+1]['x'])[1]
        proposed[i]=chosen
        groups[i]=[j for _,j,_ in matches]
    rejected=set()
    for j in {j for group in groups.values() for j in group}:
        targets=[i for i,group in groups.items() if j in group]
        ranked=sorted((abs(vertical(i)-vertical(j))/min(bounds[i+1]['height'],bounds[j+1]['height']),i)
                      for i in targets)
        if len(ranked)>1:
            rejected.update(i for _,i in (ranked if ranked[1][0]-ranked[0][0]<.15 else ranked[1:]))
    associations={}
    consumed=set()
    for i,j in proposed.items():
        if i in rejected:
            continue
        lines[i]+=' '+lines[j]
        associations[i+1]=j+1
        consumed.update(groups[i])
    for j in consumed:
        lines[j]=''
    return '\n'.join(lines),associations
