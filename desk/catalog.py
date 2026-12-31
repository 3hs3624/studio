"""Catalog publication, request intake and single designated-approver workflow."""
import re
import uuid
from datetime import date
from django.db.models import Q, OuterRef, Subquery
from django.utils import timezone
from . import services as s
from .contacts import hides_contacts
from .models import (CatalogItem, CatalogVersion, CatalogAudience, ServiceRequest, RequestApproval,
    ApprovalDecision, Ticket, Person, Group, Membership, RoleGrant, Notification, Comment)

WORK_STATES = ['APPROVED','IN_PROGRESS','PENDING','FULFILLED','CLOSED','TRANSFERRED']
REQUEST_ACTIONS = ('START','RETURN','RESUBMIT','FULFILL','WAIT','RESUME','CLOSE','EXPIRE','REOPEN','CANCEL','RATE')
FIELD_TYPES = ['text','textarea','integer','choice','date','boolean']

def require_manager(p):
    if not s.manager(p):
        s.fail('FORBIDDEN','서비스 관리자 권한이 필요합니다.',403)

def membership_ids(p):
    return Membership.objects.filter(organization=p.organization,person=p,group__active=True).values_list('group_id',flat=True)

def latest_versions(p,eligible=True):
    latest=CatalogVersion.objects.filter(item_id=OuterRef('item_id')).order_by('-version').values('id')[:1]
    qs=CatalogVersion.objects.filter(organization=p.organization,id=Subquery(latest)).select_related('item','approver','fulfillment_group')
    if eligible:
        qs=qs.filter(available=True).filter(Q(public_to_org=True)|Q(audiences__group_id__in=membership_ids(p))).distinct()
    return qs

def offering(p,item_id):
    version=latest_versions(p).filter(item_id=item_id).first()
    if not version:
        s.fail('NOT_FOUND','신청 가능한 서비스를 찾을 수 없습니다.',404)
    return version

def catalog_data(v,management=False):
    data={'id':str(v.item_id),'catalog_version_id':str(v.id),'code':v.item.code,'name':v.name,
          'workflow_version_id':str(v.workflow_version_id) if v.workflow_version_id else None,'workflow_name':v.workflow_version.definition.name if v.workflow_version_id else None,'workflow_version':v.workflow_version.version if v.workflow_version_id else None,'description':v.description,'version':v.version,'fields':v.fields,'approval_required':v.approval_required}
    if management:
        data.update(fulfillment_group_id=str(v.fulfillment_group_id),approver_id=str(v.approver_id) if v.approver_id else None,
            public_to_org=v.public_to_org,asset_action=v.asset_action,available=v.available,category=v.category,priority=v.priority,target_minutes=v.target_minutes,
            audience_group_ids=[str(x) for x in v.audiences.values_list('group_id',flat=True)])
    return data

def validate_fields(fields):
    if not isinstance(fields,list) or len(fields)>20:
        s.fail('INVALID_FORM','신청 항목은 최대 20개입니다.')
    seen=set()
    result=[]
    for field in fields:
        s.check_fields(field,['key','label','type','required','options'],['key','label','type','required'])
        key=field['key']
        if not isinstance(key,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}',key) or key in seen:
            s.fail('INVALID_FORM','항목 식별자는 중복 없는 영문 소문자·숫자·밑줄이어야 합니다.')
        if field['type'] not in FIELD_TYPES or type(field['required']) is not bool:
            s.fail('INVALID_FORM','항목 종류와 필수 여부를 확인하십시오.')
        clean={'key':key,'label':s.text(field,'label',100),'type':field['type'],'required':field['required']}
        if field['type']=='choice':
            options=field.get('options')
            if not isinstance(options,list) or not 1<=len(options)<=30 or any(not isinstance(x,str) or not x.strip() or len(x)>100 for x in options):
                s.fail('INVALID_FORM','선택지는 1~30개, 각 100자 이내여야 합니다.')
            options=[x.strip() for x in options]
            if len(set(options))!=len(options):
                s.fail('INVALID_FORM','선택지는 중복될 수 없습니다.')
            clean['options']=options
        elif field.get('options'):
            s.fail('INVALID_FORM','선택 항목에만 선택지를 지정하십시오.')
        seen.add(key)
        result.append(clean)
    return result

def validate_values(fields,values):
    if not isinstance(values,dict) or set(values)-{f['key'] for f in fields}:
        s.fail('INVALID_ANSWERS','허용된 신청 항목만 입력하십시오.')
    result={}
    for field in fields:
        key=field['key']
        if key not in values:
            if field['required']:
                s.fail('REQUIRED_ANSWER',field['label']+' 항목을 입력하십시오.')
            continue
        value=values[key]
        kind=field['type']
        valid=True
        if kind in ('text','textarea'):
            valid=isinstance(value,str) and len(value)<=(4000 if kind=='textarea' else 2000)
            if valid:
                value=value.strip()
                valid=bool(value) or not field['required']
        elif kind=='integer':
            valid=type(value) is int and -1_000_000_000<=value<=1_000_000_000
        elif kind=='boolean':
            valid=type(value) is bool
        elif kind=='choice':
            valid=isinstance(value,str) and value in field['options']
        elif kind=='date':
            try:
                valid=isinstance(value,str) and date.fromisoformat(value).isoformat()==value
            except ValueError:
                valid=False
        if not valid:
            s.fail('INVALID_ANSWER',field['label']+' 입력 형식을 확인하십시오.')
        result[key]=value
    return result

