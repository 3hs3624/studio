"""The policies operators change on [정책 설정] and the principles they only see there (ADR-071).

A policy: no (item number of the process standard), area, label, control (NOW | REVIEW), effect (when a new value starts to
count, as the screen writes it), note, fields, and
- process: the values are workflow stage settings of this process, which stay the value until a version exists,
- at: record -> when it entered the stage the policy is about; without it a new value counts at once for every record,
- count: organization -> records the policy is about now,
- replay: (organization, values, since) -> what the new values would have done in the last 30 days,
- check: values -> why they do not fit together,
- ready: (organization, values) -> what has to be set up before the values can come into force,
- applied: (organization, now) -> run when a version comes into force,
- shared: one value for all customers,
- environment: chosen in every installation, so configuration packages leave it out,
- range: what the list says about the possible values when the fields say too much,
- owner: the permission of the people who hear about a new value (standard: service.manage).

A field: label and options (one; `apart`: those that need an approved 표준 예외), choices (several; `gone`: earlier ones that stored values and packages may still name), text (the longest length), or min, max and unit; help; default is the value without a version or a workflow setting
(it may lie outside the range: such a value stays in force until somebody saves the policy again).
"""
from django.db.models import Count, F, OuterRef, Subquery

from . import identity_check
from .catalog_rules import CATEGORIES
from .models import (Asset, AssetCustody, CabMember, PreApprovedChange, CatalogProposal, Group, MajorIncident, SecurityIncident, ChangeRequest, ChangeWorkOrder, Delegation, Incident, KnowledgeArticle, Problem, RequestSurvey, SLAInstance, ConfigurationItem, ReconciliationConflict, ReconciliationRun,
                     SlaEvaluation, StandardException, StatusHistory, ChangeHistory, Ticket, IncidentParent, ProxyRegistration, RecordCorrection, RecordHold, RecordReturn)

SWITCH = {'ON': '사용', 'OFF': '사용 안 함'}
LIVE = ('NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING')
CHANGES = ('DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING')


def _switch(label='사용 여부'): return dict(label=label, options=SWITCH, default='ON')
def _number(label, low, high, default, unit): return dict(label=label, min=low, max=high, default=default, unit=unit)


def _second_approver(organization):
    from .permissions import people_with
    return None if len(people_with(organization, 'policy.approve')) else '설정 변경을 승인할 사람이 없습니다. 역할 "정책 승인자"를 먼저 지정하십시오.'


def _scoped_only(organization):
    """[(role, people)]: who holds a role only through a group or a department."""
    from .models import ScopedRoleGrant
    from .role_members import Holders, role_names
    names, out = role_names(organization), []
    for key in ScopedRoleGrant.objects.filter(organization=organization).values_list('role_key', flat=True).distinct():
        holders = Holders(organization, key, every=True)
        ids = set(holders.people().order_by().values_list('id', flat=True)) - set(holders.people('direct').order_by().values_list('id', flat=True))
        if ids: out.append((names.get(key, key), ids))
    return out


def replay_role_scope(organization, given, since):
    found = _scoped_only(organization)
    if not found: return '그룹이나 부서로 역할을 받은 사람이 없습니다.'
    people = len(set().union(*(ids for _, ids in found)))
    return f'그룹이나 부서로만 역할을 받은 사람은 {people}명입니다' + ('. 이 사람들의 역할이 없어집니다: ' if given['scope'] == 'PERSON' else ': ') + ', '.join(f'{name} {len(ids)}명' for name, ids in sorted(found)) + '.'


def role_scope_ready(organization, given):
    """Real people have to be left for the duties nobody else can take over."""
    if given['scope'] != 'PERSON': return None
    from .models import Person, RoleGrant
    left = Person.objects.filter(organization=organization, active=True, user__is_active=True, id__in=RoleGrant.objects.filter(organization=organization, role__in=('ORG_ADMIN', 'POLICY_APPROVER')).values('person_id'))
    return None if left.exists() else '사용자에게 직접 준 시스템 관리자나 정책 승인자가 없어 바꿀 수 없습니다.'


def replay_retention(organization, given, since):
    from .retention import expired_count
    if given['use'] != 'ON': return '파기하지 않습니다.'
    return f"지금 기준으로 보관 기간이 지난 건은 {expired_count(organization, given['years'])}건입니다."


# ---------------------------------------------------------------- when a record entered the stage

def registered(obj): return obj.created_at


def _entered(t, status):
    return StatusHistory.objects.filter(ticket=t, to_status=status).order_by('-created_at').values_list('created_at', flat=True).first() if t.status == status else None


def answered_from(t): return _entered(t, 'FULFILLED')


def ended(t): return _entered(t, 'CLOSED')


def reopened_at(t):
    from .record_rules import last_reopened
    return last_reopened(t)


def declared_at(t):
    """A major incident keeps the values of the moment it was declared."""
    return MajorIncident.objects.filter(ticket=t).values_list('created_at', flat=True).first()


def observed_from(pr):
    if pr.status != 'RESOLVED': return None
    return ChangeHistory.objects.filter(organization_id=pr.organization_id, object_key='PROBLEM', object_id=pr.id, to_status='RESOLVED').order_by('-created_at').values_list('created_at', flat=True).first()


# ---------------------------------------------------------------- what a value is about

def _incidents(o, *statuses): return Ticket.objects.filter(organization=o, type='INCIDENT', status__in=statuses or LIVE)
def _requests(o, *statuses): return Ticket.objects.filter(organization=o, type='SERVICE_REQUEST', status__in=statuses)
def _changes(o): return ChangeRequest.objects.filter(organization=o, status__in=CHANGES)
def _orders(o): return ChangeWorkOrder.objects.filter(organization=o, status__in=('OPEN', 'IN_PROGRESS'))
def _clocks(o): return SLAInstance.objects.filter(organization=o, resolved_at__isnull=True)


def _gaps(model, first, then, **where):
    """Time between the last move to `first` and each later move of the same record to `then`."""
    before = model.objects.filter(**where, to_status=first[1], **{first[0]: OuterRef(first[0])}, created_at__lt=OuterRef('created_at')).order_by('-created_at')
    return model.objects.filter(**where, **then).annotate(gap=F('created_at') - Subquery(before.values('created_at')[:1]))


def _days(row): return row.gap.total_seconds() / 86400 if row.gap is not None else None


def _waiting_approvals(o): return _requests(o, 'PENDING_APPROVAL').count() + ChangeRequest.objects.filter(organization=o, status='APPROVAL').count()


def replay_rework(o, given, since):
    rows = StatusHistory.objects.filter(organization=o, created_at__gte=since, from_status__in=('FULFILLED', 'RESOLVED', 'CLOSED'), to_status='IN_PROGRESS').values('ticket').annotate(n=Count('id'))
    return f"재처리한 건 {len(rows)}건 가운데 알림 {sum(1 for r in rows if given['notice_from'] and r['n'] >= given['notice_from'])}건, 원인 입력 {sum(1 for r in rows if given['cause_from'] and r['n'] >= given['cause_from'])}건이 대상입니다."


def replay_survey(o, given, since):
    rows = [_days(r) for r in _gaps(StatusHistory, ('ticket', 'FULFILLED'), dict(from_status='FULFILLED', created_at__gte=since), organization=o)]
    late = sum(1 for d in rows if d is not None and given['survey_days'] and d > given['survey_days'])
    return f'확인을 마친 요청 {len(rows)}건 가운데 {late}건은 새 기간이었다면 답하기 전에 자동 종료됩니다.'


def replay_reopen(o, given, since):
    rows = [_days(r) for r in _gaps(StatusHistory, ('ticket', 'CLOSED'), dict(from_status='CLOSED', created_at__gte=since), organization=o, ticket__type='INCIDENT')]
    late = sum(1 for d in rows if d is not None and d > given['reopen_days'])
    return f'재처리 요청 {len(rows)}건 가운데 {late}건은 새 기간이었다면 요청할 수 없습니다.'


def replay_observed(o, given, since):
    rows = [_days(r) for r in _gaps(ChangeHistory, ('object_id', 'RESOLVED'), dict(from_status='RESOLVED', to_status='ANALYSIS', created_at__gte=since), organization=o, object_key='PROBLEM')]
    late = sum(1 for d in rows if d is not None and d > given['observe_days'])
    return f'관찰 중 재발 {len(rows)}건 가운데 {late}건은 새 기간이었다면 이미 종료된 뒤입니다.'


