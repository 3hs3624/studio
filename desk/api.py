import json
from functools import wraps
from django.http import JsonResponse, HttpResponse
from django.db import IntegrityError, OperationalError
from django.db.models import Q
from django.core.exceptions import RequestDataTooBig
from . import contacts, services as s
from .models import Person, Group, Membership, Ticket, Asset, ConfigurationItem, Comment, StatusHistory
from .business_time import CalendarError

def error(request, code, message, status, details=None):
    return JsonResponse({'error':{'code':code,'message':message,'fields':{},**({'details':details} if details else {}),
                                 'request_id':getattr(request,'request_id','')}},status=status)

def csrf_failure(request, reason=''):
    if request.path.startswith('/api/'):
        return error(request,'CSRF_FAILED','보안 토큰을 새로 받아 다시 시도하십시오.',403)
    return HttpResponse('보안 검증에 실패했습니다. 페이지를 새로고침하십시오.',status=403)

def not_found(request, exception=None):
    if request.path.startswith('/api/'):
        return error(request,'NOT_FOUND','대상을 찾을 수 없습니다.',404)
    return HttpResponse('찾을 수 없는 화면입니다. 주소를 확인하거나 목록에서 다시 여십시오.',status=404)

def server_error(request):
    if request.path.startswith('/api/'):
        return error(request,'INTERNAL_ERROR','처리 중 오류가 발생했습니다.',500)
    return HttpResponse('화면을 불러오지 못했습니다. 잠시 뒤 다시 시도하고, 계속되면 아래 문의 번호를 관리자에게 알려 주십시오.',status=500)

def endpoint(methods):
    def decorate(fn):
        @wraps(fn)
        def wrapped(request, *args, **kwargs):
            if request.method not in methods:
                response=error(request,'METHOD_NOT_ALLOWED','허용되지 않은 메서드입니다.',405)
                response['Allow']=', '.join(methods)
                return response
            try:
                request.actor=s.actor_for(request.user)
                from .security import SESSION_KEY
                request.actor._session_binding=request.session.get(SESSION_KEY,'')
                request.actor._request_context=request
                from django.conf import settings
                request.actor._proxy_unverified=bool(request.META.get('HTTP_X_FORWARDED_FOR') and not settings.SECURITY_TRUSTED_PROXY_CIDRS)
                from .permissions import require
                for prefix,read,write in [('/api/v1/admin/entities','entity.read','entity.write'),('/api/v1/admin/code-groups','code.read','code.write')]:
                    if request.path.startswith(prefix):require(request.actor,read if request.method=='GET' else write)
                if request.path.startswith('/api/v1/admin/plugins') or request.path.startswith('/api/v1/admin/plugin-runs'):
                    require(request.actor,'plugin.read' if request.method=='GET' else 'plugin.configure' if request.path.endswith('/configuration') else 'plugin.execute')
                from .hidden_buttons import check
                check(request)
                result=fn(request,*args,**kwargs)
                return result if isinstance(result,HttpResponse) else JsonResponse(result)
            except s.BusinessError as exc:
                return error(request,exc.code,exc.message,exc.status,exc.details)
            except CalendarError as exc:
                return error(request,'INVALID_CALENDAR',str(exc),422)
            except (json.JSONDecodeError,UnicodeDecodeError):
                return error(request,'INVALID_JSON','올바른 JSON이 필요합니다.',400)
            except RequestDataTooBig:
                return error(request,'PAYLOAD_TOO_LARGE','요청 크기를 줄이십시오.',413)
            except (IntegrityError,OperationalError):
                return error(request,'WRITE_CONFLICT','다른 저장과 겹쳐 처리하지 못했습니다. 잠시 뒤 다시 저장하십시오.',409)
        return wrapped
    return decorate

def body(request):
    if request.content_type!='application/json':
        s.fail('INVALID_CONTENT_TYPE','application/json 형식이 필요합니다.',400)
    value=json.loads(request.body)
    if not isinstance(value,dict):
        s.fail('INVALID_SCHEMA','JSON 객체가 필요합니다.',400)
    return value

def query(request,allowed):
    if set(request.GET)-set(allowed) or any(len(request.GET.getlist(k))!=1 for k in request.GET):
        s.fail('INVALID_QUERY','조회 조건을 확인하십시오.',400)
    return request.GET.dict()

def command(request,operation,target=None,subtarget=None):
    data=body(request) if request.method!='DELETE' else {'expected_version':parse_version(request.GET.get('expected_version'))}
    if request.method=='DELETE':
        query(request,['expected_version'])
    result,status=s.execute(request.actor,operation,data,request.headers.get('Idempotency-Key'),
                            request.request_id,target,subtarget)
    response=HttpResponse(status=204) if status==204 else JsonResponse(result,status=status)
    if operation=='create':
        response['Location']='/api/v1/incidents/'+result['id']
    if operation=='req_create':
        response['Location']='/api/v1/requests/'+result['id']
    if operation=='asset_create':
        response['Location']='/api/v1/assets/'+result['id']
    return response

def parse_version(raw):
    try:
        return int(raw)
    except (ValueError,TypeError):
        s.fail('INVALID_VERSION','expected_version이 필요합니다.')

@endpoint(['GET'])
def me(request):
    p=request.actor
    return {**s.person_data(p),'organization':{'id':str(p.organization_id),'name':p.organization.name},
            'roles':sorted(s.roles(p))}

