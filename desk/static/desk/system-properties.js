// System properties: one dialog for the value and the reason of a property, and for the naming rules (ADR-091) a search in
// the list and a dialog that edits one rule in three fields. config-forms.js sends the forms.
// A stored rule stays "format | example" (format = prefix + the rest).
(()=>{'use strict';
// a shared dialog: fill() on opening, back to nothing on closing
function edit(dialog,selector,open,restore){
  const form=dialog.querySelector('form'),value=form.querySelector('[data-field=value]'),reset=form.querySelector('[data-reset]');
  document.addEventListener('click',event=>{
    const button=event.target.closest(selector);if(!button||button.disabled)return;
    form.querySelector('[data-field=expected_version]').value=button.dataset.version;
    reset.hidden=!open(button,form);dialog.showModal();
  });
  reset.addEventListener('click',()=>{restore();value.value='';form.requestSubmit();}); // no value = the default
  form.querySelector('[data-close]').addEventListener('click',()=>dialog.close());
  dialog.addEventListener('close',()=>{form.reset();form.querySelector('.form-error').hidden=true;});
  return {form,value};
}
{
  const dialog=document.getElementById('property-edit');let input,data;
  const {form,value}=edit(dialog,'[data-property-edit]',(button,form)=>{
    data=JSON.parse(button.dataset.propertyData);form.dataset.url=`/api/v1/system-properties/${button.dataset.propertyEdit}`;
    document.getElementById('property-title').textContent=data.label;form.querySelector('[data-description]').textContent=data.description;
    for(const label of form.querySelectorAll('[data-kind]')){label.hidden=label.dataset.kind!==data.type;label.querySelector('input,select').disabled=label.hidden;}
    input=form.elements[data.type];
    if(data.type==='integer'){input.min=data.minimum;input.max=data.maximum;form.querySelector('[data-range]').textContent=`값 (${data.minimum} ~ ${data.maximum})`;}
    input.value=value.value=data.now;return data.customized;
  },()=>{input.value=data.default;});
  form.querySelector('[type=submit]').addEventListener('click',()=>{value.value=input.value;});
}

const box=document.getElementById('code-rules');if(!box)return;
const rows=[...box.querySelectorAll('[data-code-rule]')],search=document.getElementById('code-rule-search'),changed=document.getElementById('code-rule-changed'),none=document.getElementById('code-rule-none');
// the list stays open after a save, which loads the page again
if(location.hash==='#code-rules')box.open=true;
box.addEventListener('toggle',()=>history.replaceState(null,'',box.open?'#code-rules':location.pathname+location.search));
function filter(){
  const words=search.value.trim().toLowerCase().split(/\s+/);let left=0;
  for(const row of rows){
    const text=[...row.cells].slice(0,4).map(c=>c.textContent).join(' ').toLowerCase();
    row.hidden=!words.every(w=>text.includes(w))||(changed.checked&&!row.dataset.custom);if(!row.hidden)left++;
  }
  none.hidden=left>0;
}
search.addEventListener('input',filter);changed.addEventListener('change',filter);filter();

const dialog=document.getElementById('code-rule-edit'),form=dialog.querySelector('form'),{prefix,rest,example}=form.elements;
const value=form.querySelector('[data-field=value]'),preview=form.querySelector('[data-preview]');
let rule,last='';
const prefixOf=text=>{const head=text.match(/^[A-Za-z0-9_-]*/)[0];return head.slice(0,Math.max(head.lastIndexOf('_'),head.lastIndexOf('-'))+1);};
const cased=text=>rule.case==='upper'?text.toUpperCase():rule.case==='lower'?text.toLowerCase():text;
function compose(){
  const p=prefix.value,format=p+rest.value.trim(),code=example.value.trim();
  prefix.setCustomValidity(/^[A-Za-z0-9_-]*$/.test(p)?'':'접두어는 영문, 숫자, 밑줄(_), 하이픈(-)으로 적으십시오.');
  const serial=/^#{2,8}$/.test(rest.value.trim())?rest.value.trim().length:0;
  rest.setCustomValidity(rest.value.includes('|')?'| 문자는 쓸 수 없습니다.':rest.value.includes('#')&&!serial?'일련번호는 #만 2~8개 적으십시오.':prefixOf(format)===p?'':'고정으로 붙는 영문은 접두어 칸에 적고, 형식은 한글로 시작하십시오.');
  example.setCustomValidity(!new RegExp(`^(?:${rule.pattern})$`,'u').test(code)?`쓸 수 있는 문자: ${rule.allowed}`:!code.startsWith(p)?`예시는 접두어 ${p}로 시작해야 합니다.`:serial&&!new RegExp(`^[0-9]{${serial}}$`).test(code.slice(p.length))?`예시는 접두어 뒤에 숫자 ${serial}자리여야 합니다.`:'');
  value.value=`${format} | ${code}`;preview.textContent=format;
}
function finish(){ // a prefix ends with its separator, and the example follows a new prefix
  let p=cased(prefix.value.trim());if(p&&!/[_-]$/.test(p))p+=rule.joiner;
  prefix.value=p;if(p!==last&&example.value.startsWith(last))example.value=p+example.value.slice(last.length);last=p;compose();
}
function fill(parts){prefix.value=last=parts.prefix;rest.value=parts.rest;example.value=parts.example;compose();}
prefix.addEventListener('change',finish);
for(const input of [prefix,rest,example])input.addEventListener('input',()=>{
  if(input!==rest){const fixed=cased(input.value);if(fixed!==input.value){const at=input.selectionStart;input.value=fixed;input.setSelectionRange(at,at);}}
  compose();
});
form.querySelector('[type=submit]').addEventListener('click',finish);
edit(dialog,'[data-rule-edit]',button=>{
  rule=JSON.parse(button.dataset.rule);form.dataset.url=`/api/v1/system-properties/${button.dataset.ruleEdit}`;
  document.getElementById('code-rule-title').textContent=`${rule.target} 코드 규칙 수정`;form.querySelector('[data-allowed]').textContent=rule.allowed;
  fill(rule.now);return rule.customized;
},()=>fill(rule.default));
})();
