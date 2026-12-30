'use strict';
// Record dialogs (ADR-063): the "... 여부 (Y/N)" radios that reveal a
// button, and the knowledge search dialog. Opening and closing is in dialogs.js; forms inside the dialogs are sent by config-forms.js.
desk.ready(root=>{
 const post=async(url,csrf,payload)=>{
  const response=await fetch(url,{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':csrf,'Idempotency-Key':crypto.randomUUID()},body:JSON.stringify(payload)});
  const result=await response.json();
  if(!response.ok)throw new Error(result.error?.message||'처리에 실패했습니다.');
  return result;
 };
 const csrfOf=el=>el.querySelector('[name=csrfmiddlewaretoken]').value;
 const show=(box,message)=>{box.textContent=message;box.hidden=!message;};

 for(const box of desk.all(root,'[data-choice]')){
  const radios=[...box.querySelectorAll('input[type=radio]')],run=box.querySelector('.record-choice-run'),error=box.querySelector(':scope > .form-error');
  let saved=radios.find(r=>r.checked)?.value||'';
  for(const radio of radios)radio.addEventListener('change',async()=>{
   for(const r of radios)r.disabled=true;
   show(error,'');
   try{
    await post(box.dataset.choiceUrl,csrfOf(box),{action:box.dataset.choice,value:radio.value==='Y'});
    saved=radio.value;
   }catch(reason){show(error,reason.message);}
   for(const r of radios){r.disabled=false;r.checked=r.value===saved;}
   run.hidden=saved!=='Y';
  });
 }

 for(const panel of desk.all(root,'[data-knowledge-search]')){
  const list=panel.querySelector('[data-knowledge-results]'),empty=panel.querySelector('[data-knowledge-empty]'),heading=panel.querySelector('[data-knowledge-heading]'),error=panel.querySelector('.form-error');
  const kinds={HOWTO:'사용 방법',FAQ:'자주 묻는 질문',GUIDE:'작업 안내',KEDB:'알려진 오류'};
  const row=a=>{
   const li=document.createElement('li'),div=document.createElement('div'),link=document.createElement('a'),note=document.createElement('small'),button=document.createElement('button');
   link.href=`/knowledge/${a.id}`;link.target='_blank';link.rel='noopener';link.textContent=`${a.number} · ${a.title}`;
   note.className='muted';note.textContent=[kinds[a.kind]||a.kind,a.category].filter(Boolean).join(' · ');
   button.type='button';button.className='secondary';button.dataset.knowledgeLink=a.id;button.textContent='이 건에 연결';
   div.append(link,note);li.append(div,button);return li;
  };
  panel.querySelector('[data-knowledge-query]').addEventListener('submit',async event=>{
   event.preventDefault();show(error,'');
   const q=event.target.elements.q.value.trim();if(!q)return;
   try{
    const response=await fetch(`/api/v1/knowledge?${new URLSearchParams({q,status:'PUBLISHED',limit:'20'})}`,{credentials:'same-origin'}),result=await response.json();
    if(!response.ok)throw new Error(result.error?.message||'검색에 실패했습니다.');
    heading.textContent=`검색 결과 · ${q}`;list.replaceChildren(...result.items.map(row));
    empty.textContent='검색 결과가 없습니다.';empty.hidden=result.items.length>0;
   }catch(reason){show(error,reason.message);}
  });
  list.addEventListener('click',async event=>{
   const button=event.target.closest('[data-knowledge-link]');if(!button)return;
   button.disabled=true;show(error,'');
   try{await post(panel.dataset.linkUrl,csrfOf(panel),{article_id:button.dataset.knowledgeLink});await desk.done(panel.querySelector('form'),{message:'지식을 연결했습니다.'});}
   catch(reason){show(error,reason.message);button.disabled=false;}
  });
 }
});