def publish(p,data,request_id):
    require_manager(p)
    names=['code','name','description','fulfillment_group_id','approval_required','approver_id',
           'public_to_org','audience_group_ids','available','fields','expected_version']
    s.check_fields(data,names+['workflow_version_id','asset_action','category','priority','target_minutes'],names)
    code=s.text(data,'code',40).upper()
    if not re.fullmatch(r'[A-Z][A-Z0-9_-]{0,39}',code):
        s.fail('INVALID_CODE','서비스 코드는 영문자로 시작하는 영문·숫자·밑줄·하이픈이어야 합니다.')
    for key in ['approval_required','public_to_org','available']:
        if type(data[key]) is not bool:
            s.fail('INVALID_CATALOG','공개·승인·신청 허용 여부를 확인하십시오.')
    asset_action=data.get('asset_action') or 'NONE'
    from .resource_rules import ASSET_ACTIONS
    if asset_action not in ASSET_ACTIONS:s.fail('INVALID_CATALOG','자산 처리는 없음·지급·반납 중에서 고르십시오.')
    from .catalog_rules import checked
    settled=checked(p.organization,data)
    expected=data['expected_version']
    if type(expected) is not int or expected<0:
        s.fail('INVALID_VERSION','게시 기준 버전은 0 이상의 정수여야 합니다.')
    item=CatalogItem.objects.filter(organization=p.organization,code=code).first()
    latest=item.versions.order_by('-version').first() if item else None
    if expected!=(latest.version if latest else 0):
        s.fail('VERSION_CONFLICT','카탈로그가 변경되었습니다. 최신 버전을 다시 확인하십시오.',409)
    group=Group.objects.filter(id=s.identifier(data['fulfillment_group_id']),organization=p.organization,active=True).first()
    if not group:
        s.fail('INVALID_GROUP','활성 처리 그룹을 선택하십시오.')
    workflow=None
    from .models import ProcessBinding
    binding=ProcessBinding.objects.filter(organization=p.organization,menu_key='service-request').first()
    workflow_id=data.get('workflow_version_id') or (str(binding.version_id) if binding else None)
    if workflow_id:
        from .process_engine import version as process_version
        workflow=process_version(p,workflow_id,'WORKFLOW',True)
        if not workflow.graph.get('staged'):data={**data,'approval_required':False,'approver_id':None}
        elif workflow.graph.get('object_key')!='SERVICE_REQUEST':s.fail('INVALID_WORKFLOW','서비스 요청의 업무 단계를 움직이는 워크플로우를 선택하십시오.')
    approver=None
    if data['approval_required']:
        if not data['approver_id']:s.fail('INVALID_APPROVER','지정 승인자를 선택하십시오.')
        approver=Person.objects.filter(id=s.identifier(data['approver_id']),organization=p.organization,active=True,user__is_active=True).first()
        if not approver:
            s.fail('INVALID_APPROVER','활성 승인자를 선택하십시오.')
    elif data['approver_id'] is not None:
        s.fail('INVALID_APPROVER','승인이 없으면 승인자는 비워야 합니다.')
    elif not workflow or workflow.graph.get('staged'):
        from .stage_actions import approval_needed
        if approval_needed(p.organization,'SERVICE_REQUEST',False):s.fail('APPROVER_REQUIRED','워크플로우에서 승인 단계가 필수입니다. 승인 필요와 승인자를 지정하십시오.')
    ids=data['audience_group_ids']
    if not isinstance(ids,list) or len(ids)>30:
        s.fail('INVALID_AUDIENCE','공개 그룹은 최대 30개입니다.')
    ids=[s.identifier(x) for x in ids]
    if len(set(ids))!=len(ids) or (data['public_to_org'] and ids) or (not data['public_to_org'] and not ids):
        s.fail('INVALID_AUDIENCE','조직 전체 또는 중복 없는 특정 그룹 공개를 선택하십시오.')
    groups=list(Group.objects.filter(id__in=ids,organization=p.organization,active=True))
    if len(groups)!=len(ids):
        s.fail('INVALID_AUDIENCE','같은 조직의 활성 그룹만 선택하십시오.')
    fields=validate_fields(data['fields'])
    if workflow and not workflow.graph.get('staged'):
        types={'text':'text','textarea':'text','choice':'text','date':'text','integer':'number','boolean':'boolean'}
        for field in workflow.graph.get('fields',[]):
            source=next((f for f in fields if f['key']==field['key']),None)
            if not source and not field['required']:continue
            if not source or types[source['type']]!=field['type'] or (field['required'] and not source['required']):s.fail('WORKFLOW_FORM_MISMATCH','워크플로우 입력 항목을 신청 양식에 같은 유형·필수 조건으로 구성하십시오.')
    if not item:
        item=CatalogItem.objects.create(organization=p.organization,code=code)
    version=CatalogVersion.objects.create(workflow_version=workflow,organization=p.organization,item=item,version=expected+1,
        name=s.text(data,'name',200),description=s.text(data,'description',10000),fulfillment_group=group,
        approver=approver,approval_required=data['approval_required'],public_to_org=data['public_to_org'],available=data['available'],fields=fields,asset_action=asset_action,**settled)
    for audience in groups:
        CatalogAudience.objects.create(organization=p.organization,catalog_version=version,group=audience)
    s.record(p,version,'CATALOG_PUBLISHED',request_id,after={'item_id':str(item.id),'code':code,'version':version.version,'available':version.available})
    return catalog_data(version,True),201

def request_staff(p,t):
    if s.manager(p) or (t.status in WORK_STATES and t.group_id in s.group_ids(p)): return True
    from .delegations import standing_for
    return t.status in WORK_STATES and t.assignee_id is not None and t.assignee_id in standing_for(p,'SERVICE_REQUEST')  # delegation (대결)

def decides(p,t,approval):
    """The approver, or whoever stands in for them (ADR-120)."""
    if approval.approver_id==p.id:return t.requested_by_id!=p.id
    from .delegations import own_allowed,standing_for
    return approval.approver_id in standing_for(p,'SERVICE_REQUEST') and (t.requested_by_id!=p.id or own_allowed(t))

def asset_requests(p):
    """Requests in progress that wait for an asset to be issued or taken back: the asset managers are told of them and do it."""
    if 'ASSET_MANAGER' not in s.roles(p):return Q(pk__in=[])
    return Q(status='IN_PROGRESS',service_request__catalog_version__asset_action__in=['ISSUE','RETURN'])

def asset_step(p,t):return Ticket.objects.filter(asset_requests(p),id=t.id).exists()

