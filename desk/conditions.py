"""Compound conditional expressions (Maximo Conditional Expression Manager equivalent).

An expression is a JSON tree, never code:
  leaf      {"field": "priority", "op": "lte", "value": 2}
            {"field": "due_on", "op": "lt", "value_field": "promised_on"}   (compare two fields)
  and/or    {"all": [expr, ...]} / {"any": [expr, ...]}
  not       {"not": expr}
  reference {"ref": "HIGH_RISK"}   (reusable ConditionDefinition, expanded into a snapshot when validated)
  context   {"field": "requested_by", "op": "eq", "value_context": "ME"}   (person fields; K1, ADR-043)
            ME (eq/ne): the person reading or acting; MY_GROUP_MEMBERS / MY_DEPARTMENT (in/not_in): people
            sharing a work group / the department with that person (the person included).
            bind(expr, person) turns context leaves into plain value leaves before evaluation or translation.
            With no person (escalations, publishing, decision tables, conditional UI) a context leaf never matches.
  days      {"field": "created_at", "op": "days_ago", "value": 3}   (date and date-time fields; ADR-118)
            days_ago: 3 days or more have passed; last_days: within the past 3 days; next_days: within the coming 3 days.
            Read against the moment of reading, so a stored expression never grows old. A date counts calendar days
            (today included), a date-time counts 24 hours.

Limits: depth 6, 100 nodes, reference cycles rejected. The original single-field workflow condition
({field, op, value} with eq/ne/gt/gte/lt/lte/in/empty) is a valid leaf and keeps its exact semantics.
"""
import re
from decimal import Decimal, InvalidOperation
from . import services as s

LEGACY_OPS = {'eq', 'ne', 'gt', 'gte', 'lt', 'lte', 'in', 'empty'}
OPS = LEGACY_OPS | {'not_in', 'not_empty', 'contains', 'starts_with', 'between'}
DAY_OPS = {'days_ago': 'n일 이상 지남', 'last_days': '지난 n일 이내', 'next_days': '앞으로 n일 이내'}
OPS |= set(DAY_OPS)
MAX_DAYS = 3650
COMPARE = {'eq', 'ne', 'gt', 'gte', 'lt', 'lte'}
STRING_OPS = {'contains', 'starts_with'}
NUMERIC = {'integer', 'number', 'decimal'}
TEXTUAL = {'text', 'textarea', 'email', 'phone', 'url', 'uuid', 'date', 'datetime', 'time', 'month', 'year', 'person'}
MAX_DEPTH = 6
MAX_NODES = 100
KEY = re.compile(r'[a-z][a-z0-9_]{0,39}(\.[a-z][a-z0-9_]{0,39})?')  # attribute or relationship.attribute
CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
CONTEXTS = {'ME': ('eq', 'ne'), 'MY_GROUP_MEMBERS': ('in', 'not_in'), 'MY_DEPARTMENT': ('in', 'not_in')}
NEVER = {'any': []}  # a bound context leaf without a person: matches nothing (evaluate and translate alike)


def _field(fields, key):
    if fields is None:
        if not isinstance(key, str) or not KEY.fullmatch(key): s.fail('INVALID_CONDITION', '조건 항목 키를 확인하십시오.')
        return None
    field = next((f for f in fields if f['key'] == key), None)
    if not field: s.fail('INVALID_CONDITION', f'선언되지 않은 항목입니다: {key}')
    return field


def _check_value(field, value, actor):
    if field is None: return
    if field['type'] == 'person':
        if not isinstance(value, str): s.fail('INVALID_CONDITION', field['label'] + ': 사용자 식별자를 입력하십시오.')
        return
    from .process_engine import values_validate
    values_validate([dict(field, required=False)], {field['key']: value}, actor=actor)


