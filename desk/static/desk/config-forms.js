// JSON command forms for no-code configuration consoles and object extension panels.
// [data-field] scalar (checkbox -> bool, select[multiple] -> list of values, [data-number] -> int, [data-null-empty] -> null when blank),
// [data-url-template] with {id} replaced by the [data-url-param] select (target chosen in the form),
// [data-redirect] URL prefix after success (+ result[data-redirect-field], default code or id),
// select[data-url-param] chooses the target ({id} in [data-url-template]) and also merges its option [data-extra],
// select[data-extra-select] sends only the chosen option's [data-extra] JSON (composite choices such as group:person),
// [data-result=selector] shows the answer in that <pre> (desk.answer); with [data-once] only when it holds a token,
// [data-method] HTTP method (default POST; DELETE sends no body, only ?expected_version= as the API reads it), select option [data-extra] JSON merged into the payload when chosen,
// [data-leave] list to go to when the command took the record out of this person's sight (otherwise the page is brought up to date in place, dialogs.js),
// [data-lines=name][data-columns=a,b] textarea -> list of {a,b} objects, one per non-empty comma-separated line,
// [data-matrix=name][data-row][data-col] -> payload[name][row][col] numbers (rule tables, ADR-030),
// input[type=file][data-json-file=name] loads the chosen file into the [data-json=name] textarea of the same form,
// input[type=checkbox][data-list=name] -> list of the checked values,
// [data-json=name] textarea parsed as JSON, [data-spread] JSON object merged into the payload, [data-value=key][data-type] -> payload.values[key]
// [data-show-for="field:VALUE"] a label shown only while that select or radio choice of the form has the value (or one of VALUE1,VALUE2),
// [data-value-list=key] a group of checkboxes -> payload.values[key], the list of the checked values; data-type=string keeps an empty text,
// (or payload[data-bag][key]: `fields` carries the attributes a workflow stage asks for, ADR-070).
(()=>{'use strict';
if(window.deskConfigForms)return;window.deskConfigForms=true;
const typed=(el)=>{
  const raw=el.value,type=el.dataset.type;
  if(type==='string')return raw;
  if(raw==='')return null;
  if(['integer','number'].includes(type))return Number(raw);
  if(type==='boolean')return raw==='true';
  if(type==='json')return JSON.parse(raw);
  return raw;
};
desk.ready(root=>desk.all(root,'form[data-config-form]').forEach(form=>{
  if(form.dataset.bound)return;form.dataset.bound='1';
  form.querySelectorAll('[data-show-for]').forEach(label=>{
    const [name,value]=label.dataset.showFor.split(':'),sources=[...form.querySelectorAll(`[data-field="${name}"]`)];
    if(!sources.length)return;
    // a choice between radio buttons is several inputs: the chosen one counts
    const update=()=>{const chosen=sources.find(x=>x.type!=='radio'||x.checked);label.hidden=!chosen||!value.split(",").includes(chosen.value);};
    sources.forEach(x=>x.addEventListener('change',update));update();
  });
  form.querySelectorAll('[data-json-file]').forEach(el=>el.addEventListener('change',async()=>{
    if(el.files[0])form.querySelector(`[data-json="${el.dataset.jsonFile}"]`).value=await el.files[0].text();
  }));
}));
// on the document, so that forms of a replaced part or of a dialog fetched later work as well
document.addEventListener('submit',async event=>{
    const form=event.target;if(!form.matches('form[data-config-form]'))return;
    event.preventDefault();
    const error=form.querySelector('.form-error'),button=event.submitter||form.querySelector('button:not([type=button])');
    const payload={};
    try{
      form.querySelectorAll('[data-field]').forEach(el=>{
        const name=el.dataset.field;
        if(el.type==='radio'){if(el.checked)payload[name]=el.value;return;}
        if(el.type==='checkbox')payload[name]=el.checked;
        else if(el.multiple)payload[name]=Array.from(el.selectedOptions).map(o=>o.value);
        else if('nullEmpty' in el.dataset&&!el.value)payload[name]=null;
        else if('number' in el.dataset)payload[name]=parseInt(el.value||'0',10);
        else if('nullEmpty' in el.dataset)payload[name]=el.value;
        else payload[name]=el.value;
        if(el.tagName==='SELECT'&&!el.multiple&&el.selectedOptions[0]?.dataset.extra)Object.assign(payload,JSON.parse(el.selectedOptions[0].dataset.extra));
      });
      form.querySelectorAll('select[data-url-param]').forEach(el=>{const extra=el.selectedOptions[0]?.dataset.extra;if(extra)Object.assign(payload,JSON.parse(extra));});
      form.querySelectorAll('select[data-extra-select]').forEach(el=>{const extra=el.selectedOptions[0]?.dataset.extra;if(extra)Object.assign(payload,JSON.parse(extra));});
      form.querySelectorAll('[data-lines]').forEach(el=>{const cols=el.dataset.columns.split(',');
        payload[el.dataset.lines]=el.value.split(/\n/).filter(line=>line.trim()).map(line=>{const parts=line.split(',');return Object.fromEntries(cols.map((c,i)=>[c,(parts[i]||'').trim()]));});});
      form.querySelectorAll('[data-matrix]').forEach(el=>{const name=el.dataset.matrix,r=Number(el.dataset.row),c=Number(el.dataset.col);
        payload[name]=payload[name]||[];payload[name][r]=payload[name][r]||[];payload[name][r][c]=Number(el.value);});
      form.querySelectorAll('[data-json]').forEach(el=>{payload[el.dataset.json]=el.value.trim()?JSON.parse(el.value):{};});
      form.querySelectorAll('[data-spread]').forEach(el=>{if(el.value.trim())Object.assign(payload,JSON.parse(el.value));});
      form.querySelectorAll('[data-list]').forEach(el=>{const name=el.dataset.list;payload[name]=payload[name]||[];if(el.checked)payload[name].push(el.value);});
      const inputs=form.querySelectorAll('[data-value]');
      inputs.forEach(el=>{const bag=el.dataset.bag||'values';if(bag==='attributes'&&el.closest('[data-show-for][hidden]'))return;payload[bag]=payload[bag]||{};payload[bag][el.dataset.value]=typed(el);});
      form.querySelectorAll('[data-value-list]').forEach(el=>{payload.values=payload.values||{};payload.values[el.dataset.valueList]=Array.from(el.querySelectorAll('input:checked'),x=>x.value);});
    }catch(reason){error.textContent='JSON 입력 형식을 확인하십시오.';error.hidden=false;return;}
    if(form.dataset.urlTemplate){
      const param=form.querySelector('[data-url-param]');
      if(!param||!param.value){error.textContent='대상을 선택하십시오.';error.hidden=false;return;}
      form.dataset.url=form.dataset.urlTemplate.replace('{id}',encodeURIComponent(param.value));
    }
    const serialized=JSON.stringify(payload);
    if(form.dataset.payload!==serialized){form.dataset.payload=serialized;form.dataset.key=crypto.randomUUID();}
    desk.busy(button);error.hidden=true;
    try{
      const method=form.dataset.method||'POST',remove=method==='DELETE';
      const url=form.dataset.url+(remove?`?${new URLSearchParams({expected_version:payload.expected_version})}`:'');
      const response=await fetch(url,{method,credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':form.dataset.key},...(remove?{}:{body:serialized})});
      const result=response.status===204?{}:await response.json();
      if(!response.ok)throw Object.assign(new Error(desk.words(form,result.error?.message||'처리에 실패했습니다.')),{details:result.error?.details});
      if(form.dataset.result&&(!('once' in form.dataset)||result.token)){button.disabled=false;desk.answer(form,document.querySelector(form.dataset.result),result);}
      else if(form.dataset.redirect){
        const url=form.dataset.redirect+((form.dataset.redirectField?result[form.dataset.redirectField]:result.code||result.id)||'');
        if(!form.querySelector('[data-register-files]')||await desk.sendFiles(form,result.id,url))desk.go(form,url,button,result);
      }else if(form.dataset.leave&&!(await fetch(location.href,{credentials:'same-origin'})).ok)location.assign(form.dataset.leave);
      else desk.done(form,{button,result});
    }catch(reason){desk.refused(error,reason.message,reason.details);button.disabled=false;}
});})();
