"""Versioned SLA policies, business clocks and transactional in-app escalation."""
from copy import copy
from datetime import timedelta
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from .business_time import validate_calendar, add_business_microseconds, business_microseconds, CalendarError
from . import tenancy
from .durations import by_calendar
from .tenancy import current, of, own
from .models import (Organization, BusinessCalendar, SLAPolicy, SLAInstance, SLAClockEvent,
                     SLAAlert, Notification, Person, RoleGrant, OutboxEvent)

MINUTE_US = 60_000_000
GOALS = ('RESPONSE','RESOLUTION')

def require_manager(p):
    from . import services as s
    if not s.manager(p):
        s.fail('FORBIDDEN','서비스 관리자 권한이 필요합니다.',403)

def calendar_data(c):
    return {'id':str(c.id),'name':c.name,'timezone':c.timezone,'weekdays':c.weekdays,
            'starts_at':c.starts_at,'ends_at':c.ends_at,'holidays':c.holidays,'holiday_names':c.holiday_names or {}}

def policy_data(p):
    return {'id':str(p.id),'name':p.name,'priority':p.priority,'version':p.version,
            'calendar_id':str(p.calendar_id),'response_minutes':p.response_minutes,
            'resolution_minutes':p.resolution_minutes,'warning_percent':p.warning_percent,
            'pause_on_pending':p.pause_on_pending}

def publish(p,operation,data,request_id):
    from . import services as s
    require_manager(p)
    if operation=='sla_calendar':
        s.check_fields(data,['name','timezone','weekdays','starts_at','ends_at','holidays','holiday_names'],
                       ['name','timezone','weekdays','starts_at','ends_at','holidays'])
        validate_calendar(data)
        names=data.get('holiday_names') or {}
        if not isinstance(names,dict) or not set(names)<=set(data['holidays']) or any(not isinstance(v,str) or not v.strip() or len(v)>40 for v in names.values()):
            s.fail('INVALID_CALENDAR','휴일 이름은 휴일로 넣은 날짜에 40자까지 붙입니다.')
        c=BusinessCalendar.objects.create(organization=p.organization,name=s.text(data,'name',200),
             timezone=data['timezone'],weekdays=sorted(data['weekdays']),starts_at=data['starts_at'],
             ends_at=data['ends_at'],holidays=sorted(data['holidays']),holiday_names={k:names[k].strip() for k in sorted(names)})
        s.record(p,c,'SLA_CALENDAR_PUBLISHED',request_id,after=calendar_data(c))
        return calendar_data(c),201
    s.check_fields(data,['name','calendar_id','priority','response_minutes','resolution_minutes','warning_percent','pause_on_pending'],
                   ['name','calendar_id','priority','response_minutes','resolution_minutes','warning_percent','pause_on_pending'])
    for field,maximum in [('priority',5),('response_minutes',10080),('resolution_minutes',10080),('warning_percent',99)]:
        if type(data[field]) is not int or not 1<=data[field]<=maximum:
            s.fail('INVALID_SLA_POLICY',f'{field} 범위를 확인하십시오.')
    from .itsm_rules import lowest
    if data['priority']>lowest(p.organization,'INCIDENT'):
        s.fail('INVALID_SLA_POLICY',f'우선순위 표에서 쓰지 않는 우선순위입니다: P{data["priority"]}')
    if data['response_minutes']>data['resolution_minutes'] or type(data['pause_on_pending']) is not bool:
        s.fail('INVALID_SLA_POLICY','응답 목표는 해결 목표 이하이고 대기 정지는 boolean이어야 합니다.')
    c=BusinessCalendar.objects.filter(id=s.identifier(data['calendar_id']),organization=p.organization).first()
    if not c:
        s.fail('NOT_FOUND','업무 달력을 찾을 수 없습니다.',404)
    # Reject calendars/policies that cannot produce a deadline within our supported horizon.
    add_business_microseconds(timezone.now(),data['resolution_minutes']*MINUTE_US,calendar_data(c))
    latest=SLAPolicy.objects.filter(organization=p.organization,tenant_id=current(),priority=data['priority']).order_by('-version').first()
    policy=SLAPolicy.objects.create(organization=p.organization,calendar=c,name=s.text(data,'name',200),
            priority=data['priority'],version=(latest.version+1 if latest else 1),
            response_minutes=data['response_minutes'],resolution_minutes=data['resolution_minutes'],
            warning_percent=data['warning_percent'],pause_on_pending=data['pause_on_pending'])
    s.record(p,policy,'SLA_POLICY_PUBLISHED',request_id,after=policy_data(policy))
    return policy_data(policy),201