def flow_requests(p,**task):
    """Requests with a step for this person in the workflow that moves their stages."""
    from .models import ProcessAssignment
    return ProcessAssignment.objects.filter(organization=p.organization,person=p,task__run__object_key='SERVICE_REQUEST',**task).values('task__run__object_id')

def request_query(p,scope='visible'):
    qs=Ticket.objects.filter(organization=p.organization,type='SERVICE_REQUEST').select_related('service_request','group','assignee','requested_by','request_approval')
    from .object_security import row_filter
    qs=row_filter(p,'SERVICE_REQUEST',qs)
    # System administrators audit all requests within their own organization.
    if 'ORG_ADMIN' in s.roles(p):
        return qs.filter(requested_by=p) if scope=='mine' else qs
    from .data_access import restrict
    qs=restrict(p,'requests',qs,'requested_by','assignee_id')
    if scope=='mine':
        return qs.filter(requested_by=p)
    from .approval_lines import involved
    from .delegations import standing_for
    delegated=Q(assignee_id__in=standing_for(p,'SERVICE_REQUEST'),status__in=WORK_STATES)
    if scope=='queue':
        return qs if s.manager(p) else qs.filter(Q(group_id__in=s.group_ids(p),status__in=WORK_STATES)|delegated)
    if s.manager(p):
        return qs
    return qs.filter(delegated|Q(requested_by=p)|Q(request_approval__approver=p)|Q(request_approval__approver_id__in=standing_for(p,'SERVICE_REQUEST'),status='PENDING_APPROVAL')|Q(id__in=ApprovalDecision.objects.filter(actor=p).values('approval__ticket_id'))|involved(p,'SERVICE_REQUEST')|Q(group_id__in=s.group_ids(p),status__in=WORK_STATES)|Q(process_run__tasks__assignments__person=p)|Q(process_run__descendant_runs__tasks__assignments__person=p)|Q(id__in=flow_requests(p))|Q(id__in=registered_for_others(p))|asset_requests(p)).distinct()

def registered_for_others(p):
    """Requests this person registered on behalf of somebody else (proxy registration, ADR-070)."""
    from .models import ProxyRegistration
    return ProxyRegistration.objects.filter(registered_by=p).values('ticket_id')

def own_flow(v):
    """A workflow that runs the request by itself (before ADR-065); one that moves its stages leaves the request commands in place."""
    return bool(v.workflow_version_id) and not v.workflow_version.graph.get('staged')

def without_own_flow(path=''):
    return Q(**{path+'workflow_version__isnull':True})|Q(**{path+'workflow_version__graph__staged':True})

def get_request(p,ident,lock=False):
    # No nullable joins in SELECT FOR UPDATE; the organization is already locked for commands.
    qs=Ticket.objects.filter(organization=p.organization,type='SERVICE_REQUEST')
    if lock:
        qs=qs.select_for_update()
    t=qs.filter(id=ident).first()
    from .stages import engine_moves
    if not t or not engine_moves('SERVICE_REQUEST',t.id) and not request_query(p).filter(id=ident).exists():
        s.fail('NOT_FOUND','서비스 요청을 찾을 수 없습니다.',404)
    return t

def approval_for(t):
    try:
        return t.request_approval
    except RequestApproval.DoesNotExist:
        return None

def allowed_actions(p,t):
    from .stages import blocked,engine_moves
    if engine_moves('SERVICE_REQUEST',t.id):  # the transition fixes the source; only the requester rates the service
        return ['START','FULFILL','WAIT','RESUME','RETURN','RESUBMIT','EXPIRE','REOPEN','CANCEL']+(['CLOSE'] if t.requested_by_id==p.id else [])
    if own_flow(t.service_request.catalog_version):return ['RATE'] if can_rate(p,t) else []
    actions=[]
    owner=t.requested_by_id==p.id
    from . import process_marks as marks
    if marks.can_resubmit(p,'SERVICE_REQUEST',t):
        actions.append('RESUBMIT')
    from .itsm_flow import acts_for,can_receive
    from .catalog_rules import forbidden
    own_only=owner and t.status in ('APPROVED','IN_PROGRESS') and forbidden(t)  # somebody else has to receive and finish it
    if can_receive(p,'SERVICE_REQUEST',t):
        if not own_only:actions.append('START')
        if marks.can_return(p,'SERVICE_REQUEST',t):actions.append('RETURN')
    working=t.status in ('IN_PROGRESS','PENDING') and request_staff(p,t) and (acts_for(p, t) or s.manager(p))
    if working:
        actions+=([] if own_only else ['FULFILL'])+['WAIT'] if t.status=='IN_PROGRESS' else ['RESUME']
    if working or owner and t.status in ('PENDING_APPROVAL','APPROVED','RETURNED'):
        actions.append('CANCEL')
    if t.status=='FULFILLED' and owner:
        actions+=['CLOSE','REOPEN']
    if t.status=='FULFILLED' and s.manager(p):
        actions.append('EXPIRE')
    if actions:
        from .statemachine import disabled
        off=disabled(p.organization,'SERVICE_REQUEST')|blocked(p,'SERVICE_REQUEST',t);actions=[a for a in actions if a not in off]
    return actions

@hides_contacts
def stands_in(approval,decision):
    """Who decided in the place of the approver, or who may while the approval waits (ADR-120); '' when nobody else."""
    if decision:return decision.actor.display_name if decision.actor_id!=approval.approver_id else ''
    from .delegations import deputies
    return ', '.join(x.display_name for x in deputies([approval.approver_id],'SERVICE_REQUEST').get(approval.approver_id,[])) if approval.status=='PENDING' else ''

