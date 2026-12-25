"""Notices of the process standard that follow a step of a record by themselves (ADR-072): registered, a new record to
receive, how it ended, 재처리, a public comment. One call per status change, made where the history is written.

These notices only tell people about records they already may open; how much of it becomes e-mail is the policy
`notice.mail`."""
LABELS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청', 'PROBLEM': '문제', 'CHANGE': '변경'}
OVER = ('CLOSED', 'CANCELLED', 'TRANSFERRED', 'REJECTED')


def _tell(*args, **more):
    from .process_marks import tell
    tell(*args, **more)


def _receivers(t):
    """접수 담당 of the group; its managers and the service managers when it has none."""
    from .permissions import people_with
    members = people_with(t.organization, 'service.receive').filter(membership__group_id=t.group_id).distinct()
    found = list(members)
    if found: return found
    from .record_rules import leads
    return leads(t)


def ticket_moved(p, t, old, reason=''):
    """After the history row of an incident or a service request."""
    from .process_marks import close_kind
    key = 'INCIDENT' if t.type == 'INCIDENT' else 'SERVICE_REQUEST'
    if not old and t.status not in OVER:
        _tell(key, t, [t.requested_by], '등록 완료', f'{LABELS[key]}이(가) 등록되었습니다. 진행 상황은 이 화면에서 확인할 수 있습니다.')
    if key == 'INCIDENT' and t.status == 'NEW' and old in ('', 'RETURNED'): _tell(key, t, _receivers(t), '새 장애', f'접수할 장애가 있습니다. 작업그룹: {t.group.name}', skip=p.id)
    if old in ('FULFILLED', 'RESOLVED', 'CLOSED') and t.status == 'IN_PROGRESS':
        if key == 'INCIDENT' and t.assignee_id: _tell(key, t, [t.assignee], '재처리 요청', f'끝난 장애를 다시 처리해 달라는 요청입니다.\n사유: {reason}', skip=p.id)
        from .record_rules import reopened
        reopened(p, key, t, reason)
    if t.status == 'CLOSED' and old != 'CLOSED':
        if key == 'SERVICE_REQUEST': _tell(key, t, [t.requested_by], '종료', f'요청이 끝났습니다. 종료 구분: {close_kind(key, t)}')
        elif not _part_of_another(): _tell(key, t, [t.requested_by], '처리 결과', f'장애 처리가 끝났습니다.\n조치 내용: {t.incident.resolution}')
    if t.status in OVER and old not in OVER:
        from .record_rules import original_ended
        original_ended(t)


def _part_of_another():
    """An incident finished with its parent or its problem was announced by that step (incident_rules.finish)."""
    from .stage_actions import requirements_off
    return requirements_off()


def record_moved(p, key, obj, old, reason=''):
    """After the history row of a problem or a change."""
    if key not in ('PROBLEM', 'CHANGE'): return
    if obj.status in ('NEW', 'DRAFT') and old in ('', 'RETURNED'):
        from .permissions import people_with
        _tell(key, obj, list(people_with(obj.organization, 'change.manage')), f'새 {LABELS[key]}', f'접수할 {LABELS[key]}이(가) 있습니다.', skip=p.id)
    if key == 'CHANGE' and obj.status == 'REVIEW' and old != 'REVIEW':
        from .change_rules import may_review
        from .permissions import people_with
        _tell(key, obj, [x for x in people_with(obj.organization, 'change.manage') if may_review(x, obj)], '사후검토 요청', '변경 처리가 끝났습니다. 결과를 검토하십시오.', skip=p.id)
    if key == 'CHANGE' and obj.status == 'CLOSED' and old != 'CLOSED':
        from .templatetags.desk_tags import change_label
        result = f'변경이 끝났습니다. 결과: {change_label(obj.outcome) if obj.outcome else "—"}'
        _tell(key, obj, [obj.requested_by, *([obj.assignee] if obj.assignee_id else [])], '변경 결과', result, skip=None if p.id == obj.requested_by_id else p.id)
        if obj.problem_id and obj.problem.assignee_id: _tell('PROBLEM', obj.problem, [obj.problem.assignee], '연결 변경 결과', f'{obj.number}: {result}', skip=p.id)


def commented(p, t, visibility):
    """N-66: a public comment reaches the other side, never the person who wrote it."""
    if visibility != 'PUBLIC': return
    key = 'INCIDENT' if t.type == 'INCIDENT' else 'SERVICE_REQUEST'
    _tell(key, t, [t.requested_by, *([t.assignee] if t.assignee_id else [])], '댓글', f'{p.display_name}님이 공개 댓글을 남겼습니다.', skip=p.id)
