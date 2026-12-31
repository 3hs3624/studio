"""대결 (ADR-018, ADR-120): who stands in for whom, for which process, right now.

One Delegation names one delegate for a period. With an empty `process` it covers everything (일괄); with a process it covers
that process only (개별). A person who named a delegate for a process is represented there by that delegate alone, and by the
general one everywhere else. A row whose delegate can no longer sign in names nobody, so the general one steps in again.

Every reader asks this module, with the key of the record: `standing_for` (whose work do I do), `deputies` (who does the work
of these people) and `refused_as_own` (the choice of the company whether the requester or the assignee of a record may decide
on it as somebody's delegate).
"""
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from .access_cache import cached
from .models import Delegation, Person

PROCESSES = {
    'SERVICE_REQUEST': '서비스 요청', 'INCIDENT': '장애', 'PROBLEM': '문제', 'CHANGE': '변경', 'WORK_ORDER': '작업지시', 'RELEASE': '릴리스',
    'KNOWLEDGE': '지식', 'SLM': '서비스수준', 'PURCHASE': '구매', 'STD_EXCEPTION': '표준 예외', 'WORKFLOW': '그 밖의 워크플로우',
}
SAME = {'SLA_CONTRACT': 'SLM', 'SLA_EVALUATION': 'SLM', 'PURCHASE_REQUISITION': 'PURCHASE'}
MODELS = {'Problem': 'PROBLEM', 'ChangeRequest': 'CHANGE', 'ChangeWorkOrder': 'WORK_ORDER', 'Release': 'RELEASE', 'KnowledgeArticle': 'KNOWLEDGE',
          'SlaContract': 'SLM', 'SlaEvaluation': 'SLM', 'PurchaseRequisition': 'PURCHASE', 'StandardException': 'STD_EXCEPTION'}


def process_of(key):
    """The process of an object key; whatever has no choice of its own belongs to the other workflows."""
    key = SAME.get(key, key)
    return key if key in PROCESSES else 'WORKFLOW'


def process_for(obj):
    """The process of a record or of a workflow run."""
    name = type(obj).__name__
    if name == 'Ticket': return process_of(obj.type)
    if name == 'ProcessRun': return process_of(obj.object_key or (obj.ticket.type if obj.ticket_id else ''))
    return MODELS.get(name, 'WORKFLOW')


def _now(rows, now=None):
    now = now or timezone.now()
    return rows.filter(active=True, starts_at__lte=now, ends_at__gt=now, person__active=True, delegate__active=True, delegate__user__is_active=True)


def running(process, now=None):
    """The delegations that count for this process at this moment."""
    own = _now(Delegation.objects.filter(person_id=OuterRef('person_id'), process=process), now)
    return _now(Delegation.objects.all(), now).filter(Q(process=process) | Q(process='') & ~Exists(own))


@cached('delegation_standing_for')
def _standing_for(p, process):
    return frozenset(running(process).filter(organization_id=p.organization_id, delegate_id=p.id).values_list('person_id', flat=True))


def standing_for(p, key):
    """Ids of the people whose work of this process `p` does right now."""
    return _standing_for(p, process_of(key))


def standing_in(person):
    """The delegations that run now for this delegate (an id or OuterRef), whatever the process."""
    return _now(Delegation.objects.filter(delegate_id=person))


def deputies(people, process):
    """{person id: [the people who stand in for them now]}"""
    out = {}
    for d in running(process).filter(person__in=people).select_related('delegate__user').order_by('created_at', 'id'):
        if d.delegate not in out.setdefault(d.person_id, []): out[d.person_id].append(d.delegate)
    return out


def with_deputies(people, process):
    """The people and, behind them, whoever stands in for them: those who hear about a decision that waits."""
    people = list(people)
    out = {x.id: x for x in people}
    for rows in deputies(people, process).values(): out.update({x.id: x for x in rows if x.id not in out})
    return list(out.values())


def own_allowed(source):
    """May the requester or the assignee of a record decide on it as the delegate of its approver (선택 조건, C-08)?"""
    from .policies import value
    return value(source, 'delegation', 'own') == 'OFF'