@endpoint(['GET','POST'])
def incidents(request):
    if request.method=='POST':
        return command(request,'create')
    params=query(request,['scope','status','priority','group_id','assignee','limit','cursor'])
    scope=params.get('scope','mine')
    if scope not in ('mine','queue'):
        s.fail('INVALID_SCOPE','scope는 mine 또는 queue입니다.',400)
    qs=s.ticket_query(request.actor,scope=='queue')
    if 'status' in params:
        from .models import STATUSES
        if params['status'] not in STATUSES:
            s.fail('INVALID_STATUS','상태를 확인하십시오.',400)
        qs=qs.filter(status=params['status'])
    if 'priority' in params:
        if params['priority'] not in ['P1','P2','P3','P4','P5']:
            s.fail('INVALID_PRIORITY','우선순위를 확인하십시오.',400)
        qs=qs.filter(incident__priority=int(params['priority'][1]))
    if 'group_id' in params:
        qs=qs.filter(group_id=s.identifier(params['group_id']))
    if 'assignee' in params:
        if params['assignee']!='me':
            s.fail('INVALID_ASSIGNEE','assignee는 me만 지원합니다.',400)
        qs=qs.filter(assignee=request.actor)
    return s.page(request.actor,qs,params,lambda t:s.ticket_data(request.actor,t,False),'incidents')

@endpoint(['GET'])
def incident(request,id):
    return s.ticket_data(request.actor,s.get_ticket(request.actor,id))

@endpoint(['POST'])
def assign(request,id):
    return command(request,'assign',id)

@endpoint(['POST'])
def transitions(request,id):
    return command(request,'transition',id)

@endpoint(['GET','POST'])
def comments(request,id):
    if request.method=='POST':
        return command(request,'comment',id)
    t=s.get_ticket(request.actor,id)
    params=query(request,['limit','cursor'])
    qs=Comment.objects.filter(ticket=t).select_related('author')
    if not s.staff(request.actor,t):
        qs=qs.filter(visibility='PUBLIC')
    return s.page(request.actor,qs,params,lambda c:contacts.shown(request.actor,t,s.comment_data(c)),'comments:'+str(id))

@endpoint(['GET','POST'])
def record_comments(request,key,id):
    from . import record_comments as rc
    if key not in rc.KEYS: s.fail('NOT_FOUND','댓글을 쓸 수 있는 기록이 아닙니다.',404)
    if request.method=='POST': return command(request,'cmt_'+key,id)
    return rc.listed(request.actor,key,id,query(request,['limit','cursor']))

@endpoint(['GET'])
def activity(request,id):
    t=s.get_ticket(request.actor,id)
    params=query(request,['limit','cursor'])
    def serialize(h):
        d={'id':str(h.id),'from_status':h.from_status,'to_status':h.to_status,
           'actor':s.person_data(h.actor),'created_at':h.created_at.isoformat()}
        if s.staff(request.actor,t):
            d['reason']=contacts.shown(request.actor,t,h.reason)
        return d
    return s.page(request.actor,StatusHistory.objects.filter(ticket=t).select_related('actor'),params,serialize,'activity:'+str(id))

@endpoint(['POST'])
def resources(request,id):
    return command(request,'attach',id)

@endpoint(['DELETE'])
def resource_delete(request,id,link_id):
    return command(request,'detach',id,link_id)

def resource_read(request,model,id=None):
    qs=s.resources_query(request.actor,model)
    if id:
        obj=qs.filter(id=id).first()
        if not obj:
            s.fail('NOT_FOUND','대상을 찾을 수 없습니다.',404)
        return s.resource_data(obj,request.actor)
    params=query(request,['q','limit','cursor'])
    if params.get('q'):
        if len(params['q'])>200:
            s.fail('INVALID_QUERY','검색어는 최대 200자입니다.',400)
        qs=qs.filter(name__icontains=params['q'])
    return s.page(request.actor,qs,params,lambda obj:s.resource_data(obj,request.actor),model.__name__)

@endpoint(['GET','POST','PUT'])
def assets(request,id=None):
    if request.method=='POST' and id is None:
        return command(request,'asset_create')
    if request.method=='PUT' and id:
        return command(request,'asset_update',id)
    if request.method!='GET':
        response=error(request,'METHOD_NOT_ALLOWED','허용되지 않은 메서드입니다.',405)
        response['Allow']='GET, PUT' if id else 'GET, POST'
        return response
    if id is None:
        from .models import ASSET_STATUSES
        params=query(request,['q','status','limit','cursor'])
        if params.get('status') and params['status'] not in ASSET_STATUSES:
            s.fail('INVALID_STATUS','자산 상태를 확인하십시오.',400)
        qs=s.resources_query(request.actor,Asset)
        if params.get('status'):
            qs=qs.filter(status=params['status'])
        if params.get('q'):
            if len(params['q'])>200:
                s.fail('INVALID_QUERY','검색어는 최대 200자입니다.',400)
            qs=qs.filter(Q(name__icontains=params['q'])|Q(asset_no__icontains=params['q']))
        return s.page(request.actor,qs,params,lambda a:s.resource_data(a,request.actor),'Asset')
    return resource_read(request,Asset,id)

