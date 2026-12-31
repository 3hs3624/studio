"""Rules of the standard process for changes (ADR-070), switched by settings of the workflow stages.

- 유형: with `type_at` = RECEIVE the change manager settles the type by [접수]. With `allowed_list` = ON a 단순 change has to be
  one of the pre-approved kinds of work (PreApprovedChange) that is valid on that day.
- 동결 기간: `freeze_exception` = MANAGER lets a change manager go on with a reason, besides emergency changes.
- 승인선: with `approval_line` = RISK nobody is named by hand. Low: one change manager. Medium: one change manager and more
  than half of the CAB. High: one change manager and the whole CAB. The CAB is the work group of the system property
  `change.cab_group`. The requester and the assignee are never in the line.
- CAB 심의 여부: with `cab_review` = ASK [계획완료] asks 예 or 아니오, and the answer goes before the approval line. 예: the CAB votes
  too, whatever the risk (high: everybody, else more than half). 아니오: no CAB. The rest of the line stays as it is set. The change
  grade (1 to 3, from the risk) suggests the answer: 예 for grades 1 and 2, 아니오 for grade 3. OFF: the CAB never votes.
- 사후 결재: with `post_approval` = EMERGENCY an emergency change goes from [처리완료] to its own approval stage: first somebody of
  the work group other than the assignee, then an approver of the requesting department. Refused, it goes back to 처리.
- 사후검토: with `reviewer` = OTHER the assignee does not review a medium or high risk or emergency change.

A change run by an executable workflow follows the approval steps of that workflow; it never enters 사후 결재.
"""
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo

from django.db import transaction
from django.utils import timezone

from . import services as s
from .incident_rules import setting as _setting
from .models import (BusinessCalendar, ChangeApproval, ChangeRequest, Group, GroupDepartment, Membership, Notification, Organization, Person,
                     PreApprovedChange, RecordReturn, CHANGE_TYPES)

TYPE_AT = {'REGISTER': '등록할 때 선택', 'RECEIVE': '접수할 때 변경 관리자가 확정'}
ALLOWED_LIST = {'OFF': '누구나 선택', 'ON': '허용 목록에 있는 작업만'}
FREEZE = {'EMERGENCY': '긴급 변경만', 'MANAGER': '긴급 변경, 변경 관리자가 사유를 적은 변경'}
LINE = {'NAMED': '계획완료할 때 승인자를 지정', 'RISK': '위험도별 자동 구성(변경 관리자, CAB)'}
CAB_REVIEW = {'AUTO': '묻지 않음 · 승인선 설정을 따름', 'ASK': '사용 · 계획완료할 때 예·아니오 선택(기본값 1·2등급 예, 3등급 아니오)', 'OFF': '사용 안 함 · CAB 없이 승인'}
GRADES = {'HIGH': 1, 'MEDIUM': 2, 'LOW': 3}  # 변경 등급, from the risk
NO_SELF = {'REQUESTER': '등록자', 'BOTH': '등록자와 담당자'}
POST = {'OFF': '사용 안 함', 'EMERGENCY': '긴급 변경만'}
REVIEWER = {'ANY': '제한 없음', 'OTHER': '위험도 중·상과 긴급은 담당자가 아닌 변경 관리자'}
PARTS = {'APPROVER': '', 'MANAGER': '변경 관리자', 'CAB': 'CAB', 'BOTH': '변경 관리자·CAB', 'OPERATION': '운영 검토', 'FINAL': '최종 승인'}
MIN_CAB = 2
RETURNS_TO_REPORT = 2


def setting(organization, name, default=None): return _setting(organization, 'CHANGE', name, default)


def _staged(c):
    from .stages import active, engine_moves
    return engine_moves('CHANGE', c.id) or active(c.organization, 'CHANGE', c.id) is not None


# ---------------------------------------------------------------- type and the allowed list

def at_receipt(organization): return setting(organization, 'type_at') == 'RECEIVE'
def listed(organization): return setting(organization, 'allowed_list') == 'ON'
def reports_start(organization): return setting(organization, 'post_approval') == 'EMERGENCY'


def unasked(organization):
    """Inputs of the change commands that the settings do not use."""
    out = set() if at_receipt(organization) else {'type'}
    if not listed(organization): out.add('pre_approved_id')
    if not reports_start(organization): out |= {'emergency_reason', 'start_report'}
    if setting(organization, 'approval_line') == 'RISK': out.add('approver_ids')
    if not asks_cab(organization): out |= {'cab_review', 'cab_skip_reason'}
    from .change_steps import criteria
    if not criteria(organization): out |= {'emergency_kind', 'emergency_ref'}
    return out


