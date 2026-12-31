"""Approval lines of the business records (C-11, SR-05, REL-04, CHG-25, ADR-084).

결재선 관리 publishes lines: ordered steps, each decided by everybody, more than half or one of its people. A line with a
`use` is connected to one approval stage of a business process and to conditions (type, grade, customer ...). When a
record enters that stage, the line that fits is taken: its version and its people are fixed for this round. Without a
fitting line the approval of the process stays as it was, so nothing changes until a line is published.

The module knows who has to decide and what a round came to. What follows a decision stays with the command of the
process: `decide` tells it which of its own two actions to carry out, or that others still have to vote. Whoever made
the record, runs it or asked for the approval never decides on it in their own name, whatever the line says.
"""
from types import SimpleNamespace

from django.db.models import Q
from django.utils import timezone

from . import services as s, tenancy
from .delegations import own_allowed, process_of, with_deputies
from .delegations import running as delegations_running
from .models import ApprovalRound, ApprovalSeat, Person, ProcessVersion

KINDS = {'APPROVE': '결재', 'AGREE': '합의', 'REFER': '참조'}
REFUSALS = {'RETURN': '반려로 처리', 'CONTINUE': '의견만 남기고 계속'}
MODES = {'ALL': '전원', 'MAJORITY': '과반', 'ANY': '1명'}
EXTRA = {'HEAD': '요청자의 부서장', 'CAB': 'CAB 위원(대상 서비스별)'}
STATES = {'WAITING': '차례 전', 'ASKED': '대기', 'APPROVED': '승인', 'REJECTED': '반려', 'TOLD': '참조', 'DROPPED': '결정 불필요'}
# (object, status) -> name, the action that approves and the one that refuses
POINTS = {
    ('SERVICE_REQUEST', 'PENDING_APPROVAL'): ('서비스 요청 · 요청승인', 'APPROVE', 'REJECT'),
    ('CHANGE', 'APPROVAL'): ('변경 · 변경 승인', 'APPROVE', 'REJECT'),
    ('CHANGE', 'POST_APPROVAL'): ('변경 · 사후 결재', 'APPROVE', 'REJECT'),
    ('RELEASE', 'DEPLOY_APPROVAL'): ('릴리스 · 배포 승인', 'APPROVE', 'REJECT'),
    ('KNOWLEDGE', 'REVIEW'): ('지식 · 검토', 'APPROVE', 'REJECT'),
    ('SLA_CONTRACT', 'APPLYING'): ('서비스수준 · 계약 적용 승인', 'ACTIVATE', 'REJECT'),
    ('SLA_EVALUATION', 'RESULT_APPROVAL'): ('서비스수준 · 실적 승인', 'APPROVE', 'REJECT'),
    ('SLA_EVALUATION', 'FINALIZE'): ('서비스수준 · 평가 확정', 'FINALIZE', 'SEND_BACK'),
    ('STD_EXCEPTION', 'REVIEW'): ('표준 예외 · 승인', 'APPROVE', 'REJECT'),
    ('STD_EXCEPTION', 'EXTENDING'): ('표준 예외 · 연장 승인', 'APPROVE', 'REJECT'),
}
FOLLOWS = {('STD_EXCEPTION', 'EXTENDING')}  # decided by the line of the first approval: no line of its own
ONE_STEP = {'STD_EXCEPTION'}  # nobody decides in two steps of a round (C-50)
MIN_HIGH = 2  # approvals a change of grade 1 needs, with a line as without one


# ---------------------------------------------------------------- the conditions of a line

