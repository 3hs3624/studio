"""Knowledge management (FAQ · KEDB · guides) and incident broadcast (ADR-020).

- Workers (service.work or change.manage) write articles; a service manager or change manager publishes and
  retires them. Requesters see published articles for everyone or for a group of theirs (FAQ search on the portal).
  Review, revisions, validity and rating are settings of the workflow (knowledge_rules, ADR-070).
- Incident, service request and problem screens list the linked articles. "지식 검색" (dialog with suggestions and a
  FAQ/KEDB search, "이 건에 연결") and "지식 등록" (dialog prefilled from the record, saved as a DRAFT for the publisher)
  are stage actions (ADR-063). Resolving an incident or problem can still create the draft directly.
- Incident broadcast (장애 전파): in the stages the operator allows, staff send an announcement to work groups and
  people. Every recipient gets an inbox notification (kind INCIDENT_BROADCAST), which the delivery queue also
  sends to the configured mail and messenger channels.
"""
import re

from django.db.models import Q
from django.utils import timezone

from . import knowledge_rules as rules, numbers, secret_incidents, services as s, tenancy
from .models import (Department, Group, GroupDepartment, IncidentBroadcast, KnowledgeArticle, KnowledgeLink, Membership, Notification, Person,
                     StatusHistory, TicketResource, KNOWLEDGE_KINDS)

KIND_LABELS = {'HOWTO': '사용 방법', 'FAQ': '자주 묻는 질문', 'GUIDE': '작업 안내', 'KEDB': '알려진 오류'}
STATUS_LABELS = {'DRAFT': '작성', 'REVIEW': '검토', 'PUBLISHED': '공개', 'RETIRED': '폐기'}


def _cc():
    from . import change_control
    return change_control


def writer(p):
    return _cc().staff(p)


def publisher(p):
    from .duties import may
    return may(p, 'KNOWLEDGE')


def query(p):
    from .object_security import row_filter
    qs = KnowledgeArticle.objects.filter(organization=p.organization).select_related('created_by', 'published_by')
    return row_filter(p, 'KNOWLEDGE', rules.readable(p, qs, writer(p), publisher(p)))


def get(p, ident, lock=False):
    qs = query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', '지식을 찾을 수 없습니다.', 404)
    return row


def actions(p, a):
    from .statemachine import disabled
    off = disabled(p.organization, 'KNOWLEDGE')
    from .approval_lines import adjust
    return [x for x in adjust(p, 'KNOWLEDGE', a, rules.actions(p, a, writer(p), publisher(p))) if x not in off]


def _source_url(p, a):
    if not a.source_id or not writer(p): return None
    from .itsm_flow import url
    return url(a.source_key, a.source_id)


def data(p, a, detail=False):
    d = dict(id=str(a.id), number=a.number, kind=a.kind, title=a.title, category=a.category, keywords=a.keywords, audience=a.audience,
             status=a.status, published_at=a.published_at.isoformat() if a.published_at else None, updated_at=a.updated_at.isoformat(),
             created_at=a.created_at.isoformat(), version=a.row_version, allowed_actions=actions(p, a),
             revision=a.revision, can_edit=writer(p) and a.status == 'DRAFT')
    if detail:
        from .process_marks import open_return
        back, until = open_return('KNOWLEDGE', a), rules.valid_until(a)
        d.update(groups=[dict(id=str(x.group_id), name=x.group.name) for x in a.audiences.select_related('group').order_by('group__name')],
                 returned=dict(kind=back.kind, actor=back.actor.display_name, reason=back.reason) if back else None, valid_until=until.isoformat() if until else None,
                 can_rate=rules.can_rate(p, a), rating=rules.score(p, a) if rules.setting(a.organization, 'kb_rating') == 'ON' else None,
                 revises=dict(id=str(a.revises_id), number=a.revises.number) if a.revises_id else None, edited_by=s.person_data(a.edited_by) if a.edited_by_id else None)
        d.update(symptom=a.symptom, cause=a.cause, resolution=a.resolution, created_by=s.person_data(a.created_by),
                 published_by=s.person_data(a.published_by) if a.published_by_id else None)
        if writer(p) and a.source_id:
            d['source'] = dict(key=a.source_key, id=str(a.source_id), number=a.source_number, url=_source_url(p, a))
    return d


