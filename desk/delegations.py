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
    return value(source, 'delegation.own', 'own') == 'ALLOW'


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
    people = {}
    for d in rows: people.setdefault(d.delegate, []).append(d)
    for person, own in people.items():
        d = own[0]
        what = ', '.join(PROCESSES.get(x.process, '모든 업무') for x in own)
        Notification.objects.create(
            organization_id=d.organization_id, recipient=person, kind='RECORD_NOTICE', subject=f'[대결 지정] {d.person.display_name}님의 대결자로 지정되었습니다'[:200],
            body=f'범위: {what}\n기간: {timezone.localtime(d.starts_at):%Y-%m-%d %H:%M} ~ {timezone.localtime(d.ends_at):%Y-%m-%d %H:%M}\n사유: {d.reason}',
            link='/tasks/todo', object_key='SYSTEM', object_id=d.id, dispatch_key=str(d.id))


# ---------------------------------------------------------------- the profile dialog

def mine(p):
    """The delegations of this person that run now or are still to come: first the general ones."""
    now = timezone.now()
    rows = Delegation.objects.filter(organization_id=p.organization_id, person=p, active=True, ends_at__gt=now).select_related('delegate').order_by('starts_at', 'process', 'created_at')
    for d in rows: d.label, d.now = PROCESSES.get(d.process, '모든 업무'), d.starts_at <= now
    return rows


def window(p, preset=''):
    """What the window [대결 설정] shows (desk/templates/desk/delegation.html)."""
    from .lookups import options
    from .policies import value
    rows = list(mine(p))
    picks = options(p, 'person', exclude=str(p.id))
    return dict(my_delegations=rows, delegate_candidates=picks, delegation_processes=[dict(key=k, name=v) for k, v in PROCESSES.items()],
                delegation_days=value(p.organization, 'delegation', 'days'), delegation_open=preset if preset in PROCESSES else '',
                delegation_now=timezone.localtime().strftime('%Y-%m-%dT%H:%M'), stand_in_for=stand_in_for(p))


def stand_in_for(p):
    """Whom this person stands in for now: [(name, scope, until)]."""
    rows = _now(Delegation.objects.filter(organization_id=p.organization_id, delegate=p)).select_related('person').order_by('ends_at', 'process')
    return [dict(name=d.person.display_name, scope=PROCESSES.get(d.process, '모든 업무'), until=d.ends_at) for d in rows]


def list_link(p, key=''):
    """The button on the lists, for the companies that switched it on (system property delegation.list_button)."""
    from .metadata import prop
    return [('/account/delegation' + (f'?process={key}' if key in PROCESSES else ''), '부재 · 대결 설정')] if prop(p.organization, 'delegation.list_button') else []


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