def replay_delegation(o, given, since):
    rows = [r.ends_at - r.starts_at for r in Delegation.objects.filter(organization=o, created_at__gte=since)]
    return f"등록한 위임 {len(rows)}건 가운데 {sum(1 for d in rows if d.days >= given['days'] and d.total_seconds() > given['days'] * 86400)}건은 새 한도를 넘습니다."


def replay_proxy(o, given, since): return f'대리 등록 {ProxyRegistration.objects.filter(organization=o, created_at__gte=since).count()}건이 있었습니다.'


def replay_broadcast(o, given, since):
    rows = Incident.objects.filter(ticket__organization=o, ticket__created_at__gte=since)
    return f"등록한 장애 {rows.count()}건 가운데 {rows.filter(priority__lte=given['broadcast_priority']).count()}건이 전파 대상입니다."


def replay_work(o, given, since):
    rows = ChangeWorkOrder.objects.filter(organization=o, created_at__gte=since, change__isnull=False).values('change').annotate(n=Count('id'))
    return f"작업지시가 있는 변경 {len(rows)}건 가운데 {sum(1 for r in rows if r['n'] > given['max_orders'])}건은 새 한도를 넘습니다."


def replay_self(o, given, since):
    rows = StatusHistory.objects.filter(ticket__organization=o, ticket__type='SERVICE_REQUEST', to_status='IN_PROGRESS', from_status='APPROVED', created_at__gte=since, actor=F('ticket__requested_by'))
    return f"요청자 본인이 접수한 요청이 {rows.values('ticket').distinct().count()}건 있었습니다."


def replay_channels(o, given, since):
    rows = Incident.objects.filter(ticket__organization=o, ticket__created_at__gte=since)
    return ', '.join(f"{label} {rows.filter(channel=code).count()}건" for code, label in (('PHONE', '전화'), ('MAIL', '메일'), ('EVENT', '이벤트'))) + '이 접수되었습니다.'


def replay_major(o, given, since):
    return f"등록한 장애 가운데 P{given['priority']} 이상은 {Incident.objects.filter(ticket__organization=o, ticket__created_at__gte=since, priority__lte=given['priority']).count()}건이고, 주요 장애로 {MajorIncident.objects.filter(organization=o, created_at__gte=since).count()}건을 지정했습니다."


def replay_events(o, given, since):
    return f"이벤트로 등록한 장애가 {Incident.objects.filter(ticket__organization=o, ticket__created_at__gte=since, channel='EVENT').count()}건 있었습니다."


# ---------------------------------------------------------------- checks

def security_ready(organization, v):
    if v['use'] == 'ON' and not Group.objects.filter(organization=organization, security=True, active=True).exists(): return '보안 그룹이 없습니다. 그룹 관리에서 보안 그룹을 먼저 지정하십시오.'


def _one_ground(v):
    if v['use'] == 'ON' and 'ON' not in (v['incident'], v['security'], v['legal']): return '긴급 변경의 기준을 하나 이상 사용으로 고르십시오.'


def replay_collect(o, given, since):
    rows = [r.counts for r in ReconciliationRun.objects.filter(organization=o, dry_run=False, created_at__gte=since)]
    return f"수집 {len(rows)}회에서 {sum(c.get('created', 0) for c in rows)}건을 새로 등록하고 {sum(c.get('updated', 0) for c in rows)}건을 바로 고쳤습니다. 차이 목록만 만들면 이 건수를 사람이 확인합니다."


def replay_emergency(o, given, since):
    rows = ChangeRequest.objects.filter(organization=o, created_at__gte=since).exclude(status='CANCELLED')
    total, urgent = rows.count(), rows.filter(type='EMERGENCY').count()
    return f"등록한 변경 {total}건 가운데 긴급이 {urgent}건({urgent * 100 // total if total else 0}%)입니다."


def _notice_first(v):
    if v['survey_days'] and v['survey_notice_days'] >= v['survey_days']: return '알림은 자동 종료보다 먼저여야 합니다. 알림 일수를 자동 종료 기간보다 작게 입력하십시오.'


def _return_notice_first(v):
    if v['cancel_days'] and v['notice_days'] >= v['cancel_days']: return '알림은 자동 취소보다 먼저여야 합니다. 알림 일수를 자동 취소 기간보다 작게 입력하십시오.'


def recheck_clocks(organization, now):
    """The next check of every running clock is brought forward, because it was planned with the old value."""
    _clocks(organization).update(next_evaluation_at=now)



def earlier_delegation(organization):
    """What the company chose while the limit was a policy of its own and the button a system property (ADR-120), for the
    values that no version of the policy names yet."""
    from .models import PolicyValue, SystemProperty
    own = PolicyValue.objects.filter(organization=organization, tenant=None, key='delegation.own', status='APPLIED').values_list('values', flat=True).first()
    shown = SystemProperty.objects.filter(organization=organization, key='delegation.list_button').values_list('value', flat=True).first()
    return {**({'own': 'ON'} if own and own.get('own') == 'DENY' else {}), **({'list_button': 'SHOW'} if shown == 'true' else {})}


