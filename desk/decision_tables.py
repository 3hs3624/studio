"""Generic decision tables (H1, ADR-036).

A decision table belongs to one business object and one purpose. Its rows are evaluated top to bottom; the first
active row whose condition holds (a compound condition from desk.conditions, or none = always) gives the outputs.
At most one table per organization, object and purpose is active; an active table replaces the fixed rule:

  PRIORITY    INCIDENT, SERVICE_REQUEST   then {priority: 1..5}. Inputs impact, urgency, title, department
              (requester's department code), catalog_item (request item code). No matching row: the priority
              matrix of ADR-030 (or impact + urgency - 1) still decides, so a priority always exists.
  ASSIGNMENT  INCIDENT, SERVICE_REQUEST   then {group_id, assignee_id?, strategy FIXED|ROUND_ROBIN|LEAST_LOADED,
              notify}. Inputs: the object's attributes plus department and catalog_item. Replaces the
              assignment rules of ADR-022 (no matching row = no automatic assignment).
  TRANSFER    INCIDENT, SERVICE_REQUEST, PROBLEM   then {target, allow, message}. Rows apply to their target only;
              the first matching row for the target decides; no matching row = allowed. Works on top of the
              transfer routes of ADR-030, which still decide which routes exist and from which statuses.

Load balancing: ROUND_ROBIN takes the next eligible member of the group after the last one this row chose
(cursor kept on the table, row-locked); LEAST_LOADED takes the eligible member with the fewest open records
of the same kind, ties broken in round-robin order. Eligible = active agent who is a member (ADR-022).

Existing fixed rules can be copied into an inactive table (dt_import) and compared with the simulation API
before the table is activated. Every change is audited; service managers edit tables.
"""
import re

from django.db import transaction
from django.db.models import Count, Q

from . import conditions, objects, services as s
from .models import AssignmentRule, CatalogItem, DecisionTable, Department, Group, Membership, Person, PriorityRule, Ticket

