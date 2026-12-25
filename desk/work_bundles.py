"""Order, predecessors and templates (작업 묶음) of work orders (ADR-070).

- 순서·선행 작업: a work order starts only after every predecessor of the same record is done or cancelled.
- 작업 묶음 (WorkTemplate): the work orders of a finished or running record are kept under a name and added to another
  record together. A template with a catalog item is added when a request of that item is received.
"""
from datetime import timedelta

from django.utils import timezone

from . import services as s
from .models import CatalogItem, Group, WorkOrderPredecessor, WorkTemplate

MAX_WORK, MAX_BEFORE, MAX_ITEMS = 100, 20, 50
OBJECTS = {'CHANGE': '변경', 'RELEASE': '릴리스', 'SERVICE_REQUEST': '서비스요청'}


# ---------------------------------------------------------------- order and predecessors

def position(value):
    if type(value) is not int or not 1 <= value <= 999: s.fail('INVALID_FIELD', '작업 순서는 1~999 사이의 숫자입니다.')
    return value


def most_before(obj):
    from .policies import value
    return value(obj, 'work.before', 'before')


def before_of(obj, raw):
    """The chosen predecessors: work orders of the same record."""
    if raw is None: raw = []
    most = most_before(obj)
    if raw and not most: s.fail('POLICY_OFF', '선행 작업을 사용하지 않는 설정입니다.', 409)
    if not isinstance(raw, list) or len(raw) > most or len(set(map(str, raw))) != len(raw):
        s.fail('INVALID_FIELD', f'선행 작업은 {most}건 이내로 중복 없이 고르십시오.')
    rows = list(obj.work_orders.filter(id__in=[s.identifier(x) for x in raw]))
    if len(rows) != len(raw): s.fail('INVALID_FIELD', '선행 작업은 같은 건의 작업지시에서 고르십시오.')
    return rows


def put_before(w, rows):
    """Replaces the predecessors of a work order; a chain that comes back to it is refused."""
    edges = {}
    for a, b in WorkOrderPredecessor.objects.filter(organization_id=w.organization_id, work_order__in=w.parent.work_orders.all()).values_list('work_order_id', 'before_id'):
        edges.setdefault(a, set()).add(b)
    todo, seen = [x.id for x in rows], set()
    while todo:
        current = todo.pop()
        if current == w.id: s.fail('WORK_ORDER_CYCLE', '선행 작업이 서로 물려 있습니다. 순서를 다시 확인하십시오.', 409)
        if current not in seen:
            seen.add(current)
            todo += edges.get(current, ())
    w.predecessors.all().delete()
    WorkOrderPredecessor.objects.bulk_create([WorkOrderPredecessor(organization_id=w.organization_id, work_order=w, before=x) for x in rows])


def waiting_for(w):
    """Numbers of the predecessors that are still open, or failed and wait for a decision."""
    from .change_work import failed_open
    return [x.before.number for x in w.predecessors.all() if x.before.status in ('OPEN', 'IN_PROGRESS') or failed_open(x.before)]


def room(obj, count):
    from .policies import value
    most = min(value(obj, 'work.orders', 'max_orders'), MAX_WORK)
    if obj.work_orders.count() + count > most: s.fail('LIMIT_EXCEEDED', f'작업지시는 한 건에 {most}건까지 만들 수 있습니다.', 409)


# ---------------------------------------------------------------- templates

def data(t):
    return dict(id=str(t.id), name=t.name, description=t.description, object=t.object_key, items=t.items, active=t.active, version=t.row_version,
                catalog_item={'id': str(t.catalog_item_id), 'name': _item_name(t.catalog_item)} if t.catalog_item_id else None)


def _item_name(item):
    version = item.versions.order_by('-version').first()
    return version.name if version else item.code


def copy_of(obj):
    """Template items of the work orders of a record."""
    rows = list(obj.work_orders.exclude(status='CANCELLED').select_related('group').prefetch_related('predecessors').order_by('position', 'created_at'))
    if not rows: s.fail('WORK_ORDER_MISSING', '묶음으로 저장할 작업지시가 없습니다.', 409)
    if len(rows) > MAX_ITEMS: s.fail('LIMIT_EXCEEDED', f'작업 묶음은 작업 {MAX_ITEMS}건까지입니다.', 409)
    number = {w.id: i for i, w in enumerate(rows, 1)}
    first = getattr(obj, 'planned_start', None) or min((w.planned_start for w in rows if w.planned_start), default=None)
    minutes = lambda a, b: max(0, round((a - b).total_seconds() / 60))
    return [dict(title=w.title, instructions=w.instructions, group=w.group.code, position=w.position,
                 after=sorted(number[x.before_id] for x in w.predecessors.all() if x.before_id in number),
                 start=minutes(w.planned_start, first) if w.planned_start else None,
                 length=minutes(w.planned_end, w.planned_start) if w.planned_start and w.planned_end else None) for w in rows]


