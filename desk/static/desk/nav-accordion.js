/* Left menu accordion: each menu group folds on its heading; folded groups are remembered per browser.
   The group holding the current page always opens so the user can see where they are. */
(()=>{'use strict';
 const KEY='studio.navGroups.v1',groups=[...document.querySelectorAll('.sidebar [data-nav-group]')];
 if(!groups.length)return;
 let folded={};try{folded=JSON.parse(localStorage.getItem(KEY))||{};}catch(_){folded={};}
 const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(folded));}catch(_){}};
 const set=(group,open,remember=true)=>{
  const button=group.querySelector('.nav-group-toggle'),links=group.querySelector('.nav-group-links');
  button.setAttribute('aria-expanded',String(open));links.hidden=!open;group.classList.toggle('folded',!open);
  if(remember){if(open)delete folded[group.dataset.navGroup];else folded[group.dataset.navGroup]=1;}
 };
 for(const group of groups){
  const current=group.querySelector('[aria-current=page]');
  set(group,!!current||!folded[group.dataset.navGroup],false);
  group.querySelector('.nav-group-toggle').addEventListener('click',()=>{set(group,group.classList.contains('folded'));save();});
 }
 for(const button of document.querySelectorAll('[data-nav-all]'))
  button.addEventListener('click',()=>{const open=button.dataset.navAll==='expand';for(const g of groups)set(g,open);save();});
})();
