'use strict';
// select[data-lookup=token]: a search box in place of a long list (ADR-090). The select stays in the form and keeps the
// value, so everything that reads it works as before; it holds only the chosen options, and the box adds and removes them.
// A select that holds all its options gets the same box when there are more than 20 of them or several can be chosen (G-34,
// G-36, ADR-095). Its options stay where they are: the box searches them and chooses, it adds and removes none.
(()=>{
const here=select=>!('lookup' in select.dataset);
const wide=select=>!select.closest('.search-bar,.filter,[data-plain-selects]')&&(select.multiple||[...select.options].filter(o=>o.value).length>20);
let pressing=false;
document.addEventListener('mousedown',()=>{pressing=true;},true);document.addEventListener('mouseup',()=>{pressing=false;},true);
desk.ready(root=>desk.all(root,'select').forEach(select=>{
 if(select.classList.contains('lookup-value')||here(select)&&!wide(select))return;
 const own=here(select);
 const make=(tag,cls,text)=>{const el=document.createElement(tag);if(cls)el.className=cls;if(text)el.textContent=text;return el;};
 const caption=[...(select.closest('label')?.childNodes||[])].filter(n=>n.nodeType===3).map(n=>n.textContent.trim()).join(' ').trim()||document.querySelector(`label[for="${select.id}"]`)?.textContent.trim()||'검색';
 const noun=select.dataset.lookupNoun||(own?'이름':'이름·ID·부서');
 const last=(noun.charCodeAt(noun.length-1)-0xAC00)%28,josa=last>0&&last!==8?'으로':'로';
 const box=make('span','lookup'),input=make('input'),panel=make('span','lookup-panel'),list=make('span','lookup-list'),count=make('span','lookup-count'),chips=make('span','lookup-chips');
 const more=make('button','link-button','더 보기'),clear=make('button','lookup-clear','×');
 input.type='search';input.maxLength=150;input.autocomplete='off';input.setAttribute('role','combobox');input.setAttribute('aria-expanded','false');input.setAttribute('aria-label',`${caption} 검색`);
 list.id=`lookup-${Math.random().toString(36).slice(2)}`;list.setAttribute('role','listbox');list.setAttribute('aria-label',`${caption} 검색 결과`);input.setAttribute('aria-controls',list.id);if(select.multiple)list.setAttribute('aria-multiselectable','true');
 count.setAttribute('role','status');more.type=clear.type='button';more.hidden=true;clear.setAttribute('aria-label',`${caption} 선택 취소`);panel.hidden=true;
 const row=make('span','lookup-input');row.append(input,clear);panel.append(count,list,more);box.append(chips,row,panel);
 select.before(box);select.classList.add('lookup-value');select.tabIndex=-1;select.setAttribute('aria-hidden','true');
 if(select.id){const label=document.querySelector(`label[for="${select.id}"]`);input.id=`${select.id}-search`;if(label)label.htmlFor=input.id;}
 const picked=()=>[...select.selectedOptions].filter(o=>o.value);
 const changed=()=>{sync();select.dispatchEvent(new Event('change',{bubbles:true}));};
 const drop=value=>{if(own){for(const o of select.options)if(o.value===value)o.selected=false;changed();return;}for(const o of [...select.options])if(o.value&&o.value===value)o.remove();changed();};
 const sync=()=>{
  const now=picked();
  chips.replaceChildren(...(select.multiple?now.map(o=>{const chip=make('span','lookup-chip',o.label),x=make('button','','×');x.type='button';x.setAttribute('aria-label',`${o.label} 선택 취소`);x.addEventListener('click',()=>{drop(o.value);input.focus();});chip.append(x);return chip;}):[]));
  if(select.multiple&&now.length)chips.prepend(make('span','lookup-total',`${now.length}개 고름`));
  input.disabled=select.disabled;
  input.placeholder=!select.multiple&&now[0]?now[0].label:`${noun}${josa} 검색`;
  row.classList.toggle('chosen',!select.multiple&&!!now[0]);
  clear.hidden=select.multiple||!now[0]||(![...select.options].some(o=>!o.value)&&!select.required);
  for(const el of list.children)el.setAttribute('aria-selected',now.some(o=>o.value===el.dataset.id));
 };
 let next=null,turn=0,timer,at=-1;
 const mark=n=>{const all=[...list.children];at=Math.max(-1,Math.min(n,all.length-1));all.forEach((el,i)=>el.classList.toggle('active',i===at));if(at>=0){all[at].scrollIntoView({block:'nearest'});input.setAttribute('aria-activedescendant',all[at].id);}else input.removeAttribute('aria-activedescendant');};
 const open=on=>{panel.hidden=!on;input.setAttribute('aria-expanded',on);if(!on){clearTimeout(timer);turn++;input.value='';mark(-1);}};
 const choose=item=>{
  if(picked().some(o=>o.value===item.id)){if(select.multiple)drop(item.id);else open(false);return;}
  if(own){if(!select.multiple)select.value=item.id;else for(const o of select.options)if(o.value===item.id)o.selected=true;changed();if(!select.multiple)open(false);return;}
  const text=item.note?`${item.name} (${item.note})`:item.name,option=new Option(text,item.id,false,true);
  if(!select.multiple)for(const o of [...select.options])if(o.value)o.remove();
  select.add(option);option.selected=true;changed();if(!select.multiple)open(false);
 };
 const find=page=>{ // among the options of the select itself
  const text=input.value.trim().toLowerCase(),hits=[...select.options].filter(o=>o.value&&!o.disabled&&!o.hidden&&o.label.toLowerCase().includes(text)),end=page*50;
  return {items:hits.slice(end-50,end).map(o=>({id:o.value,name:o.label})),total:hits.length,next:hits.length>end?page+1:null};
 };
 const load=async page=>{
  const mine=++turn,url=new URL('/api/v1/lookups',location.origin);
  url.searchParams.set('token',select.dataset.lookup);url.searchParams.set('q',input.value.trim());url.searchParams.set('page',page);
  try{
   const response=own?null:await fetch(url,{credentials:'same-origin'}),result=own?find(page):await response.json();
   if(mine!==turn)return;
   if(response&&!response.ok)throw new Error(result.error?.message||'검색에 실패했습니다.');
   if(page===1)list.replaceChildren();
   list.append(...result.items.map((item,i)=>{
    const el=make('span','lookup-option',item.name),note=[item.note,item.detail].filter(Boolean).join(' · ');
    el.id=`${list.id}-${page}-${i}`;el.dataset.id=item.id;el.setAttribute('role','option');if(note)el.append(' ',make('small','',note));
    el.addEventListener('click',()=>choose(item));return el;
   }));
   next=result.next;more.hidden=!next;
   count.textContent=result.total?`${result.total}건 중 ${list.children.length}건 표시`:'찾는 항목이 없습니다.';sync();if(page===1)mark(-1);
  }catch(reason){if(mine===turn){count.textContent=reason.message;more.hidden=true;}}
 };
 const show=()=>{if(panel.hidden){open(true);list.replaceChildren();count.textContent='';load(1);}};
 input.addEventListener('focus',()=>{if(!input.closest('dialog[data-opening]'))show();}); // a dialog that opens puts the cursor here: the list waits
 input.addEventListener('click',show);
 input.addEventListener('input',event=>{event.stopPropagation();show();clearTimeout(timer);timer=setTimeout(()=>load(1),own?0:300);});
 input.addEventListener('change',event=>event.stopPropagation());
 input.addEventListener('keydown',event=>{
  if(event.key==='ArrowDown'){event.preventDefault();show();mark(at+1);}
  else if(event.key==='ArrowUp'){event.preventDefault();mark(at-1);}
  else if(event.key==='Enter'){event.preventDefault();if(at>=0)list.children[at].click();else{clearTimeout(timer);show();load(1);}}
  else if(event.key==='Escape'&&!panel.hidden){event.preventDefault();event.stopPropagation();open(false);}
 });
 // Inside a <label> a click would go to the search box as well.
 box.addEventListener('click',event=>{if(event.target!==input)event.preventDefault();});
 panel.addEventListener('mousedown',event=>event.preventDefault());
 // A list that closes while a button below it is being pressed would move the button away from under the pointer.
 box.addEventListener('focusout',event=>{if(box.contains(event.relatedTarget))return;const shut=()=>{if(!box.contains(document.activeElement))open(false);};if(pressing)document.addEventListener('mouseup',()=>setTimeout(shut),{once:true});else shut();});
 more.addEventListener('click',()=>{if(next)load(next);});
 clear.addEventListener('click',()=>{const now=picked()[0];if(now)drop(now.value);select.value='';sync();});
 select.addEventListener('focus',()=>input.focus());
 // a script of the page that fills the form in: {id,name}
 select.addEventListener('lookup-set',event=>choose(event.detail));
 const first=[...select.options].map(o=>o.cloneNode(true));
 select.form?.addEventListener('reset',()=>setTimeout(()=>{if(!own)select.replaceChildren(...first.map(o=>o.cloneNode(true)));open(false);sync();}));
 sync();
 if(!own)return;
 // scripts of the page change the options or the value: the box follows
 const plain=Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype,'value');
 Object.defineProperty(select,'value',{configurable:true,get(){return plain.get.call(select);},set(value){plain.set.call(select,value);sync();}});
 new MutationObserver(sync).observe(select,{childList:true,subtree:true,attributes:true,attributeFilter:['disabled','hidden']});
}));
})();
