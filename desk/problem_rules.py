"""Rules of the standard process for problems (ADR-070), switched by settings of the workflow stages.

- 알려진 오류 여부: with `known_error` = ASK it is answered by [원인분석완료]; yes registers an internal known error article.
- 원인 미확인: an analysis without a result ends the problem with that 해결 구분 and a reason.
- 재발 관찰: with `observe_days` = n the resolved problem stays n days in the 해결 stage with that mark. A recurrence sends it
  back to 원인 분석, otherwise it closes by itself. A problem run by an executable workflow follows that workflow instead.
- 종료 확인: with `close_confirm` = ON every problem that ends (observed, accepted as a risk, cause unknown) waits in the
  status CLOSING of the 종료 stage until a problem manager settles the 해결 구분 or sends it back with [다시 분석] (ADR-074).
- 위험 수용: with the policy `problem.risk` [위험 수용] ends a known problem without a solution; it is looked at again on `review_on`.
- 연결 장애 일괄 처리: the assignee finishes the linked incidents they choose with the answer of the problem.
"""
from datetime import timedelta
import uuid

from django.db import transaction
from django.utils import timezone

from . import numbers, services as s, tenancy
from .incident_rules import OPEN, setting
from .models import ChangeHistory, KnowledgeArticle, Organization, Problem, Ticket

KINDS = {'PERMANENT': '영구 해결', 'RISK_ACCEPTED': '위험 수용', 'UNKNOWN': '원인 미확인'}
ASK = {'OFF': '묻지 않음', 'ASK': '여부를 물음 · 예이면 지식 등록'}
MAX_FINISH = 500
OBSERVED = '재발 관찰'


def _staged(pr):
    from .stages import active
    return active(pr.organization, 'PROBLEM', pr.id) is not None


def can_give_up(pr): return pr.status == 'ANALYSIS' and not _staged(pr)


def after_resolution(pr):
    """Status of a resolved problem: under observation, or closed when none is set."""
    return 'RESOLVED' if setting(pr, 'PROBLEM', 'observe_days', 0) and not _staged(pr) else ending(pr)


# ---------------------------------------------------------------- the closing stage

def confirms(pr):
    return setting(pr, 'PROBLEM', 'close_confirm') == 'ON' and not _staged(pr)


def ending(pr):
    """Where a problem goes that has nothing left to do."""
    return 'CLOSING' if confirms(pr) else 'CLOSED'


def ask_confirmation(p, pr):
    from .process_marks import tell
    tell('PROBLEM', pr, managers(pr.organization), '해결 구분 확인', f'해결 구분: {KINDS.get(pr.resolution_kind, "—")}\n{pr.resolution}\n[종료 확인]으로 끝내거나 [다시 분석]으로 되돌리십시오.', skip=p.id)


def managers(organization):
    from .duties import people
    return people(organization, 'PROBLEM')


def risk_policy(pr):
    from .policies import values
    return values(pr, 'problem.risk')


def can_accept_risk(pr): return pr.status == 'KNOWN_ERROR' and not _staged(pr) and risk_policy(pr)['use'] == 'ON'


def review_date(pr, raw=None):
    """The day an accepted risk is looked at again: the given one, or the period of the policy from today."""
    from datetime import date
    from .knowledge_rules import months_after
    now = timezone.localtime()
    if raw in (None, ''): return months_after(now, risk_policy(pr)['months']).date()
    try: value = date.fromisoformat(raw)
    except (TypeError, ValueError): s.fail('INVALID_DATE', '재검토일을 확인하십시오.')
    if not now.date() < value <= months_after(now, 24).date(): s.fail('INVALID_DATE', '재검토일은 내일부터 24개월 안에서 정하십시오.')
    return value


def accept_risk(pr, data, reason):
    pr.workaround = s.text(data, 'workaround', 20000, False) or pr.workaround
    pr.resolution, pr.resolution_kind, pr.review_on = reason, 'RISK_ACCEPTED', review_date(pr, data.get('review_on'))


