'use strict';
// Search picker (ADR-088): finds people on the server a page at a time instead of listing everyone. What was picked stays
// picked while the search changes; each choice is a checked [data-list] box, which config-forms.js sends as a list.
desk.ready(root=>desk.all(root,'[data-people-picker]').forEach(box=>{
 const LIMIT=500,part=name=>box.querySelector(`[data-picker-${name}]`);
 const query=part('query'),results=part('results'),more=part('more'),count=part('count'),chosen=part('chosen'),total=part('total');
 let next=null,turn=0,loaded=false;
 const picked=()=>[...chosen.querySelectorAll('input')];
 const find=id=>picked().find(el=>el.value===id);
 const sync=()=>{
  total.textContent=picked().length;
  for(const el of results.querySelectorAll('input:not(:disabled)'))el.checked=!!find(el.value);
 };
 const add=item=>{
  if(find(item.id))return;
  if(picked().length>=LIMIT){count.textContent=`한 번에 ${LIMIT}명까지 선택할 수 있습니다.`;return;}
  const li=document.createElement('li'),value=document.createElement('input'),name=document.createElement('span'),remove=document.createElement('button');
  value.type='checkbox';value.checked=true;value.hidden=true;value.value=item.id;value.dataset.list=box.dataset.name;
  name.textContent=`${item.name} (${item.note})`;
  remove.type='button';remove.textContent='×';remove.setAttribute('aria-label',`${item.name} 선택 취소`);
  remove.addEventListener('click',()=>{li.remove();sync();});
  li.append(value,name,remove);chosen.append(li);
 };
 const row=item=>{
  const label=document.createElement('label'),input=document.createElement('input'),note=document.createElement('small');
  label.className='check';input.type='checkbox';input.value=item.id;input.disabled=!!item.taken;input.checked=!!item.taken||!!find(item.id);
  note.textContent=[item.note,item.detail,item.taken].filter(Boolean).join(' · ');
  input.addEventListener('change',()=>{if(input.checked)add(item);else find(item.id)?.closest('li').remove();sync();});
  label.append(input,`${item.name} `,note);return label;
 };
 const load=async page=>{
  const mine=++turn,url=new URL(box.dataset.url,location.origin);
  url.searchParams.set('q',query.value.trim());url.searchParams.set('page',page);
  try{
   const response=await fetch(url,{credentials:'same-origin'}),result=await response.json();
   if(mine!==turn)return;
   if(!response.ok)throw new Error(result.error?.message||'검색에 실패했습니다.');
   if(page===1)results.replaceChildren();
   results.append(...result.items.map(row));
   next=result.next;more.hidden=!next;loaded=true;
   count.textContent=result.total?`${result.total}명 중 ${results.children.length}명 표시`:'찾는 사용자가 없습니다.';
  }catch(reason){if(mine===turn)count.textContent=reason.message;}
 };
 let timer;
 query.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(()=>load(1),300);});
 query.addEventListener('keydown',event=>{if(event.key==='Enter'){event.preventDefault();clearTimeout(timer);load(1);}});
 part('run').addEventListener('click',()=>{clearTimeout(timer);load(1);});
 more.addEventListener('click',()=>{if(next)load(next);});
 const dialog=box.closest('dialog');
 if(dialog)new MutationObserver(()=>{if(dialog.open&&!loaded)load(1);}).observe(dialog,{attributes:true,attributeFilter:['open']});else load(1);
 box.closest('form')?.addEventListener('reset',()=>{chosen.replaceChildren();loaded=false;setTimeout(sync);});
}));
