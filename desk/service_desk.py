"""Service desk common functions (ADR-022).

- Stage stepper: the main status path of incidents, service requests, problems and changes, with the current stage.
- Per-stage comments: every comment is labelled with the stage the record was in when it was written
  (derived from the status history, so comments stay append-only).
- Handling time (처리 소요시간): elapsed, working (IN_PROGRESS), waiting (PENDING) and approval-waiting time from the
  status history, calculated automatically.
- Service request priority: impact × urgency → priority 1..5, same matrix as incidents.
- Rule-based assignment: classification rules (keywords, incident priority, catalog item, requester department)
  route a new incident or service request to a work group or person and notify them.
- Feedback: improvement ideas and defect reports from any user, handled by console operators.
"""
import uuid
from datetime import timedelta

from django.db.models import Q
from django.utils import timezone

from . import services as s
from .models import (AssignmentRule, CatalogItem, Department, Feedback, Group, Incident, Membership, Notification, Person,
                     RequestPriority, StatusHistory, Ticket, WorkAssignment, FEEDBACK_STATUSES)

PATHS = {
    'INCIDENT': ['NEW', 'ASSIGNED', 'IN_PROGRESS', 'RESOLVED', 'CLOSED'],
    'SERVICE_REQUEST': ['PENDING_APPROVAL', 'APPROVED', 'IN_PROGRESS', 'FULFILLED', 'CLOSED'],
    'PROBLEM': ['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED', 'CLOSED'],
    'CHANGE': ['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'REVIEW', 'CLOSED'],
}
ON_PATH = {'PENDING': 'IN_PROGRESS'}  # off-path states shown on the stage they pause
STOPPED = {'REJECTED', 'CANCELLED', 'TRANSFERRED'}


def _label(key, status):
    if key in ('INCIDENT', 'SERVICE_REQUEST'):
        from .templatetags.desk_tags import state_label
        return state_label(status)
    from .templatetags.desk_tags import change_label
    return change_label(status)


def steps(key, status):
    path = PATHS[key]
    current = ON_PATH.get(status, status)
    at = path.index(current) if current in path else None
    out = []
    for i, st in enumerate(path):
        state = 'todo' if at is None or i > at else 'done' if i < at or st == 'CLOSED' else 'current'
        label = _label(key, st)
        if state == 'current' and status != st: label += f' · {_label(key, status)}'
        out.append(dict(label=label, state=state))
    if status in STOPPED: out.append(dict(label=_label(key, status), state='stopped'))
    return out


def steps_section(key):
    def provider(p, obj, params):
        out = steps(key, obj.status)
        if isinstance(obj, Ticket): stage_people(key, obj, out)
        return dict(kind='steps', steps=out)
    return provider


def stage_people(key, t, out):
    """Adds to each stage who handled it and when, from the status history (task performer and handling time):
    a finished stage names the person who moved the record on and how long the stage took; the current stage names
    who is handling it now and how long it has been running."""
    path = PATHS[key]
    entered, last = {}, None  # stage -> (entered_at, entered_by), latest visit; a pause (PENDING) stays on its stage
    for h in StatusHistory.objects.filter(ticket=t).select_related('actor').order_by('created_at', 'id'):
        st = ON_PATH.get(h.to_status, h.to_status)
        if st in path and st != last: entered[st] = (h.created_at, h.actor)
        last = st
    now = timezone.now()
    for i, step in enumerate(out[:len(path)]):
        st = path[i]
        if st not in entered: continue
        start, by = entered[st]
        if step['state'] == 'current':
            handler = t.assignee.display_name if t.assignee_id else f'{t.group.name} (담당자 미배정)'
            if t.status == 'PENDING_APPROVAL':  # the approval stage is handled by the designated approver
                from .catalog import approval_for
                approval = approval_for(t)
                if approval: handler = f'{approval.approver.display_name} (승인자)'
            step.update(who=f'처리 중 · {handler}', at=start.isoformat(), took=f'경과 {duration((now - start).total_seconds())}')
        elif step['state'] == 'done':
            nxt = next((entered[n] for n in path[i + 1:] if n in entered and entered[n][0] >= start), None)
            if st == path[-1] or nxt is None:
                step.update(who=f'완료 · {by.display_name}', at=start.isoformat())
            else:
                step.update(who=f'처리 · {nxt[1].display_name}', at=nxt[0].isoformat(), took=f'소요 {duration((nxt[0] - start).total_seconds())}')


# ---------------------------------------------------------------- per-stage comments and handling time

def stage_timeline(t):
    """[(changed_at, status)] in order; the first entry is the creation status."""
    return [(h.created_at, h.to_status) for h in StatusHistory.objects.filter(ticket=t).order_by('created_at', 'id')]


def stage_at(timeline, at):
    status = timeline[0][1] if timeline else None
    for when, st in timeline:
        if when <= at: status = st
        else: break
    return status


def with_stages(provider):
    """Wraps a comments provider: each comment title gets the stage it was written in."""
    from django.utils.dateparse import parse_datetime

    def wrapped(p, obj, params):
        out = provider(p, obj, params)
        if not out or out.get('kind') != 'timeline': return out
        line = stage_timeline(obj)
        key = 'INCIDENT' if obj.type == 'INCIDENT' else 'SERVICE_REQUEST'
        for item in out['items']:
            st = stage_at(line, parse_datetime(item['at'])) if item.get('at') else None
            if st: item['title'] = f"[{_label(key, st)}] {item['title']}"
        out['note'] = '댓글 앞의 [단계]는 작성 당시의 처리 단계입니다.'
        return out
    return wrapped


WAITING = {'PENDING'}
APPROVAL = {'PENDING_APPROVAL'}
WORKING = {'IN_PROGRESS'}
DONE = {'RESOLVED', 'FULFILLED', 'CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED'}


def handling_time(t, now=None):
    """Seconds per bucket from the status history: elapsed until done, working, waiting, approval waiting."""
    now = now or timezone.now()
    line = stage_timeline(t)
    if not line: return None
    buckets = dict(working=0.0, waiting=0.0, approval=0.0)
    end = None
    for i, (when, st) in enumerate(line):
        nxt = line[i + 1][0] if i + 1 < len(line) else now
        span = max((nxt - when).total_seconds(), 0)
        if st in WORKING: buckets['working'] += span
        elif st in WAITING: buckets['waiting'] += span
        elif st in APPROVAL: buckets['approval'] += span
        if st not in DONE: end = None
        elif end is None: end = when  # first completion after the last reopening
    finished = end is not None
    buckets['elapsed'] = max(((end or now) - t.created_at).total_seconds(), 0)
    buckets['finished'] = finished
    return buckets


def duration(seconds):
    minutes = int(seconds // 60)
    d, rem = divmod(minutes, 1440)
    h, m = divmod(rem, 60)
    return (f'{d}일 ' if d else '') + (f'{h}시간 ' if h or d else '') + f'{m}분'


def effort_section(p, obj, params):
    if not (s.staff(p, obj) or s.manager(p)): return None
    b = handling_time(obj)
    if not b: return None
    pairs = [('접수 후 ' + ('완료까지' if b['finished'] else '현재까지'), duration(b['elapsed'])), ('처리 중 시간', duration(b['working']))]
    if b['waiting']: pairs.append(('대기 시간', duration(b['waiting'])))
    if b['approval']: pairs.append(('승인 대기 시간', duration(b['approval'])))
    return dict(kind='pairs', pairs=pairs, note='상태 이력으로 자동 계산합니다. 처리 중 시간은 "처리 중" 상태였던 시간의 합(투입 공수 기준)이며 달력 시간입니다.')


# ---------------------------------------------------------------- service request priority

LEVELS = {1: '높음', 2: '보통', 3: '낮음'}


def priority_of(t):
    row = RequestPriority.objects.filter(ticket=t).first()
    return dict(impact=row.impact, urgency=row.urgency, priority=row.priority, version=row.row_version) if row else None


def set_priority(p, data, request_id, target):
    s.check_fields(data, ['impact', 'urgency', 'expected_version'], ['impact', 'urgency', 'expected_version'])
    from .catalog import get_request
    from .data_access import can_write
    t = get_request(p, target, True)
    s.version(t, data)
    if not (s.staff(p, t) or s.manager(p)) or not can_write(p, 'requests', t, 'requested_by', 'assignee_id'):
        s.fail('FORBIDDEN', '우선순위 지정 권한이 없습니다.', 403)
    if t.status in DONE: s.fail('INVALID_STATE', '완료·종료된 요청의 우선순위는 바꿀 수 없습니다.', 409)
    impact, urgency = data['impact'], data['urgency']
    if type(impact) is not int or type(urgency) is not int or impact not in (1, 2, 3) or urgency not in (1, 2, 3):
        s.fail('INVALID_PRIORITY', '영향도와 긴급도는 1~3입니다.')
    row = RequestPriority.objects.filter(ticket=t).first()
    before = dict(impact=row.impact, urgency=row.urgency, priority=row.priority) if row else None
    from .itsm_rules import priority as rule_priority  # no-code priority matrix (ADR-030)
    level = rule_priority(p.organization, 'SERVICE_REQUEST', impact, urgency, t)
    if row:
        row.impact, row.urgency, row.priority, row.updated_by = impact, urgency, level, p
        row.row_version += 1; row.save()
    else:
        row = RequestPriority.objects.create(organization=p.organization, ticket=t, impact=impact, urgency=urgency, priority=level, updated_by=p)
    s.bump(t)
    s.record(p, t, 'REQUEST_PRIORITY_SET', request_id, before=before, after=dict(impact=impact, urgency=urgency, priority=row.priority))
    return dict(ticket_id=str(t.id), version=t.row_version, impact=impact, urgency=urgency, priority=row.priority), 200


# ---------------------------------------------------------------- rule-based assignment

def can_rules(p):
    return s.manager(p)


def rule_data(r):
    return dict(id=str(r.id), name=r.name, object_key=r.object_key, order=r.order, keywords=r.keywords, max_priority=r.max_priority,
                catalog_item=dict(id=str(r.catalog_item_id)) if r.catalog_item_id else None,
                department=dict(id=str(r.department_id), name=r.department.name) if r.department_id else None,
                group=dict(id=str(r.group_id), name=r.group.name), assignee=s.person_data(r.assignee) if r.assignee_id else None,
                notify=r.notify, active=r.active, version=r.row_version)


def eligible(group, person):
    """An assignee must be an active agent who is a member of the group (checked on save and again on every use)."""
    return bool(person and person.active and person.user.is_active and Membership.objects.filter(group=group, person=person).exists()
                and 'AGENT' in s.roles(person))


def _words(text):
    return [w.strip().casefold() for w in (text or '').split(',') if w.strip()]


def _rule_fields(p, r, data, create):
    if 'name' in data or create: r.name = s.text(data, 'name', 200)
    if create:
        if data.get('object_key') not in ('INCIDENT', 'SERVICE_REQUEST'): s.fail('INVALID_FIELD', '대상은 INCIDENT 또는 SERVICE_REQUEST입니다.')
        r.object_key = data['object_key']
    if 'order' in data:
        if type(data['order']) is not int or not 0 <= data['order'] <= 999: s.fail('INVALID_FIELD', '순서는 0~999입니다.')
        r.order = data['order']
    if 'keywords' in data: r.keywords = s.text(data, 'keywords', 300, False)
    if 'max_priority' in data:
        v = data['max_priority']
        if v in (None, ''): r.max_priority = None
        elif type(v) is int and 1 <= v <= 5 and r.object_key == 'INCIDENT': r.max_priority = v
        else: s.fail('INVALID_FIELD', '우선순위 조건은 장애에만, 1~5로 지정합니다.')
    if 'catalog_item_id' in data:
        v = data['catalog_item_id']
        if v in (None, ''): r.catalog_item = None
        else:
            item = CatalogItem.objects.filter(organization=p.organization, id=s.identifier(v)).first()
            if not item or r.object_key != 'SERVICE_REQUEST': s.fail('INVALID_FIELD', '서비스 항목 조건은 서비스 요청에만 지정합니다.')
            r.catalog_item = item
    if 'department_id' in data:
        v = data['department_id']
        r.department = None if v in (None, '') else Department.objects.filter(organization=p.organization, id=s.identifier(v), active=True).first()
        if v not in (None, '') and not r.department: s.fail('INVALID_FIELD', '부서를 확인하십시오.')
    if 'group_id' in data or create:
        g = Group.objects.filter(organization=p.organization, id=s.identifier(data.get('group_id')), active=True).first()
        if not g: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
        r.group = g
    if 'assignee_id' in data or create:
        v = data.get('assignee_id')
        r.assignee = None if v in (None, '') else Person.objects.filter(organization=p.organization, id=s.identifier(v)).first()
        if v not in (None, '') and not eligible(r.group, r.assignee): s.fail('INVALID_ASSIGNEE', '담당자는 지정한 작업그룹의 활성 처리자(구성원)여야 합니다.')
    elif 'group_id' in data and r.assignee_id and not eligible(r.group, r.assignee):  # group changed under a kept assignee
        s.fail('INVALID_ASSIGNEE', '담당자는 지정한 작업그룹의 활성 처리자(구성원)여야 합니다.')
    for key in ('notify', 'active'):
        if key in data:
            if type(data[key]) is not bool: s.fail('INVALID_FIELD', f'{key}는 참/거짓입니다.')
            setattr(r, key, data[key])
    if not (r.keywords or r.max_priority or r.catalog_item_id or r.department_id):
        s.fail('INVALID_RULE', '조건(검색어·우선순위·서비스 항목·요청 부서)을 하나 이상 지정하십시오.')


RULE_FIELDS = ['name', 'object_key', 'order', 'keywords', 'max_priority', 'catalog_item_id', 'department_id', 'group_id', 'assignee_id', 'notify', 'active']


def rule_create(p, data, request_id, target):
    if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    s.check_fields(data, RULE_FIELDS, ['name', 'object_key', 'group_id'])
    r = AssignmentRule(organization=p.organization, updated_by=p)
    _rule_fields(p, r, data, True)
    r.save()
    s.record(p, r, 'ASSIGNMENT_RULE_CREATED', request_id, after=rule_data(r))
    return rule_data(r), 201


def rule_update(p, data, request_id, target):
    if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    s.check_fields(data, [*RULE_FIELDS[:1], *RULE_FIELDS[2:], 'expected_version'], ['expected_version'])
    r = AssignmentRule.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not r: s.fail('NOT_FOUND', '규칙을 찾을 수 없습니다.', 404)
    s.version(r, data)
    before = rule_data(r)
    _rule_fields(p, r, data, False)
    r.updated_by = p
    s.bump(r)
    s.record(p, r, 'ASSIGNMENT_RULE_UPDATED', request_id, before=before, after=rule_data(r))
    return rule_data(r), 200


def matches(r, t):
    words = _words(r.keywords)
    if words:
        hay = f'{t.title}\n{t.description}'.casefold()
        if not any(w in hay for w in words): return False
    if r.max_priority:
        inc = Incident.objects.filter(ticket=t).first()
        if not inc or inc.priority > r.max_priority: return False
    if r.catalog_item_id:
        sr = getattr(t, 'service_request', None)
        if not sr or sr.catalog_version.item_id != r.catalog_item_id: return False
    if r.department_id and t.requested_by.department_id != r.department_id: return False
    return True


def _apply(p, key, t, group, assignee, reason, request_id, audit):
    old_group, old_status = t.group_id, t.status
    t.group = group
    if assignee: t.assignee = assignee
    if key == 'INCIDENT' and t.status == 'NEW': t.status = 'ASSIGNED'  # same as a manual group assignment: the group can pick it up
    s.bump(t)
    if t.status != old_status: s.history(p, t, old_status, reason)
    WorkAssignment.objects.create(organization=t.organization, object_key=key, object_id=t.id, kind='PERSON' if assignee else 'GROUP',
                                  from_group_id=old_group, to_group=group, to_person=assignee, reason=reason, actor=p)
    s.record(p, t, 'AUTO_ASSIGNED', request_id, after={**audit, 'group': group.name, 'assignee': str(assignee.id) if assignee else None})


def auto_assign(p, key, t, request_id):
    """Apply the active ASSIGNMENT decision table (ADR-036) or, without one, the first matching active rule to a
    just-created record. Returns the rule, the decision table, or None."""
    from . import decision_tables as dt
    decided = dt.assignment(t.organization, key, t)
    if decided is not None:
        table, index, row = decided
        if row is None: return None
        group, assignee = dt.choose(table, index, row, key)
        if not group: return None
        name = f'{table.name} · {row["label"] or index + 1}'
        _apply(p, key, t, group, assignee, f'결정 테이블: {name}', request_id,
               {'decision_table': table.code, 'row': index, 'strategy': row['then'].get('strategy', 'FIXED')})
        if row['then'].get('notify', True): _notify(t, name, group, assignee, '결정 테이블')
        return table
    for r in AssignmentRule.objects.filter(organization=t.organization, object_key=key, active=True, group__active=True).select_related('group', 'assignee').order_by('order', 'created_at'):
        if not matches(r, t): continue
        assignee = r.assignee if r.assignee_id and eligible(r.group, r.assignee) else None  # otherwise the group queue
        _apply(p, key, t, r.group, assignee, f'자동 할당 규칙: {r.name}', request_id, {'rule': str(r.id)})
        if r.notify: _notify(t, r.name, r.group, assignee, '자동 할당 규칙')
        return r
    return None


def _notify(t, name, group, assignee, source):
    people = [assignee] if assignee else [m.person for m in Membership.objects.filter(group=group, person__active=True, person__user__is_active=True).select_related('person')]
    from .itsm_flow import url
    link = url('INCIDENT' if t.type == 'INCIDENT' else 'SERVICE_REQUEST', t.id)
    subject = f"[{'장애' if t.type == 'INCIDENT' else '서비스 요청'} 배정] {t.number} {t.title}"[:200]
    key = uuid.uuid4().hex
    for person in {x.id: x for x in people}.values():
        Notification.objects.create(organization=t.organization, recipient=person, ticket=t, kind='WORK_ASSIGNED', subject=subject,
                                    body=f'{source} "{name}"에 따라 {group.name}' + (f' / {assignee.display_name}' if assignee else '') + '에 배정되었습니다.',
                                    link=link, object_key='INCIDENT' if t.type == 'INCIDENT' else 'SERVICE_REQUEST', object_id=t.id, dispatch_key=key)


# ---------------------------------------------------------------- feedback

FEEDBACK_KINDS = {'IMPROVEMENT': '개선 요청', 'DEFECT': '결함 신고'}
FEEDBACK_LABELS = {'NEW': '접수', 'ACCEPTED': '검토 중', 'DONE': '반영 완료', 'REJECTED': '반려'}


def handler(p):
    return s.can_console(p) or 'ORG_ADMIN' in s.roles(p)


def feedback_query(p):
    from .object_security import row_filter
    qs = Feedback.objects.filter(organization=p.organization).select_related('created_by', 'handled_by')
    if not handler(p): qs = qs.filter(created_by=p)
    return row_filter(p, 'FEEDBACK', qs)


def feedback_get(p, ident, lock=False):
    qs = feedback_query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '피드백을 찾을 수 없습니다.', 404)
    return row


def feedback_actions(p, f):
    if not handler(p): return []
    acts = {'NEW': ['ACCEPT', 'REJECT'], 'ACCEPTED': ['COMPLETE', 'REJECT'], 'DONE': [], 'REJECTED': []}[f.status]
    from .statemachine import disabled
    off = disabled(p.organization, 'FEEDBACK')
    return [a for a in acts if a not in off]


def feedback_data(p, f, detail=False):
    d = dict(id=str(f.id), number=f.number, kind=f.kind, title=f.title, status=f.status, page=f.page, created_at=f.created_at.isoformat(),
             updated_at=f.updated_at.isoformat(), version=f.row_version, allowed_actions=feedback_actions(p, f),
             created_by=s.person_data(f.created_by), response=f.response)
    if detail:
        d.update(body=f.body, handled_by=s.person_data(f.handled_by) if f.handled_by_id else None)
    return d


def feedback_create(p, data, request_id, target):
    s.check_fields(data, ['kind', 'title', 'body', 'page'], ['kind', 'title', 'body'])
    if data['kind'] not in FEEDBACK_KINDS: s.fail('INVALID_FIELD', '유형은 IMPROVEMENT 또는 DEFECT입니다.')
    page = s.text(data, 'page', 300, False)
    if page and not page.startswith('/'): s.fail('INVALID_FIELD', '화면 주소는 /로 시작하는 경로입니다.')
    f = Feedback.objects.create(organization=p.organization, number=f'FB-{uuid.uuid4().hex[:10].upper()}', kind=data['kind'],
                                title=s.text(data, 'title', 200), body=s.text(data, 'body', 10000), page=page, created_by=p)
    s.record(p, f, 'FEEDBACK_CREATED', request_id, after={'number': f.number, 'kind': f.kind})
    return feedback_data(p, f, True), 201


def feedback_action(p, data, request_id, target):
    s.check_fields(data, ['action', 'response', 'expected_version'], ['action', 'expected_version'])
    f = feedback_get(p, target, True); s.version(f, data)
    act = data['action']
    if act not in feedback_actions(p, f): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    old = f.status
    f.status = {'ACCEPT': 'ACCEPTED', 'COMPLETE': 'DONE', 'REJECT': 'REJECTED'}[act]
    response = s.text(data, 'response', 4000, act in ('COMPLETE', 'REJECT'))
    if response: f.response = response
    f.handled_by = p
    s.bump(f)
    s.record(p, f, f'FEEDBACK_{act}', request_id, before={'status': old}, after={'status': f.status})
    return feedback_data(p, f, True), 200


# ---------------------------------------------------------------- command plumbing

OPS = {'sd_priority': set_priority, 'sd_rule_create': rule_create, 'sd_rule_update': rule_update,
       'fb_create': feedback_create, 'fb_action': feedback_action}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if op.startswith('sd_rule') and not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)


def replay(p, op, data, result, target):
    if op == 'sd_priority':
        from .catalog import get_request
        from .data_access import can_write
        t = get_request(p, target)
        if not (s.staff(p, t) or s.manager(p)) or not can_write(p, 'requests', t, 'requested_by', 'assignee_id'): s.fail('FORBIDDEN', '우선순위 지정 권한이 없습니다.', 403)
    elif op.startswith('sd_rule'):
        if not can_rules(p): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    else:
        feedback_get(p, target or result.get('id'))
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
