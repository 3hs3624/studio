// Conditions made by choosing 항목, 비교 and 값 (ADR-118). textarea[data-condition-builder=<id of the JSON with the fields>] stays the
// value that is sent; the editor above it reads and writes it. What the editor cannot show (not, ref, nesting, two fields) stays JSON.
(()=>{'use strict';
if(window.deskConditionBuilder)return;window.deskConditionBuilder=true;
const el=(tag,attrs={},...children)=>{
  const node=document.createElement(tag);
  for(const [k,v] of Object.entries(attrs)){if(k==='text')node.textContent=v;else if(k in node&&typeof v!=='string')node[k]=v;else node.setAttribute(k,v);}
  node.append(...children.filter(Boolean));return node;
};
const DAYS=[['days_ago','n일 이상 지남'],['last_days','지난 n일 이내'],['next_days','앞으로 n일 이내']];
const FILLED=[['not_empty','값이 있음'],['empty','값이 없음']];
const NUMBERS=[['eq','같음'],['ne','다름'],['gte','이상'],['lte','이하'],['gt','초과'],['lt','미만']];
const TEXTS=[['contains','포함'],['starts_with','시작'],['eq','같음'],['ne','다름']];
const PEOPLE=[['ME:eq','나'],['ME:ne','나 아님'],['MY_GROUP_MEMBERS:in','내 작업그룹 사람'],['MY_DEPARTMENT:in','내 부서 사람']];
const kind=f=>f.options.length?'pick':['date','datetime'].includes(f.type)?'day':['integer','number','decimal'].includes(f.type)?'number':f.type==='boolean'?'yes':f.type==='person'?'person':'text';
const ops=f=>({pick:[['in','다음 중 하나'],['not_in','다음이 아님'],...FILLED],day:[...DAYS,...FILLED],number:[...NUMBERS,...FILLED],yes:[['eq','같음']],person:[...PEOPLE,...FILLED],text:[...TEXTS,...FILLED]})[kind(f)];

// leaf <-> row {field, op, value}; null when the editor cannot show it
function rowOf(leaf,fields){
  const f=fields.find(x=>x.key===leaf?.field);if(!f||'value_field' in leaf)return null;
  let op='value_context' in leaf?`${leaf.value_context}:${leaf.op}`:leaf.op,value=leaf.value;
  if(kind(f)==='pick'&&(op==='eq'||op==='ne')){op=op==='eq'?'in':'not_in';value=[value];}
  if(!ops(f).some(([k])=>k===op))return null;
  if(kind(f)==='pick'&&Array.isArray(value)&&value.some(v=>!f.options.some(o=>o.value===v)))return null;
  return {field:f.key,op,value};
}
function leafOf(row,fields){
  const f=fields.find(x=>x.key===row.field),k=kind(f);
  if(row.op==='empty'||row.op==='not_empty')return {field:f.key,op:row.op};
  if(k==='person'){const [context,op]=row.op.split(':');return {field:f.key,op,value_context:context};}
  return {field:f.key,op:row.op,value:row.value};
}
function read(text,fields){
  let expr;try{expr=text.trim()?JSON.parse(text):null;}catch(e){return null;}
  if(!expr||!Object.keys(expr).length)return {join:'all',rows:[]};
  const join='any' in expr?'any':'all',leaves=expr[join]||[expr],rows=leaves.map(l=>rowOf(l,fields));
  return Object.keys(expr).length>1&&expr[join]||rows.some(r=>!r)?null:{join,rows};
}
const first=f=>({field:f.key,op:ops(f)[0][0],value:kind(f)==='pick'?[]:kind(f)==='day'?3:kind(f)==='yes'?true:kind(f)==='number'?(f.type==='decimal'?'0':0):''});

function build(area){
  const source=document.getElementById(area.dataset.conditionBuilder);if(!source)return;
  const fields=JSON.parse(source.textContent),box=el('div',{class:'condition-builder','data-condition-rows':''});
  const label=area.closest('label'),advanced=el('details',{class:'condition-json'},el('summary',{text:'고급: 조건식 JSON'}));
  label.before(el('p',{class:'condition-title',text:'조건'}),box,advanced);advanced.append(label);
  let state=read(area.value,fields);
  const save=()=>{const leaves=state.rows.map(r=>leafOf(r,fields));area.value=leaves.length?JSON.stringify(leaves.length===1?leaves[0]:{[state.join]:leaves}):'';};
  const changed=()=>{save();render();};
  const select=(items,value,name,handler)=>{const s=el('select',{'aria-label':name},...items.map(([v,t])=>el('option',{value:v,text:t,selected:v===value})));s.addEventListener('change',()=>handler(s.value));return s;};
  function valueOf(row,f){
    const k=kind(f);
    if(row.op==='empty'||row.op==='not_empty'||k==='person')return null;
    if(k==='pick')return el('span',{class:'condition-picks',role:'group','aria-label':f.label+' 값'},...f.options.map(o=>{
      const c=el('input',{type:'checkbox',checked:row.value.includes(o.value)});
      c.addEventListener('change',()=>{row.value=f.options.map(x=>x.value).filter(v=>v===o.value?c.checked:row.value.includes(v));save();});
      return el('label',{class:'check'},c,o.label);}));
    if(k==='yes')return select([['true','예'],['false','아니오']],String(row.value),f.label+' 값',v=>{row.value=v==='true';save();});
    const number=k==='day'||k==='number',input=el('input',{type:number?'number':'text','aria-label':f.label+' 값',required:true,value:String(row.value??''),...(k==='day'?{min:'0',max:'3650',step:'1'}:f.type==='integer'?{step:'1'}:number?{step:'any'}:{maxlength:'500'})});
    input.addEventListener('input',()=>{row.value=number&&f.type!=='decimal'?(input.value===''?null:Number(input.value)):input.value;save();});
    return el('span',{class:'condition-value','data-kind':k},input,k==='day'?'일':null);
  }
  function render(){
    if(!state){box.replaceChildren(el('p',{class:'muted',text:'이 조건은 묶음이나 참조가 들어 있어 아래 JSON에서만 고칩니다.'}));advanced.open=true;return;}
    const rows=state.rows.map((row,i)=>{const f=fields.find(x=>x.key===row.field);return el('div',{class:'condition-row','data-condition-row':''},
      select(fields.map(x=>[x.key,x.label]),row.field,'항목',v=>{state.rows[i]=first(fields.find(x=>x.key===v));changed();}),
      select(ops(f).map(o=>[o[0],o[1]]),row.op,'비교',v=>{row.op=v;if(row.value===undefined)row.value=first(f).value;changed();}),
      valueOf(row,f),
      el('button',{type:'button',class:'secondary condition-remove','aria-label':'조건 빼기',title:'조건 빼기',text:'×',onclick:()=>{state.rows.splice(i,1);changed();}}));});
    const start=fields.find(f=>f.key==='created_at')||fields[0];
    box.replaceChildren(...rows,...(rows.length?[]:[el('p',{class:'muted',text:'조건이 없으면 모든 건이 나옵니다.'})]),
      el('div',{class:'condition-foot'},el('button',{type:'button',class:'secondary','data-condition-add':'',text:'+ 조건 추가',disabled:state.rows.length>=20,onclick:()=>{state.rows.push(first(start));changed();}}),
        rows.length>1?select([['all','모두 맞는 건'],['any','하나라도 맞는 건']],state.join,'조건을 묶는 방법',v=>{state.join=v;save();}):null));
  }
  area.addEventListener('change',()=>{state=read(area.value,fields);render();});
  render();
}
desk.ready(root=>desk.all(root,'textarea[data-condition-builder]').forEach(area=>{if(area.dataset.bound)return;area.dataset.bound='1';build(area);}));
})();
