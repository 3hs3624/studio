"""Steps of a change that the process standard adds (ADR-075). Each is off until its setting or policy says otherwise.

- CAB 순서: with `cab_order` = AFTER the CAB is asked after the change manager approved, and one refusal of the CAB is enough.
- CAB 위원: the members registered for the service of the change (CabMember), a deputy in place of a member who is away. The
  deputy goes before the delegate the member named (CHG-25): `stands_in_cab`. When the absence ends the seat is the member's again. The
  change manager confirms them with the approval. Without registered members the CAB work group votes.
- 계획 변경: with `replan` = ON the assignee takes an approved plan back to 변경계획 while no work has started.
- 긴급 기준: the policy `change.emergency` names what makes a change an emergency, asks for the evidence, and warns when too
  many changes of a month are emergencies.
- 되돌리기 결정: the policy `change.backout` asks for a time in the plan. When it has passed, the assignee chooses to go on,
  which a change manager confirms, or to take the change back, which adds a work order.
- 반영할 구성항목: with `ci_partial` = PICK a partly successful change updates only the configuration items chosen.
- 배포 결과: with `change_results` = ON [배포완료] writes a result for each change, and a change whose deployment failed cannot
  end as a success.
"""
import uuid
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import services as s, tenancy
from .models import CabMember, ChangeApproval, ChangeRequest, Notification, Person, Ticket

ORDER = {'TOGETHER': '변경 관리자와 동시에', 'AFTER': '변경 관리자가 승인한 뒤'}
REASON = {'OPTIONAL': '받지 않음', 'REQUIRED': '1·2등급은 필수'}
SWITCH = {'OFF': '사용 안 함', 'ON': '사용'}
CI_PARTIAL = {'ALL': '예정한 값을 모두 반영', 'PICK': '처리완료할 때 고른 구성항목만 반영'}
KINDS = {'INCIDENT': 'P1·P2 장애 복구', 'SECURITY': '보안 취약점 조치', 'LEGAL': '법규 기한'}
CHOICES = {'CONTINUE': '계속', 'BACKOUT': '복구'}
URGENT = 2  # P1 and P2


def setting(source, name, key='CHANGE'):
    from .incident_rules import setting as read
    return read(source, key, name)


def _cc():
    from . import change_control
    return change_control


def _staged(c):
    from .change_rules import _staged
    return _staged(c)


def _managers(c, *without):
    from .change_rules import _managers
    return _managers(c, *without)


# ---------------------------------------------------------------- CAB

def in_turn(source): return setting(source, 'cab_order') == 'AFTER'


def service_of(c):
    from .objects import values
    return str(values(c.organization, 'CHANGE', c).get('service') or '')


def members(c):
    """[(person who votes, member)] of the committee for the service of the change; None when nobody is registered."""
    from .handover import gone
    rows = tenancy.own(CabMember.objects.filter(organization=c.organization, active=True), tenancy.of(c))
    if not rows.exists(): return None
    out, own = {}, (c.requested_by_id, c.assignee_id)
    for row in _entries(c, rows).values():
        person, seat = row.person, None
        if row.deputy_id and (row.person_id in own or gone(row.person)): person = row.deputy
        elif row.deputy_id and _deputy(c, row): person, seat = row.deputy, row.person
        if not _sits(c, person) or person.id in out and person.id != row.person_id: continue
        person.cab_seat = seat
        out[person.id] = (person, row.person)
    return list(out.values())


def _sits(c, person):
    from .change_control import staff
    return person.active and person.user.is_active and person.id not in (c.requested_by_id, c.assignee_id) and staff(person)


def _entries(c, rows):
    """{person id: entry}; the entry for the service of the change goes before the one for every service."""
    return {row.person_id: row for row in rows.filter(service__in={'', service_of(c)}).select_related('person__user', 'deputy__user').order_by('service', 'created_at')}


def _deputy(c, row):
    """The deputy of a member who handed the changes to a delegate for now, or None: then the delegate decides."""
    from .handover import away, gone
    if gone(row.person) or not away(row.person, 'CHANGE') or not _sits(c, row.deputy) or away(row.deputy, 'CHANGE'): return None
    return row.deputy


