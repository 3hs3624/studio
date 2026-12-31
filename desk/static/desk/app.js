'use strict';
// A settings change that needs an approval answers 202 and has written nothing yet (ADR-085): every form that saves a
// setting goes on to the page where the change is checked and sent to the approvers.
// Sensitive work asks who is at the keyboard when the security policy says so (C-47, ADR-094). The request is refused by the
// server; the dialog makes the check and the same request is sent once more, so nothing typed is lost.
{const plain=window.fetch;
let asking=null;
const node=(tag,values={},...children)=>{const el=Object.assign(document.createElement(tag),values);el.append(...children);return el;};
const dialog=need=>new Promise(resolve=>{
  const error=node('div',{className:'form-error error',hidden:true});error.setAttribute('role','alert');
  const password=node('input',{type:'password',name:'current_password',autocomplete:'current-password',required:true}),otp=node('input',{name:'otp',autocomplete:'one-time-code',required:true});
  const cancel=node('button',{type:'button',className:'secondary',textContent:'취소'}),submit=node('button',{className:'primary',textContent:need.way==='SSO'?`${need.provider}(으)로 다시 로그인`:'확인'});
  const after=need.minutes?`확인한 뒤 ${need.minutes}분 동안은 다시 묻지 않습니다.`:'이 작업을 할 때마다 확인합니다.';
  const say={PASSWORD:'비밀번호를 다시 입력하십시오. ',OTP:'MFA 인증번호를 입력하십시오. ',SSO:'새 창에서 다시 로그인하면 하던 작업을 이어서 합니다. '}[need.way];
  const form=node('form',{},error,node('p',{className:'muted',textContent:say?say+after:'이 계정은 비밀번호와 MFA가 없어 본인 확인을 할 수 없습니다. 내 계정 보안에서 MFA를 등록하십시오.'}));
  if(need.way==='PASSWORD')form.append(node('label',{},'현재 비밀번호',password));
  if(need.otp)form.append(node('label',{},'MFA 인증번호 또는 복구 코드',otp));
  form.append(node('div',{className:'dialog-buttons'},cancel,...(say?[submit]:[])));
  const box=node('dialog',{className:'record-dialog reauth-dialog'},node('h2',{id:'reauth-title',textContent:'본인 확인'}),form);
  box.setAttribute('aria-labelledby','reauth-title');
  let done=false,watch;
  cancel.addEventListener('click',()=>box.close());
  box.addEventListener('close',()=>{clearInterval(watch);box.remove();resolve(done);});
  form.addEventListener('submit',async event=>{
    event.preventDefault();event.stopPropagation();error.hidden=true;
    if(need.way==='SSO'){ // the window belongs to the provider, so the page asks the server whether the login is there
      if(!open(need.url,'_blank','popup,width=560,height=720')&&!watch){error.textContent='새 창을 열지 못했습니다. 브라우저의 팝업 차단을 풀고 다시 누르십시오.';error.hidden=false;}
      watch||=setInterval(async()=>{if((await ask())?.recent){done=true;box.close();}},2000);
      return;
    }
    submit.disabled=true;
    const token=document.querySelector('[name=csrfmiddlewaretoken]')?.value||document.cookie.match(/(?:^|; )csrftoken=([^;]+)/)?.[1]||'';
    try{
      const response=await plain('/account/reauth',{method:'POST',credentials:'same-origin',headers:{'X-CSRFToken':token},body:new URLSearchParams(new FormData(form))});
      const result=await response.json().catch(()=>({}));
      if(!response.ok)throw new Error(result.error?.message||'확인하지 못했습니다. 다시 로그인하십시오.');
      done=true;box.close();
    }catch(reason){error.textContent=reason.message;error.hidden=false;submit.disabled=false;form.reset();(form.querySelector('input')||submit).focus();}
  });
  document.body.append(box);desk.show(box);
});
const ask=async()=>{try{const response=await plain('/account/reauth',{credentials:'same-origin'});return response.ok?await response.json():null;}catch{return null;}};
const confirmAgain=()=>asking||=(async()=>{
  try{const need=await ask();return !!need&&await dialog(need);}finally{asking=null;}
})();
// Some settings should be looked at before the first record of a kind (ADR-092). The server refuses it once for an administrator who
// has not confirmed them; the dialog shows which ones, and 등록 sends the same request again.
const settle=message=>new Promise(resolve=>{
  const [first,...lines]=message.split('\n'),cancel=node('button',{type:'button',className:'secondary',textContent:'취소'}),go=node('button',{type:'button',className:'primary',textContent:'이대로 등록'});
  const box=node('dialog',{className:'record-dialog launch-dialog'},node('h2',{id:'launch-title',textContent:'운영 시작 전 확인'}),node('p',{textContent:first}),node('ul',{},...lines.map(line=>node('li',{textContent:line.replace(/^· /,'')}))),
    node('p',{},node('a',{className:'launch-link',href:'/?launch=open',target:'_blank',rel:'noopener',textContent:'설정 확인하기 (새 탭)'})),node('div',{className:'dialog-buttons'},cancel,go));
  box.setAttribute('aria-labelledby','launch-title');
  let done=false;
  cancel.addEventListener('click',()=>box.close());go.addEventListener('click',()=>{done=true;box.close();});
  box.addEventListener('close',()=>{box.remove();resolve(done);});
  document.body.append(box);box.showModal();
});
const answering=([url,init,...rest],answer)=>typeof url==='string'&&url.startsWith('/')&&init?.method&&init.method!=='GET'?[url,{...init,headers:{...Object.fromEntries(new Headers(init.headers)),'X-Launch-Prompt':answer}},...rest]:[url,init,...rest];
window.fetch=async(...given)=>{
  let args=answering(given,'ask'),response=await plain(...args);
  if(response.status===409){
    const refused=await response.clone().json().catch(()=>({}));
    if(refused.error?.code==='LAUNCH_NOT_CONFIRMED'){
      if(await settle(refused.error.message)){args=answering(given,'yes');response=await plain(...args);}
      else return new Response(JSON.stringify({error:{code:'LAUNCH_NOT_CONFIRMED',message:'등록하지 않았습니다. 설정을 확인한 뒤 다시 등록하십시오.'}}),{status:409,headers:{'Content-Type':'application/json'}});
    }
  }
  if(response.status===403){
    const refused=await response.clone().json().catch(()=>({}));
    if(refused.error?.code==='IDENTITY_CHECK_REQUIRED'&&await confirmAgain())response=await plain(...args);
  }
  if(response.status!==202)return response;
  const held=await response.clone().json().catch(()=>({}));
  if(!held.setting_change)return response;
  desk.hold(held.url);return response; // desk.done() goes on with the check in a dialog
};}
// select[data-filter-by=name]: offers only the options whose [data-groups] contain the value chosen in the select `name`
// of the same form (people of the chosen group); a choice that no longer fits is cleared.
desk.ready(root=>desk.all(root,'select[data-filter-by]').forEach(select=>{
  const form=select.form,name=select.dataset.filterBy,source=form.querySelector(`select[name="${name}"],select[data-stage-input="${name}"]`);
  if(!source)return;
  const apply=()=>{
    for(const option of select.options){const fits=!option.dataset.groups||option.dataset.groups.split(' ').includes(source.value);option.hidden=option.disabled=!fits;}
    if(select.selectedOptions[0]?.disabled)select.value='';
  };
  source.addEventListener('change',apply);form.addEventListener('reset',()=>setTimeout(apply));apply();
}));
document.addEventListener('submit', async event => {
    const form=event.target;if(!form.matches('.api-form'))return;
    event.preventDefault();
    const inputs = new FormData(form), kind = form.dataset.kind;
    const payload = {}, number = name => Number(inputs.get(name));
    if (form.dataset.version) payload.expected_version = Number(form.dataset.version);
    let policyPreview=false;
    if(kind?.startsWith('kpi-')){
      if(kind==='kpi-policy'){for(const key of ['name','ticket_type','basis','calendar_id','reason'])payload[key]=inputs.get(key);payload.target_minutes=Number(inputs.get('target_minutes'));}
      if(kind==='kpi-report'){for(const key of ['starts_on','ends_on','cohort'])payload[key]=inputs.get(key);}
      if(kind==='kpi-adjust'){for(const key of ['agreed_start_at','requested_due_at','agreed_due_at','reason'])payload[key]=inputs.get(key);}
    } else if(kind?.startsWith('flow-')) {
      payload.reason=inputs.get('reason')||'';
      if(kind==='flow-save'){
        Object.assign(payload,{kind:inputs.get('kind'),code:inputs.get('code'),name:inputs.get('name'),active:inputs.has('active')});
        try{payload.graph=window.buildProcessGraph();}catch(reason){const box=form.querySelector('.form-error');box.textContent=reason.message;box.hidden=false;return;}
      }
      if(inputs.has('version_id'))payload.version_id=inputs.get('version_id');
      if(inputs.has('task_id'))payload.task_id=inputs.get('task_id');
      if(inputs.has('decision'))payload.decision=inputs.get('decision');
      if(kind==='flow-reassign')payload.person_ids=inputs.getAll('person_ids');
      if(['flow-start','flow-act','flow-resolve_outputs'].includes(kind)){
        payload.values={};try{form.querySelectorAll('[data-process-input]').forEach(input=>{if(input.value==='')return;const type=input.dataset.processType;payload.values[input.dataset.processInput]=['number','integer'].includes(type)?Number(input.value):type==='boolean'?input.value==='true':['json','entityset'].includes(type)?JSON.parse(input.value):input.value;});}catch(error){const box=form.querySelector('.form-error');box.textContent='JSON 입력 형식을 확인하십시오.';box.hidden=false;return;}
        if(kind==='flow-start')payload.title=inputs.get('title');
        const edge=payload.decision==='REJECT'?'reject':'next',stageValue=item=>item.multiple?[...item.selectedOptions].map(o=>o.value).join(','):item.value.trim(),given=[...form.querySelectorAll('[data-stage-input]')].filter(item=>stageValue(item)&&item.dataset.edges.split(' ').includes(edge));
        if(given.length)payload.inputs=Object.fromEntries(given.map(item=>[item.dataset.stageInput,stageValue(item)]));
      }
    } else if (kind?.startsWith('org-')) {
      payload.reason=inputs.get('reason');
      if(kind==='org-department'){for(const key of ['code','name','description','parent_id'])payload[key]=inputs.get(key);payload.active=inputs.has('active');}
      if(kind==='org-group-targets'){payload.department_ids=inputs.getAll('department_ids');payload.include_children=inputs.has('include_children');}
      if(kind==='org-menus'){payload.menu_keys=inputs.getAll('menu_keys');payload.console_button=inputs.has('console_button');payload.data_scopes={};form.querySelectorAll('[data-scope-menu]').forEach(input=>{payload.data_scopes[input.dataset.scopeMenu]??={};payload.data_scopes[input.dataset.scopeMenu][input.dataset.scopeAction]=input.value;});}
    } else if (kind === 'security-policy') {
      payload.configuration={};form.querySelectorAll('[data-policy-field]').forEach(input=>{payload.configuration[input.dataset.policyField]=input.dataset.policyType==='boolean'?input.checked:input.dataset.policyType==='integer'?Number(input.value):input.value;});
      payload.reason=inputs.get('reason');payload.apply_confirmed=inputs.has('apply_confirmed');
      policyPreview=!!event.submitter?.hasAttribute('data-policy-preview');
    } else if (['role-save','group-save'].includes(kind)) {
      Object.assign(payload,{code:inputs.get('code'),name:inputs.get('name'),description:inputs.get('description'),active:inputs.has('active'),reason:inputs.get('reason')});
      if(kind==='role-save')payload.permissions=inputs.getAll('permissions');
    } else if (kind === 'role-grant') {
      Object.assign(payload,{person_id:inputs.get('person_id'),active:inputs.has('active'),reason:inputs.get('reason')});
    } else if (kind === 'user-create' || kind === 'user-save') {
      for(const key of ['username','full_name','given_name','family_name','email','mobile_phone','office_phone','employee_id','expires_on','department_id'])if(inputs.has(key))payload[key]=inputs.get(key);
      payload.reason=inputs.get('reason');if(kind==='user-create'){payload.allocation_token=inputs.get('allocation_token');payload.role_keys=inputs.getAll('copy_roles');payload.group_ids=inputs.getAll('copy_groups');payload.invite=inputs.has('invite');if(!payload.invite)payload.password=inputs.get('password');}
    } else if (kind === 'user-reset') {
      Object.assign(payload,{password:inputs.get('password'),reason:inputs.get('reason')});
    } else if(['user-action','manage-delete','user-invite','user-session'].includes(kind)) {
      payload.reason=inputs.get('reason');if(kind==='user-session')payload.session_id=inputs.get('session_id');
    } else if (kind === 'code-group') {
      Object.assign(payload,{code:inputs.get('code'),name:inputs.get('name'),description:inputs.get('description'),active:inputs.has('active'),reason:inputs.get('reason')});
    } else if(kind === 'code-items') {
      payload.reason=inputs.get('reason');
      payload.items=Array.from(form.querySelectorAll('[data-code-item]')).map(row=>{
        const get=key=>row.querySelector('[data-code="'+key+'"]');
        return {code:get('code').value,label:get('label').value,description:get('description').value,sort_order:Number(get('sort_order').value),active:get('active').checked};
      });
    } else if (kind === 'entity-save') {
      Object.assign(payload, {code:inputs.get('code'), name:inputs.get('name'), reason:inputs.get('reason'), fields:[]});
      let invalidDefault=false;form.querySelectorAll('[data-entity-field-row]').forEach(row=>{
        const value=key=>row.querySelector('[data-field="'+key+'"]').value;
        const field={key:value('key'),label:value('label'),type:value('type'),required:row.querySelector('[data-field="required"]').checked};
        if(['choice','code'].includes(field.type)){if(value('code_group_id'))field.code_group_id=value('code_group_id');else field.options=value('options').split(',').map(v=>v.trim()).filter(Boolean);}
        if(field.type==='reference'){field.target_entity_id=value('target_entity_id');field.relationship=value('relationship');}
        for(const name of ['max_length','precision','scale']){const node=row.querySelector('[data-field="'+name+'"]');if(node&&!node.disabled&&node.value!=='')field[name]=Number(node.value);}
        const description=row.querySelector('[data-field=description]');if(description?.value)field.description=description.value;
        if(value('default')!==''){try{field.default=JSON.parse(value('default'));}catch(error){invalidDefault=true;}}if(value('default_function'))field.default_function=value('default_function');
        payload.fields.push(field);
      });
      if(invalidDefault){const box=form.querySelector('.form-error');box.textContent='기본값은 JSON 표기로 입력하십시오.';box.hidden=false;return;}
      payload.junction=inputs.has('junction_enabled')?{left_field:inputs.get('junction_left'),right_field:inputs.get('junction_right')}:{};
    } else if (kind === 'entity-publish') {
      payload.reason=inputs.get('reason');
    } else if (kind === 'entity-record') {
      payload.schema_version_id=form.dataset.schema;
      payload.values={};let invalidValue=false;
      form.querySelectorAll('[data-entity-value]').forEach(input=>{
        let value=input.multiple?Array.from(input.selectedOptions).map(option=>option.value).filter(Boolean):input.value;
        if(value==='' || (Array.isArray(value) && !value.length))return;
        if(['integer','number'].includes(input.dataset.type))value=Number(value);
        if(['json','entityset'].includes(input.dataset.type)){try{value=JSON.parse(value);}catch(error){input.setCustomValidity('올바른 JSON을 입력하십시오.');input.reportValidity();invalidValue=true;return;}input.setCustomValidity('');}
        if(input.dataset.type==='boolean')value=value==='true';
        payload.values[input.dataset.key]=value;
      });
      if(invalidValue)return;
    } else if (kind === 'plugin-configure') {
      const configuration={};
      form.querySelectorAll('[data-plugin-setting]').forEach(input=>{
        configuration[input.dataset.pluginSetting]=input.dataset.settingType==='boolean'?input.checked:input.dataset.settingType==='integer'?Number(input.value):input.value;
      });
      Object.assign(payload,{enabled:inputs.has('enabled'),reason:inputs.get('reason'),manifest_digest:form.dataset.digest,configuration});
    } else if (kind === 'plugin-preview' || kind === 'plugin-issue') {
      const data={};form.querySelectorAll('[data-plugin-input]').forEach(input=>{data[input.dataset.pluginInput]=input.value;});
      Object.assign(payload,{manifest_digest:form.dataset.digest,input:data});
    } else if (kind === 'roles') {
      payload.roles = inputs.getAll('roles');payload.reason=inputs.get('reason');
    } else if (kind === 'account' || kind === 'revoke-sessions') {
      payload.reason=inputs.get('reason');
      if (kind === 'account') payload.active=inputs.get('active')==='true';
    } else if (kind === 'membership') {
      payload.active = inputs.get('active') === 'on';payload.reason=inputs.get('reason');
      if (form.elements.manager) payload.manager = payload.active && inputs.get('manager') === 'on';
    } else if (kind === 'sla-calendar') {
      Object.assign(payload, {name: inputs.get('name'), timezone: inputs.get('timezone'),
        weekdays:inputs.getAll('weekdays').map(Number), ...(inputs.has('round_the_clock')?{starts_at:'00:00',ends_at:'24:00'}:{starts_at:inputs.get('starts_at'),ends_at:inputs.get('ends_at')}),
        holidays:[],holiday_names:{}});
      for(const line of inputs.get('holidays').split(/[\n,]+/).map(s=>s.trim()).filter(Boolean)){const [day,...name]=line.split(/\s+/);payload.holidays.push(day);if(name.length)payload.holiday_names[day]=name.join(' ');}
    } else if (kind === 'sla-policy') {
      Object.assign(payload, {name:inputs.get('name'), calendar_id:inputs.get('calendar_id'), priority:number('priority'),
        response_minutes:number('response_minutes'), resolution_minutes:number('resolution_minutes'),
        warning_percent:number('warning_percent'), pause_on_pending:inputs.get('pause_on_pending')==='on'});
    } else if (kind === 'catalog-publish') {
      Object.assign(payload, {workflow_version_id:inputs.get('workflow_version_id')||null,code:inputs.get('code'), name:inputs.get('name'), description:inputs.get('description'),
        fulfillment_group_id:inputs.get('fulfillment_group_id'), approval_required:inputs.get('approval_required')==='on',
        approver_id:inputs.get('approval_required')==='on' ? inputs.get('approver_id') : null,
        public_to_org:inputs.get('public_to_org')==='on', audience_group_ids:inputs.getAll('audience_group_ids'),
        asset_action:inputs.get('asset_action')||'NONE',category:inputs.get('category')||'',priority:number('priority')||null,target_minutes:number('target_minutes')||null,available:inputs.get('available')==='on',expected_version:number('expected_version'), fields:[]});
      form.querySelectorAll('.catalog-field-row').forEach(row=>{
        const value=key=>row.querySelector('[data-field="'+key+'"]').value;
        const field={key:value('key'),label:value('label'),type:value('type'),required:row.querySelector('[data-field="required"]').checked};
        if(field.type==='choice')field.options=value('options').split(',').map(s=>s.trim()).filter(Boolean);
        payload.fields.push(field);
      });
    } else if (kind === 'request-create') {
      payload.catalog_version_id=form.dataset.catalogVersion;
      payload.values={};
      if(form.dataset.fromIncident)Object.assign(payload,{to:'SERVICE_REQUEST',reason:inputs.get('reason'),expected_version:Number(form.dataset.version)}); // an incident becomes a request (ADR-073)
      if(form.dataset.resubmission)payload.resubmission_of=form.dataset.resubmission;
      if(form.elements.requested_for_id?.value)payload.requested_for_id=form.elements.requested_for_id.value;
      form.querySelectorAll('[data-bag="fields"]').forEach(input=>{ // attributes the workflow asks for at registration
        const type=input.dataset.type,raw=input.value;payload.fields=payload.fields||{};
        payload.fields[input.dataset.value]=raw===''?null:['integer','number'].includes(type)?Number(raw):type==='boolean'?raw==='true':raw;
      });
      form.querySelectorAll('[data-answer]').forEach(input=>{
        if(input.value==='')return;
        const type=input.dataset.answerType;
        payload.values[input.dataset.answer]=type==='integer' ? Number(input.value) : type==='boolean' ? input.value==='true' : input.value;
      });
    } else if (kind === 'stockroom') {
      Object.assign(payload,{code:inputs.get('code'),name:inputs.get('name'),location:inputs.get('location')});
    } else if (kind === 'stock-item') {
      for(const key of ['code','name','tracking','manufacturer','model'])payload[key]=inputs.get(key);
    } else if (kind === 'stock-transfer' || kind === 'stock-issue') {
      const option=form.querySelector('[name="balance"]').selectedOptions[0];
      Object.assign(payload,{item_id:option.dataset.item,source_id:option.dataset.source,expected_source_version:Number(option.dataset.version),
        quantity:number('quantity'),reason:inputs.get('reason')});
      if(kind==='stock-transfer'){
        const versions=JSON.parse(document.getElementById('stock-balance-versions').textContent);
        payload.target_id=inputs.get('target_id');payload.expected_target_version=versions[option.dataset.item+':'+payload.target_id]||0;
        payload.asset_ids=[];payload.asset_versions={};
        if(option.dataset.tracking==='SERIALIZED')for(const asset of form.querySelector('[name="asset_ids"]').selectedOptions){
          payload.asset_ids.push(asset.value);payload.asset_versions[asset.value]=Number(asset.dataset.version);
        }
      }else{
        Object.assign(payload,{person_id:inputs.get('person_id'),destination:inputs.get('destination')});
        if(inputs.get('service_request_id')){
          const request=form.querySelector('[name="service_request_id"]').selectedOptions[0];
          payload.service_request_id=request.value;payload.expected_request_version=Number(request.dataset.version);
        }
      }
    }
    const serialized = JSON.stringify(payload);
    const fingerprint=['user-create','user-save','user-reset'].includes(kind)?Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256',new TextEncoder().encode(serialized)))).map(v=>v.toString(16).padStart(2,'0')).join(''):serialized;
    if (kind === 'plugin-preview' || form.dataset.payload !== fingerprint) {
      form.dataset.payload = fingerprint;
      form.dataset.key = crypto.randomUUID();
    }
    const button = event.submitter || form.querySelector('button:not([type=button])'), error = form.querySelector('.form-error');
    desk.busy(button);
    error.hidden = true;
    let url = policyPreview?form.dataset.previewUrl:form.dataset.url;
    const method = form.dataset.method || 'POST';
    if (method === 'DELETE') url += '?expected_version=' + payload.expected_version;
    try {
      const response = await fetch(url, {method, credentials:'same-origin',
        headers:{'Content-Type':'application/json', 'X-CSRFToken': inputs.get('csrfmiddlewaretoken'), 'Idempotency-Key':form.dataset.key},
        ...(method !== 'DELETE' ? {body: serialized} : {})});
      const result = response.status === 204 ? {} : await response.json();
      if (!response.ok) {
        let message = result.error?.message || '처리에 실패했습니다.';
        if (result.error?.code === 'VERSION_CONFLICT') message += ' 입력을 복사해 두신 뒤 페이지를 새로고침하십시오.';
        throw Object.assign(new Error(desk.words(form,message)),{details:result.error?.details});
      }
      const go=url=>desk.go(form,url,button),stay=()=>desk.done(form,{button});
      if(policyPreview){const output=form.querySelector('[data-policy-output]');output.textContent=result.output.text;output.hidden=false;button.disabled=false;return;}
      if(kind==='user-invite'){desk.stale(form);document.dispatchEvent(new CustomEvent('configuration-saved',{detail:form}));const output=form.querySelector('[data-invitation-output]');output.textContent=result.invitation_url;output.hidden=false;button.disabled=false;return;}
      if (kind === 'plugin-preview' || kind === 'plugin-issue') {
        const output = form.querySelector('[data-plugin-output]');
        output.textContent = typeof result.output.text==='string'?result.output.text:JSON.stringify(result.output,null,2);
        if(kind==='plugin-issue')button.textContent='발급 결과 다시 확인';
        output.hidden = false;
        button.disabled = false;
      }
      else if(kind==='kpi-report'){stay();location.assign('/console/slm/reports/'+result.id+'/csv');}
      else if(kind==='kpi-policy')stay();
      else if(kind==='kpi-adjust')stay();
      else if('stay' in form.dataset)stay();
      else if(kind?.startsWith('flow-'))go(kind==='flow-start'||!form.dataset.detailBase?'/processes/'+result.id:form.dataset.detailBase+'/'+result.id+(['flow-save','flow-standard'].includes(kind)?'':'?tab=versions'));
      else if(kind==='org-department')go('/console/access?tab=departments&selected='+result.id);
      else if(kind==='org-delete')go('/console/access?tab=departments');
      else if (kind === 'manage-delete') go(form.dataset.listUrl);
      else if (kind === 'role-save') go('/console/roles/'+result.id);
      else if (kind === 'group-save') go('/console/groups/'+result.id);
      else if (kind === 'user-create') go('/console/users/'+result.id+'?tab=security');
      else if (kind === 'code-group') go('/console/codes/'+result.id);
      else if (kind === 'entity-save') go((form.dataset.detailBase || '/console/entities') + '/' + result.id);
      else if (form.dataset.fromIncident) go('/work/incidents/' + form.dataset.fromIncident);
      else if (kind === 'request-create') { if(!form.querySelector('[data-register-files]')||await desk.sendFiles(form,result.id,'/portal/requests/'+result.id)) go('/portal/requests/' + result.id); }
      else stay();
    } catch (err) {
      desk.refused(error, err.message || '연결을 확인하고 다시 시도하십시오.', err.details);
      error.focus();
      button.disabled = false;
    }
});

