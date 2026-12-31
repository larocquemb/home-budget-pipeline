"""Category assignment controls shared by receipt and expense detail pages."""
import json
from .render import esc


def category_control(item,categories,form_class='receipt-category-form'):
    item_id=item.get('expense_item_id')
    if not item_id or not categories:return esc(item.get('budget_category'))
    selected=item.get('budget_category')
    previous=item.get('stored_budget_category',selected if selected in categories else None)
    options='<option value="" disabled'+(' selected' if selected not in categories else '')+'>Choose category</option>'
    options+=''.join(f'<option value="{esc(c)}"'+(' selected' if c==selected else '')+f'>{esc(c)}</option>' for c in categories)
    initial=selected if selected in categories else ''
    return (f'<form class="{form_class}" data-item-id="{esc(item_id)}" data-previous-category="{esc(json.dumps(previous))}" data-initial-category="{esc(initial)}">'
        f'<select name="category" required aria-label="Category for {esc(item.get("item_name"))}">{options}</select>'
        '<button type="submit">Set category</button><small class="category-status" role="status"></small></form>')


def category_toolbar(categories=()):
    receipt_category = ''
    if categories:
        options='<option value="" selected disabled>Choose receipt category</option>'
        options+=''.join(f'<option value="{esc(c)}">{esc(c)}</option>' for c in categories)
        receipt_category=('<div class="receipt-category-toolbar"><label>Receipt category '
            f'<select id="receipt-category">{options}</select></label> '
            '<button id="apply-receipt-category" type="button" disabled>Apply to all items</button>'
            '<p>Sets this category on every item in this receipt, including items already categorized.</p></div>')
    return (receipt_category+'<p>Choose categories, then save your changes. Each category applies only to its item.</p>'
            '<button id="save-item-categories" type="button" disabled>Save categories</button> '
            '<span id="category-batch-status" role="status"></span>')


def category_javascript(base_path):
    return r'''
const categoryForms=[...document.querySelectorAll('.receipt-category-form,.category-override-form')];
const categoryBatch=document.getElementById('save-item-categories');
const categoryBatchStatus=document.getElementById('category-batch-status');
const receiptCategory=document.getElementById('receipt-category');
const receiptCategoryApply=document.getElementById('apply-receipt-category');
let categoryBusy=false;
const previousCategory=form=>JSON.parse(form.dataset.previousCategory);
const categoryChanged=form=>form.category.value!=='' && form.category.value!==form.dataset.initialCategory;
function updateCategoryButtons(){
  for(const form of categoryForms)form.querySelector('button').disabled=categoryBusy;
  if(categoryBatch)categoryBatch.disabled=categoryBusy||!categoryForms.some(categoryChanged);
  if(receiptCategory)receiptCategory.disabled=categoryBusy;
  if(receiptCategoryApply)receiptCategoryApply.disabled=categoryBusy||!receiptCategory?.value||!categoryForms.length;
}
async function saveItemCategories(forms){
  if(categoryBusy||!forms.length)return;
  const assignments=forms.map(form=>({expense_item_id:Number(form.dataset.itemId),
    category:form.category.value,expected_category:previousCategory(form)}));
  categoryBusy=true;updateCategoryButtons();
  for(const form of forms){form.category.disabled=true;form.querySelector('[role="status"]').textContent='Saving…';}
  try{
    const response=await fetch(__CATEGORY_URL__,{method:'POST',credentials:'same-origin',
      headers:{'Content-Type':'application/json','X-Ledger-Action':'item-category'},
      body:JSON.stringify({items:assignments})});
    const result=await response.json();if(!response.ok)throw Error(result.detail||'Unable to save categories');
    for(const saved of result.items){
      const form=forms.find(f=>Number(f.dataset.itemId)===saved.expense_item_id);
      form.dataset.previousCategory=JSON.stringify(saved.category);
      form.dataset.initialCategory=saved.category;
      form.querySelector('[role="status"]').textContent='Category set for this item.';
      const group=form.closest('td')?.nextElementSibling;
      if(group)group.textContent=saved.category_group_name||'';
      const source=form.closest('tr')?.querySelector('[data-category-source]');
      if(source)source.textContent='manual';
    }
    if(categoryBatchStatus)categoryBatchStatus.textContent='Saved '+result.affected_items+' item(s).';
    document.dispatchEvent(new Event('receipt-details-changed'));
  }catch(error){
    for(const form of forms)form.querySelector('[role="status"]').textContent=error.message;
    if(categoryBatchStatus)categoryBatchStatus.textContent='Nothing saved. '+error.message;
  }finally{
    for(const form of forms)form.category.disabled=false;
    categoryBusy=false;updateCategoryButtons();
  }
}
for(const form of categoryForms){
  form.category.addEventListener('change',()=>{
    form.querySelector('[role="status"]').textContent=categoryChanged(form)?'Not saved yet.':'';
    updateCategoryButtons();
  });
  form.addEventListener('submit',event=>{event.preventDefault();saveItemCategories([form]);});
}
if(categoryBatch)categoryBatch.addEventListener('click',()=>saveItemCategories(categoryForms.filter(categoryChanged)));
if(receiptCategory)receiptCategory.addEventListener('change',updateCategoryButtons);
if(receiptCategoryApply)receiptCategoryApply.addEventListener('click',()=>{
  if(categoryBusy||!receiptCategory?.value)return;
  for(const form of categoryForms){
    form.category.value=receiptCategory.value;
    form.querySelector('[role="status"]').textContent=categoryChanged(form)?'Not saved yet.':'';
  }
  saveItemCategories(categoryForms);
  updateCategoryButtons();
});
updateCategoryButtons();
'''.replace('__CATEGORY_URL__',json.dumps(base_path+'/api/item-categories/batch'))