def cab_deputy(c, person):
    """Who votes for this member of the CAB now, before any delegate (CHG-25)."""
    rows = tenancy.own(CabMember.objects.filter(organization=c.organization, active=True), tenancy.of(c))
    row = _entries(c, rows.filter(person=person)).get(person.id)
    return _deputy(c, row) if row and row.deputy_id else None


def cab_deputies(person):
    """Everybody registered as the deputy of this member, whatever the service."""
    from .handover import gone
    rows = CabMember.objects.filter(organization_id=person.organization_id, person=person, active=True, deputy__isnull=False).select_related('deputy__user')
    return list({x.deputy_id: x.deputy for x in rows if not gone(x.deputy)}.values())


def stands_in_cab(p, c, member):
    """Whether `p` votes in the CAB for this member now: the deputy, or the delegate where no deputy can."""
    from .delegations import standing_for
    deputy = cab_deputy(c, member)
    return deputy.id == p.id if deputy else member.id in standing_for(p, 'CHANGE')


def absent_members(p):
    """Ids of the people whose place in the CAB `p` may have to fill: those `p` is the deputy or the delegate of."""
    from .delegations import standing_for
    return set(standing_for(p, 'CHANGE')) | set(CabMember.objects.filter(organization_id=p.organization_id, deputy=p, active=True).values_list('person_id', flat=True))


def heard(c, cab, others=()):
    """Who hears that a vote waits: the approvers, the deputies of the CAB, and the delegates of the rest."""
    from .delegations import with_deputies
    found = {x.id: cab_deputy(c, x) for x in cab}
    out = with_deputies([*others, *(x for x in cab if not found[x.id])], 'CHANGE')
    out += [x for person in cab if found[person.id] for x in (person, found[person.id])]
    return list({x.id: x for x in out}.values())


def seat_of(person, taken=()):
    """Whose vote this is: a member who is away keeps the seat and the deputy decides in it, so that both names stay and the
    seat is the member's again when the absence ends. A member who votes for another reason already leaves it to the deputy."""
    member = getattr(person, 'cab_seat', None)
    return member if member and member.id not in taken else person


def member_choices(c):
    found = members(c)
    if found is None:
        from .change_rules import cab_group
        found = [(x, x) for x in cab_group(c).values()]
    return found


def cab_asked(c):
    """The people the CAB can consist of, checked when the approval is asked for."""
    from .change_rules import MIN_CAB
    from .metadata import prop
    found = {x.id: x for x, _ in member_choices(c)}
    if len(found) < MIN_CAB:
        where = 'CAB 위원' if CabMember.objects.filter(organization=c.organization, active=True).exists() else f"CAB(작업그룹 {prop(c.organization, 'change.cab_group')})"
        s.fail('CAB_TOO_SMALL', f'CAB 심의에는 {where}에 등록자와 담당자를 뺀 구성원이 {MIN_CAB}명 이상 있어야 합니다.', 409)
    return found


def cab_ahead(c, rows):
    """The approvers before the CAB are done and the CAB has not been asked yet."""
    from .change_rules import by_risk, cab_votes
    if c.status != 'APPROVAL' or not in_turn(c) or not rows or any(r.part in ('CAB', 'BOTH') for r in rows): return False
    return cab_votes(c) if by_risk(c) else bool(c.cab_review)


def ask_cab(p, c, rows, given):
    """After the approval of the change manager. `given`: the people the manager confirmed, by default everybody proposed.
    A manager who sits on the CAB has voted for both. Returns True while the CAB still has to vote."""
    from .change_rules import MIN_CAB
    from .process_marks import tell
    possible = cab_asked(c)
    if given in (None, []): chosen = dict(possible)
    else:
        if not isinstance(given, list): s.fail('INVALID_FIELD', 'CAB 위원을 확인하십시오.')
        ids = {s.identifier(x) for x in given}
        if ids - set(possible): s.fail('INVALID_APPROVERS', 'CAB 위원으로 등록된 사람 중에서 고르십시오.')
        chosen = {i: possible[i] for i in ids}
        if len(chosen) < MIN_CAB: s.fail('CAB_TOO_SMALL', f'CAB 위원은 {MIN_CAB}명 이상이어야 합니다.', 409)
    voted = {r.approver_id: r for r in rows}
    for i in set(chosen) & set(voted):
        voted[i].part = 'BOTH' if voted[i].part == 'MANAGER' else voted[i].part
        voted[i].save(update_fields=['part'])
    waiting = [seat_of(x, {*voted, *chosen}) for i, x in chosen.items() if i not in voted]
    for person in waiting: ChangeApproval.objects.create(organization=c.organization, change=c, approver=person, round=rows[0].round, part='CAB')
    tell('CHANGE', c, heard(c, waiting), 'CAB 심의 요청', f'{p.display_name}님이 승인했습니다. 변경 계획을 심의하십시오.', skip=p.id)
    return bool(waiting)