def dimensions(organization, key):
    """[(name, label, [(value, label)])] a line for this object can depend on."""
    from .models import CatalogItem, Tenant
    rows = []
    if key == 'CHANGE':
        from .change_rules import GRADES
        from .change_views import TYPE_LABELS
        from .models import CHANGE_TYPES
        rows = [('type', '변경 유형', [(t, TYPE_LABELS[t]) for t in CHANGE_TYPES]), ('grade', '변경 등급', [(risk, f'{n}등급') for risk, n in sorted(GRADES.items(), key=lambda x: x[1])]), ('cab', 'CAB 심의', [('Y', '예'), ('N', '아니오')])]
    elif key == 'RELEASE':
        from .change_views import TYPE_LABELS
        from .models import RELEASE_TYPES
        rows = [('type', '릴리스 유형', [(t, TYPE_LABELS.get(t, t)) for t in RELEASE_TYPES])]
    elif key == 'SERVICE_REQUEST':
        items = CatalogItem.objects.filter(organization=organization).order_by('code')
        names = {i.id: i.versions.order_by('-version').values_list('name', flat=True).first() for i in items}
        rows = [('service', '서비스', [(i.code, names[i.id] or i.code) for i in items])]
    elif key == 'KNOWLEDGE':
        from .knowledge import KIND_LABELS
        from .knowledge_rules import AUDIENCES
        rows = [('kind', '지식 종류', list(KIND_LABELS.items())), ('audience', '공개 범위', list(AUDIENCES.items()))]
    elif key == 'STD_EXCEPTION':
        from .standard_exceptions import GRADES, KINDS
        rows = [('kind', '구분', list(KINDS.items())), ('grade', '중요도', list(GRADES.items()))]
    tenants = list(Tenant.objects.filter(organization=organization).order_by('-is_default', 'name').values_list('code', 'name'))
    return rows + ([('customer', '고객사', tenants)] if len(tenants) > 1 else [])


def facts(key, obj):
    """What the conditions are compared with."""
    from .models import Tenant
    tenant = Tenant.objects.filter(id=tenancy.of(obj)).values_list('code', flat=True).first() or Tenant.objects.filter(organization_id=obj.organization_id, is_default=True).values_list('code', flat=True).first()
    out = dict(customer=tenant)
    if key == 'CHANGE':
        from .change_rules import cab_votes
        out.update(type=obj.type, grade=obj.risk, cab='Y' if cab_votes(obj) else 'N')
    elif key == 'RELEASE': out.update(type=obj.type)
    elif key == 'SERVICE_REQUEST': out.update(service=obj.service_request.catalog_version.item.code)
    elif key == 'KNOWLEDGE': out.update(kind=obj.kind, audience=obj.audience)
    elif key == 'STD_EXCEPTION': out.update(kind=obj.kind, grade=obj.grade)
    return out


def published(organization, key, status):
    """The connected lines in the order in which they are tried: the smaller number, then more conditions, then the code."""
    rows = ProcessVersion.objects.filter(organization=organization, definition__kind='APPROVAL', definition__active=True, definition__published__isnull=False, processretirement__isnull=True,
                                         graph__use__object=key, graph__use__status=status).select_related('definition')
    rows = [v for v in rows if v.definition.published_id == v.id]
    return sorted(rows, key=lambda v: (v.graph['use']['order'], -len(v.graph['use']['when']), v.definition.code))


def fits(version, known, skip=()):
    return all(name in skip or known.get(name) in values for name, values in version.graph['use']['when'].items())


def find(key, status, obj, skip=()):
    rows = published(obj.organization, key, status) if (key, status) in POINTS else []
    if not rows: return None
    known = facts(key, obj)
    return next((v for v in rows if fits(v, known, skip)), None)


# ---------------------------------------------------------------- the designer

def validate_use(actor, raw):
    if not isinstance(raw, dict): s.fail('INVALID_GRAPH', '결재선을 적용할 업무를 확인하십시오.')
    s.check_fields(raw, ['object', 'status', 'order', 'when'], ['object', 'status'])
    key, status, order, when = raw['object'], raw['status'], raw.get('order', 100), raw.get('when') or {}
    if (key, status) not in POINTS or (key, status) in FOLLOWS: s.fail('INVALID_GRAPH', '결재선을 적용할 업무와 승인 단계를 고르십시오.')
    if type(order) is not int or not 1 <= order <= 999: s.fail('INVALID_GRAPH', '적용 순서는 1~999입니다.')
    known = {name: {v for v, _ in values} for name, _, values in dimensions(actor.organization, key)}
    if not isinstance(when, dict) or set(when) - set(known): s.fail('INVALID_GRAPH', '이 업무에서 쓸 수 없는 조건이 있습니다.')
    for name, values in when.items():
        if not isinstance(values, list) or not values or any(not isinstance(v, str) or v not in known[name] for v in values): s.fail('INVALID_GRAPH', '조건의 값을 확인하십시오.')
    return dict(object=key, status=status, order=order, when={k: list(dict.fromkeys(v)) for k, v in when.items()})


