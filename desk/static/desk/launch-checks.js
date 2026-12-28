// 운영 시작 전 확인 (ADR-092). The console home opens the list in a dialog once in a login; the page of all settings shows it
// in place. One setting is confirmed in a form: inside the list dialog when there is one, otherwise in a dialog of its own.
// The page is not loaded again; only the row changes.
(()=>{'use strict';
const form=document.querySelector('[data-launch-form]');if(!form)return;
const box=form.closest('dialog'),view=box.querySelector('[data-launch-view]'),error=form.querySelector('.form-error'),send=form.querySelector('[type=submit]');
const put=(name,text)=>{form.querySelector(`[data-launch-${name}]`).textContent=text;};
let row,key,sending=false;
const list=shown=>{if(view){box.classList.toggle('confirming',!shown);view.hidden=!shown;form.hidden=shown;box.setAttribute('aria-labelledby',shown?'launch-list-title':'launch-confirm-title');}else if(shown)box.close();else box.showModal();};
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-launch-confirm]');if(!button)return;
  row=button.closest('[data-launch]');key=crypto.randomUUID();
  put('name',row.cells[0].textContent.trim());put('value',button.dataset.shown.replaceAll(' / ','\n'));put('later',row.querySelector('[data-launch-why]').textContent);
  send.textContent=button.dataset.verb;error.hidden=true;send.disabled=false;list(false);send.focus();
});
const back=()=>{list(true);(row.querySelector('[data-launch-confirm]')||row).focus({preventScroll:true});};
form.querySelector('[data-close]').addEventListener('click',back);
form.addEventListener('submit',async event=>{
  event.preventDefault();if(sending)return;
  sending=send.disabled=true;error.hidden=true;
  try{
    const response=await fetch(`/api/v1/launch-checks/${row.dataset.launch}`,{method:'POST',credentials:'same-origin',body:JSON.stringify({value:row.dataset.value}),
      headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':key}});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error?.message||'처리에 실패했습니다.');
    show(result);back();
  }catch(reason){error.textContent=reason.message;error.hidden=false;send.disabled=false;}
  finally{sending=false;}
});
function show(result){
  const badge=row.querySelector('.badge'),small=document.createElement('small');
  badge.textContent=result.state_label;badge.className=`badge launch-${result.tone}`;row.dataset.state=result.state;row.tabIndex=-1;
  row.querySelector('[data-launch-changed]')?.remove();
  small.className='muted';small.append(result.confirmed_by,document.createElement('br'),result.confirmed_shown);row.cells[4].replaceChildren(small);
  const history=document.querySelector('#launch-history tbody');
  if(history){
    history.querySelector('[data-empty]')?.remove();
    const line=history.insertRow(0);for(const text of [result.confirmed_shown,result.label,result.confirmed_what,row.dataset.value,result.confirmed_by])line.insertCell().textContent=text;
  }
  if(!view)return;
  const left=view.querySelectorAll('[data-state=OPEN]').length;
  document.querySelector('[data-launch-left]').textContent=left;
  if(!left){view.querySelector('[data-launch-later-button]').textContent='닫기';view.querySelector('[data-launch-done]').hidden=false;document.getElementById('launch-checks').hidden=true;}
}
if(!view)return;
document.querySelector('[data-launch-open]').addEventListener('click',()=>{list(true);box.showModal();});
view.querySelector('[data-launch-later-button]').addEventListener('click',()=>box.close());
box.addEventListener('cancel',event=>{if(view.hidden){event.preventDefault();back();}});  // Esc in the form goes back to the list
if('now' in box.dataset){box.showModal();history.replaceState(null,'',location.pathname);}  // closed stays closed when the page is loaded again
})();
