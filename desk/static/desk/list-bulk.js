// Several records of a list at once (G-46, ADR-095): the rows ticked on this page, or everything that matches the conditions. The two are
// never mixed up: the bar and the dialog say which one it is and how many records it covers.
(()=>{'use strict';
desk.ready(root=>desk.all(root,'[data-bulk]').forEach(bar=>{
const dialog=document.getElementById('bulk-group'),form=dialog.querySelector('[data-bulk-form]'),answer=dialog.querySelector('[data-bulk-result]');
const picks=Array.from(document.querySelectorAll('[data-pick]')),page=document.querySelector('[data-pick-page]'),all=bar.querySelector('[data-bulk-all]');
const total=Number(bar.dataset.total),most=Number(bar.dataset.most),number=n=>n.toLocaleString('ko-KR');
let everything=false,key='';
const chosen=()=>picks.filter(x=>x.checked);
const says=()=>everything?`조건에 맞는 전체 ${number(total)}건`:`이 쪽에서 ${number(chosen().length)}건`;
const show=()=>{
  const count=chosen().length;
  bar.hidden=!count;bar.querySelector('[data-bulk-count]').textContent=says()+' 고름';
  page.checked=count===picks.length;page.indeterminate=count>0&&count<picks.length;
  if(all)all.hidden=everything||count<picks.length;
};
const clear=()=>{everything=false;picks.forEach(x=>{x.checked=false;});show();};
picks.forEach(x=>x.addEventListener('change',()=>{everything=false;show();}));
page.addEventListener('change',()=>{everything=false;picks.forEach(x=>{x.checked=page.checked;});show();});
all?.addEventListener('click',()=>{everything=true;show();});
bar.querySelector('[data-bulk-clear]').addEventListener('click',clear);
bar.querySelector('[data-bulk-open]').addEventListener('click',()=>{
  form.reset();form.hidden=false;answer.hidden=true;key=crypto.randomUUID();
  const over=everything&&total>most,error=form.querySelector('.form-error');
  dialog.querySelector('[data-bulk-target]').textContent=`${says()}의 담당 그룹을 바꿉니다.`;
  error.hidden=!over;error.textContent=over?`한 번에 ${number(most)}건까지 바꿉니다. 조건을 좁혀 주십시오.`:'';form.querySelector('[type=submit]').disabled=over;
  desk.show(dialog);
});
form.addEventListener('change',()=>{key=crypto.randomUUID();});
form.addEventListener('submit',async event=>{
  event.preventDefault();
  const button=form.querySelector('[type=submit]'),error=form.querySelector('.form-error');
  const data={group_id:form.elements.group_id.value,reason:form.elements.reason.value.trim()};
  if(everything)data.all={conditions:bar.dataset.conditions,mode:bar.dataset.mode,open:bar.dataset.open==='1'};else data.ids=chosen().map(x=>x.value);
  desk.busy(button);error.hidden=true;
  try{
    const response=await fetch(bar.dataset.url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':key},body:JSON.stringify(data)});
    const result=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(result.error?.message||'바꾸지 못했습니다. 잠시 뒤 다시 시도하십시오.');
    const text=answer.querySelector('p'),list=answer.querySelector('ul');
    text.textContent=`${number(result.done)}건 처리`+(result.failed.length?`, ${number(result.failed.length)}건 실패`:'');
    list.replaceChildren(...result.failed.map(x=>{const li=document.createElement('li');li.textContent=`${x.number}: ${x.message}`;return li;}));
    form.hidden=true;answer.hidden=false;text.focus();form.reset();dialog.dataset.stale='1';
  }catch(reason){error.textContent=reason.message;error.hidden=false;error.focus();}
  finally{button.disabled=false;}
});
window.addEventListener('pageshow',show);show();
}));
})();