@endpoint(['POST'])
def asset_actions(request,id):
    return command(request,'asset_action',id)

@endpoint(['GET'])
def asset_history(request,id):
    from . import assets as service
    params=query(request,['limit','cursor'])
    qs=service.history_query(request.actor,id)
    if not service.full_reader(request.actor) and not qs.exists():
        s.fail('NOT_FOUND','자산 이력을 찾을 수 없습니다.',404)
    if service.full_reader(request.actor):
        service.get_asset(request.actor,id)
    return s.page(request.actor,qs,params,lambda h:service.history_data(h,request.actor),'asset_history:'+str(id))

@endpoint(['GET'])
def my_assets(request):
    params=query(request,['limit','cursor'])
    qs=Asset.objects.filter(organization=request.actor.organization,custodian=request.actor).select_related('custodian')
    return s.page(request.actor,qs,params,lambda a:s.resource_data(a,request.actor),'my_assets')

@endpoint(['GET'])
def my_asset_history(request):
    from . import assets as service
    params=query(request,['limit','cursor'])
    qs=service.history_query(request.actor,personal=True)
    return s.page(request.actor,qs,params,lambda h:service.history_data(h,request.actor,True),'my_asset_history')

@endpoint(['GET'])
def cis(request,id=None):
    return resource_read(request,ConfigurationItem,id)

@endpoint(['GET'])
def access(request):
    p=request.actor
    s.require_admin(p)
    params=query(request,['limit','cursor'])
    def serialize(member):
        return {**s.person_data(member),'active':member.active,'version':member.row_version,'roles':sorted(s.roles(member))}
    return s.page(p,Person.objects.filter(organization=p.organization),params,serialize,'access')

@endpoint(['GET'])
def groups(request):
    p=request.actor
    s.require_admin(p)
    params=query(request,['limit','cursor'])
    def serialize(group):
        return {'id':str(group.id),'name':group.name,'active':group.active,'version':group.row_version,
                'members':[str(x) for x in Membership.objects.filter(group=group).values_list('person_id',flat=True)]}
    return s.page(p,Group.objects.filter(organization=p.organization,deleted_at__isnull=True),params,serialize,'groups')

@endpoint(['PUT'])
def members(request,id,person_id):
    return command(request,'admin_members',id,person_id)

@endpoint(['PUT'])
def grants(request,id):
    return command(request,'admin_roles',id)

@endpoint(['GET','POST'])
def sla_calendars(request):
    from .sla import require_manager,calendar_data
    from .models import BusinessCalendar
    require_manager(request.actor)
    if request.method=='POST':
        return command(request,'sla_calendar')
    params=query(request,['limit','cursor'])
    return s.page(request.actor,BusinessCalendar.objects.filter(organization=request.actor.organization),params,calendar_data,'sla_calendars')

@endpoint(['GET','POST'])
def sla_policies(request):
    from .sla import require_manager,policy_data
    from .models import SLAPolicy
    require_manager(request.actor)
    if request.method=='POST':
        return command(request,'sla_policy')
    params=query(request,['limit','cursor'])
    return s.page(request.actor,SLAPolicy.objects.filter(organization=request.actor.organization),params,policy_data,'sla_policies')

@endpoint(['GET'])
def notifications(request):
    from .sla import visible_notifications,notification_data
    params=query(request,['limit','cursor'])
    qs=visible_notifications(request.actor).select_related('ticket','alert')
    return s.page(request.actor,qs,params,notification_data,'notifications')

@endpoint(['POST'])
def notification_read(request,id):
    return command(request,'notification_read',id)

@endpoint(['POST'])
def notification_read_all(request):
    return command(request,'notification_read_all')

@endpoint(['GET'])
def catalog_items(request,id=None):
    from . import catalog
    if id:
        return catalog.catalog_data(catalog.offering(request.actor,id))
    params=query(request,['limit','cursor','q'])
    qs=catalog.latest_versions(request.actor)
    if params.get('q'):
        if len(params['q'])>200:
            s.fail('INVALID_QUERY','검색어는 최대 200자입니다.',400)
        qs=qs.filter(name__icontains=params['q'])
    return s.page(request.actor,qs,params,catalog.catalog_data,'catalog_items')

@endpoint(['POST'])
def catalog_proposal(request,id):
    return command(request,'catalog_decide',id)

@endpoint(['GET','POST'])
def catalog_versions(request):
    from . import catalog
    from .models import CatalogVersion
    catalog.require_manager(request.actor)
    if request.method=='POST':
        return command(request,'catalog_publish')
    params=query(request,['limit','cursor'])
    qs=CatalogVersion.objects.filter(organization=request.actor.organization).select_related('item')
    return s.page(request.actor,qs,params,lambda v:catalog.catalog_data(v,True),'catalog_versions')

@endpoint(['GET','POST'])
def service_requests(request):
    from . import catalog
    from .models import REQUEST_STATUSES
    if request.method=='POST':
        return command(request,'req_create')
    params=query(request,['scope','status','limit','cursor'])
    scope=params.get('scope','mine')
    if scope not in ('mine','queue'):
        s.fail('INVALID_SCOPE','scope는 mine 또는 queue입니다.',400)
    qs=catalog.request_query(request.actor,scope)
    if params.get('status'):
        if params['status'] not in REQUEST_STATUSES:
            s.fail('INVALID_STATUS','요청 상태를 확인하십시오.',400)
        qs=qs.filter(status=params['status'])
    return s.page(request.actor,qs,params,lambda t:catalog.request_data(request.actor,t,False),'service_requests')

