"""Object relationships, the extension-attribute search index and the list designer.

Relationships give conditions, list columns and communication templates access to a related
object's attributes as `relationship.attribute` (to-one) or `relationship.count` (to-many). Built-in
relationships follow the existing foreign keys; ATTRIBUTE relationships read an extension text
attribute that holds the related object's business key (asset number, contract code ...).
"""
import re
from datetime import datetime, date
from decimal import Decimal, InvalidOperation
from django.db.models import Q
from django.utils import timezone
from . import services as s
from .models import (ObjectRelationship, ObjectAttributeIndex, ObjectList, Ticket, Asset, ConfigurationItem,
                     PurchaseRequisition, PurchaseOrder, Contract, TicketResource, AssetContractLink, ChangeRequest)

KEY = re.compile(r'[a-z][a-z0-9_]{0,39}')
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
MAX_LIST_SCAN = 1000

# object key -> name -> (label, target key, to_many, resolver(obj) -> object or queryset)
BUILTIN = {
    'INCIDENT': {
        'assets': ('연결 자산', 'ASSET', True, lambda o: Asset.objects.filter(id__in=TicketResource.objects.filter(ticket=o, asset__isnull=False).values('asset_id'))),
        'cis': ('연결 구성항목', 'CI', True, lambda o: ConfigurationItem.objects.filter(id__in=TicketResource.objects.filter(ticket=o, ci__isnull=False).values('ci_id'))),
    },
    'SERVICE_REQUEST': {
        'requisitions': ('구매 요청', 'PURCHASE_REQUISITION', True, lambda o: PurchaseRequisition.objects.filter(source_request=o)),
    },
    'ASSET': {
        'contracts': ('연결 계약', 'CONTRACT', True, lambda o: Contract.objects.filter(id__in=AssetContractLink.objects.filter(asset=o).values('contract_id'))),
        'incidents': ('관련 장애', 'INCIDENT', True, lambda o: Ticket.objects.filter(type='INCIDENT', id__in=TicketResource.objects.filter(asset=o).values('ticket_id'))),
    },
    'CI': {
        'incidents': ('관련 장애', 'INCIDENT', True, lambda o: Ticket.objects.filter(type='INCIDENT', id__in=TicketResource.objects.filter(ci=o).values('ticket_id'))),
        'changes': ('관련 변경', 'CHANGE', True, lambda o: ChangeRequest.objects.filter(id__in=o.change_links.values('change_id'))),
    },
    'PURCHASE_REQUISITION': {
        'source_request': ('원 서비스 요청', 'SERVICE_REQUEST', False, lambda o: o.source_request),
        'orders': ('발주', 'PURCHASE_ORDER', True, lambda o: PurchaseOrder.objects.filter(requisition=o)),
    },
    'PURCHASE_ORDER': {
        'requisition': ('구매 요청', 'PURCHASE_REQUISITION', False, lambda o: o.requisition),
        'contract': ('계약', 'CONTRACT', False, lambda o: o.contract),
    },
    'PROBLEM': {
        'incidents': ('관련 장애', 'INCIDENT', True, lambda o: Ticket.objects.filter(type='INCIDENT', id__in=o.incident_links.values('ticket_id'))),
        'changes': ('변경 요청', 'CHANGE', True, lambda o: o.changes.all()),
    },
    'CHANGE': {
        'problem': ('원인 문제', 'PROBLEM', False, lambda o: o.problem),
        'release': ('릴리스', 'RELEASE', False, lambda o: o.release),
        'cis': ('대상 구성항목', 'CI', True, lambda o: ConfigurationItem.objects.filter(id__in=o.ci_links.values('ci_id'))),
    },
    'RELEASE': {
        'changes': ('포함 변경', 'CHANGE', True, lambda o: o.changes.all()),
    },
    'CONTRACT': {
        'orders': ('발주', 'PURCHASE_ORDER', True, lambda o: PurchaseOrder.objects.filter(contract=o)),
        'assets': ('연결 자산', 'ASSET', True, lambda o: Asset.objects.filter(id__in=AssetContractLink.objects.filter(contract=o).values('asset_id'))),
    },
}


# ---- relationships ----

def relationships(organization, key):
    return list(ObjectRelationship.objects.filter(organization=organization, object_key=key, active=True).order_by('key'))


def _to_many(rel):
    return rel.source == 'BUILTIN' and BUILTIN[rel.object_key][rel.source_name][2]


def relation_fields(organization, key):
    """Read-only fields contributed by relationships: `rel.attr` (to-one) or `rel.count` (to-many)."""
    from .objects import fields, spec
    result = []
    for rel in relationships(organization, key):
        if _to_many(rel):
            result.append(dict(key=rel.key + '.count', label=rel.name + ' 수', type='integer', required=False, base=True, relation=rel.key))
            continue
        for field in fields(organization, rel.target_key):
            result.append(dict(field, key=rel.key + '.' + field['key'], label=rel.name + ' · ' + field['label'], required=False, base=True, relation=rel.key))
    return result


