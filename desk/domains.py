"""Operator domains: NUMERIC values and ranges, TABLE (records of an object) with CROSSOVER (engine R4, ADR-059).

Maximo's Database Configuration offers ALN, NUMERIC, SYNONYM, TABLE and CROSSOVER domains. ALN (common code
groups) and SYNONYM (status values) already exist as catalog domains; this module adds operator-defined ones:

- NUMERIC: ``{"values": [{"value": "10", "label": "10 GB"}], "ranges": [{"min": "0", "max": "100", "step": "0.5"}]}``.
  A value is valid when it equals a listed value or lies in a range (on the step grid counted from min).
- TABLE: ``{"object": "ASSET", "value_attribute": "asset_no", "label_attribute": "name", "condition": {...},
  "crossover": [{"source": "location", "target": "x_location"}]}``. A value is valid when a record of the object,
  readable by the person entering it and matching the condition, has that value. With ``crossover`` the domain
  also acts as Maximo's CROSSOVER domain: after a valid value is entered, the listed source attributes of the
  matching record are copied into target attributes of the record being edited (unless the same request sets them).

An attribute is bound with the option ``domain`` (extension attributes of system objects, fields of custom objects).
The same check runs for the screen, the API, actions and imports because they all store values through
``objects.validate_value`` / ``entity_service.validate_values``. A stopped domain no longer restricts values.
"""
import re
from decimal import Decimal, InvalidOperation

from . import services as s

TYPES = ('NUMERIC', 'TABLE')
CODE = re.compile(r'^[A-Z][A-Z0-9_]{1,39}$')
NUMERIC_TYPES = {'integer', 'number', 'decimal'}
TABLE_TYPES = {'text'}
MAX_VALUES = 200
MAX_RANGES = 10
MAX_CROSSOVER = 10
MAX_OPTIONS = 200


def _decimal(raw, what):
    if isinstance(raw, bool) or not isinstance(raw, (str, int)) or len(str(raw)) > 40: s.fail('INVALID_DOMAIN', f'{what}: 숫자를 문자열로 입력하십시오.')
    try: value = Decimal(str(raw))
    except InvalidOperation: s.fail('INVALID_DOMAIN', f'{what}: 숫자를 문자열로 입력하십시오.')
    if not value.is_finite(): s.fail('INVALID_DOMAIN', f'{what}: 유한한 숫자여야 합니다.')
    return value


def _text(value):
    return format(value.normalize(), 'f')


def _numeric(definition):
    s.check_fields(definition, ['values', 'ranges'])
    values, ranges = definition.get('values', []), definition.get('ranges', [])
    if not isinstance(values, list) or not isinstance(ranges, list) or len(values) > MAX_VALUES or len(ranges) > MAX_RANGES or not (values or ranges):
        s.fail('INVALID_DOMAIN', f'숫자 도메인은 값 목록(최대 {MAX_VALUES}개)이나 범위(최대 {MAX_RANGES}개)를 하나 이상 가집니다.')
    out_values, seen = [], set()
    for item in values:
        if not isinstance(item, dict): s.fail('INVALID_DOMAIN', '값은 {"value", "label"} 형태입니다.')
        s.check_fields(item, ['value', 'label'], ['value'])
        number = _decimal(item['value'], '값')
        if number in seen: s.fail('INVALID_DOMAIN', '값이 중복되었습니다.')
        seen.add(number)
        label = item.get('label', '')
        if not isinstance(label, str) or len(label.strip()) > 100: s.fail('INVALID_DOMAIN', '값 이름은 100자 이내입니다.')
        out_values.append(dict(value=_text(number), label=label.strip() or _text(number)))
    out_ranges = []
    for item in ranges:
        if not isinstance(item, dict): s.fail('INVALID_DOMAIN', '범위는 {"min", "max", "step"} 형태입니다.')
        s.check_fields(item, ['min', 'max', 'step'], ['min', 'max'])
        low, high = _decimal(item['min'], '최솟값'), _decimal(item['max'], '최댓값')
        if low > high: s.fail('INVALID_DOMAIN', '범위의 최솟값은 최댓값보다 클 수 없습니다.')
        row = dict(min=_text(low), max=_text(high))
        if 'step' in item:
            step = _decimal(item['step'], '간격')
            if step <= 0: s.fail('INVALID_DOMAIN', '범위 간격은 0보다 커야 합니다.')
            row['step'] = _text(step)
        out_ranges.append(row)
    result = {}
    if out_values: result['values'] = out_values
    if out_ranges: result['ranges'] = out_ranges
    return result