def validate_step(actor, raw, use):
    """The part of a step only a connected line has: 결재, 합의 or 참조, and the people taken from the record."""
    from .process_engine import selector
    kind, refuse = raw.get('kind', 'APPROVE'), raw.get('refuse', 'RETURN')
    if kind not in KINDS or refuse not in REFUSALS: s.fail('INVALID_GRAPH', '결재 단계의 구분을 확인하십시오.')
    if refuse == 'CONTINUE' and kind != 'AGREE': s.fail('INVALID_GRAPH', '의견만 남기고 계속하는 단계는 합의에만 쓸 수 있습니다.')
    chosen = raw['selector']
    if isinstance(chosen, dict) and chosen.get('kind') in EXTRA:
        s.check_fields(chosen, ['kind', 'ids', 'include_children'], ['kind'])
        if chosen['kind'] == 'CAB' and (use['object'], use['status']) != ('CHANGE', 'APPROVAL'): s.fail('INVALID_SELECTOR', 'CAB 위원은 변경 승인에서만 고를 수 있습니다.')
        people = dict(kind=chosen['kind'], ids=[])
    else:
        if isinstance(chosen, dict) and chosen.get('kind') in ('STARTER', 'FIELD_USER'): s.fail('INVALID_SELECTOR', '업무에 적용하는 결재선에서는 신청자와 담당자 필드를 고를 수 없습니다.')
        people = selector(actor, chosen, use['object'])
    return dict(kind=kind, refuse=refuse, selector=people)


def check_steps(steps):
    if not any(x['kind'] == 'APPROVE' for x in steps): s.fail('INVALID_GRAPH', '결재 단계가 하나 이상 있어야 합니다. 합의와 참조만으로는 승인할 수 없습니다.')


def designer(organization):
    from .objects import EXTRA_RECORDS
    from .stages import record_roles
    return [dict(id=f'{key}:{status}', name=name, cab=(key, status) == ('CHANGE', 'APPROVAL'), roles=[] if key in EXTRA_RECORDS else [r for r in record_roles(organization, key) if r['id'] != 'approver'],
                 when=[dict(key=k, name=label, options=[dict(id=v, name=n) for v, n in values]) for k, label, values in dimensions(organization, key)]) for (key, status), (name, _, _) in POINTS.items() if (key, status) not in FOLLOWS]


def describe(graph):
    """One line for the list: where the line applies."""
    use = graph.get('use') if isinstance(graph, dict) else None
    return POINTS.get((use.get('object'), use.get('status')), ('',))[0] if use else ''


# ---------------------------------------------------------------- people

def barred(key, status, obj):
    """Ids (text) of the people who never decide on this record in their own name: 본인 승인 금지 applies to every line."""
    if key == 'CHANGE':
        from .change_rules import setting
        ids = [obj.requested_by_id] + ([obj.assignee_id] if status == 'POST_APPROVAL' or setting(obj, 'self_approval') == 'BOTH' else [])
    elif key == 'SERVICE_REQUEST': ids = [obj.requested_by_id]
    elif key == 'RELEASE': ids = [obj.owner_id]
    elif key == 'KNOWLEDGE': ids = [obj.created_by_id, obj.edited_by_id]
    elif key == 'STD_EXCEPTION': ids = [obj.created_by_id, obj.responsible_id, (obj.extension or {}).get('asked_by')]
    elif key == 'SLA_CONTRACT': ids = [obj.created_by_id, obj.requested_by_id]
    elif status == 'FINALIZE': ids = [obj.requested_by_id]
    else:
        from .slm_evaluation import entered
        ids = entered(obj)
    return {str(x) for x in ids if x}


