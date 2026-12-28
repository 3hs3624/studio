// Files on a record (G-52, ADR-095): dropped or chosen, several at once. Each file is stored on its own, so one that is refused says why
// and the others go through.
(()=>{'use strict';
const size=n=>n<1024*1024?`${Math.max(1,Math.round(n/1024))}KB`:`${(n/1024/1024).toFixed(1)}MB`;
const start=box=>{
  if(box.dataset.started)return;box.dataset.started='1';
  const input=box.querySelector('[data-attach-files]'),result=box.querySelector('[data-attach-result]'),most=Number(box.dataset.count),limit=Number(box.dataset.size);
  let held=Number(box.dataset.held),busy=false;
  const line=(name,text,bad)=>{const li=document.createElement('li');li.textContent=`${name}: ${text}`;li.className=bad?'error':'';result.append(li);result.hidden=false;return li;};
  const send=async file=>{
    const data=new FormData();data.append('file',file);data.append('kind',box.dataset.kind);data.append('object_id',box.dataset.object);data.append('folder_id',box.querySelector('[data-attach-folder]').value);
    const response=await fetch(box.dataset.url,{method:'POST',credentials:'same-origin',headers:{'X-CSRFToken':box.querySelector('[name=csrfmiddlewaretoken]').value,'Idempotency-Key':crypto.randomUUID()},body:data});
    if(!response.ok)throw new Error((await response.json().catch(()=>({}))).error?.message||'올리지 못했습니다. 잠시 뒤 다시 시도하십시오.');
  };
  const take=async files=>{
    if(busy||!files.length)return;
    busy=true;input.disabled=true;result.replaceChildren();
    let refused=0,stored=0;
    for(const file of files){
      if(file.size>limit){refused++;line(file.name,`${size(file.size)}입니다. ${size(limit)}까지 올릴 수 있습니다.`,true);continue;}
      if(most&&held>=most){refused++;line(file.name,`한 건에 ${most}개까지 올립니다.`,true);continue;}
      const now=line(file.name,'올리는 중…');
      try{await send(file);held++;stored++;now.textContent=`${file.name}: 올렸습니다. (${size(file.size)})`;}
      catch(reason){refused++;now.className='error';now.textContent=`${file.name}: ${reason.message}`;}
    }
    busy=false;input.disabled=false;input.value='';
    if(!stored)return;
    if(refused){const li=document.createElement('li'),again=document.createElement('button');again.type='button';again.className='link-button';again.textContent='올린 파일 보기';again.addEventListener('click',()=>desk.refresh());li.append(again);result.append(li);}
    else desk.refresh(`파일 ${stored}개를 올렸습니다.`);
  };
  input.addEventListener('change',()=>take(Array.from(input.files)));
  ['dragenter','dragover'].forEach(name=>box.addEventListener(name,event=>{event.preventDefault();box.classList.add('over');}));
  ['dragleave','drop'].forEach(name=>box.addEventListener(name,event=>{event.preventDefault();if(name==='drop'||!box.contains(event.relatedTarget))box.classList.remove('over');}));
  box.addEventListener('drop',event=>take(Array.from(event.dataTransfer.files)));
};
desk.ready(root=>desk.all(root,'[data-attach]').forEach(start));
})();