POLICIES = {
    'delegation': dict(no='C-08', area='공통', label='부재 위임', control='NOW', effect='기간은 새로 등록하는 위임부터, 나머지는 즉시',
                       note='결재 제한을 사용하면 그 건의 등록자나 담당자는 원래 승인자의 대결자이더라도 그 건을 결재할 수 없습니다. 본인이 승인자인 결재는 이 설정과 상관없이 할 수 없습니다. 목록의 버튼을 숨겨도 화면 위의 이름을 누르면 나오는 대결 설정에서 등록합니다.',
                       fields={'days': _number('최대 기간', 1, 180, 90, '일'),
                               'own': dict(label='등록자·담당자인 대결자의 결재 제한', options={'OFF': '사용 안 함', 'ON': '사용'}, default='OFF'),
                               'list_button': dict(label='목록의 부재 · 대결 설정 버튼', options={'HIDE': '숨김', 'SHOW': '표시'}, default='HIDE')},
                       earlier=earlier_delegation, count=lambda o: 0, replay=replay_delegation),
    'sla.warning': dict(no='C-15', area='공통', label='목표 초과 경고', control='NOW', effect='즉시', note='목표 시간의 이 비율을 쓰면 담당자와 그룹에 알립니다. 값을 정하기 전에는 SLA 정책마다 정한 비율을 씁니다.',
                        fields={'percent': dict(_number('경고 비율', 50, 95, None, '%'), none='SLA 정책에서 정한 값')}, count=lambda o: _clocks(o).count(), applied=recheck_clocks),
    'sla.escalation': dict(no='C-16', area='공통', label='목표 초과 뒤 단계별 통보', control='NOW', effect='즉시', note='초과하면 그룹장에게 바로 알리고, 이 시간이 지나도 끝나지 않으면 서비스 관리자에게 알립니다. 0이면 초과할 때 함께 알립니다.',
                           process='INCIDENT', fields={'escalate_minutes': _number('서비스 관리자 통보까지', 0, 1440, 0, '분')}, count=lambda o: _clocks(o).count(), applied=recheck_clocks),
    'request.proxy': dict(no='SR-03', area='서비스 요청', label='대리 등록', control='NOW', effect='즉시', note='처리 담당자가 다른 사람을 대신해 요청을 등록하는 것을 허용합니다.',
                          fields={'use': _switch('대리 등록')}, count=lambda o: 0, replay=replay_proxy),
    'request.unanswered': dict(no='SR-07', area='서비스 요청', label='미응답 자동 종료', control='REVIEW', effect='새로 확인 단계에 들어온 건부터', note='요청자가 답하지 않으면 자동으로 끝내는 기간입니다. 0이면 자동으로 끝내지 않습니다.',
                               process='SERVICE_REQUEST', fields={'survey_days': _number('자동 종료', 0, 90, 7, '일'), 'survey_notice_days': _number('알림(종료 며칠 전)', 0, 30, 2, '일')},
                               at=answered_from, count=lambda o: _requests(o, 'FULFILLED').count(), replay=replay_survey, check=_notice_first),
    'request.survey': dict(no='SR-08', area='서비스 요청', label='만족도', control='NOW', effect='새 건부터', note='사용하지 않으면 점수 없이 확인만 받습니다. 점수 단계를 바꾸면 이전 평균과 비교할 수 없습니다.',
                           fields={'use': _switch('만족도 점수'), 'scale': dict(label='점수 단계', options={'5': '1~5점', '3': '1~3점'}, default='5')}, at=registered,
                           count=lambda o: _requests(o, 'PENDING_APPROVAL', 'APPROVED', 'IN_PROGRESS', 'PENDING', 'FULFILLED').count()),
    'incident.broadcast': dict(no='INC-05', area='장애', label='장애 전파', control='REVIEW', effect='새 장애부터', note='접수할 때 이 우선순위까지는 전파가 기본이고, 전파하지 않으려면 사유를 적습니다. 0이면 접수할 때 묻지 않습니다.',
                               process='INCIDENT', fields={'broadcast_priority': _number('전파가 기본인 우선순위(P1부터)', 0, 5, 0, '')}, at=registered,
                               count=lambda o: _incidents(o, 'NEW', 'ASSIGNED').count(), replay=replay_broadcast),
    'incident.family': dict(no='INC-07', area='장애', label='부모·자식 장애 묶기', control='NOW', effect='즉시', note='끄면 새로 묶을 수 없습니다. 이미 묶은 장애는 그대로 함께 끝납니다.',
                            fields={'use': _switch(), 'children': _number('한 장애에 묶는 건수', 1, 200, 200, '건')}, count=lambda o: IncidentParent.objects.filter(organization=o, parent__status__in=LIVE).count()),
    'incident.reopen': dict(no='INC-11', area='장애', label='재처리 요청 기간', control='REVIEW', effect='새로 끝나는 건부터', note='끝난 장애를 다시 열 수 있는 기간입니다. 0이면 새 장애로 등록합니다.',
                            process='INCIDENT', fields={'reopen_days': _number('재처리 기간', 0, 90, 3, '일')}, at=ended,
                            count=lambda o: _incidents(o, 'CLOSED').filter(updated_at__gte=_ago(90)).count(), replay=replay_reopen),
    'problem.observe': dict(no='PRB-08', area='문제', label='재발 관찰', control='NOW', effect='새로 관찰을 시작하는 건부터', note='해결한 문제를 끝내기 전에 재발을 지켜보는 기간입니다. 0이면 바로 끝냅니다.', owner='change.manage',
                            process='PROBLEM', fields={'observe_days': _number('관찰 기간', 0, 180, 0, '일')}, at=observed_from,
                            count=lambda o: Problem.objects.filter(organization=o, status='RESOLVED').count(), replay=replay_observed),
    'problem.finish': dict(no='PRB-11', area='문제', label='연결 장애 일괄 처리', control='NOW', effect='즉시', note='문제에 연결된 장애를 골라 함께 처리완료합니다.', owner='change.manage',
                           fields={'use': _switch(), 'incidents': _number('한 번에 처리하는 건수', 1, 500, 500, '건')}, count=lambda o: Problem.objects.filter(organization=o, status__in=('KNOWN_ERROR', 'RESOLVED')).count()),
    'problem.due': dict(no='PRB-02', area='문제', label='목표일 알림', control='NOW', effect='다음 실행부터', note='접수에서 정한 목표일이 가까워지면 담당자에게 알립니다. 0이면 알리지 않습니다.', owner='change.manage',
                        fields={'days': _number('목표일 전', 0, 20, 0, '영업일')}, count=lambda o: Problem.objects.filter(organization=o, status__in=('ANALYSIS', 'KNOWN_ERROR')).count()),
    'problem.risk': dict(no='PRB-12', area='문제', label='위험 수용', control='REVIEW', effect='즉시', note='고치지 않기로 한 문제를 사유, 우회 방법, 재검토일을 적어 끝냅니다. 재검토일에 문제 관리자에게 알립니다.', owner='change.manage',
                         fields={'use': dict(_switch(), default='OFF'), 'months': _number('재검토 주기', 1, 24, 6, '개월')}, count=lambda o: Problem.objects.filter(organization=o, status='KNOWN_ERROR').count()),
    'knowledge.known_error': dict(no='KB-10', area='지식', label='알려진 오류의 공개', control='REVIEW', effect='새로 만드는 지식부터', note='문제에서 만든 알려진 오류를 담당자용으로 바로 공개할지, 검토한 뒤 공개할지 정합니다. 바로 공개한 지식은 기한 안에 검토자가 확인합니다.',
                                  fields={'mode': dict(label='공개 방식', options={'DIRECT': '바로 공개', 'REVIEW': '검토 뒤 공개'}, default='DIRECT'), 'days': _number('검토자 확인 기한', 0, 20, 0, '영업일')}, at=registered,
                                  count=lambda o: KnowledgeArticle.objects.filter(organization=o, source_key='PROBLEM', kind='KEDB', status='PUBLISHED').count()),
    'change.allowed': dict(no='CHG-03', area='변경', label='단순 변경 허용 목록의 승인', control='REVIEW', effect='즉시', note='목록에 넣은 작업은 승인 없이 처리됩니다. 사용하면 목록을 고칠 때마다 다른 변경 관리자가 승인해야 새 내용이 적용됩니다.', owner='change.manage',
                           fields={'review': dict(_switch('다른 변경 관리자의 승인'), default='OFF')}, count=lambda o: PreApprovedChange.objects.filter(organization=o, pending__isnull=False).count()),
    'change.freeze': dict(no='CHG-06', area='변경', label='동결 기간', control='REVIEW', effect='즉시', note='동결 기간과 겹치는 변경의 처리입니다. 경고로 바꾸면 겹친 기간을 기록하고 진행합니다. 동결 기간 자체는 변경 관리자가 변경 관리 목록에서 바로 등록합니다.', owner='change.manage',
                          fields={'mode': dict(label='겹칠 때', options={'BLOCK': '차단(워크플로우에서 정한 예외만 진행)', 'WARN': '경고'}, default='BLOCK')}, count=lambda o: _changes(o).filter(status__in=('DRAFT', 'ASSESSMENT', 'APPROVAL')).count()),
    'change.cab': dict(no='CHG-22', area='변경', label='CAB 심의', control='REVIEW', effect='다음 상신부터', note='끄면 변경에 CAB 심의 항목이 나오지 않고 변경 관리자 승인만으로 진행합니다. 이미 상신한 승인은 그대로 끝냅니다.', owner='change.manage',
                       process='CHANGE', fields={'cab_review': dict(label='CAB 심의', options={'ASK': '사용(계획완료할 때 예·아니오 선택)', 'AUTO': '묻지 않고 승인선 설정을 따름', 'OFF': '사용 안 함'}, default='AUTO'),
                                                 'cab_order': dict(label='심의 순서', options={'TOGETHER': '변경 관리자와 동시에', 'AFTER': '변경 관리자가 승인한 뒤'}, default='TOGETHER')},
                       count=lambda o: _changes(o).filter(status__in=('DRAFT', 'ASSESSMENT')).count()),
    'change.cab_members': dict(no='CHG-25', area='변경', label='CAB 위원 변경의 승인', control='REVIEW', effect='즉시', note='서비스별 CAB 위원과 대리자는 변경 관리 목록에서 등록합니다. 사용하면 다른 변경 관리자가 승인해야 바뀝니다. 심의 기한은 결재 기한(C-30)에서 정합니다.', owner='change.manage',
                               fields={'review': dict(_switch('다른 변경 관리자의 승인'), default='OFF')}, count=lambda o: CabMember.objects.filter(organization=o, active=True).count()),
    'change.emergency': dict(no='CHG-24', area='변경', label='긴급 변경의 기준', control='REVIEW', effect='새 건부터', note='긴급 변경은 고른 기준 가운데 하나와 근거가 있어야 접수합니다. 이달에 접수한 변경 가운데 긴급의 비율이 기준을 넘으면 변경 관리자에게 알립니다. 기준 확인이나 비율 경고를 끄려면 표준 예외를 승인받습니다.', owner='change.manage',
                             fields={'use': dict(_switch('기준 확인'), default='OFF', apart=('OFF',)), 'incident': _switch('P1·P2 장애 복구'), 'security': _switch('보안 취약점 조치'), 'legal': _switch('법규 기한'), 'percent': _number('비율 경고', 1, 50, 0, '%')},
                             at=registered, count=lambda o: _changes(o).filter(status='DRAFT').count(), check=_one_ground, replay=replay_emergency),
    'change.backout': dict(no='CHG-26', area='변경', label='되돌리기 결정 시각', control='REVIEW', effect='새 건부터', note='계획에 결정 시각을 적습니다. 그 시각이 지나도 끝나지 않으면 담당자가 계속이나 복구를 고르고, 계속은 변경 관리자가 확인해야 처리완료할 수 있습니다.', owner='change.manage',
                           fields={'use': dict(label='결정 시각', options={'OFF': '사용 안 함', 'OPTIONAL': '선택', 'REQUIRED': '1·2등급 필수'}, default='OFF')}, at=registered, count=lambda o: _changes(o).count()),
    'change.conflict': dict(no='CHG-07', area='변경', label='일정 충돌', control='REVIEW', effect='다음 계획완료부터', note='같은 구성항목을 다루는 변경의 일정이 겹칠 때의 처리입니다. 경고로 바꾸면 사유 없이 진행하고 겹친 변경을 기록합니다.', owner='change.manage',
                            fields={'mode': dict(label='겹칠 때', options={'BLOCK': '차단(변경 관리자 사유로만 진행)', 'WARN': '경고'}, default='BLOCK')}, count=lambda o: _changes(o).filter(status__in=('DRAFT', 'ASSESSMENT')).count()),
    'change.post_approval': dict(no='CHG-15', area='변경', label='사후 결재 기한', control='NOW', effect='다음 상신부터', note='긴급 변경을 처리완료한 뒤 결재를 마칠 기한입니다. 넘으면 변경 관리자에게 알립니다.', owner='change.manage',
                                 process='CHANGE', fields={'post_days': _number('결재 기한', 1, 30, 3, '영업일')}, count=lambda o: 0),
    'work.orders': dict(no='WO-02', area='작업지시', label='작업지시 건수', control='NOW', effect='즉시', note='한 건에 만들 수 있는 작업지시의 수입니다.', owner='change.manage',
                        fields={'max_orders': _number('최대 건수', 1, 100, 100, '건')}, count=lambda o: _changes(o).count(), replay=replay_work),
    'work.assignees': dict(no='WO-03', area='작업지시', label='한 번에 배정하는 작업자', control='NOW', effect='즉시', note='작업자마다 작업지시를 1건씩 만듭니다.', owner='change.manage',
                           fields={'people': _number('최대 인원', 1, 50, 20, '명')}, count=lambda o: 0),
    'work.before': dict(no='WO-04', area='작업지시', label='선행 작업', control='NOW', effect='새 건부터', note='선행 작업이 모두 끝나야 다음 작업을 시작합니다. 0이면 선행 작업을 쓰지 않습니다.', owner='change.manage',
                        fields={'before': _number('선행 작업', 0, 20, 20, '건')}, at=registered, count=lambda o: _changes(o).count()),
    'work.give_back': dict(no='WO-08', area='작업지시', label='그룹에 되돌리기', control='NOW', effect='즉시', note='작업자가 맡은 작업을 사유와 함께 그룹으로 돌려보냅니다.', owner='change.manage',
                           fields={'use': dict(label='사용 여부', options={'OFF': '사용 안 함', 'OPEN': '시작하기 전까지', 'ON': '작업을 끝내기 전까지'}, default='ON')}, count=lambda o: _orders(o).filter(assignee__isnull=False).count()),
    'knowledge.valid': dict(no='KB-07', area='지식', label='유효 기간 점검', control='NOW', effect='다음 실행부터', note='이 기간 동안 확인하지 않은 지식을 검토자에게 알립니다. 0이면 알리지 않습니다.',
                            process='KNOWLEDGE', fields={'valid_months': _number('점검 주기', 0, 36, 0, '개월')}, count=lambda o: KnowledgeArticle.objects.filter(organization=o, status='PUBLISHED').count()),
    'knowledge.rating': dict(no='KB-09', area='지식', label='평가와 조회수', control='NOW', effect='즉시', note='읽은 사람이 도움이 되었는지 답하고 조회수를 셉니다.',
                             process='KNOWLEDGE', fields={'kb_rating': dict(label='평가와 조회수', options=SWITCH, default='OFF')}, count=lambda o: KnowledgeArticle.objects.filter(organization=o, status='PUBLISHED').count()),
    'slm.improvement': dict(no='SLM-09', area='서비스수준', label='미달 조치', control='NOW', effect='다음 달 평가부터', note='목표에 못 미친 지표마다 개선 조치를 등록해야 평가를 마칠 수 있습니다.',
                            process='SLA_EVALUATION', fields={'improvement': dict(label='개선 조치', options={'REQUIRED': '필수', 'OPTIONAL': '선택'}, default='OPTIONAL')}, at=registered,
                            count=lambda o: SlaEvaluation.objects.filter(organization=o).exclude(status='CLOSED').count()),
    # --- common procedures (ADR-072): every default is what the product did before the policy existed
    'record.return': dict(no='C-29', area='공통', label='반려된 건의 기한', control='NOW', effect='새로 반려되는 건부터', note='반려된 뒤 다시 등록하지 않으면 등록한 사람에게 알리고, 기한이 지나면 "미응답"으로 취소합니다. 0이면 하지 않습니다.',
                          fields={'notice_days': _number('알림(반려 뒤)', 0, 30, 0, '일'), 'cancel_days': _number('자동 취소(반려 뒤)', 0, 90, 0, '일')}, at=registered,
                          count=lambda o: RecordReturn.objects.filter(organization=o, ended_at__isnull=True, to_status='RETURNED').count(), check=_return_notice_first),
    'approval.deadline': dict(no='C-30', area='공통', label='결재 기한과 다시 알림', control='NOW', effect='다음 상신부터', note='서비스 요청 승인과 변경 승인에 적용합니다. 기한을 넘겨도 자동으로 승인하지 않고, 승인자의 부서장과 업무 관리자에게 알립니다. 0(사용 안 함)으로 두려면 표준 예외를 승인받습니다.',
                              fields={'days': _number('결재 기한', 1, 20, 0, '영업일'), 'cab_days': _number('CAB 심의 기한', 1, 20, 0, '영업일'), 'remind_days': _number('다시 알리는 간격', 1, 20, 0, '영업일'),
                                      'return_late': dict(label='예정 시작까지 승인되지 않은 변경', options={'ON': '변경계획으로 되돌림', 'OFF': '그대로 둠'}, default='OFF', apart=('OFF',))}, at=registered, count=_waiting_approvals),
    'record.hold': dict(no='C-31', area='공통', label='보류 한도', control='REVIEW', effect='새 보류부터', note='시계가 멈추는 보류의 한 번 최대 기간입니다. 넘기려면 그룹 매니저가 사유를 적습니다. 요청자 답변을 기다리는 보류는 간격마다 다시 알리고, 횟수를 채우면 담당자에게 처리 방법을 묻습니다. 0(사용 안 함)으로 두려면 표준 예외를 승인받습니다.',
                        fields={'max_days': _number('최대 기간', 1, 60, 0, '영업일'), 'ask_days': _number('답변 요청 간격', 1, 20, 0, '영업일'), 'ask_times': _number('답변 요청 횟수', 1, 10, 3, '회')}, at=registered,
                        count=lambda o: RecordHold.objects.filter(organization=o, ended_at__isnull=True).count(), owner='service.manage'),
    'person.leave': dict(no='C-32', area='공통', label='퇴직·부서 이동 인계', control='NOW', effect='즉시', note='인사 연동으로 계정이 꺼질 때 열린 건과 결재를 넘기는 곳입니다. 손으로 계정을 끌 때는 이 설정과 관계없이 인계를 먼저 마쳐야 합니다.',
                         fields={'records': dict(label='열린 건', options={'KEEP': '그대로 두고 경고', 'GROUP': '그룹 작업함으로'}, default='KEEP'),
                                 'approvals': dict(label='대기 결재', options={'KEEP': '그대로 두고 경고', 'HEAD': '부서장에게'}, default='KEEP'),
                                 'stop_percent': _number('한 번에 꺼지는 계정 한도(0은 한도 없음)', 0, 100, 0, '%')}, count=lambda o: 0),
    'approval.substitute': dict(no='C-33', area='공통', label='대체 승인자', control='REVIEW', effect='다음 상신부터', note='서비스 요청의 승인자가 본인이거나 자리에 없으면(계정 중지, 부재 위임 중) 부서장이 승인합니다. 부재 위임 중이고 결재할 수 있는 대결자가 있으면 대결자가 결재합니다. 부서장도 없으면 상신을 막습니다. 승인자를 고를 때 본인은 제외합니다.',
                                fields={'to': dict(label='대체 승인자', options={'NONE': '없음', 'HEAD': '상위 부서장'}, default='NONE')}, count=lambda o: _requests(o, 'PENDING_APPROVAL').count()),
    'request.approver': dict(no='SR-05', area='서비스 요청', label='승인자', control='REVIEW', effect='다음 상신부터', note='승인이 필요한 서비스의 승인자입니다. 부서장은 요청자 부서에 연결한 그룹의 매니저입니다.',
                             fields={'who': dict(label='승인자', options={'PERSON': '서비스마다 지정한 사람', 'HEAD': '요청자의 부서장'}, default='PERSON')}, count=lambda o: _requests(o, 'PENDING_APPROVAL').count()),
    'record.duplicate': dict(no='C-37', area='공통', label='중복 종료', control='REVIEW', effect='새 건부터', note='같은 내용의 건이 이미 있으면 원래 건의 번호를 적고 끝냅니다. 원래 건이 끝나면 등록한 사람에게 결과를 알립니다. 만족도와 목표 준수율에서 빠집니다.',
                             fields={'use': dict(_switch(), default='OFF')}, at=registered, count=lambda o: _incidents(o).count() + _requests(o, 'APPROVED', 'IN_PROGRESS', 'PENDING').count()),
    'record.correction': dict(no='C-38', area='공통', label='관리자 교정', control='REVIEW', effect='즉시', note='시스템 관리자가 요청하고 다른 업무 관리자가 승인합니다. 승인 결과, 이력, 확정한 평가는 교정할 수 없습니다.',
                              fields={'stage': dict(_switch('잘못 누른 단계'), default='OFF'), 'close_kind': dict(_switch('종료 구분'), default='OFF'), 'assignee': dict(_switch('담당자'), default='OFF')},
                              count=lambda o: RecordCorrection.objects.filter(organization=o, status='REVIEW').count()),
    'record.retention': dict(no='C-35', area='공통', label='보관과 파기', control='REVIEW', effect='다음 실행부터', note='끝난 서비스 요청·장애·문제·변경·릴리스를 이 기간 동안 보관합니다. 매월 1일에 기간이 지난 건의 목록을 만들고, 두 사람이 확인하면 유예 기간 뒤에 내용과 첨부를 지웁니다. 지운 내용은 되살릴 수 없습니다. 번호, 상태, 분류, 날짜는 통계를 위해 남습니다. 접근 기록은 보안 정책의 보관기간이 더 길면 그 기간을 지킵니다.',
                             fields={'use': dict(label='파기', options={'ON': '사용', 'OFF': '사용 안 함'}, default='OFF'), 'years': _number('건·이력·첨부의 보관 기간', 1, 10, 5, '년'),
                                     'log_years': _number('접근·내려받기 기록의 보관 기간', 1, 5, 1, '년'), 'grace_days': _number('확인 뒤 유예 기간', 30, 90, 30, '일')},
                             count=lambda o: 0, replay=replay_retention),
    'privacy.contacts': dict(no='C-36', area='공통', label='개인정보 가리기', control='REVIEW', effect='즉시', note='서비스 요청·장애·문제·변경·릴리스에 적힌 전화번호와 메일 주소의 일부를 가립니다. 화면, 목록, 내려받기, 알림, API에 같게 적용합니다. 등록한 사람에게는 늘 전부 보입니다.',
                             fields={'mask': dict(label='가릴 항목', options={'NONE': '가리지 않음', 'PHONE': '전화번호', 'MAIL': '메일 주소', 'BOTH': '전화번호와 메일 주소'}, default='NONE'),
                                     'viewers': dict(label='전부 볼 수 있는 사람', options={'HANDLER': '담당자와 접수 담당', 'GROUP': '담당 작업그룹 전체'}, default='HANDLER')}, count=lambda o: 0),
    'record.rework': dict(no='C-43', area='공통', label='되풀이되는 재처리', control='NOW', effect='새 재처리부터', note='서비스 요청과 장애에 적용합니다. 재처리 횟수 자체는 막지 않습니다. 0이면 하지 않습니다.',
                          fields={'notice_from': _number('그룹 매니저에게 알림(몇 번째부터)', 0, 10, 0, '회'), 'cause_from': _number('원인 입력(몇 번째부터)', 0, 10, 0, '회')}, at=reopened_at, count=lambda o: 0, replay=replay_rework),
    'notice.mail': dict(no='C-42', area='공통', label='알림 메일의 양과 실패', control='NOW', effect='즉시', note='앱 알림은 항상 바로 갑니다. 메일만 묶거나 업무 시간까지 미룹니다. 재시도는 1분, 5분, 30분 뒤입니다.',
                        fields={'attempts': dict(_number('보내는 횟수', 1, 10, None, '회'), none='시스템 속성의 값'), 'bundle_minutes': _number('배정·댓글 메일 묶음(0은 묶지 않음)', 0, 60, 0, '분'),
                                'after_hours': dict(label='업무 시간 밖', options={'SEND': '모두 바로 보냄', 'URGENT': 'P1·P2 장애와 긴급 변경만 바로 보냄'}, default='SEND')}, count=lambda o: 0),
    'priority.adjust': dict(no='C-13', area='공통', label='우선순위 수동 조정', control='REVIEW', effect='즉시', note='그룹 매니저와 서비스 관리자가 조정하며 사유와 바꾸기 전후의 값이 남습니다. 목표 시간을 넘긴 건의 우선순위는 이 설정과 관계없이 낮출 수 없습니다.',
                            fields={'use': _switch('수동 조정'), 'problem': _switch('문제에도 사용'), 'by': dict(label='바꾸는 값', options={'VALUE': '우선순위를 직접 선택', 'LEVELS': '영향도·긴급도로 다시 계산'}, default='VALUE')}, count=lambda o: _incidents(o, 'ASSIGNED', 'IN_PROGRESS', 'PENDING').count()),
    'assist.recommend': dict(no='C-41', area='공통', label='추천', control='REVIEW', effect='즉시', note='분류, 담당자, 비슷한 건, 지식, 답변 초안을 제안합니다. 확정은 사람이 하며 승인, 변경 등급, 우선순위에는 쓰지 않습니다. 제품 안의 규칙으로만 계산하고 밖으로 보내지 않습니다.',
                             fields={'use': dict(label='추천', options={'OFF': '사용 안 함', 'HIDDEN': '화면에 표시하지 않음(연계에서만 사용)', 'ON': '사용'}, default='HIDDEN')}, count=lambda o: _incidents(o).count() + _requests(o, 'APPROVED', 'IN_PROGRESS', 'PENDING').count()),
    'catalog.review': dict(no='SR-01', area='서비스 요청', label='요청 항목 게시 승인', control='REVIEW', effect='다음 게시부터', note='요청 항목의 양식, 승인, 처리 그룹, 우선순위, 목표 시간을 바꾸면 다른 서비스 관리자가 승인한 뒤 게시합니다. 이름과 설명만 바꾸면 바로 게시합니다.',
                           fields={'use': dict(_switch('게시 승인'), default='OFF')}, count=lambda o: CatalogProposal.objects.filter(organization=o, status='REVIEW').count()),
    'request.self': dict(no='SR-16', area='서비스 요청', label='본인 요청 처리 금지', control='REVIEW', effect='즉시', note='사용하면 계정·권한 분류의 요청은 요청자 본인이 접수하거나 처리할 수 없습니다. 다른 분류는 고른 것만 금지하고, 금지하지 않은 분류는 이력에 본인 처리로 표시합니다.',
                         fields={'use': dict(_switch('계정·권한 분류 금지'), default='OFF'), **{k.lower(): dict(_switch(f'{v} 분류 금지'), default='OFF') for k, v in CATEGORIES.items() if k != 'ACCOUNT'}},
                         count=lambda o: _requests(o, 'APPROVED', 'IN_PROGRESS', 'PENDING').count(), replay=replay_self),
    'menu.resources': dict(no='C-25', area='공통', label='구성·자산 화면의 공개', control='REVIEW', effect='즉시', note='구성항목 대장, 자산 현황과 대장, 자원 현황을 누구에게 보일지 정합니다. 담당자만 보게 하면 요청자에게는 내 지급 자산만 보입니다. 역할별 메뉴를 따로 저장한 역할은 저장한 대로 보입니다. 메뉴 권한이 바뀌는 사용자는 한 번 다시 로그인합니다.',
                           fields={'shown': dict(label='보이는 사람', options={'ALL': '모든 사용자', 'STAFF': '업무 담당자와 관리자'}, default='ALL')}, count=lambda o: 0),
    'sla.report': dict(no='XI-5', area='서비스수준', label='월간 서비스 보고서', control='NOW', effect='다음 실행부터', note='다음 달의 이 영업일까지 보고서 초안을 쓰도록 서비스 관리자에게 알립니다. 0이면 알리지 않습니다. 평가를 끝내면 보고서가 확정되고, 확정한 보고서는 고치지 않습니다.',
                       fields={'days': _number('초안 기한', 0, 20, 0, '영업일')}, count=lambda o: 0),
    'request.response': dict(no='K-01', area='서비스 요청', label='응답 목표', control='REVIEW', effect='새 건부터', note='접수할 수 있게 된 때부터 [접수]할 때까지의 목표입니다. 요청의 업무 달력으로 재며 응답 준수율(K-01)에 씁니다. 0이면 요청의 응답은 재지 않습니다.',
                             fields={'minutes': _number('응답 목표', 0, 14400, 0, '분')}, at=registered, count=lambda o: _requests(o, 'APPROVED').count()),
    'incident.channels': dict(no='INC-02', area='장애', label='접수 경로', control='NOW', effect='즉시', note='화면은 항상 사용합니다. 끈 경로로 들어온 메일과 이벤트는 장애로 등록하지 않고 수신 이력에만 남깁니다.',
                              fields={'phone': _switch('전화'), 'mail': _switch('메일'), 'event': _switch('모니터링 이벤트')}, count=lambda o: 0, replay=replay_channels),
    'incident.major': dict(no='INC-06', area='장애', label='주요 장애 지정', control='REVIEW', effect='새 지정부터', note='후보는 표시만 하고 사람이 지정합니다. 책임자에게 경영진 보고를 요청하고, 종료 뒤 기한까지 검토 보고서를 적게 합니다. 0이면 알리지 않습니다.',
                           fields={'priority': _number('후보로 표시할 우선순위(P1부터)', 1, 5, 1, ''), 'critical': dict(_switch('핵심 서비스가 연결된 장애만 후보'), default='OFF'),
                                   'by': dict(label='지정하는 사람', options={'GROUP': '그룹 매니저와 서비스 관리자', 'MANAGER': '서비스 관리자'}, default='GROUP'),
                                   'report_minutes': _number('보고 간격', 0, 1440, 0, '분'), 'review_days': _number('검토 보고서 기한(종료 뒤 영업일)', 0, 30, 0, '일')},
                           at=declared_at, count=lambda o: MajorIncident.objects.filter(organization=o, ended_at__isnull=True).count(), replay=replay_major),
    'incident.events': dict(no='INC-18', area='장애', label='이벤트 묶기와 복구 이벤트', control='NOW', effect='즉시', note='정한 시간에 정한 건수를 넘으면 장애를 따로 등록하지 않고 대표 장애 한 건에 기록합니다. 복구 이벤트가 와도 장애는 자동으로 끝나지 않습니다. 0이면 묶지 않습니다.',
                            fields={'count': _number('묶기 시작하는 건수', 0, 1000, 0, '건'), 'minutes': _number('세는 시간', 1, 60, 10, '분'), 'recovery': dict(_switch('복구 이벤트를 담당자에게 알림'), default='OFF')}, count=lambda o: 0, replay=replay_events),
    'incident.security': dict(no='INC-19', area='장애', label='보안 사고', control='REVIEW', effect='즉시', note='분류가 보안 사고인 장애는 보안 그룹과 등록한 사람만 볼 수 있고, 목록, 검색, 보고서, 알림에서 내용을 가립니다. 보안 그룹은 그룹 관리에서 지정합니다. 끄더라도 이미 보안 사고로 정한 건은 계속 가립니다.',
                              fields={'use': dict(_switch(), default='OFF')}, count=lambda o: SecurityIncident.objects.filter(organization=o).count(), ready=security_ready),
    'attachment': dict(no='C-19', area='공통', label='첨부', control='NOW', effect='새로 올리는 파일부터', note='실행 파일은 설정과 관계없이 올릴 수 없습니다. 개수는 한 건에 연결하는 문서 수이며 0이면 제한하지 않습니다.',
                       fields={'size': _number('파일당 크기', 1, 50, 10, 'MB'), 'count': _number('건마다 개수', 0, 100, 0, '개'), 'types': dict(label='종류', options={'ANY': '실행 파일만 금지', 'DOCS': '문서·그림·압축 파일만'}, default='ANY')}, count=lambda o: 0),
    # --- configuration items and assets (ADR-076)
    'ci.review': dict(no='CI-05', area='구성', label='구성 정보 확인', control='NOW', effect='다음 회차부터', note='주기마다 구성항목을 실물이나 수집 결과와 비교하는 회차를 엽니다. 기한까지 확인하지 않은 항목은 차이로 남고, 결과로 구성 정보 정확도를 계산합니다.', owner='cmdb.manage',
                      fields={'months': dict(label='주기', options={'0': '사용 안 함', '1': '매월', '3': '분기', '6': '반기', '12': '매년'}, default='0'), 'days': _number('확인 기한', 1, 60, 14, '일')},
                      count=lambda o: ConfigurationItem.objects.filter(organization=o, status__in=('ACTIVE', 'INACTIVE')).count()),
    'ci.retire': dict(no='CI-06', area='구성', label='폐기 확인', control='REVIEW', effect='즉시', note='가동 중인 서비스가 의존하는 구성항목을 폐기할 때의 처리입니다. 폐기한 구성항목의 자산은 기한까지 자산 관리자의 할 일에 남습니다. 0이면 할 일을 만들지 않습니다.', owner='cmdb.manage',
                      process='CI', fields={'retire_check': dict(label='의존하는 서비스가 있을 때', options={'OFF': '확인하지 않음', 'SERVICE': '차단', 'WARN': '경고를 기록하고 진행'}, default='OFF'),
                                            'asset_days': _number('자산 처리 기한', 0, 90, 0, '일')}, count=lambda o: ConfigurationItem.objects.filter(organization=o, status__in=('ACTIVE', 'INACTIVE')).count()),
    'ci.collect': dict(no='CI-08', area='구성', label='자동 수집의 반영', control='REVIEW', effect='다음 수집부터', note='차이 목록만 만들면 구성 관리자가 확인한 것만 대장에 반영합니다. 수집에 실패한 항목도 폐기로 보지 않고 목록에 남깁니다.', owner='cmdb.manage',
                       fields={'apply': dict(label='수집 결과', options={'APPLY': '출처 우선순위에 따라 바로 반영', 'LIST': '차이 목록만 만듦'}, default='APPLY')},
                       count=lambda o: ReconciliationConflict.objects.filter(organization=o, status='OPEN').count(), replay=replay_collect),
    'asset.return_notice': dict(no='AST-03', area='자산', label='반납 예정 알림', control='NOW', effect='다음 실행부터', note='지급할 때 적은 반납 예정일이 가까워지면 사용자에게 알립니다. 0이면 알리지 않습니다.', owner='asset.manage',
                                fields={'days': _number('예정일 며칠 전부터', 0, 30, 1, '일')}, count=lambda o: AssetCustody.objects.filter(organization=o, returned_at__isnull=True, return_due__isnull=False).count()),
    'asset.import': dict(no='AST-07', area='자산', label='일괄 등록', control='NOW', effect='즉시', note='자산 관리자가 엑셀 양식으로 여러 자산을 한 번에 등록합니다. 등록하기 전에 행마다 검사 결과를 보여 줍니다.', owner='asset.manage',
                         fields={'use': _switch('엑셀 일괄 등록')}, count=lambda o: 0),
    'asset.reassign': dict(no='AST-09', area='자산', label='사용자 변경', control='REVIEW', effect='즉시', note='반납하지 않고 다른 사용자나 부서로 넘깁니다. 새 사용자가 인수를 확인합니다.', owner='asset.manage',
                           fields={'use': dict(_switch(), default='OFF')}, count=lambda o: Asset.objects.filter(organization=o, status='IN_USE').count()),
    'asset.holder_return': dict(no='AST-T09', area='자산', label='사용자 반납', control='REVIEW', effect='즉시', note='자산을 쓰는 사람이 [반납]을 눌러 사유와 함께 돌려줍니다. 자산 관리자에게 알리고, 관리자가 상태를 확인해야 재고로 돌아갑니다. 자산 흐름의 반납 확인 단계를 사용할 때만 적용됩니다.', owner='asset.manage',
                                fields={'use': dict(_switch(), default='OFF')}, count=lambda o: Asset.objects.filter(organization=o, status='IN_USE').count()),
    'common.role_scope': dict(no='C-46', area='공통', label='그룹·부서 단위 역할 부여', control='REVIEW', effect='즉시', note='역할을 사용자에게만 줄지, 그룹이나 부서에도 줄 수 있는지 정합니다. 사용자만으로 바꾸면 그룹과 부서에 준 역할은 효력이 없어지고, 다시 바꾸면 돌아옵니다. 그룹이나 부서에서 빠진 사람은 그 역할도 없어집니다.', shared=True, owner='iam.manage',
                              fields={'scope': dict(label='역할을 주는 대상', options={'GROUP': '그룹·부서까지', 'PERSON': '사용자만'}, default='GROUP')}, count=lambda o: 0, replay=replay_role_scope, ready=role_scope_ready),
    'common.identity_check': dict(no='C-47', area='공통', label='민감 작업의 본인 확인', control='REVIEW', effect='즉시', note='대상 작업을 저장하기 전에 본인인지 다시 확인합니다. 확인 방법은 로그인한 방식(비밀번호, 통합 로그인, 추가 인증)을 따릅니다. 건너뛰는 조건은 하나라도 맞으면 묻지 않고 접근 기록에 남깁니다. 사용하는 동안 이 정책을 바꿀 때는 조건에 맞아도 묻습니다.', shared=True, owner='security.manage',
                                  range='사용 안 함 / 사용(확인 주기, 대상 작업, 건너뛰는 조건)', check=identity_check.problem, count=lambda o: 0, environment=True,
                                  fields={'use': dict(_switch(), default='OFF'), 'period': dict(label='확인 주기', options=identity_check.PERIODS, default='10'),
                                          'targets': dict(label='대상 작업', choices=identity_check.TASKS, default=[]), 'skip': dict(label='건너뛰는 조건', choices=identity_check.SKIPS, default=[]),
                                          'login_minutes': dict(label='방금 로그인함: 로그인 뒤', options={'5': '5분 안', '10': '10분 안', '30': '30분 안'}, default='10', help='통합 로그인이나 추가 인증을 마친 로그인만 해당합니다.'),
                                          'networks': dict(label='허용한 네트워크', text=500, default='', help='IP 주소나 대역을 쉼표로 잇습니다. 예: 10.0.0.0/24, 192.168.0.10'),
                                          'skip_tasks': dict(label='지정한 작업: 건너뛸 작업', choices=identity_check.TASKS, default=[])}),
    'exception.approval': dict(no='C-50', area='공통', label='표준 예외의 결재 기한과 긴급', control='REVIEW', effect='다음 상신부터', shared=True, owner='config.manage', note='표준 예외를 상신한 뒤 결재할 기한과, 긴급 변경과 연결된 예외를 승인 전에 먼저 적용할 수 있는지 정합니다. 누가 어떤 차례로 승인하는지는 결재선 관리의 "표준 예외 · 승인" 결재선에서 구분과 중요도마다 정합니다.',
                               fields={'days': _number('결재 기한', 1, 20, 3, '영업일'), 'urgent': _switch('긴급은 먼저 적용'), 'submit_days': _number('먼저 적용한 뒤 상신 기한', 1, 5, 1, '영업일')},
                               at=lambda x: x.submitted_at, count=lambda o: StandardException.objects.filter(organization=o, status__in=('REVIEW', 'EXTENDING')).count()),
    'exception.period': dict(no='C-51', area='공통', label='표준 예외의 유효기간과 재검토', control='REVIEW', effect='새 건부터', shared=True, owner='config.manage', note='이미 신청한 예외는 신청할 때의 기간을 그대로 씁니다. 만료 뒤 되돌리기를 고르면 정책 값 예외만 표준값으로 자동으로 되돌리고, 개발 예외는 알리기만 합니다.',
                             fields={'setting_months': _number('설정 예외의 최대 기간', 1, 24, 6, '개월'), 'develop_months': _number('개발 예외의 최대 기간', 1, 24, 12, '개월'), 'notice_days': _number('만료 예고', 7, 90, 30, '일 전'),
                                     'after': dict(label='만료 뒤 처리', options={'KEEP': '알리고 유지', 'REVERT': '표준값으로 되돌림'}, default='KEEP'), 'review_from': _number('표준 개정을 함께 검토할 연장 횟수', 1, 10, 2, '번째부터')},
                             at=registered, count=lambda o: StandardException.objects.filter(organization=o).exclude(status='CLOSED').count()),
    'exception.check': dict(no='C-53', area='공통', label='흐름·결재선·화면·코드의 자동 비교', control='REVIEW', effect='즉시', shared=True, owner='config.manage', note='설치한 표준 패키지와 지금 설정을 비교합니다. 저장할 때 확인하면 표준에서 벗어나는 저장을 막고 벗어난 표준 번호를 보여 줍니다. 승인된 표준 예외가 있으면 저장됩니다. 이미 벗어나 있던 곳은 막지 않고 표준 예외 관리의 "표준과 다른 곳"에 보여 줍니다. 정책 값의 범위는 이 설정과 관계없이 항상 지킵니다.',
                            range='확인할 때, 확인할 대상(여러 개)',
                            fields={'when': dict(label='확인할 때', choices={'SAVE': '저장할 때', 'PACKAGE': '설정 이관 때', 'MONTHLY': '매월'}, default=[]),
                                    'targets': dict(label='확인할 대상', choices={'FLOW': '흐름과 버튼', 'LINE': '결재선', 'SCREEN': '화면·양식', 'CODE': '코드'}, default=[], gone=('POLICY',))}, count=lambda o: 0),
    'settings.approval': dict(no='P-04', area='공통', label='설정 변경의 승인', control='REVIEW', effect='즉시', note='화면·양식, 코드·분류, SLA, KPI, 권한의 설정을 바꾸면 바로 적용하지 않고 다른 사람(정책 승인자)이 승인한 뒤 적용합니다. 바뀌는 내용과 영향 건수를 먼저 보여 주고, 적용 시각을 정하거나 되돌릴 수 있습니다. 워크플로우와 결재선은 검토를 마친 초안을 게시할 때 같은 화면에서 확인합니다.', owner='config.manage',
                               fields={'use': dict(_switch(), default='OFF')}, count=lambda o: 0,
                               ready=lambda o, v: _second_approver(o) if v.get('use') == 'ON' else None),
    'knowledge.register': dict(no='INC-14', area='장애', label='지식 등록', control='NOW', effect='즉시', note='장애, 서비스 요청, 문제에서 [지식 등록]을 보이는 단계와 한 건에서 등록할 수 있는 횟수입니다. 워크플로우를 다시 게시하지 않고 바꿉니다.',
                               fields={'stage': dict(label='보이는 단계', options={'FLOW': '워크플로우 설정을 따름', 'CLOSED': '종료 단계', 'WORK': '처리와 종료 단계', 'OFF': '사용 안 함'}, default='FLOW'), 'at_done': _switch('처리완료 창의 지식 등록 체크 상자(장애, 문제)'), 'times': _number('한 건에서 등록하는 횟수', 1, 10, 1, '회')}, count=lambda o: Ticket.objects.filter(organization=o, status__in=LIVE).count()),
    'change.failure': dict(no='CHG-21', area='변경', label='실패 뒤 처리', control='NOW', effect='즉시', note='처리 결과가 실패인 변경에서 [장애 등록]을 보일지 정합니다. 재작업은 새 변경으로 등록합니다. 워크플로우를 다시 게시하지 않고 바꿉니다.', owner='change.manage',
                           fields={'incident': dict(label='장애 등록', options={'FLOW': '워크플로우 설정을 따름', 'ON': '보임', 'OFF': '보이지 않음'}, default='FLOW')}, count=lambda o: ChangeRequest.objects.filter(organization=o, status__in=['POST_APPROVAL', 'REVIEW'], outcome='FAILED').count()),
    'asset.lost': dict(no='AST-10', area='자산', label='분실 신고', control='NOW', effect='즉시', note='사용자나 자산 관리자가 분실을 신고합니다. 기한이 지나도 찾지 못하면 자산 관리자가 폐기 여부를 정하며 자동으로 폐기하지 않습니다.', owner='asset.manage',
                       fields={'use': dict(_switch(), default='OFF'), 'days': _number('폐기 여부를 정할 기한', 1, 90, 30, '일')}, count=lambda o: Asset.objects.filter(organization=o, status='IN_USE', lost_at__isnull=False).count()),
    'screen.progress': dict(no='U-15', area='화면', label='건별 진행 흐름도', control='NOW', effect='즉시', note='서비스 요청, 장애, 문제, 변경, 릴리스의 상세 화면에서 [진행 흐름도]를 보일지 정합니다. 그 건이 지나온 단계와 남은 단계를 처리한 사람, 일시, 기한과 함께 그림으로 보입니다. 쓰지 않아도 단계 막대는 보이고, 흐름과 데이터는 바뀌지 않습니다.', owner='config.manage',
                            fields={'use': _switch()}, count=lambda o: 0),
}
PROCESS_POLICIES = {}


