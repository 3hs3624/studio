"""Problem, change and release management (roadmap phase B, ADR-006).

Commands follow the same path as every other business command: ``services.execute`` ->
``authorize`` -> ``mutate``, with idempotency keys, row_version checks, audit + outbox rows and an
append-only status history (``ChangeHistory``).

Roles
- staff: ``service.work`` or ``change.manage``. Staff can see and raise problems and changes.
- change manager: ``change.manage`` (built-in CHANGE_MANAGER and SERVICE_MANAGER). Approves as CAB
  member, requests approval, closes reviews, manages releases and freeze windows.
- nobody approves their own change; designated approvers must hold ``change.manage``.

Deployment itself is outside this module: a change records the plan, approval, window, outcome and
post-implementation review. Release groups changes and gates deployment on their approval state.
"""
from datetime import datetime, time, timedelta

from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from . import release_rules, services as s, tenancy
from .contacts import hides_contacts, shown
from .numbers import new as new_number
from .models import (ChangeApproval, ChangeCI, ChangeFreeze, ChangeHistory, ChangeRequest, ConfigurationItem, Group,
                     Membership, Person, Problem, ProblemIncident, Release, Ticket, CHANGE_TYPES)
from .duties import may, process_manager

MAX_APPROVERS = 5  # default of system property change.max_approvers
MAX_LINKS = 50
RELEASE_EDITABLE = ['PLANNING', 'BUILD', 'TESTING']
OPEN_CHANGE = ['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'POST_APPROVAL', 'REVIEW']
APPROVED_CHANGE = ['SCHEDULED', 'IMPLEMENTING', 'POST_APPROVAL', 'REVIEW', 'CLOSED']
BUSY_CHANGE = ['APPROVAL', 'SCHEDULED', 'IMPLEMENTING']


# ---------------------------------------------------------------- permissions and lookups

def change_manager(p):
    return s.has_permission(p, 'change.manage')


def problem_manager(p):
    return may(p, 'PROBLEM')


def release_manager(p):
    return may(p, 'RELEASE')


def manages(p, obj):
    """The manager of the process a problem, change or release belongs to."""
    return problem_manager(p) if isinstance(obj, Problem) else release_manager(p) if isinstance(obj, Release) else change_manager(p)


def _cab_deputy(c, a):
    """The name of the deputy whose vote is awaited in the CAB for a member who is away."""
    from .change_steps import cab_deputy
    found = cab_deputy(c, a.approver) if a.decision == 'PENDING' and a.part in ('CAB', 'BOTH') and c.status == 'APPROVAL' else None
    return found.display_name if found else None


def staff(p):
    return process_manager(p) or s.has_permission(p, 'service.work')


def require_staff(p):
    if not staff(p): s.fail('FORBIDDEN', '문제·변경 관리 권한이 없습니다.', 403)


def require_manager(p):
    if not change_manager(p): s.fail('FORBIDDEN', '변경 관리자 권한이 필요합니다.', 403)


def problem_query(p):
    if not staff(p): return Problem.objects.none()
    from .object_security import row_filter
    return row_filter(p, 'PROBLEM', Problem.objects.filter(organization=p.organization).select_related('group', 'assignee', 'created_by'))


def change_query(p):
    if not staff(p): return ChangeRequest.objects.none()
    from .object_security import row_filter
    return row_filter(p, 'CHANGE', ChangeRequest.objects.filter(organization=p.organization).select_related('group', 'assignee', 'requested_by', 'problem', 'release'))


def release_query(p):
    if not staff(p): return Release.objects.none()
    from .object_security import row_filter
    return row_filter(p, 'RELEASE', Release.objects.filter(organization=p.organization).select_related('owner', 'tester'))


def _get(query, ident, label, lock=False):
    if lock: query = query.select_for_update(of=('self',))  # PostgreSQL: nullable joins (assignee ...) cannot be locked
    obj = query.filter(id=ident).first()
    if not obj: s.fail('NOT_FOUND', f'{label}을(를) 찾을 수 없습니다.', 404)
    return obj


def get_problem(p, ident, lock=False):
    from .stages import engine_moves
    if engine_moves('PROBLEM', ident): return _get(Problem.objects.filter(organization=p.organization).select_related('group', 'assignee', 'created_by'), ident, '문제', lock)
    return _get(problem_query(p), ident, '문제', lock)
def get_change(p, ident, lock=False):
    from .stages import engine_moves
    if engine_moves('CHANGE', ident): return _get(ChangeRequest.objects.filter(organization=p.organization), ident, '변경 요청', lock)
    return _get(change_query(p), ident, '변경 요청', lock)


def get_locked(c):
    """The change of a work order, locked; whoever works the order need not see the change itself."""
    return ChangeRequest.objects.select_for_update(of=('self',)).get(id=c.id)


def get_release(p, ident, lock=False): return _get(release_query(p), ident, '릴리스', lock)


def in_group(p, group_id):
    from .access_graph import group_ids
    return group_id in group_ids(p)


def can_work(p, obj):
    """Assignee, a member of the owning group, or the manager of the process."""
    from .itsm_flow import acts_for
    return manages(p, obj) or acts_for(p, obj) or (s.has_permission(p, 'service.work') and in_group(p, obj.group_id))


def _assignable(p, key, obj):
    from .itsm_flow import can_assign, can_take
    return can_assign(p, key, obj) or can_take(p, key, obj)


def _person(p, raw, label='담당자'):
    person = Person.objects.filter(organization=p.organization, id=s.identifier(raw), active=True, user__is_active=True).first()
    if not person: s.fail('INVALID_PERSON', f'{label}를 찾을 수 없습니다.')
    return person


def _group(p, raw, current=None):
    """An active group, or the group the record already has."""
    group = Group.objects.filter(organization=p.organization, id=s.identifier(raw)).filter(Q(active=True) | Q(id=current)).first()
    if not group: s.fail('INVALID_GROUP', '담당 그룹을 찾을 수 없습니다.')
    return group


def _choice(data, key, values, default=None):
    value = data.get(key, default)
    if value not in values: s.fail('INVALID_FIELD', f'{key} 값을 확인하십시오.')
    return value


def _level(data, key, default=2, maximum=3):
    value = data.get(key, default)
    if type(value) is not int or not 1 <= value <= maximum: s.fail('INVALID_FIELD', f'{key}는 1~{maximum} 사이 정수입니다.')
    return value


def moment(raw, key):
    """ISO-8601 date-time; a value without offset is read in the server time zone (Asia/Seoul)."""
    if raw in (None, ''): return None
    value = parse_datetime(raw) if isinstance(raw, str) else None
    if value is None: s.fail('INVALID_DATETIME', f'{key} 일시 형식을 확인하십시오.')
    if timezone.is_naive(value): value = timezone.make_aware(value)
    return value


def history(p, key, obj, old, reason=''):
    ChangeHistory.objects.create(organization=p.organization, object_key=key, object_id=obj.id, actor=p,
                                 from_status=old or '', to_status=obj.status, reason=reason or '')
    from .record_notices import record_moved
    record_moved(p, key, obj, old or '', reason)


def move(p, key, obj, status, request_id, reason='', event=None, after=None):
    old = obj.status
    obj.status = status
    s.bump(obj)
    from .itsm_flow import note, status_changed
    from .stage_actions import leaving
    leaving(key, obj, old)  # required actions of the stage it leaves (ADR-063)
    history(p, key, obj, old, note(p, obj, reason) if hasattr(obj, 'assignee_id') else reason)
    s.record(p, obj, event or f'{key}_STATUS_CHANGED', request_id, before={'status': old},
             after={'status': status, 'reason': reason, **(after or {})})
    if key == 'CHANGE':
        from .change_work import status_changed as change_settled
        change_settled(p, obj, request_id)
    if key in ('CHANGE', 'PROBLEM'): status_changed(p, key, obj)
    from .approval_lines import entered
    entered(p, key, obj, old)  # a published approval line names who decides from here on (ADR-084)


# ---------------------------------------------------------------- risk, window, conflicts

def risk(impact, likelihood, ci_count):
    """Risk matrix: impact x likelihood (1..9) -> LOW <=2, MEDIUM <=4, HIGH >=6; 5+ affected CIs raise one level.

    Affected CIs are the linked CIs plus the CIs that depend on them in the CMDB (3 levels, phase D)."""
    score = impact * likelihood
    level = 0 if score <= 2 else 1 if score <= 4 else 2
    if ci_count >= 5: level = min(level + 1, 2)
    return ['LOW', 'MEDIUM', 'HIGH'][level]


def affected_count(change):
    from .cmdb import impacted_ids
    linked = list(ChangeCI.objects.filter(change=change).values_list('ci_id', flat=True))
    return len(linked) + len(impacted_ids(change.organization, linked)) if linked else 0


def refresh_risk(change):
    before, change.risk = change.risk, risk(change.impact, change.likelihood, affected_count(change))
    if change.risk != before and change.status in ('DRAFT', 'RETURNED', 'ASSESSMENT'): change.cab_review = None  # another grade suggests its own answer


def freezes(change, start, end):
    """The common windows and those of the customer of the change."""
    return ChangeFreeze.objects.filter(organization_id=change.organization_id, active=True, starts_at__lt=end, ends_at__gt=start).filter(Q(tenant__isnull=True) | Q(tenant_id=tenancy.of(change)))


def conflicts(change, start, end):
    """Other approved or pending changes in an overlapping window that touch one of the same CIs."""
    cis = ChangeCI.objects.filter(change=change).values('ci_id')
    return (ChangeRequest.objects.filter(organization=change.organization, status__in=BUSY_CHANGE,
                                         planned_start__lt=end, planned_end__gt=start, ci_links__ci_id__in=cis)
            .exclude(id=change.id).distinct().order_by('planned_start'))


def check_window(p, change, data):
    start = moment(data['planned_start'], 'planned_start') if data.get('planned_start') else change.planned_start
    end = moment(data['planned_end'], 'planned_end') if data.get('planned_end') else change.planned_end
    if not start or not end: s.fail('WINDOW_REQUIRED', '작업 시작·종료 예정 일시를 입력하십시오.')
    if end <= start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')
    if end <= timezone.now(): s.fail('INVALID_WINDOW', '이미 지난 작업 기간으로 일정을 잡을 수 없습니다.')
    if end - start > timedelta(days=30): s.fail('INVALID_WINDOW', '작업 기간은 30일 이내여야 합니다.')
    from .change_rules import freeze_blocks, setting
    override = s.text(data, 'override_reason', 2000, False) if 'override_reason' in data else ''
    blocked = [] if _flags(change)['expedite'] else list(freezes(change, start, end))
    if freeze_blocks(p, change, blocked, override):
        s.fail('CHANGE_FREEZE', '변경 동결 기간과 겹칩니다: ' + ', '.join(f.name for f in blocked[:3]) + '. ' +
               ('긴급 변경이거나 변경 관리자가 사유를 남겨야' if setting(change, 'freeze_exception') == 'MANAGER' else '긴급 변경만') + ' 동결 기간에 진행할 수 있습니다.', 409)
    clash = list(conflicts(change, start, end)[:5])
    from .policies import value
    if clash and not override and value(change, 'change.conflict', 'mode') == 'WARN':
        change.conflict_override = f'{", ".join(c.number for c in clash)}: 일정이 겹친다는 경고를 보고 진행'
    elif clash:
        if not override:
            s.fail('SCHEDULE_CONFLICT', '같은 구성항목의 다른 변경과 일정이 겹칩니다: ' + ', '.join(c.number for c in clash)
                   + '. 변경 관리자가 사유를 남기면 진행할 수 있습니다.', 409)
        require_manager(p)
        change.conflict_override = f'{", ".join(c.number for c in clash)}: {override}'
    change.planned_start, change.planned_end = start, end
    return clash


# ---------------------------------------------------------------- serialization

def _person_data(person):
    return {'id': str(person.id), 'name': person.display_name} if person else None


def _iso(value):
    return value.isoformat() if value else None


def _enabled(p, key, actions):
    """Drop transitions an operator disabled in the configurable state machine (engine P2)."""
    from .statemachine import disabled
    off = disabled(p.organization, key) if actions else set()
    return [a for a in actions if a not in off]


def problem_actions(p, pr):
    from .stages import blocked, engine_moves
    if engine_moves('PROBLEM', pr.id): return _enabled(p, 'PROBLEM', ['START', 'RETURN', 'RESUBMIT', 'KNOWN_ERROR', 'RESOLVE', 'REOPEN', 'CLOSE', 'CANCEL'])  # transitions fix the source
    if not staff(p): return []
    held = blocked(p, 'PROBLEM', pr)
    from .itsm_flow import can_receive
    from .process_marks import can_resubmit, can_return
    from .service_desk import reopenable
    worker, manager = can_work(p, pr), problem_manager(p)
    from .problem_rules import can_accept_risk, can_give_up
    # CLOSE ends the observation of a resolved problem early (ADR-070)
    rules = {'START': pr.status == 'NEW' and can_receive(p, 'PROBLEM', pr), 'RETURN': can_return(p, 'PROBLEM', pr),
             'RESUBMIT': can_resubmit(p, 'PROBLEM', pr), 'KNOWN_ERROR': pr.status == 'ANALYSIS' and worker,
             'RESOLVE': pr.status == 'KNOWN_ERROR' and worker, 'REOPEN': worker and reopenable('PROBLEM', pr),
             'CLOSE': pr.status == 'RESOLVED' and manager, 'RECUR': pr.status == 'RESOLVED' and worker, 'GIVE_UP': worker and can_give_up(pr),
             'ACCEPT_RISK': worker and can_accept_risk(pr), 'CONFIRM': pr.status == 'CLOSING' and manager, 'REANALYSE': pr.status == 'CLOSING' and manager,
             'CANCEL': pr.status in ('NEW', 'ANALYSIS', 'RETURNED') and manager or can_resubmit(p, 'PROBLEM', pr)}
    return _enabled(p, 'PROBLEM', [a for a, ok in rules.items() if ok and a not in held])


def _marks(key, obj):
    from .process_marks import data
    return data(key, obj)


@hides_contacts
def problem_data(p, pr, detail=False):
    data = {'id': str(pr.id), 'number': pr.number, 'title': pr.title, 'status': pr.status, 'priority': pr.priority,
            'group': {'id': str(pr.group_id), 'name': pr.group.name}, 'assignee': _person_data(pr.assignee),
            'created_by': _person_data(pr.created_by), 'created_at': _iso(pr.created_at), 'version': pr.row_version,
            'allowed_actions': problem_actions(p, pr), **_marks('PROBLEM', pr)}
    if detail:
        from .problem_rules import KINDS, can_accept_risk, can_finish, can_review_risk, observed_until
        until = observed_until(pr)
        data.update(impact=pr.impact, urgency=pr.urgency, known_error=pr.known_error, resolution_kind=pr.resolution_kind, resolution_kind_label=KINDS.get(pr.resolution_kind, ''),
                    observed_until=_iso(until), can_finish_incidents=can_finish(p, pr), review_on=_iso(pr.review_on), risk_button=can_accept_risk(pr), can_review_risk=can_review_risk(p, pr))
        data.update(description=pr.description, root_cause=pr.root_cause, workaround=pr.workaround, resolution=pr.resolution,
                    # Linked incidents are filtered by the reader's own incident visibility (group/data policies).
                    incidents=[{'id': str(l.ticket_id), 'number': l.ticket.number, 'title': l.ticket.title, 'status': l.ticket.status}
                               for l in pr.incident_links.select_related('ticket').filter(ticket_id__in=s.ticket_query(p, True).values('id')).order_by('created_at')],
                    changes=[{'id': str(c.id), 'number': c.number, 'title': c.title, 'status': c.status, 'outcome': c.outcome}
                             for c in pr.changes.order_by('created_at')],
                    can_assign=_assignable(p, 'PROBLEM', pr),
                    can_link=pr.status not in ('CLOSED', 'CANCELLED') and staff(p))
    return data


def current_round(change):
    return ChangeApproval.objects.filter(change=change).order_by('-round').values_list('round', flat=True).first() or 0


def approver_ids(c):
    """Designated approvers of the present round (role `approver` of a workflow step)."""
    return list(ChangeApproval.objects.filter(change=c, round=current_round(c)).order_by('id').values_list('approver_id', flat=True))


def record_vote(p, c, decision, reason):
    """An approval step of a workflow was decided: the approval list of the change shows it, whoever the step was for."""
    if c.status != 'APPROVAL': return
    ChangeApproval.objects.update_or_create(change=c, round=max(current_round(c), 1), approver=p, defaults=dict(
        organization=c.organization, decision='APPROVED' if decision == 'APPROVE' else 'REJECTED', reason=reason, decided_at=timezone.now()))


def change_actions(p, c):
    from .change_steps import begun
    from .stages import blocked, engine_moves
    stoppable = c.status != 'SCHEDULED' or not begun(c)  # once work began the change ends with a result, not by a cancellation
    if engine_moves('CHANGE', c.id):  # the workflow says who; what the change type asks for still holds
        return _enabled(p, 'CHANGE', ['SUBMIT', 'RETURN', 'RESUBMIT', 'REQUEST_APPROVAL', 'COMPLETE', 'CLOSE'] + (['CANCEL'] if stoppable else []) + ([] if _flags(c)['approval'] else ['SCHEDULE']))
    if not staff(p): return []
    owner = c.requested_by_id == p.id
    manager, worker = change_manager(p), can_work(p, c)
    from .change_rules import at_receipt, may_review
    from .change_steps import can_replan, may_confirm, undecided
    from .itsm_flow import acts_for, can_receive
    from .process_marks import can_resubmit, can_return
    rules = {
        'SUBMIT': can_receive(p, 'CHANGE', c) and (manager or not at_receipt(c)),  # [접수]; the change manager settles the type
        'RETURN': can_return(p, 'CHANGE', c), 'RESUBMIT': can_resubmit(p, 'CHANGE', c),
        'REQUEST_APPROVAL': c.status == 'ASSESSMENT' and _flags(c)['approval'] and worker,
        'SCHEDULE': c.status == 'ASSESSMENT' and not _flags(c)['approval'] and worker,
        # APPROVAL: a freeze registered while approval was pending blocks the final decision; move the window.
        'RESCHEDULE': c.status in ('SCHEDULED', 'APPROVAL') and manager and not can_replan(c),  # [계획 변경] does the same with the whole plan
        'REPLAN': worker and can_replan(c),
        'DECIDE': worker and undecided(c), 'CONFIRM_CONTINUE': may_confirm(p, c),
        'COMPLETE': c.status in ('SCHEDULED', 'IMPLEMENTING') and worker and c.assignee_id is not None,
        'CLOSE': c.status == 'REVIEW' and (manager or acts_for(p, c)) and may_review(p, c),
        'CANCEL': c.status in ('RETURNED', 'DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED') and stoppable and (owner or manager),
    }
    held = blocked(p, 'CHANGE', c)
    return _enabled(p, 'CHANGE', [a for a, ok in rules.items() if ok and a not in held])


def plan_only(c):
    """The plan, the grade and the values of CIs are written in 변경계획 only (C-21, CHG-18)."""
    from .change_rules import setting
    return setting(c, 'plan_at') == 'PLAN'


def values_open(c):
    return c.status == 'ASSESSMENT' if plan_only(c) else c.status not in ('CLOSED', 'CANCELLED', 'REJECTED', 'POST_APPROVAL', 'REVIEW')


def graded(c):
    """Somebody settled 영향도 and 발생 가능성. Where the plan is written in 변경계획 only, registration does not ask them."""
    from .models import AuditEvent
    return c.status not in ('RETURNED', 'DRAFT', 'ASSESSMENT') or not plan_only(c) or AuditEvent.objects.filter(organization_id=c.organization_id, entity_id=c.id, action='CHANGE_GRADED').exists()


BEFORE_PLAN = ('RETURNED', 'DRAFT')


def rated(c):
    """Whether lists and counts show its grade. Before 변경계획 a change has none, also one that took a value at registration under older rules."""
    return graded(c) and not (c.status in BEFORE_PLAN and plan_only(c.organization))


def by_risk(p, qs, chosen):
    """The grade after 5 or more affected CIs raised it (the stored risk), and 미정 for the changes `rated` says no about."""
    from .models import AuditEvent
    settled = AuditEvent.objects.filter(organization=p.organization, action='CHANGE_GRADED').values('entity_id')
    rows = ChangeRequest.objects.filter(organization=p.organization, status__in=[*BEFORE_PLAN, 'ASSESSMENT']).select_related('organization')
    if plan_only(p.organization):
        waiting = list(rows.filter(status__in=BEFORE_PLAN).values_list('id', flat=True))
        rows = rows.filter(status='ASSESSMENT')
    else: waiting = []
    waiting += [c.id for c in rows.exclude(id__in=settled) if plan_only(c)]
    return qs.filter(id__in=waiting) if chosen == 'NONE' else qs.filter(risk=chosen).exclude(id__in=waiting)


def can_edit(p, c):
    """The requester and change managers until the plan is complete; whoever works the change writes its plan."""
    if plan_only(c) and c.status != 'ASSESSMENT': return False
    return c.status in ('RETURNED', 'DRAFT', 'ASSESSMENT') and (c.requested_by_id == p.id or change_manager(p) or c.status == 'ASSESSMENT' and can_work(p, c))


def _may_decide(p, c, rows):
    """An open vote of this person that still counts."""
    from .approval_lines import may_vote, open_round
    from .change_rules import open_vote
    from .stages import may_decide
    line = open_round('CHANGE', c)
    if line: return may_vote(p, 'CHANGE', c, line)
    return bool(may_decide(p, 'CHANGE', c) and open_vote(p, c, rows))


def _complete_blocked(c):
    from .change_work import complete_blocked
    return complete_blocked(c) if c.status in ('SCHEDULED', 'IMPLEMENTING') else None


def _flags(c):
    from .change_work import flags
    return flags(c)


@hides_contacts
def change_data(p, c, detail=False):
    data = {'id': str(c.id), 'number': c.number, 'title': c.title, 'type': c.type, 'status': c.status, 'risk': c.risk, 'graded': graded(c), 'rated': rated(c),
            'impact': c.impact, 'likelihood': c.likelihood, 'group': {'id': str(c.group_id), 'name': c.group.name},
            'assignee': _person_data(c.assignee), 'requested_by': _person_data(c.requested_by),
            'planned_start': _iso(c.planned_start), 'planned_end': _iso(c.planned_end), 'outcome': c.outcome,
            'problem': {'id': str(c.problem_id), 'number': c.problem.number} if c.problem_id else None,
            'release': {'id': str(c.release_id), 'number': c.release.number} if c.release_id else None,
            'created_at': _iso(c.created_at), 'version': c.row_version, 'allowed_actions': change_actions(p, c), 'not_started': _not_started(c), **_marks('CHANGE', c)}
    if detail:
        rnd = current_round(c)
        approvals = list(ChangeApproval.objects.filter(change=c, round=rnd).select_related('approver', 'decided_by').order_by('created_at')) if rnd else []
        data.update(description=c.description, implementation_plan=c.implementation_plan, backout_plan=c.backout_plan,
                    test_plan=c.test_plan, actual_start=_iso(c.actual_start), actual_end=_iso(c.actual_end),
                    backout_performed=c.backout_performed, outcome_notes=c.outcome_notes, review_notes=c.review_notes,
                    conflict_override=c.conflict_override, cab_review=c.cab_review, freeze_override=c.freeze_override,
                    emergency_reason=c.emergency_reason, start_report=c.start_report, first_completed_at=_iso(c.first_completed_at), post_due_at=_iso(c.post_due_at),
                    pre_approved={'id': str(c.pre_approved_id), 'name': c.pre_approved.name} if c.pre_approved_id else None,
                    cis=[{'id': str(l.ci_id), 'ci_no': l.ci.ci_no, 'name': l.ci.name} for l in c.ci_links.select_related('ci').order_by('ci__ci_no')],
                    affected_cis=affected_count(c),
                    approval_round=rnd,
                    approvals=[{'approver': _person_data(a.approver), 'part': a.part, 'decision': a.decision, 'reason': a.reason, 'decided_at': _iso(a.decided_at), 'decided_by': _person_data(a.decided_by) if a.decided_by_id else None, 'cab_deputy': _cab_deputy(c, a)} for a in approvals],
                    can_decide=c.status in ('APPROVAL', 'POST_APPROVAL') and _may_decide(p, c, approvals),
                    can_edit=can_edit(p, c), can_change_ci=c.status in ('DRAFT', 'ASSESSMENT') and (c.requested_by_id == p.id or change_manager(p) or can_work(p, c)), complete_blocked=_complete_blocked(c),
                    can_assign=_assignable(p, 'CHANGE', c),
                    process=_process_data(p, c),
                    conflicts=[{'id': str(x.id), 'number': x.number, 'status': x.status} for x in conflicts(c, c.planned_start, c.planned_end)[:10]]
                    if c.planned_start and c.planned_end and c.status in OPEN_CHANGE else [],
                    freezes=[{'name': f.name, 'starts_at': _iso(f.starts_at), 'ends_at': _iso(f.ends_at)} for f in freezes(c, c.planned_start, c.planned_end)[:5]]
                    if c.planned_start and c.planned_end and c.status in OPEN_CHANGE else [])
    return data


def _process_data(p, c):
    from . import change_work as cw
    row = cw.variant(c.organization, 'CHANGE', c.type)
    return dict(type_name=row.name if row else c.type, flags=cw.flags(c), can_order=cw.can_order(p, c), work_order_mode=cw.order_mode(c), uses_work_orders=cw.uses_orders(c),
                can_plan_ci=values_open(c) and can_work(p, c),
                work_orders=[cw.work_data(p, w) for w in c.work_orders.select_related('group', 'assignee', 'change', 'created_by').order_by('created_at')],
                ci_updates=cw.ci_update_rows(c))


def _not_started(obj):
    from .change_steps import not_started
    return not_started(obj)


def plan_stages(r):
    """Stages in which the plan of a release is changed (REL-01)."""
    return ['PLANNING'] if release_rules.setting(r, 'plan_edit') == 'PLANNING' else RELEASE_EDITABLE


def release_actions(p, r):
    from .approval_lines import adjust
    return _enabled(p, 'RELEASE', adjust(p, 'RELEASE', r, release_rules.actions(p, r)))


def _returned(r):
    from .process_marks import open_return
    found = open_return('RELEASE', r)
    return dict(kind=found.kind, reason=found.reason, actor=found.actor.display_name, at=_iso(found.created_at)) if found else None


@hides_contacts
def release_data(p, r, detail=False):
    data = {'id': str(r.id), 'number': r.number, 'name': r.name, 'type': r.type, 'status': r.status, 'test_result': r.test_result, 'outcome': r.outcome, 'owner': _person_data(r.owner), 'tester': _person_data(r.tester) if r.tester_id else None,
            'planned_start': _iso(r.planned_start), 'planned_end': _iso(r.planned_end), 'created_at': _iso(r.created_at),
            'version': r.row_version, 'change_count': r.changes.count(), 'allowed_actions': release_actions(p, r), 'not_started': _not_started(r)}
    if detail:
        data.update(description=r.description,
                    changes=[{'id': str(c.id), 'number': c.number, 'title': c.title, 'status': c.status, 'risk': c.risk,
                              'planned_start': _iso(c.planned_start), 'deploy_outcome': c.deploy_outcome} for c in r.changes.order_by('planned_start', 'created_at')],
                    can_edit=r.status in ('PLANNING', 'BUILD') and release_manager(p), can_update=r.status in RELEASE_EDITABLE and release_manager(p), can_edit_plan=r.status in plan_stages(r) and release_manager(p),
                    returned=_returned(r), test_notes=r.test_notes, approved_by=_person_data(r.approved_by) if r.approved_by_id else None, approved_at=_iso(r.approved_at),
                    outcome_notes=r.outcome_notes, backout_performed=r.backout_performed, actual_start=_iso(r.actual_start), actual_end=_iso(r.actual_end), review_notes=r.review_notes)
    return data


def freeze_data(f):
    return {'id': str(f.id), 'name': f.name, 'starts_at': _iso(f.starts_at), 'ends_at': _iso(f.ends_at), 'active': f.active,
            'reason': f.reason, 'version': f.row_version}


# ---------------------------------------------------------------- command plumbing

def authorize(p, op, target):
    from .approval_lines import votes_on
    require_staff(p)
    if op in ('chg_freeze', 'chg_allowed', 'chg_cab'): require_manager(p)
    # change managers and the people of an approval line approve the deployment, the named tester records the test
    if op in ('rel_create', 'rel_update', 'rel_change', 'rel_action') and not (release_manager(p) or op == 'rel_action' and (change_manager(p) or release_query(p).filter(id=target, tester=p).exists() or votes_on(p, 'RELEASE', target))):
        s.fail('FORBIDDEN', '릴리스 관리자 권한이 필요합니다.', 403)
    if op in ('prb_assign', 'prb_link', 'prb_action'): get_problem(p, target, lock=True)
    if op in ('chg_update', 'chg_ci', 'chg_assign', 'chg_action', 'chg_decide'): get_change(p, target, lock=True)
    if op in ('rel_update', 'rel_change', 'rel_action'): get_release(p, target, lock=True)


def replay(p, op, data, result, target):
    """Regenerate allowed actions for the current actor when an idempotent response is replayed."""
    if op.startswith('prb_') and 'id' in result: return problem_data(p, get_problem(p, s.identifier(result['id'])), True)
    if op.startswith('chg_') and op not in ('chg_freeze', 'chg_allowed', 'chg_cab') and 'id' in result: return change_data(p, get_change(p, s.identifier(result['id'])), True)
    if op.startswith('rel_') and 'id' in result: return release_data(p, get_release(p, s.identifier(result['id'])), True)
    return result


def mutate(p, op, data, request_id, target):
    from .change_rules import save_work
    from .change_steps import save_member
    handlers = {'prb_create': register_problem, 'prb_assign': assign_problem, 'prb_link': link_incident, 'prb_action': problem_action,
                'chg_create': register_change, 'chg_update': update_change, 'chg_ci': change_ci, 'chg_assign': assign_change,
                'chg_action': change_action, 'chg_decide': decide_change, 'chg_freeze': save_freeze, 'chg_allowed': save_work, 'chg_cab': save_member,
                'rel_create': create_release, 'rel_update': update_release, 'rel_change': release_change, 'rel_action': release_action}
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 변경 관리 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)


