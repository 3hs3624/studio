"""Rules of the standard process for problems (ADR-070), switched by settings of the workflow stages.

- 알려진 오류 여부: with `known_error` = ASK it is answered by [원인분석완료]; yes registers an internal known error article.
- 원인 미확인: an analysis without a result ends the problem with that 해결 구분 and a reason.
- 재발 관찰: with `observe_days` = n the resolved problem stays n days in the 해결 stage with that mark. A recurrence sends it
  back to 원인 분석, otherwise it closes by itself. A problem run by an executable workflow follows that workflow instead.
- 연결 장애 일괄 처리: the assignee finishes the linked incidents they choose with the answer of the problem.
"""
from datetime import timedelta
import uuid

from django.db import transaction
from django.utils import timezone

from . import services as s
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
    return 'RESOLVED' if setting(pr, 'PROBLEM', 'observe_days', 0) and not _staged(pr) else 'CLOSED'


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
    now = timezone.now()
    a = KnowledgeArticle.objects.create(organization=pr.organization, number=f'KB-{uuid.uuid4().hex[:10].upper()}', kind='KEDB', title=pr.title[:200], symptom=pr.description,
                                        cause=pr.root_cause, resolution=pr.workaround, audience='INTERNAL', status='PUBLISHED', created_by=p, published_by=p, published_at=now,
                                        source_key='PROBLEM', source_id=pr.id, source_number=pr.number)
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'source': pr.number, 'known_error': True})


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
                move(row.actor, 'PROBLEM', pr, 'CLOSED', request_id, f'재발 관찰 {days}일 동안 재발이 없어 자동 종료', 'PROBLEM_AUTO_CLOSED')
                closed_notice(row.actor, pr)
                closed += 1
    return closed


def closed_notice(p, pr):
    """The assignees of the linked incidents learn how the problem ended."""
    from .process_marks import tell
    people = {}
    for link in pr.incident_links.select_related('ticket__assignee'):
        if link.ticket.assignee_id: people[link.ticket.assignee_id] = link.ticket.assignee
    if pr.assignee_id: people[pr.assignee_id] = pr.assignee
    people = [x for x in people.values() if x.active]
    from .change_control import problem_query
    readable = [x for x in people if problem_query(x).filter(id=pr.id).exists()]
    tell('PROBLEM', pr, readable, '문제 종료', f'해결 구분: {KINDS.get(pr.resolution_kind, "—")}\n해결 내용: {pr.resolution}', skip=p.id)


# ---------------------------------------------------------------- linked incidents

def open_incidents(p, pr):
    return s.ticket_query(p, True).filter(problem_links__problem=pr, status__in=OPEN).select_related('incident').order_by('created_at')


def can_finish(p, pr):
    from .change_control import can_work
    from .policies import on
    return pr.status in ('KNOWN_ERROR', 'RESOLVED', 'CLOSED') and on(p.organization, 'problem.finish') and can_work(p, pr) and open_incidents(p, pr).exists()


def finish_incidents(p, pr, data, request_id):
    s.check_fields(data, ['incident_ids', 'resolution', 'expected_version'], ['incident_ids', 'expected_version'])
    s.version(pr, data)
    from .change_control import can_work
    if pr.status not in ('KNOWN_ERROR', 'RESOLVED', 'CLOSED'): s.fail('INVALID_STATE', '원인 분석이 끝난 문제에서 연결 장애를 처리완료할 수 있습니다.', 409)
    if not can_work(p, pr): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
    raw = data['incident_ids']
    from .policies import values
    policy = values(p.organization, 'problem.finish')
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
