/* Left menu groups. Open menu: each group folds on its heading, remembered per browser; the group holding the current page
   always opens so the user can see where they are. Folded menu (sidebar.js, ADR-114): only the icons of the groups are seen,
   and one group at a time shows its name with its links beside its icon: while the mouse is on it, or until it is closed when
   it was opened by click, touch or keyboard. A group closed in the open menu opens beside its icon like any other. */
(()=>{'use strict';
 const KEY='studio.navGroups.v1',menu=document.getElementById('primary-navigation'),groups=[...document.querySelectorAll('.sidebar [data-nav-group]')];
 if(!groups.length)return;
 let folded={};try{folded=JSON.parse(localStorage.getItem(KEY))||{};}catch(_){folded={};}
 const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(folded));}catch(_){}};
 const rail=()=>document.body.classList.contains('sidebar-collapsed');
 const headOf=group=>group.querySelector('.nav-group-toggle'),boxOf=group=>group.querySelector('.nav-group-links'),linksOf=group=>[...boxOf(group).querySelectorAll('a')];
 const set=(group,open,remember=true)=>{
  boxOf(group).hidden=!open&&!rail();group.classList.toggle('folded',!open);
  if(!rail())headOf(group).setAttribute('aria-expanded',String(open));
  if(remember){if(open)delete folded[group.dataset.navGroup];else folded[group.dataset.navGroup]=1;}
 };

 // --- folded menu
 let shown=null,pinned=false,timer=0;
 const later=(fn,wait)=>{clearTimeout(timer);timer=setTimeout(fn,wait);};
 function place(){ // beside its icon, moved up where the window ends
  const box=boxOf(shown),top=headOf(shown).getBoundingClientRect().top;
  box.style.setProperty('--rail-top',Math.max(56,Math.min(top,innerHeight-8-box.offsetHeight))+'px');
 }
 function close(){
  clearTimeout(timer);if(!shown)return;
  shown.classList.remove('rail-open');headOf(shown).setAttribute('aria-expanded',String(!rail()&&!shown.classList.contains('folded')));shown=null;pinned=false;
 }
 function open(group,pin){
  clearTimeout(timer);if(shown!==group){close();shown=group;group.classList.add('rail-open');headOf(group).setAttribute('aria-expanded','true');place();}
  pinned=pinned||pin;
 }
 const step=(list,from,key)=>list[key==='Home'?0:key==='End'?list.length-1:(list.indexOf(from)+(key==='ArrowDown'?1:-1)+list.length)%list.length];
 function keys(event,group){
  const head=headOf(group),inside=boxOf(group).contains(event.target);
  if(['ArrowDown','ArrowUp','Home','End'].includes(event.key))(inside?step(linksOf(group),event.target,event.key):step(groups.map(headOf),head,event.key))?.focus();
  else if(event.key==='ArrowRight'&&!inside){open(group,true);linksOf(group)[0]?.focus();}
  else if(event.key==='ArrowLeft'&&inside){head.focus();close();}
  else return;
  event.preventDefault();
 }
 document.addEventListener('keydown',event=>{if(event.key==='Escape'&&shown){if(shown.contains(document.activeElement))headOf(shown).focus();close();}});
 document.addEventListener('pointerdown',event=>{if(shown&&!shown.contains(event.target))close();});
 menu.addEventListener('scroll',()=>{if(shown)place();});
 window.addEventListener('resize',close);
 function arrange(){close();for(const group of groups){const folded=group.classList.contains('folded');boxOf(group).hidden=folded&&!rail();headOf(group).setAttribute('aria-expanded',String(!rail()&&!folded));}}
 document.addEventListener('desk:sidebar',arrange);

 for(const group of groups){
  set(group,!!group.querySelector('[aria-current=page]')||!folded[group.dataset.navGroup],false);
  headOf(group).addEventListener('click',event=>{
   if(!rail()){set(group,group.classList.contains('folded'));save();return;}
   if(shown===group&&pinned){close();return;}
   open(group,true);if(!event.detail)linksOf(group)[0]?.focus(); // pressed with the keyboard
  });
  group.addEventListener('pointerenter',event=>{if(rail()&&event.pointerType!=='touch'&&!(pinned&&shown!==group))later(()=>open(group,false),80);});
  group.addEventListener('pointerleave',event=>{if(event.pointerType!=='touch'){clearTimeout(timer);if(shown===group&&!pinned)later(close,250);}});
  group.addEventListener('focusout',event=>{if(shown===group&&event.relatedTarget&&!group.contains(event.relatedTarget))close();});
  group.addEventListener('keydown',event=>{if(rail())keys(event,group);});
 }
 arrange();
 for(const button of document.querySelectorAll('[data-nav-all]'))
  button.addEventListener('click',()=>{const all=button.dataset.navAll==='expand';for(const g of groups)set(g,all);save();});
})();
