'use strict';
// Record body stage groups (접수·승인·배정·처리·이관): each group folds; folded groups are remembered per screen type.
(()=>{
 const groups=[...document.querySelectorAll('details[data-stage-group]')];
 if(!groups.length)return;
 const app=document.querySelector('[data-generated-app]')?.dataset.generatedApp||'record',KEY=`studio.stageGroups.${app}`;
 let folded={};try{folded=JSON.parse(localStorage.getItem(KEY))||{};}catch(_){folded={};}
 const save=()=>{try{localStorage.setItem(KEY,JSON.stringify(folded));}catch(_){}};
 for(const g of groups){
  if(folded[g.dataset.stageGroup])g.open=false;
  g.addEventListener('toggle',()=>{if(g.open)delete folded[g.dataset.stageGroup];else folded[g.dataset.stageGroup]=1;save();});
  // a required field inside a folded group must be visible when its form is submitted
  g.addEventListener('invalid',()=>{g.open=true;},true);
 }
 for(const b of document.querySelectorAll('[data-stage-all]'))b.addEventListener('click',()=>{for(const g of groups)g.open=b.dataset.stageAll==='open';});
})();
