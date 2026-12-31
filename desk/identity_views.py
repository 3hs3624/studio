from types import SimpleNamespace
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render
from . import lookups, services as s
from .views import context
from .permissions import allowed,require,PERMISSIONS,BUILTIN
from .identity_management import person,role,group
from .privacy import mask
from .security_policy import FIELDS,LABELS,policy,state
from .models import (Person,Group,RoleGrant,RoleDefinition,CustomRoleGrant,Membership,PrivacyAccessEvent,AuditEvent,LoginSession,SecurityPolicy,SecurityEvent,UserProfile,Department)


def tabs(base,selected,values):
    return dict(active_tab=selected,tabs=[dict(key=key,label=label,url=base+'?tab='+key) for key,label in values])


def paged(request,rows,name,size=50):
    """One page of a list for desk/pages.html, which keeps the other conditions of the address."""
    from django.core.paginator import Paginator
    page=Paginator(rows,size).get_page(request.GET.get(name))
    rest=request.GET.copy();rest.pop(name,None)
    page.name,page.rest=name,rest.urlencode()
    return page


@login_required
def users(request,id=None):
    try:
        c=context(request);actor=c['actor'];require(actor,'users.manage')
        selected=person(actor,id) if id and id!='new' else None
        query=Person.objects.filter(organization=actor.organization).select_related('user','profile','department').order_by('profile__full_name','user__username','id')
        text=request.GET.get('q','')[:150]
        if text:query=lookups.words(query,text,'profile__full_name','user__username','department__name')
        status=request.GET.get('status','')
        if status in ('active','inactive'):query=query.filter(active=status=='active')
        if request.GET.get('department'):query=query.filter(department_id=s.identifier(request.GET['department']))
        if request.GET.get('group'):
            query=query.filter(lookups.members(actor.organization,s.identifier(request.GET['group'])))
        if request.GET.get('role'):
            value=request.GET['role']
            from .role_members import Holders,role_names
            if value not in BUILTIN:s.identifier(value)
            if value not in role_names(actor.organization):query=query.none()
            elif value!='EVERYONE':query=query.filter(id__in=Holders(actor.organization,value).people().order_by().values('id'))
        roles=[dict(code=code,name=code) for code in BUILTIN]+[dict(code=str(r.id),name=r.name) for r in RoleDefinition.objects.filter(organization=actor.organization,active=True)]
        from .access_graph import departments_tree,role_rows,effective_groups
        c.update(departments=departments_tree(actor.organization),copy_people=lookups.options(actor,'person',stopped=True) if id=='new' else (),effective_roles=role_rows(selected) if selected else [],effective_groups=list(effective_groups(selected).values()) if selected else [])
        c.update(selected_user=selected,new_user=id=='new',user_page=paged(request,query,'user_page'),chosen={k:request.GET.get(k,'') for k in ('department','group','role')},groups=Group.objects.filter(organization=actor.organization,deleted_at__isnull=True),role_options=roles,q=text,status=status)
        if selected:
            tab=request.GET.get('tab','profile')
            if tab not in ('profile','roles','security','handover','delegation','sessions','history'):s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
            reveal=request.GET.get('reveal')=='1'
            PrivacyAccessEvent.objects.create(organization=actor.organization,actor=actor,subject=selected,
                action='VIEW_REVEALED' if reveal else 'VIEW_MASKED',request_id=request.request_id)
            profile=selected.profile
            c.update(**tabs('/console/users/'+str(selected.id),tab,[('profile','기본정보'),('roles','보유 역할'),('security','인증·보안'),('handover','인계'),('delegation','대결'),('sessions','세션'),('history','변경 이력')]),
                reveal=reveal,profile=profile,masked_email=mask(profile.email),masked_mobile=mask(profile.mobile_phone),masked_office=mask(profile.office_phone),masked_employee=mask(profile.employee_id),
                credential=state(selected),user_sessions=LoginSession.objects.filter(person=selected).order_by('-started_at')[:30],
                assigned_roles=RoleGrant.objects.filter(person=selected),custom_roles=CustomRoleGrant.objects.filter(person=selected,active=True).select_related('role'),
                user_groups=Membership.objects.filter(person=selected).select_related('group'),
                user_changes=profile_changes(AuditEvent.objects.filter(organization=actor.organization,entity_id=selected.id).select_related('actor').order_by('-created_at')[:50]),
                privacy_events=PrivacyAccessEvent.objects.filter(subject=selected,organization=actor.organization).select_related('actor').order_by('-created_at')[:30])
            if tab=='roles':
                from .role_members import person_screen
                c.update(person_screen(actor,selected),org_version=actor.organization.access_version,can_assign_roles=allowed(actor,'iam.manage'))
            if tab=='delegation':
                from .delegations import window
                c.update(window(selected,by=actor))
            if tab=='handover':
                from .handover import holds
                c.update(holds=holds(selected),successors=lookups.options(actor,'person',exclude=str(selected.id)))
        else:
            PrivacyAccessEvent.objects.create(organization=actor.organization,actor=actor,subject=actor,action='LIST_MASKED',request_id=request.request_id)
        return render(request,'desk/users.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)


def profile_changes(events):
    """Which fields of the person were changed, in the words of the screen; the values are never kept."""
    from .phone_numbers import LABELS
    events=list(events)
    for event in events:
        if event.action in ('USER_PROFILE_CHANGED','OWN_CONTACTS_CHANGED'):event.profile_labels=', '.join(LABELS.get(x,x) for x in event.after_data.get('profile_fields') or [])
    return events


@login_required
def roles(request,id=None):
    try:
        c=context(request);actor=c['actor'];require(actor,'iam.manage')
        selected=None;system=False
        if id and id!='new':
            system=id in BUILTIN
            selected=SimpleNamespace(id=id,code=id,name=id,permissions=sorted(BUILTIN[id]),system=True,active=True,row_version=1) if system else role(actor,id)
        catalog=[dict(id=code,code=code,name=code,system=True,active=True) for code in BUILTIN]
        catalog+=list(RoleDefinition.objects.filter(organization=actor.organization).order_by('code'))
        permissions=[dict(key=key,label=value[0],scope=value[1],checked=bool(selected and key in selected.permissions)) for key,value in PERMISSIONS.items()]
        c.update(role_list=catalog,selected_role=selected,new_role=id=='new',permissions=permissions,system_role=system,
            )
        if selected:
            if id!='EVERYONE':
                from .role_members import Holders
                c['holder_count']=Holders(actor.organization,str(selected.id)).people().count()
            c['role_changes']=AuditEvent.objects.filter(organization=actor.organization,entity_id=selected.id).select_related('actor').order_by('-created_at')[:30] if not system else []
        return render(request,'desk/roles.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)


@login_required
def groups(request,id=None):
    """/console/groups is the group tab of the organization screen."""
    from .organization_views import access
    return access(request,'groups',id)


@login_required
def security_policies(request,category=None):
    try:
        c=context(request);actor=c['actor'];require(actor,'security.manage')
        if category and category not in FIELDS:s.fail('NOT_FOUND','정책을 찾을 수 없습니다.',404)
        rows=[]
        for key,label in LABELS.items():
            saved=SecurityPolicy.objects.filter(organization=actor.organization,category=key).select_related('applied_by').first()
            rows.append(dict(key=key,label=label,saved=saved))
        c.update(policy_list=rows,category=category,policy_label=LABELS.get(category))
        if category:
            saved=SecurityPolicy.objects.filter(organization=actor.organization,category=category).first()
            current=policy(actor.organization,category)
            tab=request.GET.get('tab','settings')
            if tab not in ('settings','targets','history','checks'):s.fail('NOT_FOUND','탭을 찾을 수 없습니다.',404)
            c.update(**tabs('/console/security/'+category,tab,[('settings','설정'),('targets','적용 대상'),('history','변경 이력'),('checks','점검 결과')]))
            c.update(policy_version=saved.row_version if saved else 0,
                policy_fields=[dict(key=key,label=meta[3],value=current[key],kind='boolean' if isinstance(meta[0],bool) else 'integer' if isinstance(meta[0],int) else 'string',minimum=meta[1],maximum=meta[2]) for key,meta in FIELDS[category].items()],
                policy_changes=AuditEvent.objects.filter(organization=actor.organization,action='SECURITY_POLICY_APPLIED',entity_id=saved.id).select_related('actor').order_by('-created_at')[:30] if saved else [],
                policy_targets=Person.objects.filter(organization=actor.organization).count(),
                minimum_retention=policy(actor.organization,'audit')['minimum_retention_days'],
                security_events=SecurityEvent.objects.filter(organization=actor.organization).select_related('person').order_by('-created_at')[:50])
        return render(request,'desk/security-policies.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)


@login_required
def privacy_access(request):
    """개인정보 접속기록: list, CSV export and monthly review record (ADR-049)."""
    from django.http import HttpResponseRedirect
    from urllib.parse import urlencode
    from . import downloads, privacy_log
    try:
        c=context(request);actor=c['actor'];require(actor,privacy_log.PERMISSION)
        f=privacy_log.filters(actor,request.POST if request.method=='POST' else request.GET)
        params={'from':f['from'].isoformat(),'to':f['to'].isoformat(),'user':f['user'],'subject':f['subject'],'action':f['action']}
        if request.method=='POST':
            privacy_log.record_review(actor,f,request.POST.get('note',''),request.request_id)
            return HttpResponseRedirect('/console/privacy-access?'+urlencode({**params,'reviewed':'1'}))
        if request.GET.get('format')=='csv':
            response=HttpResponse(privacy_log.export_csv(actor,f,request.request_id,request),content_type='text/csv; charset=utf-8')
            response['Content-Disposition']=f'attachment; filename="privacy-access-{f["from"]:%Y%m%d}-{f["to"]:%Y%m%d}.csv"'
            return response
        rows=privacy_log.query(actor,f)
        c.update(filters=params,events=[privacy_log.row(e) for e in rows[:privacy_log.PAGE]],total=rows.count(),page_size=privacy_log.PAGE,
                 summary=privacy_log.review_summary(actor,f),reviews=privacy_log.reviews(actor),action_options=sorted(privacy_log.LABELS.items()),
                 downloads=downloads.query(actor.organization,*privacy_log.period(f),f['user'])[:privacy_log.PAGE],retention=policy(actor.organization,'audit')['access_log_retention_days'],csv_query=urlencode({**params,'format':'csv'}),
                 reviewed=request.GET.get('reviewed')=='1')
        return render(request,'desk/privacy-access.html',c)
    except s.BusinessError as exc:return HttpResponse(exc.message,status=exc.status)