def request_data(p,t,detail=True):
    sr=t.service_request
    approval=approval_for(t)
    result={'id':str(t.id),'number':t.number,'title':t.title,'status':t.status,'version':t.row_version,
        'created_at':t.created_at.isoformat(),'updated_at':t.updated_at.isoformat(),
        'catalog_name':sr.snapshot['name'],'catalog_version':sr.snapshot['version'],
        'group':{'id':str(t.group_id),'name':t.group.name},'assignee':s.person_data(t.assignee) if t.assignee else None}
    from .process_marks import data as marks
    result.update(marks('SERVICE_REQUEST',t))
    if not detail:
        return result
    decision=ApprovalDecision.objects.filter(approval=approval).order_by('-created_at').first() if approval and approval.status!='PENDING' else None
    from .itsm_flow import can_assign,can_take
    result.update(requested_by=s.person_data(t.requested_by),catalog_item_id=sr.snapshot['id'],
        fields=sr.snapshot['fields'],values=sr.values,resubmission_of=str(sr.resubmission_of_id) if sr.resubmission_of_id else None,
        allowed_actions=allowed_actions(p,t),can_assign=can_assign(p,'SERVICE_REQUEST',t) or can_take(p,'SERVICE_REQUEST',t),
        can_comment_internal=request_staff(p,t),can_decide=bool(approval and approval.status=='PENDING' and t.status=='PENDING_APPROVAL' and decides(p,t,approval)),
        approval={'approver':s.person_data(approval.approver),'status':approval.status,'stands_in':stands_in(approval,decision),
                  'decision':decision.decision if decision else None,'reason':decision.reason if decision else None} if approval else None)
    from .approval_lines import may_vote,open_round
    line=open_round('SERVICE_REQUEST',t)
    if line:result['can_decide']=may_vote(p,'SERVICE_REQUEST',t,line)
    result['survey']=survey_data(t)
    if t.status=='FULFILLED' or can_rate(p,t):
        from .policies import values as policy_values
        asked=policy_values(t,'request.survey')
        if asked['use']=='ON':result['ask_score_'+asked['scale']]=True
    from .assets import request_asset_events
    result['asset_action']=sr.catalog_version.asset_action
    result['asset_events']=request_asset_events(p,t)
    from .stages import may_decide
    if result['can_decide'] and not may_decide(p,'SERVICE_REQUEST',t):result['can_decide']=False
    if own_flow(sr.catalog_version):
        from .models import ProcessRun
        run=ProcessRun.objects.filter(ticket=t).first()
        from .stages import ballot
        result.update(can_assign=False,can_decide=bool(run and run.status in ('ACTIVE','BLOCKED') and ballot(p,run)),process_run_id=str(run.id) if run else None,process_status=run.status if run else None)
        if run and (run.graph.get('screen') or any(node.get('screen') for node in run.graph['nodes'])):
            from .process_engine import task_fields
            tasks=list(run.tasks.filter(status='OPEN')) or list(run.tasks.order_by('-created_at')[:1]);visible=set()
            for task in tasks:
                node=next(n for n in run.graph['nodes'] if n['key']==task.node_key)
                visible.update(field['key'] for field in task_fields(p,run,node,task))
            result['fields']=[field for field in result['fields'] if field['key'] in visible];result['values']={key:value for key,value in result['values'].items() if key in visible}
    return result

def notify(p,t,event,kind,recipients):
    from . import tenancy
    people=Person.objects.filter(id__in=set(recipients),organization=p.organization,active=True,user__is_active=True)
    if kind=='APPROVAL_REQUESTED':
        from .delegations import with_deputies
        people=with_deputies(people,'SERVICE_REQUEST')
    for person in tenancy.handlers(people,t):
        if request_query(person).filter(id=t.id).exists():
            Notification.objects.get_or_create(organization=p.organization,recipient=person,ticket=t,event=event,defaults={'kind':kind})

def ready_recipients(t):
    from .permissions import people_with
    managers=people_with(t.organization,'service.manage').values_list('id',flat=True)
    agents=people_with(t.organization,'service.work').filter(membership__group=t.group).values_list('id',flat=True)
    return set(managers)|set(agents)

def authorize(p,op,target):
    if op in ('catalog_publish','catalog_decide'):
        require_manager(p)
        return
    if op=='req_create':
        return
    t=get_request(p,target,True)
    from .data_access import can_write
    if not can_write(p,'requests',t,'requested_by','assignee_id'):s.fail('FORBIDDEN','이 요청의 변경 범위를 벗어났습니다.',403)
    if op in ('req_assign','req_decision','req_action') and own_flow(t.service_request.catalog_version):
        if op=='req_action' and can_rate(p,t) or op=='req_decision' and request_data(p,t)['can_decide']:return
        s.fail('WORKFLOW_MANAGED','연결된 워크플로우 업무·결재 화면에서 처리하십시오.',409)
    if op=='req_assign' and not request_staff(p,t):
        s.fail('FORBIDDEN','요청 처리 권한이 없습니다.',403)
    if op=='req_decision':
        approval=approval_for(t)
        from .approval_lines import may_vote,open_round
        line=open_round('SERVICE_REQUEST',t)
        if not (may_vote(p,'SERVICE_REQUEST',t,line) if line else approval and decides(p,t,approval)):
            s.fail('FORBIDDEN','지정 승인자만 결정할 수 있습니다.',403)

def replay(p,op,data,result,target):
    if op in ('req_create','req_assign','req_action','req_decision'):
        t=get_request(p,s.identifier(result['id']))
        if op=='req_action':
            action=data.get('action')
            from .itsm_flow import acts_for
            worker=request_staff(p,t) and (acts_for(p, t) or s.manager(p))
            allowed=(t.requested_by_id==p.id) if action in ('CLOSE','REOPEN','RESUBMIT') else (t.requested_by_id==p.id or worker) if action=='CANCEL' else s.manager(p) if action=='EXPIRE' else worker
            if not allowed:
                s.fail('FORBIDDEN','현재 처리 권한이 없습니다.',403)
        current=request_data(p,t)
        for key in ('allowed_actions','can_assign','can_comment_internal','can_decide'):
            result[key]=current[key]
    if op=='req_comment':
        t=get_request(p,target)
        comment=Comment.objects.get(id=s.identifier(result['id']))
        if comment.visibility=='INTERNAL' and not request_staff(p,t):
            s.fail('FORBIDDEN','내부 댓글 접근 권한이 없습니다.',403)
    return result