// Parts of a page bind when the page is shown and again when a save replaced them (dialogs.js).
desk.ready(root=>{
// a time field ends at 23:59, so a round-the-clock calendar is a choice of its own
for(const all of desk.all(root,'[name=round_the_clock]')){
  const show=()=>{for(const name of ['starts_at','ends_at'])all.form.elements[name].disabled=all.checked;};
  all.addEventListener('change',show);all.form.addEventListener('reset',()=>setTimeout(show));
}
const fieldButton=desk.all(root,'#add-catalog-field')[0];
if(fieldButton){
  let fieldCount=0;
  fieldButton.addEventListener('click',()=>{
    const container=document.getElementById('catalog-fields');
    if(container.children.length>=20)return;
    const fragment=document.getElementById('catalog-field-template').content.cloneNode(true);
    const row=fragment.querySelector('.catalog-field-row');
    row.querySelector('[data-field="key"]').value='field_'+(++fieldCount);
    row.querySelector('.remove-field').addEventListener('click',()=>row.remove());
    container.appendChild(fragment);
    row.querySelector('[data-field="label"]').focus();
  });
  const code=document.getElementById('catalog-code'),expected=code.form.elements.expected_version;
  // read when it is needed: after a publication the list below is new while this form may be the same one
  code.addEventListener('input',()=>{expected.value=JSON.parse(document.getElementById('catalog-version-map').textContent)[code.value.trim().toUpperCase()]||0;});
  // [새 버전] starts from what is published now, so only what changes has to be typed
  fieldButton.form.fillVersion=now=>{
    const form=code.form;form.reset();
    // the search boxes put themselves back right after a reset: fill in after them
    setTimeout(()=>{
      for(const name of ['code','name','description','workflow_version_id','fulfillment_group_id','category','priority','target_minutes','asset_action'])form.elements[name].value=now[name]??'';
      for(const name of ['approval_required','public_to_org','available'])form.elements[name].checked=now[name];
      const groups=form.elements.audience_group_ids;
      for(const o of groups.options)o.selected=now.audience_group_ids.includes(o.value);
      if(now.approver_id)form.elements.approver_id.dispatchEvent(new CustomEvent('lookup-set',{detail:{id:now.approver_id,name:now.approver_name}}));
      for(const field of now.fields){
        fieldButton.click();
        const row=document.getElementById('catalog-fields').lastElementChild,box=key=>row.querySelector(`[data-field="${key}"]`);
        for(const key of ['key','label','type'])box(key).value=field[key];
        box('options').value=(field.options||[]).join(', ');box('required').checked=field.required;
      }
      code.dispatchEvent(new Event('input',{bubbles:true}));
      code.closest('dialog').scrollTop=0;form.elements.name.focus();
    });
  };
  code.form.addEventListener('reset',()=>{document.getElementById('catalog-fields').replaceChildren();expected.value=0;fieldCount=0;});
}

for(const button of desk.all(root,'[data-new-version]'))button.addEventListener('click',()=>{
  const form=document.getElementById('catalog-publish-form');desk.show(form.closest('dialog'));
  form.fillVersion(JSON.parse(document.getElementById('catalog-current').textContent)[button.dataset.newVersion]);
});

desk.all(root,'.stock-transfer-form').forEach(form=>{
  const source=form.querySelector('[name="balance"]'),assets=form.querySelector('[name="asset_ids"]');
  source.addEventListener('change',()=>{
    const option=source.selectedOptions[0],serialized=option.dataset.tracking==='SERIALIZED';
    form.querySelector('[data-serial-transfer]').hidden=!serialized;
    for(const asset of assets.options){asset.disabled=!serialized||asset.dataset.item!==option.dataset.item||asset.dataset.source!==option.dataset.source;asset.selected=false;}
  });
});


const entityFields = desk.all(root,'#entity-fields')[0];
if (entityFields) {
  let nextField = 0;
  const addEntityField = (field = {}) => {
    if(entityFields.children.length >= 30)return;
    const fragment = document.getElementById('entity-field-template').content.cloneNode(true);
    const row = fragment.querySelector('[data-entity-field-row]');
    const control = key => row.querySelector('[data-field="'+key+'"]');
    let generatedKey;
    do {generatedKey='field_'+(++nextField);}
    while(Array.from(entityFields.querySelectorAll('[data-field="key"]')).some(input=>input.value===generatedKey));
    control('key').value=field.key || generatedKey;
    control('label').value=field.label || '';
    control('type').value=field.type || 'text';
    control('required').checked=field.required === true;
    for(const name of ['max_length','precision','scale'])control(name).value=field[name]??'';
    control('default').value=field.default===undefined?'':JSON.stringify(field.default);control('default_function').value=field.default_function||'';
    control('description').value=field.description||'';
    control('options').value=(field.options || []).join(', ');
    control('code_group_id').value=field.code_group_id || '';
    control('target_entity_id').value=field.target_entity_id || '';
    control('relationship').value=field.relationship || 'many_to_one';
    function updateType(){
      control('max_length').disabled=!['text','textarea','email','phone','url'].includes(control('type').value);
      for(const name of ['precision','scale'])control(name).disabled=control('type').value!=='decimal';
      control('code_group_id').disabled=!['choice','code'].includes(control('type').value);
      control('options').disabled=control('type').value!=='choice' || !!control('code_group_id').value;
      row.querySelectorAll('[data-reference-settings]').forEach(input=>{input.disabled=control('type').value!=='reference';});
    }
    control('type').addEventListener('change',updateType);
    control('code_group_id').addEventListener('change',updateType);
    row.querySelector('[data-remove-field]').addEventListener('click',()=>row.remove());
    row.querySelectorAll('[data-move-field]').forEach(button=>button.addEventListener('click',()=>{
      if(button.dataset.moveField==='-1' && row.previousElementSibling)row.previousElementSibling.before(row);
      if(button.dataset.moveField==='1' && row.nextElementSibling)row.nextElementSibling.after(row);
    }));
    updateType();
    entityFields.appendChild(fragment);
  };
  const initial=JSON.parse(document.getElementById('entity-draft-fields').textContent);
  initial.forEach(addEntityField);

  document.getElementById('add-entity-field').addEventListener('click',()=>addEntityField());
}
});