def _fields(a, data, create):
    if 'kind' in data or create:
        if data.get('kind') not in KNOWLEDGE_KINDS: s.fail('INVALID_KIND', '지식 유형은 HOWTO·FAQ·GUIDE·KEDB 중 하나입니다.')
        a.kind = data['kind']
    if 'audience' in data or create:
        audience = data.get('audience', 'INTERNAL')
        if audience not in rules.AUDIENCES: s.fail('INVALID_FIELD', '공개 범위를 확인하십시오.')
        a.audience = audience
    if 'title' in data or create: a.title = s.text(data, 'title', 200)
    if 'resolution' in data or create: a.resolution = s.text(data, 'resolution', 20000)
    for key, size in (('symptom', 20000), ('cause', 20000), ('keywords', 300), ('category', 100)):
        if key in data: setattr(a, key, s.text(data, key, size, False))


FIELDS = ['kind', 'group_ids', 'title', 'symptom', 'cause', 'resolution', 'keywords', 'category', 'audience']


def create(p, data, request_id, target):
    s.check_fields(data, FIELDS, ['kind', 'title', 'resolution'])
    if not writer(p): s.fail('FORBIDDEN', '지식 등록 권한이 없습니다.', 403)
    a = KnowledgeArticle(organization=p.organization, number=numbers.new(p.organization, 'KB'), created_by=p, edited_by=p)
    _fields(a, data, True)
    a.save()
    rules.set_groups(p, a, data.get('group_ids'))
    _cc().history(p, 'KNOWLEDGE', a, '')
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'kind': a.kind})
    return data_(p, a), 201


def data_(p, a): return data(p, a, True)


def update(p, data, request_id, target):
    s.check_fields(data, [*FIELDS, 'expected_version'], ['expected_version'])
    a = get(p, target, True); s.version(a, data)
    if not (writer(p) and a.status == 'DRAFT'): s.fail('INVALID_STATE', '작성 단계에서만 수정할 수 있습니다. 공개된 지식은 [개정]으로 작성 단계로 돌립니다.', 409)
    before = {k: getattr(a, k) for k in rules.CONTENT}
    _fields(a, data, False)
    rules.set_groups(p, a, data.get('group_ids'))
    a.edited_by = p
    s.bump(a)
    s.record(p, a, 'KNOWLEDGE_UPDATED', request_id, before=before, after={k: getattr(a, k) for k in rules.CONTENT})
    return data_(p, a), 200


NEXT = {'SUBMIT': 'REVIEW', 'PUBLISH': 'PUBLISHED', 'APPROVE': 'PUBLISHED', 'REJECT': 'DRAFT', 'REVISE': 'DRAFT', 'CONFIRM': 'PUBLISHED', 'RETIRE': 'RETIRED'}


def action(p, data, request_id, target):
    s.check_fields(data, ['action', 'reason', 'expected_version'], ['action', 'expected_version'])
    a = get(p, target, True); s.version(a, data)
    act = data['action']
    if act not in actions(p, a): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작이거나 권한이 없습니다.', 409)
    reason = s.text(data, 'reason', 2000, act in ('RETIRE', 'REJECT'))
    if act in ('SUBMIT', 'PUBLISH') and rules.setting(a.organization, 'kb_symptom') == 'REQUIRED' and not a.symptom:
        s.fail('REQUIRED_FIELD', '증상을 입력하십시오.')
    from .approval_lines import decide
    if a.status == 'REVIEW' and act in ('APPROVE', 'REJECT'):
        from .delegations import said_by_role
        reason = said_by_role(p, 'KNOWLEDGE', a, lambda x: rules.reviewer(x, a), reason)
    act = decide(p, 'KNOWLEDGE', a, act, reason, request_id)
    if not act:
        s.bump(a)
        return data_(p, a), 200
    if act == 'CONFIRM':
        a.confirmed_at, a.expiry_notified_at = timezone.now(), None
        s.bump(a)
        until = rules.valid_until(a)
        s.record(p, a, 'KNOWLEDGE_CONFIRM', request_id, after={'valid_until': until.isoformat() if until else None, 'reason': reason})
        return data_(p, a), 200
    if act == 'REVISE' and a.status == 'PUBLISHED' and rules.setting(a.organization, 'kb_revision') == 'COPY':
        copy = rules.new_revision(p, a)
        _cc().history(p, 'KNOWLEDGE', copy, '', reason)
        s.record(p, copy, 'KNOWLEDGE_REVISION', request_id, after={'number': copy.number, 'revises': a.number, 'reason': reason})
        return data_(p, copy), 201
    if act in ('PUBLISH', 'APPROVE'):
        if a.published_at and not a.revises_id: a.revision += 1  # revised in place
        a.published_by, a.published_at, a.confirmed_at, a.expiry_notified_at = p, timezone.now(), None, None
        if a.revises_id: return _replace(p, a, act, reason, request_id), 200
    if act == 'RETIRE' and a.status == 'DRAFT': rules.discard(a)
    old = a.status
    _cc().move(p, 'KNOWLEDGE', a, NEXT[act], request_id, reason, f'KNOWLEDGE_{act}')
    _tell(p, a, act, old, reason)
    return data_(p, a), 200