def one_refusal(rows):
    """The CAB voted after the change manager: one refusal sends the change back."""
    first = [r.decided_at for r in rows if r.part in ('MANAGER', 'BOTH', 'APPROVER') and r.decision == 'APPROVED' and r.decided_at]
    cab = [r for r in rows if r.part == 'CAB']
    return bool(first and cab and min(r.created_at for r in cab) >= min(first) and any(r.decision == 'REJECTED' for r in cab))


def skip_reason(c, data):
    """Why a change of grade 1 or 2 goes without the CAB."""
    from .change_rules import GRADES
    c.cab_skip_reason = ''
    if c.cab_review is not False or GRADES[c.risk] > 2: return
    c.cab_skip_reason = s.text(data, 'cab_skip_reason', 2000, False)
    if not c.cab_skip_reason and setting(c, 'cab_reason') == 'REQUIRED':
        s.fail('CAB_REASON_REQUIRED', f'변경 등급 {GRADES[c.risk]}등급을 CAB 심의 없이 진행하려면 사유를 입력하십시오.')


# ---------------------------------------------------------------- 허용 목록과 CAB 위원의 두 사람 확인

def reviewed(organization, policy):
    from .policies import value
    return value(organization, policy, 'review') == 'ON'


def propose(p, row, values, request_id, what):
    """The new values wait for another change manager; the present ones stay in force."""
    from .permissions import people_with
    row.pending, row.proposed_by, row.updated_by = values, p, p
    row.save()
    s.record(p, row, 'CHANGE_LIST_PROPOSED', request_id, after=values)
    _tell_list(row, list(people_with(p.organization, 'change.manage').exclude(id=p.id)), f'{what} 승인 요청', f'{p.display_name}님이 {what} 변경을 요청했습니다. 사유: {values.get("reason") or "—"}')


def decide_proposal(p, row, data, request_id, put, what):
    """Another change manager lets the proposed values in, or refuses them."""
    if data['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_FIELD', '승인과 반려 중에서 고르십시오.')
    if row.pending is None: s.fail('INVALID_STATE', '승인을 기다리는 내용이 없습니다.', 409)
    if row.proposed_by_id == p.id: s.fail('SELF_APPROVAL', '요청한 사람은 승인할 수 없습니다. 다른 변경 관리자가 승인합니다.', 403)
    reason, values, asked = s.text(data, 'reason', 500, data['decision'] == 'REJECT'), row.pending, row.proposed_by
    row.pending = row.proposed_by = None
    if data['decision'] == 'APPROVE': put(row, values)
    row.updated_by = p
    row.save()
    s.record(p, row, f"CHANGE_LIST_{'APPROVED' if data['decision'] == 'APPROVE' else 'REJECTED'}", request_id, after=dict(values, decided_reason=reason))
    _tell_list(row, [asked], f"{what} {'승인' if data['decision'] == 'APPROVE' else '반려'}", f'{p.display_name}님이 처리했습니다.' + (f' 사유: {reason}' if reason else ''))


def _tell_list(row, people, what, body):
    """These entries have no screen of their own: the notice opens the settings under the list of changes."""
    for person in tenancy.handlers(people, row):
        Notification.objects.create(organization=row.organization, recipient=person, kind='RECORD_NOTICE', subject=f'[{what}] {_name(row)}'[:200], body=body, link='/work/changes',
                                    object_key='SYSTEM', object_id=row.id, dispatch_key=f'{row.id.hex}v{row.row_version}{what[-2:]}')


def _name(row): return row.person.display_name if isinstance(row, CabMember) else row.name


# ---------------------------------------------------------------- CAB 위원 목록

