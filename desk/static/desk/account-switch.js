'use strict';
// 통합테스트 계정 전환 (ADR-100): in the top bar, closer together as the window gets narrower, and on top of the page where it does not fit.
(()=>{
const box=document.getElementById('account-switch'),bar=document.querySelector('.topbar'),main=document.getElementById('main');
if(!box||!bar||!main)return;
const account=bar.querySelector('.account'),parts=[bar,...bar.querySelectorAll('.header-start,.system-tabs')];
const fits=()=>parts.every(el=>el.scrollWidth<=el.clientWidth);
const place=()=>{
 const focused=box.contains(document.activeElement)?document.activeElement:null;
 account.before(box);bar.classList.remove('compact','tight');
 for(const step of ['compact','tight'])if(!fits())bar.classList.add(step);
 if(!fits()){bar.classList.remove('compact','tight');main.before(box);}  // not inside #main, which is drawn again after a save
 if(focused&&document.activeElement!==focused)focused.focus();
};
let width=0;
const check=()=>{if(innerWidth!==width){width=innerWidth;place();}};
check();addEventListener('resize',check);document.fonts?.ready.then(place);
})();
