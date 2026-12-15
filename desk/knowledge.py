"""Knowledge management (FAQ · KEDB · guides) and incident broadcast (ADR-020).

- Workers (service.work or change.manage) write articles; a service manager or change manager publishes and
  retires them. Requesters see published PUBLIC articles only (FAQ search on the portal).
- Incident and problem screens show related knowledge (keyword match on the record title) and offer
  "지식 등록" when an incident is resolved or a problem becomes a known error / is resolved: a DRAFT article is
  created from the record and linked back to it.
- Incident broadcast (장애 전파): from receipt until processing, staff send an announcement to work groups and
  people. Every recipient gets an inbox notification (kind INCIDENT_BROADCAST), which the delivery queue also
  sends to the configured mail and messenger channels.
"""
import re
import uuid

from django.db.models import Q
from django.utils import timezone

from . import services as s
from .models import (Department, Group, GroupDepartment, IncidentBroadcast, KnowledgeArticle, Membership, Notification, Person, KNOWLEDGE_KINDS)

KIND_LABELS = {'FAQ': 'FAQ', 'KEDB': '알려진 오류(KEDB)', 'GUIDE': '처리 가이드'}
STATUS_LABELS = {'DRAFT': '초안', 'PUBLISHED': '게시', 'RETIRED': '폐기'}
BROADCAST_STATES = ['NEW', 'ASSIGNED', 'IN_PROGRESS']


def _cc():
    from . import change_control
    return change_control


def writer(p):
    return _cc().staff(p)


def publisher(p):
    return s.manager(p) or _cc().change_manager(p)


def query(p):
    from .object_security import row_filter
    qs = KnowledgeArticle.objects.filter(organization=p.organization).select_related('created_by', 'published_by')
    if not writer(p): qs = qs.filter(status='PUBLISHED', audience='PUBLIC')
    return row_filter(p, 'KNOWLEDGE', qs)


def get(p, ident, lock=False):
    qs = query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '지식을 찾을 수 없습니다.', 404)
    return row


def actions(p, a):
    acts = []
    if a.status == 'DRAFT' and publisher(p): acts.append('PUBLISH')
    if a.status == 'PUBLISHED' and writer(p): acts.append('REVISE')
    if a.status == 'PUBLISHED' and publisher(p): acts.append('RETIRE')
    from .statemachine import disabled
    off = disabled(p.organization, 'KNOWLEDGE')
    return [x for x in acts if x not in off]


def _source_url(p, a):
    if not a.source_id or not writer(p): return None
    from .itsm_flow import url
    return url(a.source_key, a.source_id)


def data(p, a, detail=False):
    d = dict(id=str(a.id), number=a.number, kind=a.kind, title=a.title, category=a.category, keywords=a.keywords, audience=a.audience,
             status=a.status, published_at=a.published_at.isoformat() if a.published_at else None, updated_at=a.updated_at.isoformat(),
             created_at=a.created_at.isoformat(), version=a.row_version, allowed_actions=actions(p, a),
             can_edit=writer(p) and a.status == 'DRAFT')
    if detail:
        d.update(symptom=a.symptom, cause=a.cause, resolution=a.resolution, created_by=s.person_data(a.created_by),
                 published_by=s.person_data(a.published_by) if a.published_by_id else None)
        if writer(p) and a.source_id:
            d['source'] = dict(key=a.source_key, id=str(a.source_id), number=a.source_number, url=_source_url(p, a))
    return d


def _fields(a, data, create):
    if 'kind' in data or create:
        if data.get('kind') not in KNOWLEDGE_KINDS: s.fail('INVALID_KIND', '지식 유형은 FAQ·KEDB·GUIDE 중 하나입니다.')
        a.kind = data['kind']
    if 'audience' in data or create:
        audience = data.get('audience', 'INTERNAL')
        if audience not in ('PUBLIC', 'INTERNAL'): s.fail('INVALID_FIELD', '공개 범위를 확인하십시오.')
        a.audience = audience
    if 'title' in data or create: a.title = s.text(data, 'title', 200)
    if 'resolution' in data or create: a.resolution = s.text(data, 'resolution', 20000)
    for key, size in (('symptom', 20000), ('cause', 20000), ('keywords', 300), ('category', 100)):
        if key in data: setattr(a, key, s.text(data, key, size, False))


FIELDS = ['kind', 'title', 'symptom', 'cause', 'resolution', 'keywords', 'category', 'audience']