def mutate(p,op,data,request_id,target):
    if op=='catalog_publish':
        from .catalog_rules import propose
        return propose(p,data,request_id) or publish(p,data,request_id)
    if op=='catalog_decide':
        from .catalog_rules import decide as decide_proposal
        return decide_proposal(p,data,request_id,target)
    if op=='req_create':
        return submit(p,data,request_id)
    t=get_request(p,target,True)
    if op=='req_comment':
        s.check_fields(data,['body','visibility','expected_version'],['body','visibility','expected_version'])
        from .record_comments import check_open
        check_open('SERVICE_REQUEST',t)
        s.version(t,data)
        visibility=data['visibility']
        if visibility not in ('PUBLIC','INTERNAL'):
            s.fail('INVALID_VISIBILITY','공개 범위를 확인하십시오.')
        if visibility=='INTERNAL' and not request_staff(p,t):
            s.fail('FORBIDDEN','내부 댓글 작성 권한이 없습니다.',403)
        c=Comment.objects.create(organization=p.organization,ticket=t,author=p,body=s.text(data,'body'),visibility=visibility)
        s.bump(t)
        s.record(p,t,'REQUEST_COMMENT_ADDED',request_id,after={'comment_id':str(c.id),'visibility':visibility})
        from .process_marks import answered
        answered(p,t,visibility)
        from .record_notices import commented
        commented(p,t,visibility)
        return {**s.comment_data(c),'ticket_version':t.row_version},201
    if op=='req_assign':
        s.check_fields(data,['assignee_id','expected_version'],['assignee_id','expected_version'])
        s.version(t,data)
        if t.status not in ('APPROVED','IN_PROGRESS','PENDING'):
            s.fail('INVALID_STATE','승인된 처리 단계에서만 배정할 수 있습니다.',409)
        person=Person.objects.filter(id=s.identifier(data['assignee_id']),organization=p.organization,active=True,user__is_active=True).first()
        if not person or 'AGENT' not in s.roles(person) or not Membership.objects.filter(group=t.group,person=person).exists():
            s.fail('INVALID_ASSIGNEE','처리 그룹의 활성 담당자를 선택하십시오.')
        from .catalog_rules import check_handler
        check_handler(t,person)
        from .itsm_flow import check_reassign,notify_reassigned
        check_reassign(p,'SERVICE_REQUEST',t,t.group,person)
        owner=(t.group_id,t.assignee_id)
        old=str(t.assignee_id) if t.assignee_id else None
        t.assignee=person
        s.bump(t)
        s.record(p,t,'REQUEST_ASSIGNED',request_id,{'assignee_id':old},{'assignee_id':str(person.id)})
        notify_reassigned(p,t,owner)
        return request_data(p,t),200
    s.check_fields(data,['decision','reason','expected_version'] if op=='req_decision' else ['action','reason','group_id','assignee_id','satisfaction','comment','hold_reason','resume_on','values','expected_version'],
                   ['decision','expected_version'] if op=='req_decision' else ['action','expected_version'])
    s.version(t,data)
    if op=='req_decision' and own_flow(t.service_request.catalog_version):
        decide_in_flow(p,t,data,request_id)
        return request_data(p,t),200
    if op=='req_action' and data['action']=='RATE':
        if not can_rate(p,t):s.fail('ACTION_NOT_ALLOWED','현재 상태 또는 권한으로 처리할 수 없습니다.',409)
        score=score_of(t,data.get('satisfaction'))
        survey(t,score,s.text(data,'comment',2000,False))
        s.bump(t)
        s.record(p,t,'REQUEST_RATED',request_id,after={'rating':score})
        return request_data(p,t),200
    old=t.status
    from . import process_marks as marks
    if op=='req_decision':
        approval=approval_for(t)
        if t.status!='PENDING_APPROVAL' or approval.status!='PENDING':
            s.fail('INVALID_STATE','이미 결정되었거나 취소된 승인입니다.',409)
        decision=data['decision']
        if decision not in ('APPROVE','REJECT'):
            s.fail('INVALID_DECISION','승인 또는 반려를 선택하십시오.')
        reason=s.text(data,'reason',required=decision=='REJECT')
        from .stages import decide
        if decide(p,'SERVICE_REQUEST',t,decision,reason,request_id):
            t.refresh_from_db();return request_data(p,t),200
        from .approval_lines import decide as vote,open_round
        lined=open_round('SERVICE_REQUEST',t)
        decision=vote(p,'SERVICE_REQUEST',t,decision,reason,request_id)
        if not decision:
            s.bump(t);return request_data(p,t),200
        from .itsm_flow import mark
        if not lined and approval.approver_id!=p.id:reason=mark(approval.approver_id,reason,'승인자')
        approval.status='APPROVED' if decision=='APPROVE' else 'REJECTED'
        t.status='APPROVED' if decision=='APPROVE' else marks.RETURNED  # 승인 반려: back to the requester, the record stays open
        approval.closed_at=timezone.now()
        approval.save()
        ApprovalDecision.objects.create(organization=p.organization,approval=approval,actor=p,decision=decision,reason=reason)
        action='APPROVAL_DECIDED'
    else:
        action=data['action']
        if not isinstance(action,str) or action not in REQUEST_ACTIONS:
            s.fail('INVALID_ACTION','지원하지 않는 요청 동작입니다.')
        if action=='RETURN':marks.check_return('SERVICE_REQUEST',t)
        if action not in allowed_actions(p,t):
            s.fail('ACTION_NOT_ALLOWED','현재 상태 또는 권한으로 처리할 수 없습니다.',409)
        reason=s.text(data,'reason',required=action in ('FULFILL','EXPIRE','REOPEN','CANCEL','RETURN'))
        from .itsm_flow import no_open_transfers, note, receive
        from . import catalog_rules
        if action in ('START','FULFILL'):catalog_rules.check_handler(t,p)
        if action=='FULFILL':
            no_open_transfers(t)
            from .change_work import no_open_work
            no_open_work(t)
            from .resource_rules import need_asset
            need_asset(t)
            from .record_rules import check_cause
            check_cause(t)
        if action=='START':receive(p,'SERVICE_REQUEST',t,data,request_id)
        if action=='CLOSE':
            score=score_of(t,data.get('satisfaction'))
            comment=s.text(data,'comment',2000,False)
            survey(t,score,comment)
            reason=(f'만족도 {score}점' if score else '요청자 확인')+(f': {comment}' if comment else '')
        if action=='EXPIRE':
            from .stages import automatic
            if t.requested_by_id==p.id and not automatic():s.fail('REQUIRED_FIELD','만족도를 선택하십시오.')
            survey(t,comment=reason,automatic=automatic())
        if action=='REOPEN':
            from .work_groups import restore_owner
            restore_owner(p,'SERVICE_REQUEST',t,request_id)
        if action=='WAIT':reason=marks.hold_text(marks.hold(p,'SERVICE_REQUEST',t,data))
        if action=='RESUBMIT' and 'values' in data:
            marks.keep_corrected('SERVICE_REQUEST',t,values=t.service_request.values)
            t.service_request.values=validate_values(t.service_request.catalog_version.fields,{k:v for k,v in data['values'].items() if v is not None} if isinstance(data['values'],dict) else data['values']);t.service_request.save(update_fields=['values'])
        reason=catalog_rules.mark(p,t,action,note(p,t,reason))
        t.status=ask_again(t) if action=='RESUBMIT' else {'START':'IN_PROGRESS','FULFILL':'FULFILLED','CLOSE':'CLOSED','EXPIRE':'CLOSED','REOPEN':'IN_PROGRESS','CANCEL':'CANCELLED',
                                                         'WAIT':'PENDING','RESUME':'IN_PROGRESS','RETURN':marks.RETURNED}[action]
        if action=='CANCEL':
            from .approval_lines import withdraw
            withdraw('SERVICE_REQUEST',t)
            approval=approval_for(t)
            if approval and approval.status=='PENDING':
                approval.status='CANCELLED';approval.closed_at=timezone.now();approval.save()
        action='REQUEST_'+action
    s.bump(t)
    s.history(p,t,old,reason)
    event=s.record(p,t,action,request_id,{'status':old},{'status':t.status,'version':t.row_version})
    if op=='req_action':
        marks.after(p,'SERVICE_REQUEST',t,data['action'],old,reason)
        from .change_work import cancel_open_work
        from .work_bundles import on_receipt
        if data['action']=='START':
            on_receipt(p,t,request_id)
            from .resource_rules import asset_requested
            asset_requested(p,t)
        if data['action']=='CANCEL':cancel_open_work(p,t,request_id,'요청 취소')
    if action=='APPROVAL_DECIDED':
        if t.status==marks.RETURNED:marks.record_return(p,'SERVICE_REQUEST',t,'APPROVAL',old,reason)
        notify(p,t,event,'APPROVAL_DECIDED',[t.requested_by_id])
        if t.status=='APPROVED':
            notify(p,t,event,'REQUEST_READY',ready_recipients(t))
    elif action=='REQUEST_FULFILL':
        notify(p,t,event,'REQUEST_FULFILLED',[t.requested_by_id])
    elif action=='REQUEST_REOPEN':
        notify(p,t,event,'REQUEST_READY',[t.assignee_id] if t.assignee_id else ready_recipients(t))
    elif action=='REQUEST_CANCEL':
        approval=approval_for(t)
        notify(p,t,event,'REQUEST_CANCELLED',[approval.approver_id] if approval else ready_recipients(t))
    elif action=='REQUEST_RESUBMIT':
        run=marks.restart_flow(p,'SERVICE_REQUEST',t);t.refresh_from_db()
        if not run and t.status=='PENDING_APPROVAL' and not start_line(p,t):notify(p,t,event,'APPROVAL_REQUESTED',[approval_for(t).approver_id])
    return request_data(p,t),200