def able(key, person):
    """May open records of this kind. A request is shown to its approvers; the others need their right."""
    if key in ('SERVICE_REQUEST', 'STD_EXCEPTION'): return True
    if key.startswith('SLA_'):
        from .slm import reads
        return reads(person)
    from .change_control import staff
    return staff(person)


def requester(key, obj):
    if key == 'RELEASE': return obj.owner
    if key == 'KNOWLEDGE': return obj.edited_by or obj.created_by
    if key == 'SLA_EVALUATION': return obj.requested_by if obj.status == 'FINALIZE' else obj.submitted_by
    if key == 'SLA_CONTRACT': return obj.requested_by or obj.created_by
    if key == 'STD_EXCEPTION': return obj.created_by
    return obj.requested_by


def people_of(key, status, obj, spec):
    """The people of one step who can decide, in a fixed order."""
    out, kind = barred(key, status, obj), spec['kind']
    if kind == 'CAB':
        from .change_steps import cab_asked, seat_of
        asked_ = cab_asked(obj)
        found = [seat_of(x, asked_) for x in asked_.values()]
    elif kind == 'HEAD':
        from .handover import heads
        person = requester(key, obj)
        found = heads(person, *out) if person else []
    else:
        from .process_engine import _selector_people
        from .stages import record_people
        ids = record_people(SimpleNamespace(organization=obj.organization, object_key=key, object_id=obj.id), spec['ids'][0]) if kind == 'RECORD' else _selector_people(obj, spec)
        found = Person.objects.filter(id__in=ids, active=True, user__is_active=True).select_related('user').order_by('created_at', 'id')
    return [x for x in tenancy.handlers(found, obj) if str(x.id) not in out and able(key, x)]


def _without_added(obj, spec, people):
    """A step of everybody or of the majority does not wait for the automatic assignments of admin (ADR-107)."""
    from .admin_access import without
    if spec['kind'] == 'ROLE': return without(people, roles=spec['ids'])
    if spec['kind'] == 'GROUP': return without(people, groups=spec['ids'])
    return without(people, groups=[getattr(obj, 'group_id', None)]) if spec['kind'] == 'RECORD' and spec['ids'][0] in ('GROUP', 'GROUP_MANAGER', 'assignee') else people


def _seats_of(p, key):
    """The open seats of this kind of record the person can fill, as named or for somebody who is away."""
    away = delegations_running(process_of(key)).filter(delegate=p).values('person_id')
    rows = ApprovalSeat.objects.filter(organization=p.organization, state='ASKED', round__state='OPEN', round__object_key=key)
    if key != 'CHANGE': return rows.filter(Q(person=p) | Q(person_id__in=away))
    return rows.filter(Q(person=p) | Q(person_id__in=away) & ~Q(source='CAB') | Q(id__in=_cab_seats(p, rows)))


def _cab_seats(p, rows):
    """The seats of the CAB this person fills for a member who is away: the deputy goes before the delegate (CHG-25)."""
    from .change_steps import absent_members, stands_in_cab
    from .models import ChangeRequest
    seats = list(rows.filter(source='CAB', person_id__in=absent_members(p)).select_related('round', 'person__user'))
    changes = ChangeRequest.objects.select_related('organization').in_bulk({x.round.object_id for x in seats})
    return [x.id for x in seats if x.round.object_id in changes and stands_in_cab(p, changes[x.round.object_id], x.person)]


def _heard(key, obj, seats):
    """The people of these seats and whoever decides for those who are away."""
    from .change_steps import heard
    cab = [x.person for x in seats if x.source == 'CAB']
    return heard(obj, cab, [x.person for x in seats if x.source != 'CAB']) if cab else with_deputies([x.person for x in seats], process_of(key))