def create(p, data, request_id, target):
    s.check_fields(data, FIELDS, ['kind', 'title', 'resolution'])
    if not writer(p): s.fail('FORBIDDEN', '지식 등록 권한이 없습니다.', 403)
    a = KnowledgeArticle(organization=p.organization, number=f'KB-{uuid.uuid4().hex[:10].upper()}', created_by=p)
    _fields(a, data, True)
    a.save()
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'kind': a.kind})
    return data_(p, a), 201


def data_(p, a): return data(p, a, True)


def update(p, data, request_id, target):
    s.check_fields(data, [*FIELDS, 'expected_version'], ['expected_version'])
    a = get(p, target, True); s.version(a, data)
    if not (writer(p) and a.status == 'DRAFT'): s.fail('INVALID_STATE', '초안 상태에서만 수정할 수 있습니다. 게시된 지식은 [개정]으로 초안으로 돌립니다.', 409)
    before = {k: getattr(a, k) for k in FIELDS}
    _fields(a, data, False)
    s.bump(a)
    s.record(p, a, 'KNOWLEDGE_UPDATED', request_id, before=before, after={k: getattr(a, k) for k in FIELDS})
    return data_(p, a), 200


def action(p, data, request_id, target):
    s.check_fields(data, ['action', 'reason', 'expected_version'], ['action', 'expected_version'])
    a = get(p, target, True); s.version(a, data)
    act = data['action']
    if act not in actions(p, a): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    old = a.status
    if act == 'PUBLISH':
        a.status, a.published_by, a.published_at = 'PUBLISHED', p, timezone.now()
    elif act == 'REVISE':
        a.status = 'DRAFT'
    else:
        a.status = 'RETIRED'
    s.bump(a)
    s.record(p, a, f'KNOWLEDGE_{act}', request_id, before={'status': old}, after={'status': a.status, 'reason': s.text(data, 'reason', 2000, act == 'RETIRE')})
    return data_(p, a), 200


def from_record(p, key, obj, request_id):
    """'지식 등록' on incident resolution / problem known error or resolution: a KEDB draft linked to the record."""
    existing = KnowledgeArticle.objects.filter(organization=p.organization, source_key=key, source_id=obj.id).exclude(status='RETIRED').first()
    if existing: return existing
    if key == 'INCIDENT':
        inc = obj.incident
        symptom, cause, resolution = obj.description, '', inc.resolution
    else:
        symptom, cause, resolution = obj.description, obj.root_cause, obj.resolution or obj.workaround
    a = KnowledgeArticle.objects.create(organization=p.organization, number=f'KB-{uuid.uuid4().hex[:10].upper()}', kind='KEDB', title=obj.title[:200],
                                        symptom=symptom, cause=cause, resolution=resolution or '(해결 내용 보완 필요)', keywords='', created_by=p,
                                        source_key=key, source_id=obj.id, source_number=obj.number)
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'source': obj.number})
    return a


def wants(data):
    value = data.pop('register_knowledge', False) if isinstance(data, dict) else False
    if type(value) is not bool: s.fail('INVALID_FIELD', 'register_knowledge는 참/거짓입니다.')
    return value


WORD = re.compile(r'[0-9A-Za-z가-힣]{2,}')


def related(p, key, obj, limit=8):
    """Knowledge for a record: linked articles first, then keyword matches on the record title."""
    qs = query(p).exclude(status='RETIRED')
    if not writer(p): qs = qs.filter(status='PUBLISHED')
    linked = list(qs.filter(source_key=key, source_id=obj.id))
    words = WORD.findall(obj.title or '')[:6]
    found = []
    if words:
        cond = Q()
        for w in words: cond |= Q(title__icontains=w) | Q(keywords__icontains=w) | Q(symptom__icontains=w)
        found = list(qs.filter(cond).exclude(id__in=[a.id for a in linked]).order_by('-status', '-updated_at')[:limit])
    return linked + found


def search(p, q, kind=None):
    qs = query(p)
    if kind: qs = qs.filter(kind=kind)
    for w in WORD.findall(q or '')[:6]:
        qs = qs.filter(Q(title__icontains=w) | Q(keywords__icontains=w) | Q(symptom__icontains=w) | Q(resolution__icontains=w))
    return qs


# ---------------------------------------------------------------- incident broadcast

def can_broadcast(p, t):
    return t.type == 'INCIDENT' and t.status in BROADCAST_STATES and (s.staff(p, t) or s.manager(p))


