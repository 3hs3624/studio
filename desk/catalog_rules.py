"""What a service of the catalog settles for its requests (SR-01, C-12, SR-14) and who may handle one's own (SR-16), ADR-073.

- `priority` and `target_minutes` of the catalog version go to every new request for it. A request keeps the values of
  the version it was submitted with; without them the priority stays empty and the timeliness policy gives the target.
- `category` tells what the service is about. The policy `request.self` uses it: a requester may not receive or finish
  an own request of a forbidden category; what is not forbidden is marked in the history.
- With the policy `catalog.review` a version that changes more than its name and description waits as a CatalogProposal
  until another service manager publishes it.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from django.db import transaction
from django.utils import timezone

from . import services as s
from .models import CatalogProposal, CatalogVersion, Person, RequestPriority

CATEGORIES = {'ACCOUNT': '계정·권한', 'DEVICE': '장비', 'NETWORK': '네트워크', 'SOFTWARE': '소프트웨어', 'INQUIRY': '문의'}
MAX_MINUTES = 525600
REVIEWED = ('fulfillment_group_id', 'approver_id', 'approval_required', 'public_to_org', 'audience_group_ids', 'available', 'fields', 'asset_action', 'workflow_version_id',
            'category', 'priority', 'target_minutes')  # the name and the description may change without a review
OWN_MARK = '본인 요청 처리'
_reviewed = ContextVar('catalog_reviewed', default=False)


# ---------------------------------------------------------------- the version

def checked(organization, data):
    """(category, priority, target_minutes) of a version to publish."""
    from .itsm_rules import lowest
    category, priority, minutes = data.get('category') or '', data.get('priority'), data.get('target_minutes')
    if category and category not in CATEGORIES: s.fail('INVALID_CATALOG', '요청 항목의 분류를 확인하십시오.')
    if priority is not None and (type(priority) is not int or not 1 <= priority <= lowest(organization, 'SERVICE_REQUEST')):
        s.fail('INVALID_CATALOG', '우선순위 표에서 쓰는 값 중에서 고르십시오.')
    if minutes is not None and (type(minutes) is not int or not 1 <= minutes <= MAX_MINUTES): s.fail('INVALID_CATALOG', '목표 시간은 1~525600분으로 입력하십시오.')
    return dict(category=category, priority=priority, target_minutes=minutes)


def follow(t, version, actor):
    """Puts the priority and the target time of the catalog version on a new request."""
    if version.priority:
        from .incident_rules import PROVISIONAL
        RequestPriority.objects.create(organization=t.organization, ticket=t, impact=PROVISIONAL, urgency=PROVISIONAL, priority=version.priority, updated_by=actor)
    if version.target_minutes:
        from .timeliness import retarget
        retarget(t, version.target_minutes)


# ---------------------------------------------------------------- one's own request

def forbidden(t):
    """May the requester not handle this request?"""
    from .policies import values
    given, category = values(t, 'request.self'), t.service_request.catalog_version.category
    if given['use'] != 'ON' or not category: return False
    return category == 'ACCOUNT' or given[category.lower()] == 'ON'


def own(p, t): return t.requested_by_id == p.id


def check_handler(t, person):
    """Before `person` receives, takes over or completes the request."""
    if person is not None and own(person, t) and forbidden(t):
        s.fail('OWN_REQUEST', f'{CATEGORIES[t.service_request.catalog_version.category]} 분류의 요청은 요청자 본인이 접수하거나 처리할 수 없습니다. 다른 담당자를 지정하십시오.', 403)


def mark(p, t, action, reason):
    """The history says it when a requester handles an own request."""
    if action in ('START', 'FULFILL') and own(p, t): return f'[{OWN_MARK}] {reason}'.strip()
    return reason


# ---------------------------------------------------------------- review before publication

@contextmanager
def reviewed():
    """Publications of a configuration package, which has a review of its own."""
    token = _reviewed.set(True)
    try: yield
    finally: _reviewed.reset(token)


def _rehearse(p, data, request_id):
    """Publishes and takes it back: the same checks, and whether more than the name and the description changes."""
    from .catalog import catalog_data, publish

    class Undo(Exception): pass
    before = after = None
    try:
        with transaction.atomic():
            result, _ = publish(p, data, request_id)
            new = CatalogVersion.objects.get(id=result['catalog_version_id'])
            old = CatalogVersion.objects.filter(item_id=new.item_id, version=new.version - 1).first()
            before, after = old and catalog_data(old, True), catalog_data(new, True)
            raise Undo
    except Undo: pass
    if before is None: return True
    before['audience_group_ids'].sort()
    after['audience_group_ids'].sort()
    return any(before[k] != after[k] for k in REVIEWED)


def propose(p, data, request_id):
    """[카탈로그 게시] while the review is on. None: nothing to review, publish it."""
    from .policies import on
    from .permissions import people_with
    if _reviewed.get() or not on(p.organization, 'catalog.review') or not _rehearse(p, data, request_id): return None
    code = data['code'].strip().upper()
    if CatalogProposal.objects.filter(organization=p.organization, code=code, status='REVIEW').exists():
        s.fail('CATALOG_WAITING', '이 서비스는 승인을 기다리는 게시 요청이 있습니다. 먼저 승인하거나 반려하십시오.', 409)
    others = [x for x in people_with(p.organization, 'service.manage') if x.id != p.id]
    if not others: s.fail('NO_APPROVER', '게시를 승인할 다른 서비스 관리자가 없습니다.', 409)
    row = CatalogProposal.objects.create(organization=p.organization, code=code, data={**data, 'code': code}, requested_by=p)
    s.record(p, row, 'CATALOG_PROPOSED', request_id, after={'code': code, 'name': data['name']})
    _tell(row, others, '요청 항목 게시 승인 요청', f"{p.display_name}님이 요청 항목 {data['name']}({code})의 게시를 요청했습니다.")
    return proposal_data(row), 202


def _tell(row, people, what, body):
    from .models import Notification
    for person in people:
        Notification.objects.create(organization=row.organization, recipient=person, kind='RECORD_NOTICE', subject=f"[{what}] {row.data['name']}"[:200], body=body,
                                    link='/console/catalog', object_key='SYSTEM', object_id=row.id, dispatch_key=f'{row.id.hex}{row.status[:3]}')


def proposal_data(row):
    return dict(id=str(row.id), code=row.code, name=row.data['name'], status=row.status, requested_by=row.requested_by.display_name,
                at=row.created_at.isoformat(), review=row.status == 'REVIEW')


def waiting(organization): return CatalogProposal.objects.filter(organization=organization, status='REVIEW').select_related('requested_by').order_by('created_at')


def describe(row):
    """What the reviewer reads: the values that change, before and after."""
    from .catalog import catalog_data
    from .models import Group
    old = CatalogVersion.objects.filter(organization_id=row.organization_id, item__code=row.code).order_by('-version').first()
    before, given = catalog_data(old, True) if old else {}, row.data
    names = {str(g.id): g.name for g in Group.objects.filter(organization_id=row.organization_id)}
    people = lambda x: Person.objects.filter(organization_id=row.organization_id, id=x).first().display_name if x else '없음'
    yes = lambda x: '예' if x else '아니오'
    shown = [('name', '이름', str), ('description', '설명', str), ('category', '분류', lambda x: CATEGORIES.get(x, '정하지 않음')), ('priority', '우선순위', lambda x: f'P{x}' if x else '정하지 않음'),
             ('target_minutes', '목표 시간', lambda x: f'{x}분' if x else '기본 목표'), ('fulfillment_group_id', '처리 그룹', lambda x: names.get(x, '')), ('approval_required', '승인 필요', yes),
             ('approver_id', '승인자', people), ('public_to_org', '조직 전체 공개', yes), ('available', '신규 신청 허용', yes),
             ('fields', '신청 양식', lambda x: ', '.join(f"{f['label']}{'(필수)' if f['required'] else ''}" for f in x) or '없음')]
    out = []
    for key, label, text in shown:
        new, was = given.get(key), before.get(key)
        if not old: out.append(dict(label=label, before='', after=text(new)))
        elif (new or None) != (was or None): out.append(dict(label=label, before=text(was), after=text(new)))
    return out


def decide(p, data, request_id, target):
    """Another service manager publishes the proposal or sends it back."""
    from .catalog import publish, require_manager
    require_manager(p)
    s.check_fields(data, ['decision', 'reason'], ['decision'])
    row = CatalogProposal.objects.select_for_update(of=('self',)).select_related('requested_by__user').filter(organization=p.organization, id=s.identifier(target)).first()
    if not row: s.fail('NOT_FOUND', '게시 요청을 찾을 수 없습니다.', 404)
    if row.status != 'REVIEW': s.fail('INVALID_STATE', '이미 결정한 게시 요청입니다.', 409)
    if data['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_DECISION', '승인 또는 반려를 선택하십시오.')
    approve = data['decision'] == 'APPROVE'
    if row.requested_by_id == p.id: s.fail('SELF_APPROVAL', '게시를 요청한 사람은 직접 결정할 수 없습니다.', 403)
    row.reason = s.text(data, 'reason', 1000, required=not approve) or ''
    row.status, row.decided_by, row.decided_at = 'APPROVED' if approve else 'REJECTED', p, timezone.now()
    row.save()
    s.record(p, row, 'CATALOG_PROPOSAL_DECIDED', request_id, after={'code': row.code, 'decision': row.status, 'reason': row.reason})
    if approve: publish(p, row.data, request_id)
    _tell(row, [row.requested_by], '요청 항목 게시 완료' if approve else '요청 항목 게시 반려', row.reason or f'{p.display_name}님이 승인하여 게시했습니다.')
    return proposal_data(row), 200
