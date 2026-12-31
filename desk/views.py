from django.contrib.auth.decorators import login_required
from django.contrib.auth.views import LoginView
from django.contrib.auth.forms import AuthenticationForm
from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.http import HttpResponse
from django.shortcuts import render, redirect
from . import lookups, services as s
from .models import Person, Group, Membership, Asset, ConfigurationItem, Comment, StatusHistory, ROLES

class LocalAccountAuthenticationForm(AuthenticationForm):
    def confirm_login_allowed(self,user):
        super().confirm_login_allowed(user)
        if not Person.objects.filter(user=user,active=True,organization__active=True).exists():
            raise ValidationError('로그인할 수 없습니다. 계정 상태를 확인하십시오.',code='inactive')

def resumed(session,user_id,destination):
    """After an expired login the same person returns to the page; someone else starts at the first page (ADR-095)."""
    left=session.pop('resume',None)
    return '/' if left and left['path']==destination and left['user']!=user_id else destination

class StudioLoginView(LoginView):
    authentication_form = LocalAccountAuthenticationForm
    def get_context_data(self,**kwargs):
        from django.conf import settings
        from .sso_views import login_providers
        from .sso import MESSAGES
        data=super().get_context_data(**kwargs)
        data.update(sso_providers=login_providers(),sso_only=settings.AUTH_MODE=='sso',
                    sso_error=MESSAGES.get(self.request.GET.get('sso_error',''),''))
        return data
    def form_valid(self,form):
        from .security_policy import state
        person=Person.objects.get(user=form.get_user())
        if state(person).mfa_secret:
            from .security import evidence
            evidence('MFA_CHALLENGE',person,self.request)
            from django.utils import timezone
            self.request.session['pending_mfa_user']=person.user_id
            self.request.session['pending_mfa_time']=timezone.now().timestamp()
            self.request.session['pending_mfa_next']=resumed(self.request.session,person.user_id,self.get_success_url())
            return redirect('/login/mfa/')
        destination=resumed(self.request.session,person.user_id,self.get_success_url())
        super().form_valid(form)
        return redirect(destination)

def context(request):
    from .sla import visible_notifications
    from .models import RequestApproval
    p=s.actor_for(request.user)
    from .navigation import navigation, console_navigation, LEGACY_CONSOLE_PATHS, person_flags
    c = person_flags(p)
    c.update(pending_approvals=__import__('desk.catalog',fromlist=['pending_approval_requests']).pending_approval_requests(p).count(),
             unread_notifications=visible_notifications(p).filter(read_at__isnull=True).count())
    from django.conf import settings
    console_path=request.path=='/console' or request.path.startswith('/console/') or request.path.startswith(LEGACY_CONSOLE_PATHS)
    c.update(navigation(request.path,c,counts=not console_path))
    from .security_policy import policy,state
    from django.utils import timezone
    from datetime import timedelta
    security_password=policy(p.organization,'password')
    c['password_notice']=''
    if security_password['max_age_days']:
        days=(state(p).password_changed_at+timedelta(days=security_password['max_age_days'])-timezone.now()).days
        if 0<=days<=security_password['warning_days']:c['password_notice']=str(days)+'일 이내 비밀번호가 만료됩니다. 내 계정 보안에서 변경하십시오.'
    from . import tenancy
    choices=tenancy.choices()
    if len(choices)>1: c.update(tenant_choices=choices,tenant_picked=tenancy.picked())
    c['session_ends']=getattr(request,'session_ends',None)
    from .launch_checks import effect
    c['setting_effect']=effect(request.path)
    c['tenant_name']=next((t.name for t in choices if t.id==tenancy.current()),'')
    from .delegations import badge
    c['delegation_badge'] = badge(p)  # 대결 중, beside the name
    c['can_console'] = s.can_console(p)
    c['can_entity_write'] = s.has_permission(p,'entity.write')
    c['can_plugin_configure'] = s.has_permission(p,'plugin.configure')
    c['can_plugin_execute'] = s.has_permission(p,'plugin.execute')
    c['can_code_write'] = s.has_permission(p,'code.write')
    c['can_users'] = s.has_permission(p,'users.manage')
    c['can_iam'] = s.has_permission(p,'iam.manage')
    c['can_security'] = s.has_permission(p,'security.manage')
    c['console_mode'] = console_path
    c['base_template'] = 'desk/console-base.html' if c['console_mode'] else 'desk/base.html'
    c['console_groups'] = console_navigation(request.path,c) if c['can_console'] else []
    from .metadata import prop
    c['show_home_link'] = not console_path and prop(p.organization,'nav.home_link')
    from . import environments
    c['console_environment_key'] = environments.current()
    c['console_environment_label'] = environments.shown(p)  # empty: this person is not told (ADR-102)
    from .account_switch import choices as switch_choices
    c['account_switch'] = switch_choices(request,p)
    c['entity_base'] = '/console/entities'
    if c['console_mode']:
        s.require_console(p)
        from .permissions import require
        canonical=request.path.replace('/admin/entities','/console/entities').replace('/admin/plugins','/console/plugins').replace('/admin/access','/console/access')
        for prefix,permission in [('/console/users','users.manage'),('/console/security','security.manage'),('/console/roles','iam.manage'),('/console/groups','iam.manage'),('/console/access','iam.manage'),('/console/entities','entity.read'),('/console/plugins','plugin.read'),('/console/codes','code.read')]:
            if canonical.startswith(prefix):require(p,permission)
        c.update(active_area='console', area_name='운영 콘솔')
    return c

