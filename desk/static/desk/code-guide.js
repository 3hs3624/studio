// Naming guide of the codes people type themselves (ADR-091). input[data-code-target=TARGET]: example as the placeholder,
// a (?) beside the label that shows the rule on hover, focus or click, a code proposed from the name field next to it,
// and a check while typing. [data-code-when="field=VALUE"]: only while that field of the form has the value. th[data-code-help=TARGET]: the (?) for a column of such inputs.
// [data-help-text][data-help-title][data-help-key]: the same (?) with a text of the page; [data-help-plain] leaves the key out of the box.
// Nothing here adds a line under the input: the result stands on the label line, the full text in the (?) box.
// Hints only: without an answer from the server the form works as before, and the server decides on saving.
(()=>{'use strict';
const API='/api/v1/code-rules',rules={},seen=new WeakSet(),state=new WeakMap();
let bubble,shownFor=null,pinned=false,live;
const get=async url=>{try{const r=await fetch(url,{credentials:'same-origin'});return r.ok?await r.json():null;}catch(error){return null;}};
const el=(tag,cls,text)=>{const x=document.createElement(tag);if(cls)x.className=cls;if(text)x.textContent=text;return x;};
function hide(){if(!shownFor)return;shownFor.setAttribute('aria-expanded','false');shownFor.removeAttribute('aria-describedby');shownFor=null;pinned=false;
  if(bubble.hidePopover&&bubble.matches(':popover-open'))bubble.hidePopover();bubble.hidden=true;}
function show(button){
  const r=rules[button.dataset.target];if(!r)return;
  if(!bubble){bubble=el('div','code-guide-bubble');bubble.id='code-guide-bubble';bubble.setAttribute('role','tooltip');bubble.popover='manual';document.body.append(bubble);}
  if(shownFor&&shownFor!==button)hide();
  bubble.replaceChildren(el('strong','',r.title||`${r.label} 코드 규칙`));
  const list=el('dl');
  const line=(name,value)=>{if(value)list.append(el('dt','',name),el('dd','',value));};
  line('설명',r.text);line('키',r.key);line('형식',r.format);line('예시',r.example);line('문자',r.allowed);line('변경',r.note);line('확인',button.dataset.message);
  bubble.append(list);bubble.hidden=false;if(bubble.showPopover&&!bubble.matches(':popover-open'))bubble.showPopover();
  const at=button.getBoundingClientRect(),w=bubble.offsetWidth,h=bubble.offsetHeight;
  bubble.style.left=Math.max(8,Math.min(at.left,innerWidth-w-8))+'px';
  bubble.style.top=(at.top-h-6>0?at.top-h-6:at.bottom+6)+'px';
  shownFor=button;button.setAttribute('aria-expanded','true');button.setAttribute('aria-describedby',bubble.id);
}
function helpButton(target){
  const b=el('button','code-guide-help');b.type='button';b.dataset.target=target;b.setAttribute('aria-label',rules[target].title?`${rules[target].title} 설명 보기`:`${rules[target].label} 코드 규칙 보기`);b.setAttribute('aria-expanded','false');
  // drawn, not typed: a character sits at a different height in every font
  const svg=document.createElementNS('http://www.w3.org/2000/svg','svg'),path=document.createElementNS(svg.namespaceURI,'path');
  svg.setAttribute('viewBox','0 0 12 12');svg.setAttribute('aria-hidden','true');path.setAttribute('d','M4.3 4.3a1.7 1.7 0 1 1 2.6 1.45c-.6.4-.9.7-.9 1.35M6 9.2v.01');svg.append(path);b.append(svg);
  b.addEventListener('mouseenter',()=>show(b));b.addEventListener('mouseleave',()=>{if(!pinned)hide();});
  b.addEventListener('focus',()=>{if(b.matches(':focus-visible'))show(b);});b.addEventListener('blur',hide);
  b.addEventListener('click',event=>{event.preventDefault();event.stopPropagation();if(pinned&&shownFor===b)hide();else{show(b);pinned=true;}});
  return b;
}
document.addEventListener('keydown',event=>{if(event.key==='Escape'&&shownFor){event.preventDefault();event.stopPropagation();hide();}},true);
document.addEventListener('click',event=>{if(shownFor&&!bubble.contains(event.target))hide();});
addEventListener('scroll',hide,true);addEventListener('resize',hide);

const nameOf=input=>{const scope=input.closest('[data-code-item],[data-entity-field-row],.catalog-field-row')||input.closest('form');
  if(!scope)return null;
  const key=input.dataset.code||input.name==='key'||input.dataset.field==='key'?['label','name']:['name','label'];
  for(const k of key){const found=scope.querySelector(`input[data-code="${k}"],input[data-field="${k}"],input[name="${k}"]`);if(found&&found!==input)return found;}
  return null;};
function report(input,result){
  const s=state.get(input);
  if(s.note){s.note.dataset.state=result?.state||'';s.note.dataset.short=result?.short||'';}
  if(s.help)s.help.dataset.message=result?.message||'';
  input.title=result&&result.state!=='ok'?result.message:'';
  if(result&&result.state!=='ok'){live=live||document.body.appendChild(Object.assign(el('div','code-guide-live'),{role:'status'}));live.textContent=result.message;}
  if(shownFor&&shownFor===s.help)show(s.help);
}
const applies=input=>{const [name,value]=(input.dataset.codeWhen||'').split('=');return !name||input.closest('form').querySelector(`[data-field="${name}"],[name="${name}"]`)?.value.trim().toUpperCase()===value;};
async function check(input){
  const code=input.value.trim();if(!code||code===input.defaultValue||!applies(input)){report(input,null);return;}
  const found=await get(`${API}/${input.dataset.codeTarget}?`+new URLSearchParams({code}));
  if(input.value.trim()===code)report(input,found?.check);
}
async function propose(input,name){
  const s=state.get(input),text=name.value.trim();
  if(!applies(input)||(input.value&&input.value!==s.proposed))return; // for other kinds, or the person wrote a code
  const found=text?await get(`${API}/${input.dataset.codeTarget}?`+new URLSearchParams({name:text})):{suggestion:''};
  if(!found||name.value.trim()!==text||(input.value&&input.value!==s.proposed)||s.typed)return;
  input.value=s.proposed=found.suggestion||'';check(input);
}
function setup(input){
  if(seen.has(input)||input.readOnly||!rules[input.dataset.codeTarget])return;seen.add(input);
  const r=rules[input.dataset.codeTarget],s={typed:false,proposed:''};state.set(input,s);
  input.placeholder='예: '+r.example;input.autocomplete='off';input.spellcheck=false;
  const label=input.closest('label')||(input.id&&document.querySelector(`label[for="${CSS.escape(input.id)}"]`));
  if(label&&!input.closest('td')){
    s.help=helpButton(r.target);s.note=el('span','code-guide-note');s.note.setAttribute('aria-hidden','true');
    if(label.contains(input))input.before(s.help,s.note);else label.append(s.help,s.note);
  }
  let timer;
  input.addEventListener('input',()=>{
    if(r.case){const fixed=r.case==='upper'?input.value.toUpperCase():input.value.toLowerCase();
      if(fixed!==input.value){const at=input.selectionStart;input.value=fixed;input.setSelectionRange(at,at);}}
    s.typed=!!input.value;report(input,null);clearTimeout(timer);timer=setTimeout(()=>check(input),350);
  });
  const name=nameOf(input);let wait;
  const kind=input.dataset.codeWhen&&input.closest('form').querySelector(`[data-field="${input.dataset.codeWhen.split('=')[0]}"]`);
  if(kind)kind.addEventListener('change',()=>{if(s.typed||!name?.value)check(input);else propose(input,name);});
  if(name)name.addEventListener('input',()=>{clearTimeout(wait);wait=setTimeout(()=>{if(!s.typed)propose(input,name);},350);});
}
async function scan(){
  document.querySelectorAll('[data-help-text]:not([data-help-ready])').forEach(h=>{const d=h.dataset,id='text:'+d.helpKey;d.helpReady='1';rules[id]={title:d.helpTitle,text:d.helpText,key:'helpPlain' in d?'':d.helpKey};h.append(helpButton(id));});
  const inputs=[...document.querySelectorAll('input[data-code-target]')].filter(i=>!seen.has(i)&&!i.readOnly),heads=[...document.querySelectorAll('th[data-code-help]:not([data-code-ready])')];
  const missing=[...new Set([...inputs.map(i=>i.dataset.codeTarget),...heads.map(h=>h.dataset.codeHelp)])].filter(k=>!(k in rules));
  if(missing.length){const found=await get(`${API}?`+new URLSearchParams({targets:missing.join(',')}));missing.forEach(k=>{rules[k]=found?.rules[k]||null;});}
  heads.forEach(h=>{if(rules[h.dataset.codeHelp]&&!h.dataset.codeReady){h.dataset.codeReady='1';h.append(helpButton(h.dataset.codeHelp));}});
  inputs.forEach(setup);
}
scan();
let queued=false; // rows and dialogs that scripts add later
new MutationObserver(()=>{if(!queued){queued=true;setTimeout(()=>{queued=false;scan();},50);}}).observe(document.body,{childList:true,subtree:true});
})();