def _assignee(p, data, group):
    if data.get('assignee_id') in (None, ''): return None
    person = _person(p, data['assignee_id'])
    if not Membership.objects.filter(organization=p.organization, person=person, group=group).exists():
        s.fail('INVALID_ASSIGNEE', '담당 그룹 소속 인원만 지정할 수 있습니다.')
    return person


# ---------------------------------------------------------------- problems

def _received_by(p, key, data, later=()):
    """A registration where [접수] settles the group (C-04, C-21): it goes to the group that receives, and what a later stage asks is refused."""
    from .stage_actions import profile
    given = profile(p.organization, key)
    early = [n for n in later if data.get(n) not in (None, '')] if given.get('plan_at') == 'PLAN' else []
    if given['group_at'] == 'RECEIVE':
        early += [n for n in ('group_id', 'assignee_id') if data.get(n)]
        group = Group.objects.filter(organization=p.organization, active=True, triage=True).first()
        if not group: s.fail('TRIAGE_UNCONFIGURED', '기본 접수 그룹이 설정되지 않았습니다.')
        data = {**{k: v for k, v in data.items() if k not in ('group_id', 'assignee_id')}, 'group_id': str(group.id)}
    if early: s.fail('INVALID_FIELD', '등록할 때 받지 않는 항목입니다. 접수나 계획 단계에서 정합니다: ' + ', '.join(early))
    return data


