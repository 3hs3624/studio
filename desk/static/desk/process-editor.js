'use strict';
(()=>{
const form=document.getElementById('process-editor');if(!form)return;
const read=id=>JSON.parse(document.getElementById(id).textContent),draft=read('process-draft'),targets=read('process-targets'),screens=read('process-screens'),approvals=read('process-approvals'),workflows=read('process-workflows'),apis=read('process-apis'),kind=form.dataset.processKind;
const fieldTypes=read('process-field-types'),stageDesigner=document.getElementById('process-stage-designer')?read('process-stage-designer'):null; // standard workflow: stages and their actions (ADR-063)
form.addEventListener('invalid',event=>{for(let parent=event.target.parentElement;parent&&parent!==form;parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;const row=event.target.closest('[data-process-node]');if(row&&kind==='WORKFLOW')chooseNode(row);},true);
const flow=document.getElementById('process-stage-flow')?read('process-stage-flow'):null; // workflow that moves the stages of a business record (ADR-065)
const TYPES={START:'시작',TASK:'업무 태스크',APPROVAL:'독립 결재',CONDITION:'조건 분기',PARALLEL:'병렬 분기',JOIN:'병렬 합류',WAIT:'시간 대기',SUBPROCESS:'하위 프로세스 호출',TRANSFER:'타 프로세스 이관',API:'API 호출',ACTION:'데이터 동작',END:'종료',STAGE:'업무 단계'};
const STAGED=['TASK','APPROVAL','WAIT','SUBPROCESS','API','END'],KEEP=['timeout_minutes','timeout_action','timeout_template','timeout_selector','timeout'];
const stageName=id=>[...(flow?.stages||[]),...(flow?.endings||[])].find(s=>s.id===id)?.name||'';
const stageOptions=type=>type==='END'?flow.endings:flow.stages.filter(s=>!s.final);
const lineUses=document.getElementById('process-line-uses')?read('process-line-uses'):null; // approval stages a line can be connected to (ADR-084)
const positions={...(draft.positions||{})};let sequence=0,screenLayout=draft.layout||null;
const el=(tag,text)=>{const item=document.createElement(tag);if(text!==undefined)item.textContent=text;return item;};
const input=(value='',type='text')=>{const item=el('input');item.type=type;item.value=value??'';if(type==='text')item.maxLength=2000;return item;};
const select=(options,value,multiple=false)=>{const item=el('select');item.multiple=multiple;if(multiple)item.size=4;for(const option of options){const entry=el('option',option.name??option.label??option.id);entry.value=option.id;entry.selected=multiple?(value||[]).includes(option.id):option.id===value;item.append(entry);}return item;};
const label=(name,item)=>{const box=el('label',name);box.append(item);return box;};
const checkbox=checked=>{const item=input('','checkbox');item.checked=!!checked;return item;};
const setData=(node,name,value)=>{node.dataset[name]=value;return node;};
let activeNode=null;
const fieldBody=form.querySelector('[data-process-fields]'),nodeBody=form.querySelector('[data-process-nodes]');
function fields(){return fieldBody?Array.from(fieldBody.children).map(row=>{const type=row.querySelector('[data-p=type]').value,extra=JSON.parse(row.dataset.fieldMetadata||'{}');if(!['integer','number'].includes(type)){delete extra.minimum;delete extra.maximum;}if(!['text','textarea','email','phone','url'].includes(type))delete extra.max_length;if(type!=='decimal'){delete extra.precision;delete extra.scale;}if(['person','reference','code'].includes(type))delete extra.default;if(!({datetime:'CURRENT_TIMESTAMP',date:'CURRENT_DATE',uuid:'UUID',person:'CURRENT_USER'}[type]===extra.default_function))delete extra.default_function;return {...extra,key:row.querySelector('[data-p=key]').value,label:row.querySelector('[data-p=label]').value,type,required:row.querySelector('[data-p=required]').checked,...(type==='person'&&row.querySelector('[data-p=group_id]').value?{group_id:row.querySelector('[data-p=group_id]').value}:{})};}):[];}
function addField(field={key:'field_'+(++sequence),label:'새 항목',type:'text',required:false}){
 const row=el('tr');row.dataset.fieldMetadata=JSON.stringify(Object.fromEntries(['max_length','precision','scale','minimum','maximum','description','default','default_function'].filter(k=>field[k]!==undefined).map(k=>[k,field[k]])));for(const [key,node] of [['key',input(field.key)],['label',input(field.label)],['type',select(fieldTypes.map(t=>({id:t.key,name:t.label})),field.type)],['required',checkbox(field.required)],['group_id',select([{id:'',name:'전체 조직'},...(targets.GROUP||[])],field.group_id||'')]]){const cell=el('td');cell.append(setData(node,'p',key));row.append(cell);}
 if(kind==='SCREEN'){const cell=el('td');cell.append(setData(checkbox((draft.read_only||[]).includes(field.key)),'p','readonly'));row.append(cell);}
 const cell=el('td'),remove=el('button','제거');remove.type='button';remove.className='secondary';remove.addEventListener('click',()=>row.remove());cell.append(remove);row.append(cell);fieldBody.append(row);
}
function selectorControls(parent,spec={kind:'USER',ids:[]}){
 spec=spec&&typeof spec==='object'?spec:{kind:'USER',ids:[]};
 const type=select([...(lineUses?[{id:'HEAD',name:'요청자의 부서장'},{id:'CAB',name:'CAB 위원(대상 서비스별)'}]:[]),...(targets.RECORD?.length?[{id:'RECORD',name:'업무 건의 담당 역할'}]:[]),...['USER','ROLE','GROUP','DEPARTMENT','STARTER','FIELD_USER'].map((id,index)=>({id,name:['사용자','역할','그룹','부서','신청자 자동','선택 담당자 필드'][index]}))],spec.kind),items=select(spec.kind==='FIELD_USER'?fields().filter(f=>f.type==='person').map(f=>({id:f.key,name:f.label})):targets[spec.kind]||[],spec.ids,true),sub=checkbox(spec.include_children);
 type.dataset.p='selectorKind';items.dataset.p='selectorIds';sub.dataset.p='selectorChildren';type.addEventListener('change',()=>{const replacement=select(type.value==='FIELD_USER'?fields().filter(f=>f.type==='person').map(f=>({id:f.key,name:f.label})):targets[type.value]||[],[],true);replacement.dataset.p='selectorIds';items.replaceChildren(...replacement.children);});
 parent.append(label('할당 유형',type),label('할당 대상 · 복수 선택',items),label('하위 부서 포함',sub));
}
function control(parent,key,text,node){node.dataset.p=key;parent.append(label(text,node));return node;}
function refOptions(values){return [{id:'',name:'선택 안 함'},...values];}
function mapping(value){return Object.entries(value||{}).map(([key,value])=>key+'='+value).join(', ');}
function parseMapping(value){const result={};for(const part of value.split(',').map(v=>v.trim()).filter(Boolean)){const pair=part.split('=').map(v=>v.trim());if(pair.length!==2||!pair[0]||!pair[1]||pair[0] in result)throw Error('항목 매핑은 중복 없이 대상=원본 형식으로 입력하십시오.');result[pair[0]]=pair[1];}return result;}
function scalar(value,key){const field=fields().find(f=>f.key===key);if(field?.type==='number')return Number(value);if(field?.type==='boolean'){if(!['true','false'].includes(value))throw Error('예·아니오 비교 값은 true 또는 false로 입력하십시오.');return value==='true';}return value;}
function fieldRules(row,node){
 const output=row.querySelector('[data-field-rules]');output.replaceChildren();const screen=screens.find(v=>v.id===(row.querySelector('[data-p=screen_version_id]')?.value||form.querySelector('[name=common_screen]')?.value));const fs=screen?.graph.fields||fields();
 for(const group of screen?.graph.layout?.groups||[]){const line=el('div');line.className='field-access-row group-access-row';line.dataset.ruleGroup=group.key;line.append(el('strong','그룹 · '+group.label));control(line,'groupMode','그룹 표시·입력',select([{id:'EDIT',name:'입력 허용 · 필드 규칙 적용'},{id:'READ',name:'그룹 전체 조회 전용'},{id:'HIDDEN',name:'그룹 전체 숨김'}],node.group_modes?.[group.key]||'EDIT'));line.append(el('span','그룹 제한 우선'));control(line,'groupReadRoles','그룹 조회 역할',select(targets.ROLE,node.group_roles?.[group.key]?.read||[],true));control(line,'groupWriteRoles','그룹 입력 역할',select(targets.ROLE,node.group_roles?.[group.key]?.write||[],true));output.append(line);}

 for(const field of fs){const line=el('div');line.className='field-access-row';line.dataset.ruleField=field.key;const title=el('strong',field.label+' · '+field.key);line.append(title);
 const mode=node.field_modes?.[field.key]||((node.field_keys||[]).includes(field.key)?'EDIT':screen&&node.type==='TASK'?'EDIT':'READ');control(line,'fieldMode','표시·입력',select([{id:'HIDDEN',name:'숨김'},{id:'READ',name:'조회 전용'},{id:'EDIT',name:'입력 가능'}],mode));
 control(line,'fieldRequired','이 태스크에서 필수',checkbox((node.required_fields||[]).includes(field.key)));control(line,'fieldReadRoles','조회 역할 · 미선택은 제한 없음',select(targets.ROLE,node.field_roles?.[field.key]?.read||[],true));control(line,'fieldWriteRoles','입력 역할 · 미선택은 제한 없음',select(targets.ROLE,node.field_roles?.[field.key]?.write||[],true));output.append(line);}
}
// One line per stage action the product supports in the chosen status: offered, Y/N question, default, required, roles, per type.
// `fields`: what the stage asks for among the attributes of the form designer (ADR-070); the 등록 (START) node has them too.
function stageRules(row,actions={},settings=null,fields={}){
 const output=row.querySelector('[data-stage-actions]'),start=row.querySelector('[data-p=type]').value==='START',status=start?'':row.querySelector('[data-p=status]').value;output.replaceChildren();
 if(start||!stageDesigner.unnamed.includes(status))stageFields(output,fields);
 const own=stageDesigner.settings[start?'REGISTER':status]||[];if(start&&!own.length)return;
 const line=el('fieldset');line.className='stage-action-rule';line.append(el('legend','단계 설정'));line.append(el('span',start?'이 업무에 등록하는 건 전체에 적용하는 설정입니다.':stageDesigner.unnamed.includes(status)?'앞 단계 안의 세부 상태입니다. 단계 이름은 앞 단계 노드에서 정합니다.':'위의 이름이 처리 단계에 표시되는 단계 명칭입니다.'));
 for(const item of own){const value=settings?.[item.key]??item.value,box=item.options?select(item.options,value):input(value,item.number?'number':'text');box.dataset.stageSetting=item.key;if(item.number){box.min=0;box.max=item.max;}else if(!item.options)box.maxLength=40;line.append(label(item.label,box));}output.append(line);
 if(start)return;
 for(const action of stageDesigner.actions.filter(a=>a.possible.includes(status))){
  const rule=actions[action.key]||action.standard,line=el('fieldset');line.className='stage-action-rule';line.dataset.stageAction=action.key;line.append(el('legend',action.label));
  const on=control(line,'stageOn','버튼 노출',checkbox(action.key in actions)),ask=control(line,'stageAsk','여부(Y/N) 먼저 선택',checkbox(rule.ask)),preset=control(line,'stageDefault','기본값',select([{id:'',name:'선택 전'},{id:'Y',name:'Y'},{id:'N',name:'N'}],rule.default));
  const required=control(line,'stageRequired','다음 단계 전 필수',checkbox(rule.required));
  const roles=el('div');roles.className='stage-action-roles';roles.append(el('span','실행 역할'));for(const role of stageDesigner.roles){const box=checkbox(rule.roles.includes(role.id));box.dataset.stageRole=role.id;roles.append(label(role.name,box));}line.append(roles);
  for(const type of action.types){const mode=select([{id:'',name:'변경 유형 설정 따름'},...stageDesigner.modes],rule.types?.[type.id]||'');mode.dataset.stageType=type.id;line.append(label(type.name+' 변경',mode));}
  const always=action.always.includes(status);if(always){on.checked=true;on.disabled=true;ask.checked=false;line.append(el('span','접수 전에 다른 그룹이나 담당자에게 보내는 일은 항상 쓸 수 있습니다. 할 수 있는 역할만 정합니다.'));}
  const sync=()=>{for(const item of line.querySelectorAll('input,select'))if(item!==on)item.disabled=!on.checked;if(on.checked){ask.disabled=always;preset.disabled=!ask.checked;required.disabled=!action.requirable;}};
  line.addEventListener('change',()=>{if(!ask.checked)preset.value='';sync();});sync();output.append(line);
 }
}
function stageFields(output,chosen){
 const box=el('fieldset');box.className='stage-action-rule stage-field-rules';box.append(el('legend','단계 입력 항목'));
 box.append(el('span',stageDesigner.fields.length?'폼 디자이너에서 만든 속성 중 이 단계를 끝낼 때 입력받을 항목입니다. 지정하지 않은 속성은 추가 정보에서 언제든 입력합니다.':'폼 디자이너에 추가한 속성이 없습니다. 속성을 추가하면 단계별로 필수·입력·읽기·숨김을 정할 수 있습니다.'));
 for(const field of stageDesigner.fields){const rule=select([{id:'',name:'지정 안 함'},...stageDesigner.field_rules.filter(r=>!field.calculated||['READ','HIDDEN'].includes(r.id))],chosen?.[field.key]||'');rule.dataset.stageField=field.key;box.append(label(field.label,rule));}
 output.append(box);
}
const stageFieldRules=row=>Object.fromEntries([...row.querySelectorAll('[data-stage-field]')].filter(b=>b.value).map(b=>[b.dataset.stageField,b.value]));
const stageSettings=row=>Object.fromEntries([...row.querySelectorAll('[data-stage-setting]')].map(b=>[b.dataset.stageSetting,b.type==='number'?Number(b.value):b.value]));
function serializeStage(row){
 const actions={};
 for(const line of row.querySelectorAll('[data-stage-action]')){
  const part=key=>line.querySelector('[data-p='+key+']');if(!part('stageOn').checked)continue;
  actions[line.dataset.stageAction]={ask:part('stageAsk').checked,default:part('stageDefault').value,required:part('stageRequired').checked,roles:[...line.querySelectorAll('[data-stage-role]')].filter(r=>r.checked).map(r=>r.dataset.stageRole),types:Object.fromEntries([...line.querySelectorAll('[data-stage-type]')].filter(t=>t.value).map(t=>[t.dataset.stageType,t.value]))};
 }
 return {status:row.querySelector('[data-p=status]').value,fields:stageFieldRules(row),stage_actions:actions,settings:stageSettings(row)};
}
function chooseNode(row,scroll=false){
 activeNode=row;for(const other of nodeBody.children){other.hidden=other!==row;other.classList.toggle('selected-node',other===row);}refreshNodePicker();
 if(scroll)row.scrollIntoView({behavior:'smooth',block:'nearest'});
}
function refreshNodePicker(){
 const picker=form.querySelector('[data-node-picker]');if(!picker)return;const rows=[...nodeBody.children];
 // Buttons are updated in place: replacing one while it is being clicked (leaving a changed field refreshes the list) would lose the click.
 while(picker.children.length>rows.length)picker.lastElementChild.remove();
 for(const [index,row] of rows.entries()){
  const name=row.querySelector('[data-p=label]').value||'이름 없는 단계',type=row.querySelector('[data-p=type]');
  const stage=flow&&STAGED.includes(type.value)?' · '+stageName(row.querySelector('[data-p=stage]').value):'';
  let b=picker.children[index];if(!b){b=el('button');b.type='button';picker.append(b);}b.className='workflow-node-choice';b.setAttribute('aria-pressed',String(row===activeNode));b.replaceChildren(el('strong',(index+1)+'. '+name),el('small',(type?.selectedOptions[0]?.textContent||'결재')+stage));b.onclick=()=>chooseNode(row,true);
 }
}
function refreshConnections(){
 if(kind!=='WORKFLOW')return;
 const options=[{id:'',name:'단계 선택'},...[...nodeBody.children].map(row=>({id:row.querySelector('[data-p=key]').value,name:row.querySelector('[data-p=label]').value+' · '+row.querySelector('[data-p=key]').value}))];
 for(const row of nodeBody.children)for(const key of ['next','reject','timeout','true','false','join']){
  const old=row.querySelector('[data-p='+key+']');if(!old)continue;const value=old.value;
  const replacement=select(options.some(o=>o.id===value)?options:[...options,{id:value,name:value+' · 연결 확인 필요'}],value);replacement.dataset.p=key;old.replaceWith(replacement);
 }
 for(const old of nodeBody.querySelectorAll('[data-p=branches]')){
  const value=[...old.selectedOptions].map(o=>o.value),own=old.closest('[data-process-node]').querySelector('[data-p=key]').value,choices=options.filter(o=>o.id&&o.id!==own);
  const replacement=select([...choices,...value.filter(id=>!choices.some(o=>o.id===id)).map(id=>({id,name:id+' · 연결 확인 필요'}))],value,true);replacement.dataset.p='branches';old.replaceWith(replacement);
 }
}
function showNodeOptions(row){
 if(kind!=='WORKFLOW')return;
 const type=row.querySelector('[data-p=type]').value;
 const allowed={START:['next'],END:[],JOIN:['next'],TASK:['selectorKind','selectorIds','selectorChildren','mode','next','reject','approval_version_id','approval_timing','screen_version_id'],APPROVAL:['version_id','next','reject',...(flow&&!row.querySelector('[data-p=version_id]').value?['selectorKind','selectorIds','selectorChildren','mode']:[])],CONDITION:['conditionField','conditionOp','conditionValue','true','false'],PARALLEL:['branches','join'],WAIT:['wait_seconds','next'],SUBPROCESS:['version_id','count','count_field','input_mapping','output_mapping','next'],TRANSFER:['version_id','input_mapping'],API:['api_version_id','input_mapping','output_mapping','next'],ACTION:['action','field','value','next'],STAGE:['status','next']}[type]||[];
 if(flow&&STAGED.includes(type))allowed.push('stage',...(type==='TASK'?['complete_label']:[]));
 if(['TASK','APPROVAL'].includes(type))allowed.push('timeout_minutes','timeout');
 const grid=row.querySelector(':scope>details>.user-create-grid');
 for(const label of grid.children){const input=label.querySelector('[data-p]');if(input)label.hidden=!allowed.includes(input.dataset.p)||(input.dataset.p==='approval_timing'&&!row.querySelector('[data-p=approval_version_id]').value)||(input.dataset.p==='selectorChildren'&&row.querySelector('[data-p=selectorKind]').value!=='DEPARTMENT')||(['field','value'].includes(input.dataset.p)&&row.querySelector('[data-p=action]').value!=='SET_FIELD');}
 const stage=row.querySelector('[data-stage-actions]');if(stage)stage.hidden=!['START','STAGE'].includes(type);
 const rules=row.querySelector('[data-field-rules]');if(rules){rules.parentElement.hidden=!['TASK','APPROVAL','WAIT','SUBPROCESS','TRANSFER'].includes(type);}
}
// What only a line connected to an approval stage has: 결재·합의·참조, 부서장, CAB, and the conditions under which it applies.
const useBox=document.getElementById('approval-line-use');
function lineUse(){
 const chosen=useBox?.querySelector('[data-line=point]').value;if(!chosen)return null;
 const when={};for(const item of useBox.querySelectorAll('[data-line-when]')){const values=[...item.selectedOptions].map(o=>o.value);if(values.length)when[item.dataset.lineWhen]=values;}
 const [object,status]=chosen.split(':');return {object,status,order:Number(useBox.querySelector('[data-line=order]').value),when};
}
function lineOptions(row){
 if(!lineUses)return;
 const point=lineUses.find(u=>u.id===useBox.querySelector('[data-line=point]').value),part=key=>row.querySelector('[data-p='+key+']'),type=part('selectorKind'),items=part('selectorIds');
 for(const option of type.options)option.hidden=option.disabled=point?['STARTER','FIELD_USER'].includes(option.value)||(option.value==='CAB'&&!point.cab):['HEAD','CAB'].includes(option.value);
 const wanted=point?point.roles:targets.RECORD||[];if(type.value==='RECORD'&&[...items.options].map(o=>o.value).join()!==wanted.map(o=>o.id).join()){const kept=[...items.selectedOptions].map(o=>o.value);items.replaceChildren(...select(wanted,kept,true).children);}
 items.parentElement.hidden=['HEAD','CAB'].includes(type.value);part('selectorChildren').parentElement.hidden=type.value!=='DEPARTMENT';
 part('lineKind').parentElement.hidden=!point;part('lineRefuse').parentElement.hidden=!point||part('lineKind').value!=='AGREE';part('mode').parentElement.hidden=!!point&&part('lineKind').value==='REFER';
}
function linePoint(when={}){
 const point=lineUses.find(u=>u.id===useBox.querySelector('[data-line=point]').value),box=useBox.querySelector('[data-line-conditions]');box.replaceChildren();
 for(const item of point?.when||[]){const choice=select(item.options,when[item.key]||[],true);choice.dataset.lineWhen=item.key;box.append(label(item.name+' · 고르지 않으면 전체',choice));}
 useBox.querySelector('[data-line=order]').parentElement.hidden=!point;for(const row of nodeBody.children)lineOptions(row);
}
if(lineUses){
 const first=select([{id:'',name:'연결 안 함 · 워크플로우 노드에서 사용'},...lineUses],draft.use?draft.use.object+':'+draft.use.status:''),order=input(draft.use?.order??100,'number');first.dataset.line='point';order.dataset.line='order';order.min=1;order.max=999;
 const box=el('div');box.className='user-create-grid';box.dataset.lineConditions='';const top=el('div');top.className='user-create-grid';top.append(label('적용할 업무의 승인 단계',first),label('적용 순서 · 작은 번호부터 확인',order));useBox.append(top,box);
 first.addEventListener('change',()=>linePoint());
}
function addNode(node){
 node=node||{key:(kind==='APPROVAL'?'stage_':'node_')+(++sequence),label:kind==='APPROVAL'?'새 결재 단계':stageDesigner?'새 단계':'새 업무',type:stageDesigner?'STAGE':'TASK',selector:{kind:'USER',ids:[]},mode:'ALL',next:'end'};
 if(!node.key||[...nodeBody.children].some(r=>r.querySelector('[data-p=key]').value===node.key)){do{node.key='node_'+(++sequence);}while([...nodeBody.children].some(r=>r.querySelector('[data-p=key]').value===node.key));}
 const row=el('section');row.className='process-node';row.dataset.processNode='';row.dataset.nodeKey=node.key;const heading=el('div');heading.className='user-create-grid';control(heading,'key','식별자',input(node.key));control(heading,'label','이름',input(node.label));
 if(kind==='WORKFLOW')control(heading,'type','노드 유형',stageDesigner?select([{id:'START',name:'시작'},{id:'STAGE',name:'업무 단계'},{id:'END',name:'종료'}],node.type):select(Object.entries(TYPES).filter(([id])=>id!=='STAGE'&&!(flow&&id==='TRANSFER')).map(([id,name])=>({id,name})),node.type));
 row.append(heading);const details=el('details');details.open=true;details.append(el('summary',kind==='APPROVAL'?'결재 대상 설정':'이 단계 설정'));const grid=el('div');grid.className='user-create-grid';selectorControls(grid,node.selector);control(grid,'mode','복수 담당자 처리',select([{id:'ALL',name:'전원 처리'},{id:'ANY',name:'한 명 처리'},{id:'MAJORITY',name:'과반 승인(결재 전용)'}],node.mode||'ALL'));
 if(lineUses){control(grid,'lineKind','구분',select([{id:'APPROVE',name:'결재'},{id:'AGREE',name:'합의'},{id:'REFER',name:'참조(알림만)'}],node.kind||'APPROVE'));control(grid,'lineRefuse','합의하지 않으면',select([{id:'RETURN',name:'반려로 처리'},{id:'CONTINUE',name:'의견만 남기고 계속'}],node.refuse||'RETURN'));grid.addEventListener('change',()=>lineOptions(row));}
 if(stageDesigner)control(grid,'status','업무 상태',select(stageDesigner.statuses,node.status||stageDesigner.statuses[0].id));
 if(flow){control(grid,'stage','업무 단계',select(stageOptions(node.type),node.stage||stageOptions(node.type)[0]?.id));control(grid,'complete_label','완료 버튼 이름 · 비우면 기본',input(node.complete_label||'')).maxLength=30;}
 if(kind==='WORKFLOW'){
 row.nodeSource=node;
 control(grid,'timeout_minutes','처리 기한 · 분, 비우면 없음',input(node.timeout_minutes??'','number'));
 for(const [key,text] of [['next','다음 노드'],['reject','반려 시 노드 · 비우면 반려 종료'],['timeout','기한 초과 시 이동할 노드'],['true','조건 참 경로'],['false','조건 거짓 경로'],['branches','동시에 시작할 노드 · 복수 선택'],['join','병렬 합류 노드']])control(grid,key,text,key==='branches'?select((node.branches||[]).map(id=>({id,name:id})),node.branches,true):input(node[key]||''));
 control(grid,'api_version_id','게시 API 버전',select(refOptions(apis),node.api_version_id||''));
 control(grid,'version_id',flow?'하위 프로세스 또는 결재선 버전 · 결재는 비우면 아래 할당 대상이 결재':'하위·이관 프로세스 또는 독립 결재 버전',select(refOptions([...workflows,...approvals]),node.version_id||''));control(grid,'count','하위 작업 수',input(node.count??1,'number'));control(grid,'count_field','하위 작업 수를 정하는 숫자 항목',input(node.count_field||''));
 control(grid,'input_mapping','하위 입력 매핑 · 하위항목=상위항목',input(mapping(node.input_mapping)));control(grid,'output_mapping','하위 결과 매핑 · 상위항목=하위항목',input(mapping(node.output_mapping)));
 control(grid,'approval_version_id','이 태스크의 결재선 버전',select(refOptions(approvals),node.approval_version_id||''));control(grid,'approval_timing','결재 시점',select([{id:'BEFORE',name:'업무 처리 전'},{id:'AFTER',name:'업무 처리 후'}],node.approval_timing||'AFTER'));
 control(grid,'screen_version_id','별도 화면 버전 · 비우면 공통 화면',select(refOptions(screens),node.screen_version_id||''));
 control(grid,'conditionField','조건 데이터 항목',input(node.condition?.field||'')).setAttribute('list','process-field-keys');control(grid,'conditionOp','조건 연산자',select(['eq','ne','gt','gte','lt','lte','in','empty'].map((id,index)=>({id,name:['같음','다름','초과','이상','미만','이하','목록 포함','빈 값'][index]})),node.condition?.op||'eq'));control(grid,'conditionValue','비교 값 · 목록은 쉼표 / 논리는 true·false',input(Array.isArray(node.condition?.value)?node.condition.value.join(', '):node.condition?.value??''));
 control(grid,'wait_seconds','대기 시간 · 초',input(node.wait_seconds||60,'number'));control(grid,'action','데이터 동작',select([{id:'NOOP',name:'전이만 수행'},{id:'SET_FIELD',name:'항목 값 설정'},...(['SET_OBJECT_FIELD','CHANGE_OBJECT_STATUS'].includes(node.action)?[{id:node.action,name:node.action==='SET_OBJECT_FIELD'?'업무 속성 기록 · 기존 설정 유지':'업무 상태 변경 · 기존 설정 유지'}]:[])],node.action||'NOOP'));control(grid,'field','설정할 데이터 항목',input(node.field||''));control(grid,'value','설정 값',input(node.value??''));
 }
 details.append(grid);
 if(stageDesigner){const box=el('div');box.dataset.stageActions='';details.append(box);}
 if(kind==='WORKFLOW'){const refresh=el('button','공통 화면·데이터 항목으로 필드 규칙 갱신');refresh.type='button';refresh.className='secondary';const rules=el('div');rules.dataset.fieldRules='';const permissions=el('details');permissions.className='node-permissions';permissions.append(el('summary','화면 항목·그룹 권한'),refresh,rules);details.append(permissions);refresh.addEventListener('click',()=>{const saved=serializeNode(row);fieldRules(row,saved);});}
 row.append(details);const remove=el('button','단계 삭제');remove.type='button';remove.className='secondary';remove.addEventListener('click',()=>{const next=row.nextElementSibling||row.previousElementSibling;row.remove();if(kind==='WORKFLOW'){refreshConnections();if(next)chooseNode(next);else{activeNode=null;refreshNodePicker();}draw();}form.dispatchEvent(new Event('input',{bubbles:true}));});row.append(remove);nodeBody.append(row);
 if(kind==='WORKFLOW'){
  if(stageDesigner)stageRules(row,node.stage_actions||{},node.settings,node.fields);
  fieldRules(row,node);showNodeOptions(row);row.hidden=true;refreshConnections();refreshNodePicker();
  row.addEventListener('input',event=>{if(['label','key','type'].includes(event.target.dataset.p))refreshNodePicker();});
  row.addEventListener('change',event=>{
   if(event.target.dataset.p==='key'){
    const old=row.dataset.nodeKey,current=event.target.value;row.dataset.nodeKey=current;
    if(old&&current&&old!==current){for(const other of nodeBody.children){for(const key of ['next','reject','timeout','true','false','join']){const select=other.querySelector('[data-p='+key+']');if(select?.value===old){const option=select.selectedOptions[0];if(option)option.value=current;}}for(const option of other.querySelectorAll('[data-p=branches] option'))if(option.value===old)option.value=current;}if(form.elements.start_node.value===old)form.elements.start_node.value=current;if(positions[old]){positions[current]=positions[old];delete positions[old];}}
   }
   if(flow&&event.target.dataset.p==='type'){const old=row.querySelector('[data-p=stage]'),options=stageOptions(event.target.value),next=select(options,options.some(o=>o.id===old.value)?old.value:options.at(event.target.value==='END'?0:-1)?.id);next.dataset.p='stage';old.replaceWith(next);}
   if(event.target.dataset.p==='status')stageRules(row,serializeStage(row).stage_actions,null,stageFieldRules(row));
   if(stageDesigner&&event.target.dataset.p==='type')stageRules(row,{},null,stageFieldRules(row));
   showNodeOptions(row);if(['key','label','type'].includes(event.target.dataset.p))refreshConnections();if(event.target.dataset.p==='screen_version_id')fieldRules(row,serializeNode(row));refreshNodePicker();draw();});
 }

}
function serializeNode(row){const value=key=>row.querySelector('[data-p='+key+']')?.value||'',multi=key=>Array.from(row.querySelector('[data-p='+key+']')?.selectedOptions||[]).map(o=>o.value);const node={key:value('key'),label:value('label')};node.selector={kind:value('selectorKind'),ids:multi('selectorIds'),include_children:row.querySelector('[data-p=selectorChildren]').checked};node.mode=value('mode');if(kind==='APPROVAL'){if(lineUse()){node.kind=value('lineKind');node.refuse=node.kind==='AGREE'?value('lineRefuse'):'RETURN';}return node;}
 node.type=value('type');const type=node.type;if(!['TASK','APPROVAL'].includes(type)){delete node.selector;delete node.mode;}
 if(!['END','TRANSFER','PARALLEL','CONDITION'].includes(type))node.next=value('next');
 if(['TASK','APPROVAL'].includes(type)&&value('reject'))node.reject=value('reject');
 if(type==='PARALLEL'){node.branches=multi('branches');node.join=value('join');}
 if(flow&&STAGED.includes(type)){node.stage=value('stage');if(type==='TASK'&&value('complete_label'))node.complete_label=value('complete_label');}
 // settings this editor does not show stay as they are
 const source=row.nodeSource||{};if(source.type===type&&['TASK','APPROVAL'].includes(type))for(const key of KEEP)if(source[key]!==undefined)node[key]=source[key];
 if(['TASK','APPROVAL'].includes(type)){const minutes=value('timeout_minutes');if(minutes&&value('timeout')){for(const key of KEEP)delete node[key];Object.assign(node,{timeout_minutes:Number(minutes),timeout_action:'ROUTE',timeout:value('timeout')});}else if(minutes&&['NOTIFY','REASSIGN'].includes(node.timeout_action))node.timeout_minutes=Number(minutes);else if(minutes)throw Error(node.label+': 기한 초과 시 이동할 노드를 선택하십시오.');else for(const key of KEEP)delete node[key];}
 if(['SUBPROCESS','TRANSFER','APPROVAL'].includes(type))node.version_id=value('version_id');
 if(type==='APPROVAL'){if(!flow||node.version_id){delete node.selector;delete node.mode;}else delete node.version_id;}
 if(type==='API'){node.api_version_id=value('api_version_id');node.input_mapping=parseMapping(value('input_mapping'));node.output_mapping=parseMapping(value('output_mapping'));}
 if(['SUBPROCESS','TRANSFER'].includes(type)){node.count=Number(value('count'));node.count_field=value('count_field');node.input_mapping=parseMapping(value('input_mapping'));node.output_mapping=parseMapping(value('output_mapping'));}
 if(type==='TASK'&&value('approval_version_id')){node.approval_version_id=value('approval_version_id');node.approval_timing=value('approval_timing');}
 if(type==='TASK'&&value('screen_version_id'))node.screen_version_id=value('screen_version_id');
 if(type==='CONDITION'){const field=value('conditionField'),op=value('conditionOp');node.true=value('true');node.false=value('false');const raw=source.condition;if(!field&&source.type===type&&raw&&!raw.field)node.condition=raw;else{node.condition={field,op};if(op!=='empty')node.condition.value=op==='in'?value('conditionValue').split(',').map(v=>scalar(v.trim(),field)):scalar(value('conditionValue'),field);}}
 if(type==='STAGE')Object.assign(node,serializeStage(row));
 if(stageDesigner&&type==='START'){node.fields=stageFieldRules(row);const own=stageSettings(row);if(Object.keys(own).length)node.settings=own;}
 if(type==='WAIT')node.wait_seconds=Number(value('wait_seconds'));
 if(type==='ACTION'){node.action=value('action');if(node.action==='SET_FIELD'){node.field=value('field');node.value=scalar(value('value'),node.field);}else if(node.action!=='NOOP')for(const key of ['field','attribute','status_action','inputs'])if(source[key]!==undefined)node[key]=source[key];}
 if(['TASK','APPROVAL','WAIT','SUBPROCESS','TRANSFER'].includes(type)){node.group_modes={};node.group_roles={};for(const line of row.querySelectorAll('[data-rule-group]')){const key=line.dataset.ruleGroup;node.group_modes[key]=line.querySelector('[data-p=groupMode]').value;node.group_roles[key]={read:Array.from(line.querySelector('[data-p=groupReadRoles]').selectedOptions).map(v=>v.value),write:Array.from(line.querySelector('[data-p=groupWriteRoles]').selectedOptions).map(v=>v.value)};}node.field_modes={};node.field_roles={};node.required_fields=[];node.field_keys=[];for(const line of row.querySelectorAll('[data-rule-field]')){const key=line.dataset.ruleField,mode=line.querySelector('[data-p=fieldMode]').value;node.field_modes[key]=mode;if(mode==='EDIT')node.field_keys.push(key);if(line.querySelector('[data-p=fieldRequired]').checked)node.required_fields.push(key);node.field_roles[key]={read:Array.from(line.querySelector('[data-p=fieldReadRoles]').selectedOptions).map(v=>v.value),write:Array.from(line.querySelector('[data-p=fieldWriteRoles]').selectedOptions).map(v=>v.value)};}}
 return node;
}
window.buildProcessGraph=()=>{
 if(kind==='SCREEN'){const screen={fields:fields(),read_only:Array.from(fieldBody.children).filter(row=>row.querySelector('[data-p=readonly]').checked).map(row=>row.querySelector('[data-p=key]').value),columns:Number(form.elements.screen_columns.value)};if(screenLayout)screen.layout=window.reconcileScreenLayout?window.reconcileScreenLayout(screenLayout,screen.fields,screen.columns):screenLayout;return screen;}
 const nodes=Array.from(nodeBody.children).map(serializeNode);if(kind==='APPROVAL'){const use=lineUse();return {stages:nodes,...(use?{use}:{})};}
 const graph={catalog_only:form.elements.catalog_only.checked,close_on_complete:form.elements.close_on_complete.checked,ticket_assignee_field:form.elements.ticket_assignee_field.value,start:form.elements.start_node.value,fields:fields(),nodes,positions:Object.fromEntries(Object.entries(positions).filter(([key])=>nodes.some(n=>n.key===key)))};if(draft.object_key)graph.object_key=draft.object_key;if(draft.stage_only)graph.stage_only=true;if(draft.staged)graph.staged=true;if(form.elements.common_screen.value)graph.screen_version_id=form.elements.common_screen.value;return graph;
};
if(kind==='SCREEN')window.screenEditorBridge={read:()=>window.buildProcessGraph(),apply:screen=>{fieldBody.replaceChildren();for(const f of screen.fields)addField(f);form.elements.screen_columns.value=String(screen.columns);screenLayout=screen.layout;for(const row of fieldBody.children)row.querySelector('[data-p=readonly]').checked=screen.read_only.includes(row.querySelector('[data-p=key]').value);form.dispatchEvent(new Event('input',{bubbles:true}));}};
const EDGES={next:'다음',true:'참',false:'거짓',reject:'반려',timeout:'기한 초과',branch:'병렬'};
// First layout of a workflow that moves stages: one band for every stage, the steps of a stage side by side.
function stageLanes(graph){
 const nodes=new Map(graph.nodes.map(n=>[n.key,n])),lane=new Map(),pending=[[graph.start,flow.stages[0].id]];
 while(pending.length){const [key,from]=pending.shift(),node=nodes.get(key);if(!node||lane.has(key))continue;const stage=node.stage||from;lane.set(key,stage);for(const target of [node.next,node.true,node.false,...(node.branches||[]),node.reject,node.timeout])if(target)pending.push([target,stage]);}
 for(const node of graph.nodes)if(!lane.has(node.key))lane.set(node.key,node.stage||flow.stages[0].id);
 const at=new Map(),rows=[];let y=0;
 for(const stage of [...flow.stages,...flow.endings.filter(e=>!flow.stages.some(s=>s.id===e.id))]){
  const keys=[...lane].filter(([,id])=>id===stage.id).map(([key])=>key);if(!keys.length)continue;
  const height=34+Math.ceil(keys.length/4)*110;keys.forEach((key,index)=>at.set(key,{x:24+(index%4)*290,y:y+34+Math.floor(index/4)*110}));rows.push({name:stage.name,y,height});y+=height;
 }
 return {at,rows,lane};
}
function draw(){try{
 const graph=window.buildProcessGraph(),svg=form.querySelector('[data-process-canvas]');svg.replaceChildren();const ns='http://www.w3.org/2000/svg',make=name=>document.createElementNS(ns,name);const lanes=flow?stageLanes(graph):null,computed=new Map(graph.nodes.map((node,index)=>[node.key,positions[node.key]||lanes?.at.get(node.key)||{x:40+(index%3)*330,y:40+Math.floor(index/3)*160}]));let height=300,width=1100;
 for(const point of computed.values()){height=Math.max(height,point.y+180);width=Math.max(width,point.x+300);}svg.setAttribute('viewBox','0 0 '+width+' '+height);svg.setAttribute('width',width);svg.setAttribute('height',height);
 if(lanes&&!Object.keys(positions).length)for(const lane of lanes.rows){const band=make('rect'),name=make('text');for(const [key,value] of Object.entries({x:0,y:lane.y,width,height:lane.height,class:'process-lane'}))band.setAttribute(key,value);name.setAttribute('x',12);name.setAttribute('y',lane.y+20);name.setAttribute('class','process-lane-name');name.textContent=lane.name;svg.append(band,name);}
 for(const node of graph.nodes){const source=computed.get(node.key),edges=['next','true','false','reject','timeout'].filter(k=>node[k]).map(k=>[node[k],k]).concat((node.branches||[]).map(key=>[key,'branch']));for(const [key,label_] of edges){const target=computed.get(key);if(!target)continue;const line=make('path');const level=flow&&Math.abs(source.y-target.y)<66,beside=level&&source.x<target.x&&target.x-source.x<400,far=flow&&!level&&(target.y<source.y||target.y-source.y>190),bend=50+Math.abs(target.y-source.y)*.12;line.setAttribute('d',far?`M${source.x+240},${source.y+33} C${source.x+240+bend},${source.y+33} ${target.x+240+bend},${target.y+33} ${target.x+240},${target.y+33}`:level&&!beside?`M${source.x+120},${source.y} C${source.x+120},${source.y-34} ${target.x+120},${target.y-34} ${target.x+120},${target.y}`:beside?`M${source.x+240},${source.y+33} L${target.x},${target.y+33}`:`M${source.x+120},${source.y+66} C${source.x+120},${source.y+110} ${target.x+120},${target.y-40} ${target.x+120},${target.y}`);line.setAttribute('class','process-edge');svg.append(line);const text=make('text');text.setAttribute('x',beside?source.x+246:far?source.x+250:source.x+125);text.setAttribute('y',beside?source.y+27:far?source.y+54:source.y+90);text.textContent=EDGES[label_];svg.append(text);}}
 for(const node of graph.nodes){const point=computed.get(node.key),g=make('g'),rect=make('rect'),text=make('text'),caption=make('text');g.setAttribute('transform',`translate(${point.x},${point.y})`);g.setAttribute('tabindex','0');g.setAttribute('role','button');g.setAttribute('aria-label',node.label+' 노드 배치');rect.setAttribute('width','240');rect.setAttribute('height','66');rect.setAttribute('class','process-graph-node');text.setAttribute('x','12');text.setAttribute('y','25');text.textContent=node.label;caption.setAttribute('x','12');caption.setAttribute('y','49');caption.textContent=node.key+' · '+(TYPES[node.type]||node.type)+(node.stage?' · '+stageName(node.stage):'');g.append(rect,text,caption);svg.append(g);let drag=null;
 g.addEventListener('pointerdown',event=>{drag={x:event.clientX,y:event.clientY,point:{...computed.get(node.key)}};g.setPointerCapture(event.pointerId);});g.addEventListener('pointermove',event=>{if(!drag)return;const scale=svg.viewBox.baseVal.width/svg.getBoundingClientRect().width;const location={x:Math.max(0,Math.min(4000,Math.round(drag.point.x+(event.clientX-drag.x)*scale))),y:Math.max(0,Math.min(4000,Math.round(drag.point.y+(event.clientY-drag.y)*scale)))};positions[node.key]=location;g.setAttribute('transform',`translate(${location.x},${location.y})`);});g.addEventListener('click',()=>{const row=[...nodeBody.children].find(r=>r.querySelector('[data-p=key]').value===node.key);if(row)chooseNode(row,true);});g.addEventListener('pointerup',event=>{const moved=drag&&(Math.abs(event.clientX-drag.x)>3||Math.abs(event.clientY-drag.y)>3);drag=null;if(moved){form.dispatchEvent(new Event('input',{bubbles:true}));draw();}else{const row=[...nodeBody.children].find(r=>r.querySelector('[data-p=key]').value===node.key);if(row)chooseNode(row,true);}});g.addEventListener('keydown',event=>{if(['Enter',' '].includes(event.key)){event.preventDefault();const row=[...nodeBody.children].find(r=>r.querySelector('[data-p=key]').value===node.key);if(row)chooseNode(row,true);return;}const offset={ArrowLeft:[-20,0],ArrowRight:[20,0],ArrowUp:[0,-20],ArrowDown:[0,20]}[event.key];if(offset){event.preventDefault();positions[node.key]={x:Math.max(0,Math.min(4000,point.x+offset[0])),y:Math.max(0,Math.min(4000,point.y+offset[1]))};draw();}});
 }
 }catch(reason){const box=form.querySelector('.form-error');box.textContent=reason.message;box.hidden=false;}}
if(fieldBody){for(const field of Array.isArray(draft.fields)?draft.fields:[])addField(field);form.querySelector('[data-process-add-field]').addEventListener('click',()=>{addField();const details=fieldBody.closest('details');if(details)details.open=true;fieldBody.lastElementChild.querySelector('input').focus();form.dispatchEvent(new Event('input',{bubbles:true}));});}
if(nodeBody){for(const node of (kind==='APPROVAL'?(Array.isArray(draft.stages)?draft.stages:[]):(Array.isArray(draft.nodes)?draft.nodes:[])))addNode(node);if(lineUses)linePoint(draft.use?.when);form.querySelector('[data-process-add-node]').addEventListener('click',()=>{if(flow)insertAfter([{label:'새 업무',type:'TASK',mode:'ANY',selector:defaultPeople()}]);else addNode();if(lineUses)lineOptions(nodeBody.lastElementChild);if(kind==='WORKFLOW'){chooseNode(nodeBody.lastElementChild,true);draw();}form.dispatchEvent(new Event('input',{bubbles:true}));});}
// New steps go right after the selected one, in its stage, so the flow stays connected.
function defaultPeople(){const role=(targets.RECORD||[]).find(r=>r.id==='assignee')||targets.RECORD?.[0];return role?{kind:'RECORD',ids:[role.id]}:{kind:'STARTER',ids:[]};}
function insertAfter(nodes){
 const known=new Set([...nodeBody.children].map(r=>r.querySelector('[data-p=key]').value)),fresh=()=>{let key;do key='node_'+(++sequence);while(known.has(key));known.add(key);return key;};
 const part=(row,key)=>row.querySelector('[data-p='+key+']'),all=[...nodeBody.children],named=key=>all.find(r=>part(r,'key').value===key);
 let from=activeNode||all.find(r=>part(r,'type').value==='START'),edge='next';
 if(part(from,'type').value==='END'){const end=part(from,'key').value,before=all.find(r=>part(r,'next').value===end&&!['END','CONDITION','PARALLEL'].includes(part(r,'type').value));from=before||all.find(r=>part(r,'type').value==='START');}
 if(part(from,'type').value==='PARALLEL')from=named(part(from,'join').value)||from;
 if(part(from,'type').value==='CONDITION')edge='true';
 const following=part(from,edge).value,stage=part(from,'type').value==='START'?flow.stages[0].id:stageLanes(window.buildProcessGraph()).lane.get(part(from,'key').value);
 const keys=nodes.map(fresh),resolve=value=>typeof value==='number'?keys[value]:value===null?following:value;
 nodes.forEach((node,index)=>{const made={next:following,...node,key:keys[index],stage};for(const edge of ['next','true','false','join'])if(edge in made)made[edge]=resolve(made[edge]);if(made.branches)made.branches=made.branches.map(resolve);addNode(made);});
 refreshConnections();part(from,edge).value=keys[0];
}
for(const [name,nodes] of [['parallel',()=>[{label:'병렬 분기',type:'PARALLEL',branches:[1,2],join:3},{label:'병렬 업무 1',type:'TASK',mode:'ANY',selector:defaultPeople(),next:3},{label:'병렬 업무 2',type:'TASK',mode:'ANY',selector:defaultPeople(),next:3},{label:'병렬 합류',type:'JOIN'}]],['condition',()=>[{label:'조건 분기',type:'CONDITION',true:1,false:null},{label:'조건이 참일 때 업무',type:'TASK',mode:'ANY',selector:defaultPeople()}]]])form.querySelector('[data-process-add-'+name+']')?.addEventListener('click',()=>{const count=nodeBody.children.length;insertAfter(nodes());chooseNode(nodeBody.children[count],true);draw();form.dispatchEvent(new Event('input',{bubbles:true}));});
if(kind==='SCREEN')form.elements.screen_columns.value=String(draft.columns||3);
if(kind==='WORKFLOW'){
 const keys=el('datalist');keys.id='process-field-keys';form.append(keys);const refreshKeys=()=>keys.replaceChildren(...fields().map(f=>{const item=el('option',f.label);item.value=f.key;return item;}));refreshKeys();fieldBody.addEventListener('input',refreshKeys);form.addEventListener('focusin',event=>{if(event.target.dataset?.p==='conditionField')refreshKeys();});
 if(flow){const add=form.querySelector('[data-process-add-field]'),pick=select([{id:'',name:'업무 속성을 데이터 항목으로 추가'},...flow.fields.map(f=>({id:f.key,name:f.label}))],'');pick.setAttribute('aria-label','업무 속성 추가');pick.addEventListener('change',()=>{const field=flow.fields.find(f=>f.key===pick.value);if(field&&!fields().some(f=>f.key===field.key)){addField({...field,required:false});fieldBody.closest('details').open=true;form.dispatchEvent(new Event('input',{bubbles:true}));}pick.value='';});const tools=el('div');tools.className='process-node-tools';add.replaceWith(tools);tools.append(pick,add);}
}
if(kind==='WORKFLOW'){const host=form.querySelector('[data-flow-canvas-host]'),map=form.querySelector('[data-flow-map]');if(host&&map)host.append(map);const initial=[...nodeBody.children].find(r=>r.querySelector('[data-p=type]').value===(stageDesigner?'STAGE':'TASK'))||nodeBody.firstElementChild;if(initial)chooseNode(initial);form.elements.common_screen.value=draft.screen_version_id||'';form.elements.common_screen.addEventListener('change',()=>{const screen=screens.find(v=>v.id===form.elements.common_screen.value);if(screen){const previous=fields();fieldBody.replaceChildren();for(const field of screen.graph.fields)addField(field);for(const field of previous)if(!screen.graph.fields.some(v=>v.key===field.key))addField(field);}for(const row of nodeBody.children)fieldRules(row,serializeNode(row));});form.querySelector('[data-process-preview]').addEventListener('click',draw);draw();}
})();