def _replace(p, copy, act, reason, request_id):
    """An approved revision: the article shows the new version, the copy closes as the earlier one."""
    author = copy.created_by
    a = rules.take_over(p, copy)
    s.bump(a)
    _cc().history(p, 'KNOWLEDGE', a, 'PUBLISHED', f'{a.revision}판 공개' + (f' · {reason}' if reason else ''))
    s.record(p, a, 'KNOWLEDGE_REVISED', request_id, before={'revision': copy.revision}, after={'revision': a.revision, 'reason': reason})
    _cc().move(p, 'KNOWLEDGE', copy, 'RETIRED', request_id, f'{a.number} {a.revision}판으로 바뀜', f'KNOWLEDGE_{act}')
    from .process_marks import tell
    if act == 'APPROVE': tell('KNOWLEDGE', a, [author], '지식 공개 승인', f'{p.display_name}님이 개정본을 승인했습니다.', skip=p.id)
    return data_(p, a)


def _tell(p, a, act, old, reason):
    from .duties import people
    from .process_marks import record_return, tell
    from .approval_lines import open_round
    from .delegations import with_deputies
    if act == 'SUBMIT' and open_round('KNOWLEDGE', a): pass  # the line asks its people itself
    elif act == 'SUBMIT':
        tell('KNOWLEDGE', a, with_deputies([x for x in people(a.organization, 'KNOWLEDGE') if rules.reviewer(x, a)], 'KNOWLEDGE'), '지식 검토 요청', f'{p.display_name}님이 검토를 요청했습니다.', skip=p.id)
    elif act == 'REJECT':
        record_return(p, 'KNOWLEDGE', a, 'APPROVAL', old, reason)
        tell('KNOWLEDGE', a, [a.created_by, a.edited_by], '지식 검토 반려', f'{p.display_name}님이 반려했습니다.\n사유: {reason}', skip=p.id)
    elif act == 'APPROVE': tell('KNOWLEDGE', a, [a.created_by, a.edited_by], '지식 공개 승인', f'{p.display_name}님이 공개를 승인했습니다.', skip=p.id)


def draft_values(key, obj):
    """Article values taken from a record: symptom, cause and what resolved it."""
    if key == 'INCIDENT': symptom, cause, resolution = obj.description, '', obj.incident.resolution
    elif key == 'PROBLEM': symptom, cause, resolution = obj.description, obj.root_cause, obj.resolution or obj.workaround
    else:
        done = StatusHistory.objects.filter(ticket=obj, to_status='FULFILLED').order_by('-created_at').first()
        symptom, cause, resolution = obj.description or '', '', done.reason if done else ''
    return dict(kind='GUIDE' if key == 'SERVICE_REQUEST' else 'KEDB', title=obj.title[:200], symptom=symptom, cause=cause, resolution=resolution)


def registered(key, obj):
    return KnowledgeArticle.objects.filter(organization_id=obj.organization_id, source_key=key, source_id=obj.id).exclude(status='RETIRED').first()


def allowance(obj):
    """How many articles one record may lead to (INC-14)."""
    from .policies import value
    return value(obj, 'knowledge.register', 'times')


def may_register(key, obj):
    return KnowledgeArticle.objects.filter(organization_id=obj.organization_id, source_key=key, source_id=obj.id).exclude(status='RETIRED').count() < allowance(obj)


def can_search(p, key, obj):
    """지식 검색 · 이 건에 연결: stage and roles of the workflow (by default the assignee or the group manager)."""
    from .stage_actions import permitted
    return writer(p) and permitted(p, key, obj, 'KB_SEARCH')


def can_register(p, key, obj):
    """지식 등록: stage and roles of the workflow (by default the assignee or the delegate only)."""
    from .stage_actions import permitted
    return writer(p) and permitted(p, key, obj, 'KB_REGISTER')