@endpoint(['GET'])
def service_request(request,id):
    from . import catalog
    return catalog.request_data(request.actor,catalog.get_request(request.actor,id))

@endpoint(['POST'])
def request_assignment(request,id):
    return command(request,'req_assign',id)

@endpoint(['POST'])
def request_action(request,id):
    return command(request,'req_action',id)

@endpoint(['POST'])
def request_decision(request,id):
    return command(request,'req_decision',id)

@endpoint(['GET','POST'])
def request_comments(request,id):
    from . import catalog
    if request.method=='POST':
        return command(request,'req_comment',id)
    t=catalog.get_request(request.actor,id)
    params=query(request,['limit','cursor'])
    qs=Comment.objects.filter(ticket=t).select_related('author')
    if not catalog.request_staff(request.actor,t):
        qs=qs.filter(visibility='PUBLIC')
    return s.page(request.actor,qs,params,lambda c:contacts.shown(request.actor,t,s.comment_data(c)),'request_comments:'+str(id))

@endpoint(['GET'])
def approvals(request):
    from . import catalog
    params=query(request,['limit','cursor'])
    qs=catalog.request_query(request.actor).filter(catalog.to_decide(request.actor))
    return s.page(request.actor,qs,params,lambda t:catalog.request_data(request.actor,t,False),'approvals')


@endpoint(['POST'])
def account_state(request,id):
    return command(request,'admin_account',id)

@endpoint(['POST'])
def hand_over(request,id):
    return command(request,'admin_handover',id)

@endpoint(['POST'])
def revoke_sessions(request,id):
    return command(request,'admin_revoke_sessions',id)

@endpoint(['GET'])
def security_events(request):
    from .models import SecurityEvent
    s.require_admin(request.actor)
    params=query(request,['limit','cursor'])
    return s.page(request.actor,SecurityEvent.objects.filter(organization=request.actor.organization).select_related('person'),
        params,lambda e:{'id':str(e.id),'action':e.action,'label':e.label,'detail':e.detail,'person':s.person_data(e.person) if e.person else None,
                        'created_at':e.created_at.isoformat(),'request_id':str(e.request_id)},'security_events')


@endpoint(['GET'])
def plugins(request):
    from .plugin_service import catalog
    query(request, [])
    return {'items':catalog(request.actor)}


@endpoint(['POST'])
def plugin_configuration(request, plugin_id):
    return command(request, 'plugin_configure', plugin_id)


@endpoint(['POST'])
def plugin_preview(request, plugin_id):
    return plugin_command(request, 'plugin_preview', plugin_id)


@endpoint(['GET'])
def plugin_runs(request):
    from .models import PluginRun
    s.require_console(request.actor)
    query(request, [])
    runs = PluginRun.objects.filter(organization=request.actor.organization).order_by('-created_at', '-id')[:50]
    return {'items':[dict(id=str(run.id), plugin_id=run.plugin_id, plugin_version=run.plugin_version,
                         manifest_digest=run.manifest_digest, binding_version=run.binding_version,
                         input_length=run.input_length, output_length=run.output_length,
                         actor_id=str(run.actor_id), created_at=run.created_at.isoformat()) for run in runs]}


@endpoint(['GET','POST'])
def entities(request):
    from .models import EntityDefinition
    from .entity_service import entity_data
    if request.method == 'POST':
        return command(request, 'entity_save')
    s.require_console(request.actor)
    query(request, [])
    return {'items':[entity_data(e) for e in EntityDefinition.objects.filter(
        organization=request.actor.organization).order_by('code')[:100]]}


@endpoint(['GET'])
def entity_definition(request, id):
    from .entity_service import get_entity, entity_data, schema_data
    s.require_console(request.actor)
    query(request, [])
    entity = get_entity(request.actor, id)
    return {**entity_data(entity), 'history':[schema_data(v) for v in entity.schema_versions.order_by('-version')[:50]]}


@endpoint(['POST'])
def entity_publish(request, id):
    return command(request, 'entity_publish', id)


@endpoint(['GET','POST'])
def entity_records(request, id):
    from .models import EntityRecord
    from .entity_service import get_entity, record_data
    if request.method == 'POST':
        return command(request, 'entity_record', id)
    s.require_console(request.actor)
    query(request, [])
    entity = get_entity(request.actor, id)
    from .entity_service import records_query
    return {'items':[record_data(r) for r in records_query(request.actor).filter(
        organization=request.actor.organization, entity=entity).select_related('schema_version').order_by('-created_at','-id')[:50]]}


@endpoint(['GET'])
def entity_record_relations(request, id, record_id):
    from .entity_service import get_entity, related_data
    s.require_console(request.actor)
    query(request, [])
    return related_data(request.actor, get_entity(request.actor, id), record_id)


