// Business lists (ADR-095): one-click periods and choosing several values of one condition.
(()=>{'use strict';
desk.ready(root=>desk.all(root,'[data-list-form]').forEach(form=>{
form.querySelectorAll('[data-from]').forEach(button=>button.addEventListener('click',()=>{
  form.elements.from.value=button.dataset.from;form.elements.to.value=button.dataset.to;form.requestSubmit();
}));
// Without a script every condition is a plain list with one value.
form.querySelectorAll('select[data-several]').forEach(select=>{
  const box=document.createElement('details'),head=document.createElement('summary'),list=document.createElement('div');
  const options=Array.from(select.options),all=options[0].textContent;
  box.className='several';list.className='several-list';
  const show=()=>{
    const chosen=Array.from(list.querySelectorAll('input:checked'),x=>x.parentElement.textContent.trim());
    head.textContent=chosen.length>1?`${chosen[0]} 외 ${chosen.length-1}`:chosen[0]||all;head.setAttribute('aria-label',`${select.getAttribute('aria-label')}: ${chosen.join(', ')||all}`);
  };
  options.slice(1).forEach(option=>{
    const label=document.createElement('label'),input=document.createElement('input');
    input.type='checkbox';input.name=select.name;input.value=option.value;input.checked=option.defaultSelected;
    label.append(input,' '+option.textContent);list.append(label);
  });
  list.addEventListener('change',show);box.append(head,list);select.replaceWith(box);show();
  box.addEventListener('keydown',event=>{if(event.key==='Escape'&&box.open){box.open=false;head.focus();event.stopPropagation();}});
  document.addEventListener('click',event=>{if(!box.contains(event.target))box.open=false;});
});
const more=form.querySelector('.more-conditions');
if(more){
  more.addEventListener('keydown',event=>{if(event.key==='Escape'&&more.open){more.open=false;more.querySelector('summary').focus();}});
  document.addEventListener('click',event=>{if(!more.contains(event.target))more.open=false;});
  form.addEventListener('invalid',()=>{more.open=true;},true);
}
// Empty conditions stay out of the address.
form.addEventListener('submit',()=>form.querySelectorAll('input[name],select[name]').forEach(el=>{if(!el.value||el.name==='limit'&&el.value==='25')el.disabled=true;}));
window.addEventListener('pageshow',()=>form.querySelectorAll('[name]:disabled').forEach(el=>{el.disabled=false;}));
}));
})();
