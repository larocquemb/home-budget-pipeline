"""Optional printed store contact and tax registration evidence."""
import re
from collections import defaultdict

PHONE = re.compile(r'(?<!\d)(?:\+?1[ .-]?)?\(?([2-9]\d{2})\)?[ .-]+([2-9]\d{2})[ .-]+(\d{4})(?!\d)')
LOCAL_PHONE = re.compile(r'(?:\s*(?:phone|telephone|tel)\s*[:#]?\s*)?([2-9]\d{2})-(\d{4})',re.I)
COMPACT_PHONE = re.compile(r'(?:\s*(?:phone|telephone|tel)\s*[:#]?\s*)?(?:1)?([2-9]\d{2})([2-9]\d{2})(\d{4})',re.I)
RT = re.compile(r'(?<!\d)(\d{3}[ -]?\d{3}[ -]?\d{3})\s*[- ]?RT\s*(\d{4})(?!\d)', re.I)
GST_NUMBER = re.compile(r'^\s*(?:GST(?:\s*/\s*HST)?|HST)\s*(?:REG(?:ISTRATION)?\.?\s*)?(?:#|NO\.?|NUMBER|:)\s*:?\s*(\d{3}[ -]?\d{3}[ -]?\d{3})\s*$', re.I)


def phone_evidence(text, observations=()):
    from .ingest import _store_header_lines, _looks_like_tesseract_tsv, _store_street_line
    candidates=[]
    readings=[(text,{'kind':'selected_text'})]
    for p in observations or ():
        if p.get('page_number')!=1 or p.get('status') not in (None,'success'):
            continue
        reading=p.get('text') or p.get('extracted_text') or ''
        if reading and not _looks_like_tesseract_tsv(reading):
            readings.append((reading,{k:p.get(k) for k in ('run_uuid','pass_id','page_number','engine')}))
    support=defaultdict(set)
    for reading,source in readings:
        header=_store_header_lines(reading)
        for number,line in enumerate(header,1):
            if re.search(r'\b(?:fax|customer|member|loyalty|order|invoice)\b',line,re.I):
                continue
            for match in PHONE.finditer(line):
                manager_suffix = match.start()==0 and re.fullmatch(r'\s*[,;]?\s*(?:mgr\.?|manager)\s*:.*',line[match.end():],re.I)
                if not (PHONE.fullmatch(line.strip()) or re.match(r'^(?:phone|telephone|tel)\b',line,re.I) or manager_suffix):
                    continue
                value='-'.join(match.groups())
                candidates.append({'value':value,'source':{**source,'line_number':number}})
                if source.get('run_uuid') and source.get('engine'):
                    support[(source['run_uuid'],source['page_number'],value)].add(source['engine'])
            local=LOCAL_PHONE.fullmatch(line.strip())
            if local and (re.match(r'^(?:phone|telephone|tel)\b',line,re.I) or any(_store_street_line(row) for row in header[:number-1])):
                value='-'.join(local.groups())
                candidates.append({'value':value,'source':{**source,'line_number':number}})
                if source.get('run_uuid') and source.get('engine'):
                    support[(source['run_uuid'],source['page_number'],value)].add(source['engine'])
            compact=COMPACT_PHONE.fullmatch(line.strip())
            if compact and (re.match(r'^(?:phone|telephone|tel)\b',line,re.I) or any(_store_street_line(row) for row in header[max(0,number-4):number-1])):
                value='-'.join(compact.groups())
                candidates.append({'value':value,'source':{**source,'line_number':number}})
                if source.get('run_uuid') and source.get('engine'):
                    support[(source['run_uuid'],source['page_number'],value)].add(source['engine'])
    values={c['value'] for c in candidates}
    corroborated={value for (_,_,value),engines in support.items() if len(engines)>=2}
    value=next(iter(values)) if len(values)==1 else next(iter(corroborated)) if len(corroborated)==1 else None
    full={value for value in values if len(value)==12}
    if len(full)==1 and all(value==next(iter(full)) or len(value)==8 and next(iter(full)).endswith(value) for value in values):
        value=next(iter(full))
    return {'policy':'printed-header-phone-v2','value':value,
            'status':'selected' if value is not None or not values else 'conflict',
            'reason':'independent_engines_agree' if len(values)>1 and value else 'unambiguous_printed_phone' if value else 'missing_or_conflicting_phone',
            'candidates':candidates}


def registration_evidence(text, observations=()):
    """Keep printed GST/HST numbers, without inventing an unprinted RT suffix."""
    from .ingest import _store_header_readings
    candidates=[]
    support=defaultdict(set)
    for observation in (None, *(observations or ())):
        if observation is not None and not isinstance(observation,dict):
            continue
        source=({'kind':'selected_text'} if observation is None else
                {k:observation.get(k) for k in ('run_uuid','pass_id','page_number','engine')})
        readings=(_store_header_readings(text, ()) if observation is None else
                  _store_header_readings('', (observation,)))
        for reading in readings:
            for number,line in enumerate(reading.splitlines(),1):
                values_on_line = [re.sub(r'\D','',match[1])+'RT'+match[2] for match in RT.finditer(line)]
                labelled = GST_NUMBER.fullmatch(line)
                if labelled:
                    values_on_line.append(re.sub(r'\D','',labelled[1]))
                for value in values_on_line:
                    candidates.append({'value':value,'source':{**source,'line_number':number}})
                    if source.get('run_uuid') and source.get('engine'):
                        support[(source['run_uuid'],value)].add(source['engine'])
    values={c['value'] for c in candidates}
    corroborated={value for (_,value),engines in support.items() if len(engines)>=2}
    value=(next(iter(values)) if len(values)==1 else
           next(iter(corroborated)) if len(corroborated)==1 else None)
    full={value for value in values if len(value)>9}
    compatible=len(full)==1 and all(value in {next(iter(full)),next(iter(full))[:9]} for value in values)
    if compatible:
        value=next(iter(full))
    return {'policy':'printed-tax-registration-v2','value':value,
            'status':'selected' if value is not None or not values else 'conflict',
            'reason':'compatible_printed_registration' if compatible and len(values)>1 else
                     'independent_engines_agree' if value and len(values)>1 else
                     'unambiguous_printed_registration' if value else 'missing_or_conflicting_registration',
            'candidates':candidates}


def extract_store_contact(text, *, observations=()):
    return {'store_phone': phone_evidence(text,observations)['value'],
            'tax_registration_number': registration_evidence(text,observations)['value']}