def plugin_command(request, operation, plugin_id):
    from hashlib import sha256
    from .models import PluginBinding, PluginFailure
    from .plugin_service import definition
    s.require_console(request.actor)
    definition(plugin_id)
    try:
        return command(request, operation, plugin_id)
    except s.BusinessError as exc:
        key = request.headers.get('Idempotency-Key', '')
        binding = PluginBinding.objects.filter(organization=request.actor.organization, plugin_id=plugin_id).first()
        if binding and key and len(key) <= 128 and exc.code not in ('FORBIDDEN', 'SESSION_REVOKED'):
            PluginFailure.objects.get_or_create(organization=request.actor.organization, actor=request.actor,
                binding=binding, operation=operation, key_digest=sha256(key.encode()).hexdigest(),
                defaults=dict(error_code=exc.code, binding_version=binding.row_version, request_id=request.request_id))
        raise


@endpoint(['POST'])
def plugin_issue(request, plugin_id):
    return plugin_command(request, 'plugin_issue', plugin_id)


@endpoint(['GET','POST'])
def common_code_groups(request):
    from .models import CommonCodeGroup
    from .common_codes import data
    if request.method == 'POST':
        return command(request, 'code_group')
    s.require_console(request.actor)
    query(request, [])
    return {'items':[data(value) for value in CommonCodeGroup.objects.filter(organization=request.actor.organization).order_by('code')[:100]]}


@endpoint(['GET','POST'])
def common_code_group(request, id):
    from .common_codes import group, data, uses
    if request.method == 'POST':
        return command(request, 'code_group', id)
    s.require_console(request.actor)
    query(request, [])
    value = group(request.actor, id)
    return {**data(value), 'usage':uses(request.actor, value)}


@endpoint(['POST'])
def common_code_items(request, id):
    return command(request, 'code_items', id)


@endpoint(['GET'])
def lookup(request):
    """Candidates of a search field: ?token=&q=&page= (ADR-090)."""
    from .lookups import find
    return find(request.actor,query(request,['token','q','page']))


@endpoint(['GET'])
def role_people(request):
    """People to give a role to: ?role=&q=&page= (ADR-088)."""
    from .role_members import find
    params=query(request,['role','q','page'])
    return find(request.actor,params.get('role',''),params)


@endpoint(['GET'])
def role_copy_preview(request):
    from .role_members import copy_preview
    params=query(request,['source','target','route'])
    found=copy_preview(request.actor,params.get('source',''),params.get('target',''),params.get('route',''))
    return dict(count=len(found['add']),total=found['total'],names=found['names'][:20],digest=found['digest'])


@endpoint(['POST'])
def role_bulk_preview(request):
    from .role_members import bulk_preview
    data=body(request);s.check_fields(data,['csv'],['csv'])
    found=bulk_preview(request.actor,data['csv'])
    return dict(count=found['count'],digest=found['digest'],rows=[{k:r.get(k,'') for k in ('line','username','name','role','status','note')} for r in found['rows']])


@endpoint(['POST'])
def role_give_preview(request):
    """How many people would hold the role: {role, add_ids, add_group_ids, add_department_ids, include_children}. Nothing is written."""
    from .role_members import give_preview
    data=body(request)
    s.check_fields(data,['role','add_ids','add_group_ids','add_department_ids','include_children'],['role'])
    return give_preview(request.actor,data)

@endpoint(['POST'])
def identity_command(request,kind,id=None):
    commands={'org-department':'org_department','org-department-delete':'org_department-delete','org-role-targets':'org_role-targets','org-group-targets':'org_group-targets','org-menus':'org_menus','org-role-members':'org_role-members','org-role-scopes':'org_role-scopes','org-person-roles':'org_person-roles','org-role-copy':'org_role-copy','org-role-bulk':'org_role-bulk','org-role-give':'org_role-give','users':'user_create' if id is None else 'user_save','roles':'role_save','groups':'group_save',
              'role-delete':'role_delete','role-grant':'role_grant','group-delete':'group_delete','group-active':'group_active','group-members':'group_members','group-triage':'group_triage','group-security':'group_security',
              'user-reset':'user_reset','user-unlock':'user_unlock','user-invite':'user_invite',
              'user-mfa-reset':'user_mfa_reset','user-session':'user_session','user-erase':'user_erase', 'policies':'policy_save','policy-preview':'policy_preview'}
    if kind not in commands:s.fail('NOT_FOUND','관리 작업을 찾을 수 없습니다.',404)
    response=command(request,'manage_'+commands[kind],id)
    if kind=='user-invite' and response.status_code==200:
        from django.contrib.auth.tokens import default_token_generator
        from django.utils.http import urlsafe_base64_encode
        from django.utils.encoding import force_bytes
        from .identity_management import person
        member=person(request.actor,id)
        value=json.loads(response.content)
        value['invitation_url']=request.build_absolute_uri('/activate/'+urlsafe_base64_encode(force_bytes(member.user_id))+'/#'+default_token_generator.make_token(member.user))
        return value
    return response


@endpoint(['POST'])
def process_command(request,action,id=None):
    if request.path.startswith('/api/v1/processes/') and action not in ('save','review','publish','retire','clone','bind','standard'):s.fail('NOT_FOUND','정의 관리 작업이 아닙니다.',404)
    if request.path.startswith('/api/v1/process-runs/') and action not in ('start','act','tick','cancel','reassign','retry_children','resolve_outputs'):s.fail('NOT_FOUND','실행 작업이 아닙니다.',404)
    if action not in ('save','review','publish','retire','clone','bind','standard','start','act','tick','cancel','reassign','retry_children','resolve_outputs'):s.fail('NOT_FOUND','프로세스 작업을 찾을 수 없습니다.',404)
    return command(request,'flow_'+action,id)