def budget(instance,goal):
    key='response_minutes' if goal=='RESPONSE' else 'resolution_minutes'
    return instance.snapshot[key]*MINUTE_US

def elapsed(instance,goal):
    return instance.response_elapsed_us if goal=='RESPONSE' else instance.resolution_elapsed_us

def completed(instance,goal):
    return instance.response_completed_at if goal=='RESPONSE' else instance.resolved_at

def due(instance,goal):
    return instance.response_due_at if goal=='RESPONSE' else instance.resolution_due_at

def paused(instance,goal):
    return instance.paused_at is not None and not completed(instance,goal)

def advance(instance,at):
    if at<instance.accounted_at:
        raise CalendarError('이전 처리보다 과거인 시각으로 평가할 수 없습니다.')
    if not instance.paused_at and not (instance.response_completed_at and instance.resolved_at):
        amount=business_microseconds(instance.accounted_at,at,instance.snapshot['calendar'])
        if not instance.response_completed_at:
            instance.response_elapsed_us+=amount
        if not instance.resolved_at:
            instance.resolution_elapsed_us+=amount
    instance.accounted_at=at

def breached(instance,goal,at):
    end=completed(instance,goal)
    if elapsed(instance,goal)>budget(instance,goal):
        return True
    if end:
        return end>due(instance,goal)
    return not paused(instance,goal) and at>due(instance,goal)

def escalation(instance):
    """Minutes between a missed target and the notice to the service managers (workflow setting, ADR-070); 0: at once."""
    from .incident_rules import setting
    return setting(instance.ticket,'INCIDENT','escalate_minutes',0)

def escalates_at(instance,goal):
    minutes=escalation(instance)
    return due(instance,goal)+timedelta(minutes=minutes) if minutes else None

def warning(instance):
    """Share of the target after which people are warned: the operating policy, or the rate of the SLA policy version."""
    from .policies import value
    return value(instance,'sla.warning','percent') or instance.snapshot['warning_percent']

def notify(instance,goal,level):
    alert,created=SLAAlert.objects.get_or_create(organization=instance.organization,instance=instance,goal=goal,level=level)
    if not created:
        return
    t=instance.ticket
    from .permissions import people_with
    managers=set(people_with(instance.organization,'service.manage').values_list('id',flat=True))
    if level=='ESCALATE':
        recipients=managers
    else:
        recipients={t.assignee_id} if t.assignee_id else set()
        # with an escalation period the manager of the group hears first, the service managers only after that period
        leads=set(t.group.membership_set.filter(manager=True).values_list('person_id',flat=True)) if level=='BREACH' and escalation(instance) else set()
        recipients|=leads or managers
        if level=='WARNING' and t.group_id:recipients|=set(t.group.membership_set.values_list('person_id',flat=True))
    from .services import staff
    for p in tenancy.handlers(Person.objects.filter(id__in=recipients,organization=instance.organization,active=True,user__is_active=True),t):
        if staff(p,t):
            Notification.objects.get_or_create(organization=instance.organization,recipient=p,ticket=t,alert=alert)
    OutboxEvent.objects.create(organization=instance.organization,event_type='SLA_'+level,
        entity_id=alert.id,payload={'ticket_id':str(t.id),'goal':goal,'level':level})

def evaluate_instance(instance,at):
    for goal in GOALS:
        if breached(instance,goal,at):
            notify(instance,goal,'BREACH')
            late=escalates_at(instance,goal)
            if late and at>=late and not completed(instance,goal):
                notify(instance,goal,'ESCALATE')
        elif not completed(instance,goal) and not paused(instance,goal) and elapsed(instance,goal)*100>=budget(instance,goal)*warning(instance):
            notify(instance,goal,'WARNING')