def validate(expr, fields, actor, organization=None, _depth=0, _count=None, _refs=()):
    """Return a normalized expression. `fields` None = structure-only check (library without object)."""
    count = _count if _count is not None else [0]
    count[0] += 1
    if count[0] > MAX_NODES: s.fail('CONDITION_TOO_LARGE', f'조건식 노드는 최대 {MAX_NODES}개입니다.')
    if _depth > MAX_DEPTH: s.fail('CONDITION_TOO_DEEP', f'조건식 깊이는 최대 {MAX_DEPTH}단계입니다.')
    if not isinstance(expr, dict) or not expr: s.fail('INVALID_CONDITION', '조건식 객체가 필요합니다.')
    if set(expr) & {'all', 'any'}:
        if len(expr) != 1: s.fail('INVALID_CONDITION', 'all/any는 단독 키로 사용하십시오.')
        name = next(iter(expr)); items = expr[name]
        if not isinstance(items, list) or not 1 <= len(items) <= 20: s.fail('INVALID_CONDITION', 'all/any에는 1~20개의 조건이 필요합니다.')
        return {name: [validate(item, fields, actor, organization, _depth + 1, count, _refs) for item in items]}
    if 'not' in expr:
        if len(expr) != 1: s.fail('INVALID_CONDITION', 'not은 단독 키로 사용하십시오.')
        return {'not': validate(expr['not'], fields, actor, organization, _depth + 1, count, _refs)}
    if 'ref' in expr:
        if set(expr) - {'ref', 'snapshot'}: s.fail('INVALID_CONDITION', '조건식 참조 형식을 확인하십시오.')
        code = expr['ref']
        if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_CONDITION', '참조할 조건식 코드를 확인하십시오.')
        if code in _refs: s.fail('CONDITION_CYCLE', '조건식 참조가 순환합니다: ' + ' → '.join((*_refs, code)))
        from .models import ConditionDefinition
        org = organization or (actor.organization if actor else None)
        definition = ConditionDefinition.objects.filter(organization=org, code=code, active=True).first()
        if not definition: s.fail('INVALID_CONDITION', f'사용 중인 조건식이 없습니다: {code}')
        return {'ref': code, 'snapshot': validate(definition.expression, fields, actor, organization, _depth + 1, count, (*_refs, code))}
    s.check_fields(expr, ['field', 'op', 'value', 'value_field', 'value_context'], ['field', 'op'])
    field = _field(fields, expr['field'])
    op = expr['op']
    if op not in OPS: s.fail('INVALID_CONDITION', '허용된 연산자만 사용하십시오.')
    result = {'field': expr['field'], 'op': op}
    if 'value_context' in expr:
        context = expr['value_context']
        if 'value' in expr or 'value_field' in expr: s.fail('INVALID_CONDITION', '현재 사용자 비교에는 value·value_field를 함께 쓰지 않습니다.')
        if context not in CONTEXTS: s.fail('INVALID_CONDITION', '현재 사용자 비교는 ME, MY_GROUP_MEMBERS, MY_DEPARTMENT 중 하나입니다.')
        if op not in CONTEXTS[context]: s.fail('INVALID_CONDITION', f'{context}에는 {"/".join(CONTEXTS[context])} 연산자만 씁니다.')
        if field is not None and field['type'] != 'person': s.fail('INVALID_CONDITION', '현재 사용자 비교는 사용자 자료형 항목에만 씁니다.')
        result['value_context'] = context
        return result
    if op in ('empty', 'not_empty'):
        if 'value' in expr or 'value_field' in expr: s.fail('INVALID_CONDITION', '빈 값 조건에는 비교 값을 넣지 않습니다.')
        return result
    if 'value_field' in expr:
        if 'value' in expr or op not in COMPARE: s.fail('INVALID_CONDITION', '항목 간 비교는 비교 연산자(eq~lte)와 value_field만 사용합니다.')
        other = _field(fields, expr['value_field'])
        if field and other and field['type'] != other['type'] and not (field['type'] in NUMERIC and other['type'] in NUMERIC):
            s.fail('INVALID_CONDITION', '같은 자료형의 항목끼리만 비교할 수 있습니다.')
        result['value_field'] = expr['value_field']
        return result
    if 'value' not in expr: s.fail('INVALID_CONDITION', '비교 값을 입력하십시오.')
    value = expr['value']
    if op in DAY_OPS:
        if type(value) is not int or not 0 <= value <= MAX_DAYS: s.fail('INVALID_CONDITION', f'날수는 0~{MAX_DAYS} 사이의 정수로 입력하십시오.')
        if field and field['type'] not in ('date', 'datetime'): s.fail('INVALID_CONDITION', '날수 조건은 날짜와 일시 항목에만 사용합니다.')
        if field and field['type'] == 'datetime' and not value and op != 'days_ago': s.fail('INVALID_CONDITION', '일시 항목의 기간은 1일부터 입력하십시오.')
    elif op in ('in', 'not_in'):
        if not isinstance(value, list) or not 1 <= len(value) <= 100: s.fail('INVALID_CONDITION', '목록 조건은 1~100개 값입니다.')
        for item in value: _check_value(field, item, actor)
    elif op == 'between':
        if not isinstance(value, list) or len(value) != 2: s.fail('INVALID_CONDITION', 'between은 [최소, 최대] 두 값입니다.')
        if field and field['type'] not in NUMERIC | {'date', 'datetime', 'time', 'month', 'year'}: s.fail('INVALID_CONDITION', 'between은 숫자·날짜 항목에만 사용합니다.')
        for item in value: _check_value(field, item, actor)
    elif op in STRING_OPS:
        if not isinstance(value, str) or not value or len(value) > 500: s.fail('INVALID_CONDITION', '포함·시작 조건에는 문자열 값을 입력하십시오.')
        if field and field['type'] not in TEXTUAL - {'person'}: s.fail('INVALID_CONDITION', '포함·시작 조건은 문자 항목에만 사용합니다.')
    else:
        _check_value(field, value, actor)
    result['value'] = value
    return result


