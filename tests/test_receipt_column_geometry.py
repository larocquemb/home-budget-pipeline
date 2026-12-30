"""Skewed columns retain original evidence and require independent support."""
from home_budget_pipeline.receipts.column_geometry import align_columns
from home_budget_pipeline.receipts.item_evidence import resolve, rows


def skewed_observation():
    entries=[]
    # The right column sorts before its description on a slanted scan. Equal
    # unit/extended prices, rather than a subtotal, establish the slope.
    for name,price,height in [('First Soap','4.20',100),('Second Balm','6.30',140),('Third Brush','8.40',180)]:
        entries.extend([(price,400,height-40,40),(name,0,height,140),
                        (price+' GP',200,height-20,70)])
    entries.extend([('18.90',400,180,40),('SUBTOTAL',0,220,140),
                    ('0.95',400,220,40),('GST',0,260,140),
                    ('19.85',400,260,40),('TOTAL',0,300,140)])
    # Centers are on y = baseline - .1*x, including varying text widths.
    lines=[]
    for i,(text,x,y,width) in enumerate(entries,1):
        lines.append(dict(line_number=i,text=text,x=x,y=y-.1*width/2,width=width,height=20,confidence=99))
    return dict(text='\n'.join(e[0] for e in entries),engine='layout-engine',
                pass_id=1,page_number=1,run_uuid='synthetic',status='success',provenance={'lines':lines})


def test_skewed_pairs_keep_amount_line_numbers_and_original_text():
    p=skewed_observation()
    original=p['text']
    text,mapping=align_columns(original,p['provenance'])
    assert mapping=={2:1,5:4,8:7,11:10,13:12,15:14}
    assert len(text.splitlines())==len(original.splitlines())
    assert p['text']==original
    assert [(r['name'],float(r['amount']),r['money_line_number']) for r in rows(original,provenance=p['provenance'])]==[
        ('First Soap',4.2,1),('Second Balm',6.3,4),('Third Brush',8.4,7)]


def test_missing_or_insufficient_geometry_does_not_guess_a_slope():
    p=skewed_observation()
    assert align_columns(p['text'],None)==(p['text'],{})
    partial='\n'.join(p['text'].splitlines()[:6])
    assert align_columns(partial,p['provenance'])==(partial,{})


def test_conflicting_amount_in_same_spatial_row_is_not_selected():
    p=skewed_observation()
    p['text']+='\n9.99'
    p['provenance']['lines'].append(dict(line_number=16,x=450,y=50,width=40,height=20))
    assert 2 not in align_columns(p['text'],p['provenance'])[1]


def test_spatial_header_retains_observed_taxes_with_independent_corroboration():
    from types import SimpleNamespace
    from home_budget_pipeline.receipts.financial_header import apply, tax_components_for
    p=skewed_observation()
    other={**p,'engine':'other-engine','pass_id':2,
           'text':'SUBTOTAL 18.90\nGST 0.95','provenance':{}}
    receipt=SimpleNamespace(subtotal=None,tax=None,total=None,text='',field_decisions={})
    apply(receipt,[p,other])
    assert (receipt.subtotal,receipt.tax,receipt.total)==(18.9,.95,19.85)
    assert tax_components_for(receipt)=={'gst':.95}


def test_unit_prices_can_corroborate_equal_spatial_totals_but_never_supply_totals():
    p=skewed_observation()
    other=dict(text='First Soap 4.20 GP 94.20\nSecond Balm 6.30 GP 96.30\nThird Brush 8.40 GP 98.40',
               engine='other-engine',pass_id=2,page_number=1,run_uuid='synthetic',status='success')
    items,decisions=resolve(['Third Brush 18.90'],[p,other])
    assert [i.line_total for i in items]==[4.2,6.3,8.4]
    assert all(d['base_source']['engine']=='layout-engine' for d in decisions)
    # Without layout evidence, unit prices cannot replace extended amounts.
    items,_=resolve(['First Soap 94.20\nSecond Balm 96.30\nThird Brush 98.40'],[other])
    assert [i.line_total for i in items]==[94.2,96.3,98.4]
