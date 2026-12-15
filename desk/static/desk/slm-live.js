// Realtime SLM board (ADR-032): refreshes contract summaries and KPI rows from the live API every minute.
(()=>{'use strict';
const status=document.getElementById('slm-live-asof');
if(!status)return;
const cell=(text,small)=>{const td=document.createElement('td');td.textContent=text;if(small){const s=document.createElement('small');s.textContent=small;td.append(s);}return td;};
const dash=(v)=>v===null||v===undefined||v===''?'—':v;
const refresh=async()=>{
  try{
    const response=await fetch(status.dataset.url,{credentials:'same-origin',headers:{'Accept':'application/json'}});
    if(!response.ok)throw new Error(String(response.status));
    const board=await response.json();
    // contracts activated, closed or renewed since the page loaded: reload so the section set matches
    const shown=Array.from(document.querySelectorAll('[data-contract]')).map(el=>el.id).sort().join(',');
    if(shown!==board.items.map(c=>c.id).sort().join(',')){location.reload();return;}
    board.items.forEach(c=>{
      const section=document.getElementById(c.id);
      if(!section)return;
      section.querySelector('[data-summary]').textContent=`현재 점수 ${dash(c.score)}${c.score?'점 · '+c.grade:''} · 반영 가중치 ${dash(c.coverage)}% · 미달 ${c.below} · 최소 충족 ${c.minimum} · 위험 ${c.at_risk} · 위반 ${c.breached}`;
      const body=section.querySelector('[data-lines]');
      body.replaceChildren(...c.lines.map(l=>{
        const tr=document.createElement('tr');
        const badge=document.createElement('span');badge.className='badge '+l.level;badge.textContent=l.level_label;
        const level=document.createElement('td');level.append(badge);
        tr.append(cell(l.service),cell(l.kpi,`${l.code} · ${l.scope}`),cell(`${l.period_start} ~ ${l.period_end}`),cell(`${dash(l.value)} ${l.unit}`),
          cell(`${l.target} / ${l.minimum}`),cell(dash(l.score)),level,cell(l.at_risk===undefined?'—':`${l.at_risk} / ${l.breached}`),cell(l.source));
        return tr;}));
    });
    status.querySelector('time').textContent=board.as_of.slice(0,19);
  }catch(reason){status.querySelector('time').textContent+=' (갱신 실패)';}
};
setInterval(refresh,60000);
})();