def _table(actor, definition):
    from .objects import fields
    from .object_security import _condition
    s.check_fields(definition, ['object', 'value_attribute', 'label_attribute', 'condition', 'crossover'], ['object', 'value_attribute'])
    target = definition['object']
    if not isinstance(target, str): s.fail('INVALID_DOMAIN', '대상 객체를 선택하십시오.')
    try: target_fields = {f['key']: f for f in fields(actor.organization, target)}
    except s.BusinessError: s.fail('INVALID_DOMAIN', '대상 객체를 찾을 수 없습니다.')
    value_attribute = definition['value_attribute']
    if value_attribute not in target_fields or target_fields[value_attribute].get('type') not in ('text', 'uuid', 'email', 'phone'):
        s.fail('INVALID_DOMAIN', '값 속성은 대상 객체의 문자 속성이어야 합니다.')
    result = dict(object=target, value_attribute=value_attribute)
    label = definition.get('label_attribute')
    if label not in (None, ''):
        if label not in target_fields: s.fail('INVALID_DOMAIN', '표시 속성은 대상 객체의 속성이어야 합니다.')
        result['label_attribute'] = label
    condition = _condition(actor, target, definition.get('condition'))
    if condition: result['condition'] = condition
    crossover = definition.get('crossover', [])
    if not isinstance(crossover, list) or len(crossover) > MAX_CROSSOVER: s.fail('INVALID_DOMAIN', f'교차 복사(CROSSOVER)는 최대 {MAX_CROSSOVER}개입니다.')
    targets, rows = set(), []
    for item in crossover:
        if not isinstance(item, dict): s.fail('INVALID_DOMAIN', '교차 복사는 {"source", "target"} 형태입니다.')
        s.check_fields(item, ['source', 'target'], ['source', 'target'])
        if item['source'] not in target_fields: s.fail('INVALID_DOMAIN', f"교차 복사 원본 '{item['source']}'은(는) 대상 객체 속성이 아닙니다.")
        if not isinstance(item['target'], str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', item['target']) or item['target'] in targets:
            s.fail('INVALID_DOMAIN', '교차 복사 대상 속성 키를 중복 없이 입력하십시오.')
        targets.add(item['target']); rows.append(dict(source=item['source'], target=item['target']))
    if rows: result['crossover'] = rows
    return result


def validate_definition(actor, kind, definition):
    if not isinstance(definition, dict): s.fail('INVALID_DOMAIN', '도메인 정의는 객체(JSON)입니다.')
    return _numeric(definition) if kind == 'NUMERIC' else _table(actor, definition)


# ---- binding (attribute option "domain") ----

def get(organization, code, active_only=True):
    from .models import MetaDomain
    qs = MetaDomain.objects.filter(organization=organization, code=code, type__in=TYPES, system=False)
    if active_only: qs = qs.filter(active=True)
    return qs.first()


def check_binding(actor, object_key, attribute_key, field_type, code, sibling_keys, default=None):
    """Validate binding attribute `attribute_key` (type `field_type`) of `object_key` to domain `code`."""
    domain = get(actor.organization, code) if isinstance(code, str) else None
    if domain is None: s.fail('INVALID_DOMAIN', '사용 중인 숫자(NUMERIC)·테이블(TABLE) 도메인을 선택하십시오.')
    if domain.type == 'NUMERIC' and field_type not in NUMERIC_TYPES: s.fail('INVALID_DOMAIN', '숫자 도메인은 정수·숫자·고정소수 속성에 연결합니다.')
    if domain.type == 'TABLE':
        if field_type not in TABLE_TYPES: s.fail('INVALID_DOMAIN', '테이블 도메인은 문자 속성에 연결합니다.')
        if default not in (None, ''): s.fail('INVALID_DOMAIN', '테이블 도메인 속성에는 기본값을 둘 수 없습니다.')
        for item in (domain.definition or {}).get('crossover', []):
            if item['target'] == attribute_key or item['target'] not in sibling_keys:
                s.fail('INVALID_DOMAIN', f"교차 복사 대상 '{item['target']}'은(는) {object_key}의 다른 사용자 속성이어야 합니다.")
    if domain.type == 'NUMERIC' and default not in (None, ''): numeric_allows(domain.definition or {}, default, '기본값')
    return domain.code


def numeric_allows(definition, value, label):
    try: number = Decimal(str(value))
    except InvalidOperation: s.fail('INVALID_DOMAIN', f'{label}: 숫자 도메인 값이 아닙니다.')
    if any(Decimal(v['value']) == number for v in definition.get('values', [])): return
    for r in definition.get('ranges', []):
        low, high = Decimal(r['min']), Decimal(r['max'])
        if low <= number <= high and ('step' not in r or (number - low) % Decimal(r['step']) == 0): return
    s.fail('INVALID_DOMAIN', f'{label}: 도메인에 허용된 값이나 범위가 아닙니다.')


def _lookup(person, definition, value):
    """(record, values) of the readable target record carrying `value`, else None."""
    from .objects import spec, fields, values as values_of
    from .conditions import bind, evaluate
    from .condition_query import translate
    target = definition['object']
    target_fields = fields(person.organization, target)
    expr = {'all': [{'field': definition['value_attribute'], 'op': 'eq', 'value': value}] + ([definition['condition']] if definition.get('condition') else [])}
    bound = bind(expr, person)
    q, _ = translate(person.organization, target, bound, target_fields)
    for row in spec(target)['query'](person).filter(q)[:50]:
        data = values_of(person.organization, target, row)
        if evaluate(bound, data, target_fields): return row, data
    return None


def check(person, field, value):
    """Raise INVALID_DOMAIN unless `value` (already type-checked) is allowed by the field's domain."""
    code = field.get('domain')
    if not code or value is None: return None
    domain = get(person.organization, code)
    if domain is None: return None
    definition = domain.definition or {}
    if domain.type == 'NUMERIC':
        numeric_allows(definition, value, field.get('label', '값'))
        return None
    found = _lookup(person, definition, value)
    if found is None: s.fail('INVALID_DOMAIN', f"{field.get('label', '값')}: {domain.name} 도메인에 없는 값입니다.")
    return found


def crossover(person, field, value, writable):
    """{target: value} copied from the TABLE domain record selected by `value` (Maximo CROSSOVER)."""
    code = field.get('domain')
    if not code or value in (None, ''): return {}
    domain = get(person.organization, code)
    if domain is None or domain.type != 'TABLE' or not (domain.definition or {}).get('crossover'): return {}
    found = _lookup(person, domain.definition, value)
    if found is None: return {}
    from .objects import hidden_keys
    row, data = found
    hidden = hidden_keys(person, domain.definition['object'], row)
    return {item['target']: data.get(item['source']) for item in domain.definition['crossover']
            if item['target'] in writable and item['source'] not in hidden}


def options(person, field):
    """Select options [{code, label}] for a bound field, or None when the field takes free input."""
    code = field.get('domain')
    if not code or person is None: return None
    domain = get(person.organization, code)
    if domain is None: return None
    definition = domain.definition or {}
    if domain.type == 'NUMERIC':
        if definition.get('ranges'): return None
        return [dict(code=v['value'] if field.get('type') == 'decimal' else _number(v['value'], field), label=v['label']) for v in definition.get('values', [])]
    from .objects import spec, fields, values as values_of, hidden_keys
    from .conditions import bind, evaluate
    from .condition_query import translate
    target = definition['object']
    target_fields = fields(person.organization, target)
    bound = bind(definition['condition'], person) if definition.get('condition') else None
    q, _ = translate(person.organization, target, bound, target_fields)
    result, seen = [], set()
    for row in spec(target)['query'](person).filter(q)[:MAX_OPTIONS * 3]:
        data = values_of(person.organization, target, row)
        if bound and not evaluate(bound, data, target_fields): continue
        value = data.get(definition['value_attribute'])
        if value in (None, '') or value in seen: continue
        seen.add(value)
        label_key = definition.get('label_attribute')
        label = data.get(label_key) if label_key and label_key not in hidden_keys(person, target, row) else None
        result.append(dict(code=str(value), label=f'{value} · {label}' if label not in (None, '') else str(value)))
        if len(result) >= MAX_OPTIONS: break
    return result


def _number(text, field):
    value = Decimal(text)
    return str(int(value)) if field.get('type') == 'integer' and value == value.to_integral() else text


# ---- command meta_domain ----

def data(domain):
    return dict(code=domain.code, name=domain.name, type=domain.type, active=domain.active, definition=domain.definition or {},
                version=domain.row_version, system=domain.system)


def save(actor, code, payload, request_id):
    from .models import MetaDomain
    from .metadata import ensure
    ensure(actor.organization)
    s.check_fields(payload, ['name', 'type', 'definition', 'active', 'expected_version', 'reason'], ['name', 'type', 'definition', 'active', 'expected_version', 'reason'])
    if not isinstance(code, str) or not CODE.match(code) or code.startswith('CC_'): s.fail('INVALID_DOMAIN', '도메인 코드는 영문 대문자로 시작하는 2~40자(대문자·숫자·_)이며 CC_로 시작할 수 없습니다.')
    row = MetaDomain.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    if row and (row.system or row.type not in TYPES): s.fail('SYSTEM_DOMAIN', '시스템·공통코드 도메인은 여기서 바꿀 수 없습니다.', 409)
    expected = payload['expected_version']
    if type(expected) is not int or expected != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.', 409)
    kind = payload['type']
    if kind not in TYPES: s.fail('INVALID_DOMAIN', '도메인 유형은 NUMERIC 또는 TABLE입니다.')
    if row and row.type != kind: s.fail('IMMUTABLE_TYPE', '도메인 유형은 바꿀 수 없습니다.')
    name = payload['name']
    if not isinstance(name, str) or not 0 < len(name.strip()) <= 200: s.fail('INVALID_DOMAIN', '이름은 1~200자입니다.')
    if type(payload['active']) is not bool: s.fail('INVALID_DOMAIN', '사용 여부를 확인하십시오.')
    definition = validate_definition(actor, kind, payload['definition'])
    reason = s.text(payload, 'reason', 500)
    if row and kind == 'TABLE':
        from .models import ObjectAttribute
        from .objects import attributes
        for attribute in ObjectAttribute.objects.filter(organization=actor.organization, options__domain=code, active=True):
            siblings = {a.key for a in attributes(actor.organization, attribute.object_key)}
            for item in definition.get('crossover', []):
                if item['target'] == attribute.key or item['target'] not in siblings:
                    s.fail('DOMAIN_IN_USE', f"{attribute.object_key}.{attribute.key}이(가) 쓰는 도메인입니다. 교차 복사 대상 '{item['target']}'이(가) 그 객체에 없습니다.", 409)
    before = data(row) if row else {}
    if row is None: row = MetaDomain(organization=actor.organization, code=code, type=kind, system=False, row_version=0)
    row.name, row.active, row.definition = name.strip(), payload['active'], definition
    row.row_version += 1
    row.save()
    s.record(actor, row, 'DOMAIN_SAVED', request_id, before=before, after=dict(data(row), reason=reason))
    return data(row), 200
