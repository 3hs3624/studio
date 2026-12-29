'use strict';
// What every entry field shares (ADR-095). Everything it says stands on the line of the field's name, so no line is added:
// the red asterisk of a required field, how much of a long text is used, and what is wrong with an entry. All wrong entries
// of a form are marked at once and the first one gets the focus.
(()=>{
const make=(cls,text)=>{const el=document.createElement('span');el.className=cls;el.textContent=text;return el;};
const nameOf=el=>el.type==='radio'?el.closest('fieldset')?.querySelector('legend'):el.closest('label')||el.labels?.[0]||(el.id&&document.querySelector(`label[for="${el.id}-search"]`));
const put=(label,el)=>{const inner=[...label.children].find(x=>x.matches('input,select,textarea,.date-box,.lookup,button')||x.querySelector('input,select,textarea'));if(inner)label.insertBefore(el,inner);else label.append(el);};
const plain=form=>!form||form.matches('.search-bar,.filter,[role=search],.login-card form')||!!form.closest('.login-card');

// 필수
const star=el=>{
  const label=nameOf(el);if(!label||plain(el.form)||el.type==='checkbox')return;
  let mark=label.querySelector(':scope>.required-mark,:scope>[data-help-text]>.required-mark');
  if(!mark){
    const text=[...label.childNodes].find(n=>n.nodeType===3&&n.textContent.trim())||[...label.querySelectorAll(':scope>[data-help-text]')].flatMap(n=>[...n.childNodes]).find(n=>n.nodeType===3&&n.textContent.trim());if(!text)return;
    const had=/\s*\*\s*$/.test(text.textContent);
    if(!had&&!el.required)return;
    text.textContent=text.textContent.replace(/\s*\*\s*$/,' ');mark=make('required-mark','*');mark.setAttribute('aria-hidden','true');text.after(mark);
    if(had&&!el.required)return; // the server asks for it
  }
  mark.hidden=!el.required&&'required' in mark.dataset;if(el.required)mark.dataset.required='';
};
const note=form=>{
  if(plain(form)||form.querySelector('.required-note')||form.querySelectorAll('.required-mark').length<1||form.querySelectorAll('input:not([type=hidden]),select,textarea').length<2)return;
  const p=document.createElement('p');p.className='required-note';p.append(make('required-mark','*'),' 필수');form.prepend(p);
};

// 120 / 2,000자. A text that is too long is told, not cut.
const count=el=>{
  const most=Number(el.getAttribute('maxlength'));
  if(!(most>0)||el.type==='hidden'||el.type==='password'||el.type==='search'||'date' in el.dataset||'counted' in el.dataset||plain(el.form)||el.form?.querySelector('[data-uncounted]'))return;
  const label=nameOf(el);if(!label)return;
  const long=el.tagName==='TEXTAREA';el.dataset.counted='';
  if(!el.matches('.lookup *')){el.removeAttribute('maxlength');el.dataset.most=most;}
  const used=make('field-count','');put(label,used);
  const show=()=>{
    const n=el.value.length;used.hidden=!long&&n<most*.8;used.textContent=`${n.toLocaleString('ko-KR')} / ${most.toLocaleString('ko-KR')}자`;used.classList.toggle('over',n>most);
    el.setCustomValidity(n>most?`${(n-most).toLocaleString('ko-KR')}자를 줄이십시오.`:'');
  };
  el.addEventListener('input',show);el.addEventListener('change',show);show();
};

// every wrong entry at once
const say=el=>{
  const v=el.validity;
  if(v.customError)return el.validationMessage;
  if(v.valueMissing)return el.tagName==='SELECT'||['radio','checkbox','file'].includes(el.type)?'고르십시오.':'입력하십시오.';
  if(v.rangeUnderflow)return `${el.min} 이상으로 입력하십시오.`;
  if(v.rangeOverflow)return `${el.max} 이하로 입력하십시오.`;
  if(v.typeMismatch&&el.type==='email')return 'name@example.com 형식으로 입력하십시오.';
  if(v.badInput)return '숫자로 입력하십시오.';
  if(v.tooShort)return `${el.minLength}자 이상으로 입력하십시오.`;
  return el.title||'형식을 확인하십시오.';
};
const clear=el=>{const label=nameOf(el);label?.querySelector(':scope>.field-error')?.remove();el.removeAttribute('aria-invalid');};
let first=null;
document.addEventListener('invalid',event=>{
  const el=event.target,label=nameOf(el);if(!label||plain(el.form))return; // the browser tells it
  event.preventDefault();clear(el);
  const error=make('field-error',say(el));error.setAttribute('role','alert');put(label,error);el.setAttribute('aria-invalid','true');
  if(first)return;
  first=el;setTimeout(()=>{
    const target=first;first=null;
    for(let up=target.closest('details:not([open])');up;up=up.parentElement?.closest('details:not([open])'))up.open=true;
    (target.classList.contains('lookup-value')?target.previousElementSibling?.querySelector('input')||target:target).focus();
  });
},true);
for(const name of ['input','change'])document.addEventListener(name,event=>{if(event.target.getAttribute?.('aria-invalid')&&event.target.validity?.valid)clear(event.target);});

document.addEventListener('reset',event=>setTimeout(()=>{ // a dialog that closed is empty again
  for(const el of event.target.elements){if(el.getAttribute('aria-invalid'))clear(el);if('counted' in el.dataset)el.dispatchEvent(new Event('change'));}
}));

const fit=root=>{
  root.querySelectorAll?.('input:not([type=hidden]),select,textarea').forEach(el=>{star(el);count(el);});
  (root.matches?.('form')?[root]:root.querySelectorAll?.('form')||[]).forEach(note);
};
fit(document);
new MutationObserver(list=>{for(const change of list){
  if(change.type==='attributes')star(change.target);
  else for(const node of change.addedNodes)if(node.nodeType===1&&!node.matches('.required-mark,.required-note,.field-count,.field-error'))fit(node.matches('input,select,textarea')?node.parentElement||node:node);
}}).observe(document.body,{childList:true,subtree:true,attributes:true,attributeFilter:['required']});
})();
