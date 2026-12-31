'use strict';
// The one way to edit without leaving the screen (ADR-093, docs/modal-guidelines.md).
// [data-dialog-open=id] opens a dialog of this page, a[data-dialog-page=id] the dialog with that id of the page it links to,
// [data-dialog-close] closes, form[data-confirm] (or its button) asks first. [data-dialog-auto]: open when the page is visited.
// Scripts call desk.done(form) after a successful save: it closes the dialog, brings #main up to date in place and says so.
// desk.ready(fn) runs fn(root) for the page and again for every part that is replaced later. A page with a script that does
// not use it is loaded again instead, and gets its place back.
window.desk=(()=>{
const hooks=[],KEEP='studio.place',main=()=>document.getElementById('main');
const srcOf=script=>new URL(script.getAttribute('src'),location.origin).pathname;
const present=new Set([...document.querySelectorAll('script[src]')].map(srcOf)),able=new Set();
const all=(root,selector)=>[...(root.matches?.(selector)?[root]:[]),...root.querySelectorAll(selector)];
const node=(tag,values={},...children)=>{const el=Object.assign(document.createElement(tag),values);el.append(...children.filter(Boolean));return el;};
function ready(fn){if(document.currentScript?.src)able.add(new URL(document.currentScript.src).pathname);hooks.push(fn);fn(document);}

// --- what the server sent for each part of the page: a part that comes back the same keeps its element and what is typed in it
const plain=html=>html.replace(/(name="csrfmiddlewaretoken" value=")[^"]*/g,'$1').replace(/data-lookup="[^"]*"/g,'');
let sent=new Map();
const remember=()=>{sent=new Map([...(main()?.children||[])].map(el=>[el,plain(el.outerHTML)]));};
remember();

// --- notices
let toast,timer;
function say(text,link){
  if(!text)return;
  if(!toast){toast=node('div',{className:'desk-toast'});toast.setAttribute('role','status');document.body.append(toast);}
  toast.replaceChildren(node('span',{textContent:text}),...(link?[node('a',{href:link.url,textContent:link.text})]:[]));
  toast.hidden=false;
  const hide=()=>{clearTimeout(timer);timer=setTimeout(()=>{toast.matches(':hover,:focus-within')?hide():toast.hidden=true;},5000);};hide();
}

// --- dialogs
const opened=()=>[...document.querySelectorAll('dialog[open]')];
// a button that removes something for good is red
const paint=root=>{for(const button of all(root,'dialog button.primary:not([data-ends])'))button.classList.toggle('danger',/(삭제|폐기|파기)$/.test(button.textContent.trim()));};
hooks.push(paint);paint(document);
let opener=null; // where the person was: the place to come back to when the part of the page has been replaced
const trail=el=>el?.dataset?.dialogOpen?`[data-dialog-open="${CSS.escape(el.dataset.dialogOpen)}"]`:el?.dataset?.dialogPage?`a[href="${CSS.escape(el.getAttribute('href'))}"]`:null;
function show(dialog){
  opener=trail(document.activeElement)||opener;
  const under=opened().filter(d=>d!==dialog);          // one dialog is seen at a time
  for(const d of under)d.classList.add('covered');
  dialog.addEventListener('close',()=>{for(const d of under)d.classList.remove('covered');},{once:true});
  dialog.dataset.opening='1';
  if(!dialog.open)dialog.showModal();
  const first=[...dialog.querySelectorAll('input,select,textarea')].find(el=>el.type!=='hidden'&&!el.disabled&&!el.readOnly&&el.tabIndex>=0&&el.getClientRects().length);
  (dialog.querySelector('[autofocus]')||first||dialog.querySelector('button.primary')||dialog.querySelector('button'))?.focus();
  delete dialog.dataset.opening;
}
// Typed by the person (a value a script filled in does not count) and still different from what the page came with
const typed=new WeakSet();
for(const kind of ['input','change'])document.addEventListener(kind,event=>{const form=event.target.form||event.target.closest?.('form');if(event.isTrusted&&form)typed.add(form);},true);
document.addEventListener('reset',event=>typed.delete(event.target));
const differs=el=>{
  if(el.type==='hidden'||el.disabled)return false;
  if(el.type==='checkbox'||el.type==='radio')return el.checked!==el.defaultChecked;
  if(el.tagName!=='SELECT')return 'defaultValue' in el&&el.value!==el.defaultValue;
  const start=[...el.options].filter(o=>o.defaultSelected);
  return el.multiple?[...el.options].some(o=>o.selected!==o.defaultSelected):el.selectedOptions[0]!==(start.pop()||el.options[0]);
};
const unsaved=form=>typed.has(form)&&!form.matches('.filter,.search-bar,[method=get],[data-free]')&&[...form.elements].some(differs);
const leaving=()=>ask({title:'저장하지 않은 내용이 있습니다.',text:'나가면 입력한 내용이 사라집니다.',verb:'버리고 나가기',stay:'계속 쓰기'});
async function close(dialog){ // the person closes it: what was typed is not lost by one key or one click
  if([...dialog.querySelectorAll('form')].some(unsaved)&&!await leaving())return;
  dialog.close();
}
document.addEventListener('click',event=>{
  const shut=event.target.closest?.('[data-dialog-close]');
  if(shut?.closest('dialog')){event.preventDefault();close(shut.closest('dialog'));return;} // on a page of its own the link goes to the list
  const open=event.target.closest?.('[data-dialog-open]');
  if(open&&!open.disabled){show(document.getElementById(open.dataset.dialogOpen));return;}
  const link=event.target.closest?.('a[data-dialog-page]');
  if(link&&!event.ctrlKey&&!event.metaKey&&!event.shiftKey&&!event.altKey){event.preventDefault();page(link.href,link.dataset.dialogPage,link);return;}
  const away=event.target.closest?.('a[href]');
  if(!away||event.defaultPrevented||event.button||event.ctrlKey||event.metaKey||event.shiftKey||event.altKey||away.target==='_blank'||away.hasAttribute('download')||/^(#|javascript:|mailto:)/.test(away.getAttribute('href')))return;
  const lost=[...(main()?.querySelectorAll('form')||[])].filter(form=>!form.closest('dialog:not([open])')&&unsaved(form));
  if(!lost.length)return;
  event.preventDefault();leaving().then(sure=>{if(sure){for(const form of lost)form.reset();location.assign(away.href);}});
});
document.addEventListener('cancel',event=>{ // Esc
  const dialog=event.target;if(dialog.tagName!=='DIALOG'||!dialog.matches('.record-dialog')||![...dialog.querySelectorAll('form')].some(unsaved))return;
  event.preventDefault();close(dialog);
},true);
document.addEventListener('close',event=>{
  const dialog=event.target;if(dialog.tagName!=='DIALOG'||!dialog.matches('.record-dialog'))return;
  for(const form of dialog.querySelectorAll('form'))form.reset();
  for(const error of dialog.querySelectorAll('.form-error')){error.textContent='';error.hidden=true;}
  for(const out of dialog.querySelectorAll('pre.dialog-result')){out.textContent='';out.hidden=true;}
  dialog.querySelector('.dialog-secret')?.remove();
  if(dialog.classList.contains('answered')){dialog.classList.remove('answered');for(const close of dialog.querySelectorAll('.dialog-buttons [data-dialog-close]'))close.textContent='취소';}
  const stale=dialog.dataset.stale;delete dialog.dataset.stale;
  if('dialogFetched' in dialog.dataset)dialog.remove();
  if(stale)refresh();
},true);

const fetchPage=async url=>{
  const response=await fetch(url,{credentials:'same-origin'});
  if(!response.ok||new URL(response.url).pathname!==new URL(url,location.origin).pathname)return null; // refused, or sent to log in
  return new DOMParser().parseFromString(await response.text(),'text/html');
};
const need=async doc=>{ // scripts the other page uses and this one has not loaded
  for(const script of doc.querySelectorAll('#main script[src]')){
    const path=srcOf(script);if(present.has(path))continue;present.add(path);
    await new Promise(done=>{const el=node('script',{src:script.getAttribute('src'),onload:done,onerror:done});document.head.append(el);});
  }
};
async function page(url,id,opener){
  if(opener?.dataset.busy)return;if(opener)opener.dataset.busy='1';
  try{
    const doc=await fetchPage(url).catch(()=>null),part=doc?.getElementById(id);
    if(!part){location.assign(url);return null;}
    let dialog=part;
    if(part.tagName!=='DIALOG'){ // a section of a page, shown as it is
      dialog=node('dialog',{className:'record-dialog large',id:`${id}-dialog`},node('h2',{className:'dialog-title',id:`${id}-dialog-title`,textContent:(part.querySelector(':scope>h2')||doc.querySelector('#main h1'))?.textContent||''}),part);
      part.querySelector(':scope>h2')?.remove();
      const foot=part.querySelector('.form-footer'),close=node('button',{type:'button',className:'secondary',textContent:foot?'취소':'닫기'});close.dataset.dialogClose='';
      if(foot){foot.classList.add('dialog-buttons');foot.prepend(close);}else dialog.append(node('div',{className:'dialog-buttons'},close));
      dialog.setAttribute('aria-labelledby',`${id}-dialog-title`);
    }
    document.getElementById(dialog.id)?.remove();
    dialog=document.adoptNode(dialog);dialog.dataset.dialogFetched=url;delete dialog.dataset.dialogAuto;
    document.body.append(dialog);
    const known=hooks.length;await need(doc);
    for(const fn of hooks.slice(0,known))fn(dialog); // a script loaded just now has seen the dialog already
    show(dialog);return dialog;
  }finally{if(opener)delete opener.dataset.busy;}
}

// --- a question before something that cannot be taken back, or that others will notice
const ask=({title,text,verb='확인',stay='취소'})=>new Promise(resolve=>{
  let sure=false;
  const cancel=node('button',{type:'button',className:'secondary',textContent:stay}),go=node('button',{type:'button',className:'primary',textContent:verb});
  const box=node('dialog',{className:'record-dialog confirm-dialog'},node('h2',{className:'dialog-title',id:'confirm-title',textContent:title}),...text.split('\n').map(line=>node('p',{textContent:line})),node('div',{className:'dialog-buttons'},cancel,go));
  box.setAttribute('aria-labelledby','confirm-title');
  cancel.addEventListener('click',()=>box.close());go.addEventListener('click',()=>{sure=true;box.close();});
  box.addEventListener('close',()=>{box.remove();resolve(sure);});
  document.body.append(box);paint(box);show(box);(stay==='취소'&&!go.matches('.danger')?go:cancel).focus();
});
document.addEventListener('submit',event=>{
  const form=event.target,button=event.submitter,text=button?.dataset.confirm||form.dataset.confirm;
  if(!text)return;
  if(form.dataset.sure){delete form.dataset.sure;return;}
  event.preventDefault();event.stopImmediatePropagation();
  const name=button?.textContent.trim()||'확인';
  ask({title:button?.dataset.confirmTitle||form.dataset.confirmTitle||name,text,verb:name}).then(sure=>{if(sure){form.dataset.sure='1';form.requestSubmit(button||undefined);}});
},true);

// --- the page after a save
const folds=root=>{const seen={};return [...root.querySelectorAll('details')].map(el=>{const name=el.id||(el.querySelector('summary')?.textContent||'').replace(/[\d\s]+/g,'');seen[name]=(seen[name]||0)+1;return [`${name}#${seen[name]}`,el];});};
function reload(message,link){
  const place={path:location.pathname+location.search,top:scrollY,open:folds(main()).filter(([,el])=>el.open).map(([key])=>key),message,link};
  try{sessionStorage.setItem(KEEP,JSON.stringify(place));}catch(e){}
  location.reload();
}
async function refresh(message,link){
  const body=main(),scripts=[...body.querySelectorAll('script[src]')];
  if(!scripts.every(s=>able.has(srcOf(s)))){reload(message,link);return;}
  const doc=await fetchPage(location.href).catch(()=>null);
  if(!doc||!doc.getElementById('main')){reload(message,link);return;}
  await need(doc);
  if(![...doc.querySelectorAll('#main script[src]')].every(s=>able.has(srcOf(s)))){reload(message,link);return;}
  const top=scrollY,open=new Map(folds(body).map(([key,el])=>[key,el.open])),old=[...body.children],used=new Set(),fresh=[],next=new Map();
  const parts=[...doc.getElementById('main').children].map(el=>{
    const html=plain(el.outerHTML),same=old.find(o=>!used.has(o)&&sent.get(o)===html);
    const kept=same||document.adoptNode(el);
    if(same)used.add(same);else fresh.push(kept);
    next.set(kept,html);return kept;
  });
  body.replaceChildren(...parts);sent=next;document.title=doc.title;
  for(const [key,el] of folds(body))if(open.has(key))el.open=open.get(key);
  for(const el of fresh)for(const fn of hooks)fn(el);
  for(const link of doc.querySelectorAll('#primary-navigation a[href],.notification-link')){ // counts in the menu
    const here=[...document.querySelectorAll('#primary-navigation a,.notification-link')].find(a=>a.getAttribute('href')===link.getAttribute('href')&&a.className===link.className);
    if(here&&here.innerHTML!==link.innerHTML)here.innerHTML=link.innerHTML;
  }
  const away=document.querySelector('.away-badge'),nowAway=doc.querySelector('.away-badge');if(away&&nowAway){away.hidden=nowAway.hidden;away.title=nowAway.title;}
  scrollTo({top,behavior:'instant'});
  if(opener&&(!document.activeElement||document.activeElement===document.body))document.querySelector(opener)?.focus({preventScroll:true});
  // the new entry is not in the list shown now: the conditions, or the page, leave it out (G-02)
  if(link?.fresh&&main().querySelector('.list-cards')&&!main().querySelector(`a[href="${CSS.escape(new URL(link.url,location.origin).pathname)}"]`))message+=' 지금 보는 목록의 조건이나 쪽에는 나오지 않습니다.';
  say(message,link);
  document.dispatchEvent(new CustomEvent('desk-refreshed'));
}
const VERBS=['저장','등록','추가','수정','삭제','회수','병합','게시','적용','취소','해제','승인','반려','시작','종료','배정','연결','할당','발급','확정','요청','중지','변경','이동','출고','처리','완료'];
const spoken=button=>{const last=(button?.dataset.label||button?.textContent||'').trim().split(/\s+/).pop();return VERBS.includes(last)?`${last}했습니다.`:'처리했습니다.';};
const SENDING='처리하는 중…';
function busy(button){ // cannot be pressed again, and says so, until the script makes it usable again
  const text=button.textContent,last=text.trim().split(/\s+/).pop();
  button.style.minWidth=`${button.offsetWidth}px`;button.disabled=true;button.dataset.sending='1';button.dataset.label=text;button.setAttribute('aria-busy','true');
  button.textContent=VERBS.includes(last)?`${last}하는 중…`:SENDING;
  const watch=new MutationObserver(()=>{if(button.disabled)return;watch.disconnect();button.textContent=text;button.style.minWidth='';button.removeAttribute('aria-busy');delete button.dataset.sending;delete button.dataset.label;});
  watch.observe(button,{attributes:true,attributeFilter:['disabled']});
}
// '…을 등록했습니다.': the particle follows the sound of the last letter
const object=name=>{const c=name.trim().slice(-1),n=c.charCodeAt(0)-0xAC00;return name+((n>=0&&n<11172?n%28:'013678LMNRlmnr'.includes(c))?'을':'를');};
const about=result=>result?.number||'';
function release(form){ // the next save is a new request
  delete form.dataset.payload;delete form.dataset.key;
  for(const button of form.querySelectorAll('button'))if(button.dataset.sending){button.disabled=false;delete button.dataset.sending;}
}
let held=null;
// a save whose answer has to be read (an import, a token shown once): the answer takes the place of the form, so that the same
// thing is not sent twice. After a trial run the form stays, to be sent again for real. The page is brought up to date on closing.
function answer(form,out,result){
  const dialog=form.closest('dialog');out.textContent=JSON.stringify(result,null,2);out.hidden=false;delete form.dataset.payload;
  if(!dialog)return;
  if(result.dry_run===true||result.applied===false){out.scrollIntoView({block:'nearest'});return;}
  dialog.dataset.stale='1';dialog.classList.add('answered');dialog.scrollTop=0;
  const secret=result.token||result.secret||result.client_secret;
  if(secret){const box=node('div',{className:'dialog-secret'},node('strong',{textContent:'지금 한 번만 보입니다. 복사해 안전한 곳에 보관하십시오.'}),node('code',{textContent:secret}));out.before(box);}
  for(const close of dialog.querySelectorAll('.dialog-buttons [data-dialog-close]')){close.textContent='닫기';close.focus();}
}
// what was saved is no longer unsaved input: leaving for the new page must not ask about it
const saved=form=>document.dispatchEvent(new CustomEvent('configuration-saved',{detail:form}));
async function done(form,{message,link,button,result}={}){
  const what=about(result),text=message||form.dataset.done||(what?`${object(what)} `:'')+spoken(button),dialog=form.closest('dialog');
  release(form);saved(form);
  const wait=held;held=null;
  if(dialog?.open){delete dialog.dataset.stale;dialog.close();}
  if(!wait){await refresh(text,link);return;}
  // the setting has to be checked, and perhaps approved, before it applies (ADR-085): go on right here
  const box=await page(wait,'setting-change');
  box?.addEventListener('close',()=>{if(!box.dataset.sent)say('바꾼 내용을 아직 적용하지 않았습니다.',{url:wait,text:'이어서 하기'});});
}
document.addEventListener('configuration-saved',event=>{typed.delete(event.detail);const box=event.detail.closest('dialog');if(box)box.dataset.sent='1';});
// a page of its own that was opened over a list ([data-stay]): the list stays, with a link to the new entry
const go=(form,url,button,result)=>{const to=new URL(url,location.origin);if('stay' in form.dataset&&form.closest('dialog'))done(form,{button,result,link:{url,text:'등록한 내용 열기',fresh:true}});else if(!held&&(to.pathname!==location.pathname||to.search!==location.search)){saved(form);location.assign(url);}else done(form,{button,result});};

document.addEventListener('DOMContentLoaded',()=>{ // after the deferred scripts
  let place=null;try{place=JSON.parse(sessionStorage.getItem(KEEP));sessionStorage.removeItem(KEEP);}catch(e){}
  if(place&&place.path===location.pathname+location.search){
    for(const [key,el] of folds(main()))if(place.open.includes(key))el.open=true;
    scrollTo({top:place.top,behavior:'instant'});say(place.message,place.link);return;
  }
  const auto=document.querySelector('dialog[data-dialog-auto]');if(auto&&!opened().length)show(auto);
});
// the server names a value by its key: say what the person sees on the form instead
function words(form,message){
  return message.replace(/\b[a-z][a-z0-9_]*\b/g,key=>{
    const field=[...form.elements].find(x=>x.type!=='hidden'&&(x.dataset.field===key||x.dataset.value===key||x.dataset.json===key||x.name===key));
    const box=field&&(field.type==='radio'?field.closest('fieldset')?.querySelector('legend'):field.closest('label'));
    const text=box&&[...box.childNodes].filter(x=>x.nodeType===3).map(x=>x.textContent).join(' ').replace(/[\s*]+/g,' ').trim();
    return text?`‘${text}’`:key;
  });
}
// a refusal in the form; when the server names a page where it can be allowed (표준 예외 신청), a link leads there
function refused(box,text,details){
  box.replaceChildren(document.createTextNode(text));
  const url=details?.exception_url||(details?.exception&&details?.url);
  if(url&&/^\/(?!\/)/.test(url)){
    const link=node('a',{href:url,textContent:details.exception_url?'표준 예외 신청':`${details.exception} 보기`});
    if(details.exception_url)link.addEventListener('click',event=>{if(!event.ctrlKey&&!event.metaKey&&!event.shiftKey)box.closest('form')?.reset();}); // the page it opens has what was typed
    box.append(' ',link);
  }
  box.hidden=false;
}
return {all,ready,words,show,refused,page,ask,say,refresh,done,go,hold:url=>{held=url;},busy,answer,
  // for a dialog that keeps showing what it saved: the page is brought up to date when it closes
  stale:form=>{const dialog=form.closest('dialog');if(dialog)dialog.dataset.stale='1';}};
})();
