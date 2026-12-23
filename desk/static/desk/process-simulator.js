'use strict';
// Walks the workflow being edited, without the server and without a business record.
(()=>{
const dialog=document.getElementById('process-simulator'),opener=document.querySelector('[data-process-simulate]');if(!dialog||!opener)return;
const flow=document.getElementById('process-stage-flow')?JSON.parse(document.getElementById('process-stage-flow').textContent):null;
const openBox=dialog.querySelector('[data-simulator-open]'),log=dialog.querySelector('[data-simulator-log]');
const el=(tag,text)=>{const item=document.createElement(tag);if(text!==undefined)item.textContent=text;return item;};
const AUTO=['START','PARALLEL','JOIN','ACTION'];
let nodes,open,arrived,stage,forks,ended;
const statuses=id=>flow.stages.find(s=>s.id===id)?.statuses||[id];
const name=id=>[...flow.stages,...flow.endings].find(s=>s.id===id)?.name||id;
function note(text,error=false){const item=el('li',text);if(error)item.className='error';log.append(item);}
function enter(node){
 if(!flow||!node.stage||node.stage===stage)return true;
 if(stage){
  const here=statuses(stage),there=statuses(node.stage),move=flow.transitions.find(t=>t.sources.some(v=>here.includes(v))&&there.includes(t.to));
  if(!move){note(`${name(stage)}에서 ${name(node.stage)}(으)로 바꾸는 상태 전이가 없어 진행할 수 없습니다.`,true);return false;}
  const required=move.inputs.filter(i=>i.required).map(i=>i.label);
  note(`업무 단계 변경: ${name(stage)} → ${name(node.stage)} (${move.label})`+(required.length?` · 필수 입력: ${required.join(', ')}`:''));
 }else note(`업무 단계: ${name(node.stage)}`);
 stage=node.stage;return true;
}
function go(key,frames){
 for(let count=0;count<300;count++){
  const node=nodes.get(key);
  if(!node){note(`연결된 노드(${key||'미지정'})가 없습니다.`,true);return;}
  if(!enter(node))return;
  if(node.type==='END'){ended=true;note(`${node.label}: 종료`);return;}
  if(node.type==='PARALLEL'){const id=++forks;note(`${node.label}: ${node.branches.length}개 경로를 동시에 시작`);arrived.set(id,0);for(const branch of node.branches)go(branch,[...frames,{id,count:node.branches.length}]);return;}
  if(node.type==='JOIN'){const frame=frames.at(-1);if(!frame){note(`${node.label}: 병렬 구간 밖에서 합류했습니다.`,true);return;}arrived.set(frame.id,arrived.get(frame.id)+1);if(arrived.get(frame.id)<frame.count){note(`${node.label}: 다른 경로를 기다림`);return;}frames=frames.slice(0,-1);}
  if(!AUTO.includes(node.type)){open.push({node,frames});return;}
  key=node.next;
 }
 note('자동 노드만 반복되는 순환입니다.',true);
}
function choices(node){
 if(node.type==='CONDITION')return [['참',node.true],['거짓',node.false]];
 const list=[[node.type==='APPROVAL'?'승인':node.type==='TASK'?node.complete_label||'완료':'다음으로 진행',node.next]];
 if(node.type==='APPROVAL'||node.reject)list.push(['반려',node.reject||null]);
 if(node.timeout)list.push(['기한 초과',node.timeout]);
 return list;
}
function render(){
 openBox.replaceChildren();
 for(const step of open){
  const row=el('div');row.className='simulator-step';row.append(el('strong',step.node.label));
  for(const [text,target] of choices(step.node)){const button=el('button',text);button.type='button';button.className='secondary';button.addEventListener('click',()=>{open.splice(open.indexOf(step),1);note(`${step.node.label}: ${text}`);if(target===null){ended=true;open.length=0;note('반려로 종료');}else go(target,step.frames);render();});row.append(button);}
  openBox.append(row);
 }
 if(!open.length)openBox.append(el('p',ended?'흐름이 끝났습니다.':'더 진행할 수 없습니다. 아래 기록을 확인하십시오.'));
 log.lastElementChild?.scrollIntoView({block:'nearest'});
}
function restart(){
 let graph;try{graph=window.buildProcessGraph();}catch(reason){log.replaceChildren();openBox.replaceChildren(el('p',reason.message));return;}
 nodes=new Map(graph.nodes.map(n=>[n.key,n]));open=[];arrived=new Map();stage=null;forks=0;ended=false;log.replaceChildren();go(graph.start,[]);render();
}
opener.addEventListener('click',()=>{restart();dialog.showModal();});
dialog.querySelector('[data-simulator-close]').addEventListener('click',()=>dialog.close());
dialog.querySelector('[data-simulator-restart]').addEventListener('click',restart);
})();