def by_role(p, key, obj, holds):
    """Whether `p` may decide where an approval belongs to a role and names nobody: True when `holds(p)`, the person they stand
    in for when it is that one who holds it, None otherwise. `holds(person)` answers for the role and this record."""
    if holds(p): return True
    ids = standing_for(p, key)
    if not ids: return None
    from .approval_lines import barred
    if str(p.id) in barred(key, obj.status, obj) and not own_allowed(obj): return None
    return next((x for x in Person.objects.filter(id__in=ids, user__is_active=True).select_related('user').order_by('created_at', 'id') if holds(x)), None)


def said_by_role(p, key, obj, holds, reason):
    """The reason of such a decision, with the mark of the person `p` stood in for. An approval line keeps that in its seats."""
    from .approval_lines import open_round
    from .itsm_flow import mark
    found = None if open_round(key, obj) else by_role(p, key, obj, holds)
    return mark(found.id, reason, '승인자') if isinstance(found, Person) else reason


def told(rows):
    """Every delegate hears once what they stand in for and until when."""
    from .models import Notification
    from .change_steps import cab_deputies
    people = {}
    for d in rows: people.setdefault(d.delegate, []).append(d)
    for person, own in people.items():
        d = own[0]
        what = ', '.join(PROCESSES.get(x.process, '모든 업무') for x in own)
        Notification.objects.create(
            organization_id=d.organization_id, recipient=person, kind='RECORD_NOTICE', subject=f'[대결 지정] {d.person.display_name}님의 대결자로 지정되었습니다'[:200],
            body=f'범위: {what}\n기간: {timezone.localtime(d.starts_at):%Y-%m-%d %H:%M} ~ {timezone.localtime(d.ends_at):%Y-%m-%d %H:%M}\n사유: {d.reason}',
            link='/tasks/todo', object_key='SYSTEM', object_id=d.id, dispatch_key=str(d.id))
    d = next((x for x in rows if x.process in ('', 'CHANGE')), None)
    if d: _tell_cab(d, [x for x in cab_deputies(d.person) if x not in people])
    by_other = [d for d in rows if d.created_by_id != d.person_id]
    if by_other:  # an administrator registered it: the person hears of it as well
        d = by_other[0]
        _tell(d, d.person, f'[대결 등록] {d.created_by.display_name}님이 대결을 대신 등록했습니다', '\n'.join(f"{PROCESSES.get(x.process, '모든 업무')}: {x.delegate.display_name}" for x in by_other) + f'\n{_period(d)}\n사유: {d.reason}', '/account/delegation', 'p')


def _period(d): return f'기간: {timezone.localtime(d.starts_at):%Y-%m-%d %H:%M} ~ {timezone.localtime(d.ends_at):%Y-%m-%d %H:%M}'


def _tell(d, person, subject, body, link, mark):
    from .models import Notification
    Notification.objects.get_or_create(organization_id=d.organization_id, recipient=person, dispatch_key=f'{d.id.hex}{mark}',
                                       defaults=dict(kind='RECORD_NOTICE', subject=subject[:200], body=body, link=link, object_key='SYSTEM', object_id=d.id))


def told_end(d, by):
    """An administrator ended the delegation of this person."""
    _tell(d, d.person, f'[대결 종료] {by.display_name}님이 대결을 종료했습니다', f"{PROCESSES.get(d.process, '모든 업무')}: {d.delegate.display_name}\n아직 처리하지 않은 업무와 결재는 본인에게 돌아옵니다.", '/account/delegation', 'e')


def _tell_cab(d, people):
    """In the CAB the deputy of a member goes before the delegate (CHG-25)."""
    for person in people:
        _tell(d, person, f'[CAB 대리] {d.person.display_name}님의 부재 동안 CAB 심의를 대신합니다', f'CAB 위원 목록에 대리자로 등록되어 있어 부재 위임의 대결자보다 먼저 심의합니다.\n{_period(d)}', '/tasks/approvals', 'c')


# ---------------------------------------------------------------- the profile dialog

def mine(p):
    """The delegations of this person that run now or are still to come: first the general ones."""
    now = timezone.now()
    rows = Delegation.objects.filter(organization_id=p.organization_id, person=p, active=True, ends_at__gt=now).select_related('delegate__user', 'created_by').order_by('starts_at', 'process', 'created_at')
    away = {*closed_to(p), *(d.process for d in rows if d.process)}  # not mine to hand over, or handed to somebody else
    for d in rows:
        d.label, d.now = PROCESSES.get(d.process, '모든 업무'), d.starts_at <= now
        shut = closed_to(d.delegate)
        d.closed = [PROCESSES[x] for x in shut if (d.process == x or not d.process and x not in away)]
    return rows