def register_problem(p, data, request_id, target): return create_problem(p, _received_by(p, 'PROBLEM', data), request_id, target)


def register_change(p, data, request_id, target):
    return create_change(p, _received_by(p, 'CHANGE', data, ('impact', 'likelihood', 'planned_start', 'planned_end', *CHANGE_TEXT)), request_id, target)


def create_problem(p, data, request_id, target):
    s.check_fields(data, ['title', 'description', 'priority', 'impact', 'urgency', 'group_id', 'assignee_id', 'incident_ids'], ['title', 'description', 'group_id'])
    group = _group(p, data['group_id'])
    from .itsm_rules import lowest, priority as rule_priority
    impact, urgency, least = data.get('impact'), data.get('urgency'), lowest(p.organization, 'INCIDENT')
    if impact is not None or urgency is not None: impact, urgency = _level(data, 'impact'), _level(data, 'urgency')
    priority = _level(data, 'priority', rule_priority(p.organization, 'INCIDENT', impact, urgency) if impact else min(3, least), least)
    pr = Problem.objects.create(organization=p.organization, number=new_number(p.organization, 'PRB'), title=s.text(data, 'title', 200),
                                description=s.text(data, 'description'), priority=priority, impact=impact, urgency=urgency, group=group,
                                assignee=_assignee(p, data, group), created_by=p)
    history(p, 'PROBLEM', pr, '')
    s.record(p, pr, 'PROBLEM_CREATED', request_id, after={'number': pr.number, 'priority': pr.priority})
    for raw in _ids(data.get('incident_ids')):
        _link(p, pr, raw, request_id)
    from .objects import created
    created(p, 'PROBLEM', pr)
    return problem_data(p, pr, True), 201