def _context_people(person, context):
    from .models import Membership, Person
    if context == 'MY_GROUP_MEMBERS':
        groups = Membership.objects.filter(organization=person.organization, person=person).values('group_id')
        ids = set(Membership.objects.filter(organization=person.organization, group_id__in=groups).values_list('person_id', flat=True))
    else:
        ids = set(Person.objects.filter(organization=person.organization, department_id=person.department_id).values_list('id', flat=True)) if person.department_id else set()
    return sorted(str(i) for i in ids | {person.id})


def bind(expr, person):
    """Copy of a validated expression with current-user leaves resolved for `person` (None: they match nothing)."""
    if not isinstance(expr, dict): return expr
    if 'all' in expr or 'any' in expr:
        name = 'all' if 'all' in expr else 'any'
        return {name: [bind(item, person) for item in expr[name]]}
    if 'not' in expr: return {'not': bind(expr['not'], person)}
    if 'ref' in expr: return dict(expr, snapshot=bind(expr.get('snapshot'), person))
    if 'value_context' not in expr: return expr
    if person is None: return dict(NEVER)
    context = expr['value_context']
    value = str(person.id) if context == 'ME' else _context_people(person, context)
    return {'field': expr['field'], 'op': expr['op'], 'value': value}


def has_context(expr):
    if not isinstance(expr, dict): return False
    if 'value_context' in expr: return True
    if 'ref' in expr: return has_context(expr.get('snapshot'))
    if 'not' in expr: return has_context(expr['not'])
    return any(has_context(item) for item in expr.get('all', expr.get('any', [])))


def refs(expr):
    """Codes referenced anywhere in an expression (for impact listings)."""
    if not isinstance(expr, dict): return set()
    found = set()
    if 'ref' in expr: found.add(expr['ref']); found |= refs(expr.get('snapshot'))
    for name in ('all', 'any'):
        for item in expr.get(name, []): found |= refs(item)
    if 'not' in expr: found |= refs(expr['not'])
    return found


def _decimal_field(fields, key):
    return any(f['key'] == key and f['type'] == 'decimal' for f in (fields or []))


