from types import SimpleNamespace
from django.contrib.auth.decorators import login_required
from django.db.models import Count
from django.shortcuts import render
from django.http import HttpResponse,JsonResponse
from . import lookups, services as s
from .views import context
from .permissions import BUILTIN,allowed,require
from .models import (Department,Group,Membership,GroupDepartment,RoleDefinition,RoleGrant,CustomRoleGrant,ScopedRoleGrant,RoleMenuPolicy,AuditEvent,PrivacyAccessEvent)
from .access_graph import departments_tree,role_rows,effective_groups
from .menu_access import MENUS,role_menus
from .organization_management import preview,department


def catalog(actor):
    from .templatetags.desk_tags import role_label
    return [dict(key=key,name='기본 사용자' if key=='EVERYONE' else role_label(key),system=True) for key in BUILTIN]+[dict(key=str(role.id),name=role.name,system=False) for role in RoleDefinition.objects.filter(organization=actor.organization,active=True).order_by('name')]


GROUP_ACTIONS={'GROUP_DEFINED':'기본정보 저장','GROUP_ACTIVATED':'활성화','GROUP_DEACTIVATED':'비활성화','GROUP_TRIAGE_SET':'기본 접수 그룹 지정','GROUP_SECURITY_SET':'보안 그룹 지정','GROUP_SECURITY_CLEARED':'보안 그룹 해제','MEMBERSHIP_CHANGED':'담당자 변경'}


def group_screen(actor,selected):
    """Everything the group tab shows (ADR-069): the list, or one group with its role, members, work and settings."""
    from . import work_groups as wg
    from .identity_management import group
    from .itsm_flow import LABELS,RECEIVING
    from .stage_actions import CODES
    from .models import ProcessDefinition
    org=actor.organization
    roles=[r for r in catalog(actor) if r['key'] not in wg.UNGROUPABLE]
    names={r['key']:r['name'] for r in roles}
    c=dict(group_roles=roles,new_group=selected=='new')
    if selected and selected!='new':
        value=group(actor,selected);keys=wg.role_keys(value)
        links=GroupDepartment.objects.filter(group=value,organization=org)
        members=list(Membership.objects.filter(group=value).select_related('person__profile','person__user').order_by('person__profile__full_name'))
        from .admin_access import added
        for m in members:m.automatic=(m.person_id,m.group_id) in added(value.organization)[2]
        inside={m.person_id for m in members}
        counts=wg.open_counts(value)
        tickets=value.ticket_set.exclude(status__in=['CLOSED','REJECTED','CANCELLED','TRANSFERRED'])
        c.update(selected_group=value,group_role_key=keys[0] if len(keys)==1 else '',group_role_names=[names.get(k,k) for k in keys],members=members,
            candidates_url='/api/v1/lookups?token='+lookups.token(actor,'person',not_in_group=str(value.id)),
            linked_departments=links.select_related('department'),selected_departments=set(str(x) for x in links.values_list('department_id',flat=True)),include_children=links.filter(include_children=True).exists(),
            selected_people=set(str(x) for x in inside),open_counts=counts,open_count=sum(n for _,n in counts),
            open_tickets=(tickets if s.manager(actor) else tickets.filter(group_id__in=s.group_ids(actor))).order_by('-created_at')[:30],
            group_blocked=wg.blocked(value),group_references=wg.references(value),successors=wg.successors(value),
            group_changes=[dict(at=e.created_at,actor=e.actor.display_name,label=GROUP_ACTIONS.get(e.action,e.action),reason=e.after_data.get('reason','')) for e in
                AuditEvent.objects.filter(organization=org,entity_id=value.id).select_related('actor__profile').order_by('-created_at')[:30]])
        return c
    rows=list(Group.objects.filter(organization=org,deleted_at__isnull=True).order_by('-active','name'))
    held={}
    for group_id,key in ScopedRoleGrant.objects.filter(organization=org,group__isnull=False).values_list('group_id','role_key'):held.setdefault(group_id,[]).append(names.get(key,key))
    people=dict(Membership.objects.filter(organization=org).values('group').annotate(n=Count('id')).values_list('group','n'))
    work={}
    for _,found in wg._open(org):
        for group_id,n in found.order_by().values('group').annotate(n=Count('id')).values_list('group','n'):work[group_id]=work.get(group_id,0)+n
    definitions={d.code:d.id for d in ProcessDefinition.objects.filter(organization=org,code__in=CODES.values())}
    c.update(group_list=[dict(group=g,roles=held.get(g.id,[]),members=people.get(g.id,0),open=work.get(g.id,0)) for g in rows],
        assign_modes=[dict(label=LABELS[key],mode=wg.MODES[wg.mode(org,key)],help=wg.MODE_HELP[wg.mode(org,key)],definition=definitions.get(CODES[key])) for key in RECEIVING])
    return c