def _ids(value):
    if value in (None, ''): return []
    if not isinstance(value, list) or len(value) > MAX_LINKS: s.fail('INVALID_FIELD', f'목록은 {MAX_LINKS}건 이내여야 합니다.')
    return value


def _link(p, pr, raw, request_id):
    ticket = s.get_ticket(p, s.identifier(raw))
    if not s.staff(p, ticket): s.fail('FORBIDDEN', '처리 권한이 있는 장애만 연결할 수 있습니다.', 403)
    if ProblemIncident.objects.filter(problem=pr, ticket=ticket).exists(): s.fail('DUPLICATE_LINK', '이미 연결된 장애입니다.', 409)
    ProblemIncident.objects.create(organization=p.organization, problem=pr, ticket=ticket)
    s.record(p, pr, 'PROBLEM_INCIDENT_LINKED', request_id, after={'incident': ticket.number})


def assign_problem(p, data, request_id, target):
    s.check_fields(data, ['group_id', 'assignee_id', 'expected_version'], ['assignee_id', 'expected_version'])
    pr = get_problem(p, target, True); s.version(pr, data)
    if pr.status in ('CLOSED', 'CANCELLED') or not can_work(p, pr): s.fail('FORBIDDEN', '배정 권한이 없습니다.', 403)
    group = _group(p, data['group_id'], pr.group_id) if data.get('group_id') else pr.group
    person = _assignee(p, data, group)
    from .itsm_flow import check_reassign, notify_reassigned
    check_reassign(p, 'PROBLEM', pr, group, person)
    owner = (pr.group_id, pr.assignee_id)
    pr.group, pr.assignee = group, person
    s.bump(pr)
    s.record(p, pr, 'PROBLEM_ASSIGNED', request_id, after={'assignee': str(pr.assignee_id) if pr.assignee_id else None})
    notify_reassigned(p, pr, owner)
    return problem_data(p, pr, True), 200


def link_incident(p, data, request_id, target):
    s.check_fields(data, ['ticket_id', 'expected_version'], ['ticket_id', 'expected_version'])
    pr = get_problem(p, target, True); s.version(pr, data)
    if pr.status in ('CLOSED', 'CANCELLED'): s.fail('INVALID_STATE', '종료된 문제에는 장애를 연결할 수 없습니다.', 409)
    _link(p, pr, data['ticket_id'], request_id)
    s.bump(pr)
    return problem_data(p, pr, True), 200