def _usable(p, key, round_, obj):
    """The seats of this round the person may decide on now. Nobody decides on their own record in their own name; for
    somebody else who has to decide they may, unless the company chose otherwise (policy C-08, ADR-120)."""
    seats = _seats_of(p, key).filter(round=round_)
    if str(p.id) not in barred(key, round_.status, obj): return seats
    return seats.exclude(person=p) if own_allowed(obj) else seats.none()


# ---------------------------------------------------------------- a round

def open_round(key, obj, lock=False):
    rows = ApprovalRound.objects.filter(object_key=key, object_id=obj.id, state='OPEN', status=obj.status)
    return (rows.select_for_update() if lock else rows).first()


def rounds(key, obj): return ApprovalRound.objects.filter(object_key=key, object_id=obj.id).order_by('created_at')


def running(key, ids=None):
    """Object ids whose approval follows a line now; the approval of the process does not apply to them."""
    rows = ApprovalRound.objects.filter(object_key=key, state='OPEN')
    return (rows.filter(object_id__in=ids) if ids is not None else rows).values('object_id')


def asked(p, key):
    """Object ids that wait for a decision of this person."""
    return _seats_of(p, key).values('round__object_id')


def mine(p, key, rows, classic):
    """Of the records waiting for approval: those of the process this person decides on, and those of a line that asks for them."""
    return rows.filter(Q(id__in=classic.exclude(id__in=running(key)).values('id')) | Q(id__in=asked(p, key)))


def involved(p, key):
    """Object ids a person may open because a line named them, or named somebody they stand in for."""
    return Q(id__in=ApprovalSeat.objects.filter(organization=p.organization, round__object_key=key).exclude(state='WAITING').filter(Q(person=p) | Q(decided_by=p)).values('round__object_id')) | Q(id__in=asked(p, key))


def entered(p, key, obj, old=None):
    """Called after a record moved: ends the round of the stage it left and starts the one of the stage it came to.
    Returns the new round, or None when the approval of the process applies."""
    if (key, old) in POINTS: withdraw(key, obj)
    if (key, obj.status) not in POINTS: return None
    from .stages import active, engine_moves
    if key in ('CHANGE', 'SERVICE_REQUEST') and (engine_moves(key, obj.id) or active(obj.organization, key, obj.id)): return None  # the steps of the workflow name the people
    version = find(key, obj.status, obj)
    return start(p, key, obj, version) if version else None


def approvers_so_far(key, obj):
    """Who was asked in the open round: those still deciding, those who stand in for them, and those who already decided."""
    seats = ApprovalSeat.objects.filter(round__object_key=key, round__object_id=obj.id, round__state='OPEN', state__in=('ASKED', 'APPROVED', 'REJECTED')).select_related('person__user', 'decided_by__user')
    out = {x.id: x for seat in seats for x in (seat.person, seat.decided_by) if x}
    out.update({x.id: x for x in _heard(key, obj, [x for x in seats if x.state == 'ASKED'])})
    return list(out.values())


def withdraw(key, obj): ApprovalRound.objects.filter(object_key=key, object_id=obj.id, state='OPEN').update(state='CANCELLED', closed_at=timezone.now())