def valid_work(organization, day=None):
    day = day or timezone.localdate()
    return PreApprovedChange.objects.filter(organization=organization, active=True, valid_from__lte=day, valid_until__gte=day).order_by('name')


def work_data(row):
    return dict(id=str(row.id), name=row.name, description=row.description, implementation_plan=row.implementation_plan, backout_plan=row.backout_plan,
                valid_from=row.valid_from.isoformat(), valid_until=row.valid_until.isoformat(), active=row.active, pending=row.pending,
                proposed_by=row.proposed_by.display_name if row.proposed_by_id else '', version=row.row_version)


def save_work(p, data, request_id, target):
    """An entry of the list of 단순 changes; only a change manager."""
    from .change_control import require_manager
    require_manager(p)
    from .change_steps import decide_proposal, propose, reviewed
    fields = ['name', 'description', 'implementation_plan', 'backout_plan', 'valid_from', 'valid_until', 'active', 'reason', 'expected_version', *(['decision'] if target else [])]
    s.check_fields(data, fields, (['decision', 'expected_version'] if 'decision' in data else ['reason', 'expected_version']) if target else ['name', 'valid_from', 'valid_until', 'reason', 'expected_version'])
    if target:
        row = PreApprovedChange.objects.select_for_update().filter(organization=p.organization, id=target).first()
        if not row: s.fail('NOT_FOUND', '허용 목록에 없는 작업입니다.', 404)
        s.version(row, data)
        row.row_version += 1
        if 'decision' in data:
            decide_proposal(p, row, data, request_id, _put_work, '단순 변경 허용 목록')
            return work_data(row), 200
    else:
        if data['expected_version'] != 0: s.fail('INVALID_VERSION', '새 항목은 expected_version 0입니다.')
        row = PreApprovedChange(organization=p.organization)
    before = work_data(row) if target else None
    for name, size, required in (('name', 200, True), ('description', 2000, False), ('implementation_plan', 20000, False), ('backout_plan', 20000, False)):
        if name in data: setattr(row, name, s.text(data, name, size, required))
    for name in ('valid_from', 'valid_until'):
        if name in data: setattr(row, name, _day(data[name]))
    if row.valid_until < row.valid_from: s.fail('INVALID_WINDOW', '유효 종료일은 시작일 이후여야 합니다.')
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
        row.active = data['active']
    if reviewed(p.organization, 'change.allowed'):  # the present values stay until another change manager agrees
        values = {k: v for k, v in work_data(row).items() if k in WORK_FIELDS}
        if target: row.refresh_from_db(fields=WORK_FIELDS)
        else: row.active = False
        propose(p, row, dict(values, reason=s.text(data, 'reason', 500)), request_id, '단순 변경 허용 목록')
        return work_data(row), 200 if target else 201
    row.updated_by = p
    row.save()
    s.record(p, row, 'PRE_APPROVED_CHANGE_SAVED', request_id, before=before, after=dict(work_data(row), reason=s.text(data, 'reason', 500)))
    return work_data(row), 200 if target else 201


WORK_FIELDS = ['name', 'description', 'implementation_plan', 'backout_plan', 'valid_from', 'valid_until', 'active']


def _put_work(row, values):
    for name in WORK_FIELDS: setattr(row, name, _day(values[name]) if name.startswith('valid_') else values[name])


def _day(raw):
    from datetime import date
    try: return date.fromisoformat(raw)
    except (TypeError, ValueError): s.fail('INVALID_FIELD', '유효 기간의 날짜 형식을 확인하십시오.')


def settle_type(p, c, data):
    """Part of [접수]: the type, and what a type needs to be used. Returns the text of the status history."""
    from .change_control import change_manager
    from .process_marks import transferred_in
    given, before = data.get('type') or '', c.type
    if not at_receipt(c):
        if given and given != c.type: s.fail('INVALID_FIELD', '변경 유형은 접수할 때 정하지 않습니다(워크플로우 설정). 변경 내용을 수정하십시오.')
        given = c.type
    else:
        if not change_manager(p) and not _staged(c): s.fail('FORBIDDEN', '변경 유형은 변경 관리자가 접수하면서 확정합니다.', 403)
        if not given: s.fail('TYPE_REQUIRED', '변경 유형을 선택하십시오.')
        if given != c.type and transferred_in('CHANGE', c): s.text(data, 'reason', 10000)  # somebody chose the type when the record was made
    set_type(p, c, given, data)
    return '' if c.type == before else _type_text(before, c.type)