def problem_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'reason', 'root_cause', 'workaround', 'resolution', 'group_id', 'assignee_id', 'register_knowledge', 'title', 'description', 'impact', 'urgency', 'known_error', 'resolution_kind', 'review_on', 'incident', 'expected_version'],
                   ['action', 'expected_version'])
    pr = get_problem(p, target, True); s.version(pr, data)
    from .knowledge import wants
    if wants(data, pr) and data['action'] in ('KNOWN_ERROR', 'RESOLVE'):
        result = problem_action(p, data, request_id, target)
        from .knowledge import from_record
        from_record(p, 'PROBLEM', get_problem(p, target), request_id)
        return result
    action = data['action']
    from . import process_marks as marks
    if action == 'RETURN': marks.check_return('PROBLEM', pr)
    if action not in problem_actions(p, pr): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    from . import problem_rules as rules
    reason = s.text(data, 'reason', 10000, action in ('REOPEN', 'CANCEL', 'RETURN', 'RECUR', 'GIVE_UP', 'ACCEPT_RISK', 'REANALYSE'))
    if action in ('RETURN', 'RESUBMIT'):
        if action == 'RESUBMIT': marks.edit_registration('PROBLEM', pr, data)
        _send_back(p, 'PROBLEM', pr, action, request_id, reason)
        return problem_data(p, pr, True), 200
    if action == 'START':
        from .itsm_flow import receive
        from .incident_rules import settle
        settle(p, 'PROBLEM', pr, data)
        receive(p, 'PROBLEM', pr, data, request_id)
        return _problem_move(p, pr, 'ANALYSIS', request_id, reason)
    if action == 'REOPEN':
        from .work_groups import restore_owner
        restore_owner(p, 'PROBLEM', pr, request_id)
    if action == 'KNOWN_ERROR':
        pr.root_cause = s.text(data, 'root_cause'); pr.workaround = s.text(data, 'workaround')
        rules.answer_known_error(p, pr, data, request_id)
        return _problem_move(p, pr, 'KNOWN_ERROR', request_id, reason)
    if action == 'RESOLVE':
        pr.resolution = s.text(data, 'resolution')
        if 'root_cause' in data: pr.root_cause = s.text(data, 'root_cause', 10000, False) or pr.root_cause
        rules.changes_done(pr)
        pr.resolution_kind = rules.resolution_kind(data)
        if pr.resolution_kind == 'RISK_ACCEPTED' and rules.can_accept_risk(pr): s.fail('USE_RISK_BUTTON', '위험을 받아들이려면 [위험 수용]을 누르십시오.')
        return _problem_move(p, pr, rules.after_resolution(pr), request_id, reason)
    if action == 'GIVE_UP':
        from .stage_actions import without_requirements
        pr.resolution, pr.resolution_kind = reason, 'UNKNOWN'
        with without_requirements(): return _problem_move(p, pr, rules.ending(pr), request_id, reason)
    if action == 'ACCEPT_RISK':
        rules.accept_risk(pr, data, reason)
        return _problem_move(p, pr, rules.ending(pr), request_id, reason)
    if action == 'CONFIRM':
        rules.confirm(pr, data)
        return _problem_move(p, pr, 'CLOSED', request_id, reason)
    if action in ('REOPEN', 'RECUR', 'REANALYSE'):
        if action == 'RECUR': reason = rules.recurred(p, pr, data, request_id) + reason
        pr.resolution_kind, pr.review_on = '', None
        return _problem_move(p, pr, 'ANALYSIS', request_id, reason)
    if action == 'CLOSE':
        return _problem_move(p, pr, rules.ending(pr), request_id, reason)
    return _problem_move(p, pr, 'CANCELLED', request_id, reason)


def _send_back(p, key, obj, action, request_id, reason):
    """접수 반려 and 다시 등록 of a problem or a change."""
    from . import process_marks as marks
    old = obj.status
    move(p, key, obj, marks.RETURNED if action == 'RETURN' else marks.resubmitted_status(key, obj), request_id, reason, f'{key}_STATUS_CHANGED')
    marks.after(p, key, obj, action, old, reason)
    if action == 'RESUBMIT':
        marks.restart_flow(p, key, obj)
        obj.refresh_from_db()


def _problem_move(p, pr, status, request_id, reason):
    move(p, 'PROBLEM', pr, status, request_id, reason, 'PROBLEM_STATUS_CHANGED')
    if status == 'CLOSED':
        from .problem_rules import closed_notice
        closed_notice(p, pr)
    elif status == 'CLOSING':
        from .problem_rules import ask_confirmation
        ask_confirmation(p, pr)
    return problem_data(p, pr, True), 200


# ---------------------------------------------------------------- changes

CHANGE_TEXT = ['implementation_plan', 'backout_plan', 'test_plan']


def create_change(p, data, request_id, target):
    fields = ['title', 'description', 'type', 'impact', 'likelihood', 'group_id', 'assignee_id', 'problem_id', 'ci_ids',
              'planned_start', 'planned_end', *CHANGE_TEXT]
    s.check_fields(data, fields, ['title', 'description', 'group_id'])
    group = _group(p, data['group_id'])
    problem = get_problem(p, s.identifier(data['problem_id'])) if data.get('problem_id') else None
    if problem and problem.status in ('CLOSED', 'CANCELLED'): s.fail('INVALID_STATE', '종료된 문제에는 변경을 연결할 수 없습니다.', 409)
    c = ChangeRequest(organization=p.organization, number=new_number(p.organization, 'CHG'), title=s.text(data, 'title', 200),
                      description=s.text(data, 'description'), type=_choice(data, 'type', CHANGE_TYPES, 'NORMAL'),
                      impact=_level(data, 'impact'), likelihood=_level(data, 'likelihood'), requested_by=p, group=group,
                      assignee=_assignee(p, data, group), problem=problem,
                      **{k: s.text(data, k, 20000, False) for k in CHANGE_TEXT})
    c.planned_start = moment(data.get('planned_start'), 'planned_start')
    c.planned_end = moment(data.get('planned_end'), 'planned_end')
    if c.planned_start and c.planned_end and c.planned_end <= c.planned_start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')
    c.risk = risk(c.impact, c.likelihood, 0)
    c.save()
    for raw in _ids(data.get('ci_ids')): _add_ci(p, c, raw)
    refresh_risk(c); c.save()
    history(p, 'CHANGE', c, '')
    s.record(p, c, 'CHANGE_CREATED', request_id, after={'number': c.number, 'type': c.type, 'risk': c.risk})
    from .objects import created
    created(p, 'CHANGE', c)
    return change_data(p, c, True), 201


def _add_ci(p, c, raw):
    ci = s.resources_query(p, ConfigurationItem).filter(id=s.identifier(raw)).first()
    if not ci: s.fail('NOT_FOUND', '구성항목을 찾을 수 없습니다.', 404)
    if ChangeCI.objects.filter(change=c, ci=ci).exists(): s.fail('DUPLICATE_LINK', '이미 연결된 구성항목입니다.', 409)
    if ChangeCI.objects.filter(change=c).count() >= MAX_LINKS: s.fail('TOO_MANY_LINKS', f'구성항목은 {MAX_LINKS}개까지 연결할 수 있습니다.')
    ChangeCI.objects.create(organization=p.organization, change=c, ci=ci)
    return ci


def update_change(p, data, request_id, target):
    fields = ['title', 'description', 'type', 'pre_approved_id', 'emergency_reason', 'start_report', 'emergency_kind', 'emergency_ref', 'reason', 'impact', 'likelihood', 'planned_start', 'planned_end', *CHANGE_TEXT, 'expected_version']
    s.check_fields(data, fields, ['expected_version'])
    c = get_change(p, target, True); s.version(c, data)
    if not can_edit(p, c): s.fail('INVALID_STATE', '변경계획 단계에서 요청자, 담당 그룹 또는 변경 관리자만 수정할 수 있습니다.' if plan_only(c) else '접수·변경계획 단계에서 요청자, 담당 그룹 또는 변경 관리자만 수정할 수 있습니다.', 409)
    before = {'type': c.type, 'risk': c.risk}
    if 'title' in data: c.title = s.text(data, 'title', 200)
    if 'description' in data: c.description = s.text(data, 'description')
    if 'type' in data:
        from .change_rules import change_type
        change_type(p, c, _choice(data, 'type', CHANGE_TYPES), data)
    if 'impact' in data: c.impact = _level(data, 'impact')
    if 'likelihood' in data: c.likelihood = _level(data, 'likelihood')
    for key in CHANGE_TEXT:
        if key in data: setattr(c, key, s.text(data, key, 20000, False))
    if 'planned_start' in data: c.planned_start = moment(data['planned_start'], 'planned_start') if c.status == 'DRAFT' or data['planned_start'] else c.planned_start
    if 'planned_end' in data: c.planned_end = moment(data['planned_end'], 'planned_end') if c.status == 'DRAFT' or data['planned_end'] else c.planned_end
    if c.planned_start and c.planned_end and c.planned_end <= c.planned_start: s.fail('INVALID_WINDOW', '종료 예정 일시는 시작 이후여야 합니다.')
    refresh_risk(c); s.bump(c)
    if 'impact' in data and 'likelihood' in data: s.record(p, c, 'CHANGE_GRADED', request_id, after={'impact': c.impact, 'likelihood': c.likelihood, 'risk': c.risk})
    s.record(p, c, 'CHANGE_UPDATED', request_id, before=before, after={'type': c.type, 'risk': c.risk})
    return change_data(p, c, True), 200


def change_ci(p, data, request_id, target):
    s.check_fields(data, ['ci_id', 'remove', 'expected_version'], ['ci_id', 'expected_version'])
    c = get_change(p, target, True); s.version(c, data)
    if c.status not in ('DRAFT', 'ASSESSMENT') or not (c.requested_by_id == p.id or change_manager(p) or can_work(p, c)):
        s.fail('INVALID_STATE', '접수·변경계획 단계에서만 구성항목을 바꿀 수 있습니다.', 409)
    if data.get('remove') is True:
        link = ChangeCI.objects.filter(change=c, ci_id=s.identifier(data['ci_id'])).first()
        if not link: s.fail('NOT_FOUND', '연결된 구성항목이 아닙니다.', 404)
        ci_no = link.ci.ci_no; link.delete()
        s.record(p, c, 'CHANGE_CI_REMOVED', request_id, after={'ci': ci_no})
    else:
        ci = _add_ci(p, c, data['ci_id'])
        s.record(p, c, 'CHANGE_CI_ADDED', request_id, after={'ci': ci.ci_no})
    refresh_risk(c); s.bump(c)
    return change_data(p, c, True), 200