def start(p, key, obj, version):
    from .change_work import flags
    withdraw(key, obj)
    found = ApprovalRound.objects.create(organization=obj.organization, object_key=key, object_id=obj.id, status=obj.status, version=version, asked_by=p)
    needed = 0
    for n, step in enumerate(version.graph['stages']):
        people = people_of(key, obj.status, obj, step['selector'])
        if step['mode'] != 'ANY': people = _without_added(obj, step['selector'], people)
        if not people and step['kind'] != 'REFER':
            s.fail('NO_APPROVER', f'결재선 "{version.definition.name}"의 "{step["label"]}" 단계에 결정할 사람이 없습니다. 요청한 사람과 담당자는 결재할 수 없습니다. 결재선이나 사람을 확인하십시오.', 409)
        ApprovalSeat.objects.bulk_create([ApprovalSeat(organization=obj.organization, round=found, step=n, label=step['label'], kind=step['kind'], mode=step['mode'], refuse=step['refuse'], source=step['selector']['kind'], person=x) for x in people])
        if step['kind'] == 'APPROVE': needed += _wanted(step['mode'], len(people))
    if key in ONE_STEP and not _enough(found): s.fail('NO_APPROVER', f'결재선 "{version.definition.name}"의 단계마다 다른 사람이 승인해야 하는데 사람이 모자랍니다. 역할에 사람을 더 지정하십시오.', 409)
    if key == 'CHANGE' and obj.status == 'APPROVAL' and obj.risk == 'HIGH' and not flags(obj)['expedite'] and needed < MIN_HIGH:
        s.fail('INVALID_APPROVERS', f'변경 등급 1등급은 {MIN_HIGH}명 이상이 승인해야 합니다. 결재선 "{version.definition.name}"의 단계를 확인하십시오.', 409)
    _ask(p, key, obj, found, 0)
    return found


def _enough(round_, without=None, after=-1):
    """Whether every step still has the people it needs when nobody decides twice: a matching of steps and people."""
    steps = {}
    for x in round_.seats.filter(step__gt=after, state__in=['WAITING', 'ASKED']).exclude(kind='REFER'): steps.setdefault((x.step, x.mode), []).append(x.person_id)
    slots = [[x for x in people if x != without] for (_, mode), people in steps.items() for _ in range(_wanted(mode, len(people)))]
    taken = {}
    def place(n, seen):
        for person in slots[n]:
            if person in seen: continue
            seen.add(person)
            if person not in taken or place(taken[person], seen):
                taken[person] = n
                return True
        return False
    return all(place(n, set()) for n in range(len(slots)))


def _wanted(mode, people): return 1 if mode == 'ANY' else people // 2 + 1 if mode == 'MAJORITY' else people


def _ask(p, key, obj, round_, step):
    """Asks the people of this step, or of the next one that has something to decide. False when none is left."""
    from .process_marks import tell
    last = len(round_.version.graph['stages'])
    while step < last:
        seats = list(round_.seats.filter(step=step, state='WAITING').select_related('person__user').order_by('created_at', 'id'))
        if seats and seats[0].kind != 'REFER': break
        if seats:
            round_.seats.filter(step=step, state='WAITING').update(state='TOLD', asked_at=timezone.now())
            tell(key, obj, [x.person for x in seats], '결재 참조', f'{POINTS[key, round_.status][0]}의 참조자로 지정되었습니다. 결정할 필요는 없습니다.')
        step += 1
    if step >= last: return False
    round_.seats.filter(step=step, state='WAITING').update(state='ASKED', asked_at=timezone.now())
    before = [f'{x.person.display_name}: {x.reason}' for x in round_.seats.filter(step__lt=step, state='REJECTED').select_related('person')]
    tell(key, obj, _heard(key, obj, seats), f'{KINDS[seats[0].kind]} 요청', f'{POINTS[key, round_.status][0]} · {seats[0].label}\n내용을 확인하고 결정하십시오.' + (f'\n앞 단계의 다른 의견: {"; ".join(before)}' if before else ''), skip=None)
    return True


def _current(round_): return list(round_.seats.filter(state='ASKED').values_list('step', flat=True)[:1])


def may_vote(p, key, obj, round_=None):
    round_ = round_ or open_round(key, obj)
    if not round_ or not able(key, p) or not _usable(p, key, round_, obj).exists(): return False
    return key not in ONE_STEP or not round_.seats.filter(decided_by=p).exclude(step__in=_current(round_)).exists()


def adjust(p, key, obj, actions):
    """The actions of a record while a line runs: its two decisions belong to the people whose turn it is."""
    if (key, obj.status) not in POINTS: return actions
    round_ = open_round(key, obj)
    if not round_: return actions
    _, yes, no = POINTS[key, obj.status]
    return [a for a in actions if a not in (yes, no)] + ([yes, no] if may_vote(p, key, obj, round_) else [])