def _type_text(before, after):
    from .change_views import TYPE_LABELS
    return f'변경 유형: {TYPE_LABELS[before]} → {TYPE_LABELS[after]}.'


def set_type(p, c, kind, data):
    if kind not in CHANGE_TYPES: s.fail('INVALID_FIELD', '변경 유형을 확인하십시오.')
    org, raw = c.organization, data.get('pre_approved_id')
    if kind != 'STANDARD' or not listed(c): c.pre_approved = None
    elif raw or not c.pre_approved_id:
        row = valid_work(org).filter(id=s.identifier(raw)).first() if raw else None
        if not row: s.fail('NOT_PRE_APPROVED', '단순 변경은 허용 목록에서 유효한 작업을 골라야 합니다. 목록에 없으면 일반 변경으로 진행하십시오.', 409)
        c.pre_approved = row
        for name in ('implementation_plan', 'backout_plan'):
            if not getattr(c, name).strip(): setattr(c, name, getattr(row, name))
    c.type = kind
    if kind != 'EMERGENCY' or not reports_start(c): c.emergency_reason = c.start_report = ''
    else:
        for name, label in (('emergency_reason', '긴급 사유'), ('start_report', '착수 보고(누구에게, 언제)')):
            if data.get(name): setattr(c, name, s.text(data, name, 4000))
            if not getattr(c, name): s.fail('EMERGENCY_RECORD_REQUIRED', f'긴급 변경은 {label}을(를) 적어야 합니다.')
    from .change_steps import settle_emergency
    settle_emergency(p, c, data)


def change_type(p, c, kind, data):
    """The type corrected in the plan. Once a change manager has settled it, only a change manager changes it, with a reason."""
    if kind == c.type:
        if any(data.get(n) for n in ('pre_approved_id', 'emergency_reason', 'start_report', 'emergency_kind', 'emergency_ref')): set_type(p, c, kind, data)
        return
    before, settled = c.type, at_receipt(c) and c.status not in ('DRAFT', 'RETURNED')
    if settled:
        from .change_control import require_manager
        require_manager(p)
    reason = s.text(data, 'reason', 2000, required=settled)
    if c.status in ('DRAFT', 'RETURNED') and not settled: c.type = kind  # what the type needs is checked by [접수]
    else: set_type(p, c, kind, data)
    from .change_control import history
    history(p, 'CHANGE', c, c.status, f'{_type_text(before, kind)} {reason}'.strip())


def check_allowed(c):
    """[계획완료] of a 단순 change: its entry of the list is still valid."""
    if c.type == 'STANDARD' and listed(c) and not valid_work(c.organization).filter(id=c.pre_approved_id).exists():
        s.fail('NOT_PRE_APPROVED', '허용 목록의 유효 기간이 지났거나 사용이 중지된 작업입니다. 유형을 일반으로 바꾸거나 목록을 갱신하십시오.', 409)


# ---------------------------------------------------------------- freeze

def freeze_blocks(p, c, blocked, reason):
    """True when the freeze windows stop the change; a change manager's reason is kept with the change."""
    if not blocked:
        c.freeze_override = None
        return False
    from .change_steps import freeze_warns
    if freeze_warns(c) and not reason:
        c.freeze_override = dict(ids=[str(f.id) for f in blocked], names=[f.name for f in blocked], reason='동결 기간과 겹친다는 경고를 보고 진행', by=p.display_name)
        return False
    if setting(c, 'freeze_exception') != 'MANAGER' or not reason: return True
    from .change_control import require_manager
    require_manager(p)
    c.freeze_override = dict(ids=[str(f.id) for f in blocked], names=[f.name for f in blocked], reason=reason, by=p.display_name)
    return False


def not_accepted(c, rows):
    """Freeze windows nobody has given a reason for."""
    known = set((c.freeze_override or {}).get('ids', []))
    from .change_steps import freeze_warns
    if freeze_warns(c): return []
    return [f for f in rows if str(f.id) not in known]


# ---------------------------------------------------------------- approval line

def by_risk(organization): return setting(organization, 'approval_line') == 'RISK'