def assign_change(p, data, request_id, target):
    s.check_fields(data, ['group_id', 'assignee_id', 'expected_version'], ['assignee_id', 'expected_version'])
    c = get_change(p, target, True); s.version(c, data)
    if c.status not in OPEN_CHANGE or not can_work(p, c): s.fail('FORBIDDEN', '배정 권한이 없습니다.', 403)
    group = _group(p, data['group_id'], c.group_id) if data.get('group_id') else c.group
    person = _assignee(p, data, group)
    from .itsm_flow import check_reassign, notify_reassigned
    check_reassign(p, 'CHANGE', c, group, person)
    owner = (c.group_id, c.assignee_id)
    c.group, c.assignee = group, person
    s.bump(c)
    s.record(p, c, 'CHANGE_ASSIGNED', request_id, after={'assignee': str(c.assignee_id) if c.assignee_id else None})
    notify_reassigned(p, c, owner)
    return change_data(p, c, True), 200


def _approvers(p, c, raw):
    from .change_rules import refused_as_self
    from .metadata import prop
    limit = prop(p.organization, 'change.max_approvers')
    if not isinstance(raw, list) or not 1 <= len(raw) <= limit or len(set(map(str, raw))) != len(raw):
        s.fail('INVALID_APPROVERS', f'승인자를 1~{limit}명 지정하십시오.')
    people = [_person(p, value, '승인자') for value in raw]
    for person in people:
        if person.id == c.requested_by_id: s.fail('INVALID_APPROVERS', '요청자는 본인 변경을 승인할 수 없습니다.')
        if refused_as_self(person, c): s.fail('INVALID_APPROVERS', '담당자는 본인이 처리하는 변경을 승인할 수 없습니다.')
        if not change_manager(person): s.fail('INVALID_APPROVERS', f'{person.display_name}에게 변경 승인 권한이 없습니다.')
    if c.risk == 'HIGH' and not _flags(c)['expedite'] and len(people) < 2:
        s.fail('INVALID_APPROVERS', '위험도 높음 변경은 승인자 2명 이상이 필요합니다.')
    return people


def change_action(p, data, request_id, target):
    fields = ['action', 'reason', 'approver_ids', 'planned_start', 'planned_end', 'override_reason', 'outcome',
              'backout_performed', 'outcome_notes', 'review_notes', 'actual_start', 'cab_review', 'cab_skip_reason', 'type', 'pre_approved_id', 'emergency_reason', 'start_report', 'emergency_kind', 'emergency_ref',
              'decide_by', 'backout_choice', 'apply_ci_ids', 'group_id', 'assignee_id', 'title', 'description', *CHANGE_TEXT, 'expected_version']
    s.check_fields(data, fields, ['action', 'expected_version'])
    c = get_change(p, target, True); s.version(c, data)
    action = data['action']
    from . import process_marks as marks
    if action == 'RETURN': marks.check_return('CHANGE', c)
    if action == 'CANCEL' and c.status == 'SCHEDULED':
        from .change_steps import begun
        if begun(c): s.fail('WORK_BEGUN', '작업지시를 시작한 변경은 취소할 수 없습니다. 작업을 마친 뒤 [처리완료]에서 결과를 실패로 등록하십시오.', 409)
    if action not in change_actions(p, c): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    from . import change_steps as steps
    reason = s.text(data, 'reason', 10000, action in ('CANCEL', 'RESCHEDULE', 'RETURN', 'REPLAN', 'DECIDE'))
    if action in ('RETURN', 'RESUBMIT'):
        if action == 'RESUBMIT': marks.edit_registration('CHANGE', c, data)
        _send_back(p, 'CHANGE', c, action, request_id, reason)
        return change_data(p, c, True), 200
    if action == 'SUBMIT':
        from .change_rules import settle_type
        from .itsm_flow import receive
        settled = settle_type(p, c, data)
        receive(p, 'CHANGE', c, data, request_id)
        out = _change_move(p, c, 'ASSESSMENT', request_id, f'{settled} {reason}'.strip(), {'type': c.type})
        steps.watch_ratio(c)
        return out
    if action == 'REPLAN':
        steps.replan(c)
        return _change_move(p, c, 'ASSESSMENT', request_id, f'계획 변경. {reason}', {'replanned': True})
    if action in ('DECIDE', 'CONFIRM_CONTINUE'):  # the stage stays; the history shows the decision
        text = steps.decide(p, c, data, request_id) if action == 'DECIDE' else steps.confirm(p, c)
        s.bump(c)
        history(p, 'CHANGE', c, c.status, text)
        s.record(p, c, 'CHANGE_BACKOUT_DECIDED', request_id, after={'choice': c.backout_choice, 'reason': c.backout_reason, 'confirmed': bool(c.backout_confirmed_by_id)})
        return change_data(p, c, True), 200
    if action in ('REQUEST_APPROVAL', 'SCHEDULE'): _complete_plan(c, data)
    if action == 'REQUEST_APPROVAL':
        from .stages import engine_moves
        from .change_rules import by_risk, line, settle_cab, with_cab
        reason = f'{settle_cab(c, data)} {reason}'.strip()
        named = engine_moves('CHANGE', c.id) and not data.get('approver_ids')  # the steps of the workflow name them
        from .approval_lines import find
        connected = not engine_moves('CHANGE', c.id) and find('CHANGE', 'APPROVAL', c)
        if connected and data.get('approver_ids'): s.fail('INVALID_APPROVERS', '승인자는 결재선에 따라 자동으로 정해집니다(결재선 관리).')
        risk_line = not connected and by_risk(c) and not engine_moves('CHANGE', c.id)
        if risk_line and data.get('approver_ids'): s.fail('INVALID_APPROVERS', '승인자는 위험도에 따라 자동으로 정해집니다(워크플로우 설정).')
        people = line(c) if risk_line else [] if named or connected else with_cab(c, _approvers(p, c, data.get('approver_ids')))
        check_window(p, c, data)
        steps.settle_time(c, data)
        rnd = current_round(c) + 1
        for person, part in people:
            ChangeApproval.objects.create(organization=p.organization, change=c, approver=person, round=rnd, part=part)
        return _change_move(p, c, 'APPROVAL', request_id, reason, {'round': rnd, 'approvers': [str(x.id) for x, _ in people], 'cab_review': c.cab_review})
    if action == 'SCHEDULE':
        check_window(p, c, data)
        steps.settle_time(c, data)
        return _change_move(p, c, 'SCHEDULED', request_id, reason, {'planned_start': _iso(c.planned_start), 'planned_end': _iso(c.planned_end)})
    if action == 'RESCHEDULE':
        check_window(p, c, data)
        if c.decide_by or data.get('decide_by'): steps.settle_time(c, data)
        if not _flags(c)['approval']:
            s.bump(c); history(p, 'CHANGE', c, 'SCHEDULED', reason)
            s.record(p, c, 'CHANGE_RESCHEDULED', request_id, after={'planned_start': _iso(c.planned_start), 'planned_end': _iso(c.planned_end)})
            return change_data(p, c, True), 200
        previous = current_round(c)
        from .change_rules import by_risk, line
        from .stages import active
        from .approval_lines import entered, find
        connected = not active(c.organization, 'CHANGE', c.id) and find('CHANGE', 'APPROVAL', c)
        people = ([] if connected else [(x.id, part) for x, part in line(c)] if by_risk(c) and not active(c.organization, 'CHANGE', c.id)
                  else list(ChangeApproval.objects.filter(change=c, round=previous).values_list('approver_id', 'part')))
        if not people and not connected and not active(c.organization, 'CHANGE', c.id):
            s.fail('NO_APPROVER', '이 변경에 맞는 결재선이 없습니다. [계획 변경]으로 계획을 다시 완료하면 승인자를 정할 수 있습니다.', 409)
        if c.status == 'APPROVAL':
            ChangeApproval.objects.filter(change=c, round=previous, decision='PENDING').update(decision='REJECTED', reason='일정 변경으로 새 승인 차수 시작', decided_at=timezone.now())
        for person_id, part in people:
            ChangeApproval.objects.create(organization=p.organization, change=c, approver_id=person_id, round=previous + 1, part=part)
        if c.status == 'APPROVAL':
            s.bump(c); history(p, 'CHANGE', c, 'APPROVAL', reason)
            s.record(p, c, 'CHANGE_RESCHEDULED', request_id, after={'round': previous + 1, 'planned_start': _iso(c.planned_start), 'planned_end': _iso(c.planned_end)})
            from .stages import restart
            restart(p, 'CHANGE', c)
            entered(p, 'CHANGE', c, 'APPROVAL')
            return change_data(p, c, True), 200
        return _change_move(p, c, 'APPROVAL', request_id, reason, {'round': previous + 1, 'rescheduled': True})
    if action == 'COMPLETE':
        outcome = _choice(data, 'outcome', ['SUCCESSFUL', 'FAILED', 'PARTIAL'])
        notes = s.text(data, 'outcome_notes', 10000, outcome != 'SUCCESSFUL')
        backout = data.get('backout_performed', False)
        if type(backout) is not bool: s.fail('INVALID_FIELD', 'backout_performed는 참/거짓입니다.')
        if outcome == 'SUCCESSFUL' and backout: s.fail('INVALID_OUTCOME', '복구를 수행했으면 결과는 부분 성공이나 실패입니다.')
        from .change_work import before_complete, in_window
        now = timezone.now()
        if data.get('actual_start'):
            c.actual_start = moment(data['actual_start'], 'actual_start')
            if c.actual_start > now: s.fail('INVALID_WINDOW', '실제 작업 시작은 현재 시각 이후일 수 없습니다.')
        last = before_complete(c)  # every work order done or cancelled; actual times from the work orders
        in_window(c, now)
        steps.check_decided(c, last)
        steps.check_deployed(c, outcome)
        steps.choose_items(c, outcome, data)
        c.actual_start = min(c.actual_start or c.planned_start or now, last or now)
        c.outcome, c.outcome_notes, c.backout_performed, c.actual_end = outcome, notes, backout, last or now
        c.first_completed_at = c.first_completed_at or now
        from .change_rules import needs_post, start_post
        if needs_post(c):
            rnd = start_post(p, c)
            return _change_move(p, c, 'POST_APPROVAL', request_id, reason, {'outcome': outcome, 'backout_performed': backout, 'round': rnd})
        return _change_move(p, c, 'REVIEW', request_id, reason, {'outcome': outcome, 'backout_performed': backout})
    if action == 'CLOSE':
        from .change_rules import may_review
        if not may_review(p, c): s.fail('SELF_REVIEW', '위험도 중·상과 긴급 변경은 담당자가 아닌 변경 관리자가 검토합니다.', 403)
        needs_review = c.outcome != 'SUCCESSFUL' or _flags(c)['review_required']
        c.review_notes = s.text(data, 'review_notes', 10000, needs_review)
        return _change_move(p, c, 'CLOSED', request_id, reason)
    ChangeApproval.objects.filter(change=c, decision='PENDING').update(decision='REJECTED', reason='변경 취소로 종료', decided_at=timezone.now())
    return _change_move(p, c, 'CANCELLED', request_id, reason)