def start_line(p,t):
    """The approval line of this request, when one is published for it (ADR-084). The request keeps its first approver."""
    from .approval_lines import entered,waiting_seats
    line=entered(p,'SERVICE_REQUEST',t)
    if not line:return None
    first=waiting_seats(line)[0].person
    RequestApproval.objects.update_or_create(ticket=t,defaults=dict(organization=t.organization,approver=first,status='PENDING',closed_at=None))
    return line

def decide_in_flow(p,t,data,request_id):
    """[승인]·[반려] on the request decides the approval step of the workflow that runs it."""
    from .models import ProcessRun
    from .process_engine import mutate as act
    from .stages import ballot
    if data['decision'] not in ('APPROVE','REJECT'):s.fail('INVALID_DECISION','승인 또는 반려를 선택하십시오.')
    run=ProcessRun.objects.get(ticket=t)
    act(p,'flow_act',dict(expected_version=run.row_version,task_id=str(ballot(p,run).id),decision=data['decision'],reason=s.text(data,'reason',required=data['decision']=='REJECT')),request_id,str(run.id))
    t.refresh_from_db()

def can_rate(p,t):
    """The requester rates a request that its own workflow closed without asking for the satisfaction."""
    from .models import RequestSurvey
    from .policies import on
    return t.status=='CLOSED' and t.requested_by_id==p.id and own_flow(t.service_request.catalog_version) and on(t,'request.survey') and not RequestSurvey.objects.filter(ticket=t).exists()

def survey_from(t,values):
    """A workflow that asked for `satisfaction` itself: its answer is the survey of the request."""
    from .models import RequestSurvey
    score=values.get('satisfaction')
    if type(score) is int and 1<=score<=5 and not RequestSurvey.objects.filter(ticket=t).exists():survey(t,score,str(values.get('survey_comment') or '')[:2000])

