// JSON command forms for the notification-channel and SSO consoles.
// Fields: [data-field] scalar (checkbox -> bool, [data-list] -> comma list, [data-number] -> int),
// [data-multi=name] checkbox group -> array, [data-secret=key] -> config object (sent only when filled).
(()=>{'use strict';
desk.ready(root=>desk.all(root,'form[data-channel-form]').forEach(form=>{
  const kind=form.querySelector('[data-field=kind]');
  const toggle=()=>{if(!kind)return;form.querySelectorAll('[data-for-kind]').forEach(el=>{el.hidden=!el.dataset.forKind.split(' ').includes(kind.value);});};
  if(kind){kind.addEventListener('change',toggle);toggle();}
  form.addEventListener('submit',async event=>{
    event.preventDefault();
    const error=form.querySelector('.form-error'),output=form.querySelector('[data-output]'),button=event.submitter||form.querySelector('button');
    const payload={};
    form.querySelectorAll('[data-field]').forEach(el=>{
      if(el.closest('[hidden]'))return;
      const name=el.dataset.field;
      if(el.type==='checkbox')payload[name]=el.checked;
      else if('list' in el.dataset)payload[name]=el.value.split(',').map(v=>v.trim().toLowerCase()).filter(Boolean);
      else if('number' in el.dataset)payload[name]=parseInt(el.value||'0',10);
      else if('optional' in el.dataset){if(el.value)payload[name]=el.value;}
      else payload[name]=el.value;
    });
    const groups={};form.querySelectorAll('[data-multi]').forEach(el=>{(groups[el.dataset.multi]??=[]);if(el.checked)groups[el.dataset.multi].push(el.value);});Object.assign(payload,groups);
    const secrets=[...form.querySelectorAll('[data-secret]')].filter(el=>!el.closest('[hidden]'));
    if(form.dataset.configAlways==='1'||secrets.some(el=>el.value)){payload.config={};secrets.forEach(el=>{payload.config[el.dataset.secret]=el.value;});}
    const serialized=JSON.stringify(payload);
    if(form.dataset.payload!==serialized){form.dataset.payload=serialized;form.dataset.key=crypto.randomUUID();}
    desk.busy(button);error.hidden=true;
    try{
      const response=await fetch(form.dataset.url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':form.dataset.key},body:serialized});
      const result=await response.json();
      if(!response.ok)throw Object.assign(new Error(result.error?.message||'처리에 실패했습니다.'),{details:result.error?.details});
      if(output){output.textContent=result.status==='SENT'?'발송했습니다.':'발송 실패: '+(result.error||'');output.hidden=false;button.disabled=false;desk.stale(form);return;}
      if(form.dataset.redirect)desk.go(form,form.dataset.redirect+result.id,button);else desk.done(form,{button});
    }catch(reason){desk.refused(error,reason.message,reason.details);button.disabled=false;}
  });
}));})();