def _complete_plan(c, data):
    """[계획완료]: the plan can be written in the dialog; what the change type asks for has to be there."""
    for key in CHANGE_TEXT:
        if key in data: setattr(c, key, s.text(data, key, 20000, False))
    from .change_rules import check_allowed
    check_allowed(c)
    if not graded(c): s.fail('GRADE_REQUIRED', '변경 등급이 정해지지 않았습니다. [계획 · 일정 수정]에서 영향도와 발생 가능성을 정하십시오.')
    names = {'implementation_plan': '작업 계획', 'backout_plan': '복구 계획', 'test_plan': '시험 계획'}
    needed = ['implementation_plan', 'backout_plan'] + (['test_plan'] if _flags(c)['full_plan'] else [])
    missing = [names[k] for k in needed if not getattr(c, k).strip()]
    if missing: s.fail('PLAN_REQUIRED', '계획을 완료하려면 작성해야 합니다: ' + ', '.join(missing))
    if _flags(c)['ci_required'] and not c.ci_links.exists(): s.fail('CI_REQUIRED', '대상 구성항목(CI)을 1개 이상 지정하십시오.')


def _reject(p, c, request_id, reason):
    """승인 반려 goes to the stage directly before the approval: the plan is changed and submitted again (ADR-070)."""
    from .process_marks import owner, record_return, tell
    result = _change_move(p, c, 'ASSESSMENT', request_id, reason)
    record_return(p, 'CHANGE', c, 'APPROVAL', 'APPROVAL', reason)
    tell('CHANGE', c, [c.assignee, owner('CHANGE', c)], '승인 반려', f'{p.display_name}님이 반려했습니다. 변경계획을 고쳐 다시 승인을 요청하십시오.\n사유: {reason}', skip=p.id)
    return change_data(p, c, True), 200


def _reject_post(p, c, request_id, reason):
    """사후 결재 반려: back to 처리, where the record is completed or a work order takes the change back."""
    from .change_rules import returned_from_post
    from .process_marks import owner, record_return, tell
    _change_move(p, c, 'IMPLEMENTING', request_id, reason)
    record_return(p, 'CHANGE', c, 'APPROVAL', 'POST_APPROVAL', reason)
    tell('CHANGE', c, [c.assignee, owner('CHANGE', c)], '사후 결재 반려', f'{p.display_name}님이 반려했습니다. 기록을 보완하거나 원복 작업지시를 추가한 뒤 다시 처리완료하십시오.\n사유: {reason}', skip=p.id)
    returned_from_post(p, c, reason)
    return change_data(p, c, True), 200


def _change_move(p, c, status, request_id, reason, after=None):
    move(p, 'CHANGE', c, status, request_id, reason, 'CHANGE_STATUS_CHANGED', after)
    return change_data(p, c, True), 200


def decide_change(p, data, request_id, target):
    s.check_fields(data, ['decision', 'reason', 'cab_ids', 'expected_version'], ['decision', 'expected_version'])
    c = get_change(p, target, True); s.version(c, data)
    if c.status not in ('APPROVAL', 'POST_APPROVAL'): s.fail('INVALID_STATE', '승인 대기 중인 변경이 아닙니다.', 409)
    from .stages import decide, engine_moves
    if engine_moves('CHANGE', c.id): return _workflow_decision(p, c, data, request_id)
    if data['decision'] in ('APPROVE', 'REJECT') and decide(p, 'CHANGE', c, data['decision'], s.text(data, 'reason', 10000, data['decision'] == 'REJECT'), request_id):
        c.refresh_from_db()
        return change_data(p, c, True), 200
    from .approval_lines import open_round
    if open_round('CHANGE', c): return _line_decision(p, c, data, request_id)
    from .change_rules import next_post, open_vote, refused_as_self, result
    from .itsm_flow import mark
    rows = list(ChangeApproval.objects.select_for_update().filter(change=c, round=current_round(c)).order_by('created_at', 'id'))
    row = open_vote(p, c, rows)
    # Approval authority is re-checked at decision time: losing change.manage revokes pending approvals.
    if refused_as_self(p, c) and not row: s.fail('SELF_APPROVAL', '등록자와 담당자는 본인 변경을 결재할 수 없습니다.', 403)
    if not change_manager(row.approver if row else p) and (row is None or row.part in ('APPROVER', 'MANAGER', 'BOTH')): s.fail('FORBIDDEN', '변경 관리자 권한이 있는 지정 승인자만 결정할 수 있습니다.', 403)
    if not row: s.fail('FORBIDDEN', '지정된 승인자만 결정할 수 있습니다.', 403)
    decision = _choice(data, 'decision', ['APPROVE', 'REJECT'])
    reason = s.text(data, 'reason', 10000, decision == 'REJECT')
    row.decision = 'APPROVED' if decision == 'APPROVE' else 'REJECTED'
    stood = row.approver_id if row.approver_id != p.id else None
    row.reason, row.decided_at, row.decided_by = reason, timezone.now(), p if stood else None
    row.save()
    reason = mark(stood, reason, '승인자')
    if row.decision == 'APPROVED' and row.part == 'MANAGER':  # one change manager is enough: the others are asked no more
        ChangeApproval.objects.filter(change=c, round=row.round, part='MANAGER', decision='PENDING').delete()
        rows = [r for r in rows if r.part != 'MANAGER' or r.decision != 'PENDING']
    s.record(p, c, 'CHANGE_APPROVAL_DECIDED', request_id, after={'decision': row.decision, 'round': row.round, 'part': row.part, **({'on_behalf_of': str(stood)} if stood else {})})
    outcome, post = result(c, rows), c.status == 'POST_APPROVAL'
    from .change_steps import ask_cab, cab_ahead
    if outcome == 'APPROVED' and not post and cab_ahead(c, rows) and ask_cab(p, c, rows, data.get('cab_ids')):
        s.bump(c)
        return change_data(p, c, True), 200
    if outcome == 'REJECTED':
        ChangeApproval.objects.filter(change=c, round=row.round, decision='PENDING').update(decision='REJECTED', reason='다른 승인자 반려로 종료', decided_at=timezone.now())
        return (_reject_post if post else _reject)(p, c, request_id, reason)
    if outcome == 'APPROVED':
        if not post: _check_freeze(p, c)
        ChangeApproval.objects.filter(change=c, round=row.round, decision='PENDING').delete()  # the votes needed are complete without them
        if not post: return _change_move(p, c, 'SCHEDULED', request_id, '모든 승인자 승인' if row.part == 'APPROVER' else '위험도별 승인선 승인')
        if not next_post(c, rows): return _change_move(p, c, 'REVIEW', request_id, '사후 결재 승인')
    s.bump(c)
    return change_data(p, c, True), 200


def _line_decision(p, c, data, request_id):
    """A vote in the approval line of the change (ADR-084)."""
    from .approval_lines import decide as vote
    post, decision = c.status == 'POST_APPROVAL', _choice(data, 'decision', ['APPROVE', 'REJECT'])
    reason = s.text(data, 'reason', 10000, decision == 'REJECT')
    action = vote(p, 'CHANGE', c, decision, reason, request_id, data.get('cab_ids'))
    if not action:
        s.bump(c)
        return change_data(p, c, True), 200
    if action == 'REJECT': return (_reject_post if post else _reject)(p, c, request_id, reason)
    if post: return _change_move(p, c, 'REVIEW', request_id, '사후 결재 승인')
    _check_freeze(p, c)
    return _change_move(p, c, 'SCHEDULED', request_id, '결재선 승인')


def _check_freeze(p, c):
    """The window at the moment of final approval: a freeze may have appeared meanwhile."""
    from .change_rules import not_accepted
    if not _flags(c)['expedite'] and not_accepted(c, freezes(c, c.planned_start, c.planned_end)):
        s.fail('CHANGE_FREEZE', '승인 대기 중에 변경 동결 기간이 등록되었습니다. 일정을 다시 잡으십시오.', 409)