def schedule(instance,at):
    fired=set(instance.slaalert_set.values_list('goal','level'))
    candidates=[]
    for goal in GOALS:
        if completed(instance,goal) or paused(instance,goal):
            continue
        if (goal,'BREACH') in fired:
            late=escalates_at(instance,goal)
            if late and (goal,'ESCALATE') not in fired:
                candidates.append(max(at,late))
            continue
        remaining_warning=budget(instance,goal)*warning(instance)//100-elapsed(instance,goal)
        if (goal,'WARNING') not in fired and remaining_warning>0:
            candidates.append(add_business_microseconds(at,remaining_warning,instance.snapshot['calendar']))
        else:
            candidates.append(max(at,due(instance,goal))+timedelta(microseconds=1))
    instance.next_evaluation_at=min(candidates) if candidates else None

def clock_event(instance,kind,at,actor=None):
    SLAClockEvent.objects.create(organization=instance.organization,instance=instance,actor=actor,
        kind=kind,occurred_at=at,detail={'response_elapsed_us':instance.response_elapsed_us,
        'resolution_elapsed_us':instance.resolution_elapsed_us,'paused':instance.paused_at is not None,
        'response_due_at':instance.response_due_at.isoformat(),
        'resolution_due_at':instance.resolution_due_at.isoformat()})

def apply_to_new_ticket(t,actor):
    policy=own(SLAPolicy.objects.filter(organization=t.organization,priority=t.incident.priority),of(t)).select_related('calendar').order_by('-version').first()
    if not policy:
        return
    snapshot={**policy_data(policy),'calendar':calendar_data(policy.calendar)}
    instance=SLAInstance.objects.create(organization=t.organization,ticket=t,policy=policy,snapshot=snapshot,
        accounted_at=t.created_at,response_due_at=add_business_microseconds(t.created_at,policy.response_minutes*MINUTE_US,snapshot['calendar']),
        resolution_due_at=add_business_microseconds(t.created_at,policy.resolution_minutes*MINUTE_US,snapshot['calendar']))
    schedule(instance,t.created_at)
    instance.save()
    clock_event(instance,'APPLIED',t.created_at,actor)

def reprioritize(t,actor,at=None):
    """The priority was settled at receipt or adjusted: the targets of that priority count from the registration. The
    time the clock stood still so far is measured again in the calendar of the new policy."""
    policy=own(SLAPolicy.objects.filter(organization=t.organization,priority=t.incident.priority),of(t)).select_related('calendar').order_by('-version').first()
    instance=SLAInstance.objects.filter(ticket=t).first()
    if not policy or instance and instance.policy_id==policy.id:
        return
    if not instance:
        return apply_to_new_ticket(t,actor)
    at=at or timezone.now()
    advance(instance,at)
    calendar=calendar_data(policy.calendar)
    from .process_marks import stopped_time
    def spent(until):
        return max(0,business_microseconds(t.created_at,until,calendar)-stopped_time(t,calendar,until))
    instance.policy,instance.snapshot=policy,{**policy_data(policy),'calendar':calendar}
    for name,minutes,end in (('response',policy.response_minutes,instance.response_completed_at),('resolution',policy.resolution_minutes,instance.resolved_at)):
        used=spent(end or at)
        setattr(instance,name+'_elapsed_us',used)
        left=minutes*MINUTE_US-used
        setattr(instance,name+'_due_at',add_business_microseconds(end or at,left,calendar) if left>0 else add_business_microseconds(t.created_at,minutes*MINUTE_US,calendar))
    evaluate_instance(instance,at)
    schedule(instance,at)
    instance.save()
    clock_event(instance,'REPRIORITIZED',at,actor)