def legacy_match(data, spec, fields=None):
    """Exact semantics of the original single-field workflow condition."""
    value = data.get(spec['field']); target = spec.get('value'); op = spec['op']
    if op == 'empty': return value is None or value == ''
    if _decimal_field(fields, spec['field']):
        try:
            value = Decimal(value) if value is not None else None
            target = [Decimal(v) for v in target] if op == 'in' else Decimal(target)
            if value is None or not value.is_finite() or (any(not v.is_finite() for v in target) if op == 'in' else not target.is_finite()): return False
            if op == 'in': return value in target
            return {'eq': lambda: value == target, 'ne': lambda: value != target, 'gt': lambda: value > target, 'gte': lambda: value >= target, 'lt': lambda: value < target, 'lte': lambda: value <= target}[op]()
        except (InvalidOperation, ValueError, TypeError): return False
    if op == 'eq': return type(value) is type(target) and value == target
    if op == 'ne': return type(value) is not type(target) or value != target
    if op == 'in': return value in target
    if type(value) not in (int, float) or type(target) not in (int, float): return False
    return {'gt': lambda: value > target, 'gte': lambda: value >= target, 'lt': lambda: value < target, 'lte': lambda: value <= target}[op]()


def _ordered(value, decimal=False):
    """A comparable form: Decimal for numbers, aware datetime for ISO date-times, else the ISO string."""
    if value is None or value == '' or isinstance(value, bool): return None
    if decimal or isinstance(value, (int, float)):
        try:
            number = Decimal(str(value))
            return number if number.is_finite() else None
        except InvalidOperation: return None
    if isinstance(value, str):
        if 'T' in value:
            from datetime import datetime
            try:
                parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
                return parsed if parsed.tzinfo else None
            except ValueError: return None
        return value
    return None


def _compare(op, left, right):
    if left is None or right is None or type(left) is not type(right): return op == 'ne' and not (left is None and right is None)
    return {'eq': left == right, 'ne': left != right, 'gt': left > right, 'gte': left >= right, 'lt': left < right, 'lte': left <= right}[op]


def day_bounds(op, days, date_only):
    """(from, to) of a day condition right now, both included; None is an open end."""
    from datetime import timedelta
    from django.utils import timezone
    now, span = timezone.localdate() if date_only else timezone.now(), timedelta(days=days)
    return {'days_ago': (None, now - span), 'last_days': (now - span, now), 'next_days': (now, now + span)}[op]


def _in_days(value, op, days):
    from datetime import date
    if not isinstance(value, str) or not value: return False
    if 'T' in value: moment = _ordered(value)
    else:
        try: moment = date.fromisoformat(value)
        except ValueError: return False
    if moment is None: return False
    low, high = day_bounds(op, days, 'T' not in value)
    return (low is None or low <= moment) and moment <= high


def evaluate(expr, data, fields=None):
    """Evaluate a validated expression against a value mapping. Unknown or missing values never match."""
    if 'all' in expr: return all(evaluate(item, data, fields) for item in expr['all'])
    if 'any' in expr: return any(evaluate(item, data, fields) for item in expr['any'])
    if 'not' in expr: return not evaluate(expr['not'], data, fields)
    if 'ref' in expr: return evaluate(expr['snapshot'], data, fields)
    if 'value_context' in expr: return False  # not bound to a person: never matches
    op = expr['op']
    if 'value_field' in expr:
        decimal = _decimal_field(fields, expr['field']) or _decimal_field(fields, expr['value_field'])
        return _compare(op, _ordered(data.get(expr['field']), decimal), _ordered(data.get(expr['value_field']), decimal))
    if op in LEGACY_OPS: return legacy_match(data, expr, fields)
    value = data.get(expr['field'])
    if op in DAY_OPS: return _in_days(value, op, expr['value'])
    if op == 'not_empty': return not (value is None or value == '')
    if op == 'not_in': return not legacy_match(data, dict(expr, op='in'), fields)
    if op in STRING_OPS:
        if not isinstance(value, str): return False
        left, right = value.casefold(), expr['value'].casefold()
        return right in left if op == 'contains' else left.startswith(right)
    if op == 'between':
        decimal = _decimal_field(fields, expr['field'])
        current = _ordered(value, decimal); low, high = (_ordered(v, decimal) for v in expr['value'])
        if current is None or low is None or high is None or not type(current) is type(low) is type(high): return False
        return low <= current <= high
    return False


