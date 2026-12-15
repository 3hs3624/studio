// Document version upload (ADR-029): multipart POST with the CSRF token and one Idempotency-Key per chosen file.
(()=>{'use strict';
document.querySelectorAll('form[data-document-upload]').forEach(form=>{
  form.addEventListener('change',()=>{form.dataset.key=crypto.randomUUID();});
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const error=form.querySelector('.form-error'),button=form.querySelector('button');
    if(!form.dataset.key)form.dataset.key=crypto.randomUUID();
    button.disabled=true;error.hidden=true;
    try{
      const data=new FormData(form);
      const response=await fetch(form.dataset.url,{method:'POST',credentials:'same-origin',headers:{'X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':form.dataset.key},body:data});
      const result=await response.json();
      if(!response.ok)throw new Error(result.error?.message||'올리지 못했습니다.');
      location.reload();
    }catch(reason){error.textContent=reason.message;error.hidden=false;button.disabled=false;}
  });
});
})();