// Mobile shell navigation is shared by the portal and the operator console.
const shellMenu = document.querySelector('.shell-menu-toggle');
const navigationBackdrop = document.querySelector('.navigation-backdrop');
if (shellMenu && navigationBackdrop) {
  function closeNavigation(restoreFocus = true) {
    document.body.classList.remove('navigation-open');
    shellMenu.setAttribute('aria-expanded', 'false');
    shellMenu.setAttribute('aria-label', '메뉴 열기');
    navigationBackdrop.hidden = true;
    if (restoreFocus) shellMenu.focus();
  }
  // what can be reached in the menu: links and the headings that fold their group
  const menuStops = () => [...document.querySelectorAll('#primary-navigation :is(a[href], button)')].filter(el => el.getClientRects().length > 0);
  shellMenu.addEventListener('click', () => {
    if (document.body.classList.contains('navigation-open')) {closeNavigation(); return;}
    document.body.classList.add('navigation-open');
    shellMenu.setAttribute('aria-expanded', 'true');
    shellMenu.setAttribute('aria-label', '메뉴 닫기');
    navigationBackdrop.hidden = false;
    menuStops()[0]?.focus();
  });
  navigationBackdrop.addEventListener('click', () => closeNavigation());
  document.addEventListener('keydown', event => {
    if (!document.body.classList.contains('navigation-open')) return;
    if (event.key === 'Escape') {closeNavigation(); return;}
    if (event.key === 'Tab') {
      const links = menuStops();
      const first = links[0], last = links[links.length - 1];
      if (!first) return;
      if (document.activeElement === shellMenu) {
        event.preventDefault(); (event.shiftKey ? last : first).focus();
      } else if (event.shiftKey && document.activeElement === first) {
        event.preventDefault(); shellMenu.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault(); shellMenu.focus();
      }
    }
  });
  document.querySelectorAll('#primary-navigation a').forEach(link => link.addEventListener('click', () => closeNavigation(false)));
  window.matchMedia('(min-width:681px)').addEventListener('change', event => {if(event.matches)closeNavigation(false);});
}