def ask_again(t):
    """[다시 등록]: the approval starts over under the same number; without one the request goes to the group again."""
    approval=approval_for(t)
    if not approval:return 'APPROVED'
    from .approval_lines import find
    if not find('SERVICE_REQUEST','PENDING_APPROVAL',t):approval.approver=approver_of(t.service_request.catalog_version,t.requested_by)
    approval.status='PENDING';approval.closed_at=None;approval.save()
    return 'PENDING_APPROVAL'

def rating(value):
    if isinstance(value,str) and value in ('1','2','3','4','5'):value=int(value)
    if type(value) is not int or not 1<=value<=5:s.fail('INVALID_SATISFACTION','만족도를 1~5점으로 선택하십시오.')
    return value

def score_of(t,value):
    """The rating of a confirmation: required on the scale of the operating policy, or not asked at all."""
    from .policies import values
    asked=values(t,'request.survey')
    if asked['use']!='ON':
        if value not in (None,''):s.fail('INVALID_FIELD','만족도 점수를 받지 않는 설정입니다.')
        return None
    score,top=rating(value),int(asked['scale'])
    if score>top:s.fail('INVALID_SATISFACTION',f'만족도를 1~{top}점으로 선택하십시오.')
    return score

def survey(t,score=None,comment='',automatic=False):
    from .models import RequestSurvey
    RequestSurvey.objects.create(organization_id=t.organization_id,ticket=t,rating=score,comment=comment,automatic=automatic)

def survey_data(t):
    from .models import RequestSurvey
    row=RequestSurvey.objects.filter(ticket=t).first()
    return dict(rating=row.rating,comment=row.comment,automatic=row.automatic,at=row.created_at.isoformat()) if row else None

def close_unanswered(now=None,limit=100):
    """Scheduled job: closes requests whose requester did not answer within the period the workflow sets (ADR-064).
    The person who completed the work is recorded as the actor; the reason says that it was automatic."""
    from datetime import timedelta
    from django.db import transaction
    from .models import Organization,StatusHistory
    from .stage_actions import profile
    now=now or timezone.now();closed=0
    waiting=Ticket.objects.filter(type='SERVICE_REQUEST',status='FULFILLED').filter(without_own_flow('service_request__catalog_version__'))
    entered=StatusHistory.objects.filter(ticket=OuterRef('pk'),to_status='FULFILLED').order_by('-created_at')
    for org in Organization.objects.filter(id__in=waiting.values('organization_id')):
        mine=waiting.filter(organization=org).annotate(since=Subquery(entered.values('created_at')[:1])).select_related('organization','requested_by').order_by('since')
        periods={t.id:profile(t,'SERVICE_REQUEST') for t in mine}  # a request may follow the version it started with
        remind_unanswered([t for t in mine if periods[t.id]['survey_days']],periods,now)
        due=[t.id for t in mine if periods[t.id]['survey_days'] and t.since<=now-timedelta(days=periods[t.id]['survey_days'])]
        for ident in due[:limit-closed]:
            days=periods[ident]['survey_days']
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=org.pk)
                t=Ticket.objects.select_for_update().get(id=ident)
                last=StatusHistory.objects.filter(ticket=t,to_status='FULFILLED').select_related('actor').order_by('-created_at').first()
                if t.status!='FULFILLED' or last.created_at>now-timedelta(days=days):continue
                survey(t,automatic=True)
                t.status='CLOSED';s.bump(t)
                reason=f'요청자 미응답 {days}일 경과로 자동 종료'
                s.history(last.actor,t,'FULFILLED',reason)
                s.record(last.actor,t,'REQUEST_AUTO_CLOSED',uuid.uuid4(),{'status':'FULFILLED'},{'status':'CLOSED','version':t.row_version,'reason':reason,'automatic':True})
                from .stages import follow
                follow(last.actor,'SERVICE_REQUEST',t.id)
                closed+=1
        if closed>=limit:break
    return closed

def remind_unanswered(rows,periods,now,limit=100):
    """Tells the requester once, some days ahead (workflow setting), that the request will close by itself."""
    from datetime import timedelta
    from .process_marks import tell
    told=0
    for t in rows:
        days,before=periods[t.id]['survey_days'],periods[t.id]['survey_notice_days']
        if told>=limit:return
        if not 0<before<days or not now-timedelta(days=days)<t.since<=now-timedelta(days=days-before):continue
        key=uuid.uuid5(t.id,f'survey:{t.since.isoformat()}').hex
        if Notification.objects.filter(ticket=t,dispatch_key=key).exists():continue
        closes=timezone.localtime(t.since+timedelta(days=days))
        tell('SERVICE_REQUEST',t,[t.requested_by],'확인 요청',f'처리 결과를 확인해 주십시오. {closes:%Y-%m-%d}까지 답이 없으면 자동으로 종료됩니다.',dispatch=key)
        told+=1

def proxy(p):
    """Agents and service managers register for somebody who asked by phone, mail or in person (operating policy)."""
    from .policies import on
    return on(p.organization,'request.proxy') and (s.manager(p) or 'AGENT' in s.roles(p))

def requester_of(p,data):
    raw=data.get('requested_for_id')
    if raw in (None,'',str(p.id)):return p
    if not proxy(p):s.fail('FORBIDDEN','대리 등록은 처리 담당자와 서비스 관리자만 할 수 있으며, 정책 설정에서 끌 수 있습니다.',403)
    person=Person.objects.filter(organization=p.organization,id=s.identifier(raw),active=True,user__is_active=True).first()
    if not person:s.fail('INVALID_REQUESTER','요청자를 찾을 수 없습니다.')
    return person

def approver_of(v,requester):
    """The approver by the policies SR-05 and C-33; without one the request is not submitted."""
    from .handover import request_approver
    from .policies import value
    if value(requester,'request.approver','who')=='PERSON' and not v.approver_id:
        s.fail('APPROVER_REQUIRED','승인이 필수인데 승인자가 지정되지 않은 서비스입니다. 서비스 관리자에게 문의하십시오.',409)
    person=request_approver(v,requester)
    if not person and value(requester,'request.approver','who')=='HEAD':
        s.fail('INVALID_APPROVER','요청자의 부서장을 찾을 수 없어 요청할 수 없습니다. 부서장은 요청자의 부서에 연결된 그룹의 그룹 매니저입니다. 서비스 관리자에게 [그룹 관리]에서 부서 연결과 그룹 매니저를 확인하도록 요청하십시오.')
    if not person:s.fail('INVALID_APPROVER','승인할 수 있는 사람이 없습니다. 활성 승인자가 필요하며 자기 승인은 허용되지 않습니다. 서비스 관리자에게 문의하십시오.')
    return person

