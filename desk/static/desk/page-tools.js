'use strict';
// What every page shares (ADR-095): the notice before the login ends, a notice that is read when it is opened, and the parts
// of a page that keep themselves up to date.
(()=>{
const body=document.body,token=()=>document.querySelector('[name=csrfmiddlewaretoken]')?.value||'';
const make=(tag,values={},...children)=>{const el=Object.assign(document.createElement(tag),values);el.append(...children);return el;};

// ---- 2분 뒤 로그아웃됩니다. ----
if(body.dataset.idle){
  const KEY='studio.active',opened=Date.now(),idle=Number(body.dataset.idle)*1000,hard=opened+Number(body.dataset.hard)*1000;
  const mark=()=>{try{localStorage.setItem(KEY,String(Date.now()));}catch(e){}};
  const last=()=>{try{return Math.max(opened,Number(localStorage.getItem(KEY))||0);}catch(e){return opened;}}; // work in another tab counts
  let box=null;mark();
  const plain=window.fetch;
  window.fetch=async(...args)=>{const response=await plain(...args);if(new Headers(args[1]?.headers).get('X-Background')!=='1'&&response.ok)mark();return response;};
  const look=()=>{
    const ends=Math.min(last()+idle,hard),left=ends-Date.now();
    if(left>120000){if(box)box.close();return;}
    if(left<=0){if(box)box.querySelector('p').textContent='로그인 시간이 끝났습니다. 다시 로그인하면 이 화면으로 돌아옵니다.';return;}
    const text=()=>`${Math.max(1,Math.ceil((ends-Date.now())/60000))}분 뒤 로그아웃됩니다.`;
    if(box){box.querySelector('p').textContent=text();return;}
    const fixed=hard<last()+idle;
    const stay=make('button',{type:'button',className:'primary',textContent:fixed?'닫기':'계속 쓰기'}),out=make('button',{type:'button',className:'secondary',textContent:'닫기',hidden:fixed});
    box=make('dialog',{className:'record-dialog session-dialog'},make('h2',{id:'session-title',textContent:'로그인 시간'}),make('p',{textContent:text()}),make('p',{className:'muted',textContent:fixed?'로그인을 유지할 수 있는 시간이 끝나 갑니다. 쓰던 내용을 저장하십시오.':'계속 쓰면 로그인이 이어집니다.'}),make('div',{className:'dialog-buttons'},out,stay));
    box.setAttribute('aria-labelledby','session-title');
    let told=false;const close=()=>{told=true;box?.close();};
    out.addEventListener('click',close);
    stay.addEventListener('click',async()=>{if(!fixed)await fetch('/account/profile',{credentials:'same-origin',headers:{Accept:'application/json'}}).catch(()=>{});close();});
    box.addEventListener('close',()=>{box.remove();box=null;if(told&&(fixed||Date.now()<ends-1000&&last()+idle-Date.now()<120000)){clearInterval(timer);if(!fixed)setTimeout(()=>{timer=setInterval(look,10000);},120000);}});
    body.append(box);box.showModal();
  };
  let timer=setInterval(look,10000);
}

// ---- 알림 ----
document.addEventListener('click',async event=>{
  const link=event.target.closest?.('a[data-read]');if(!link)return;
  const send=()=>fetch(link.dataset.read,{method:'POST',keepalive:true,credentials:'same-origin',headers:{'Content-Type':'application/json','X-CSRFToken':token(),'Idempotency-Key':crypto.randomUUID()},body:'{}'}).catch(()=>{});
  if(event.ctrlKey||event.metaKey||event.shiftKey||event.button){send();return;}
  event.preventDefault();await send();location.assign(link.href);
});

// ---- 목록으로: the link above a record leads back to the page, conditions and order of the list it was opened from ----
document.addEventListener('click',event=>{
  const KEY='studio.list',link=event.target.closest?.('#main a[href]');if(!link)return;
  try{
    if(link.classList.contains('back')){
      const from=JSON.parse(sessionStorage.getItem(KEY)||'null');
      if(from&&from.record===location.pathname)link.href=from.list;
    }else if(document.querySelector('[data-list-form]')&&link.closest('tbody'))sessionStorage.setItem(KEY,JSON.stringify({list:location.pathname+location.search,record:link.pathname}));
  }catch(e){}
},true);

// ---- 건수 현황 접기 (ADR-117): the setting says how it comes; what this browser chose last wins ----
desk.ready(root=>{
  for(const box of desk.all(root,'details[data-fold]')){
    const KEY=`studio.fold.${box.dataset.fold}`;
    try{const last=localStorage.getItem(KEY);if(last)box.open=last==='open';}catch(e){}
    box.querySelector('summary').addEventListener('click',()=>setTimeout(()=>{try{localStorage.setItem(KEY,box.open?'open':'closed');}catch(e){}}));
  }
});

// ---- 목표 시간: [data-live] 는 1분 안에 새 값을 보인다 ----
if(document.querySelector('[data-live]'))setInterval(async()=>{
  if(document.hidden||document.querySelector('dialog[open]'))return;
  try{
    const response=await fetch(location.href,{credentials:'same-origin',headers:{'X-Background':'1'}});if(!response.ok||response.redirected)return;
    const fresh=new DOMParser().parseFromString(await response.text(),'text/html');
    document.querySelectorAll('[data-live]').forEach(part=>{const now=fresh.querySelector(`[data-live="${part.dataset.live}"]`);if(now&&now.innerHTML!==part.innerHTML&&!part.contains(document.activeElement))part.replaceChildren(...now.childNodes);});
  }catch(e){}
},50000);
})();