def member_data(row):
    return dict(id=str(row.id), service=row.service, person_id=str(row.person_id), person=row.person.display_name, deputy_id=str(row.deputy_id or ''), deputy=row.deputy.display_name if row.deputy_id else '',
                active=row.active, pending=row.pending, proposed_by=row.proposed_by.display_name if row.proposed_by_id else '', version=row.row_version)


def _put_member(row, values):
    row.deputy_id = uuid.UUID(values['deputy_id']) if values.get('deputy_id') else None
    row.active = values['active']


def save_member(p, data, request_id, target):
    cc = _cc()
    cc.require_manager(p)
    row = CabMember.objects.select_for_update().filter(organization=p.organization, id=target).first() if target else None
    if target:
        if not row: s.fail('NOT_FOUND', 'CAB 위원을 찾을 수 없습니다.', 404)
        s.version(row, data)
        row.row_version += 1
        if 'decision' in data:
            s.check_fields(data, ['decision', 'reason', 'expected_version'], ['decision', 'expected_version'])
            decide_proposal(p, row, data, request_id, _put_member, 'CAB 위원')
            return member_data(row), 200
    s.check_fields(data, ['service', 'person_id', 'deputy_id', 'active', 'reason', 'expected_version'], ['reason', 'expected_version'] if row else ['person_id', 'reason', 'expected_version'])
    if row and any(k in data and str(data[k] or '') != str(getattr(row, k) or '') for k in ('service', 'person_id')): s.fail('INVALID_FIELD', '서비스와 위원은 바꿀 수 없습니다. 새 위원으로 등록하십시오.')
    if row is None:
        if data['expected_version'] != 0: s.fail('INVALID_VERSION', '새 위원은 expected_version 0입니다.')
        person, service = cc._person(p, data['person_id'], 'CAB 위원'), s.text(data, 'service', 100, False)
        if not cc.staff(person): s.fail('INVALID_PERSON', f'{person.display_name}에게 변경을 볼 권한이 없습니다.')
        if CabMember.objects.filter(organization=p.organization, tenant_id=tenancy.current(), service=service, person=person).exists(): s.fail('DUPLICATE', '같은 서비스에 이미 등록된 위원입니다.', 409)
        row = CabMember(organization=p.organization, service=service, person=person, active=False)
    deputy = cc._person(p, data['deputy_id'], '대리자') if data.get('deputy_id') else row.deputy if 'deputy_id' not in data else None
    if deputy and deputy.id == row.person_id: s.fail('INVALID_PERSON', '위원과 대리자는 다른 사람이어야 합니다.')
    if deputy and not cc.staff(deputy): s.fail('INVALID_PERSON', f'{deputy.display_name}에게 변경을 볼 권한이 없습니다.')
    active = data.get('active', True if row._state.adding else row.active)
    if type(active) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
    values = dict(deputy_id=str(deputy.id) if deputy else '', active=active, reason=s.text(data, 'reason', 500))
    if reviewed(p.organization, 'change.cab_members'): propose(p, row, values, request_id, 'CAB 위원')
    else:
        _put_member(row, values)
        row.updated_by = p
        row.save()
        s.record(p, row, 'CAB_MEMBER_SAVED', request_id, after=dict(values, person=str(row.person_id), service=row.service))
    return member_data(CabMember.objects.select_related('person', 'deputy', 'proposed_by').get(id=row.id)), 200 if target else 201


# ---------------------------------------------------------------- 계획 변경

def begun(c):
    """A work order was started, also when that was before the planned time and the change does not show 작업 중 yet."""
    return c.work_orders.filter(status__in=['IN_PROGRESS', 'DONE']).exists()


def can_replan(c):
    """While the approval runs or before the first work order starts; a plan run by a workflow follows the workflow."""
    if c.status not in ('APPROVAL', 'SCHEDULED') or setting(c, 'replan') != 'ON' or _staged(c): return False
    return not begun(c)


def replan(c):
    ChangeApproval.objects.filter(change=c, decision='PENDING').update(decision='REJECTED', reason='계획 변경으로 회수', decided_at=timezone.now())
    c.freeze_override, c.conflict_override = None, ''


# ---------------------------------------------------------------- 긴급 변경의 기준

def criteria(source):
    """The grounds of an emergency that are open to this organization, or {} while the policy is off."""
    from .policies import values
    given = values(source, 'change.emergency')
    return {k: v for k, v in KINDS.items() if given[k.lower()] == 'ON'} if given['use'] == 'ON' else {}