def confirm(pr, data):
    """[종료 확인]: the problem manager may correct the 해결 구분 that the assignee chose."""
    kind = data.get('resolution_kind') or pr.resolution_kind
    if kind not in KINDS: s.fail('INVALID_FIELD', '해결 구분을 선택하십시오.')
    pr.resolution_kind = kind
    if kind != 'RISK_ACCEPTED': pr.review_on = None
    elif data.get('review_on') or not pr.review_on: pr.review_on = review_date(pr, data.get('review_on'))


def recurred(p, pr, data, request_id):
    """[재발] names the incident that came back; it is linked when it was not yet."""
    from .change_control import _link
    given = str(data.get('incident') or '').strip()
    if not given:
        if setting(pr, 'PROBLEM', 'recur_incident') == 'REQUIRED' and not _staged(pr): s.fail('INCIDENT_REQUIRED', '재발한 장애의 번호를 입력하십시오.')
        return ''
    t = s.ticket_query(p, True).filter(number__iexact=given).first()
    if not t: s.fail('INCIDENT_NOT_FOUND', f'장애 {given}을(를) 찾을 수 없습니다.', 404)
    if not pr.incident_links.filter(ticket=t).exists(): _link(p, pr, str(t.id), request_id)
    return f'재발 장애 {t.number}: '


def can_review_risk(p, pr):
    from .change_control import problem_manager
    return pr.status == 'CLOSED' and pr.resolution_kind == 'RISK_ACCEPTED' and pr.review_on is not None and problem_manager(p)


def review_risk(p, pr, data, request_id):
    """[재검토]: the risk stays accepted until the next date, or without a date the reviews end."""
    s.check_fields(data, ['reason', 'review_on', 'expected_version'], ['reason', 'expected_version'])
    s.version(pr, data)
    if not can_review_risk(p, pr): s.fail('INVALID_STATE', '재검토할 위험 수용 문제가 아니거나 권한이 없습니다.', 409)
    before, reason = pr.review_on, s.text(data, 'reason', 2000)
    pr.review_on = review_date(pr, data['review_on']) if data.get('review_on') else None
    s.bump(pr)
    s.record(p, pr, 'PROBLEM_RISK_REVIEWED', request_id, before={'review_on': before.isoformat()}, after={'review_on': pr.review_on.isoformat() if pr.review_on else None, 'reason': reason})
    return dict(id=str(pr.id), version=pr.row_version, review_on=pr.review_on.isoformat() if pr.review_on else None), 200


def deadlines(now=None):
    """Scheduled job: the target date draws near, the observation ends tomorrow, an accepted risk is due for a review."""
    from .incident_rules import _business_days
    from .objects import extension
    from .policies import values
    from .record_deadlines import _each, _once
    now = now or timezone.now()
    today = timezone.localtime(now).date()

    def target(pr):
        days = values(pr, 'problem.due')['days']
        row = extension(pr.organization, 'PROBLEM', pr.id) if days else None
        due = (row.values if row else {}).get('target_date')
        if not due or _business_days(now, days, pr).date().isoformat() < due: return 0
        return _once('PROBLEM', pr, [pr.assignee] if pr.assignee_id else managers(pr.organization), '문제 목표일', f'목표일은 {due}입니다.' + (' 목표일이 지났습니다.' if due < today.isoformat() else ''), 'target', due)

    def observed(pr):
        until = observed_until(pr)
        if not until or not until - timedelta(days=1) <= now < until: return 0
        return _once('PROBLEM', pr, [pr.assignee] if pr.assignee_id else managers(pr.organization), '재발 관찰 종료 예고', f'재발 관찰이 {timezone.localtime(until):%Y-%m-%d %H:%M}에 끝납니다. 같은 장애가 생겼으면 [재발]을 누르십시오.', 'observed', until.isoformat())

    def risk(pr): return _once('PROBLEM', pr, managers(pr.organization), '위험 수용 재검토', f'재검토일 {pr.review_on}이 되었습니다. 계속 받아들일지 확인하십시오. 고치기로 하면 새 문제로 등록합니다.', 'risk', pr.review_on.isoformat())
    rows = Problem.objects.select_related('organization', 'assignee')
    return (_each(rows.filter(status__in=['ANALYSIS', 'KNOWN_ERROR']), target) + _each(rows.filter(status='RESOLVED'), observed)
            + _each(rows.filter(status='CLOSED', resolution_kind='RISK_ACCEPTED', review_on__lte=today), risk))