def asks_cab(c):
    """True when [계획완료] asks CAB 심의 여부. `c` is a change, or the organization for the setting alone."""
    return setting(c, 'cab_review') == 'ASK' and not (isinstance(c, ChangeRequest) and _staged(c))


def cab_votes(c):
    """Whether the CAB joins an approval by risk: the answer, else the setting and the grade."""
    if c.cab_review is not None: return c.cab_review
    return setting(c, 'cab_review') != 'OFF' and GRADES[c.risk] < 3


def settle_cab(c, data):
    """Part of [계획완료]: keeps the answer. Returns the text of the status history."""
    given = data.get('cab_review') or ''
    if not asks_cab(c):
        if given: s.fail('INVALID_FIELD', 'CAB 심의 여부는 선택하지 않습니다(워크플로우 설정).')
        c.cab_review, c.cab_skip_reason = None, ''
        return ''
    if given not in ('Y', 'N'): s.fail('CAB_REVIEW_REQUIRED', 'CAB 심의 여부를 예 또는 아니오로 선택하십시오.')
    c.cab_review = given == 'Y'
    from .change_steps import skip_reason
    skip_reason(c, data)
    return f"CAB 심의: {'예' if c.cab_review else '아니오'}." + (f' 사유: {c.cab_skip_reason}' if c.cab_skip_reason else '')


def refused_as_self(p, c):
    return p.id == c.requested_by_id or p.id == c.assignee_id and (setting(c, 'self_approval') == 'BOTH' or c.status == 'POST_APPROVAL')


def open_vote(p, c, rows):
    """The next open vote this person may give: their own, or that of an approver they stand in for (ADR-120)."""
    from .delegations import own_allowed, standing_for
    own = refused_as_self(p, c)
    found = None if own else next((r for r in rows if r.approver_id == p.id and r.decision == 'PENDING'), None)
    if found or own and not own_allowed(c): return found
    from .change_steps import absent_members, stands_in_cab
    stood, absent = standing_for(p, 'CHANGE'), absent_members(p)
    return next((r for r in rows if r.decision == 'PENDING' and r.approver_id in absent
                 and (stands_in_cab(p, c, r.approver) if r.part in ('CAB', 'BOTH') else r.approver_id in stood)), None)


def _managers(c, *without):
    from .permissions import people_with
    return list(people_with(c.organization, 'change.manage').exclude(id__in=[x for x in (c.requested_by_id, c.assignee_id, *without) if x]))


def _members(group_ids, c, managers_only=False, without=()):
    """People of work groups who may open changes, without the requester and the assignee."""
    from .change_control import staff
    found = Person.objects.filter(membership__group_id__in=group_ids, active=True, user__is_active=True, **({'membership__manager': True} if managers_only else {}))
    return [x for x in found.exclude(id__in=[x for x in (c.requested_by_id, c.assignee_id, *without) if x]).distinct() if staff(x)]


def line(c):
    """[(person, part)] of the approval by risk. With the CAB after the change manager, the CAB is asked by change_steps."""
    managers = {x.id: x for x in _managers(c)}
    if not managers: s.fail('NO_APPROVER', '등록자와 담당자가 아닌 변경 관리자가 없어 승인을 요청할 수 없습니다.', 409)
    if not cab_votes(c): return [(x, 'MANAGER') for x in managers.values()]
    from .change_steps import cab_asked, in_turn, seat_of
    cab = cab_asked(c)
    if in_turn(c): return [(x, 'MANAGER') for x in managers.values()]
    from .admin_access import without
    regular = {x.id for x in without(managers.values(), permission='change.manage')}
    extra = [(x, 'MANAGER') for i, x in managers.items() if i not in regular and i not in cab]  # admin may decide, and nobody waits for it (ADR-107)
    managers = {i: x for i, x in managers.items() if i in regular or i in cab}
    if not set(managers) - set(cab):  # everybody is in the CAB: each vote counts for both
        taken = {*cab, *(x.id for x, _ in extra)}
        return [(x, 'BOTH') if i in managers else (seat_of(x, taken), 'CAB') for i, x in cab.items()] + extra
    taken = {*managers, *(x.id for x, _ in extra), *cab}
    return [(seat_of(x, taken), 'CAB') for x in cab.values()] + [(x, 'MANAGER') for i, x in managers.items() if i not in cab] + extra