def settle_emergency(p, c, data):
    """Part of choosing the type 긴급."""
    open_ = criteria(c)
    if c.type != 'EMERGENCY' or not open_:
        c.emergency_kind = c.emergency_ref = ''
        return
    kind, ref = data.get('emergency_kind') or c.emergency_kind, s.text(data, 'emergency_ref', 500, False) or c.emergency_ref
    if kind not in open_: s.fail('EMERGENCY_CRITERIA', '긴급 변경의 기준을 고르십시오: ' + ', '.join(open_.values()) + '. 기준에 맞지 않으면 일반 변경으로 진행하십시오.')
    if not ref: s.fail('EMERGENCY_EVIDENCE', '원인이 된 장애 번호를 입력하십시오.' if kind == 'INCIDENT' else '긴급으로 처리하는 근거를 입력하십시오.')
    if kind == 'INCIDENT':
        found = Ticket.objects.filter(organization=c.organization, type='INCIDENT', number__iexact=ref).select_related('incident').first()
        if not found or found.incident.priority > URGENT: s.fail('EMERGENCY_EVIDENCE', 'P1 또는 P2 장애의 번호를 입력하십시오.')
        ref = found.number
    c.emergency_kind, c.emergency_ref = kind, ref


def watch_ratio(c):
    """Tells the change managers once a month that too many of the changes received are emergencies."""
    from .permissions import people_with
    from .policies import value
    from .process_marks import tell
    limit = value(c, 'change.emergency', 'percent')
    if not limit or c.type != 'EMERGENCY': return
    now = timezone.localtime()
    start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    from .models import ChangeHistory
    received = ChangeHistory.objects.filter(organization=c.organization, object_key='CHANGE', from_status='DRAFT', to_status='ASSESSMENT', created_at__gte=start).values('object_id')
    several = tenancy.several(c.organization_id)
    with tenancy.only(tenancy.of(c) if several else None):  # each customer has its own ratio
        rows = ChangeRequest.objects.filter(organization=c.organization, id__in=received).exclude(status='CANCELLED')
        total, urgent = rows.count(), rows.filter(type='EMERGENCY').count()
    key = f'emergency-ratio-{now:%Y%m}' + (f'-{tenancy.of(c).hex[:16]}' if several else '')
    if not total or urgent * 100 <= limit * total or Notification.objects.filter(organization=c.organization, dispatch_key=key).exists(): return
    tell('CHANGE', c, list(people_with(c.organization, 'change.manage')), '긴급 변경 비율 경고', f'{now:%Y-%m}에 접수한 변경 {total}건 가운데 긴급이 {urgent}건({urgent * 100 // total}%)입니다. 기준은 {limit}%입니다.', dispatch=key)


# ---------------------------------------------------------------- 되돌리기 결정

def backout_mode(c):
    """'' (not asked), 'OPTIONAL' or 'REQUIRED' for this change."""
    from .change_rules import GRADES
    from .policies import value
    mode = value(c, 'change.backout', 'use')
    return '' if mode == 'OFF' else 'REQUIRED' if mode == 'REQUIRED' and GRADES[c.risk] < 3 else 'OPTIONAL'


def settle_time(c, data):
    """Part of [계획완료], after the window of the work is settled."""
    mode = backout_mode(c)
    c.backout_choice, c.backout_reason, c.backout_chosen_at, c.backout_confirmed_by = '', '', None, None
    if not mode:
        c.decide_by = None
        return
    if 'decide_by' in data: c.decide_by = _cc().moment(data['decide_by'], 'decide_by')
    if not c.decide_by:
        if mode == 'REQUIRED': s.fail('DECIDE_BY_REQUIRED', '되돌리기 결정 시각을 입력하십시오. 이 시각이 지나도 끝나지 않으면 계속할지 복구할지 정합니다.')
        return
    if not c.planned_start < c.decide_by < c.planned_end: s.fail('INVALID_WINDOW', '되돌리기 결정 시각은 작업 시작 예정과 종료 예정 사이여야 합니다.')