PURPOSES = {
    'PRIORITY': ('우선순위', ('INCIDENT', 'SERVICE_REQUEST')),
    'ASSIGNMENT': ('자동 할당', ('INCIDENT', 'SERVICE_REQUEST')),
    'TRANSFER': ('프로세스 이관 허용', ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM')),
}
STRATEGIES = {'FIXED': '지정 담당자 또는 그룹 대기열', 'ROUND_ROBIN': '순환 배정', 'LEAST_LOADED': '처리 건수 최소 배정'}
MAX_ROWS = 200
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
DONE = {'RESOLVED', 'FULFILLED', 'CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED'}
EXTRA = [dict(key='description', label='설명', type='text', required=False, base=True),
         dict(key='department', label='요청자 부서 코드', type='text', required=False, base=True),
         dict(key='catalog_item', label='서비스 항목 코드', type='text', required=False, base=True)]
PRIORITY_FIELDS = [dict(key='impact', label='영향도', type='integer', required=False, base=True),
                   dict(key='urgency', label='긴급도', type='integer', required=False, base=True),
                   dict(key='title', label='제목', type='text', required=False, base=True)] + EXTRA


def require(p):
    if not s.manager(p): s.fail('FORBIDDEN', '결정 테이블은 서비스 관리자가 설정합니다.', 403)


# ---- inputs ---------------------------------------------------------------------------------------------

def fields(org, key, purpose):
    if purpose == 'PRIORITY': return [dict(f) for f in PRIORITY_FIELDS]
    extra = EXTRA if key in ('INCIDENT', 'SERVICE_REQUEST') else []
    return objects.fields(org, key) + [dict(f) for f in extra]


def _extra(t):
    if not isinstance(t, Ticket): return {}
    dept = t.requested_by.department if t.requested_by.department_id else None
    item = None
    if t.type == 'SERVICE_REQUEST':
        sr = getattr(t, 'service_request', None)
        item = sr.catalog_version.item.code if sr else None
    return {'description': t.description, 'department': dept.code if dept else None, 'catalog_item': item}


def context(org, key, obj, purpose, impact=None, urgency=None):
    if purpose == 'PRIORITY':
        return {'impact': impact, 'urgency': urgency, 'title': obj.title if obj is not None else None, **(_extra(obj) if obj is not None else {})}
    return {**objects.values(org, key, obj), **_extra(obj)}


def active_table(org, key, purpose):
    return DecisionTable.objects.filter(organization=org, object_key=key, purpose=purpose, active=True).first()


def first_match(table, data, target=None):
    """(index, row) of the first active row that holds, or (None, None). TRANSFER rows are filtered by target."""
    flds = fields(table.organization, table.object_key, table.purpose)
    for i, row in enumerate(table.rows):
        if not row.get('active', True): continue
        if target is not None and row['then'].get('target') != target: continue
        if row.get('when') is None or conditions.evaluate(row['when'], data, flds): return i, row
    return None, None


# ---- runtime hooks --------------------------------------------------------------------------------------

def priority(org, process, impact, urgency, ticket=None):
    """Priority from the active PRIORITY table, or None when there is no table or no row matched."""
    table = active_table(org, process, 'PRIORITY')
    if not table: return None
    _, row = first_match(table, context(org, process, ticket, 'PRIORITY', impact, urgency))
    return row['then']['priority'] if row else None


def transfer_allowed(org, key, obj, target):
    """(allowed, message) from the active TRANSFER table. No table or no matching row allows."""
    table = active_table(org, key, 'TRANSFER')
    if not table: return True, ''
    _, row = first_match(table, context(org, key, obj, 'TRANSFER'), target)
    if not row or row['then']['allow']: return True, ''
    return False, row['then'].get('message') or f'결정 테이블 {table.code}에 따라 이관할 수 없습니다.'


def _open_load(group, people, key):
    kind = 'INCIDENT' if key == 'INCIDENT' else 'SERVICE_REQUEST'
    rows = (Ticket.objects.filter(organization=group.organization, type=kind, assignee__in=people).exclude(status__in=DONE)
            .values('assignee_id').annotate(n=Count('id')))
    return {r['assignee_id']: r['n'] for r in rows}


def choose(table, index, row, key, t):
    """The person a row assigns the ticket to (or None for the group queue). Locks the table for round-robin cursors."""
    from . import tenancy
    from .service_desk import eligible
    then = row['then']
    group = Group.objects.filter(organization=table.organization, id=then['group_id'], active=True).first()
    if not group: return None, None
    strategy = then.get('strategy', 'FIXED')
    from .admin_access import regular  # admin is in every group and is not handed work by itself (ADR-106)
    if strategy == 'FIXED':
        person = Person.objects.filter(organization=table.organization, id=then['assignee_id']).first() if then.get('assignee_id') else None
        return group, person if person and eligible(group, person) and tenancy.handlers([person], t) else None
    members = [m.person for m in regular(Membership.objects.filter(group=group, person__active=True, person__user__is_active=True)).select_related('person', 'person__user').order_by('person_id')]
    members = tenancy.handlers([m for m in members if eligible(group, m)], t)
    if not members: return group, None
    locked = DecisionTable.objects.select_for_update().get(id=table.id)
    last = (locked.state or {}).get(str(index))
    ids = [str(m.id) for m in members]
    start = (ids.index(last) + 1) % len(ids) if last in ids else 0
    order = members[start:] + members[:start]
    if strategy == 'LEAST_LOADED':
        load = _open_load(group, members, key)
        person = min(order, key=lambda m: load.get(m.id, 0))  # min keeps the first of equals: round-robin tie-break
    else:
        person = order[0]
    state = dict(locked.state or {})
    state[str(index)] = str(person.id)
    DecisionTable.objects.filter(id=table.id).update(state=state)
    return group, person


def assignment(org, key, t):
    """(table, index, row) of the active ASSIGNMENT table's first matching row; (table, None, None) when none
    matched; None when no table is active (the fixed assignment rules then apply)."""
    table = active_table(org, key, 'ASSIGNMENT')
    if not table: return None
    index, row = first_match(table, context(org, key, t, 'ASSIGNMENT'))
    return table, index, row


# ---- validation -----------------------------------------------------------------------------------------

def _then(p, key, purpose, then):
    if not isinstance(then, dict): s.fail('INVALID_ROW', '행의 결과(then)는 객체입니다.')
    if purpose == 'PRIORITY':
        if set(then) != {'priority'} or type(then['priority']) is not int or not 1 <= then['priority'] <= 5:
            s.fail('INVALID_ROW', '우선순위 결과는 {"priority": 1~5}입니다.')
        return {'priority': then['priority']}
    if purpose == 'TRANSFER':
        from .itsm_flow import ROUTES
        if set(then) - {'target', 'allow', 'message'} or then.get('target') not in ROUTES.get(key, ()) or type(then.get('allow')) is not bool:
            s.fail('INVALID_ROW', '이관 결과는 {"target": ' + '|'.join(ROUTES.get(key, ())) + ', "allow": 참/거짓, "message": 선택}입니다.')
        message = then.get('message') or ''
        if not isinstance(message, str) or len(message) > 200: s.fail('INVALID_ROW', '안내 문구는 200자 이내입니다.')
        return {'target': then['target'], 'allow': then['allow'], 'message': message}
    from .service_desk import eligible
    if set(then) - {'group_id', 'assignee_id', 'strategy', 'notify'}: s.fail('INVALID_ROW', '할당 결과는 group_id, assignee_id, strategy, notify입니다.')
    group = Group.objects.filter(organization=p.organization, id=s.identifier(then.get('group_id')), active=True).first()
    if not group: s.fail('INVALID_GROUP', '할당 결과의 작업그룹(group_id)을 확인하십시오.')
    strategy = then.get('strategy', 'FIXED')
    if strategy not in STRATEGIES: s.fail('INVALID_ROW', '배정 방식은 ' + ', '.join(STRATEGIES) + ' 중 하나입니다.')
    out = {'group_id': str(group.id), 'strategy': strategy, 'notify': then.get('notify', True)}
    if type(out['notify']) is not bool: s.fail('INVALID_ROW', 'notify는 참/거짓입니다.')
    if then.get('assignee_id'):
        if strategy != 'FIXED': s.fail('INVALID_ROW', '지정 담당자는 FIXED 방식에서만 씁니다.')
        person = Person.objects.filter(organization=p.organization, id=s.identifier(then['assignee_id'])).first()
        if not eligible(group, person): s.fail('INVALID_ASSIGNEE', '담당자는 지정한 작업그룹의 활성 처리자(구성원)여야 합니다.')
        out['assignee_id'] = str(person.id)
    return out


def _rows(p, key, purpose, rows):
    if not isinstance(rows, list) or len(rows) > MAX_ROWS: s.fail('INVALID_ROWS', f'행은 목록이며 최대 {MAX_ROWS}개입니다.')
    flds = fields(p.organization, key, purpose)
    out = []
    for n, row in enumerate(rows, 1):
        if not isinstance(row, dict) or set(row) - {'label', 'when', 'then', 'active'} or 'then' not in row:
            s.fail('INVALID_ROW', f'{n}행: label, when, then, active 키만 씁니다(then 필수).')
        label = row.get('label') or ''
        if not isinstance(label, str) or len(label) > 200: s.fail('INVALID_ROW', f'{n}행: 이름은 200자 이내입니다.')
        active = row.get('active', True)
        if type(active) is not bool: s.fail('INVALID_ROW', f'{n}행: active는 참/거짓입니다.')
        when = row.get('when')
        try:
            when = None if when in (None, {}) else conditions.validate(when, flds, p, p.organization)
            then = _then(p, key, purpose, row['then'])
        except s.BusinessError as exc:
            exc.message = f'{n}행: {exc.message}'
            raise
        out.append({'label': label, 'when': when, 'then': then, 'active': active})
    return out


def data(t):
    labels = {f['key']: f['label'] for f in fields(t.organization, t.object_key, t.purpose)}
    return dict(id=str(t.id), code=t.code, name=t.name, object_key=t.object_key, object_label=objects.spec(t.object_key)['label'],
                purpose=t.purpose, purpose_label=PURPOSES[t.purpose][0], description=t.description, rows=t.rows, active=t.active,
                version=t.row_version, updated_at=t.updated_at.isoformat(), inputs=labels)


def listing(org):
    return [data(t) for t in DecisionTable.objects.filter(organization=org).order_by('object_key', 'purpose', 'code')]


def get(p, ident):
    t = DecisionTable.objects.filter(organization=p.organization, id=s.identifier(ident)).first()
    if not t: s.fail('NOT_FOUND', '결정 테이블을 찾을 수 없습니다.', 404)
    return t


def _activate(p, t, active):
    if active and DecisionTable.objects.filter(organization=p.organization, object_key=t.object_key, purpose=t.purpose, active=True).exclude(id=t.id).exists():
        s.fail('ACTIVE_EXISTS', '같은 객체·용도에 사용 중인 결정 테이블이 있습니다. 먼저 그 테이블을 끄십시오.', 409)
    t.active = active


# ---- commands -------------------------------------------------------------------------------------------

def create(p, payload, request_id, target):
    s.check_fields(payload, ['code', 'name', 'object_key', 'purpose', 'description', 'rows'], ['code', 'name', 'object_key', 'purpose'])
    code = payload['code']
    if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    purpose, key = payload['purpose'], payload['object_key']
    if purpose not in PURPOSES: s.fail('INVALID_PURPOSE', '용도는 ' + ', '.join(PURPOSES) + ' 중 하나입니다.')
    if key not in PURPOSES[purpose][1]: s.fail('INVALID_OBJECT', f'{PURPOSES[purpose][0]} 결정 테이블의 대상은 ' + ', '.join(PURPOSES[purpose][1]) + '입니다.')
    if DecisionTable.objects.filter(organization=p.organization, code=code).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    t = DecisionTable(organization=p.organization, code=code, name=s.text(payload, 'name', 200), object_key=key, purpose=purpose,
                      description=s.text(payload, 'description', 500, False), updated_by=p)
    t.rows = _rows(p, key, purpose, payload.get('rows', []))
    t.save()
    s.record(p, t, 'DECISION_TABLE_CREATED', request_id, after=data(t))
    return data(t), 201


def update(p, payload, request_id, target):
    s.check_fields(payload, ['name', 'description', 'rows', 'active', 'reason', 'expected_version'], ['reason', 'expected_version'])
    t = DecisionTable.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
    if not t: s.fail('NOT_FOUND', '결정 테이블을 찾을 수 없습니다.', 404)
    s.version(t, payload)
    before = data(t)
    if 'name' in payload: t.name = s.text(payload, 'name', 200)
    if 'description' in payload: t.description = s.text(payload, 'description', 500, False)
    if 'rows' in payload:
        t.rows = _rows(p, t.object_key, t.purpose, payload['rows'])
        t.state = {}
    if 'active' in payload:
        if type(payload['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        _activate(p, t, payload['active'])
    t.updated_by = p
    s.bump(t)
    s.record(p, t, 'DECISION_TABLE_UPDATED', request_id, before=before, after={**data(t), 'reason': s.text(payload, 'reason', 500)})
    return data(t), 200


def _from_priority_matrix(org, process):
    from .itsm_rules import matrix
    grid = matrix(org, process)
    return [{'label': f'영향도 {i} · 긴급도 {u}', 'active': True, 'then': {'priority': grid[i - 1][u - 1]},
             'when': {'all': [{'field': 'impact', 'op': 'eq', 'value': i}, {'field': 'urgency', 'op': 'eq', 'value': u}]}}
            for i in (1, 2, 3) for u in (1, 2, 3)]


def _from_assignment_rules(org, key):
    rows = []
    # Rules of inactive groups never apply (ADR-022), so they are not copied.
    for r in AssignmentRule.objects.filter(organization=org, object_key=key, group__active=True).select_related('catalog_item', 'department', 'group', 'assignee__user').order_by('order', 'created_at'):
        parts = []
        words = [w.strip() for w in (r.keywords or '').split(',') if w.strip()]
        if words:  # the fixed rule matches any word in the title or the description (casefolded, like 'contains')
            chunks = [words[i:i + 10] for i in range(0, len(words), 10)]
            leaves = [{'any': [{'field': f, 'op': 'contains', 'value': w} for w in chunk for f in ('title', 'description')]} for chunk in chunks]
            parts.append(leaves[0] if len(leaves) == 1 else {'any': leaves})
        if r.max_priority: parts.append({'field': 'priority', 'op': 'lte', 'value': r.max_priority})
        if r.catalog_item_id: parts.append({'field': 'catalog_item', 'op': 'eq', 'value': r.catalog_item.code})
        if r.department_id: parts.append({'field': 'department', 'op': 'eq', 'value': r.department.code})
        then = {'group_id': str(r.group_id), 'strategy': 'FIXED', 'notify': r.notify}
        from .service_desk import eligible
        if r.assignee_id and eligible(r.group, r.assignee):  # an ineligible assignee falls back to the group queue at runtime too
            then['assignee_id'] = str(r.assignee_id)
        rows.append({'label': r.name[:200], 'active': r.active, 'then': then, 'when': {'all': parts} if parts else None})
    return rows


def import_rules(p, payload, request_id, target):
    """Copy the fixed rule of a purpose into a new, inactive table so it can be compared and then activated."""
    s.check_fields(payload, ['code', 'name', 'object_key', 'purpose'], ['code', 'name', 'object_key', 'purpose'])
    purpose, key = payload['purpose'], payload['object_key']
    if purpose == 'PRIORITY' and key in PURPOSES['PRIORITY'][1]: rows = _from_priority_matrix(p.organization, key)
    elif purpose == 'ASSIGNMENT' and key in PURPOSES['ASSIGNMENT'][1]: rows = _from_assignment_rules(p.organization, key)
    else: s.fail('INVALID_PURPOSE', '가져오기는 우선순위 표(PRIORITY)와 자동 할당 규칙(ASSIGNMENT)만 지원합니다.')
    result, status = create(p, {**payload, 'rows': rows, 'description': '기존 규칙에서 가져옴'}, request_id, target)
    return result, status


def simulate(p, t, record_id):
    """Which row would apply to an existing record, without changing anything."""
    import uuid
    try: uuid.UUID(str(record_id))
    except ValueError:  # a record number such as INC-… is accepted too
        natural = objects.spec(t.object_key).get('natural')
        row = objects.queryset(p.organization, t.object_key).filter(**{natural: record_id}).values_list('id', flat=True).first() if natural else None
        if not row: s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
        record_id = str(row)
    obj = objects.visible(p, t.object_key, record_id)
    if t.purpose == 'PRIORITY':
        inc = getattr(obj, 'incident', None) if t.object_key == 'INCIDENT' else getattr(obj, 'request_priority', None)
        impact, urgency = (inc.impact, inc.urgency) if inc else (None, None)
        ctx = context(p.organization, t.object_key, obj, 'PRIORITY', impact, urgency)
    else:
        ctx = context(p.organization, t.object_key, obj, t.purpose)
    # Field restrictions apply to every purpose; conditional restrictions see the full object values.
    hidden = objects.hidden_keys(p, t.object_key, obj, objects.values(p.organization, t.object_key, obj))
    if t.purpose == 'TRANSFER':
        from .itsm_flow import ROUTES
        matches = []
        for target in ROUTES.get(t.object_key, ()):
            index, row = first_match(t, ctx, target)
            matches.append(dict(target=target, row=index, label=row['label'] if row else None, then=row['then'] if row else None))
        return dict(record=str(obj.id), inputs={k: v for k, v in ctx.items() if k not in hidden}, transfers=matches)
    index, row = first_match(t, ctx)
    return dict(record=str(obj.id), inputs={k: v for k, v in ctx.items() if k not in hidden}, row=index,
                label=row['label'] if row else None, then=row['then'] if row else None)


OPS = {'dt_create': create, 'dt_update': update, 'dt_import': import_rules}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, payload, result, target):
    require(p)
    return result


def mutate(p, op, payload, request_id, target):
    return OPS[op](p, payload, request_id, target)
