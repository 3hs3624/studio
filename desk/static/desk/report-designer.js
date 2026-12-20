// Report designer form (ADR-031): loads the attributes and conditions the signed-in person may use for the
// chosen object, then saves a DESIGNER report definition through POST /api/v1/reports.
(()=>{'use strict';
const form=document.getElementById('report-designer');
if(!form)return;
const error=form.querySelector('.form-error'),objectSelect=form.elements.object;
const show=(message)=>{error.textContent=message;error.hidden=false;};
const fill=(select,items,blank)=>{select.replaceChildren();if(blank!==undefined)select.append(new Option(blank,''));items.forEach(([value,label])=>select.append(new Option(label,value)));};
let fields=[];
objectSelect.addEventListener('change',async()=>{
  error.hidden=true;fields=[];
  form.querySelectorAll('[data-group],[data-measure],[data-conditions]').forEach(el=>fill(el,[],'—'));
  if(!objectSelect.value)return;
  try{
    const response=await fetch(form.dataset.fieldsUrl+'?object='+encodeURIComponent(objectSelect.value),{credentials:'same-origin'});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error?.message||'항목을 불러오지 못했습니다.');
    fields=data.fields;
    const groups=fields.filter(f=>f.group).map(f=>[f.key,f.label+(['date','datetime'].includes(f.type)?' (날짜)':'')]);
    form.querySelectorAll('[data-group]').forEach(el=>fill(el,groups,'optional' in el.dataset?'—':undefined));
    fill(form.querySelector('[data-measure]'),fields.filter(f=>f.measure).map(f=>[f.key,f.label]),'—');
    fill(form.querySelector('[data-conditions]'),data.conditions.map(c=>[c.code,c.name+' ('+c.code+')']),'조건 없음');
  }catch(reason){show(reason.message);}
});
let key='',last='';
form.addEventListener('submit',async event=>{
  event.preventDefault();error.hidden=true;
  const v=(name)=>form.elements[name].value,n=(name)=>parseInt(v(name)||'0',10);
  const group=(name)=>{const k=v(name);if(!k)return null;const f=fields.find(x=>x.key===k);return f&&['date','datetime'].includes(f.type)?k+'@'+v('bucket'):k;};
  const params={object:v('object'),group_by:[group('group1'),group('group2')].filter(Boolean),measure:v('measure'),measure_field:v('measure_field'),
    condition:v('condition'),days:n('days'),sort:v('sort'),limit:n('limit'),chart:v('chart'),layout:v('layout')||'TABLE'};
  const payload={code:v('code'),name:v('name'),dataset:'DESIGNER',params,schedule:v('schedule'),hour:n('hour'),weekday:n('weekday'),
    recipients:Array.from(form.elements.recipients.selectedOptions).map(o=>o.value),expected_version:0,reason:v('reason')};
  const body=JSON.stringify(payload);
  if(body!==last){last=body;key=crypto.randomUUID();}
  const button=form.querySelector('button[type=submit]');button.disabled=true;
  try{
    const response=await fetch(form.dataset.saveUrl,{method:'POST',credentials:'same-origin',body,
      headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':key}});
    const result=await response.json();
    if(!response.ok)throw new Error(result.error?.message||'저장에 실패했습니다.');
    location.assign('/reports/'+result.id);
  }catch(reason){show(reason.message);button.disabled=false;}
});
})();
