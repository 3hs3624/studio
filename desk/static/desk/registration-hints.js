// Similar records and knowledge while a record is being written (U-04, ADR-073).
// [data-registration-hints=OBJECT][data-watch=selector]: the text of the watched inputs is sent when typing stops, and the
// section stays hidden while nothing is found. [data-text]: words that are there before anything is typed.
// ?channel=PHONE in the address preselects how the incident came in.
(()=>{'use strict';
const channel=document.querySelector('select[name="channel"]'),asked=new URLSearchParams(location.search).get('channel');
if(channel&&asked&&Array.from(channel.options).some(o=>o.value===asked))channel.value=asked;
desk.ready(root=>desk.all(root,'[data-registration-hints]').forEach(box=>{
  const inputs=Array.from(document.querySelectorAll(box.dataset.watch)),list=box.querySelector('ul');
  let timer,last='';
  const add=(label,url,note)=>{
    const item=document.createElement('li'),link=document.createElement('a');
    link.href=url;link.target='_blank';link.rel='noopener';link.textContent=label;item.append(link);
    if(note){const small=document.createElement('small');small.className='muted';small.textContent=' '+note;item.append(small);}
    list.append(item);
  };
  const look=async()=>{
    const text=[box.dataset.text||'',...inputs.map(i=>i.value)].join(' ').trim().slice(0,600);
    if(text===last)return;last=text;
    if(text.length<2){box.hidden=true;return;}
    try{
      const response=await fetch('/api/v1/recommendations/similar?'+new URLSearchParams({object:box.dataset.registrationHints,text}),{credentials:'same-origin'});
      if(!response.ok||text!==last)return;
      const found=await response.json();list.replaceChildren();
      found.similar.forEach(x=>add(x.label,x.url,x.status));found.knowledge.forEach(x=>add(x.label,x.url,'지식'));
      box.hidden=!list.children.length;
    }catch(error){box.hidden=true;} // a hint only: registration goes on without it
  };
  inputs.forEach(i=>i.addEventListener('input',()=>{clearTimeout(timer);timer=setTimeout(look,500);}));
  if(box.dataset.text)look();
}));
})();
