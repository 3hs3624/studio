// Decision table simulation (ADR-036): GET the matching row for an existing record and show it.
(()=>{'use strict';
desk.ready(root=>desk.all(root,'form[data-simulate]').forEach(form=>{
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const error=form.querySelector('.form-error'),out=document.getElementById('dt-simulation');
    error.hidden=true;
    try{
      const response=await fetch(form.dataset.simulate+'?record='+encodeURIComponent(form.elements.record.value.trim()),{credentials:'same-origin'});
      const result=await response.json();
      if(!response.ok)throw new Error(result.error?.message||'시험에 실패했습니다.');
      out.textContent=JSON.stringify(result,null,2);out.hidden=false;
    }catch(reason){error.textContent=reason.message;error.hidden=false;}
  });
}));})();