def undecided(c, now=None): return bool(c.decide_by and not c.backout_choice and c.status in ('SCHEDULED', 'IMPLEMENTING') and c.decide_by <= (now or timezone.now()))
def unconfirmed(c): return c.backout_choice == 'CONTINUE' and not c.backout_confirmed_by_id and c.status in ('SCHEDULED', 'IMPLEMENTING')


def may_confirm(p, c):
    """A change manager other than the assignee and the requester, unless there is nobody else."""
    if not unconfirmed(c) or not _cc().change_manager(p): return False
    others = _managers(c)
    from .admin_access import permitted_only
    return any(x.id == p.id for x in others) or all(permitted_only(x, 'change.manage') for x in others)  # nobody waits for admin (ADR-107)


def decide(p, c, data, request_id):
    """[되돌리기 결정]: go on, or take the change back with a work order."""
    from .process_marks import tell
    choice, reason = data.get('backout_choice'), s.text(data, 'reason', 2000)
    if choice not in CHOICES: s.fail('INVALID_FIELD', '계속과 복구 중에서 고르십시오.')
    c.backout_choice, c.backout_reason, c.backout_chosen_at, c.backout_confirmed_by = choice, reason, timezone.now(), None
    if choice == 'BACKOUT':
        from .change_work import add_work, uses_orders
        from .work_bundles import room
        if uses_orders(c):
            room(c, 1)
            add_work(p, 'CHANGE', c, request_id, title=f'원복: {c.title}'[:200], instructions=c.backout_plan.strip() or reason, group=c.group, assignee=c.assignee)
        tell('CHANGE', c, _managers(c), '변경 복구 결정', f'{p.display_name}님이 복구하기로 했습니다.\n사유: {reason}', skip=p.id)
    else: tell('CHANGE', c, _managers(c) or [p], '계속 진행 확인 요청', f'되돌리기 결정 시각이 지난 변경을 계속 진행하려고 합니다. 확인하십시오.\n사유: {reason}', skip=p.id)
    return f'되돌리기 결정: {CHOICES[choice]}. {reason}'


def confirm(p, c):
    from .process_marks import tell
    c.backout_confirmed_by = p
    tell('CHANGE', c, [c.assignee], '계속 진행 확인', f'{p.display_name}님이 계속 진행을 확인했습니다.', skip=p.id)
    return f'계속 진행 확인: {p.display_name}'


def check_decided(c, last):
    """[처리완료]: work that ran past the time needs the decision, and going on needs the change manager."""
    if undecided(c, last or timezone.now()): s.fail('BACKOUT_DECISION_REQUIRED', '되돌리기 결정 시각이 지났습니다. [되돌리기 결정]에서 계속이나 복구를 먼저 고르십시오.', 409)
    if unconfirmed(c): s.fail('CONTINUE_NOT_CONFIRMED', '계속 진행을 변경 관리자가 아직 확인하지 않았습니다.', 409)


# ---------------------------------------------------------------- 부분 성공의 구성 정보 반영

def asks_items(c): return setting(c, 'ci_partial') == 'PICK' and c.ci_updates.filter(status='PENDING').exists()


def choose_items(c, outcome, data):
    """Which configuration items of a partly successful change are updated when it closes."""
    rows = c.ci_updates.filter(status='PENDING')
    rows.update(chosen=None)
    if outcome != 'PARTIAL' or not asks_items(c): return
    raw = data.get('apply_ci_ids')
    if not isinstance(raw, list): s.fail('CI_CHOICE_REQUIRED', '부분 성공이면 값을 반영할 구성항목을 고르십시오. 반영할 것이 없으면 비워 두십시오.')
    ids = {s.identifier(x) for x in raw}
    if ids - set(rows.values_list('ci_id', flat=True)): s.fail('INVALID_FIELD', '구성정보 변경이 예정된 구성항목 중에서 고르십시오.')
    rows.update(chosen=False)
    rows.filter(ci_id__in=ids).update(chosen=True)


# ---------------------------------------------------------------- 배포 결과와 변경 결과

def shares_results(r): return setting(r, 'change_results', 'RELEASE') == 'ON'


def _going(r): return r.changes.exclude(status__in=['CANCELLED', 'REJECTED'])


