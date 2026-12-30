// Files on a record (G-52, ADR-095): dropped or chosen, several at once. Each file is stored on its own, so one that is refused says why
// and the others go through. On a registration form the files wait in the page and are sent when the record is there (ADR-115).
(()=>{'use strict';
const size=n=>n<1024*1024?`${Math.max(1,Math.round(n/1024))}KB`:`${(n/1024/1024).toFixed(1)}MB`;
const store=async(url,token,kind,id,file,registering)=>{
  const data=new FormData();data.append('file',file);data.append('kind',kind);data.append('object_id',id);if(registering)data.append('registering','1');
  const response=await fetch(url,{method:'POST',credentials:'same-origin',headers:{'X-CSRFToken':token,'Idempotency-Key':crypto.randomUUID()},body:data});
  if(!response.ok)throw new Error((await response.json().catch(()=>({}))).error?.message||'올리지 못했습니다. 잠시 뒤 다시 시도하십시오.');
};
const drop=(box,take)=>{
  ['dragenter','dragover'].forEach(name=>box.addEventListener(name,event=>{event.preventDefault();box.classList.add('over');}));
  ['dragleave','drop'].forEach(name=>box.addEventListener(name,event=>{event.preventDefault();if(name==='drop'||!box.contains(event.relatedTarget))box.classList.remove('over');}));
  box.addEventListener('drop',event=>take(Array.from(event.dataTransfer.files)));
};
const waiting=new WeakMap();
const collect=box=>{
  if(box.dataset.started)return;box.dataset.started='1';
  const input=box.querySelector('[data-attach-files]'),result=box.querySelector('[data-attach-result]'),most=Number(box.dataset.count),limit=Number(box.dataset.size),files=[];
  waiting.set(box,files);
  const show=refused=>{
    result.replaceChildren();
    files.forEach((file,at)=>{
      const li=document.createElement('li'),out=document.createElement('button');li.textContent=`${file.name} (${size(file.size)}) `;
      out.type='button';out.className='link-button';out.textContent='빼기';out.setAttribute('aria-label',`${file.name} 빼기`);
      out.addEventListener('click',()=>{files.splice(at,1);show([]);});li.append(out);result.append(li);
    });
    refused.forEach(text=>{const li=document.createElement('li');li.className='error';li.textContent=text;result.append(li);});
    result.hidden=!result.children.length;
  };
  const take=chosen=>{
    const refused=[];
    for(const file of chosen){
      if(file.size>limit)refused.push(`${file.name}: ${size(file.size)}입니다. ${size(limit)}까지 올릴 수 있습니다.`);
      else if(most&&files.length>=most)refused.push(`${file.name}: 한 건에 ${most}개까지 올립니다.`);
      else files.push(file);
    }
    input.value='';show(refused);
  };
  input.addEventListener('change',()=>take(Array.from(input.files)));
  drop(box,take);
};
// Sends the files that wait in the form to the record it made. True: all are there. Otherwise the form says which are not and leads to the record.
desk.sendFiles=async(form,id,url)=>{
  const box=form.querySelector('[data-register-files]'),files=box?waiting.get(box)||[]:[],failed=[];
  if(!files.length)return true;
  const token=form.querySelector('[name=csrfmiddlewaretoken]').value,result=box.querySelector('[data-attach-result]');
  result.replaceChildren();result.hidden=false;
  for(const file of files){
    const li=document.createElement('li');li.textContent=`${file.name}: 올리는 중…`;result.append(li);
    try{await store('/api/v1/documents/attach',token,box.dataset.kind,id,file,true);li.textContent=`${file.name}: 올렸습니다.`;}
    catch(reason){failed.push(`${file.name}: ${reason.message}`);li.remove();}
  }
  if(!failed.length)return true;
  document.dispatchEvent(new CustomEvent('configuration-saved',{detail:form})); // the record is there: leaving loses nothing
  const error=form.querySelector('.form-error'),open=document.createElement('a');
  desk.refused(error,`등록했습니다. 올리지 못한 파일이 있습니다. ${failed.join(' ')} `);
  open.href=url;open.textContent='등록한 건 열기';open.dataset.openRecord='1';error.append(open);
  return false;
};
const start=box=>{
  if(box.dataset.started)return;box.dataset.started='1';
  const input=box.querySelector('[data-attach-files]'),result=box.querySelector('[data-attach-result]'),most=Number(box.dataset.count),limit=Number(box.dataset.size);
  let held=Number(box.dataset.held),busy=false;
  const line=(name,text,bad)=>{const li=document.createElement('li');li.textContent=`${name}: ${text}`;li.className=bad?'error':'';result.append(li);result.hidden=false;return li;};
  const send=file=>store(box.dataset.url,box.querySelector('[name=csrfmiddlewaretoken]').value,box.dataset.kind,box.dataset.object,file,false);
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
  drop(box,take);
};
desk.ready(root=>{desk.all(root,'[data-attach]').forEach(start);desk.all(root,'[data-register-files]').forEach(collect);});
})();
