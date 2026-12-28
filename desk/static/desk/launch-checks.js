// 운영 시작 전 확인 (ADR-092). The home, or the console home when it is opened first, shows the list in a dialog
// once in a login; closing it leaves the person on the screen where it opened; the page of all settings shows it
// in place. One setting is confirmed in a form: inside the list dialog when there is one, otherwise in a dialog of its own.
// The page is not loaded again; only the row changes.
(()=>{'use strict';
const form=document.querySelector('[data-launch-form]');if(!form)return;
const box=form.closest('dialog'),view=box.querySelector('[data-launch-view]'),error=form.querySelector('.form-error'),send=form.querySelector('[type=submit]');
const put=(name,text)=>{form.querySelector(`[data-launch-${name}]`).textContent=text;};
const reason=form.querySelector('[data-launch-reason]'),said=reason.querySelector('input');
let row,key,opener,place=0,undoing=false,sending=false;
const list=shown=>{if(view){if(!shown)place=box.scrollTop;box.classList.toggle('confirming',!shown);view.hidden=!shown;form.hidden=shown;box.setAttribute('aria-labelledby',shown?'launch-list-title':'launch-confirm-title');box.scrollTop=shown?place:0;}else if(shown)box.close();else box.showModal();};
document.addEventListener('click',event=>{
  const button=event.target.closest('[data-launch-confirm],[data-launch-reopen]');if(!button)return;
  opener=button;undoing='launchReopen' in button.dataset;row=button.closest('[data-launch]');key=crypto.randomUUID();
  put('name',row.querySelector('strong').textContent.trim());put('value',button.dataset.shown.replaceAll(' / ','\n'));put('later',row.querySelector('[data-launch-why]').textContent);
  put('question',undoing?'첫 건을 등록하기 전이라 풀 수 있습니다. 풀면 다시 확인해야 합니다.':'지금 값이 맞습니까?');
  reason.hidden=!undoing;said.required=undoing;said.value='';
  send.textContent=button.dataset.verb;error.hidden=true;send.disabled=false;list(false);(undoing?said:send).focus();
});
const back=()=>{list(true);(opener.closest('[hidden]')?row:opener).focus({preventScroll:true});};
form.querySelector('[data-close]').addEventListener('click',back);
form.addEventListener('submit',async event=>{
  event.preventDefault();if(sending)return;
  sending=send.disabled=true;error.hidden=true;
  try{
    const response=await fetch(`/api/v1/launch-checks/${row.dataset.launch}${undoing?'/reopen':''}`,{method:'POST',credentials:'same-origin',body:JSON.stringify(undoing?{reason:said.value}:{value:row.dataset.value}),
      headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':key}});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error?.message||'처리에 실패했습니다.');
    show(result);back();
  }catch(refused){error.textContent=refused.message;error.hidden=false;send.disabled=false;key=crypto.randomUUID();}
  finally{sending=false;}
});
function show(result){
  const badge=row.querySelector('.badge'),small=document.createElement('small');
  badge.textContent=result.state_label;badge.className=`badge launch-${result.tone}`;row.dataset.state=result.state;row.tabIndex=-1;
  row.querySelector('[data-launch-changed]')?.remove();
  for(const part of row.querySelectorAll('[data-launch-when]'))part.hidden=part.dataset.launchWhen!==result.state;
  small.className='muted';if(result.state==='CONFIRMED')small.append(result.by,document.createElement('br'),result.shown);row.querySelector('[data-launch-by]').replaceChildren(small);
  const history=document.querySelector('#launch-history tbody');
  if(history){
    history.querySelector('[data-empty]')?.remove();
    const line=history.insertRow(0);for(const text of [result.shown,result.label,result.what,row.dataset.value,result.reason,result.by])line.insertCell().textContent=text;
  }
  if(!view)return;
  const left=view.querySelectorAll('[data-state=OPEN]').length;
  document.querySelector('[data-launch-left]').textContent=left;
  view.querySelector('[data-launch-later-button]').textContent=left?'나중에 하기':'닫기';view.querySelector('[data-launch-done]').hidden=!!left;document.getElementById('launch-checks').hidden=!left;
}
if(!view)return;
document.querySelector('[data-launch-open]').addEventListener('click',()=>{box.showModal();});
view.querySelector('[data-launch-later-button]').addEventListener('click',()=>box.close());
box.addEventListener('cancel',event=>{if(view.hidden){event.preventDefault();back();}});  // Esc in the form goes back to the list
if('now' in box.dataset){box.showModal();const url=new URL(location);url.searchParams.delete('launch');history.replaceState(null,'',url);}  // closed stays closed when the page is loaded again
})();