def confirms_cab(p, key, obj):
    """The people of the CAB who can be confirmed with this approval: the next step asks the CAB and a change manager decides."""
    from .change_control import change_manager
    round_ = open_round(key, obj)
    if not round_ or not change_manager(p) or not may_vote(p, key, obj, round_): return []
    step = _current(round_)[0]
    ahead = next((x.step for x in round_.seats.filter(step__gt=step).exclude(kind='REFER').order_by('step')), None)
    return list(Person.objects.filter(id__in=round_.seats.filter(step=ahead, source='CAB').values('person_id'))) if ahead is not None else []


def _confirm_cab(p, key, obj, given):
    from .change_rules import MIN_CAB
    possible = {x.id for x in confirms_cab(p, key, obj)}
    ids = {s.identifier(x) for x in given} if isinstance(given, list) else set()
    if not possible or not ids or ids - possible: s.fail('INVALID_APPROVERS', 'CAB 위원으로 등록된 사람 중에서 고르십시오.')
    if len(ids) < MIN_CAB: s.fail('CAB_TOO_SMALL', f'CAB 위원은 {MIN_CAB}명 이상이어야 합니다.', 409)
    open_round(key, obj).seats.filter(source='CAB', state='WAITING').exclude(person_id__in=ids).update(state='DROPPED', reason=f'{p.display_name}님이 위원에서 제외')


def decide(p, key, obj, action, reason, request_id, cab=None):
    """Counts the vote. Returns the action the command carries out now, '' while others still have to decide, and `action`
    itself when no line runs."""
    round_ = open_round(key, obj, lock=True) if (key, obj.status) in POINTS else None
    if not round_: return action
    name, yes, no = POINTS[key, obj.status]
    if action not in (yes, no): return action
    if not may_vote(p, key, obj, round_): s.fail('FORBIDDEN', '결재선에서 차례가 된 사람만 결정할 수 있습니다. 등록한 사람과 담당자는 본인 건을 결재할 수 없습니다.', 403)
    if cab not in (None, []) and action == yes: _confirm_cab(p, key, obj, cab)
    step, now = _current(round_)[0], timezone.now()
    if key in ONE_STEP and action == yes:
        if not _enough(round_, p.id, step): s.fail('ONE_STEP_ONLY', '한 사람은 한 단계만 승인합니다. 다음 단계에 승인할 다른 사람이 없으므로 이 단계는 다른 사람이 승인해야 합니다.', 409)
        round_.seats.filter(step__gt=step, state='WAITING', person=p).exclude(kind='REFER').update(state='DROPPED', reason='앞 단계에서 결정함')
    mine = list(_usable(p, key, round_, obj).values_list('id', flat=True))
    ApprovalSeat.objects.filter(id__in=mine).update(state='APPROVED' if action == yes else 'REJECTED', decided_by=p, decided_at=now, reason=reason)
    seats = list(round_.seats.filter(step=step).exclude(state='DROPPED'))
    kind, agreed, refused = seats[0].kind, sum(x.state == 'APPROVED' for x in seats), sum(x.state == 'REJECTED' for x in seats)
    wanted = _wanted(seats[0].mode, len(seats))
    s.record(p, obj, 'APPROVAL_LINE_DECIDED', request_id, after={'line': round_.version.definition.code, 'version': round_.version.version, 'step': seats[0].label, 'kind': kind, 'decision': 'APPROVE' if action == yes else 'REJECT'})
    opinion = seats[0].refuse == 'CONTINUE'
    lost = len(seats) - refused < wanted if opinion else refused > 0  # one refusal returns the record, also in a majority step
    if agreed < wanted and not lost: return ''
    round_.seats.filter(step=step, state='ASKED').update(state='DROPPED')
    if lost and not opinion: return _close(round_, 'REJECTED', no)
    return '' if _ask(p, key, obj, round_, step + 1) else _close(round_, 'APPROVED', yes)


