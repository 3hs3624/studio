"""Signature options and conditional data restrictions for fixed business objects (no code).

Both only narrow what the existing business authorization already allows:
- A signature option (object + option such as STATUS:RESOLVE, EDIT_ATTRIBUTES, START_WORKFLOW,
  ACTION:<code>) lists the roles that may run that operation, optionally only while a condition on
  the object holds. With no option configured nothing changes.
- A data restriction hides an attribute (HIDDEN), makes it read-only (READONLY) or hides whole
  objects (ROW) for people holding any of its roles (no roles = everyone), while its condition holds.
"""
import re
from . import services as s
from .access_cache import read_cached
from .access_graph import role_rows
from .models import ObjectSignature, DataRestriction

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
KINDS = {'HIDDEN': '속성 숨김', 'READONLY': '속성 읽기 전용', 'ROW': '객체 숨김'}
FIXED_OPTIONS = {'EDIT_ATTRIBUTES': '추가 정보 저장', 'START_WORKFLOW': '워크플로우 수동 시작'}


def role_keys(person):
    return {row['key'] for row in role_rows(person)}


def options(organization, key):
    """Signature options available on an object: fixed ones, status actions and invocable actions."""
    from .object_actions import status_actions
    from .models import ActionDefinition
    result = dict(FIXED_OPTIONS)
    result.update({'STATUS:' + a: '상태 변경 · ' + a for a in status_actions(key)})
    from .objects import is_custom
    if is_custom(key):
        from .statemachine import custom_rows
        result.update({'STATUS:' + r.action: '상태 변경 · ' + (r.label_override or r.label) for r in custom_rows(organization, key)})
    result.update({'ACTION:' + a.code: '액션 · ' + a.name for a in ActionDefinition.objects.filter(organization=organization, object_key=key, invocable=True)})
    return result


def _holds(condition, organization, key, obj, data=None, person=None):
    """Condition of a signature option, data restriction or transition for `obj`; current-user leaves bind to `person`."""
    if not condition: return True
    from .conditions import evaluate, bind
    from .objects import values, fields
    return evaluate(bind(condition, person), data if data is not None else values(organization, key, obj), fields(organization, key))


def signature_allows(person, key, option, obj, data=None):
    row = ObjectSignature.objects.filter(organization=person.organization, object_key=key, option=option, active=True).first()
    if not row: return True
    if row.roles and not (set(row.roles) & role_keys(person)): return False
    return _holds(row.condition, person.organization, key, obj, data, person)


def require_signature(person, key, option, obj):
    if not signature_allows(person, key, option, obj):
        s.fail('SIGNATURE_REQUIRED', '이 작업에 대한 서명 옵션 권한이 없습니다.', 403)


def command_signature(person, operation, data, target):
    """Apply status signature options to the existing business commands (buttons and APIs)."""
    from .object_actions import command_option
    entry = command_option(operation, data)
    if not entry or not target: return
    key, option = entry
    if not ObjectSignature.objects.filter(organization=person.organization, object_key=key, option=option, active=True).exists(): return
    from .objects import queryset
    obj = queryset(person.organization, key).filter(id=target).first()
    if obj: require_signature(person, key, option, obj)


@read_cached('data_restrictions')
def _restrictions(organization, key):
    return list(DataRestriction.objects.filter(organization=organization, object_key=key, active=True))


def _applicable(person, key, kinds):
    roles = role_keys(person)
    return [r for r in _restrictions(person.organization, key) if r.kind in kinds and (not r.roles or set(r.roles) & roles)]


def restricted_attributes(person, key, obj, data=None):
    """(hidden, read_only) attribute keys for this reader of this object."""
    hidden, locked = set(), set()
    rows = _applicable(person, key, ['HIDDEN', 'READONLY'])
    if not rows: return hidden, locked
    from .objects import values
    data = data if data is not None else values(person.organization, key, obj)
    for row in rows:
        if _holds(row.condition, person.organization, key, obj, data, person):
            (hidden if row.kind == 'HIDDEN' else locked).add(row.attribute)
    return hidden, locked


def row_hidden(person, key, obj, data=None):
    rows = _applicable(person, key, ['ROW'])
    if not rows: return False
    from .objects import values
    data = data if data is not None else values(person.organization, key, obj)
    return any(_holds(row.condition, person.organization, key, obj, data, person) for row in rows)


def has_row_restrictions(person, key):
    return bool(_applicable(person, key, ['ROW']))


def row_filter(person, key, queryset):
    """Apply ROW restrictions to a queryset of `key` objects, so native lists, detail lookups, APIs and
    designed lists hide the same objects. ROW conditions are required to translate exactly (validated
    when saved); a legacy inexact condition is left to the per-object check in objects.visible()."""
    if key == 'INCIDENT':
        from .secret_incidents import hidden  # security incidents, for their group and requester only (ADR-073)
        queryset = queryset.exclude(hidden(person))
    rows = _applicable(person, key, ['ROW'])
    if not rows: return queryset
    from .condition_query import translate
    from .objects import fields
    available = fields(person.organization, key)
    for row in rows:
        if not row.condition: return queryset.none()
        from .conditions import bind
        q, exact = translate(person.organization, key, bind(row.condition, person), available)
        if exact: queryset = queryset.exclude(q)
    return queryset


def hidden_candidates(person, key):
    """Attribute keys that may be hidden from this reader for some object (business rule or HIDDEN restriction)."""
    from .objects import spec
    result = set()
    restricted = spec(key).get('restricted')
    if restricted and not restricted[1](person): result |= set(restricted[0])
    result |= {r.attribute for r in _applicable(person, key, ['HIDDEN'])}
    return result