def broadcast(p, data, request_id, target):
    s.check_fields(data, ['message', 'group_ids', 'person_ids', 'expected_version'], ['message', 'expected_version'])
    t = s.get_ticket(p, target, True); s.version(t, data)
    if not (s.staff(p, t) or s.manager(p)): s.fail('FORBIDDEN', '장애 전파 권한이 없습니다.', 403)
    if not can_broadcast(p, t): s.fail('INVALID_STATE', '접수·처리 중인 장애만 전파할 수 있습니다.', 409)
    message = s.text(data, 'message', 4000)

    def ids(key):
        raw = data.get(key) or []
        if not isinstance(raw, list) or len(raw) > 50: s.fail('INVALID_FIELD', f'{key}는 50개 이내 목록입니다.')
        return [s.identifier(x) for x in raw]
    group_ids, person_ids = ids('group_ids'), ids('person_ids')
    groups = list(Group.objects.filter(organization=p.organization, id__in=group_ids, active=True))
    if len(groups) != len(set(group_ids)): s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    people = {x.id: x for x in Person.objects.filter(organization=p.organization, id__in=person_ids, active=True, user__is_active=True)}
    if len(people) != len(set(person_ids)): s.fail('INVALID_ASSIGNEE', '활성 사용자를 선택하십시오.')
    for m in Membership.objects.filter(group__in=groups, person__active=True, person__user__is_active=True).select_related('person'):
        people.setdefault(m.person_id, m.person)
    # Department-linked members, with the same effective-membership rules as access_graph.effective_groups.
    departments = set()
    links = GroupDepartment.objects.filter(organization=p.organization, group__in=groups, department__active=True)
    children = {}
    for dep in Department.objects.filter(organization=p.organization, active=True).only('id', 'parent_id'):
        children.setdefault(dep.parent_id, []).append(dep.id)
    for link in links:
        stack = [link.department_id]
        while stack:
            current = stack.pop()
            if current in departments: continue
            departments.add(current)
            if link.include_children: stack.extend(children.get(current, []))
    if departments:
        for person in Person.objects.filter(organization=p.organization, department_id__in=departments, active=True, user__is_active=True):
            people.setdefault(person.id, person)
    if not people: s.fail('NO_RECIPIENT', '전파 대상(작업그룹 또는 사용자)을 1개 이상 선택하십시오.')
    row = IncidentBroadcast.objects.create(organization=p.organization, ticket=t, message=message, group_ids=[str(g.id) for g in groups],
                                           person_ids=[str(x) for x in set(person_ids)], recipients=len(people), sent_by=p)
    subject = f'[장애 전파] {t.number} {t.title}'[:200]
    for person in people.values():
        link = f'/work/incidents/{t.id}' if s.staff(person, t) else (f'/portal/incidents/{t.id}' if t.requested_by_id == person.id else '')
        Notification.objects.create(organization=p.organization, recipient=person, ticket=t, kind='INCIDENT_BROADCAST', subject=subject,
                                    body=message, link=link, object_key='INCIDENT', object_id=t.id, dispatch_key=str(row.id))
    s.bump(t)
    from .models import Comment
    Comment.objects.create(organization=p.organization, ticket=t, author=p, visibility='INTERNAL',
                           body=f'[장애 전파] {len(people)}명에게 알림: {message}')
    s.record(p, t, 'INCIDENT_BROADCAST', request_id, after={'broadcast': str(row.id), 'recipients': len(people), 'groups': [g.name for g in groups]})
    return dict(id=str(row.id), ticket_id=str(t.id), version=t.row_version, recipients=len(people)), 201


def broadcasts(t):
    return list(IncidentBroadcast.objects.filter(ticket=t).select_related('sent_by').order_by('-created_at'))


# ---------------------------------------------------------------- command plumbing

def authorize(p, op, target):
    if op in ('kb_create', 'kb_update', 'kb_action', 'brd_send'): return
    s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    if op == 'brd_send':
        t = s.get_ticket(p, target)
        if not (s.staff(p, t) or s.manager(p)): s.fail('FORBIDDEN', '장애 전파 권한이 없습니다.', 403)
    else:
        get(p, target or result.get('id'))
        if not writer(p): s.fail('FORBIDDEN', '지식 관리 권한이 없습니다.', 403)
    return result


def mutate(p, op, data, request_id, target):
    handlers = {'kb_create': create, 'kb_update': update, 'kb_action': action, 'brd_send': broadcast}
    return handlers[op](p, data, request_id, target)
