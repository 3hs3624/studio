'use strict';
// Draws a workflow as cards (ADR-103): one dashed area for every business stage, from top to bottom, and the steps of a stage
// from left to right. The workflow designer, the record screen and the run screen use the same drawing.
// draw(svg, model, options)
//   model   {start, nodes:[{key,label,type,stage,sub,badge:{text,tone},mark:{text,tone},when,state,note}], edges:[{from,to,kind}], lanes:[{id,name}]}
//           when: a line for the date or the deadline, given (also empty) for every step where records are shown
//   options {positions, selected, onSelect(key), onMove(positions), room}; positions: places the person chose by dragging;
//           room: width of a row before the next step starts a new one
// No library and no inline style: the content security policy allows neither.
window.workflowDiagram=(()=>{
const NS='http://www.w3.org/2000/svg',W=216,H=64,TALL=82,SMALL=46,GAP=40,ROW=16,FULL=1000,MAX=4000;
const LABEL={true:'참',false:'거짓',reject:'반려',timeout:'기한 초과'},AWAY=['reject','timeout'],LIGHT=['PARALLEL','JOIN'];
const ICON={START:'M5 3l12 7-12 7z',TASK:'M4 3h12v14H4zM7 7h6M7 10h6M7 13h4',APPROVAL:'M10 2l7 3v5c0 4-3 7-7 8-4-1-7-4-7-8V5zM7 10l2 2 4-4',CONDITION:'M10 2l8 8-8 8-8-8zM10 7v3.5M10 13v.5',PARALLEL:'M3 10h5M8 10l4-5h5M8 10l4 5h5',JOIN:'M3 5h5l4 5M3 15h5l4-5M12 10h5',WAIT:'M10 3a7 7 0 100 14 7 7 0 000-14zM10 6v4l3 2',SUBPROCESS:'M3 3h9v9H3zM8 12v5h9V8h-5',TRANSFER:'M3 7h12l-3-3M17 13H5l3 3',API:'M7 5l-5 5 5 5M13 5l5 5-5 5',ACTION:'M11 2L4 11h5l-1 7 7-9h-5z',END:'M10 3a7 7 0 100 14 7 7 0 000-14zM7 7h6v6H7z'};
const make=(name,attributes={},text)=>{const item=document.createElementNS(NS,name);for(const [key,value] of Object.entries(attributes))item.setAttribute(key,value);if(text!==undefined)item.textContent=text;return item;};
// Width of a text, before it is drawn: Korean letters are as wide as the font is high
const wide=(text,size)=>[...text].reduce((sum,c)=>sum+(c.codePointAt(0)>0x2e80?size:c===' '?size*.3:size*.6),0);
const cut=(text,size,room)=>{if(wide(text,size)<=room)return text;let out='';for(const c of text){if(wide(out+c+'…',size)>room)break;out+=c;}return out+'…';};
const group=(list,key)=>{const out=new Map();for(const item of list){const k=key(item);if(!out.has(k))out.set(k,[]);out.get(k).push(item);}return out;};
const edgesOf=node=>[...['next','true','false'].filter(k=>node[k]).map(k=>({from:node.key,to:node[k],kind:k})),...(node.branches||[]).map(to=>({from:node.key,to,kind:'branch'})),...AWAY.filter(k=>node[k]).map(k=>({from:node.key,to:node[k],kind:k}))];

// Stage of every step: conditions, forks and joins stand in the stage of the step before them.
function stagesOf(nodes,edges,start,first){
 const known=new Map(nodes.map(n=>[n.key,n])),out=group(edges,e=>e.from),lane=new Map(),pending=[[start,first]];
 while(pending.length){const [key,from]=pending.shift(),node=known.get(key);if(!node||lane.has(key))continue;const stage=node.stage||from;lane.set(key,stage);for(const e of out.get(key)||[])pending.push([e.to,stage]);}
 for(const node of nodes)if(!lane.has(node.key))lane.set(node.key,node.stage||first);
 return lane;
}
// Column of every step: the longest way to it; a way back does not count. Steps nothing leads to come last.
function ranksOf(nodes,edges,start){
 const out=group(edges,e=>e.from),mark=new Map(),order=[],back=new Set(),known=new Set(nodes.map(n=>n.key));
 const visit=root=>{const stack=[[root,0]];mark.set(root,1);while(stack.length){const top=stack.at(-1),list=out.get(top[0])||[];if(top[1]>=list.length){mark.set(top[0],2);order.push(top[0]);stack.pop();continue;}const e=list[top[1]++];if(!known.has(e.to))continue;if(mark.get(e.to)===1)back.add(e);else if(!mark.has(e.to)){mark.set(e.to,1);stack.push([e.to,0]);}}};
 const rank=new Map();let last=-1;
 for(const root of [start,...nodes.map(n=>n.key)]){
  if(!known.has(root)||mark.has(root))continue;
  const from=order.length;visit(root);rank.set(root,Math.max(rank.get(root)||0,last+1));
  for(const key of order.slice(from).reverse())for(const e of out.get(key)||[])if(!back.has(e)&&known.has(e.to))rank.set(e.to,Math.max(rank.get(e.to)??0,rank.get(key)+1));
  last=Math.max(...rank.values());
 }
 return rank;
}
const size=node=>LIGHT.includes(node.type)?[SMALL,SMALL]:[W,node.when===undefined?H:TALL];

function arrange(model,full=FULL){
 const {nodes,edges}=model,lanes=model.lanes?.length?model.lanes:[{id:'',name:''}],named=!!model.lanes?.length,rank=ranksOf(nodes,edges,model.start);
 const lane=named?stagesOf(nodes,edges,model.start,lanes[0].id):new Map(nodes.map(n=>[n.key,'']));
 const at=new Map(),bands=[],groups=[];
 for(const stage of lanes){
  const mine=nodes.filter(n=>lane.get(n.key)===stage.id);if(!mine.length)continue;
  const columns=[...group(mine,n=>rank.get(n.key))].sort((a,b)=>a[0]-b[0]).map(c=>c[1]),rows=[[]];let used=0;
  for(const column of columns){const w=Math.max(...column.map(n=>size(n)[0]));if(rows.at(-1).length&&used+w>full){rows.push([]);used=0;}rows.at(-1).push(column);used+=w+GAP;}
  const first=bands.length;for(const row of rows)bands.push({row,group:groups.length});groups.push({name:stage.name,first,last:bands.length-1});
 }
 // where the edges that leave the straight way run: beside the areas, left for a way back and right for a way ahead
 const spot=new Map();bands.forEach((band,b)=>band.row.forEach((column,c)=>column.forEach((n,i)=>spot.set(n.key,{b,c,i,n:column.length,end:c===band.row.length-1}))));
 const links=edges.filter(e=>spot.has(e.from)&&spot.has(e.to)),left=links.filter(e=>spot.get(e.to).b<spot.get(e.from).b).length;
 const x0=left?66+left*14:16,pad=named?22:0;let y=named?20:8,right=0;
 bands.forEach((band,b)=>{
  const starts=groups[band.group].first===b,tall=Math.max(...band.row.map(c=>c.reduce((sum,n)=>sum+size(n)[1],0)+(c.length-1)*ROW));let x=x0+pad;
  if(starts)groups[band.group].y=y;y+=starts?(named?32:12):54;band.top=y;band.bottom=y+tall;band.starts=starts;
  for(const column of band.row){const w=Math.max(...column.map(n=>size(n)[0])),h=column.reduce((sum,n)=>sum+size(n)[1],0)+(column.length-1)*ROW;let cy=y+(tall-h)/2;for(const n of column){const [nw,nh]=size(n);at.set(n.key,{x:x+(w-nw)/2,y:cy,w:nw,h:nh,left:x-GAP/2,right:x+w+GAP/2,...spot.get(n.key)});cy+=nh+ROW;}x+=w+GAP;}
  right=Math.max(right,x-GAP+pad);y+=tall;
  if(groups[band.group].last===b){y+=named?24:12;groups[band.group].h=y-groups[band.group].y;y+=named?48:0;}
 });
 // routes
 const used=new Map(),slot=name=>{const n=used.get(name)||0;used.set(name,n+1);return n;},drawn=[];let far=right;
 const above=b=>bands[b].top-(bands[b].starts&&named?50:24)-(slot('a'+b)%3)*8,below=b=>bands[b].bottom+8+(slot('b'+b)%3)*5;
 const fan=(name,p)=>p.w===SMALL?0:[0,36,-36,60,-60][slot(name)%5];
 const leave=p=>{if(p.i===p.n-1){const x=p.x+p.w/2+fan('o'+p.b+'.'+p.c,p);return {d:`M${x},${p.y+p.h}`,x};}return {d:`M${p.x+p.w},${p.y+p.h/2}H${p.right}`,x:p.right};};
 const reach=p=>{if(p.i===0){const x=p.x+p.w/2+fan('i'+p.b+'.'+p.c,p);return {x,d:`V${p.y-2}`};}return {x:p.left,d:`V${p.y+p.h/2}H${p.x-2}`};};
 // the short ways first: they keep the middle of a card
 const reachOf=e=>{const by=spot.get(e.to).b-spot.get(e.from).b;return by===1?0:by===0?1:by>1?2:3;};
 for(const e of [...links].sort((a,b)=>reachOf(a)-reachOf(b))){
  const s=at.get(e.from),t=at.get(e.to),sy=s.y+s.h/2,ty=t.y+t.h/2;let d,px,py;
  if(s.b===t.b&&t.c===s.c+1){const x=e.kind==='next'||AWAY.includes(e.kind)?t.left:s.right;d=Math.abs(sy-ty)<1?`M${s.x+s.w},${sy}H${t.x-2}`:`M${s.x+s.w},${sy}H${x}V${ty}H${t.x-2}`;px=Math.abs(sy-ty)<1?(s.x+s.w+t.x)/2:x;py=(sy+ty)/2;}
  else if(s.b===t.b){const out=leave(s),y1=below(s.b),bottom=t.i===t.n-1,x=bottom?t.x+t.w/2+(t.w===SMALL?0:-30):t.left;d=`${out.d}V${y1}H${x}`+(bottom?`V${t.y+t.h+2}`:`V${ty}H${t.x-2}`);px=(out.x+x)/2;py=y1;}
  else if(t.b===s.b+1){const out=leave(s),into=reach(t),y1=above(t.b);d=Math.abs(out.x-into.x)<1?`${out.d}${into.d}`:`${out.d}V${y1}H${into.x}${into.d}`;px=(out.x+into.x)/2;py=y1;}
  else if(t.b>s.b){const x=right+14+slot('right')*14,into=reach(t),y1=above(t.b);far=Math.max(far,x);if(s.end&&s.n===1){d=`M${s.x+s.w},${sy}H${x}`;px=x;py=sy+42;}else{const out=leave(s),y2=below(s.b);d=`${out.d}V${y2}H${x}`;px=out.x+40;py=y2;}d+=`V${y1}H${into.x}${into.d}`;}
  else{const n=slot('left'),x=x0-14-n*14,down=[0,14,-14,22,-22][slot('l'+e.from)%5];if(s.c===0)d=`M${s.x},${sy+down}H${x}`;else{const out=leave(s);d=`${out.d}V${below(s.b)}H${x}`;}
   if(t.c===0)d+=`V${ty+[0,-10,10,-20,20][slot('m'+e.to)%5]}H${t.x-2}`;else{const y1=below(t.b),bottom=t.i===t.n-1;d+=`V${y1}H${bottom?t.x+t.w/2-30:t.left}`+(bottom?`V${t.y+t.h+2}`:`V${ty}H${t.x-2}`);}
   px=x;py=bands[s.b].top-34-n*22;if(py<ty+12)py=(sy+ty)/2;}
  drawn.push({...e,d,px,py});
 }
 const boxes=named?groups.map(g=>({name:g.name,x:x0,y:g.y,w:right-x0,h:g.h})):[];
 return {at,drawn,boxes,width:Math.max(far,right)+(far>right?20:16),height:y-(named?30:0)};
}

// Places the person chose. A step added later stands below the step before it, where nothing else is.
function placed(model,positions){
 const at=new Map(),nodes=model.nodes,into=group(model.edges,e=>e.to),free=(x,y,w,h)=>![...at.values()].some(p=>x<p.x+p.w+12&&p.x<x+w+12&&y<p.y+p.h+12&&p.y<y+h+12);
 for(const n of nodes)if(positions[n.key]){const [w,h]=size(n);at.set(n.key,{...positions[n.key],w,h});}
 for(const n of nodes){if(at.has(n.key))continue;const before=(into.get(n.key)||[]).map(e=>at.get(e.from)).find(Boolean),[w,h]=size(n),x=before?before.x:40;let y=before?before.y+before.h+44:40;while(!free(x,y,w,h)&&y<MAX)y+=20;at.set(n.key,{x,y,w,h});}
 const drawn=[];let turn=0;
 for(const e of model.edges){
  const s=at.get(e.from),t=at.get(e.to);if(!s||!t)continue;const sx=s.x+s.w/2,sy=s.y+s.h/2,tx=t.x+t.w/2,ty=t.y+t.h/2;let d,px,py;
  if(t.x>=s.x+s.w-2){const x=(s.x+s.w+t.x)/2;d=Math.abs(sy-ty)<1?`M${s.x+s.w},${sy}H${t.x-2}`:`M${s.x+s.w},${sy}H${x}V${ty}H${t.x-2}`;px=x;py=(sy+ty)/2;}
  else if(t.y>=s.y+s.h+16){const y=(s.y+s.h+t.y)/2;d=Math.abs(sx-tx)<1?`M${sx},${s.y+s.h}V${t.y-2}`:`M${sx},${s.y+s.h}V${y}H${tx}V${t.y-2}`;px=(sx+tx)/2;py=y;}
  else{const x=Math.max(4,Math.min(s.x,t.x)-18-(turn++%3)*12);d=`M${s.x},${sy}H${x}V${ty+(AWAY.indexOf(e.kind)+1)*8}H${t.x-2}`;px=x;py=(sy+ty)/2;}
  drawn.push({...e,d,px,py});
 }
 // An area is drawn only while the areas stay apart from each other
 let boxes=[];
 if(model.lanes?.length){
  const lane=stagesOf(nodes,model.edges,model.start,model.lanes[0].id);
  for(const stage of model.lanes){const mine=nodes.filter(n=>lane.get(n.key)===stage.id).map(n=>at.get(n.key));if(!mine.length)continue;const x=Math.min(...mine.map(p=>p.x))-18,y=Math.min(...mine.map(p=>p.y))-24;boxes.push({name:stage.name,x,y,w:Math.max(...mine.map(p=>p.x+p.w))+18-x,h:Math.max(...mine.map(p=>p.y+p.h))+18-y});}
  if(boxes.some((a,i)=>boxes.some((b,j)=>j>i&&a.x<b.x+b.w&&b.x<a.x+a.w&&a.y<b.y+b.h&&b.y<a.y+a.h)))boxes=[];
 }
 const all=[...at.values()];
 return {at,drawn,boxes,width:Math.max(600,...all.map(p=>p.x+p.w+40)),height:Math.max(260,...all.map(p=>p.y+p.h+40)),free:true};
}

function draw(svg,model,options={}){
 const own=options.positions&&Object.keys(options.positions).length>0,plan=own?placed(model,options.positions):arrange(model,options.room),known=new Map(model.nodes.map(n=>[n.key,n]));
 // a step dragged to the edge keeps its area in view
 const minX=Math.min(0,...plan.boxes.map(b=>b.x-6)),minY=Math.min(0,...plan.boxes.map(b=>b.y-16)),width=Math.ceil(plan.width-minX),height=Math.ceil(plan.height-minY);
 svg.replaceChildren();svg.setAttribute('viewBox',`${minX} ${minY} ${width} ${height}`);svg.dataset.width=width;svg.dataset.height=height;svg.classList.add('fx');svg.setAttribute('role','group');
 const id='fx'+Math.random().toString(36).slice(2,8),defs=make('defs');
 for(const kind of ['on','away']){const marker=make('marker',{id:id+kind,viewBox:'0 0 8 8',refX:7,refY:4,markerWidth:7,markerHeight:7,orient:'auto'});marker.append(make('path',{d:'M0,0L8,4L0,8z',class:'fx-arrow '+kind}));defs.append(marker);}
 svg.append(defs);
 const running=model.nodes.some(n=>n.state),current=running?new Set(model.nodes.filter(n=>n.state==='now').map(n=>plan.at.get(n.key))):null;
 for(const box of plan.boxes){
  const here=current&&[...current].some(p=>p.x>=box.x&&p.x<=box.x+box.w&&p.y>=box.y&&p.y<=box.y+box.h),on=here||!running?' on':'',w=Math.ceil(wide(box.name,12))+22;
  svg.append(make('rect',{x:box.x,y:box.y,width:box.w,height:box.h,rx:6,class:'fx-area'+(here?' now':'')}),make('rect',{x:box.x+14,y:box.y-11,width:w,height:22,rx:3,class:'fx-tab'+on}),make('text',{x:box.x+14+w/2,y:box.y+4.5,'text-anchor':'middle',class:'fx-tab-text'+on},box.name));
 }
 const state=key=>known.get(key)?.state;
 for(const e of plan.drawn){
  const away=AWAY.includes(e.kind),passed=!running||(!away&&['done','now'].includes(state(e.to))&&state(e.from)==='done');
  svg.append(make('path',{d:e.d,class:`fx-line ${e.kind}${away?' away':''}${passed?'':' ahead'}`,'marker-end':`url(#${id}${away?'away':'on'})`}));
 }
 for(const e of plan.drawn){const text=LABEL[e.kind];if(!text)continue;const w=Math.ceil(wide(text,11))+14,away=AWAY.includes(e.kind)?' away':'';svg.append(make('rect',{x:e.px-w/2,y:e.py-9,width:w,height:18,rx:9,class:'fx-mark'+away}),make('text',{x:e.px,y:e.py+4,'text-anchor':'middle',class:'fx-mark-text'+away},text));}
 const focused=svg.contains(document.activeElement)||svg.dataset.refocus;delete svg.dataset.refocus;
 for(const node of model.nodes){
  const p=plan.at.get(node.key),light=LIGHT.includes(node.type),type=node.type in ICON?node.type:'TASK',live=!!options.onSelect;
  const g=make('g',{transform:`translate(${p.x},${p.y})`,class:`fx-card ${light||type==='CONDITION'?'light ':''}${node.state||''}${options.selected===node.key?' selected':''}${options.onMove?' movable':''}`,'aria-label':[node.label,node.sub,node.badge?.text,node.mark?.text,node.when].filter(Boolean).join(' · ')});
  g.dataset.node=node.key;g.setAttribute('role',live?'button':'img');if(live)g.setAttribute('tabindex','0');
  g.append(make('title',{},[node.label,node.sub,node.when,node.note].filter(Boolean).join('\n')),make('rect',{width:p.w,height:p.h,rx:5,class:'fx-box'}),make('path',{d:ICON[type],class:'fx-icon',transform:light?'translate(13,13)':'translate(13,22)'}));
  if(light)g.append(make('text',{x:p.w/2,y:-6,'text-anchor':'middle',class:'fx-sub'},cut(node.label,12,GAP+p.w)));
  else{
   const room=badge=>badge?Math.ceil(wide(badge.text,11.5))+14:0,bw=room(node.badge),mw=room(node.mark);
   const tag=(badge,w,y)=>w&&g.append(make('rect',{x:W-w-8,y,width:w,height:20,rx:2,class:'fx-badge '+badge.tone}),make('text',{x:W-8-w/2,y:y+14,'text-anchor':'middle',class:'fx-badge-text '+badge.tone},badge.text));
   g.append(make('text',{x:43,y:27,class:'fx-name'},cut(node.label,14,W-54-(bw?bw+4:0))),make('text',{x:43,y:47,class:'fx-sub'},cut(node.sub||'',12,W-52-(mw?mw+4:0))));
   if(node.when)g.append(make('text',{x:43,y:67,class:'fx-sub fx-when'},cut(node.when,12,W-52)));
   tag(node.badge,bw,11);tag(node.mark,mw,34);
  }
  svg.append(g);if(live)handle(svg,g,node.key,plan,options);
  if(live&&focused&&options.selected===node.key)g.focus({preventScroll:true});
 }
 return plan;
}
const limit=value=>Math.max(0,Math.min(MAX,Math.round(value)));
function handle(svg,g,key,plan,options){
 // The first move keeps every other step where it is seen now
 const all=()=>Object.fromEntries([...plan.at].map(([k,p])=>[k,{x:limit(p.x),y:limit(p.y)}])),p=plan.at.get(key);let drag=null,moved=false;
 g.addEventListener('click',()=>{if(moved){moved=false;return;}options.onSelect(key);});
 if(options.onMove){
  g.addEventListener('pointerdown',event=>{if(event.button)return;drag={x:event.clientX,y:event.clientY};moved=false;});
  g.addEventListener('pointermove',event=>{if(!drag)return;const scale=svg.viewBox.baseVal.width/svg.getBoundingClientRect().width,dx=event.clientX-drag.x,dy=event.clientY-drag.y;if(!moved&&Math.hypot(dx,dy)<4)return;if(!moved){moved=true;g.setPointerCapture(event.pointerId);g.classList.add('moving');}drag.to={x:limit(p.x+dx*scale),y:limit(p.y+dy*scale)};g.setAttribute('transform',`translate(${drag.to.x},${drag.to.y})`);});
  const stop=()=>{const to=drag?.to;drag=null;if(moved&&to)options.onMove({...all(),[key]:to});};
  g.addEventListener('pointerup',stop);g.addEventListener('pointercancel',stop);
 }
 g.addEventListener('keydown',event=>{
  if(['Enter',' '].includes(event.key)){event.preventDefault();options.onSelect(key);return;}
  const step={ArrowLeft:[-20,0],ArrowRight:[20,0],ArrowUp:[0,-20],ArrowDown:[0,20]}[event.key];
  if(step&&options.onMove){event.preventDefault();svg.dataset.refocus='1';options.onMove({...all(),[key]:{x:limit(p.x+step[0]),y:limit(p.y+step[1])}},key);}
 });
}

// Buttons above the drawing: smaller, larger, all of it. `box` scrolls; until a size is chosen the drawing fits its width.
function zoom(tools,box,svg){
 let chosen=null;const text=tools.querySelector('[data-zoom-value]');
 const fit=()=>Math.min(1,Math.max(.5,(box.clientWidth-34)/svg.dataset.width));
 const apply=()=>{if(!svg.dataset.width||!box.clientWidth)return;const scale=chosen??fit();svg.setAttribute('width',Math.round(svg.dataset.width*scale));svg.setAttribute('height',Math.round(svg.dataset.height*scale));text.textContent=Math.round(scale*100)+'%';};
 const step=by=>{chosen=Math.min(2,Math.max(.3,Math.round(((chosen??fit())+by)*10)/10));apply();};
 tools.querySelector('[data-zoom=out]').addEventListener('click',()=>step(-.1));tools.querySelector('[data-zoom=in]').addEventListener('click',()=>step(.1));tools.querySelector('[data-zoom=fit]').addEventListener('click',()=>{chosen=null;apply();});
 new ResizeObserver(()=>{if(chosen===null)apply();}).observe(box);
 return apply;
}
// Drawings that only show something: the record screen and the run screen
window.desk?.ready(root=>{
 for(const part of desk.all(root,'[data-workflow-diagram]')){
  if(part.dataset.bound)continue;part.dataset.bound='1';
  const svg=part.querySelector('svg'),box=part.querySelector('.process-canvas'),model=JSON.parse(part.querySelector('script[type="application/json"]').textContent);
  const fit=zoom(part.querySelector('.diagram-tools'),box,svg);let narrow=null;
  const show=()=>{const room=box.clientWidth<700?Math.max(W,box.clientWidth-100):FULL;if(!box.clientWidth||narrow===room)return;const first=narrow===null;narrow=room;draw(svg,model,{room});fit();if(first)current();};
  // the step that is going on is in view as soon as the drawing is seen
  const current=()=>{const now=svg.querySelector('.fx-card.now');if(!now)return;const a=now.getBoundingClientRect(),b=box.getBoundingClientRect();if(a.bottom>b.bottom)box.scrollTop+=a.bottom-b.bottom+Math.min(80,b.height/4);};
  new ResizeObserver(show).observe(box);show();
 }
});
return {draw,zoom,stagesOf,edgesOf};
})();