# ---- configuration commands ----

def _version(row, data):
    expected = data.get('expected_version')
    if type(expected) is not int or expected != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '구성이 변경되었습니다. 다시 확인하십시오.', 409)


def _roles(actor, raw):
    from .organization_management import role_object
    if not isinstance(raw, list) or len(raw) > 50 or any(not isinstance(v, str) for v in raw) or len(set(raw)) != len(raw):
        s.fail('INVALID_ROLES', '역할 목록을 확인하십시오.')
    for value in raw: role_object(actor, value)
    return raw


def _condition(actor, key, raw):
    if raw in (None, {}): return None
    from .conditions import validate
    from .objects import fields
    return validate(raw, fields(actor.organization, key), actor)


def save_signature(actor, key, data, request_id):
    s.check_fields(data, ['option', 'roles', 'condition', 'active', 'expected_version', 'reason'], ['option', 'roles', 'active', 'expected_version', 'reason'])
    option = data['option']
    if not isinstance(option, str) or option not in options(actor.organization, key): s.fail('INVALID_OPTION', '이 객체에서 지원하는 서명 옵션을 선택하십시오.')
    if type(data['active']) is not bool: s.fail('INVALID_OPTION', '사용 여부를 확인하십시오.')
    row = ObjectSignature.objects.select_for_update().filter(organization=actor.organization, object_key=key, option=option).first()
    _version(row, data)
    roles = _roles(actor, data['roles']); condition = _condition(actor, key, data.get('condition'))
    if not roles and not condition and data['active']: s.fail('INVALID_OPTION', '역할 또는 조건 중 하나 이상을 지정하십시오.')
    reason = s.text(data, 'reason', 500)
    before = dict(roles=row.roles, condition=row.condition, active=row.active) if row else {}
    row = row or ObjectSignature(organization=actor.organization, object_key=key, option=option, row_version=0, updated_by=actor)
    row.roles = roles; row.condition = condition; row.active = data['active']; row.reason = reason; row.updated_by = actor; row.row_version += 1; row.save()
    s.record(actor, row, 'OBJECT_SIGNATURE_SAVED', request_id, before=before, after=dict(object_key=key, option=option, roles=roles, condition=condition, active=row.active, reason=reason))
    return {'id': str(row.id), 'version': row.row_version}, 200


def save_restriction(actor, key, data, request_id):
    from .objects import fields
    s.check_fields(data, ['code', 'kind', 'attribute', 'roles', 'condition', 'active', 'expected_version', 'reason'], ['code', 'kind', 'roles', 'active', 'expected_version', 'reason'])
    code = data['code']
    if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_CODE', '코드는 대문자 영문·숫자·밑줄입니다.')
    row = DataRestriction.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    _version(row, data)
    if row and row.object_key != key: s.fail('IMMUTABLE_OBJECT', '대상 객체는 변경할 수 없습니다.')
    kind = data['kind']
    if kind not in KINDS: s.fail('INVALID_RESTRICTION', '숨김·읽기 전용·객체 숨김 중에서 선택하십시오.')
    attribute = data.get('attribute') or ''
    if kind == 'ROW':
        if attribute: s.fail('INVALID_RESTRICTION', '객체 숨김에는 속성을 지정하지 않습니다.')
    else:
        known = {f['key']: f for f in fields(actor.organization, key)}
        if attribute not in known: s.fail('INVALID_RESTRICTION', '대상 객체의 속성을 선택하십시오.')
        if kind == 'READONLY' and known[attribute].get('base'): s.fail('INVALID_RESTRICTION', '기본 속성은 이미 읽기 전용입니다.')
    if type(data['active']) is not bool: s.fail('INVALID_RESTRICTION', '사용 여부를 확인하십시오.')
    roles = _roles(actor, data['roles']); condition = _condition(actor, key, data.get('condition'))
    if kind == 'ROW' and not roles and not condition: s.fail('INVALID_RESTRICTION', '모든 사용자에게서 모든 객체를 숨길 수는 없습니다. 역할이나 조건을 지정하십시오.')
    if kind == 'ROW' and condition:
        from .condition_query import translate
        if not translate(actor.organization, key, condition, fields(actor.organization, key))[1]:
            s.fail('INVALID_RESTRICTION', '객체 숨김 조건은 목록·상세·API 전체에 같은 결과로 적용되도록 데이터베이스 조건으로 바꿀 수 있어야 합니다. '
                   '관계 속성, 속성 간 비교, 일시 비교, 확장 속성 문구 검색은 사용할 수 없습니다.')
    reason = s.text(data, 'reason', 500)
    before = dict(kind=row.kind, attribute=row.attribute, roles=row.roles, condition=row.condition, active=row.active) if row else {}
    row = row or DataRestriction(organization=actor.organization, code=code, object_key=key, row_version=0, updated_by=actor)
    row.kind = kind; row.attribute = attribute; row.roles = roles; row.condition = condition; row.active = data['active']
    row.reason = reason; row.updated_by = actor; row.row_version += 1; row.save()
    s.record(actor, row, 'DATA_RESTRICTION_SAVED', request_id, before=before, after=dict(object_key=key, code=code, kind=kind, attribute=attribute, roles=roles, condition=condition, active=row.active, reason=reason))
    return {'id': str(row.id), 'code': code, 'version': row.row_version}, 200
