"""Corroborate coherent printed financial headers across original OCR engines."""
import json
from collections import defaultdict
from decimal import Decimal

from . import ingest

POLICY = 'coherent-printed-header-v4'


def apply(receipt, observations):
    candidates=[]
    support=defaultdict(set)
    summary_support=defaultdict(set)
    for p in observations:
        text=p.get('text') or p.get('extracted_text') or ''
        if (p.get('status') not in (None,'success') or ingest._looks_like_tesseract_tsv(text)
                or not p.get('run_uuid') or p.get('page_number') is None):
            continue
        from .column_geometry import align_columns
        text,associations=align_columns(text,p.get('provenance'))
        subtotal,tax,total=ingest.extract_totals(text,infer_tax=False)
        if all(v is None for v in (subtotal,tax,total)):
            continue
        values=tuple(Decimal(str(v)) if v is not None else None for v in (subtotal,tax,total))
        coherent=all(v is not None for v in values) and abs(values[0]+values[1]-values[2])<=Decimal('.01')
        candidate={'value':json.dumps(dict(zip(('subtotal','tax','total'),map(str,values)))),
                   'tax_components':ingest.extract_tax_components(text),
                   'geometry_associations':associations,
                   'coherent':coherent,'source':{k:p.get(k) for k in
                    ('run_uuid','pass_id','page_number','engine','variant')}}
        candidates.append(candidate)
        if (subtotal is not None and tax is None and total is not None and p.get('engine')
                and ingest.receipt_summary_total(text)==total):
            summary_support[(p['run_uuid'],p['page_number'],values)].add(p['engine'])
        if coherent and p.get('engine'):
            support[(p['run_uuid'],p['page_number'],values)].add(p['engine'])
    supported={values for (_,_,values),engines in support.items() if len(engines)>=2}
    # A split-column engine can read both printed taxes while a second engine
    # reads only subtotal and tender. Corroborate those endpoints independently,
    # then retain the observed tax sum; never invent tax from their difference.
    endpoints=defaultdict(set)
    for candidate in candidates:
        source=candidate['source']
        values=json.loads(candidate['value'])
        if source.get('engine'):
            endpoints[(source['run_uuid'],source['page_number'],
                       values['subtotal'],values['total'])].add(source['engine'])
    for candidate in candidates:
        source=candidate['source']
        values=json.loads(candidate['value'])
        if (candidate['coherent'] and len(endpoints[(source['run_uuid'],source['page_number'],
                values['subtotal'],values['total'])])>=2):
            supported.add(tuple(Decimal(values[k]) for k in ('subtotal','tax','total')))
        # Two independently read financial fields can corroborate a complete
        # coherent printed header even when the other engine loses its total.
        for other in candidates:
            second=other['source']
            if (not candidate['coherent'] or not second.get('engine')
                    or second['engine']==source.get('engine')
                    or any(second[k]!=source[k] for k in ('run_uuid','page_number'))):
                continue
            observed=json.loads(other['value'])
            if sum(values[k]!='None' and values[k]==observed[k]
                   for k in ('subtotal','tax','total'))>=2:
                supported.add(tuple(Decimal(values[k]) for k in ('subtotal','tax','total')))
    summaries={values for (_,_,values),engines in summary_support.items() if len(engines)>=2}
    if not supported and len(summaries)==1:
        values=next(iter(summaries))
        receipt.subtotal=float(values[0]);receipt.tax=None;receipt.total=float(values[2])
        receipt.field_decisions['financial_header']={'policy':POLICY,'status':'selected',
            'value':json.dumps(dict(zip(('subtotal','tax','total'),map(str,values)))),
            'reason':'independent_receipt_summary_with_unprinted_tax_breakdown','candidates':candidates}
        return
    if len(supported)!=1:
        return
    values=next(iter(supported))
    receipt.subtotal,receipt.tax,receipt.total=map(float,values)
    receipt.field_decisions['financial_header']={
        'policy':POLICY,'status':'selected','value':json.dumps(dict(zip(
            ('subtotal','tax','total'),map(str,values)))),
        'reason':'coherent_printed_header_agrees_across_engines','candidates':candidates}


def tax_components_for(receipt):
    """Keep named printed taxes from the selected original header at persistence."""
    decision=receipt.field_decisions.get('financial_header',{})
    components={json.dumps(c['tax_components'],sort_keys=True)
                for c in decision.get('candidates',[])
                if decision.get('status')=='selected' and c.get('value')==decision.get('value')
                and c.get('tax_components')
                and abs(sum(c['tax_components'].values())-(receipt.tax or 0))<=.01}
    if len(components)==1:
        return json.loads(next(iter(components)))
    return ingest.extract_tax_components(receipt.text)
