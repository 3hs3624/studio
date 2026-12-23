'use strict';
// Record side panel: stages, comments, history and workflow as vertical tabs on its left edge. Folding the panel widens the
// record body (the grid drops the side column); the state is kept per browser.
(()=>{
 const KEY='studio.recordSideTabs.collapsed',TAB='studio.recordSideTabs.tab';
 for(const panel of document.querySelectorAll('[data-side-tabs]')){
  if(panel.dataset.bound)continue;panel.dataset.bound='1';
  const tabs=[...panel.querySelectorAll('[role=tab]')],toggle=panel.querySelector('[data-side-toggle]'),grid=panel.closest('[data-detail-grid]');
  const setCollapsed=(collapsed,remember=true)=>{
   panel.classList.toggle('collapsed',collapsed);if(grid)grid.classList.toggle('side-collapsed',collapsed);
   toggle.setAttribute('aria-expanded',String(!collapsed));
   const label=collapsed?'펼치기':'접기';
   toggle.title=label;toggle.setAttribute('aria-label',`오른쪽 패널 ${label}`);
   toggle.firstElementChild.textContent=collapsed?'‹':'›';
   if(remember){try{localStorage.setItem(KEY,collapsed?'1':'0');}catch(e){}}
  };
  const activate=(tab,focus=false,remember=true)=>{
   for(const t of tabs){const selected=t===tab;t.setAttribute('aria-selected',String(selected));t.tabIndex=selected?0:-1;document.getElementById(t.getAttribute('aria-controls')).hidden=!selected;}
   panel.querySelector('.side-body').scrollTop=0;
   if(panel.classList.contains('collapsed'))setCollapsed(false);
   if(remember){try{sessionStorage.setItem(TAB,tab.id);}catch(e){}}
   if(focus)tab.focus();
  };
  for(const tab of tabs){
   tab.addEventListener('click',()=>activate(tab));
   tab.addEventListener('keydown',e=>{let i=tabs.indexOf(tab);
    if(e.key==='ArrowDown')i=(i+1)%tabs.length;else if(e.key==='ArrowUp')i=(i+tabs.length-1)%tabs.length;else if(e.key==='Home')i=0;else if(e.key==='End')i=tabs.length-1;else return;
    e.preventDefault();activate(tabs[i],true);});
  }
  toggle.addEventListener('click',()=>setCollapsed(!panel.classList.contains('collapsed')));
  // A required field in a folded panel must become visible when the form is submitted.
  panel.addEventListener('invalid',()=>setCollapsed(false),true);
  let stored=null,last=null;try{stored=localStorage.getItem(KEY);last=sessionStorage.getItem(TAB);}catch(e){}
  setCollapsed(stored==='1',false);
  // after a comment is posted the page reloads: reopen the tab the user was working in (this browser tab only)
  const previous=tabs.find(t=>t.id===last);if(previous&&stored!=='1')activate(previous,false,false);
 }
})();
