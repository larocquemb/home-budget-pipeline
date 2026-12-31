"""Explicit receipt/item enrichment without navigating away from unsaved edits."""
import json


def script(base_path):
    return r'''
const enrichButtons=[...document.querySelectorAll('.enrich-button')];
const enrichStatus=document.getElementById('receipt-enrichment-status');
async function pollEnrichment(button,url){
  const response=await fetch(url,{credentials:'same-origin'});const result=await response.json();
  if(!response.ok)throw Error(result.detail||'Unable to read enrichment progress');
  if(result.status==='queued'||result.status==='running'){
    enrichStatus.textContent='Enriching items…';setTimeout(()=>pollEnrichment(button,url).catch(finishEnrichmentError),2000);return;
  }
  for(const item of result.updates||[]){
    const row=document.querySelector('[data-expense-item-id="'+item.expense_item_id+'"]');if(!row)continue;
    row.querySelector('[data-product-description]').innerHTML=item.description_html||'Awaiting product identification';
    row.querySelector('[data-item-reading]').innerHTML=item.reading_html;
    row.querySelector('.enrichment-result').innerHTML=item.enrichment_html;
  }
  const stats=result.result?.stats||{};
  document.dispatchEvent(new Event('receipt-details-changed'));
  enrichStatus.textContent=result.status==='failed'?'Enrichment failed. You can retry.':
    'Finished: '+(stats.accepted||0)+' accepted, '+(stats.review||0)+' need review.';
  delete button.dataset.requestId;for(const b of enrichButtons)b.disabled=false;
}
function finishEnrichmentError(error){enrichStatus.textContent=error.message;for(const b of enrichButtons)b.disabled=false;}
for(const button of enrichButtons)button.addEventListener('click',async()=>{
  for(const b of enrichButtons)b.disabled=true;enrichStatus.textContent='Queuing enrichment…';
  button.dataset.requestId ||= crypto.randomUUID();
  const url=__ENRICHMENT_BASE__+'/'+encodeURIComponent(button.dataset.receipt)+'/enrichment';
  try{
    const response=await fetch(url,{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-Ledger-Action':'receipt-enrichment'},
      body:JSON.stringify({request_id:button.dataset.requestId,item_ids:button.dataset.itemId?[Number(button.dataset.itemId)]:null})});
    const result=await response.json();if(!response.ok)throw Error(result.detail||'Unable to queue enrichment');
    await pollEnrichment(button,url+'/'+encodeURIComponent(result.request_id));
  }catch(error){finishEnrichmentError(error);}
});
'''.replace('__ENRICHMENT_BASE__',json.dumps(base_path+'/api/receipts'))