// Full-page tab links preserve their address; warn before discarding edited forms.
const dirtyConfigurationForms=new Set();
document.addEventListener('input',event=>{const form=event.target.closest('form[data-track-changes]');if(form)dirtyConfigurationForms.add(form);});
document.addEventListener('change',event=>{const form=event.target.closest('form[data-track-changes]');if(form)dirtyConfigurationForms.add(form);});
document.addEventListener('configuration-saved',event=>dirtyConfigurationForms.delete(event.detail));
document.addEventListener('reset',event=>dirtyConfigurationForms.delete(event.target)); // a dialog closed without saving
window.addEventListener('beforeunload',event=>{if(dirtyConfigurationForms.size){event.preventDefault();event.returnValue='';}});
desk.ready(root=>desk.all(root,'[data-new-plugin-issue]').forEach(button=>button.addEventListener('click',()=>{
  const form=button.closest('form');delete form.dataset.key;delete form.dataset.payload;
  form.querySelector('[data-plugin-output]').hidden=true;
  form.querySelector('button[type=submit]').textContent='실제 발급';
})));
document.addEventListener('click',event=>{
  if(event.target.id!=='add-common-code')return;
  const rows=document.getElementById('common-code-items');if(rows.children.length>=100)return;
  const fragment=document.getElementById('common-code-template').content.cloneNode(true);
  rows.appendChild(fragment);dirtyConfigurationForms.add(rows.closest('form'));
});

