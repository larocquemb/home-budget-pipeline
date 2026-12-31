"""Actions control for versioned human receipt review; source flags stay visible."""
import json
from .render import esc


def control(sha,base_path):
    return (f'<section class="card" id="receipt-actions"><h2>Actions</h2>'
        f'<form id="receipt-review" data-receipt="{esc(sha)}">'
        '<label><input type="checkbox" name="approved" disabled> Reviewed and approved</label> '
        '<button type="submit" disabled>Save review status</button>'
        '<p id="receipt-review-status" role="status">Loading review status…</p>'
        '<small>Approval records the current receipt details. Later changes require another review. '
        'Extraction and reconciliation warnings remain visible.</small></form></section>'
        '<script>'+script(base_path)+'</script>')


def script(base_path):
    return r'''
const receiptReviewForm=document.getElementById('receipt-review');
if(receiptReviewForm){
  const checkbox=receiptReviewForm.elements.approved,button=receiptReviewForm.querySelector('button');
  const status=document.getElementById('receipt-review-status');
  const url=__REVIEW_BASE__+'/'+encodeURIComponent(receiptReviewForm.dataset.receipt)+'/review';
  let expectedVersion=null,loadSequence=0;
  async function loadReceiptReview(){
    const sequence=++loadSequence;
    const response=await fetch(url,{credentials:'same-origin'}),data=await response.json();
    if(!response.ok)throw Error(data.detail||'Unable to load review status');
    if(sequence!==loadSequence)return;
    expectedVersion=data.version;checkbox.checked=data.approved;checkbox.disabled=false;button.disabled=false;
    const when=data.reviewed_at?new Date(data.reviewed_at).toLocaleString('en-CA',{timeZone:'America/Winnipeg'}):'';
    status.textContent=data.status==='approved'?'Reviewed and approved by '+data.reviewed_by+' on '+when:
      data.status==='stale'?'Changed since approval by '+data.reviewed_by+' on '+when+'. Review the current details again.':'Not reviewed and approved.';
  }
  function reviewError(error){status.textContent=error.message;button.disabled=false;}
  function unsavedReceiptEdits(){
    for(const form of document.querySelectorAll('.receipt-category-form,.category-override-form')){
      if(form.category.value && form.category.value!==form.dataset.initialCategory)return true;
    }
    const merchant=document.getElementById('edit-merchant');
    if(merchant && merchant.merchant.value!==JSON.parse(merchant.dataset.previousMerchant))return true;
    const allocation=document.getElementById('allocation-correction');
    if(allocation){
      if([...allocation.querySelectorAll('#allocation-rows tr')].some(row=>!row.dataset.item))return true;
      if([...allocation.querySelectorAll('input,textarea')].some(input=>
        input.type==='checkbox'?input.checked!==input.defaultChecked:input.value!==input.defaultValue))return true;
    }
    return false;
  }
  receiptReviewForm.addEventListener('submit',async event=>{
    event.preventDefault();if(!expectedVersion)return;
    if(unsavedReceiptEdits()){status.textContent='Save your receipt edits before saving review status.';return;}
    button.disabled=true;status.textContent='Saving review status…';
    try{
      const response=await fetch(url,{method:'POST',credentials:'same-origin',
        headers:{'Content-Type':'application/json','X-Ledger-Action':'receipt-review'},
        body:JSON.stringify({approved:checkbox.checked,expected_version:expectedVersion})});
      const result=await response.json();if(!response.ok)throw Error(result.detail||'Unable to save review status');
      await loadReceiptReview();
    }catch(error){reviewError(error);}
  });
  document.addEventListener('receipt-details-changed',()=>loadReceiptReview().catch(reviewError));
  loadReceiptReview().catch(reviewError);
}
'''.replace('__REVIEW_BASE__',json.dumps(base_path+'/api/receipts'))