def _record(p, data, target):
    from . import itsm_flow
    data = dict(data)
    key = data.pop('object', None)
    if key not in ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM'): s.fail('INVALID_OBJECT', '업무 종류를 확인하십시오.')
    return key, itsm_flow._load(p, key, target, True), data


def register(p, data, request_id, target):
    """'지식 등록' button: a DRAFT article from the record, for the existing publication review."""
    from .stage_actions import confirm, require
    key, obj, data = _record(p, data, target)
    s.check_fields(data, [*FIELDS, 'expected_version'], ['title', 'resolution', 'expected_version'])
    s.version(obj, data)
    secret_incidents.stay(key, obj)
    require(p, key, obj, 'KB_REGISTER')
    if not writer(p): s.fail('FORBIDDEN', '지식을 작성할 권한이 없습니다.', 403)
    if not may_register(key, obj): s.fail('ALREADY_REGISTERED', '이 건에서 등록할 수 있는 횟수를 이미 채웠습니다.' if allowance(obj) > 1 else '이 건에서 등록한 지식이 이미 있습니다.', 409)
    confirm(p, key, obj, 'KB_REGISTER', request_id)
    a = KnowledgeArticle(organization=p.organization, number=numbers.new(p.organization, 'KB'), created_by=p, edited_by=p,
                         source_key=key, source_id=obj.id, source_number=obj.number, tenant_id=tenancy.of(obj))
    _fields(a, {'kind': draft_values(key, obj)['kind'], **{k: v for k, v in data.items() if k != 'expected_version'}}, True)
    a.save()
    rules.set_groups(p, a, data.get('group_ids'))
    _cc().history(p, 'KNOWLEDGE', a, '')
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'source': obj.number})
    return data_(p, a), 201


def link(p, data, request_id, target):
    """'이 건에 연결': links a published article to the record. An article recommended now counts as adopted."""
    from .stage_actions import confirm, require
    key, obj, data = _record(p, data, target)
    s.check_fields(data, ['article_id'], ['article_id'])
    require(p, key, obj, 'KB_SEARCH')
    if not writer(p): s.fail('FORBIDDEN', '지식을 연결할 권한이 없습니다.', 403)
    a = query(p).filter(id=s.identifier(data['article_id']), status='PUBLISHED').first()
    if not a: s.fail('NOT_FOUND', '공개된 지식을 찾을 수 없습니다.', 404)
    confirm(p, key, obj, 'KB_SEARCH', request_id)
    row, created = KnowledgeLink.objects.get_or_create(organization=p.organization, object_key=key, object_id=obj.id, article=a, defaults={'actor': p})
    if created:
        s.record(p, obj, 'KNOWLEDGE_LINKED', request_id, after={'article': a.number})
        from . import recommend as rec
        if key in rec.KEYS and any(i['id'] == str(a.id) for i in rec.recommend(p, key, obj)['knowledge']):
            rec.feedback(p, {'kind': 'KNOWLEDGE', 'target_id': str(a.id), 'outcome': 'ADOPTED'}, request_id, str(obj.id))
    return dict(id=str(a.id), number=a.number, object=key, record_id=str(obj.id), created=created), 201 if created else 200


def from_record(p, key, obj, request_id):
    """'지식 등록' on incident resolution / problem known error or resolution: a KEDB draft linked to the record."""
    existing = registered(key, obj)
    if existing: return existing
    values = draft_values(key, obj)
    values['resolution'] = values['resolution'] or '(해결 내용 보완 필요)'
    a = KnowledgeArticle.objects.create(organization=p.organization, number=numbers.new(p.organization, 'KB'), keywords='', created_by=p, edited_by=p, **values,
                                        source_key=key, source_id=obj.id, source_number=obj.number, tenant_id=tenancy.of(obj))
    s.record(p, a, 'KNOWLEDGE_CREATED', request_id, after={'number': a.number, 'source': obj.number})
    _cc().history(p, 'KNOWLEDGE', a, '')
    return a


def wants(data, source=None):
    value = data.pop('register_knowledge', False) if isinstance(data, dict) else False
    if type(value) is not bool: s.fail('INVALID_FIELD', 'register_knowledge는 참/거짓입니다.')
    if value and source is not None and not at_done(source): s.fail('INVALID_FIELD', '지식은 [지식 등록]으로 등록합니다.')
    return value


def at_done(source):
    """Is the checkbox that makes an article offered when the work is completed? (INC-14)"""
    from .policies import value
    return value(source, 'knowledge.register', 'at_done') == 'ON'