def _related(organization, rel, obj):
    from .objects import queryset, spec, extension
    if rel.source == 'BUILTIN':
        value = BUILTIN[rel.object_key][rel.source_name][3](obj)
        if _to_many(rel): return value.filter(organization=organization)
        return value if value is not None and value.organization_id == organization.id else None
    row = extension(organization, rel.object_key, obj.id)
    code = (row.values if row else {}).get(rel.source_name)
    if not code: return None
    natural = spec(rel.target_key).get('natural')
    query = queryset(organization, rel.target_key)
    if natural: return query.filter(**{natural: code}).first()
    try: return query.filter(id=code).first()
    except Exception: return None


def relation_values(organization, key, obj, reader=None):
    """Values of all relationship fields. With a reader, a related object they cannot see contributes nothing
    and the related object's restricted attributes are left out."""
    from .objects import values, spec, hidden_keys
    result = {}
    for rel in relationships(organization, key):
        target = _related(organization, rel, obj)
        if _to_many(rel):
            result[rel.key + '.count'] = target.count() if target is not None else 0
            continue
        if target is None: continue
        if reader is not None:
            try: spec(rel.target_key)['get'](reader, target.id)
            except s.BusinessError: continue
            hidden = hidden_keys(reader, rel.target_key, target)
        else: hidden = set()
        for name, value in values(organization, rel.target_key, target).items():
            if name not in hidden: result[rel.key + '.' + name] = value
    return result


def save_relationship(actor, key, data, request_id):
    from .objects import spec, attributes
    s.check_fields(data, ['key', 'name', 'target_key', 'source', 'source_name', 'active', 'expected_version', 'reason'],
                   ['key', 'name', 'target_key', 'source', 'source_name', 'active', 'expected_version', 'reason'])
    code = data['key']
    if not isinstance(code, str) or not KEY.fullmatch(code): s.fail('INVALID_RELATIONSHIP', '관계 키는 영문 소문자·숫자·밑줄입니다.')
    row = ObjectRelationship.objects.select_for_update().filter(organization=actor.organization, object_key=key, key=code).first()
    expected = data['expected_version']
    s.current(expected, row, '관계 정의가 변경되었습니다. 다시 확인하십시오.')
    target = data['target_key']; spec(target, actor.organization)
    source = data['source']; name = data['source_name']
    if source == 'BUILTIN':
        builtin = BUILTIN.get(key, {}).get(name)
        if not builtin or builtin[1] != target: s.fail('INVALID_RELATIONSHIP', '이 객체가 제공하는 기본 관계와 대상 객체를 선택하십시오.')
    elif source == 'ATTRIBUTE':
        attribute = next((a for a in attributes(actor.organization, key) if a.key == name), None)
        if not attribute or attribute.type != 'text': s.fail('INVALID_RELATIONSHIP', '대상 객체의 업무 키를 담는 문자 확장 속성을 선택하십시오.')
    else: s.fail('INVALID_RELATIONSHIP', '기본 관계 또는 속성 관계를 선택하십시오.')
    if row and (row.target_key != target): s.fail('IMMUTABLE_RELATIONSHIP', '관계의 대상 객체는 변경할 수 없습니다.')
    if type(data['active']) is not bool: s.fail('INVALID_RELATIONSHIP', '사용 여부를 확인하십시오.')
    reason = s.text(data, 'reason', 500)
    row = row or ObjectRelationship(organization=actor.organization, object_key=key, key=code, target_key=target, row_version=0, updated_by=actor)
    row.name = s.text(data, 'name', 200); row.source = source; row.source_name = name; row.active = data['active']
    row.updated_by = actor; row.row_version += 1; row.save()
    s.record(actor, row, 'OBJECT_RELATIONSHIP_SAVED', request_id, after=dict(object_key=key, key=code, target_key=target, source=source, source_name=name, active=row.active, reason=reason))
    return {'id': str(row.id), 'version': row.row_version}, 200


# ---- search index ----

def _index_row(organization, key, obj_id, field, value):
    row = ObjectAttributeIndex(organization=organization, object_key=key, object_id=obj_id, key=field['key'])
    kind = field['type']
    if kind in ('integer', 'number', 'decimal'):
        try: row.number_value = Decimal(str(value))
        except (InvalidOperation, ValueError): pass
    elif kind in ('date', 'datetime'):
        try:
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00')) if 'T' in str(value) else datetime.combine(date.fromisoformat(str(value)), datetime.min.time())
            row.date_value = parsed if parsed.tzinfo else timezone.make_aware(parsed)
        except ValueError: pass
    row.text_value = str(value).lower()[:200]
    return row