def start_center_page(request,c,area):
    """Role-based start centers of an area (ADR-040, ADR-060): one tab per center, or None for the standard page
    (no applicable center, or ?classic=1)."""
    from .start_centers import applicable,render as render_center,actions,AREAS
    centers=applicable(c['actor'],area)
    if not centers or request.GET.get('classic')=='1':return None
    code=request.GET.get('sc')
    current=next((x for x in centers if x.code==code),centers[0])
    portlets=render_center(c['actor'],current,request)
    if any(x['type']=='INBOX' for x in portlets):
        from .dashboard_tasks import dashboard
        c.update(dashboard(c['actor'],request))
    c.update(start_centers=centers,start_center=current,portlets=portlets,start_center_actions=actions(c['actor'],current),start_center_base=AREAS[area],start_center_area=area)
    return render(request,'desk/start-center.html',c)

@login_required
def home(request):
    c=context(request)
    from .notices import current,data
    from .environments import ask
    if not ask(c) and s.has_permission(c['actor'],'config.manage'):
        from .launch_checks import show_list
        rows=show_list(request,c);c['launch_waiting'],c['launch_locks']=len(rows),any(row['locks'] for row in rows)
    c['service_notices']=[dict(data(x),starts=x.starts_at,ends=x.ends_at) for x in current(c['org']).select_related('created_by')[:5]]
    page=start_center_page(request,c,'HOME')
    if page:return page
    from .delivery import overview
    c.update(overview(c['actor']))
    from .dashboard_tasks import dashboard
    c.update(dashboard(c['actor'],request))
    return render(request,'desk/portal.html',c)