WORD = re.compile(r'[0-9A-Za-z가-힣]{2,}')


def linked(p, key, obj):
    """Articles that belong to a record: registered from it or linked to it by a worker, as far as `p` may read them."""
    ids = KnowledgeLink.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).values('article_id')
    return list(query(p).exclude(status='RETIRED').filter(Q(source_key=key, source_id=obj.id) | Q(id__in=ids)).order_by('number'))


def suggest(p, key, obj, limit=8):
    """Published knowledge that fits the record, best first, with the reason: same words (title, description), same
    configuration item, same category (service catalog item name)."""
    from .itsm_flow import _cis
    from .objects import hidden_keys
    from .recommend import tokens
    hidden = hidden_keys(p, key, obj)
    words = set() if 'title' in hidden else tokens(obj.title)
    if 'description' not in hidden: words |= tokens(obj.description)
    kinds = tokens(obj.service_request.snapshot.get('name', '')) if key == 'SERVICE_REQUEST' else words
    records = list(TicketResource.objects.filter(organization_id=obj.organization_id, ci_id__in=_cis(key, obj)).values_list('ticket_id', flat=True)[:500])
    same_ci = set(KnowledgeArticle.objects.filter(organization_id=obj.organization_id, source_id__in=records).values_list('id', flat=True)) if records else set()
    if records: same_ci |= set(KnowledgeLink.objects.filter(organization_id=obj.organization_id, object_id__in=records).values_list('article_id', flat=True))
    cond = Q(id__in=same_ci)
    for w in sorted(words | kinds, key=len, reverse=True)[:10]:
        cond |= Q(title__icontains=w) | Q(keywords__icontains=w) | Q(symptom__icontains=w) | Q(category__icontains=w)
    done = {a.id for a in linked(p, key, obj)}
    out = []
    for a in query(p).filter(status='PUBLISHED').filter(cond).order_by('-updated_at')[:200]:
        if a.id in done: continue
        off = hidden_keys(p, 'KNOWLEDGE', a)
        if 'title' in off: continue
        common = sorted(words & (tokens(a.title) | tokens(a.keywords) | (set() if 'symptom' in off else tokens(a.symptom))))
        score, reasons = 0, []
        if common: score += 10 * len(common); reasons.append('단어 일치: ' + ', '.join(common[:5]))
        if a.id in same_ci: score += 30; reasons.append('같은 구성항목에서 사용')
        if a.category and tokens(a.category) & kinds: score += 15; reasons.append(f'분류 일치: {a.category}')
        if reasons: out.append((score, a, reasons))
    out.sort(key=lambda x: -x[0])
    return [dict(id=str(a.id), number=a.number, title=a.title, kind=KIND_LABELS[a.kind], url=f'/knowledge/{a.id}', reasons=' · '.join(why)) for _, a, why in out[:limit]]


def search(p, q, kind=None):
    qs = rules.current_only(query(p))
    if kind: qs = qs.filter(kind=kind)
    for w in WORD.findall(q or '')[:6]:
        qs = qs.filter(Q(title__icontains=w) | Q(keywords__icontains=w) | Q(symptom__icontains=w) | Q(resolution__icontains=w))
    return qs


# ---------------------------------------------------------------- incident broadcast

def can_broadcast(p, t):
    from .stage_actions import permitted
    return t.type == 'INCIDENT' and permitted(p, 'INCIDENT', t, 'BROADCAST')


POINTS = {'RECEIVE': '장애 전파', 'PROGRESS': '장애 전파', 'RECOVERY': '장애 복구'}


def recipients(p, group_ids, person_ids):
    """(groups, chosen people, everyone who is told by id) of an announcement."""
    def ids(raw):
        if raw in (None, ''): return []
        if not isinstance(raw, list) or len(raw) > 50: s.fail('INVALID_FIELD', '전파 대상은 종류마다 50개 이내 목록입니다.')
        return [s.identifier(x) for x in raw]
    group_ids, person_ids = ids(group_ids), ids(person_ids)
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
    return groups, [people[x] for x in dict.fromkeys(person_ids)], people