def reindex(organization, key, obj_id, stored):
    """Replace one object's index rows with its stored extension values."""
    from .objects import attributes, attribute_field
    definitions = {a.key: attribute_field(a) for a in attributes(organization, key)}
    ObjectAttributeIndex.objects.filter(organization=organization, object_key=key, object_id=obj_id).delete()
    rows = [_index_row(organization, key, obj_id, definitions[name], value) for name, value in stored.items()
            if name in definitions and value not in (None, '') and not isinstance(value, (list, dict))]
    ObjectAttributeIndex.objects.bulk_create(rows)
    return len(rows)


def rebuild(organization=None):
    from .models import ObjectExtension, Organization
    total = 0
    for org in ([organization] if organization else Organization.objects.all()):
        for row in ObjectExtension.objects.filter(organization=org):
            total += reindex(org, row.object_key, row.object_id, row.values)
    return total


def index_match(organization, key, attribute, op, value):
    """Object ids whose indexed extension attribute matches; used by list search and the search API."""
    query = ObjectAttributeIndex.objects.filter(organization=organization, object_key=key, key=attribute)
    if op == 'contains': query = query.filter(text_value__contains=str(value).lower())
    elif op == 'eq': query = query.filter(text_value=str(value).lower())
    elif op in ('gte', 'lte'):
        try: number = Decimal(str(value))
        except (InvalidOperation, ValueError): s.fail('INVALID_SEARCH', '숫자 범위 검색 값을 확인하십시오.')
        query = query.filter(**{'number_value__' + op: number})
    else: s.fail('INVALID_SEARCH', '검색 조건은 contains, eq, gte, lte입니다.')
    return query.values('object_id')


# ---- list designer ----

def visible_query(actor, key):
    from .objects import spec
    return spec(key)['query'](actor)


def validate_list(actor, key, data, row):
    from .objects import fields
    from .conditions import validate
    available = {f['key']: f for f in fields(actor.organization, key) + relation_fields(actor.organization, key)}
    columns = data['columns']
    if not isinstance(columns, list) or not 1 <= len(columns) <= 15 or len(set(map(str, columns))) != len(columns) or any(c not in available for c in columns):
        s.fail('INVALID_LIST', '목록 열은 이 객체의 속성(관계 속성 포함) 1~15개입니다.')
    sort_key = data['sort_key']
    if sort_key not in available: s.fail('INVALID_LIST', '정렬 기준 속성을 확인하십시오.')
    page = data.get('page_size', 25)
    if type(page) is not int or not 5 <= page <= 100: s.fail('INVALID_LIST', '한 페이지 건수는 5~100입니다.')
    if type(data.get('sort_desc', True)) is not bool or type(data['active']) is not bool: s.fail('INVALID_LIST', '정렬 방향·사용 여부를 확인하십시오.')
    condition = validate(data['condition'], list(available.values()), actor) if data.get('condition') else None
    return columns, sort_key, page, condition


def save_list(actor, key, data, request_id):
    s.check_fields(data, ['code', 'name', 'columns', 'condition', 'sort_key', 'sort_desc', 'page_size', 'active', 'expected_version', 'reason'],
                   ['code', 'name', 'columns', 'sort_key', 'active', 'expected_version', 'reason'])
    code = data['code']
    if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_CODE', '코드는 대문자 영문·숫자·밑줄입니다.')
    row = ObjectList.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    expected = data['expected_version']
    s.current(expected, row, '목록 정의가 변경되었습니다. 다시 확인하십시오.')
    if row and row.object_key != key: s.fail('IMMUTABLE_OBJECT', '대상 객체는 변경할 수 없습니다.')
    columns, sort_key, page, condition = validate_list(actor, key, data, row)
    reason = s.text(data, 'reason', 500)
    row = row or ObjectList(organization=actor.organization, code=code, object_key=key, row_version=0, updated_by=actor)
    row.name = s.text(data, 'name', 200); row.columns = columns; row.condition = condition; row.sort_key = sort_key
    row.sort_desc = data.get('sort_desc', True); row.page_size = page; row.active = data['active']; row.updated_by = actor
    row.row_version += 1; row.save()
    s.record(actor, row, 'OBJECT_LIST_SAVED', request_id, after=dict(object_key=key, code=code, columns=columns, sort_key=sort_key, condition=condition, active=row.active, reason=reason))
    return {'id': str(row.id), 'code': code, 'version': row.row_version}, 200


def _sortable(value):
    if value is None: return (1, '')
    if isinstance(value, bool): return (0, int(value))
    if isinstance(value, (int, float)): return (0, value)
    try: return (0, float(Decimal(str(value)))) if re.fullmatch(r'-?\d+(\.\d+)?', str(value)) else (0, str(value).lower())
    except InvalidOperation: return (0, str(value).lower())