def share_results(r, data):
    """[배포완료]: the result of each change of the release. The changes that are not named succeeded."""
    if not shares_results(r): return
    named = {}
    for name, outcome in (('partial_change_ids', 'PARTIAL'), ('failed_change_ids', 'FAILED')):
        raw = data.get(name) or []
        if not isinstance(raw, list): s.fail('INVALID_FIELD', '포함된 변경의 결과를 확인하십시오.')
        for x in raw:
            if s.identifier(x) in named: s.fail('INVALID_FIELD', '한 변경은 한 가지 결과로만 고르십시오.')
            named[s.identifier(x)] = outcome
    rows = {c.id: c for c in _going(r).select_for_update(of=('self',))}
    if set(named) - set(rows): s.fail('INVALID_FIELD', '이 릴리스에 포함된 변경 중에서 고르십시오.')
    if r.outcome == 'SUCCESSFUL' and named: s.fail('INVALID_OUTCOME', '실패하거나 부분 성공한 변경이 있으면 배포 결과는 부분 성공이나 실패입니다.')
    if r.outcome == 'PARTIAL' and not named: s.fail('CHANGE_RESULTS_REQUIRED', '부분 성공이면 실패했거나 부분 성공한 변경을 고르십시오.')
    for c in rows.values():
        c.deploy_outcome = 'FAILED' if r.outcome == 'FAILED' else named.get(c.id, 'SUCCESSFUL')
        s.bump(c)


def check_deployed(c, outcome):
    """[처리완료] of a change that is deployed by a release."""
    r = c.release
    if not r or r.status == 'CANCELLED' or not shares_results(r): return
    if r.status not in ('DEPLOY_REVIEW', 'CLOSED'): s.fail('RELEASE_NOT_DEPLOYED', f'포함된 릴리스 {r.number}의 배포가 끝난 뒤에 처리를 완료할 수 있습니다.', 409)
    if outcome == 'SUCCESSFUL' and c.deploy_outcome == 'FAILED': s.fail('DEPLOY_FAILED', '배포가 실패했거나 되돌린 변경은 결과를 성공으로 끝낼 수 없습니다.', 409)


# ---------------------------------------------------------------- 동결 기간

def freeze_warns(c):
    from .policies import value
    return value(c, 'change.freeze', 'mode') == 'WARN'


def tell_frozen(p, f):
    """The assignees of the changes a new freeze touches."""
    from .process_marks import tell
    if not f.active: return
    rows = ChangeRequest.objects.filter(organization=f.organization, status__in=['ASSESSMENT', 'APPROVAL', 'SCHEDULED'], planned_start__lt=f.ends_at, planned_end__gt=f.starts_at)
    for c in rows.exclude(type='EMERGENCY').select_related('assignee', 'requested_by')[:200]:
        tell('CHANGE', c, [c.assignee or c.requested_by], '변경 동결 기간과 겹침', f'동결 기간 "{f.name}"({timezone.localtime(f.starts_at):%Y-%m-%d %H:%M} ~ {timezone.localtime(f.ends_at):%Y-%m-%d %H:%M})과 작업 일정이 겹칩니다. 일정을 확인하십시오.', skip=p.id)


# ---------------------------------------------------------------- screens

def screen_data(p, c, d):
    from .change_rules import GRADES
    asked = backout_mode(c)
    d.update(emergency_kind=c.emergency_kind, emergency_kind_label=KINDS.get(c.emergency_kind, ''), emergency_ref=c.emergency_ref, ask_criteria=bool(criteria(c)), cab_skip_reason=c.cab_skip_reason,
             ask_skip_reason=bool(d.get('ask_cab')) and GRADES[c.risk] < 3 and setting(c, 'cab_reason') == 'REQUIRED', need_decide_by=asked == 'REQUIRED', may_decide_by=asked == 'OPTIONAL',
             decide_by=c.decide_by.isoformat() if c.decide_by else None, backout_choice=c.backout_choice, backout_choice_label=CHOICES.get(c.backout_choice, ''), backout_reason=c.backout_reason,
             backout_confirmed_by=c.backout_confirmed_by.display_name if c.backout_confirmed_by_id else '', ask_items=c.status in ('SCHEDULED', 'IMPLEMENTING') and asks_items(c),
             deploy_outcome=c.deploy_outcome, confirms_cab=confirms_cab(p, c))
    from .approval_lines import find
    line = find('CHANGE', 'APPROVAL', c, ('cab',)) if c.status == 'ASSESSMENT' else None
    d['line_name'] = line.definition.name if line else ''
    if line: d['name_approvers'] = False  # the line names them
    return d