def send_broadcast(p, t, message, groups, chosen, people, point, request_id):
    """Announces an incident to `people` (id -> person) and keeps who was told. `point`: RECEIVE, PROGRESS or RECOVERY."""
    people = {x.id: x for x in tenancy.handlers(secret_incidents.audience(t, people.values()), t)}
    if not people: s.fail('NO_RECIPIENT', '전파 대상(작업그룹 또는 사용자)을 1개 이상 선택하십시오.')
    title = POINTS[point]
    row = IncidentBroadcast.objects.create(organization=p.organization, ticket=t, message=message, group_ids=[str(g.id) for g in groups],
                                           person_ids=[str(x.id) for x in chosen], recipients=len(people), sent_by=p, point=point)
    from .contacts import shown
    subject = f'[{title}] {t.number} {t.title}'[:200]
    for person in people.values():
        link = f'/work/incidents/{t.id}' if s.staff(person, t) else (f'/portal/incidents/{t.id}' if t.requested_by_id == person.id else '')
        Notification.objects.create(organization=p.organization, recipient=person, ticket=t, kind='INCIDENT_BROADCAST', subject=shown(person, t, subject),
                                    body=message, link=link, object_key='INCIDENT', object_id=t.id, dispatch_key=str(row.id))
    s.bump(t)
    from .models import Comment
    Comment.objects.create(organization=p.organization, ticket=t, author=p, visibility='INTERNAL',
                           body=f'[{title}] {len(people)}명에게 알림: {message}')
    s.record(p, t, 'INCIDENT_BROADCAST', request_id, after={'broadcast': str(row.id), 'recipients': len(people), 'point': point, 'groups': [g.name for g in groups]})
    return row


def broadcast(p, data, request_id, target):
    s.check_fields(data, ['message', 'group_ids', 'person_ids', 'expected_version'], ['message', 'expected_version'])
    t = s.get_ticket(p, target, True); s.version(t, data)
    if not (s.staff(p, t) or s.manager(p)): s.fail('FORBIDDEN', '장애 전파 권한이 없습니다.', 403)
    from .stage_actions import confirm, require
    require(p, 'INCIDENT', t, 'BROADCAST')
    confirm(p, 'INCIDENT', t, 'BROADCAST', request_id)
    groups, chosen, people = recipients(p, data.get('group_ids'), data.get('person_ids'))
    row = send_broadcast(p, t, s.text(data, 'message', 4000), groups, chosen, people, 'PROGRESS', request_id)
    return dict(id=str(row.id), ticket_id=str(t.id), version=t.row_version, recipients=row.recipients), 201


def broadcasts(t):
    return list(IncidentBroadcast.objects.filter(ticket=t).select_related('sent_by').order_by('-created_at'))


def read_count(row):
    return Notification.objects.filter(organization_id=row.organization_id, kind='INCIDENT_BROADCAST', dispatch_key=str(row.id), read_at__isnull=False).count()


def broadcast_targets(row):
    """[(label, names)] for the history: the chosen work groups, and everyone who was actually notified."""
    groups = Group.objects.filter(organization_id=row.organization_id, id__in=row.group_ids).order_by('name').values_list('name', flat=True)
    sent = Notification.objects.filter(organization_id=row.organization_id, kind='INCIDENT_BROADCAST', dispatch_key=str(row.id))
    people = sorted(n.recipient.display_name for n in sent.select_related('recipient', 'recipient__user'))
    return [(label, ', '.join(names)) for label, names in (('작업그룹', groups), ('받은 사람', people)) if names]


# ---------------------------------------------------------------- command plumbing

def authorize(p, op, target):
    if op in ('kb_create', 'kb_update', 'kb_action', 'kb_rate', 'kb_register', 'kb_link', 'brd_send'): return
    s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)


def replay(p, op, data, result, target):
    if op == 'brd_send':
        t = s.get_ticket(p, target)
        if not (s.staff(p, t) or s.manager(p)): s.fail('FORBIDDEN', '장애 전파 권한이 없습니다.', 403)
    elif op in ('kb_register', 'kb_link'):
        _, obj, _ = _record(p, data, target)  # the record must still be visible and worked by this person
        from .itsm_flow import _can_work
        if not (writer(p) and _can_work(p, data['object'], obj)): s.fail('FORBIDDEN', '지식 관리 권한이 없습니다.', 403)
        get(p, result.get('id'))
    else:
        get(p, target or result.get('id'))
        if op == 'kb_rate': return result
        if not writer(p): s.fail('FORBIDDEN', '지식 관리 권한이 없습니다.', 403)
    return result


def mutate(p, op, data, request_id, target):
    handlers = {'kb_create': create, 'kb_update': update, 'kb_action': action, 'kb_rate': rules.rate, 'kb_register': register, 'kb_link': link, 'brd_send': broadcast}
    return handlers[op](p, data, request_id, target)