def _workflow_decision(p, c, data, request_id):
    """The approval steps of the workflow are done; the rules on approvals of the change still apply."""
    rows = ChangeApproval.objects.filter(change=c, round=current_round(c))
    reason = s.text(data, 'reason', 10000, False)
    if data['decision'] == 'REJECT':
        rows.filter(decision='PENDING').update(decision='REJECTED', reason='다른 승인자 반려로 종료', decided_at=timezone.now())
        return _reject(p, c, request_id, reason)
    approved = rows.filter(decision='APPROVED').count()
    if not approved: s.fail('APPROVAL_REQUIRED', '승인 단계의 결정이 없습니다. 변경 승인 단계에 결재 노드를 두십시오.', 409)
    if c.risk == 'HIGH' and not _flags(c)['expedite'] and approved < 2:
        s.fail('INVALID_APPROVERS', '위험도 높음 변경은 승인자 2명 이상이 필요합니다. 워크플로우의 승인 단계를 확인하십시오.', 409)
    _check_freeze(p, c)
    rows.filter(decision='PENDING').delete()  # designated, but the step was complete without them
    return _change_move(p, c, 'SCHEDULED', request_id, '모든 승인 단계 승인')


def save_freeze(p, data, request_id, target):
    s.check_fields(data, ['name', 'starts_at', 'ends_at', 'active', 'reason', 'expected_version'], ['name', 'starts_at', 'ends_at', 'reason', 'expected_version'])
    start, end = moment(data['starts_at'], 'starts_at'), moment(data['ends_at'], 'ends_at')
    if not start or not end or end <= start: s.fail('INVALID_WINDOW', '동결 종료 일시는 시작 이후여야 합니다.')
    active = data.get('active', True)
    if type(active) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
    if target:
        f = ChangeFreeze.objects.select_for_update().filter(organization=p.organization, id=target).first()
        if not f: s.fail('NOT_FOUND', '동결 기간을 찾을 수 없습니다.', 404)
        s.version(f, data)
        f.row_version += 1
    else:
        if data['expected_version'] != 0: s.fail('INVALID_VERSION', '새 동결 기간은 expected_version 0입니다.')
        f = ChangeFreeze(organization=p.organization)
    f.name, f.starts_at, f.ends_at, f.active = s.text(data, 'name', 200), start, end, active
    f.reason, f.updated_by = s.text(data, 'reason'), p
    f.save()
    s.record(p, f, 'CHANGE_FREEZE_SAVED', request_id, after={'name': f.name, 'starts_at': _iso(start), 'ends_at': _iso(end), 'active': active})
    from .change_steps import tell_frozen
    tell_frozen(p, f)
    return freeze_data(f), 200 if target else 201


# ---------------------------------------------------------------- releases

def create_release(p, data, request_id, target):
    s.check_fields(data, ['name', 'type', 'description', 'planned_start', 'planned_end', 'tester_id'], ['name'])
    r = Release(organization=p.organization, number=new_number(p.organization, 'REL'), owner=p)
    release_rules.edit(r, data)
    if 'tester_id' in data: _name_tester(p, r, data)
    r.save()
    history(p, 'RELEASE', r, '')
    s.record(p, r, 'RELEASE_CREATED', request_id, after={'number': r.number})
    from .objects import created
    created(p, 'RELEASE', r)
    return release_data(p, r, True), 201


def _name_tester(p, r, data):
    """Who tests the release; empty gives the test back to the owner."""
    r.tester = None if data['tester_id'] in (None, '') else _person(p, data['tester_id'], '시험 담당')
    if r.tester and not staff(r.tester): s.fail('INVALID_PERSON', '시험 담당은 릴리스 화면을 볼 수 있는 처리 담당자 중에서 고르십시오.')


def release_change(p, data, request_id, target):
    s.check_fields(data, ['change_id', 'remove', 'expected_version'], ['change_id', 'expected_version'])
    r = get_release(p, target, True); s.version(r, data)
    if r.status not in ('PLANNING', 'BUILD'): s.fail('INVALID_STATE', '계획·빌드 단계 릴리스만 변경 구성을 바꿀 수 있습니다.', 409)
    c = get_change(p, s.identifier(data['change_id']), True)
    if data.get('remove') is True:
        if c.release_id != r.id: s.fail('NOT_FOUND', '이 릴리스에 포함된 변경이 아닙니다.', 404)
        c.release = None
    else:
        if c.status not in OPEN_CHANGE: s.fail('INVALID_STATE', '진행 중인 변경만 릴리스에 넣을 수 있습니다.', 409)
        if c.release_id and c.release_id != r.id and c.release.status != 'CANCELLED': s.fail('INVALID_STATE', '다른 릴리스에 포함된 변경입니다.', 409)
        if c.release_id == r.id: s.fail('DUPLICATE_LINK', '이미 포함된 변경입니다.', 409)
        c.release = r
    s.bump(c); s.bump(r)
    s.record(p, r, 'RELEASE_CHANGE_REMOVED' if data.get('remove') is True else 'RELEASE_CHANGE_ADDED', request_id, after={'change': c.number})
    return release_data(p, r, True), 200


def update_release(p, data, request_id, target):
    """The plan of a release that is not approved for deployment yet, and who runs it."""
    s.check_fields(data, ['name', 'type', 'description', 'planned_start', 'planned_end', 'owner_id', 'tester_id', 'expected_version'], ['expected_version'])
    r = get_release(p, target, True); s.version(r, data)
    if r.status not in RELEASE_EDITABLE: s.fail('INVALID_STATE', '계획·빌드·시험 단계의 릴리스만 고칠 수 있습니다.', 409)
    if r.status not in plan_stages(r) and set(data) - {'owner_id', 'tester_id', 'expected_version'}: s.fail('INVALID_STATE', '이름, 유형, 설명, 배포 일정은 계획 단계에서만 고칩니다.', 409)
    before = {'name': r.name, 'type': r.type, 'planned_start': _iso(r.planned_start), 'planned_end': _iso(r.planned_end), 'owner': str(r.owner_id), 'tester': str(r.tester_id or '')}
    release_rules.edit(r, data)
    if 'tester_id' in data: _name_tester(p, r, data)
    if 'owner_id' in data:
        r.owner = _person(p, data['owner_id'], '책임자')
        if not release_manager(r.owner): s.fail('INVALID_PERSON', '책임자는 릴리스 관리자 중에서 고르십시오.')
    s.bump(r)
    s.record(p, r, 'RELEASE_UPDATED', request_id, before=before, after={'name': r.name, 'type': r.type, 'planned_start': _iso(r.planned_start), 'planned_end': _iso(r.planned_end), 'owner': str(r.owner_id), 'tester': str(r.tester_id or '')})
    from .process_marks import tell
    if before['owner'] != str(r.owner_id):
        tell('RELEASE', r, [r.owner], '릴리스 책임자 지정', f'{r.name} 릴리스의 책임자로 지정되었습니다.', skip=p.id)
    if r.tester_id and before['tester'] != str(r.tester_id):
        tell('RELEASE', r, [r.tester], '시험 담당 지정', f'{r.name} 릴리스의 시험 담당으로 지정되었습니다.' + (' 시험하고 결과를 등록하십시오.' if r.status == 'TESTING' else ''), skip=p.id)
    return release_data(p, r, True), 200


def release_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'reason', 'test_result', 'test_notes', 'outcome', 'outcome_notes', 'backout_performed', 'actual_start', 'actual_end', 'review_notes', 'partial_change_ids', 'failed_change_ids', 'expected_version'],
                   ['action', 'expected_version'])
    r = get_release(p, target, True); s.version(r, data)
    action = data['action']
    if action not in release_actions(p, r): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작입니다.', 409)
    reason, old = s.text(data, 'reason', 10000, action in ('CANCEL', 'REJECT')), r.status
    from .approval_lines import decide
    if r.status == 'DEPLOY_APPROVAL' and action == 'APPROVE': release_rules.deployable(r)  # nobody approves what cannot be deployed
    if r.status == 'DEPLOY_APPROVAL' and action in ('APPROVE', 'REJECT'):
        from .delegations import said_by_role
        reason = said_by_role(p, 'RELEASE', r, lambda x: release_rules.approves(x, r), reason)
    action = decide(p, 'RELEASE', r, action, reason, request_id)
    if not action:
        s.bump(r)
        return release_data(p, r, True), 200
    status = release_rules.act(p, r, action, data)
    if action == 'CANCEL':  # the links go, the history keeps what the release held
        held = ', '.join(r.changes.order_by('number').values_list('number', flat=True))
        reason += f'\n포함했던 변경: {held}' if held else ''
    move(p, 'RELEASE', r, status, request_id, reason, 'RELEASE_STATUS_CHANGED')
    release_rules.after(p, r, action, old, reason, request_id)
    return release_data(p, r, True), 200


def history_rows(p, key, obj):
    return [{'from': h.from_status, 'to': h.to_status, 'actor': h.actor.display_name, 'reason': shown(p, obj, h.reason), 'at': h.created_at}
            for h in ChangeHistory.objects.filter(organization=p.organization, object_key=key, object_id=obj.id).select_related('actor').order_by('created_at')]


def schedule(p, start, days=14):
    """Changes and freezes overlapping [start, start+days) for the change calendar."""
    end = start + timedelta(days=days)
    changes = change_query(p).filter(planned_start__lt=end, planned_end__gt=start).exclude(status__in=['CANCELLED', 'REJECTED']).order_by('planned_start')
    blocked = ChangeFreeze.objects.filter(organization=p.organization, active=True, starts_at__lt=end, ends_at__gt=start).order_by('starts_at')
    return list(changes[:200]), list(blocked[:50])