def answer_known_error(p, pr, data, request_id):
    """The answer of [원인분석완료]; yes copies cause and workaround into an article for the people who handle incidents."""
    raw = data.get('known_error')
    if setting(pr, 'PROBLEM', 'known_error') != 'ASK':
        if raw not in (None, ''): s.fail('INVALID_FIELD', '알려진 오류 여부를 묻지 않는 설정입니다.')
        return
    if raw not in ('Y', 'N', True, False): s.fail('KNOWN_ERROR_REQUIRED', '알려진 오류 여부를 선택하십시오.')
    pr.known_error = raw in ('Y', True)
    from .knowledge import registered
    if not pr.known_error or registered('PROBLEM', pr): return
    from .policies import values
    given, now = values(pr, 'knowledge.known_error'), timezone.now()
    direct = given['mode'] == 'DIRECT'
    a = KnowledgeArticle.objects.create(organization=pr.organization, number=numbers.new(pr.organization, 'KB'), tenant_id=tenancy.of(pr), kind='KEDB', title=pr.title[:200], symptom=pr.description,
                                        cause=pr.root_cause, resolution=pr.workaround, audience='INTERNAL', status='PUBLISHED' if direct else 'REVIEW', created_by=p, published_by=p if direct else None, published_at=now if direct else None,
                                        source_key='PROBLEM', source_id=pr.id, source_number=pr.number)
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'source': pr.number, 'known_error': True})
    from .knowledge_rules import ask_known_error_check
    ask_known_error_check(p, a, given)


def resolution_kind(data):
    value = data.get('resolution_kind') or 'PERMANENT'
    if value not in KINDS: s.fail('INVALID_FIELD', '해결 구분을 선택하십시오.')
    return value


# ---------------------------------------------------------------- observation

def _resolved_at(pr):
    return ChangeHistory.objects.filter(organization=pr.organization, object_key='PROBLEM', object_id=pr.id, to_status='RESOLVED').order_by('-created_at').first()


def observed_until(pr):
    row = _resolved_at(pr) if pr.status == 'RESOLVED' else None
    days = setting(pr, 'PROBLEM', 'observe_days', 0)
    return row.created_at + timedelta(days=days) if row and days else None


def close_observed(now=None, limit=100):
    """Scheduled job: closes problems whose observation ended without a recurrence. The person who resolved it is the actor."""
    from .change_control import move
    now, closed = now or timezone.now(), 0
    waiting = Problem.objects.filter(status='RESOLVED')
    for org in Organization.objects.filter(active=True, id__in=waiting.values('organization_id')):
        for ident in list(waiting.filter(organization=org).order_by('updated_at').values_list('id', flat=True)):
            if closed >= limit: return closed
            with transaction.atomic():
                Organization.objects.select_for_update().get(pk=org.pk)
                pr = Problem.objects.select_for_update().get(id=ident)
                row, days = _resolved_at(pr), setting(pr, 'PROBLEM', 'observe_days', 0)
                if not days or pr.status != 'RESOLVED' or not row or row.created_at > now - timedelta(days=days): continue
                request_id = uuid.uuid4()
                if confirms(pr):
                    move(row.actor, 'PROBLEM', pr, 'CLOSING', request_id, f'재발 관찰 {days}일 동안 재발이 없음', 'PROBLEM_OBSERVED')
                    ask_confirmation(row.actor, pr)
                else:
                    move(row.actor, 'PROBLEM', pr, 'CLOSED', request_id, f'재발 관찰 {days}일 동안 재발이 없어 자동 종료', 'PROBLEM_AUTO_CLOSED')
                    closed_notice(row.actor, pr)
                closed += 1
    return closed