@endpoint(['POST'])
def timeliness_command(request,action,id=None):
    if action not in ('policy','adjust','report'):s.fail('NOT_FOUND','KPI 작업을 찾을 수 없습니다.',404)
    return command(request,'kpi_'+action,id)


# ---- no-code object configuration (Database Configuration, designer and workflow bindings) ----

@endpoint(['POST'])
def object_config_command(request,action,key):
    operations={'attribute':'obj_attribute','screen':'obj_screen','workflow':'obj_workflow','workflow-switch':'obj_adopt','signature':'obj_signature',
                'restriction':'obj_restriction','list':'obj_list','relationship':'obj_relation','import':'obj_import'}
    if action not in operations:s.fail('NOT_FOUND','객체 구성 작업을 찾을 수 없습니다.',404)
    return command(request,operations[action],key)

@endpoint(['GET'])
def object_config(request,key):
    from .permissions import require
    from . import objects
    require(request.actor,'config.manage');objects.spec(key)
    return {'object_key':key,'fields':objects.fields(request.actor.organization,key),
            'attributes':[dict(objects.attribute_field(a),active=a.active,version=a.row_version) for a in objects.attributes(request.actor.organization,key,False)]}

@endpoint(['GET','POST'])
def object_values(request,key,id):
    from . import objects
    if request.method=='POST':return command(request,'obj_values',key+':'+str(id))
    obj=objects.visible(request.actor,key,id);row=objects.extension(request.actor.organization,key,obj.id)
    return {'object_key':key,'id':str(obj.id),'values':objects.readable_values(request.actor,key,obj),'version':row.row_version if row else 0}

@endpoint(['POST'])
def object_start(request,key,id):
    return command(request,'obj_start',key+':'+str(id))

@endpoint(['POST'])
def object_action(request,key,id):
    return command(request,'obj_action',key+':'+str(id))

@endpoint(['POST'])
def object_transition(request,key,id):
    """Run one configured status transition of a custom object record (K3, ADR-045)."""
    return command(request,'obj_transition',key+':'+str(id))

@endpoint(['GET'])
def object_list(request,key,code):
    """Rows of a designed list (List designer) for the signed-in reader."""
    from .models import ObjectList
    from .object_lists import run_list
    from . import objects
    objects.spec(key)
    definition=ObjectList.objects.filter(organization=request.actor.organization,object_key=key,code=code,active=True).first()
    if not definition:s.fail('NOT_FOUND','목록을 찾을 수 없습니다.',404)
    try:page=int(request.GET.get('page','1'))
    except ValueError:s.fail('INVALID_PAGE','페이지 번호를 확인하십시오.')
    return dict(run_list(request.actor,definition,request.GET.get('q',''),page),code=definition.code,name=definition.name)

@endpoint(['GET'])
def object_search(request,key):
    """Search extension attributes through the index; returns only objects the reader can see."""
    from . import objects
    from .object_lists import index_match,visible_query
    from .object_security import row_hidden
    objects.spec(key)
    attribute=request.GET.get('attribute','');op=request.GET.get('op','contains');value=request.GET.get('value','')
    if attribute not in {a.key for a in objects.attributes(request.actor.organization,key)} or not value or len(value)>200:s.fail('INVALID_SEARCH','검색할 확장 속성과 값을 지정하십시오.')
    found=[]
    for obj in visible_query(request.actor,key).filter(id__in=index_match(request.actor.organization,key,attribute,op,value)).order_by('-created_at')[:200]:
        if attribute in objects.hidden_keys(request.actor,key,obj) or row_hidden(request.actor,key,obj):continue
        found.append({'id':str(obj.id),'url':objects.spec(key)['url'](obj)})
    return {'object_key':key,'results':found[:100]}


@endpoint(['POST'])
def condition_save(request):
    return command(request,'cond_save')

@endpoint(['POST'])
def condition_evaluate(request):
    """Preview: validate an expression and evaluate it against a business object or supplied values. No state change."""
    from .permissions import require
    from . import conditions,objects
    require(request.actor,'config.manage')
    data=body(request);s.check_fields(data,['expression','object_key','object_id','values'],['expression'])
    org=request.actor.organization;key=data.get('object_key') or ''
    fields=objects.fields(org,key,relations=True) if key else None
    expression=conditions.validate(data['expression'],fields,request.actor)
    if data.get('object_id'):
        if not key:s.fail('INVALID_TARGET','대상 객체를 지정하십시오.')
        values=objects.readable_values(request.actor,key,objects.visible(request.actor,key,s.identifier(data['object_id'])),relations=True)
    else:
        values=data.get('values',{})
        if not isinstance(values,dict):s.fail('INVALID_VALUES','평가할 값을 확인하십시오.')
    return {'result':conditions.evaluate(conditions.bind(expression,request.actor),values,fields),'normalized':expression}


@endpoint(['POST'])
def automation_command(request,kind,code=None):
    operations={'templates':'auto_template','actions':'auto_action','escalations':'auto_escalation'}
    if kind=='escalations' and code:return command(request,'auto_run',code)
    if kind not in operations or code:s.fail('NOT_FOUND','자동화 작업을 찾을 수 없습니다.',404)
    return command(request,operations[kind])