@login_required
def access(request,tab=None,selected=None):
    try:
        c=context(request);actor=c['actor'];require(actor,'iam.manage')
        tab=tab or request.GET.get('tab','roles')
        labels=[('roles','역할'),('bulk','일괄 배정'),('groups','그룹'),('menus','메뉴·운영콘솔 권한'),('departments','부서 관리'),('history','변경 이력')]
        if tab not in dict(labels):s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
        from .identity_views import tabs
        c.update(**tabs('/console/access',tab,labels),org_version=actor.organization.access_version,
            access_roles=catalog(actor),departments=departments_tree(actor.organization))
        selected=selected or request.GET.get('selected','')
        if tab in ('roles','menus'):
            key=selected or c['access_roles'][0]['key'];row=next((r for r in c['access_roles'] if r['key']==key),None)
            if not row:s.fail('NOT_FOUND','역할을 찾을 수 없습니다.',404)
            c['selected_role']=row
            if tab=='roles':
                if key!='EVERYONE':
                    from . import role_members
                    if request.GET.get('format')=='xlsx':
                        response=HttpResponse(role_members.workbook(actor,key,request.GET,request),content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
                        response['Content-Disposition']=f'attachment; filename="role-{key}.xlsx"';return response
                    c.update(role_members.screen(actor,key,request.GET),can_open_users=allowed(actor,'users.manage'))
                return render(request,'desk/organization-access.html',c)
            keys,button=role_menus(actor.organization,key)
            from .data_access import SUPPORTED,SCOPES
            from .models import RoleDataPolicy
            rules={r.menu_key:r for r in RoleDataPolicy.objects.filter(organization=actor.organization,role_key=key)}
            c.update(menu_options=[dict(key=k,label=v[0],checked=k in keys,scoped=k in SUPPORTED,read_scope=rules[k].read_scope if k in rules else 'LEGACY',write_scope=rules[k].write_scope if k in rules else 'LEGACY') for k,v in MENUS.items()],scope_options=SCOPES.items(),console_button=button)
        elif tab=='groups':c.update(group_screen(actor,selected))
        elif tab=='departments':
            dep=department(actor,selected) if selected and selected!='new' else None
            c.update(selected_department=dep,new_department=selected=='new')
            if dep:
                from .identity_views import paged
                from .role_members import people
                proxy=SimpleNamespace(id=None,department_id=dep.id,organization=actor.organization,organization_id=actor.organization_id)
                c.update(department_roles=[r for r in role_rows(proxy) if r['key']!='EVERYONE'],department_groups=list(effective_groups(proxy).values()),department_people=paged(request,lookups.words(people(actor.organization).filter(department=dep),request.GET.get('people_q'),'profile__full_name','user__username'),'people_page'),people_q=request.GET.get('people_q','')[:150])
        elif tab=='bulk':
            from .role_members import MAX_ROWS
            c['max_rows']=MAX_ROWS
        else:
            from .role_members import LABELS,describe
            c['organization_history']=[dict(at=e.created_at,actor=e.actor.display_name,label=LABELS.get(e.action,e.action),detail=describe(e),reason=e.after_data.get('reason','')) for e in
                AuditEvent.objects.filter(organization=actor.organization,action__startswith='ORGANIZATION_').select_related('actor__profile').order_by('-created_at')[:100]]
        return render(request,'desk/organization-access.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)


@login_required
def copy_preview(request):
    from .api import error
    try:
        if request.method!='GET':s.fail('METHOD_NOT_ALLOWED','조회 요청만 허용됩니다.',405)
        actor=s.actor_for(request.user)
        data=preview(actor,request.GET.get('kind'),request.GET.get('id'))
        response=JsonResponse(data);response['Cache-Control']='no-store, private';return response
    except s.BusinessError as exc:return error(request,exc.code,exc.message,exc.status)


@login_required
def my_profile(request):
    from .privacy import mask
    actor=s.actor_for(request.user)
    PrivacyAccessEvent.objects.create(organization=actor.organization,actor=actor,subject=actor,action='SELF_VIEW',request_id=request.request_id)
    from .delegations import badge,stand_in_for
    from .phone_numbers import own_allowed
    response=JsonResponse(dict(away=badge(actor),stands_in=[f"{x['name']} ({x['scope']})" for x in stand_in_for(actor)],name=actor.display_name,username=actor.user.username,department=actor.department.name if actor.department_id else '미지정',email=mask(actor.profile.email),mobile_phone=mask(actor.profile.mobile_phone),office_phone=mask(actor.profile.office_phone),own_contacts=own_allowed(actor.organization),roles=role_rows(actor),groups=[dict(name=g['group'].name,paths=g['paths']) for g in effective_groups(actor).values()]))
    response['Cache-Control']='no-store, private';return response