def transition(t,action,actor,at=None,stops=True):
    """`stops`: whether the reason of a hold (WAIT) stops the clock. A record sent back to its requester always does."""
    instance=SLAInstance.objects.filter(ticket=t).first()
    if not instance:
        return
    at=at or timezone.now()
    advance(instance,at)
    # A late WAIT cannot hide an already missed deadline.
    if action=='WAIT':
        evaluate_instance(instance,at)
    if action=='START' and not instance.response_completed_at:
        instance.response_completed_at=at
    if action=='WAIT' and stops and instance.snapshot['pause_on_pending'] or action=='RETURN':
        instance.paused_at=at
    if action in ('RESUME','REOPEN','RESUBMIT'):
        if action=='REOPEN':
            instance.resolved_at=None
        was_paused=instance.paused_at is not None
        instance.paused_at=None
        if was_paused or action=='REOPEN':
            remaining=budget(instance,'RESOLUTION')-instance.resolution_elapsed_us
            if remaining>0:
                instance.resolution_due_at=add_business_microseconds(at,remaining,instance.snapshot['calendar'])
            left=budget(instance,'RESPONSE')-instance.response_elapsed_us
            if not instance.response_completed_at and left>0:
                instance.response_due_at=add_business_microseconds(at,left,instance.snapshot['calendar'])
    if action=='RESOLVE':
        instance.resolved_at=at
    if action=='CANCEL':  # no target any more; its time stays as it was
        instance.paused_at=at
    evaluate_instance(instance,at)
    schedule(instance,at)
    instance.save()
    clock_event(instance,action,at,actor)