@login_required
def admin_access(request):
    try:
        c=context(request)
        s.require_admin(c['actor'])
        people=[]
        for p in Person.objects.filter(organization=c['org']).order_by('profile__full_name'):
            people.append({'person':p,'roles':[{'name':r,'checked':r in s.roles(p)} for r in ROLES]})
        from .models import SecurityEvent
        tab = request.GET.get('tab','roles' if request.path.startswith('/console') else 'users')
        labels = [('users','사용자'),('roles','역할·권한'),('groups','담당 그룹'),('accounts','계정·세션'),('history','변경 이력')]
        if request.path.startswith('/console'):labels=[('roles','기본 역할 배정'),('groups','그룹 소속'),('history','변경 이력')]
        if tab not in dict(labels):
            s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
        from .models import AuditEvent
        c.update(active_tab=tab, tabs=[dict(key=key,label=label,url='/console/access?tab='+key) for key,label in labels],
                 access_changes=AuditEvent.objects.filter(organization=c['org'],action__in=['ROLES_CHANGED','MEMBERSHIP_CHANGED','ACCOUNT_CHANGED','SESSIONS_REVOKED','ROLE_DEFINED','ROLE_DELETED','GROUP_DEFINED','GROUP_DELETED','CUSTOM_ROLE_ASSIGNED']).select_related('actor').order_by('-created_at')[:50])
        c.update(people=people,groups=Group.objects.filter(organization=c['org']),
                 security_events=SecurityEvent.objects.filter(organization=c['org']).select_related('person').order_by('-created_at')[:50])
        c['memberships']=[{'group':g,'people':[{'person':item['person'],
                 'checked':Membership.objects.filter(group=g,person=item['person']).exists()} for item in people]} for g in c['groups']]
        return render(request,'desk/access.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def sla_settings(request):
    from .sla import require_manager
    from .models import BusinessCalendar,SLAPolicy
    try:
        c=context(request)
        require_manager(c['actor'])
        from .itsm_rules import lowest
        from .launch_checks import badge
        c['launch_badge']=badge(c['org'],'sla')
        c.update(priorities=range(1,lowest(c['org'],'INCIDENT')+1),calendars=BusinessCalendar.objects.filter(organization=c['org']).order_by('-created_at'),
                 policies=SLAPolicy.objects.filter(organization=c['org']).select_related('calendar').order_by('priority','-version'))
        return render(request,'desk/sla-settings.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def notifications(request):
    from .sla import visible_notifications,notification_data
    try:
        c=context(request)
        qs=visible_notifications(c['actor']).select_related('ticket','alert')
        c.update(s.page(c['actor'],qs,request.GET.dict(),notification_data,'notifications'))
        return render(request,'desk/notifications.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

def converting(actor,ident):
    """The incident that [서비스 요청 이관] opened the catalog for."""
    if not ident:return None
    from .itsm_flow import transfer_targets
    t=s.get_ticket(actor,s.identifier(ident))
    if 'SERVICE_REQUEST' not in transfer_targets(actor,'INCIDENT',t):s.fail('INVALID_STATE','지금 단계에서는 서비스 요청으로 이관할 수 없습니다.',409)
    return t

@login_required
def catalog_listing(request):
    from . import catalog
    try:
        c=context(request)
        source=converting(c['actor'],request.GET.get('from_incident'))
        qs=catalog.latest_versions(source.requested_by if source else c['actor'])
        c['from_incident']=source
        q=request.GET.get('q','')[:200]
        if q:
            qs=qs.filter(name__icontains=q)
        c.update(s.page(c['actor'],qs,request.GET.dict(),catalog.catalog_data,'catalog_items'))
        c['q']=q
        return render(request,'desk/catalog.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def catalog_detail(request,id):
    from . import catalog
    from .models import Ticket
    try:
        c=context(request)
        source=converting(c['actor'],request.GET.get('from_incident'))
        v=catalog.offering(source.requested_by if source else c['actor'],id)
        c['from_incident']=source
        previous=None
        if request.GET.get('resubmission_of'):
            previous=Ticket.objects.filter(id=s.identifier(request.GET['resubmission_of']),organization=c['org'],
                type='SERVICE_REQUEST',requested_by=c['actor'],status__in=['REJECTED','CANCELLED'],service_request__catalog_version__item_id=id).first()
            if not previous:
                s.fail('NOT_FOUND','재신청할 요청을 찾을 수 없습니다.',404)
        values=previous.service_request.values if previous else {}
        fields=[{**f,'value':values.get(f['key'],'')} for f in v.fields]
        from .stage_fields import REGISTER,inputs
        c['stage_fields']=inputs(c['actor'],'SERVICE_REQUEST',REGISTER)
        if catalog.proxy(c['actor']) and not source:c['requesters']=lookups.options(c['actor'],'person',exclude=str(c['actor'].id))
        from . import documents, record_files
        c.update(file_limits=documents.limits(v.item.organization) if record_files.at_registration(v.item.organization, 'SERVICE_REQUEST') else None)
        c.update(offering=catalog.catalog_data(v),form_fields=fields,resubmission_of=str(previous.id) if previous else '')
        if v.workflow_version_id:
            from .screen_layout import visible_groups
            screen=v.workflow_version.graph.get('screen',{})
            metadata={f['key']:f for f in screen.get('fields',[])}
            fields=[{**metadata.get(f['key'],{}),**f} for f in fields]
            c['form_fields']=fields
            c['workflow_steps']=[n['label'] for n in v.workflow_version.graph.get('nodes',[]) if n['type'] in ('START','TASK','APPROVAL','END')]
            c.update(catalog_screen_groups=visible_groups(screen,fields),catalog_layout_mode=screen.get('layout',{}).get('mode','sections'),catalog_columns=screen.get('columns',2))
        return render(request,'desk/catalog-detail.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)

@login_required
def catalog_manage(request):
    from . import catalog
    from .models import CatalogVersion
    try:
        c=context(request)
        catalog.require_manager(c['actor'])
        latest=list(catalog.latest_versions(c['actor'],False))
        c.update(groups=Group.objects.filter(organization=c['org'],active=True),
                 people=lookups.options(c['actor'],'person'),
                 versions=CatalogVersion.objects.filter(organization=c['org']).select_related('item').order_by('item__code','-version'),
                 version_map={v.item.code:v.version for v in latest},
                 current={v.item.code:{**catalog.catalog_data(v,True),'approver_name':v.approver.display_name if v.approver_id else ''} for v in latest},
                 latest_ids=[v.id for v in latest])
        from . import catalog_rules as rules
        from .itsm_rules import lowest
        from .policies import on
        for v in c['versions']:v.category_name=rules.CATEGORIES.get(v.category,'-')
        c.update(categories=rules.CATEGORIES,priorities=range(1,lowest(c['org'],'SERVICE_REQUEST')+1),review_on=on(c['org'],'catalog.review'),
                 proposals=[dict(data=rules.proposal_data(x),changes=rules.describe(x),can_decide=x.requested_by_id!=c['actor'].id) for x in rules.waiting(c['org'])])
        from .process_views import versions as process_versions
        from .models import ProcessBinding
        c.update(workflow_versions=process_versions(c['actor'],'WORKFLOW'),workflow_binding=ProcessBinding.objects.filter(organization=c['org'],menu_key='service-request').select_related('version__definition').first())
        return render(request,'desk/catalog-manage.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)


@login_required
def system_home(request,system):
    from .navigation import SYSTEMS
    from .catalog import request_query
    from . import assets
    c=context(request);p=c['actor']
    c['system']=next(x for x in SYSTEMS if x['key']==system)
    page=start_center_page(request,c,system.upper())
    if page:return page
    if system=='service':
        from .dashboard_tasks import dashboard
        c.update(dashboard(p,request))
        from .my_work import in_progress
        incidents=s.ticket_query(p,c['can_work'])
        requests=request_query(p,'queue' if c['can_work'] else 'mine')
        c.update(metrics=[{'label':'진행 중 장애','value':in_progress('INCIDENT',incidents).count(),'url':('/work/incidents' if c['can_work'] else '/portal/incidents')+'/open'},
            {'label':'진행 중 서비스 요청','value':in_progress('SERVICE_REQUEST',requests).count(),'url':('/work/requests' if c['can_work'] else '/portal/requests')+'/open'},
            {'label':'내 승인 대기','value':c['pending_approvals'],'url':'/approvals'}],
            recent_items=[{'title':t.title,'number':t.number,'status':t.status,'url':('/work/incidents/' if c['can_work'] else '/portal/incidents/')+str(t.id)} for t in incidents.order_by('-created_at')[:6]],recent_title='최근 장애 요청',
            primary_url='/catalog',primary_label='서비스 요청하기')
    elif system=='asset':
        qs=assets.query(p)
        c.update(metrics=[{'label':'조회 가능한 자산','value':qs.count(),'url':'/assets'},
            {'label':'사용 중 자산','value':qs.filter(status='IN_USE').count(),'url':'/assets?status=IN_USE'},
            {'label':'내 지급 자산','value':qs.filter(custodian=p).count(),'url':'/my-assets'}],
            primary_url='/assets/new' if c['is_asset_manager'] else '/my-assets',primary_label='자산 등록' if c['is_asset_manager'] else '내 지급 자산')
    else:
        from .delivery import overview
        c.update(overview(p))
        return render(request,'desk/delivery-home.html',c)
    from .menu_access import path_allowed
    c['metrics']=[metric for metric in c['metrics'] if path_allowed(p,metric['url'])]
    c['recent_items']=[item for item in c.get('recent_items',[]) if path_allowed(p,item['url'])]
    if not path_allowed(p,c['primary_url']):c.update(primary_url='/',primary_label='통합 홈')
    labels={'NEW':'접수','ASSIGNED':'접수 · 배정됨','IN_PROGRESS':'처리','PENDING':'보류','RETURNED':'반려됨','CANCELLED':'취소','RESOLVED':'해결','CLOSED':'종료','UNVERIFIED':'미검증','STOCK':'보관','IN_USE':'사용 중','RETIRED':'폐기','ACTIVE':'운영 중','INACTIVE':'비활성'}
    for item in c['recent_items']: item['status_label']=labels.get(item['status'],item['status'])
    return render(request,'desk/system-home.html',c)


@login_required
def plugin_management(request, plugin_id=None):
    from .plugin_service import catalog, definition
    from .models import PluginRun, NumberIssue, PluginFailure, AuditEvent
    try:
        c = context(request)
        items = catalog(c['actor'])
        for item in items:
            item['last_run'] = PluginRun.objects.filter(organization=c['org'],plugin_id=item['manifest']['plugin_id']).order_by('-created_at').first()
        tab = request.GET.get('tab', 'overview')
        tabs = [('overview','개요'),('settings','설정'),('test','실행 테스트'),('runs','실행 이력'),('changes','변경 이력')]
        if tab not in dict(tabs):
            s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
        selected = None
        if plugin_id:
            definition(plugin_id)
            selected = next(item for item in items if item['manifest']['plugin_id']==plugin_id)
            binding = selected['binding']
            configuration = binding['configuration'] if binding else {}
            selected['version'] = binding['version'] if binding else 0
            labels = {'reset':{'never':'초기화 없음','year':'연별','month':'월별','day':'일별'}, 'date_format':{'NONE':'날짜 없음'}, 'separator':{'':'없음'}}
            selected['settings'] = [{**field,'value':configuration.get(field['key'],field.get('default','')),
                'choices':[dict(value=option,label=labels.get(field['key'],{}).get(option,option)) for option in field.get('options',[])]}
                for field in selected['manifest']['settings_fields']]
        runs = PluginRun.objects.filter(organization=c['org']).select_related('actor')
        if plugin_id:
            runs = runs.filter(plugin_id=plugin_id)
        events = []
        for run in runs.order_by('-created_at','-id')[:50]:
            issue = NumberIssue.objects.filter(run=run).first()
            events.append(dict(created_at=run.created_at, actor=run.actor.display_name,
                operation='실제 발급' if issue else '미리보기', status='성공', detail=issue.value if issue else f'{run.input_length} / {run.output_length} 글자', version=run.binding_version))
        failures = PluginFailure.objects.filter(organization=c['org']).select_related('actor','binding')
        if plugin_id:
            failures = failures.filter(binding__plugin_id=plugin_id)
        events += [dict(created_at=f.created_at,actor=f.actor.display_name, operation='실제 발급' if f.operation=='plugin_issue' else '미리보기',status='실패',detail=f.error_code,version=f.binding_version) for f in failures.order_by('-created_at')[:50]]
        changes = AuditEvent.objects.filter(organization=c['org'],action='PLUGIN_CONFIGURED')
        if selected and selected['binding']:
            changes = changes.filter(entity_id=selected['binding']['id'])
        elif plugin_id:
            changes = changes.none()
        c.update(plugins=items, plugin=selected, active_tab=tab,
                 tabs=[dict(key=key,label=label,url=f'/console/plugins/{plugin_id}?tab={key}') for key,label in tabs],
                 plugin_events=sorted(events,key=lambda e:e['created_at'],reverse=True)[:50],
                 plugin_changes=changes.select_related('actor').order_by('-created_at')[:50])
        return render(request, 'desk/plugins.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def entity_management(request, id=None):
    from .models import EntityDefinition, EntityRecord
    from .entity_service import get_entity, entity_data, latest
    from .entities.system_fields import system_fields, RELATIONSHIPS, multiple
    from .entities.fields import FIELD_TYPES
    try:
        c = context(request)
        actor = c['actor']
        s.require_console(actor)
        entity = get_entity(actor, id) if id else None
        schema = latest(entity) if entity else None
        targets = EntityDefinition.objects.filter(organization=actor.organization, schema_versions__isnull=False).distinct().order_by('code')[:100]
        schema_fields = []
        if schema:
            for field in schema.fields:
                item = dict(field)
                from .data_types import default_value
                initial=default_value(field, actor)
                item['initial_value']=initial if initial is not None else ''
                item['initial_display']=__import__('json').dumps(initial,ensure_ascii=False) if field['type'] in ('json','entityset') and initial is not None else item['initial_value']
                if field['type'] in ('choice','code'):
                    if field.get('code_group_id'):
                        from .models import CommonCodeItem
                        item['choice_options'] = [dict(value=code.code,label=code.label) for code in CommonCodeItem.objects.filter(organization=actor.organization,group_id=field['code_group_id'],group__active=True,active=True)]
                    else:
                        item['choice_options'] = [dict(value=value,label=value) for value in field['options']]
                if field['type'] == 'reference':
                    item['multiple'] = multiple(field)
                    choices = __import__('desk.entity_service',fromlist=['records_query']).records_query(actor).filter(
                        organization=actor.organization, entity_id=field['target_entity_id']).select_related('schema_version').order_by('-created_at')[:100]
                    item['reference_choices'] = [
                        {'id':record.id, 'label':next((str(value)[:100] for value in record.values.values()
                                                      if isinstance(value, str) and value.strip()), str(record.id))}
                        for record in choices]
                schema_fields.append(item)
        records = []
        if entity:
            for record in __import__('desk.entity_service',fromlist=['records_query']).records_query(actor).filter(organization=actor.organization, entity=entity).select_related('schema_version').order_by('-created_at','-id')[:20]:
                lines = []
                for field in record.schema_version.fields:
                    value = record.values.get(field['key'])
                    if field['type'] == 'reference' and isinstance(value, list):
                        related = __import__('desk.entity_service',fromlist=['records_query']).records_query(actor).filter(id__in=value, organization=actor.organization,
                                                              entity_id=field['target_entity_id'])
                        labels = {str(item.id): next((str(v) for v in item.values.values() if isinstance(v, str) and v.strip()), str(item.id)) for item in related}
                        value = ', '.join(labels.get(item, item) for item in value)
                    elif field['type'] == 'reference' and value:
                        related = __import__('desk.entity_service',fromlist=['records_query']).records_query(actor).filter(id=value, organization=actor.organization,
                            entity_id=field['target_entity_id']).first()
                        if related:
                            value = next((str(v) for v in related.values.values()
                                          if isinstance(v, str) and v.strip()), str(related.id))
                    elif field['type']=='choice' and field.get('code_group_id') and value:
                        from .models import CommonCodeItem
                        label = CommonCodeItem.objects.filter(organization=actor.organization,group_id=field['code_group_id'],code=value).first()
                        value = label.label if label else value
                    elif type(value) is bool:
                        value = '예' if value else '아니오'
                    lines.append(field['label'] + ': ' + (str(value) if value is not None else '-'))
                records.append({'id':record.id, 'version':record.schema_version.version,
                                'values':'\n'.join(lines), 'created_at':record.created_at,
                                'created_by':record.created_by.display_name, 'updated_at':record.updated_at,
                                'updated_by':record.updated_by.display_name, 'row_version':record.row_version,
                                'links': [dict(direction='→', field=link.field_key, label=next((str(v)[:100] for v in link.target.values.values() if isinstance(v, str) and v.strip()), str(link.target_id))) for link in record.outgoing_links.select_related('target')]
                                + [dict(direction='←', field=link.field_key, label=next((str(v)[:100] for v in link.source.values.values() if isinstance(v, str) and v.strip()), str(link.source_id))) for link in record.incoming_links.select_related('source')]})
        from .models import CommonCodeGroup
        c.update(code_groups=CommonCodeGroup.objects.filter(organization=actor.organization).order_by('code'),
                 show_editor=bool(entity or request.GET.get('new') == '1'), system_fields=system_fields(),
                 relationships=[{'key':key, 'label':label} for key,label in RELATIONSHIPS.items()],
                 entity=entity, entity_info=entity_data(entity) if entity else None,
                 draft_fields=entity.draft_fields if entity else [], schema=schema,
                 schema_fields=schema_fields, records=records, targets=targets,
                 field_types=[{'key':key,'label':value[0]} for key,value in FIELD_TYPES.items()],
                 entity_list=EntityDefinition.objects.filter(organization=actor.organization).order_by('code')[:100],
                 history=entity.schema_versions.order_by('-version')[:20] if entity else [])
        if entity:
            from .configuration_impact import entity_impact
            c['configuration_impact']=entity_impact(entity)
        return render(request, 'desk/entities.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def console_home(request):
    try:
        c = context(request)
        if not c['can_console']:
            s.fail('FORBIDDEN', '운영 콘솔 접근 권한이 없습니다.', 403)
        from . import environments, launch_checks
        if not environments.ask(c) and s.has_permission(c['actor'], 'config.manage'):
            launch_checks.show_list(request, c)
        return render(request, 'desk/console-home.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def common_code_management(request, id=None):
    from .common_codes import group, data, uses
    from .models import CommonCodeGroup, AuditEvent
    try:
        c = context(request)
        s.require_console(c['actor'])
        value = group(c['actor'], id) if id else None
        c.update(code_groups=CommonCodeGroup.objects.filter(organization=c['org']).order_by('code'),
                 code_group=value, code_data=data(value) if value else None,
                 code_usage=uses(c['actor'], value) if value else [],
                 code_changes=AuditEvent.objects.filter(organization=c['org'],action='COMMON_CODE_CHANGED',entity_id=id).select_related('actor').order_by('-created_at')[:30] if id else [])
        return render(request, 'desk/codes.html', c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)


@login_required
def object_list_page(request,key,code):
    """A designed list (List designer) rendered for the signed-in reader."""
    from . import objects
    from .models import ObjectList
    from .object_lists import run_list
    try:
        c=context(request);actor=c['actor'];spec=objects.spec(key)
        definition=ObjectList.objects.filter(organization=actor.organization,object_key=key,code=code,active=True).first()
        if not definition:s.fail('NOT_FOUND','목록을 찾을 수 없습니다.',404)
        try:page=int(request.GET.get('page','1'))
        except ValueError:page=1
        query=request.GET.get('q','')
        c.update(definition=definition,object_label=spec['label'],result=run_list(actor,definition,query,page),query=query)
        return render(request,'desk/object-list.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)


def object_configuration(request,key=None):
    """Database Configuration console: extension attributes, designer screen and workflow per business object."""
    from . import objects
    from .permissions import require,allowed
    from .models import ObjectAttribute,ObjectScreen,ObjectProcessBinding,ProcessVersion,CommonCodeGroup
    try:
        c=context(request);actor=c['actor'];require(actor,'config.manage')
        org=actor.organization
        screens={row.object_key:row for row in ObjectScreen.objects.filter(organization=org).select_related('version__definition')}
        bindings={row.object_key:row for row in ObjectProcessBinding.objects.filter(organization=org).select_related('version__definition')}
        from . import metadata,statemachine
        rows=[dict(item,screen=screens.get(item['key']),binding=bindings.get(item['key'])) for item in metadata.object_rows(org)]
        from . import physical
        c.update(object_rows=rows,selected_key=key,pending_ddl=physical.pending(org),apply_runs=physical.runs(org,5))
        if key:
            catalog=metadata.get_object(org,key,False)
            spec=objects.spec(key,org)
            c['is_custom']=catalog.kind=='CUSTOM'  # fields come from the entity; workflow, security, lists and screens apply (engine P4)
            c.update(catalog=catalog,catalog_label=metadata.label(catalog),
                     catalog_attributes=[metadata.attribute_data(a) for a in catalog.attributes.select_related('domain')],
                     transitions=[statemachine.data(t) for t in catalog.transitions.all()],
                     status_domain=catalog.attributes.get(key=catalog.status_attribute).domain if catalog.status_attribute else None)
            c['status_values']=list(c['status_domain'].values.filter(system=True)) if c['status_domain'] else []
            from .status_detail import keys as detail_keys,synonyms as detail_synonyms
            c.update(detail_supported=key in detail_keys() and bool(c['status_domain']),system_status_values=[v for v in c['status_values'] if v.active],
                     status_synonyms=detail_synonyms(org,key,active=False) if key in detail_keys() else [])
            if c['is_custom']:  # K3 (ADR-045): operator-defined status attribute and transitions of a custom object
                field=statemachine.status_field(org,key)
                c.update(status_field=field,custom_status_values=statemachine.status_values(org,field) if field else [],
                         status_candidates=[a for a in objects.attributes(org,key) if a.type in ('choice','code')])
            from .stages import switch_state
            c['workflow_switch']=switch_state(org,key)
            published=ProcessVersion.objects.filter(organization=org,definition__active=True,processretirement__isnull=True).select_related('definition').order_by('definition__name','-version')
            edit=request.GET.get('attribute','')
            c.update(object_label=spec['label'],base_fields=objects.base_fields(key),
                attributes=objects.attributes(org,key,False),
                editing=ObjectAttribute.objects.filter(organization=org,object_key=key,key=edit).first() if edit else None,
                attribute_types=sorted(objects.extension_types()),code_groups=CommonCodeGroup.objects.filter(organization=org,active=True).order_by('code'),
                screen_binding=screens.get(key),workflow_binding=bindings.get(key),
                screen_options=[v for v in published if v.definition.kind=='SCREEN'],
                workflow_options=[v for v in published if v.definition.kind=='WORKFLOW' and v.graph.get('object_key')==key and not v.graph.get('stage_only')],
                can_bind_workflow=allowed(actor,'workflow.manage'))
            from .models import ObjectSignature,DataRestriction,ObjectList,ObjectRelationship,ObjectImport
            from .object_security import options as signature_options,KINDS
            from .object_lists import BUILTIN
            from . import condition_form
            c.update(signature_options=signature_options(org,key).items(),signatures=ObjectSignature.objects.filter(organization=org,object_key=key).order_by('option'),
                restriction_kinds=KINDS.items(),restrictions=DataRestriction.objects.filter(organization=org,object_key=key).order_by('code'),
                object_lists=ObjectList.objects.filter(organization=org,object_key=key).order_by('code'),
                relationships=ObjectRelationship.objects.filter(organization=org,object_key=key).order_by('key'),
                builtin_relationships=[dict(name=n,label=v[0],target=v[1],many=v[2]) for n,v in BUILTIN.get(key,{}).items()],
                condition_fields=condition_form.fields(actor,key),starting_columns=condition_form.starting_columns(org,key,spec.get('natural')),
                object_catalogue=objects.catalogue(),natural_key=spec.get('natural') or 'id',
                default_sort=next((k for k in ('created_at','received_at',spec.get('natural')) if k in {f['key'] for f in objects.fields(org,key)}),''),
                imports=ObjectImport.objects.filter(organization=org,object_key=key).select_related('actor').order_by('-created_at')[:10])
            if c['editing']:
                import json
                c['editing_options']=json.dumps({k:v for k,v in c['editing'].options.items() if k!='code_group_id'},ensure_ascii=False)
        return render(request,'desk/object-configuration.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)


@login_required
def condition_library(request,code=None):
    """Conditional Expression Manager: reusable JSON expressions with usage listing and preview."""
    import json
    from . import conditions,objects
    from .permissions import require
    from .models import ConditionDefinition
    try:
        c=context(request);actor=c['actor'];require(actor,'config.manage')
        rows=ConditionDefinition.objects.filter(organization=actor.organization).order_by('code')
        selected=rows.filter(code=code).first() if code else None
        if code and not selected and code!='new':return HttpResponse('조건식을 찾을 수 없습니다.',status=404)
        c.update(conditions=rows,condition=selected,creating=code=='new',object_types=objects.catalogue(actor.organization),
                 expression_text=json.dumps(selected.expression,ensure_ascii=False,indent=2) if selected else '{\n  "all": [\n    {"field": "priority", "op": "lte", "value": 2}\n  ]\n}',
                 usages=conditions.usages(actor.organization,selected.code) if selected else [],
                 operators=sorted(conditions.OPS))
        return render(request,'desk/conditions.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)


@login_required
def automation_console(request,tab='escalations'):
    """Communication templates, actions/action groups and escalations (JSON-defined, versioned, audited)."""
    import json
    from . import objects
    from .permissions import require
    from .models import CommTemplate,ActionDefinition,Escalation,EscalationLog
    try:
        c=context(request);actor=c['actor'];require(actor,'config.manage')
        if tab not in ('escalations','actions','templates'):return HttpResponse('탭을 찾을 수 없습니다.',status=404)
        org=actor.organization;code=request.GET.get('code','')
        model={'escalations':Escalation,'actions':ActionDefinition,'templates':CommTemplate}[tab]
        rows=model.objects.filter(organization=org).order_by('code');selected=rows.filter(code=code).first() if code else None
        samples={'escalations':{'condition':{'field':'status','op':'not_in','value':['RESOLVED','CLOSED']},'interval_minutes':15,'points':[{'key':'overdue_4h','elapsed_attribute':'created_at','elapsed_minutes':240,'repeat_minutes':0,'actions':[],'template':'TEMPLATE_CODE'}]},
                 'actions':{'kind':'SET_ATTRIBUTE','params':{'attribute':'escalated','value':True}},
                 'templates':{'subject':'[{{number}}] 처리 지연','body':'{{object_label}} {{title}} 건이 기준 시간을 넘었습니다.\n담당자: {{assignee}}','recipients':[{'kind':'OBJECT_ROLE','role':'assignee'}]}}
        if selected:
            current={'escalations':lambda r:dict(condition=r.definition.get('condition'),interval_minutes=r.interval_minutes,points=r.definition.get('points',[])),
                     'actions':lambda r:dict(kind=r.kind,params=r.params,invocable=r.invocable,dialog=r.dialog),'templates':lambda r:dict(subject=r.subject,body=r.body,recipients=r.recipients)}[tab](selected)
        else:current=samples[tab]
        c.update(automation_tab=tab,automation_url='/console/automation/'+tab,automation_noun={'escalations':'에스컬레이션','actions':'액션','templates':'커뮤니케이션 템플릿'}[tab],automation_rows=rows,automation_selected=selected,object_types=objects.catalogue(actor.organization),
                 automation_json=json.dumps(current,ensure_ascii=False,indent=2),
                 escalation_logs=EscalationLog.objects.filter(escalation=selected).order_by('-fired_at')[:50] if tab=='escalations' and selected else [])
        return render(request,'desk/automation.html',c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message,status=exc.status)