# what a delegate has to be able to open: the screen of the process, and the right to read its records
PAGES = {'SERVICE_REQUEST': '/portal/requests', 'INCIDENT': '/work/incidents', 'PROBLEM': '/work/problems', 'CHANGE': '/work/changes', 'WORK_ORDER': '/work/change-tasks',
         'RELEASE': '/work/releases', 'KNOWLEDGE': '/knowledge', 'SLM': '/slm/contracts', 'PURCHASE': '/procurement', 'WORKFLOW': '/processes'}


@cached('delegation_closed_to')
def closed_to(person):
    """The processes whose records this person cannot open, so that they cannot stand in for anybody there."""
    from .change_control import staff
    from .menu_access import path_allowed
    from .permissions import allowed
    from .procurement import buyer
    from .slm import reads
    rights = {**{x: staff for x in ('PROBLEM', 'CHANGE', 'WORK_ORDER', 'RELEASE', 'KNOWLEDGE')}, 'SLM': reads, 'PURCHASE': buyer, 'WORKFLOW': lambda x: allowed(x, 'workflow.use')}
    return [key for key, path in PAGES.items() if not path_allowed(person, path) or not rights.get(key, bool)(person)]


def window(p, preset='', by=None):
    """What the window [대결 설정] shows (desk/templates/desk/delegation.html); `by`: the administrator who looks at it for them."""
    from .lookups import options
    from .policies import value
    rows = list(mine(p))
    picks = options(by or p, 'person', exclude=str(p.id))
    return dict(delegation_person=p if by else None, my_delegations=rows, delegate_candidates=picks, delegation_processes=[dict(key=k, name=v) for k, v in PROCESSES.items()],
                delegation_days=value(p.organization, 'delegation', 'days'), delegation_open=preset if preset in PROCESSES else '',
                delegation_now=timezone.localtime().strftime('%Y-%m-%dT%H:%M'), stand_in_for=stand_in_for(p))


def stand_in_for(p):
    """Whom this person stands in for now: [(name, scope, until)]."""
    rows = _now(Delegation.objects.filter(organization_id=p.organization_id, delegate=p)).select_related('person').order_by('ends_at', 'process')
    return [dict(name=d.person.display_name, scope=PROCESSES.get(d.process, '모든 업무'), until=d.ends_at) for d in rows]


def list_link(p, key=''):
    """The button on the lists, for the companies that switched it on (policy C-08)."""
    from .policies import value
    return [('/account/delegation' + (f'?process={key}' if key in PROCESSES else ''), '부재 · 대결 설정')] if value(p.organization, 'delegation', 'list_button') == 'SHOW' else []


def badge(p):
    """What the mark beside the name says while somebody stands in for this person; '' otherwise."""
    rows = [d for d in _now(Delegation.objects.filter(organization_id=p.organization_id, person=p)).select_related('delegate').order_by('process', 'created_at')]
    return ', '.join(f"{PROCESSES.get(d.process, '모든 업무')}: {d.delegate.display_name}" for d in rows)


# ---------------------------------------------------------------- open steps of a workflow

def hand_open_steps(organization=None, now=None):
    """The open steps of the people whose delegation began or ended: a step names its people when it opens, so whoever stands
    in from now on is added to it, and whoever no longer does leaves it. Repeating it changes nothing. Returns how many steps
    changed."""
    from .models import ProcessAssignment, ProcessTask
    from .process_engine import represent
    current = _now(Delegation.objects.all(), now)
    if organization: current = current.filter(organization=organization)
    steps = ProcessTask.objects.filter(status='OPEN', kind__in=['TASK', 'APPROVAL'], run__status__in=['ACTIVE', 'BLOCKED'])
    if organization: steps = steps.filter(organization=organization)
    away = ProcessAssignment.objects.filter(task=OuterRef('id'), person_id__in=current.values('person_id'))
    return sum(represent(task_id) for task_id in steps.filter(Exists(away) | ~Q(represents={})).values_list('id', flat=True))