def summary(t,at=None):
    try:
        original=t.sla_instance
    except SLAInstance.DoesNotExist:
        return None
    instance=copy(original)
    at=at or timezone.now()
    advance(instance,max(at,instance.accounted_at))
    result={'policy_id':str(instance.policy_id),'policy_name':instance.snapshot['name'],
            'policy_version':instance.snapshot['version'],'timezone':instance.snapshot['calendar']['timezone']}
    for goal in GOALS:
        done=completed(instance,goal)
        over=breached(instance,goal,at)
        percent=min(100,elapsed(instance,goal)*100//budget(instance,goal))
        state='OVERDUE' if over else 'MET' if done else 'PAUSED' if paused(instance,goal) else 'AT_RISK' if percent>=warning(instance) else 'RUNNING'
        result[goal.lower()]={'state':state,'target_minutes':budget(instance,goal)//MINUTE_US,
            'paused':paused(instance,goal),
            'elapsed_seconds':elapsed(instance,goal)//1_000_000,
            'over_seconds':max(0,elapsed(instance,goal)-budget(instance,goal))//1_000_000,
            'target_text':by_calendar(budget(instance,goal)//MINUTE_US,instance.snapshot['calendar']),
            'remaining_text':by_calendar(max(0,budget(instance,goal)-elapsed(instance,goal))//MINUTE_US,instance.snapshot['calendar']),
            'over_text':by_calendar(max(0,elapsed(instance,goal)-budget(instance,goal))//MINUTE_US,instance.snapshot['calendar']),
            'remaining_seconds':max(0,budget(instance,goal)-elapsed(instance,goal))//1_000_000,
            'percent':percent,'due_at':None if paused(instance,goal) else due(instance,goal).isoformat(),
            'completed_at':done.isoformat() if done else None}
    return result

GOAL_STATES={'RUNNING':'남음','AT_RISK':'임박','OVERDUE':'초과','PAUSED':'멈춤','MET':'준수'}

def goal_text(goal):
    """임박 · 25분 남음 · 기한 2026-12-28 21:30: how a target stands, how long is left and until when (ADR-095)."""
    from .templatetags.desk_tags import local_time
    state=goal['state']
    left='' if goal['completed_at'] else f"{goal['over_text']} 초과" if state=='OVERDUE' else f"{goal['remaining_text']} 남음"
    due=f"기한 {local_time(goal['due_at'])}" if goal['due_at'] and not goal['completed_at'] else ''
    return ' · '.join(x for x in ('' if state in ('RUNNING','OVERDUE') and left else GOAL_STATES[state],left,due) if x)

def evaluate_due(at=None,limit=500):
    at=at or timezone.now()
    candidates=list(SLAInstance.objects.filter(next_evaluation_at__lte=at,organization__active=True)
          .order_by('next_evaluation_at').values_list('id','organization_id')[:limit])
    count=0
    for ident,org_id in candidates:
        with transaction.atomic():
            org=Organization.objects.select_for_update().get(id=org_id)
            if not org.active:
                continue
            instance=SLAInstance.objects.select_for_update().select_related('ticket').get(id=ident)
            if not instance.next_evaluation_at or instance.next_evaluation_at>at:
                continue
            # A transition may have committed after the scheduler captured its timestamp.
            moment=max(at,instance.accounted_at)
            advance(instance,moment)
            evaluate_instance(instance,moment)
            schedule(instance,moment)
            instance.save()
            count+=1
    return count

def visible_notifications(p):
    from . import services as s
    from .catalog import request_query
    tickets=Q(ticket__requested_by=p) | (Q(ticket__group_id__in=s.group_ids(p)) if s.receives_new(p) else Q(ticket__group_id__in=s.group_ids(p)) & ~Q(ticket__status='NEW'))
    from .secret_incidents import member
    qs=Notification.objects.filter(organization=p.organization,recipient=p)
    if not member(p):qs=qs.exclude(Q(ticket__secret__isnull=False) & ~Q(ticket__requested_by=p))
    # TEMPLATE notifications were addressed to this recipient by an operator-configured rule; the
    # message itself only carries what the template rendered, and the link still checks visibility.
    # CONTRACT_EXPIRY notices stay visible only while the recipient still holds procurement.manage.
    contract=Q(kind='CONTRACT_EXPIRY') if s.has_permission(p,'procurement.manage') else Q(pk__in=[])
    # REPORT_READY notices: the link re-checks report access; the body only names the report and row count.
    # INCIDENT_BROADCAST notices are announcements staff addressed to the recipient on purpose (ADR-020).
    # SLM_ALERT notices (ADR-032) are for service managers only and fall out of view when the role is lost.
    if s.manager(p):
        from .slm import query as slm_query
        qs=qs.exclude(Q(kind='SLM_ALERT') & ~Q(object_id__in=slm_query(p).values('id')))  # contract hidden from this manager now
        return qs.exclude(kind='CONTRACT_EXPIRY') if not s.has_permission(p,'procurement.manage') else qs
    return qs.filter(Q(kind__in=['TEMPLATE','REPORT_READY','INCIDENT_BROADCAST','WORK_ASSIGNED','RECORD_NOTICE'])|contract|(Q(ticket__type='INCIDENT') & tickets)|Q(ticket_id__in=request_query(p).values('id')))

def notification_data(n):
    labels={'APPROVAL_REQUESTED':'승인 요청','APPROVAL_DECIDED':'승인 결과','REQUEST_READY':'처리 대기',
            'REQUEST_FULFILLED':'서비스 처리 완료','REQUEST_CANCELLED':'요청 취소'}
    if n.kind in ('TEMPLATE','CONTRACT_EXPIRY','REPORT_READY','INCIDENT_BROADCAST','WORK_ASSIGNED','RECORD_NOTICE','SLM_ALERT'):
        return {'id':str(n.id),'ticket_id':str(n.ticket_id) if n.ticket_id else None,'ticket_title':n.subject,'kind':n.kind,'label':{'CONTRACT_EXPIRY':'계약 만료 예정','REPORT_READY':'보고서 준비','INCIDENT_BROADCAST':'장애 전파','WORK_ASSIGNED':'업무 배정','RECORD_NOTICE':'처리 안내','SLM_ALERT':'SLA KPI 경보'}.get(n.kind,n.subject),
                'ticket_url':n.link,'goal':'TEMPLATE','level':'INFO','body':n.body,'created_at':n.created_at.isoformat(),'read_at':n.read_at.isoformat() if n.read_at else None}
    from .secret_incidents import title
    sla=n.kind=='SLA'
    label=(('응답' if n.alert.goal=='RESPONSE' else '해결')+' · '+{'BREACH':'기한 초과','ESCALATE':'기한 초과 지속'}.get(n.alert.level,'기한 임박')) if sla else labels[n.kind]
    return {'id':str(n.id),'ticket_id':str(n.ticket_id),'ticket_title':title(n.ticket),
            'kind':n.kind,'label':label,'ticket_url':('/work/incidents/' if sla else '/portal/requests/')+str(n.ticket_id),
            'goal':n.alert.goal if sla else 'REQUEST','level':n.alert.level if sla else 'INFO','created_at':n.created_at.isoformat(),
            'read_at':n.read_at.isoformat() if n.read_at else None}