def _close(round_, state, action):
    round_.seats.filter(state='WAITING').update(state='DROPPED')
    round_.state, round_.closed_at = state, timezone.now()
    round_.save(update_fields=['state', 'closed_at'])
    return action


# ---------------------------------------------------------------- shown and counted

def votes_on(p, key, ident):
    """This person has a seat whose turn it is on that record, whatever their role."""
    return _seats_of(p, key).filter(round__object_id=ident).exists()


def names(key, obj):
    """The people the record waits for, or '' without a line."""
    round_ = open_round(key, obj)
    return ', '.join(x.person.display_name for x in round_.seats.filter(state='ASKED').select_related('person').order_by('created_at', 'id')) if round_ else ''


def panel(key, obj):
    """Table of the last round for the record page, or None."""
    round_ = rounds(key, obj).select_related('version__definition').last()
    if not round_: return None
    rows, steps, sits = [], round_.version.graph['stages'], {}
    if key == 'CHANGE' and round_.state == 'OPEN':
        from .change_steps import cab_deputy
        found = {x.id: cab_deputy(obj, x.person) for x in round_.seats.filter(source='CAB', state__in=['WAITING', 'ASKED']).select_related('person__user')}
        sits = {i: x.display_name for i, x in found.items() if x}
    for x in round_.seats.select_related('person', 'decided_by').order_by('step', 'created_at', 'id'):
        who = x.person.display_name + (f' (대리 {x.decided_by.display_name})' if x.decided_by_id and x.decided_by_id != x.person_id else f' (CAB 대리자 {sits[x.id]})' if x.id in sits else '')
        state = {'REJECTED': '부동의'}.get(x.state, STATES[x.state]) if x.kind == 'AGREE' and x.state == 'REJECTED' else '동의' if x.kind == 'AGREE' and x.state == 'APPROVED' else STATES[x.state]
        rows.append([str(x.step + 1), x.label, KINDS[x.kind] + ('' if x.kind == 'REFER' else f' · {MODES[x.mode]}'), who, state, timezone.localtime(x.decided_at).strftime('%Y-%m-%d %H:%M') if x.decided_at else '-', x.reason or '-'])
    state = {'OPEN': '진행 중', 'APPROVED': '승인', 'REJECTED': '반려', 'CANCELLED': '회수'}[round_.state]
    return dict(kind='table', note=f'{POINTS[key, round_.status][0]} · {round_.version.definition.name} v{round_.version.version} · {rounds(key, obj).count()}차 · {state} (전체 {len(steps)}단계)',
                columns=['순서', '단계', '구분', '이름', '결과', '일시', '의견'], rows=rows, empty='')


def waiting_seats(round_): return list(round_.seats.filter(state='ASKED').select_related('person__user').order_by('created_at', 'id'))


def waiting_in(organization, key): return ApprovalSeat.objects.filter(organization=organization, state='ASKED', round__state='OPEN', round__object_key=key, person__active=True, person__user__is_active=True)


def held_by(person):
    """Open seats, and those whose turn is still to come, of somebody who leaves."""
    return ApprovalSeat.objects.filter(organization_id=person.organization_id, person=person, state__in=['WAITING', 'ASKED'], round__state='OPEN').exclude(kind='REFER').select_related('round')


def hand_over(seat, people):
    """The first of `people` who may take this seat, or None: nobody holds two seats of a step."""
    from .objects import system_get
    key = seat.round.object_key
    obj = system_get(seat.organization, key, seat.round.object_id)
    others = seat.round.seats.all() if key in ONE_STEP else seat.round.seats.filter(step=seat.step)
    out = barred(key, seat.round.status, obj) | {str(x) for x in others.values_list('person_id', flat=True)}
    new = next((x for x in tenancy.handlers(people, obj) if x and x.id != seat.person_id and str(x.id) not in out and able(key, x)), None)
    if new:
        seat.person = new
        seat.save(update_fields=['person'])
    return obj, new