def with_cab(c, people):
    """The approvers named by hand, with the CAB when its review was chosen. A named member votes once, as an approver."""
    from .change_steps import cab_asked, in_turn, seat_of
    named = {x.id for x in people}
    cab = cab_asked(c) if c.cab_review else {}
    return [(x, 'APPROVER') for x in people] + [(seat_of(x, {*named, *cab}), 'CAB') for i, x in cab.items() if i not in named and not in_turn(c)]


def cab_group(c):
    """The members of the CAB work group, without the requester and the assignee."""
    from .metadata import prop
    group = Group.objects.filter(organization=c.organization, code=prop(c.organization, 'change.cab_group'), active=True).first()
    from .admin_access import without
    found = _members([group.id], c) if group else []
    regular = without(found, groups=[group.id]) if found else []
    return {x.id: x for x in (regular if len(regular) >= MIN_CAB else found)}  # admin sits on it only where the others are too few (ADR-107)


def result(c, rows):
    """'APPROVED', 'REJECTED' or '' while the round is open."""
    def tally(parts, need):
        found = [r for r in rows if r.part in parts]
        yes = sum(r.decision == 'APPROVED' for r in found)
        wanted = need(len(found))
        return 'APPROVED' if yes >= wanted else 'REJECTED' if len(found) - sum(r.decision == 'REJECTED' for r in found) < wanted else ''
    everybody, half, one = (lambda n: n), (lambda n: n // 2 + 1), (lambda n: min(n, 1))
    if any(r.part in ('MANAGER', 'BOTH') and r.decision == 'REJECTED' for r in rows): return 'REJECTED'
    if any(r.part in ('OPERATION', 'FINAL', 'APPROVER') and r.decision == 'REJECTED' for r in rows): return 'REJECTED'
    from .change_steps import one_refusal
    if one_refusal(rows): return 'REJECTED'
    states = [tally(('APPROVER',), everybody), tally(('MANAGER', 'BOTH'), one), tally(('CAB', 'BOTH'), everybody if c.risk == 'HIGH' else half if any(r.part in ('CAB', 'BOTH') for r in rows) else one),
              tally(('OPERATION',), one), tally(('FINAL',), one)]
    return 'REJECTED' if 'REJECTED' in states else 'APPROVED' if all(states) else ''


# ---------------------------------------------------------------- 사후 결재

def needs_post(c): return c.type == 'EMERGENCY' and reports_start(c) and not _staged(c)


def post_used(c, line):
    """The stage is shown on changes that go through it."""
    return c.status == 'POST_APPROVAL' or any(st == 'POST_APPROVAL' for st, _, _ in line) or c.status not in ('REVIEW', 'CLOSED', 'CANCELLED', 'REJECTED') and needs_post(c)


def _department_approvers(c, without):
    """Managers of the work groups of the requester's department, the nearest department first."""
    from .access_graph import chain
    for at, department in enumerate(chain(c.requested_by)):
        links = GroupDepartment.objects.filter(department=department, group__active=True, **({'include_children': True} if at else {}))
        found = _members(links.values('group_id'), c, True, without)
        if found: return found
    return []


def _add(c, rnd, people, part, body):
    from .delegations import with_deputies
    from .process_marks import tell
    if not people: s.fail('NO_APPROVER', f'{PARTS[part]}을(를) 할 사람이 없습니다. 등록자와 담당자가 아닌 결재자를 준비하십시오.', 409)
    for person in people: ChangeApproval.objects.create(organization=c.organization, change=c, approver=person, round=rnd, part=part)
    tell('CHANGE', c, with_deputies(people, 'CHANGE'), f'사후 결재 · {PARTS[part]}', body)


def start_post(p, c):
    """[처리완료] of an emergency change: a new round, first the operational review."""
    from .change_control import current_round
    now = timezone.now()
    days = setting(c, 'post_days', 0)
    c.post_due_at = business_day_end(c, now, days) if days else None
    from .approval_lines import find
    if find('CHANGE', 'POST_APPROVAL', c): return current_round(c)  # the line names the people when the change gets there (ADR-084)
    rnd = current_round(c) + 1
    _add(c, rnd, _members([c.group_id], c) or _managers(c), 'OPERATION', _post_text(c))
    return rnd


def _post_text(c):
    due = f'\n결재 기한: {timezone.localtime(c.post_due_at):%Y-%m-%d %H:%M}' if c.post_due_at else ''
    return f'긴급 변경의 처리 결과를 확인하고 결재하십시오.\n긴급 사유: {c.emergency_reason}\n착수 보고: {c.start_report}{due}'


def next_post(c, rows):
    """After the operational review: the approver of the requesting department. Returns True while a step is still ahead."""
    if any(r.part == 'FINAL' for r in rows): return False
    voted = [r.approver_id for r in rows if r.decision == 'APPROVED']
    _add(c, rows[0].round, _department_approvers(c, voted) or _managers(c, *voted), 'FINAL', _post_text(c))
    return True


def returned_from_post(p, c, reason):
    """The change is in 처리 again; from the second time on the change managers hear about it."""
    from .process_marks import tell
    times = RecordReturn.objects.filter(organization=c.organization, object_key='CHANGE', object_id=c.id, from_status='POST_APPROVAL').count()
    if times >= RETURNS_TO_REPORT:
        tell('CHANGE', c, _managers(c), '사후 결재 반복 반려', f'사후 결재가 {times}번 반려되었습니다.\n사유: {reason}', skip=p.id)


def business_day_end(source, start, days):
    """End of the n-th working day after `start`, by the calendar of the customer of `source` (a record), else the latest one
    of the organization with working days (else Monday to Friday, 18:00)."""
    from .tenancy import calendar
    own, organization = calendar(source), getattr(source, 'organization', source)
    rows = [own] if own else [c for c in BusinessCalendar.objects.filter(organization=organization).order_by('-created_at')[:20] if len(c.weekdays) < 7]
    zone = ZoneInfo(rows[0].timezone) if rows else timezone.get_default_timezone()
    weekdays, holidays = (set(rows[0].weekdays), set(rows[0].holidays)) if rows else ({0, 1, 2, 3, 4}, set())
    ends = rows[0].ends_at if rows else '18:00'
    day = start.astimezone(zone).date()
    for _ in range(3660):
        if days <= 0: break
        day += timedelta(days=1)
        if day.weekday() in weekdays and day.isoformat() not in holidays: days -= 1
    late = ends == '24:00'
    return datetime.combine(day + timedelta(days=1) if late else day, time(0) if late else time.fromisoformat(ends), tzinfo=zone)


def overdue(now=None):
    """Scheduled job: tells the change managers once about a 사후 결재 that is past its date."""
    from .process_marks import tell
    now, count = now or timezone.now(), 0
    waiting = ChangeRequest.objects.filter(status='POST_APPROVAL', post_due_at__lt=now)
    for org in Organization.objects.filter(active=True, id__in=waiting.values('organization_id')):
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=org.pk)
            for c in waiting.filter(organization=org).select_related('requested_by', 'assignee'):
                key = f'post-due-{c.post_due_at:%Y%m%d%H%M}'
                if Notification.objects.filter(organization=org, object_id=c.id, dispatch_key=key).exists(): continue
                from .permissions import people_with
                tell('CHANGE', c, list(people_with(org, 'change.manage')), '사후 결재 기한 초과', f'결재 기한 {timezone.localtime(c.post_due_at):%Y-%m-%d %H:%M}이 지났습니다. 결재자에게 확인하십시오.', dispatch=key)
                count += 1
    return count


