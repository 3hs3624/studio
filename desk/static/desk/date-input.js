'use strict';
// Dates are typed or chosen (ADR-095): 20261228 becomes 2026-12-28, a day that does not exist is refused at once, and the
// calendar starts on Sunday and marks today and the chosen day. The field keeps its name, value and events, so the forms
// read it as before: 2026-12-28 or 2026-12-28 21:05. Without a script the browser's own date field stays.
(()=>{
const pad=n=>String(n).padStart(2,'0'),iso=(y,m,d)=>`${y}-${pad(m)}-${pad(d)}`;
const real=(y,m,d)=>{const at=new Date(Date.UTC(y,m-1,d));return y>=1900&&y<=2999&&at.getUTCMonth()===m-1&&at.getUTCDate()===d;};
// {value} of a complete entry, {error} of a wrong one
const read=(raw,timed)=>{
  const text=raw.trim().replace('T',' ');if(!text)return {value:''};
  const parts=text.match(/^(\d{4})[-./]?(\d{1,2})[-./]?(\d{1,2})(?:\s*(\d{1,2}):?(\d{2})(?::\d{2}(?:\.\d+)?)?)?$/);
  if(!parts)return {error:timed?'2026-12-28 21:05 형식으로 입력하십시오.':'2026-12-28 형식으로 입력하십시오.'};
  const [y,m,d]=parts.slice(1,4).map(Number);
  if(!real(y,m,d))return {error:'없는 날짜입니다.'};
  if(!timed)return {value:iso(y,m,d)};
  if(parts[4]===undefined)return {value:iso(y,m,d)+' ',error:'시각을 입력하십시오. 예: 21:05'};
  if(+parts[4]>23||+parts[5]>59)return {error:'없는 시각입니다.'};
  return {value:`${iso(y,m,d)} ${pad(+parts[4])}:${parts[5]}`};
};
const outside=(input,day)=>input.dataset.min&&day<input.dataset.min.slice(0,10)||input.dataset.max&&day>input.dataset.max.slice(0,10);
const check=input=>{
  const timed='timed' in input.dataset,found=read(input.value,timed);
  if(found.value!==undefined&&found.value!==input.value)input.value=found.value;
  const wrong=found.error||(found.value&&outside(input,found.value)?`${input.dataset.min?input.dataset.min.slice(0,10)+' 이후':''}${input.dataset.min&&input.dataset.max?', ':''}${input.dataset.max?input.dataset.max.slice(0,10)+' 이전':''}만 입력할 수 있습니다.`:'');
  input.setCustomValidity(wrong||'');
  return !wrong;
};
const make=(tag,values={},...children)=>{const el=Object.assign(document.createElement(tag),values);el.append(...children);return el;};
let shown=null;
const close=back=>{if(!shown)return;const {panel,input}=shown;shown=null;panel.remove();if(back)input.focus();};
const open=(input,button)=>{
  if(shown?.input===input){close(true);return;}
  close();
  const now=document.body.dataset.today||iso(new Date().getFullYear(),new Date().getMonth()+1,new Date().getDate());
  const timed='timed' in input.dataset,chosen=read(input.value,timed).value?.slice(0,10)||'';
  let [year,month]=(chosen||now).split('-').map(Number),at=chosen||now;
  const title=make('strong'),days=make('div',{className:'date-days'}),head=make('div',{className:'date-head'});
  const panel=make('div',{className:'date-panel'});panel.setAttribute('role','dialog');panel.setAttribute('aria-label','날짜 선택');title.setAttribute('aria-live','polite');
  const pick=day=>{
    const time=timed?input.value.replace('T',' ').split(' ')[1]||'':'';
    input.value=timed?`${day} ${time}`:day;check(input);
    input.dispatchEvent(new Event('input',{bubbles:true}));input.dispatchEvent(new Event('change',{bubbles:true}));close(true);
    if(timed&&!time)input.setSelectionRange(11,11);
  };
  const draw=focus=>{
    title.textContent=`${year}년 ${month}월`;
    const first=new Date(Date.UTC(year,month-1,1)).getUTCDay(),length=new Date(Date.UTC(year,month,0)).getUTCDate();
    days.replaceChildren(...['일','월','화','수','목','금','토'].map(x=>make('span',{textContent:x})),...Array.from({length:first},()=>make('span')),...Array.from({length},(_,i)=>{
      const day=iso(year,month,i+1),cell=make('button',{type:'button',textContent:i+1,disabled:!!outside(input,day),tabIndex:day===at?0:-1});
      cell.dataset.day=day;cell.setAttribute('aria-label',day+(day===now?' 오늘':''));if(day===now)cell.className='today';if(day===chosen)cell.setAttribute('aria-pressed','true');
      cell.addEventListener('click',()=>pick(day));return cell;
    }));
    if(focus)days.querySelector(`[data-day="${at}"]`)?.focus();
  };
  const go=(months,focus)=>{const d=new Date(Date.UTC(year,month-1+months,1));year=d.getUTCFullYear();month=d.getUTCMonth()+1;at=iso(year,month,1);draw(focus);};
  const move=(text,label,months)=>{const b=make('button',{type:'button',textContent:text});b.setAttribute('aria-label',label);b.addEventListener('click',()=>go(months));return b;};
  head.append(move('«','이전 해',-12),move('‹','이전 달',-1),title,move('›','다음 달',1),move('»','다음 해',12));
  const today=make('button',{type:'button',className:'link-button',textContent:'오늘',disabled:!!outside(input,now)});today.addEventListener('click',()=>pick(now));
  const none=make('button',{type:'button',className:'link-button',textContent:'지우기',hidden:input.required});none.addEventListener('click',()=>{input.value='';check(input);input.dispatchEvent(new Event('change',{bubbles:true}));close(true);});
  panel.append(head,days,make('div',{className:'date-foot'},today,none));
  days.addEventListener('keydown',event=>{
    const step={ArrowLeft:-1,ArrowRight:1,ArrowUp:-7,ArrowDown:7}[event.key];
    if(event.key==='PageUp'||event.key==='PageDown'){event.preventDefault();go(event.key==='PageUp'?-1:1,true);return;}
    if(!step)return;event.preventDefault();
    const d=new Date(at+'T00:00:00Z');d.setUTCDate(d.getUTCDate()+step);at=d.toISOString().slice(0,10);[year,month]=at.split('-').map(Number);draw(true);
  });
  panel.addEventListener('keydown',event=>{if(event.key==='Escape'){event.preventDefault();event.stopPropagation();close(true);}});
  shown={panel,input,button};button.after(panel);draw(true);
  const edge=panel.getBoundingClientRect();if(edge.right>innerWidth-8)panel.style.setProperty('right','0');if(edge.right>innerWidth-8)panel.style.setProperty('left','auto');
};
// Two dates of one period: the end is not before the start.
const ordered=form=>{
  let good=true;
  for(const [a,b] of [['from','to'],['starts_on','ends_on'],['starts_at','ends_at'],['planned_start','planned_end'],['actual_start','actual_end'],['starts','ends']]){
    const start=form.querySelector(`[name="${a}"][data-date]`),end=form.querySelector(`[name="${b}"][data-date]`);
    if(start?.value&&end?.value&&check(start)&&check(end)&&end.value<start.value){end.setCustomValidity('종료가 시작보다 앞섭니다.');good=false;}
  }
  return good;
};
const fit=input=>{
  const timed=input.type==='datetime-local',value=input.value;
  const box=make('span',{className:'date-box'}),button=make('button',{type:'button',className:'date-open'});
  button.setAttribute('aria-label',`${input.getAttribute('aria-label')||input.closest('label')?.firstChild?.textContent.trim()||'날짜'} 달력 열기`);
  for(const name of ['min','max'])if(input.getAttribute(name)){input.dataset[name]=input.getAttribute(name);input.removeAttribute(name);}
  input.type='text';input.inputMode='numeric';input.autocomplete='off';input.maxLength=26;input.placeholder=timed?'2026-12-28 21:05':'2026-12-28';if(timed)input.dataset.timed='';input.dataset.date='';
  input.value=value.replace('T',' ');input.defaultValue=input.value;
  input.before(box);box.append(input,button);
  input.addEventListener('change',()=>check(input));input.addEventListener('input',()=>{if(/^\d{8}$/.test(input.value))check(input);else if(input.value.length>=(timed?16:10))check(input);else input.setCustomValidity('');});
  button.addEventListener('click',event=>{event.preventDefault();if(!input.disabled&&!input.readOnly)open(input,button);});
  input.addEventListener('keydown',event=>{if(event.key==='ArrowDown'&&event.altKey){event.preventDefault();open(input,button);}});
  // an entry that is not finished is refused when the form is sent, also when the field was never left
  input.form?.addEventListener('submit',event=>{if(!check(input)||!ordered(input.form)){event.preventDefault();event.stopImmediatePropagation();input.form.reportValidity();}},true);
};
const all=root=>root.querySelectorAll?.('input[type=date],input[type=datetime-local]').forEach(fit);
all(document);
new MutationObserver(list=>{for(const change of list)for(const node of change.addedNodes){if(node.matches?.('input[type=date],input[type=datetime-local]'))fit(node);else all(node);}}).observe(document.body,{childList:true,subtree:true});
document.addEventListener('click',event=>{if(shown&&!shown.panel.contains(event.target)&&event.target!==shown.button&&document.contains(event.target))close();});
document.addEventListener('change',event=>{if(event.target.form&&'date' in event.target.dataset)ordered(event.target.form);});
})();