def _items(organization, raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_ITEMS: s.fail('INVALID_FIELD', f'작업은 1~{MAX_ITEMS}건입니다.')
    codes, out = set(Group.objects.filter(organization=organization).values_list('code', flat=True)), []
    for i, row in enumerate(raw, 1):
        if not isinstance(row, dict): s.fail('INVALID_FIELD', '작업 묶음의 작업을 확인하십시오.')
        s.check_fields(row, ['title', 'instructions', 'group', 'position', 'after', 'start', 'length'], ['title', 'instructions', 'group'])
        after = row.get('after') or []
        if row['group'] not in codes: s.fail('INVALID_GROUP', f'{i}번째 작업의 작업그룹을 찾을 수 없습니다.')
        if not isinstance(after, list) or len(after) > MAX_BEFORE or any(type(x) is not int or not 1 <= x <= len(raw) or x == i for x in after) or len(set(after)) != len(after):
            s.fail('INVALID_FIELD', f'{i}번째 작업의 선행 작업은 묶음 안의 다른 작업 번호로 적으십시오.')
        for name, low in (('start', 0), ('length', 1)):
            if row.get(name) is not None and (type(row[name]) is not int or not low <= row[name] <= 525600): s.fail('INVALID_FIELD', f'{i}번째 작업의 시작·소요 시간(분)을 확인하십시오.')
        out.append(dict(title=s.text(row, 'title', 200), instructions=s.text(row, 'instructions', 20000), group=row['group'], position=position(row.get('position') or min(i, 999)),
                        after=sorted(after), start=row.get('start'), length=row.get('length')))
    left = {i: set(row['after']) for i, row in enumerate(out, 1)}
    while left:
        free = [i for i, after in left.items() if not after & set(left)]
        if not free: s.fail('WORK_ORDER_CYCLE', '선행 작업이 서로 물려 있습니다. 순서를 다시 확인하십시오.')
        for i in free: del left[i]
    return out


def can_edit(p):
    from .change_control import change_manager
    return change_manager(p) or s.manager(p)


def _allow(p, key):
    from .permissions import require
    require(p, 'service.manage' if key == 'SERVICE_REQUEST' else 'change.manage')


def save(p, raw, request_id, target):
    """A template from its items, or from the work orders of a record (`from_id`)."""
    s.check_fields(raw, ['object', 'name', 'description', 'items', 'from_id', 'catalog_item_id', 'active', 'expected_version'], ['name', 'expected_version'])
    if target:
        t = WorkTemplate.objects.select_for_update().filter(organization=p.organization, id=target).first()
        if not t: s.fail('NOT_FOUND', '작업 묶음을 찾을 수 없습니다.', 404)
        s.version(t, raw)
        if raw.get('object', t.object_key) != t.object_key: s.fail('INVALID_FIELD', '작업 묶음의 대상 업무는 바꿀 수 없습니다.')
    else:
        if raw.get('expected_version') != 0: s.fail('VERSION_CONFLICT', '최신 내용을 다시 확인하십시오.', 409)
        if not isinstance(raw.get('object'), str) or raw['object'] not in OBJECTS: s.fail('INVALID_FIELD', '작업 묶음을 쓸 업무를 고르십시오.')
        t = WorkTemplate(organization=p.organization, object_key=raw['object'], row_version=0)
    _allow(p, t.object_key)
    t.name = s.text(raw, 'name', 200)
    if WorkTemplate.objects.filter(organization=p.organization, name=t.name).exclude(id=t.id).exists(): s.fail('DUPLICATE', '같은 이름의 작업 묶음이 있습니다.', 409)
    if 'description' in raw: t.description = s.text(raw, 'description', 2000, False)
    if raw.get('from_id'):
        from .itsm_flow import _load
        t.items = copy_of(_load(p, t.object_key, s.identifier(raw['from_id'])))
    elif 'items' in raw: t.items = _items(p.organization, raw['items'])
    if not t.items: s.fail('INVALID_FIELD', '작업 묶음의 작업을 입력하십시오.')
    if 'catalog_item_id' in raw:
        item = None
        if raw['catalog_item_id']:
            if t.object_key != 'SERVICE_REQUEST': s.fail('INVALID_FIELD', '서비스 항목은 서비스요청 작업 묶음에만 지정합니다.')
            item = CatalogItem.objects.filter(organization=p.organization, id=s.identifier(raw['catalog_item_id'])).first()
            if not item: s.fail('INVALID_FIELD', '서비스 항목을 찾을 수 없습니다.')
        t.catalog_item = item
    if 'active' in raw:
        if type(raw['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
        t.active = raw['active']
    t.updated_by = p
    t.row_version += 1
    t.save()
    s.record(p, t, 'WORK_TEMPLATE_SAVED', request_id, after=data(t))
    return data(t), 201 if t.row_version == 1 else 200


def usable(obj, key):
    return WorkTemplate.objects.filter(organization_id=obj.organization_id, object_key=key, active=True).order_by('name')


def apply(p, key, obj, template, request_id):
    """Adds the work orders of a template to a record."""
    from .change_work import add_work, scheduled
    room(obj, len(template.items))
    groups = {g.code: g for g in Group.objects.filter(organization_id=obj.organization_id, active=True)}
    base = getattr(obj, 'planned_start', None) or timezone.now()
    timed, made = scheduled(obj, key), []
    for row in template.items:
        group = groups.get(row['group']) or (obj.group if getattr(obj, 'group_id', None) else None)
        if not group: s.fail('INVALID_GROUP', f'작업 묶음의 작업그룹이 사용 중이 아닙니다: {row["title"]}')
        start = base + timedelta(minutes=row.get('start') or 0) if timed or row.get('start') is not None else None
        end = start + timedelta(minutes=row.get('length') or 60) if start and (timed or row.get('length')) else None
        made.append(add_work(p, key, obj, request_id, title=row['title'], instructions=row['instructions'], group=group, assignee=None,
                             planned_start=start, planned_end=end, position=row['position']))
    for w, row in zip(made, template.items):
        if row['after']: put_before(w, [made[i - 1] for i in row['after']])
    return made


def on_receipt(p, t, request_id):
    """[접수] of a request adds the work orders of its catalog item when the workflow uses work orders there."""
    from .stage_actions import rule
    if not rule('SERVICE_REQUEST', t, 'WORK_ORDER'): return
    for template in usable(t, 'SERVICE_REQUEST').filter(catalog_item_id=t.service_request.catalog_version.item_id):
        apply(p, 'SERVICE_REQUEST', t, template, request_id)