# ---------------------------------------------------------------- 사후검토

def may_review(p, c):
    if setting(c, 'reviewer') != 'OTHER' or c.risk == 'LOW' and c.type != 'EMERGENCY': return True
    from .change_control import change_manager
    return p.id != c.assignee_id and change_manager(p)


# ---------------------------------------------------------------- screens

def screen_data(p, c, d):
    """Values the dialogs of a change read."""
    skip = unasked(c)
    d.update(ask_type='type' not in skip, ask_listed='pre_approved_id' not in skip, ask_start='start_report' not in skip, name_approvers='approver_ids' not in skip,
             pre_approved_id=str(c.pre_approved_id or ''), emergency_reason=c.emergency_reason, start_report=c.start_report)
    d['ask_cab'] = 'cab_review' not in skip
    d['cab_off'] = setting(c, 'cab_review') == 'OFF'
    d['cab_answer'] = 'Y' if (GRADES[c.risk] < 3 if c.cab_review is None else c.cab_review) else 'N'  # the last answer, else what the grade suggests
    d['grade'] = GRADES[c.risk]
    d['freeze_by_manager'] = setting(c, 'freeze_exception') == 'MANAGER'
    d['freeze_by_type'] = not d['freeze_by_manager']
    from .change_steps import screen_data as steps
    return steps(p, c, d)