def matching(actor, definition, query):
    """The records of `query` a designed list would show this reader; counts and conditions of other screens use it (ADR-118).
    What only Python can decide is decided for every candidate, so the number is never cut off: give it a bounded query."""
    from .condition_query import translate
    from .conditions import bind, evaluate
    from .object_security import hidden_candidates
    from .objects import fields, readable_values
    if not definition.condition: return query
    key, hidden = definition.object_key, hidden_candidates(actor, definition.object_key)
    everything = fields(actor.organization, key)
    condition = bind(definition.condition, actor)
    found, exact = translate(actor.organization, key, condition, [f for f in everything if f['key'] not in hidden])
    query = query.filter(found)
    if exact: return query
    available = everything + relation_fields(actor.organization, key)

    def fits(obj): return evaluate(condition, {**readable_values(actor, key, obj), **relation_values(actor.organization, key, obj, actor)}, available)
    return query.filter(id__in=[obj.id for obj in query if fits(obj)])


def run_list(actor, definition, search='', page=1):
    """Rows of a designed list for this reader: visible objects only, restrictions applied.

    The list condition is translated to a database filter (condition_query). When the translation is
    exact and the sort key is a sortable base column, the database counts, sorts and pages, so the list
    covers every matching object. Otherwise the database narrows the candidates as far as it safely can
    and Python evaluates the condition on up to MAX_LIST_SCAN candidates (`truncated` tells the reader)."""
    from .objects import spec, readable_values, fields
    from .object_security import row_hidden, has_row_restrictions, hidden_candidates
    from .conditions import evaluate
    from .condition_query import translate, sort_column
    key = definition.object_key
    base_and_ext = fields(actor.organization, key)
    available = {f['key']: f for f in base_and_ext + relation_fields(actor.organization, key)}
    query = visible_query(actor, key)
    needle = (search or '').strip()
    if needle:
        if len(needle) > 100: s.fail('INVALID_SEARCH', '검색어는 100자 이내입니다.')
        text_fields = spec(key).get('search', [])
        matched = Q(id__in=ObjectAttributeIndex.objects.filter(organization=actor.organization, object_key=key, text_value__contains=needle.lower()).values('object_id'))
        for name in text_fields: matched |= Q(**{name + '__icontains': needle})
        query = query.filter(matched)
    # Attributes that may be hidden from this reader must not drive a database filter (it would reveal them).
    hidden = hidden_candidates(actor, key)
    readable = [f for f in base_and_ext if f['key'] not in hidden]
    from .conditions import bind
    condition = bind(definition.condition, actor) if definition.condition else None
    condition_q, exact = translate(actor.organization, key, condition, readable)
    query = query.filter(condition_q)
    order = sort_column(key, definition.sort_key, readable, definition.sort_desc, actor.organization)
    # ROW restrictions are already applied by the object's query (row_filter); only legacy inexact ones need Python.
    legacy_rows = has_row_restrictions(actor, key)
    columns = [dict(key=c, label=available[c]['label'], type=available[c]['type']) for c in definition.columns]
    needs_relations = any('.' in c for c in definition.columns)
    size = definition.page_size
    page = max(1, int(page or 1))

    def row_data(obj):
        data = readable_values(actor, key, obj)
        if needs_relations: data.update(relation_values(actor.organization, key, obj, actor))
        return data

    if exact and order is not None and not legacy_rows:
        total = query.count()
        window = [(obj, row_data(obj)) for obj in query.order_by(order, '-id')[(page - 1) * size: page * size]]
        truncated = False
    else:
        candidates = list(query.order_by('-created_at')[:MAX_LIST_SCAN])
        needs = needs_relations or '.' in definition.sort_key or (bool(definition.condition) and not exact)
        rows = []
        for obj in candidates:
            data = readable_values(actor, key, obj)
            if needs: data.update(relation_values(actor.organization, key, obj, actor))
            if legacy_rows and row_hidden(actor, key, obj): continue
            if condition and not exact and not evaluate(condition, data, list(available.values())): continue
            rows.append((obj, data))
        rows.sort(key=lambda item: _sortable(item[1].get(definition.sort_key)), reverse=definition.sort_desc)
        total = len(rows)
        window = rows[(page - 1) * size: page * size]
        truncated = len(candidates) == MAX_LIST_SCAN
    return dict(columns=columns, total=total, page=page, pages=max(1, -(-total // size)), truncated=truncated,
                database=exact and order is not None and not legacy_rows,
                rows=[dict(id=str(obj.id), url=spec(key)['url'](obj), values=[data.get(c) for c in definition.columns]) for obj, data in window])