def visible_flags(field, data, fields):
    """Conditional UI for one screen field: (visible, read_only, required) under current values."""
    visible = evaluate(field['visible_when'], data, fields) if field.get('visible_when') else True
    read_only = evaluate(field['readonly_when'], data, fields) if field.get('readonly_when') else False
    required = bool(field.get('required')) or (evaluate(field['required_when'], data, fields) if field.get('required_when') else False)
    return visible, read_only, required and visible


UI_KEYS = ('visible_when', 'readonly_when', 'required_when')


def validate_ui(fields, actor):
    """Second pass over declared screen fields: conditional UI expressions may reference any declared field."""
    plain = [{k: v for k, v in f.items() if k not in UI_KEYS} for f in fields]
    result = []
    for field in fields:
        item = dict(field)
        for name in UI_KEYS:
            if name in field: item[name] = validate(field[name], plain, actor)
        result.append(item)
    return result


# ---- library commands ----

def authorize(actor, operation, target):
    from .permissions import require
    if operation != 'cond_save': s.fail('INVALID_OPERATION', '지원하지 않는 조건식 작업입니다.')
    require(actor, 'config.manage')


def mutate(actor, operation, data, request_id, target):
    from .models import ConditionDefinition
    s.check_fields(data, ['code', 'name', 'description', 'object_key', 'expression', 'active', 'expected_version', 'reason'],
                   ['code', 'name', 'expression', 'active', 'expected_version', 'reason'])
    code = data['code']
    if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_CODE', '조건식 코드는 대문자 영문·숫자·밑줄입니다.')
    row = ConditionDefinition.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    expected = data['expected_version']
    s.current(expected, row, '조건식이 변경되었습니다. 다시 확인하십시오.')
    object_key = data.get('object_key') or ''
    if row and row.object_key != object_key: s.fail('IMMUTABLE_OBJECT', '조건식의 대상 객체는 변경할 수 없습니다.')
    fields = None
    if object_key:
        from .objects import fields as object_fields, spec as object_spec
        object_spec(object_key, actor.organization)
        fields = object_fields(actor.organization, object_key, relations=True)
    if type(data['active']) is not bool: s.fail('INVALID_CONDITION', '사용 여부를 확인하십시오.')
    expression = validate(data['expression'], fields, actor, _refs=(code,))
    before = dict(expression=row.expression, active=row.active) if row else {}
    row = row or ConditionDefinition(organization=actor.organization, code=code, object_key=object_key, row_version=0, updated_by=actor)
    row.name = s.text(data, 'name', 200); row.description = s.text(data, 'description', 1000, False)
    row.expression = data['expression']; row.active = data['active']; row.updated_by = actor; row.row_version += 1; row.save()
    s.record(actor, row, 'CONDITION_SAVED', request_id, before=before, after=dict(code=code, object_key=object_key, expression=row.expression, active=row.active, reason=s.text(data, 'reason', 500)))
    return {'id': str(row.id), 'code': row.code, 'version': row.row_version, 'normalized': expression}, 200


def usages(organization, code):
    """Where a library condition is referenced: workflow drafts and published versions, screens and escalations."""
    from .models import ProcessDefinition, ConditionDefinition
    import json
    marker = json.dumps({'ref': code})[1:-1]
    found = []
    for definition in ProcessDefinition.objects.filter(organization=organization):
        if marker in json.dumps(definition.draft) or (definition.published_id and marker in json.dumps(definition.published.graph)):
            found.append(dict(kind=definition.kind, code=definition.code, name=definition.name))
    for other in ConditionDefinition.objects.filter(organization=organization).exclude(code=code):
        if code in refs(other.expression): found.append(dict(kind='CONDITION', code=other.code, name=other.name))
    try:
        from .models import Escalation
        for item in Escalation.objects.filter(organization=organization):
            if marker in json.dumps(item.definition): found.append(dict(kind='ESCALATION', code=item.code, name=item.name))
    except ImportError:
        pass
    return found
