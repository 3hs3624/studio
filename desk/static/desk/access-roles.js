'use strict';
// Role screens (ADR-088): taking assignments back, copying a role, and the CSV of many assignments.
desk.ready(root=>{
 // buttons [data-revoke=dialog id] put what they stand for into that dialog; [data-revoke-checked] takes the ticked rows
 const boxes=()=>[...document.querySelectorAll('[data-check]')],ticked=()=>boxes().filter(b=>b.checked);
 const all=document.querySelector('[data-check-all]'),many=document.querySelector('[data-revoke-checked]');
 const sync=()=>{if(many){many.disabled=!ticked().length;many.textContent=ticked().length?`선택 회수 (${ticked().length})`:'선택 회수';}if(all)all.checked=boxes().length>0&&ticked().length===boxes().length;};
 for(const b of desk.all(root,'[data-check]'))b.addEventListener('change',sync);
 all?.addEventListener('change',()=>{for(const b of boxes())b.checked=all.checked;sync();});
 for(const button of desk.all(root,'[data-revoke]'))button.addEventListener('click',()=>{
  const dialog=document.getElementById(button.dataset.revoke),rows='revokeChecked' in button.dataset?ticked().map(b=>({id:b.value,name:b.dataset.name})):[{id:button.dataset.id,name:button.dataset.name}];
  dialog.querySelector('[data-revoke-names]').textContent=rows.slice(0,10).map(r=>r.name).join(', ')+(rows.length>10?` 외 ${rows.length-10}명`:'');
  dialog.querySelector('[data-revoke-values]').replaceChildren(...rows.map(r=>{const el=document.createElement('input');el.type='checkbox';el.defaultChecked=true;el.value=r.id;el.dataset.list=button.dataset.revokeList;return el;}));
  desk.show(dialog);
 });
 for(const input of desk.all(root,'[data-option-filter]')){
  const options=[...(input.closest('[data-options]')||input.closest('form')).querySelectorAll('.assignment-options label')];
  const show=()=>{const q=input.value.trim().toLowerCase();for(const o of options)o.hidden=!!q&&!o.textContent.toLowerCase().includes(q)&&!o.querySelector('input').checked;};
  input.addEventListener('input',show);input.form.addEventListener('reset',()=>setTimeout(show));
  input.addEventListener('keydown',event=>{if(event.key==='Enter')event.preventDefault();});
 }

 // G-08: how many people get the role is said before it is saved
 for(const form of desk.all(root,'[data-role-give]')){
  const out=form.querySelector('[data-give-count]'),button=form.querySelector('button.primary'),start=out.textContent;
  let turn=0,timer,last='';
  const chosen=()=>{const data={role:form.dataset.roleGive};for(const el of form.querySelectorAll('[data-list]:checked'))(data[el.dataset.list]||=[]).push(el.value);const all=form.querySelector('[data-field=include_children]');if(all)data.include_children=all.checked;return data;};
  const check=()=>{
   const data=chosen(),now=JSON.stringify(data);if(now===last)return;
   last=now;const mine=++turn,any=Object.keys(data).some(k=>k.startsWith('add_'));clearTimeout(timer);button.disabled=!any;
   if(!any){out.textContent=start;return;}
   out.textContent='받을 사람을 세는 중…';
   timer=setTimeout(async()=>{
    try{
     const response=await fetch('/api/v1/organization-access/role-give',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value},body:now}),result=await response.json();
     if(mine!==turn)return;
     if(!response.ok)throw new Error(result.error?.message||'받을 사람을 세지 못했습니다.');
     out.textContent=`${result.total.toLocaleString('ko-KR')}명이 이 역할을 받습니다.`+(result.new<result.total?` 이 가운데 ${(result.total-result.new).toLocaleString('ko-KR')}명은 이미 이 역할을 가지고 있습니다.`:'');
    }catch(reason){if(mine===turn)out.textContent=reason.message;}
   },200);
  };
  form.addEventListener('change',check);form.addEventListener('reset',()=>setTimeout(check));
  new MutationObserver(check).observe(form.querySelector('[data-picker-chosen]'),{childList:true});
 }

 for(const form of desk.all(root,'[data-role-copy]')){
  const target=form.querySelector('[data-field=target_key]'),route=form.querySelector('[data-field=route]'),out=form.querySelector('[data-copy-result]'),digest=form.querySelector('[data-field=digest]'),button=form.querySelector('button.primary');
  let turn=0;
  const check=async()=>{
   const mine=++turn;button.disabled=true;digest.value='';out.textContent='';
   if(!target.value)return;
   try{
    const response=await fetch(`/api/v1/organization-access/role-copy?${new URLSearchParams({source:form.dataset.roleCopy,target:target.value,route:route.value})}`,{credentials:'same-origin'}),result=await response.json();
    if(mine!==turn)return;
    if(!response.ok)throw new Error(result.error?.message||'대상을 확인하지 못했습니다.');
    out.textContent=result.count?`${result.total}명 가운데 ${result.count}명에게 새로 배정합니다: ${result.names.join(', ')}${result.count>result.names.length?` 외 ${result.count-result.names.length}명`:''}`:'새로 배정할 사용자가 없습니다.';
    digest.value=result.digest;button.disabled=!result.count;
   }catch(reason){if(mine===turn)out.textContent=reason.message;}
  };
  target.addEventListener('change',check);route.addEventListener('change',check);
  form.addEventListener('reset',()=>setTimeout(check));
 }

 const bulk=desk.all(root,'[data-role-bulk]')[0];
 if(bulk){
  const file=bulk.querySelector('[data-bulk-file]'),form=bulk.querySelector('form'),error=bulk.querySelector('[data-bulk-error]'),text=form.querySelector('[data-field=csv]'),digest=form.querySelector('[data-field=digest]');
  const summary=form.querySelector('[data-bulk-summary]'),body=form.querySelector('tbody'),button=form.querySelector('button.primary');
  const marks={ADD:'배정',REMOVE:'회수',SAME:'변경 없음',ERROR:'오류'};
  // Excel saves a Korean CSV in its own encoding unless told otherwise
  const decode=bytes=>{try{return new TextDecoder('utf-8',{fatal:true}).decode(bytes);}catch{return new TextDecoder('euc-kr').decode(bytes);}};
  file.addEventListener('change',async()=>{
   form.hidden=true;error.hidden=true;button.disabled=true;
   if(!file.files[0])return;
   try{
    text.value=decode(await file.files[0].arrayBuffer());
    const response=await fetch('/api/v1/organization-access/role-bulk',{method:'POST',credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':form.querySelector('[name=csrfmiddlewaretoken]').value},body:JSON.stringify({csv:text.value})}),result=await response.json();
    if(!response.ok)throw new Error(result.error?.message||'파일을 확인하지 못했습니다.');
    digest.value=result.digest;
    summary.textContent=Object.entries(marks).map(([k,label])=>`${label} ${result.count[k]}건`).join(' · ')+(result.count.ERROR?'. 오류를 고친 파일을 다시 선택하십시오.':'');
    const rows=[...result.rows].sort((a,b)=>(b.status==='ERROR')-(a.status==='ERROR')||a.line-b.line);
    body.replaceChildren(...rows.map(r=>{const tr=document.createElement('tr');for(const value of [r.line,r.username,r.name,r.role,marks[r.status],r.status==='ERROR'||r.status==='SAME'?r.note:'']){const td=document.createElement('td');td.textContent=value;tr.append(td);}if(r.status==='ERROR')tr.className='row-error';return tr;}));
    form.hidden=false;button.disabled=!!result.count.ERROR||!(result.count.ADD+result.count.REMOVE);
   }catch(reason){error.textContent=reason.message;error.hidden=false;}
   file.value='';
  });
  bulk.querySelector('[data-bulk-sample]').addEventListener('click',()=>{
   const link=document.createElement('a');
   link.href=URL.createObjectURL(new Blob(['\ufeff로그인 ID,역할,구분\r\nhong.gd,처리 담당자,배정\r\nkim.cs,서비스 관리자,회수\r\n'],{type:'text/csv'}));
   link.download='role-assignments.csv';link.click();setTimeout(()=>URL.revokeObjectURL(link.href));
  });
 }
});
