'use strict';
// Moves the open records to the bound workflow, or back, batch by batch.
desk.ready(root=>{
const form=desk.all(root,'#workflow-switch')[0];if(!form)return;
form.addEventListener('submit',async event=>{
 event.preventDefault();
 const mode=event.submitter.value,error=form.querySelector('.form-error'),status=form.querySelector('[data-switch-progress]'),buttons=form.querySelectorAll('button');
  error.hidden=true;buttons.forEach(desk.busy);
 let after=null,done=0;const failed=[];
 try{
  do{
   const response=await fetch(form.dataset.url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify({mode,reason:form.elements.reason.value,...(after?{after}:{})})});
   const result=await response.json();if(!response.ok)throw Error(result.error?.message||'처리하지 못했습니다.');
   done+=result.done;failed.push(...result.failed);after=result.next;status.textContent=`${done}건 처리`;
  }while(after);
  if(!failed.length){desk.done(form,{message:`${done}건을 처리했습니다.`});return;}
  error.textContent=`${done}건을 처리했고 ${failed.length}건은 처리하지 못했습니다. `+failed.slice(0,5).map(f=>`${f.number||f.id}: ${f.message}`).join(' / ');
 }catch(reason){error.textContent=reason.message;}
 error.hidden=false;buttons.forEach(b=>{b.disabled=false;});
});
});