@endpoint(['POST'])
def delegation_command(request,id=None):
    return command(request,'dlg_end' if id else 'dlg_save',str(id) if id else None)


@endpoint(['POST'])
def own_contacts(request):
    return command(request,'own_contacts')


# ---- metadata catalog (Database Configuration, Domains, System Properties; ADR-011) ----

def _config_reader(request):
    from .permissions import require
    require(request.actor, 'config.manage')
    return request.actor.organization

@endpoint(['GET'])
def metadata_objects(request):
    from . import metadata
    return {'objects': metadata.object_rows(_config_reader(request))}

@endpoint(['GET','POST'])
def metadata_object(request,key):
    from . import metadata
    if request.method=='POST':return command(request,'meta_object',key)
    return metadata.object_data(_config_reader(request),key)

@endpoint(['POST'])
def metadata_attribute(request,key,attr):
    return command(request,'meta_attribute',key+':'+attr)

@endpoint(['GET'])
def metadata_domains(request):
    from . import metadata
    return {'domains': [dict(metadata.domain_data(d, False), used=d.used) for d in metadata.domains(_config_reader(request))]}

@endpoint(['GET','POST'])
def metadata_domain(request,code):
    """GET any domain; POST saves an operator NUMERIC/TABLE domain (R4, ADR-059)."""
    if request.method=='POST':return command(request,'meta_domain',code)
    from . import metadata
    return metadata.domain_data(metadata.get_domain(_config_reader(request),code))

@endpoint(['POST'])
def metadata_formula_check(request):
    """Try a formula (R6, ADR-061) against sample values without saving anything."""
    org=_config_reader(request)
    from .formulas import parse, evaluate, FormulaError, _text
    from .objects import fields
    data=body(request)
    s.check_fields(data,['object','expression','values'],['object','expression'])
    values=data.get('values',{})
    if not isinstance(values,dict) or len(values)>100:s.fail('INVALID_SCHEMA','values는 객체입니다.',400)
    names={f['key'] for f in fields(org,data['object'])}|{'value'}
    try:parse(data['expression'],names)
    except FormulaError as exc:return {'valid':False,'error':str(exc)}
    result=evaluate(data['expression'],values,names)
    return {'valid':True,'result':result if isinstance(result,(bool,type(None))) else _text(result)}

@endpoint(['GET'])
def system_properties(request):
    from . import metadata
    return {'properties': metadata.properties(_config_reader(request)), 'deployment': metadata.deployment_settings()}

@endpoint(['POST'])
def environment(request):
    return command(request,'env_choose')

@endpoint(['GET'])
def launch_checks(request):
    from . import launch_checks as launch
    launch.require(request.actor);query(request,[])
    return {'items':[launch.public(row) for row in launch.listing(request.actor.organization)]}

@endpoint(['POST'])
def launch_check(request,key):
    return command(request,'launch_confirm',key)

@endpoint(['POST'])
def launch_reopen(request,key):
    return command(request,'launch_reopen',key)

@endpoint(['GET'])
def code_rules(request):
    from . import code_rules as rules
    return rules.listing(request.actor,query(request,['targets']).get('targets',''))

@endpoint(['GET'])
def code_rule(request,key):
    from . import code_rules as rules
    q=query(request,['name','code'])
    return rules.look(request.actor,key,q.get('name',''),q.get('code',''))

@endpoint(['POST'])
def system_property(request,key):
    return command(request,'meta_property',key)

@endpoint(['GET'])
def policies(request):
    from . import policies as policy
    policy.require_reader(request.actor);query(request,[])
    return {'policies':policy.listing(request.actor)}

@endpoint(['GET','POST'])
def policy(request,key):
    from . import policies as policy_values
    if request.method=='POST':return command(request,'pol_draft',key)
    policy_values.require_reader(request.actor);query(request,[])
    return policy_values.detail(request.actor,key)

@endpoint(['POST'])
def policy_action(request,id,action):
    return command(request,'pol_'+action,str(id))

@endpoint(['GET'])
def setting_changes(request):
    from . import setting_changes as changes
    changes.require_reader(request.actor);query(request,[])
    return {'changes':[changes.data(row) for row in changes.visible(request.actor)[:200]]}

@endpoint(['GET'])
def setting_change(request,id):
    from . import setting_changes as changes
    changes.require_reader(request.actor);query(request,[])
    return changes.detail(request.actor,str(id))

@endpoint(['POST'])
def setting_change_action(request,id,action):
    return command(request,'stc_'+action,str(id))

@endpoint(['GET','POST'])
def standard_exceptions(request):
    from . import standard_exceptions as exceptions
    if request.method=='POST':return command(request,'exc_create')
    query(request,[])
    return {'exceptions':[exceptions.data(row) for row in exceptions.visible(request.actor).select_related('created_by','tenant').prefetch_related('documents').order_by('-created_at','-id')[:200]]}

@endpoint(['GET','POST'])
def standard_exception(request,id):
    from . import standard_exceptions as exceptions
    if request.method=='POST':return command(request,'exc_update',str(id))
    query(request,[])
    return exceptions.detail(request.actor,str(id))

@endpoint(['POST'])
def standard_exception_action(request,id,action):
    return command(request,'exc_'+action,str(id))