def submit(p,data,request_id,requester=None):
    """`requester`: the person an incident that becomes a request came from."""
    actor,p=p,requester or requester_of(p,data)  # from here on `p` is the person the request is for; `actor` typed it
    s.check_fields(data,['catalog_version_id','values','resubmission_of','requested_for_id'],['catalog_version_id','values'])
    v=CatalogVersion.objects.filter(id=s.identifier(data['catalog_version_id']),organization=p.organization).select_related('item','approver','fulfillment_group').first()
    if not v:
        s.fail('NOT_FOUND','서비스를 찾을 수 없습니다.',404)
    current=offering(p,v.item_id)
    if current.id!=v.id:
        s.fail('VERSION_CONFLICT','신청 양식이 변경되었습니다. 최신 양식을 확인하십시오.',409)
    if not v.fulfillment_group.active:
        s.fail('INVALID_GROUP','처리 그룹이 비활성 상태입니다.')
    from .stage_actions import approval_needed
    own=own_flow(v)
    needs_approval=not own and approval_needed(p.organization,'SERVICE_REQUEST',v.approval_required)
    previous=None
    if data.get('resubmission_of') is not None:
        previous=Ticket.objects.filter(id=s.identifier(data['resubmission_of']),organization=p.organization,
                    type='SERVICE_REQUEST',requested_by=p,status__in=['REJECTED','CANCELLED'],
                    service_request__catalog_version__item_id=v.item_id).first()
        if not previous:
            s.fail('INVALID_RESUBMISSION','본인의 반려·취소 요청에서 같은 서비스를 재신청하십시오.')
    values=validate_values(v.fields,data['values'])
    from .numbers import new as new_number
    t=Ticket.objects.create(organization=p.organization,type='SERVICE_REQUEST',number=new_number(p.organization,'SR',32),
            title=(values.get('title','').strip()[:300] if isinstance(values.get('title'),str) and values['title'].strip() else v.name),description=v.description,requested_by=p,group=v.fulfillment_group,
            status='PENDING_APPROVAL' if needs_approval else 'APPROVED')
    snapshot=catalog_data(v,True)
    ServiceRequest.objects.create(organization=p.organization,ticket=t,catalog_version=v,values=values,snapshot=snapshot,resubmission_of=previous)
    if own:
        from .process_engine import version as process_version,start_run
        workflow=process_version(p,str(v.workflow_version_id),'WORKFLOW',True)
        keys={field['key'] for field in workflow.graph.get('fields',[])}
        start_run(p,workflow,t.title,{key:val for key,val in values.items() if key in keys},ticket=t);t.refresh_from_db()
    from .catalog_rules import follow as follow_catalog
    follow_catalog(t,v,actor)
    from .approval_lines import find
    connected=needs_approval and find('SERVICE_REQUEST','PENDING_APPROVAL',t)
    approver=approver_of(v,p) if needs_approval and not connected else None
    if approver:
        RequestApproval.objects.create(organization=p.organization,ticket=t,approver=approver)
    if actor.id!=p.id and not requester:
        from .models import ProxyRegistration
        ProxyRegistration.objects.create(organization=p.organization,ticket=t,registered_by=actor)
    s.history(actor,t,'','' if actor.id==p.id or requester else f'{actor.display_name}님이 대리 등록')
    if not own:  # workflow-bound requests are routed by their workflow
        from .service_desk import auto_assign
        auto_assign(actor,'SERVICE_REQUEST',t,request_id)
    event=s.record(actor,t,'SERVICE_REQUEST_CREATED',request_id,after={'status':t.status,'catalog_version_id':str(v.id),
            'resubmission_of':str(previous.id) if previous else None,**({'requested_for':str(p.id)} if actor.id!=p.id else {})})
    if actor.id!=p.id and not requester:
        from .process_marks import tell
        tell('SERVICE_REQUEST',t,[p],'대리 등록',f'{actor.display_name}님이 요청을 대신 등록했습니다.')
    run=None
    if not own:
        from .objects import created
        run=created(p,'SERVICE_REQUEST',t,values);t.refresh_from_db()
    if own or run:
        pass  # the steps of the workflow notify their people
    elif connected:
        start_line(actor,t);t.refresh_from_db()
    elif needs_approval:
        notify(actor,t,event,'APPROVAL_REQUESTED',[approver.id])
    else:
        notify(actor,t,event,'REQUEST_READY',ready_recipients(t))
    return request_data(actor,t),201


def to_decide(actor):
    """The requests whose approval waits for this person: as the approver of the request, or by the turn of its approval line."""
    from .approval_lines import asked,running
    from .delegations import own_allowed,standing_for
    own=Q() if own_allowed(actor) else ~Q(requested_by=actor)
    stood=Q(request_approval__approver_id__in=standing_for(actor,'SERVICE_REQUEST'))&own
    return Q(status='PENDING_APPROVAL')&((Q(request_approval__approver=actor)&~Q(requested_by=actor)|stood)&Q(request_approval__status='PENDING')&~Q(id__in=running('SERVICE_REQUEST'))|Q(id__in=asked(actor,'SERVICE_REQUEST'))&own)


def pending_approval_requests(actor):
    from django.db.models import Q
    return request_query(actor).filter(to_decide(actor)|Q(process_run__tasks__kind='APPROVAL',process_run__tasks__status='OPEN',process_run__tasks__assignments__person=actor,process_run__status__in=['ACTIVE','BLOCKED'])|Q(id__in=flow_requests(actor,task__kind='APPROVAL',task__status='OPEN'))).distinct()