def closed_notice(p, pr):
    """The assignees of the linked incidents learn how the problem ended."""
    from .process_marks import tell
    people, by = {}, {}
    for link in pr.incident_links.select_related('ticket__assignee'):
        if link.ticket.assignee_id: people[link.ticket.assignee_id], by[link.ticket.assignee_id] = link.ticket.assignee, link.ticket
    if pr.assignee_id: people[pr.assignee_id] = pr.assignee
    people = [x for x in people.values() if x.active]
    from .change_control import problem_query
    readable = [x for x in people if problem_query(x).filter(id=pr.id).exists()]
    text = f'해결 구분: {KINDS.get(pr.resolution_kind, "—")}\n해결 내용: {pr.resolution}'
    tell('PROBLEM', pr, readable, '문제 종료', text, skip=p.id)
    for x in people:  # who may not open the problem hears it on the incident
        if x not in readable and x.id in by: tell('INCIDENT', by[x.id], [x], '연결된 문제 종료', f'{pr.number}\n{text}', skip=p.id)


# ---------------------------------------------------------------- linked incidents

def open_incidents(p, pr):
    return s.ticket_query(p, True).filter(problem_links__problem=pr, status__in=OPEN).select_related('incident').order_by('created_at')


def can_finish(p, pr):
    from .change_control import can_work
    from .policies import on
    return pr.status in ('KNOWN_ERROR', 'RESOLVED', 'CLOSING', 'CLOSED') and on(pr, 'problem.finish') and can_work(p, pr) and open_incidents(p, pr).exists()


def changes_done(pr):
    """A problem with changes is solved once one of them ended successfully."""
    linked = pr.changes.exclude(status__in=['CANCELLED', 'REJECTED'])
    if linked.exists() and not linked.filter(status='CLOSED', outcome='SUCCESSFUL').exists():
        s.fail('CHANGE_NOT_COMPLETED', '연결된 변경 중 성공적으로 종료된 건이 있어야 해결할 수 있습니다.', 409)


def finish_incidents(p, pr, data, request_id):
    s.check_fields(data, ['incident_ids', 'resolution', 'expected_version'], ['incident_ids', 'expected_version'])
    s.version(pr, data)
    from .change_control import can_work
    if pr.status not in ('KNOWN_ERROR', 'RESOLVED', 'CLOSING', 'CLOSED'): s.fail('INVALID_STATE', '원인 분석이 끝난 문제에서 연결 장애를 처리완료할 수 있습니다.', 409)
    if not can_work(p, pr): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
    raw = data['incident_ids']
    from .policies import values
    policy = values(pr, 'problem.finish')
    if policy['use'] != 'ON': s.fail('POLICY_OFF', '연결 장애 일괄 처리를 사용하지 않는 설정입니다.', 409)
    if not isinstance(raw, list) or not 1 <= len(raw) <= policy['incidents']: s.fail('INVALID_FIELD', f"장애를 1~{policy['incidents']}건 선택하십시오.")
    resolution = s.text(data, 'resolution', 10000, required=False) or pr.resolution or pr.workaround
    from .data_access import can_write
    from .incident_rules import finish, finish_children
    done = []
    for ident in dict.fromkeys(s.identifier(x) for x in raw):
        t = s.get_ticket(p, ident, True)
        if not pr.incident_links.filter(ticket=t).exists(): s.fail('NOT_FOUND', '이 문제에 연결된 장애가 아닙니다.', 404)
        if t.status not in OPEN:
            if t.number in done or t.status == 'CLOSED': continue  # finished with its parent a moment ago
            s.fail('INVALID_STATE', f'{t.number}: 진행 중인 장애가 아닙니다.', 409)
        if not s.staff(p, t) or not can_write(p, 'incidents', t, 'requested_by', 'assignee_id'): s.fail('FORBIDDEN', f'{t.number}: 처리 권한이 없습니다.', 403)
        finish(p, t, resolution, f'문제 {pr.number}의 해결로 함께 처리완료', request_id)
        finish_children(p, t, request_id)
        done.append(t.number)
    s.bump(pr)
    s.record(p, pr, 'PROBLEM_INCIDENTS_FINISHED', request_id, after={'incidents': done})
    return dict(id=str(pr.id), version=pr.row_version, finished=done), 200