for _key, _policy in POLICIES.items():
    if _policy.get('process'): PROCESS_POLICIES.setdefault(_policy['process'], []).append(_key)


def _ago(days):
    from datetime import timedelta
    from django.utils import timezone
    return timezone.now() - timedelta(days=days)


# ---------------------------------------------------------------- principles

def _stage(process, name, *kept):
    """The workflow designer can still open this principle: tells whether this organization keeps it."""
    def check(organization):
        from .stage_actions import stage_profile
        return stage_profile(organization, process).get(name) in kept
    return check


def _fixed(no, area, label, reason, kept=None): return dict(no=no, area=area, label=label, reason=reason, kept=kept)


FIXED = [
    _fixed('C-01', '공통', '단계와 진행 값', '화면, 통계, 연계가 모두 이 값을 씁니다.'),
    _fixed('C-03', '공통', '종료 구분', '집계와 분기의 기준입니다. 표시 이름만 바꿉니다.'),
    _fixed('C-09', '공통', '본인 승인 금지', '등록과 승인을 나누는 통제입니다. 승인자를 정할 때 적용하며, 대결자가 등록자나 담당자인 경우는 대결자의 결재 제한에서 정합니다.', _stage('CHANGE', 'self_approval', 'BOTH')),
    _fixed('C-10', '공통', '승인 반려의 도착 단계', '바로 앞 단계로 돌아가며 건은 끝나지 않습니다.'),
    _fixed('C-14', '공통', '처리 시계의 시작과 끝', '상태가 바뀐 서버 시각으로만 계산합니다.'),
    _fixed('C-18', '공통', '댓글의 공개와 내부 구분', '요청자에게 보이는 정보의 경계입니다.'),
    _fixed('C-20', '공통', '이력', '자동으로 남고 고치거나 지울 수 없습니다.'),
    _fixed('C-22', '공통', '변경한 흐름의 적용 시점', '건마다 시점이 다르면 결과를 추적할 수 없습니다.', _stage('INCIDENT', 'applies_to', 'NEW')),
    _fixed('C-26', '공통', '접수 반려의 도착 단계', '등록한 사람에게 돌아가 고치거나 취소합니다.'),
    _fixed('C-27', '공통', '이관 건의 접수 반려 금지', '이관으로 들어온 건은 담당을 바꿔 처리합니다.'),
    _fixed('C-34', '공통', '동시 수정 방지', '다른 사람이 저장한 내용을 덮어쓰지 않게 합니다.'),
    _fixed('C-44', '공통', '운영 시작 전 확인', '첫 건을 등록하면 잠기는 설정을 사람이 먼저 확정합니다. 확정과 잠금은 끄지 않습니다.'),
    _fixed('C-48', '공통', '되돌릴 수 없는 동작의 확인', '실수로 삭제, 취소, 폐기하는 일을 막습니다.'),
    _fixed('C-49', '공통', '표준 예외의 승인과 이력', '표준을 벗어난 개발과 설정은 승인받은 뒤에만 적용합니다. 예외를 다루는 절차에는 예외를 두지 않습니다.'),
    _fixed('C-52', '공통', '정책 값의 표준 비교와 표시', '범위를 벗어난 정책 값은 표준 예외를 승인받은 뒤에만 저장합니다. 비교를 끄면 표준을 벗어난 값이 기록 없이 쌓입니다.'),
    _fixed('INC-10', '장애', '처리완료 뒤 가는 단계', '장애는 바로 끝나고 재처리 요청으로 다시 엽니다.'),
    _fixed('PRB-09', '문제', '해결 구분', '구분마다 다음 단계가 다르고, 문제 관리자가 확인해야 끝납니다.', _stage('PROBLEM', 'close_confirm', 'ON')),
    _fixed('PRB-10', '문제', '종료 뒤 재발', '새 문제로 등록해 앞 문제의 기록을 보존합니다.', _stage('PROBLEM', 'reopen_days', 0)),
    _fixed('CHG-02', '변경', '변경 유형', '유형마다 거치는 단계가 다릅니다.'),
    _fixed('CHG-10', '변경', '변경 승인 반려', '계획으로 돌아가 다시 상신합니다.'),
    _fixed('CHG-11', '변경', '승인 뒤 계획 변경', '승인받은 계획과 다른 작업을 막습니다. 계획으로 돌아가 다시 승인받습니다.', _stage('CHANGE', 'replan', 'ON')),
    _fixed('CHG-13', '변경', '긴급 변경 사후 결재', '승인 없이 시작한 변경의 승인 기록을 남깁니다.', _stage('CHANGE', 'post_approval', 'EMERGENCY')),
    _fixed('CHG-16', '변경', '사후 결재 반려', '처리로 돌아가 기록을 보완합니다.'),
    _fixed('CHG-18', '변경', '구성 정보 반영', '성공한 변경만 끝날 때 한 번 반영합니다. 부분 성공이면 고른 구성항목만 반영합니다.', _stage('CHANGE', 'ci_partial', 'PICK')),
    _fixed('REL-03', '릴리스', '시험 결과', '불합격한 배포본은 승인으로 가지 못합니다.', _stage('RELEASE', 'test_stage', 'ON')),
    _fixed('REL-05', '릴리스', '배포 승인 반려', '앞 단계로 돌아가 다시 상신합니다.'),
    _fixed('REL-08', '릴리스', '배포 결과와 변경 결과', '두 결과가 어긋나지 않게 합니다.', _stage('RELEASE', 'change_results', 'ON')),
    _fixed('WO-05', '작업지시', '작업 시작 조건', '승인 전에는 작업을 시작하지 못합니다.'),
    _fixed('WO-07', '작업지시', '작업 취소', '취소된 변경에는 작업이 남지 않습니다.'),
    _fixed('WO-09', '작업지시', '작업 실패', '실패한 작업 뒤의 작업은 저절로 열리지 않습니다.', _stage('CHANGE', 'work_result', 'OUTCOME')),
    _fixed('CI-03', '구성', '운영 구분', '장애 영향 계산에 씁니다. 중지한 항목은 영향 범위에서 빠집니다.'),
    _fixed('CI-07', '구성', '자산 연결', '구성항목과 자산을 자산번호로 하나씩 잇습니다.', _stage('CI', 'asset_link', 'ONE')),
    _fixed('AST-02', '자산', '재고 등록', '입고 확인을 거쳐야 재고가 됩니다.', _stage('ASSET', 'receipt', 'CHECK')),
    _fixed('AST-04', '자산', '수리', '수리가 끝나면 원래 단계로 돌아갑니다.', _stage('ASSET', 'repair', 'ON')),
    _fixed('AST-05', '자산', '반납', '상태를 확인한 뒤 재고로 돌아갑니다.', _stage('ASSET', 'return_check', 'ON')),
    _fixed('AST-06', '자산', '폐기 조건', '되돌릴 수 없는 처리입니다. 구성항목을 먼저 폐기해야 합니다.', _stage('ASSET', 'asset_retire', 'CI')),
    _fixed('KB-02', '지식', '공개 범위', '조회 권한과 이어집니다.'),
    _fixed('KB-05', '지식', '검토 반려', '작성으로 돌아가 고칩니다.'),
    _fixed('KB-06', '지식', '공개 뒤 수정', '검토하는 동안 이전 판을 보여 줍니다.', _stage('KNOWLEDGE', 'kb_revision', 'COPY')),
    _fixed('KB-08', '지식', '폐기', '지우지 않고 이력으로 보관합니다.'),
    _fixed('SLM-02', '서비스수준', '적용한 계약의 잠금', '새 버전으로만 바꿉니다.', _stage('SLA_CONTRACT', 'apply_approval', 'ON')),
    _fixed('SLM-04', '서비스수준', '실적 승인', '입력한 사람은 승인하지 못합니다.'),
    _fixed('SLM-05', '서비스수준', '실적 승인 반려', '실적 수집으로 돌아갑니다.'),
    _fixed('SLM-07', '서비스수준', '평가 확정 반려', '평가 작성으로 돌아가고 승인된 실적은 유지합니다.'),
    _fixed('SLM-08', '서비스수준', '확정한 평가의 정정', '정정 차수로만 고칩니다.'),
    _fixed('U-06', '화면', '단계 막대', '상태 모델을 그대로 보여 줍니다.'),
    _fixed('U-07', '화면', '버튼 노출', '권한과 조건에 맞는 버튼만 보입니다.'),
    _fixed('U-10', '화면', '나의 할 일', '담당과 결재를 한곳에 모읍니다.'),
    _fixed('U-11', '화면', '승인 화면', '사유 없는 반려를 막습니다.'),
    _fixed('U-12', '화면', '작은 화면', '화면 구조입니다.'),
]