def confirms_cab(p, c):
    """This approval opens the review of the CAB, so its members are confirmed here."""
    from .approval_lines import confirms_cab as line_confirms, open_round
    if c.status == 'APPROVAL' and open_round('CHANGE', c): return bool(line_confirms(p, 'CHANGE', c))
    if c.status != 'APPROVAL' or not in_turn(c): return False
    rows = list(ChangeApproval.objects.filter(change=c, round=_cc().current_round(c)))
    from .change_rules import open_vote
    mine = open_vote(p, c, rows)
    return bool(mine and mine.part in ('MANAGER', 'APPROVER') and cab_ahead(c, rows) and (mine.part == 'MANAGER' or sum(r.decision == 'PENDING' for r in rows) == 1))


# ---------------------------------------------------------------- scheduled notices

RECENT = timedelta(days=1)  # a job that starts late, or for the first time, stays silent about old dates


def times(now=None):
    """시작 시각 도래, 작업 지연, 되돌리기 결정 시각: once for each date of a change, a work order or a release (J-06, J-21)."""
    from .change_work import OPEN_WORK
    from .models import ChangeWorkOrder, Release
    from .record_deadlines import _each, _once
    now = now or timezone.now()
    since = now - RECENT
    at = lambda v: f'{timezone.localtime(v):%Y-%m-%d %H:%M}'

    def change(c):
        sent = 0
        workers = [w.assignee for w in c.work_orders.filter(status__in=OPEN_WORK).select_related('assignee__user') if w.assignee_id]
        if since < c.planned_start <= now: sent += _once('CHANGE', c, [c.assignee, *workers], '작업 시작 시각', f'예정한 시작 시각({at(c.planned_start)})이 되었습니다.', 'start', c.planned_start.isoformat())
        if since < c.planned_end <= now: sent += _once('CHANGE', c, [c.assignee, *_managers(c)], '작업 지연', f'예정한 종료 시각({at(c.planned_end)})이 지났습니다. 진행 상황을 확인하십시오.', 'end', c.planned_end.isoformat())
        if undecided(c, now) and c.decide_by > since: sent += _once('CHANGE', c, [c.assignee, *_managers(c)], '되돌리기 결정', f'되돌리기 결정 시각({at(c.decide_by)})이 되었습니다. 계속할지 복구할지 고르십시오.', 'decide', c.decide_by.isoformat())
        return sent

    def work(w):
        owner = w.parent.assignee
        return _once('WORK_ORDER', w, [x for x in (w.assignee, owner) if x], '작업 지연', f'예정한 종료 시각({at(w.planned_end)})이 지났습니다.', 'end', w.planned_end.isoformat())

    def release(r):
        sent = 0
        if r.planned_start and since < r.planned_start <= now: sent += _once('RELEASE', r, [r.owner], '배포 시작 시각', f'예정한 배포 시작 시각({at(r.planned_start)})이 되었습니다.', 'start', r.planned_start.isoformat())
        if r.planned_end and since < r.planned_end <= now: sent += _once('RELEASE', r, [r.owner], '배포 지연', f'예정한 배포 종료 시각({at(r.planned_end)})이 지났습니다.', 'end', r.planned_end.isoformat())
        return sent
    due = lambda *names: _due(names, since, now)
    return (_each(ChangeRequest.objects.filter(status__in=['SCHEDULED', 'IMPLEMENTING']).filter(due('planned_start', 'planned_end', 'decide_by')).select_related('organization', 'assignee__user'), change)
            + _each(ChangeWorkOrder.objects.filter(status__in=OPEN_WORK).filter(due('planned_end')), work)
            + _each(Release.objects.filter(status='DEPLOYMENT').filter(due('planned_start', 'planned_end')).select_related('organization', 'owner__user'), release))


def _due(names, since, now):
    found = Q()
    for name in names: found |= Q(**{f'{name}__gt': since, f'{name}__lte': now})
    return found


def not_started(obj, now=None):
    """예정 시작 전: approved, and its time has not come."""
    return obj.status in ('SCHEDULED', 'DEPLOYMENT') and bool(obj.planned_start and obj.planned_start > (now or timezone.now()))