document.addEventListener('click',event=>{const button=event.target.closest('[data-remove-code-row]');if(button){const form=button.closest('form');button.closest('[data-code-item]').remove();dirtyConfigurationForms.add(form);}});

const activationToken=document.getElementById('activation-token');if(activationToken && location.hash){activationToken.value=decodeURIComponent(location.hash.slice(1));history.replaceState(null,'',location.pathname);}


// Native dialogs provide focus containment, Escape dismissal and focus return.
// What belongs together stands together, in two columns (one on a narrow window). Roles and groups stand beside each other
// while both are short; a long list takes the whole width and runs in two columns itself.
function showProfile(content,value){
  const make=(tag,text,name)=>{const e=document.createElement(tag);if(text)e.textContent=text;if(name)e.className=name;return e;};
  const block=(title,full,...parts)=>{const e=make('section','','profile-block'+(full?' full':''));e.append(make('h3',title),...parts);content.append(e);};
  const pairs=(...rows)=>{const list=make('dl');for(const [label,text] of rows){const row=make('div');row.append(make('dt',label),make('dd',text));list.append(row);}return list;};
  const names=rows=>{if(!rows.length)return make('p','없음');const list=make('ul');for(const x of rows){const item=make('li');item.append(make('span',x.name),make('small',x.paths.join(' / ')));list.append(item);}return list;};
  const long=Math.max(value.roles.length,value.groups.length)>5;
  block('기본 정보',false,pairs(['이름',value.name],['로그인 ID',value.username],['부서',value.department]));
  block('연락처',false,pairs(['이메일',value.email||'-'],['휴대전화',value.mobile_phone||'-'],['사무실 전화',value.office_phone||'-']));
  block('대결',true,pairs(['내 대결자',value.away||'없음'],['내가 대신하는 사람',value.stands_in.join(', ')||'없음']));
  block('적용 역할',long,names(value.roles));
  block('소속 그룹',long,names(value.groups));
}
const profileDialog=document.getElementById('self-profile-dialog');
document.querySelectorAll('[data-profile-open]').forEach(button=>button.addEventListener('click',async()=>{
  const content=profileDialog.querySelector('[data-profile-content]');content.textContent='불러오는 중…';profileDialog.showModal();
  try{const response=await fetch('/account/profile',{credentials:'same-origin',headers:{Accept:'application/json'}});if(!response.ok)throw Error('사용자 정보를 불러오지 못했습니다. 다시 로그인하십시오.');const value=await response.json();content.textContent='';showProfile(content,value);const own=profileDialog.querySelector('[data-own-contacts]');if(own)own.hidden=!value.own_contacts;}catch(error){content.textContent=error.message;}
}));
profileDialog?.querySelectorAll('[data-dialog-page]').forEach(link=>link.addEventListener('click',()=>profileDialog.close())); // its window takes the place of this one
profileDialog?.querySelector('[data-profile-close]').addEventListener('click',()=>profileDialog.close());
profileDialog?.addEventListener('click',event=>{if(event.target===profileDialog){const box=profileDialog.getBoundingClientRect();if(event.clientX<box.left||event.clientX>box.right||event.clientY<box.top||event.clientY>box.bottom)profileDialog.close();}});
desk.ready(root=>desk.all(root,'[data-copy-load]').forEach(button=>button.addEventListener('click',async()=>{
 const form=button.closest('form'),kind=button.dataset.copyLoad,id=form.querySelector(kind==='user'?'[data-copy-person]':'[data-copy-department]').value,error=form.querySelector('[data-copy-error]');
 form.querySelector('[name=allocation_token]').value='';for(const selector of ['[data-copy-roles]','[data-copy-groups]'])form.querySelector(selector).textContent='';
 if(!id){error.textContent='복제 원본을 선택하십시오.';return;}
 button.disabled=true;error.textContent='';
 try{const response=await fetch('/api/v1/organization-access/copy?'+new URLSearchParams({kind,id}),{credentials:'same-origin'});const result=await response.json();if(!response.ok)throw Error(result.error?.message||'조회 실패');form.querySelector('[name=allocation_token]').value=result.token;for(const [items,selector,name,key] of [[result.roles,'[data-copy-roles]','copy_roles','key'],[result.groups,'[data-copy-groups]','copy_groups','id']]){const output=form.querySelector(selector);if(!items.length)output.textContent='복제 가능한 항목이 없습니다.';for(const item of items){const label=document.createElement('label'),checkbox=document.createElement('input');label.className='check';checkbox.type='checkbox';checkbox.name=name;checkbox.value=item[key];checkbox.checked=true;label.append(checkbox,document.createTextNode(item.name+' · '+item.paths.join(' / ')));output.append(label);}}}catch(reason){error.textContent=reason.message;}finally{button.disabled=false;}
})));

// Clear JSON parse errors when the user corrects the input.
document.addEventListener('input',event=>{if(event.target.matches?.('[data-entity-value]'))event.target.setCustomValidity('');});

// a choice that applies at once (고객사 at the top of the screen)
document.querySelectorAll('select[data-auto-submit]').forEach(el=>el.addEventListener('change',()=>el.form.submit()));