@endpoint(['GET','POST'])
def metadata_apply(request):
    """Apply Configuration Changes: GET lists pending DDL work, POST applies it."""
    from . import physical
    if request.method=='POST':return command(request,'meta_apply')
    org=_config_reader(request)
    return {'pending': physical.pending(org), 'runs': [dict(id=str(r.id), status=r.status, counts=r.counts, statements=r.statements, reason=r.reason,
            actor=r.actor.display_name, created_at=r.created_at.isoformat()) for r in physical.runs(org)]}

@endpoint(['POST'])
def metadata_transition(request,key,action):
    return command(request,'meta_transition',key+':'+action)

@endpoint(['POST'])
def metadata_synonym(request,key,value):
    """Detail status (synonym) of a system object's status domain (R3, ADR-057)."""
    return command(request,'meta_synonym',key+':'+value)

@endpoint(['POST'])
def metadata_status_attribute(request,key):
    """Status attribute of a custom object (K3, ADR-045)."""
    return command(request,'meta_status',key)


# ---- Application Designer and application runtime (engine P3, ADR-013) ----

@endpoint(['GET','POST'])
def metadata_app(request,code):
    if request.method=='POST':return command(request,'meta_app',code)
    from .permissions import require
    from .models import MetaApp
    from .applications import data_of
    require(request.actor,'config.manage');query(request,[])
    app=MetaApp.objects.filter(organization=request.actor.organization,code=code).select_related('object').first()
    if not app:s.fail('NOT_FOUND','앱을 찾을 수 없습니다.',404)
    return data_of(app)


@endpoint(['GET'])
def apps(request):
    from .applications import visible,data_of
    query(request,[])
    return {'items':[data_of(a) for a in visible(request.actor)]}


@endpoint(['GET','POST'])
def app_records(request,code):
    if request.method=='POST':return command(request,'app_record',code)
    from .applications import get_app,records
    params=query(request,['q','page'])
    try:page=int(params.get('page','1'))
    except ValueError:page=1
    return records(request.actor,get_app(request.actor,code),params.get('q',''),page)


@endpoint(['GET','POST'])
def app_record(request,code,id):
    if request.method=='POST':return command(request,'app_record_update',f'{code}:{id}')
    from .applications import get_app,record
    query(request,[])
    return record(request.actor,get_app(request.actor,code),id)[1]


# ---- configuration packages (engine P5, ADR-015) ----

@endpoint(['GET'])
def metadata_packages(request):
    from .permissions import require
    from . import packages
    require(request.actor,'config.manage')
    params=query(request,['package','download'])
    selected=[p for p in params.get('package','').split(',') if p] or None
    manifest=packages.export(request.actor.organization,selected)
    if params.get('download')=='1':return _package_file(manifest,'-'.join(manifest['packages']).lower())
    return manifest


def _package_body(request,permission):
    """Packages outgrow DATA_UPLOAD_MAX_MEMORY_SIZE (64 KB): read them up to their own limit, after the permission check."""
    from .packages import MAX_BYTES
    from .permissions import require
    require(request.actor,permission)
    raw=request.read(MAX_BYTES+1)
    if len(raw)>MAX_BYTES:raise RequestDataTooBig('package')
    request._body=raw


@endpoint(['POST'])
def metadata_package_import(request):
    _package_body(request,'config.manage')
    return command(request,'pkg_import')


@endpoint(['POST'])
def metadata_package_review(request):
    _package_body(request,'workflow.review')
    return command(request,'pkg_review')


def _package_file(manifest,name):
    from . import packages
    response=HttpResponse(packages.dumps(manifest),content_type='application/json; charset=utf-8')
    response['Content-Disposition']='attachment; filename="studio-package-%s.json"'%name
    return response


@endpoint(['GET','POST'])
def package_releases(request):
    """Releases of a configuration package into this environment (ADR-067)."""
    from . import package_releases as releases
    if request.method=='POST':
        _package_body(request,'config.manage')
        return command(request,'pkg_release_create')
    releases.require_reader(request.actor);query(request,[])
    return {'items':releases.listing(request.actor.organization)}


@endpoint(['GET'])
def package_release(request,id):
    from . import package_releases as releases
    releases.require_reader(request.actor);query(request,[])
    return releases.detail(request.actor,releases.get(request.actor,id))


@endpoint(['GET'])
def package_release_previous(request,id):
    from . import package_releases as releases
    from .permissions import require
    require(request.actor,'config.manage');query(request,[])
    return _package_file(releases.previous(releases.get(request.actor,id)),'previous')


@endpoint(['POST'])
def package_release_action(request,id,action):
    return command(request,'pkg_release_'+action,str(id))


@endpoint(['GET'])
def standard_packages(request,code=None):
    """Shipped standard packages with installed/shipped versions, or one package's three-way compare (ADR-042)."""
    from .permissions import require
    from . import standard_packages as std
    require(request.actor,'config.manage')
    query(request,[])
    if code: return std.compare(request.actor.organization,code)
    return {'items':std.overview(request.actor.organization)}


@endpoint(['POST'])
def standard_package_install(request):
    return command(request,'pkg_std_install')

@endpoint(['POST'])
def standard_package_review(request):
    """Independent review of a shipped package version with workflow definitions (K4, ADR-046)."""
    return command(request,'pkg_std_review')
