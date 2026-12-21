"""Detail statuses of SYSTEM objects: user synonyms of internal statuses (engine R3, ADR-057).

Maximo lets an operator add synonym values to a status domain; business rules keep working on the
internal value. Studio's system objects keep their internal status column (with its DB CHECK constraint
and every business rule written against it). A synonym is a MetaDomainValue of the object's status domain
with system=False, mapped to one internal value:

    INCIDENT PENDING (대기) -> WAIT_CUSTOMER (고객 대기), WAIT_VENDOR (공급사 대기)

A record's current synonym is kept beside the record (RecordStatusDetail). It counts only while the
record's internal status still equals the synonym's internal value, so a business command that moves the
record on (or a path that does not know about synonyms) can never leave a wrong detail status behind.

Ways to set it:
- with a business status action: the action dialog offers the synonyms of the action's target status
  (input `status_detail`); services.execute removes it from the command data and applies it after the
  command succeeded, in the same transaction;
- with a detail transition: operator-defined MetaStatusTransition rows (system=False) on a system object
  that move between values of the same internal status (e.g. WAIT_CUSTOMER -> WAIT_VENDOR), with the usual
  roles, condition and signature option; run through obj_transition.

The value is exposed as the read-only base attribute `status_detail` (conditions, lists, templates).
"""
import re
import uuid

from . import services as s

CODE = re.compile(r'^[A-Z][A-Z0-9_]{1,39}$')
FIELD = 'status_detail'


def keys():
    from .metadata import STATUS_DOMAINS
    return set(STATUS_DOMAINS)


def domain(organization, key):
    from .models import MetaAttribute
    attr = MetaAttribute.objects.filter(organization=organization, object__key=key, key='status', domain__type='SYNONYM').select_related('domain').first()
    return attr.domain if attr else None


def internal_values(organization, key):
    d = domain(organization, key)
    if not d: return []
    return list(d.values.filter(system=True, active=True).values_list('value', flat=True))


def synonyms(organization, key, internal=None, active=True):
    from .models import MetaDomainValue
    d = domain(organization, key)
    if not d: return []
    rows = MetaDomainValue.objects.filter(domain=d, system=False)
    if active: rows = rows.filter(active=True)
    if internal is not None: rows = rows.filter(internal_value=internal)
    return list(rows.order_by('position', 'value'))


def options(organization, key, internal):
    return [dict(value=v.value, label=v.label) for v in synonyms(organization, key, internal)]


def _status(obj):
    return getattr(obj, 'status', None)


def value_of(key, obj):
    """The record's synonym while it still applies to the record's internal status, else None."""
    from .models import RecordStatusDetail, MetaDomainValue
    row = RecordStatusDetail.objects.filter(organization_id=obj.organization_id, object_key=key, object_id=obj.id).first()
    if not row or row.internal_value != _status(obj): return None
    if not MetaDomainValue.objects.filter(organization_id=obj.organization_id, domain__code=_domain_code(key), value=row.value, system=False, active=True).exists():
        return None
    return row.value


def _domain_code(key):
    from .metadata import STATUS_DOMAINS
    return STATUS_DOMAINS[key][0]


def effective(key, obj):
    """The status the screens and detail transitions see: the synonym if one applies, else the internal status."""
    return value_of(key, obj) or _status(obj)


def set_detail(person, key, obj, value, request_id=None, source='ACTION'):
    """Set (or clear with '' / None / the internal value) the record's synonym; it must map to the current status."""
    from .models import RecordStatusDetail
    internal = _status(obj)
    before = value_of(key, obj)
    if value in (None, '', internal):
        value = None
    else:
        if not isinstance(value, str): s.fail('INVALID_STATUS_DETAIL', '세부 상태를 확인하십시오.')
        match = next((v for v in synonyms(person.organization, key, internal) if v.value == value), None)
        if not match: s.fail('INVALID_STATUS_DETAIL', '현재 상태에 속하지 않는 세부 상태입니다.', 422)
    if before == value: return before
    row = RecordStatusDetail.objects.select_for_update().filter(organization=person.organization, object_key=key, object_id=obj.id).first()
    if value is None:
        if row: row.delete()
    elif row:
        row.value, row.internal_value, row.updated_by = value, internal, person
        row.row_version += 1; row.save()
    else:
        row = RecordStatusDetail.objects.create(organization=person.organization, object_key=key, object_id=obj.id, value=value, internal_value=internal, updated_by=person)
    s.record(person, obj, 'STATUS_DETAIL_CHANGED', request_id or uuid.uuid4(),
             before={'status': internal, FIELD: before}, after={'object_key': key, 'status': internal, FIELD: value, 'source': source})
    return value


def after_command(person, operation, detail, target, request_id):
    """Apply the `status_detail` input of a business status action after the command ran (services.execute)."""
    from .statemachine import COMMANDS
    from .objects import queryset
    key = COMMANDS[operation][0]
    obj = queryset(person.organization, key).filter(id=target).first()
    if obj is None: s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
    set_detail(person, key, obj, detail, request_id, source=operation)


# ---- synonym values (command meta_synonym) ----

def data(row):
    return dict(value=row.value, internal_value=row.internal_value, label=row.label, active=row.active, system=row.system)


def save_synonym(actor, target, payload, request_id):
    from .models import MetaDomainValue, RecordStatusDetail
    key, _, value = (target or '').partition(':')
    if key not in keys(): s.fail('UNSUPPORTED_OBJECT', '세부 상태는 상태 도메인이 있는 시스템 객체에만 정의합니다.', 409)
    s.check_fields(payload, ['internal_value', 'label', 'active', 'reason'], ['internal_value', 'label', 'active', 'reason'])
    d = domain(actor.organization, key)
    if not d: s.fail('NOT_FOUND', '상태 도메인을 찾을 수 없습니다.', 404)
    if not CODE.match(value): s.fail('INVALID_SYNONYM', '세부 상태 값은 영문 대문자로 시작하는 2~40자(대문자·숫자·_)입니다.')
    internals = set(internal_values(actor.organization, key))
    internal, label, active = payload['internal_value'], payload['label'], payload['active']
    if internal not in internals: s.fail('INVALID_SYNONYM', '내부 상태는 이 객체의 상태 값 중에서 고르십시오.')
    if not isinstance(label, str) or not 0 < len(label.strip()) <= 100: s.fail('INVALID_SYNONYM', '이름은 1~100자입니다.')
    if type(active) is not bool: s.fail('INVALID_SYNONYM', '사용 여부를 확인하십시오.')
    reason = s.text(payload, 'reason', 500)
    row = MetaDomainValue.objects.select_for_update().filter(domain=d, value=value).first()
    if row and row.system: s.fail('INVALID_SYNONYM', '제품 상태 값은 바꿀 수 없습니다. 다른 값을 쓰십시오.', 409)
    before = data(row) if row else {}
    if row and row.internal_value != internal and RecordStatusDetail.objects.filter(organization=actor.organization, object_key=key, value=value).exists():
        s.fail('SYNONYM_IN_USE', '이 세부 상태를 쓰는 레코드가 있어 내부 상태를 바꿀 수 없습니다.', 409)
    if row and row.internal_value != internal:
        from .models import MetaStatusTransition
        if any(value in (t.from_values + [t.to_value]) for t in MetaStatusTransition.objects.filter(organization=actor.organization, object__key=key, system=False)):
            s.fail('SYNONYM_IN_USE', '이 세부 상태를 쓰는 세부 상태 전이가 있어 내부 상태를 바꿀 수 없습니다.', 409)
    if row is None:
        last = d.values.order_by('-position').values_list('position', flat=True).first() or 0
        row = MetaDomainValue(organization=actor.organization, domain=d, value=value, system=False, position=last + 10)
    row.internal_value, row.label, row.active = internal, label.strip(), active
    row.save()
    s.record(actor, row, 'STATUS_SYNONYM_SAVED', request_id, before=before, after=dict(data(row), object_key=key, reason=reason))
    return dict(data(row), object_key=key), 200


# ---- detail transitions on system objects ----

def check_transition(organization, key, sources, to_value):
    """A detail transition moves between values of one internal status and ends in a synonym."""
    known = {v.value: v.internal_value for v in synonyms(organization, key)}
    internals = set(internal_values(organization, key))
    if to_value not in known: s.fail('INVALID_TRANSITION', '세부 상태 전이의 결과는 사용 중인 세부 상태(동의어)여야 합니다.')
    group = known[to_value]
    if not isinstance(sources, list) or not sources or len(sources) > 30 or len(set(sources)) != len(sources):
        s.fail('INVALID_TRANSITION', '시작 상태를 하나 이상 중복 없이 고르십시오.')
    for v in sources:
        mapped = known.get(v) if v in known else (v if v in internals else None)
        if mapped != group or v == to_value:
            s.fail('INVALID_TRANSITION', '세부 상태 전이는 같은 내부 상태에 속한 값 사이에서만 정의합니다(업무 상태 변경은 업무 동작으로).')


def available(person, key, obj):
    from .models import MetaStatusTransition
    from .statemachine import _passes
    from .object_security import signature_allows
    current = effective(key, obj)
    result = []
    for row in MetaStatusTransition.objects.filter(organization=person.organization, object__key=key, system=False, active=True).order_by('action'):
        if current not in row.from_values: continue
        if _passes(person, key, row, obj, None) or not signature_allows(person, key, 'STATUS:' + row.action, obj): continue
        result.append(dict(action=row.action, label=row.label_override or row.label, to_value=row.to_value))
    return result


def run(person, key, obj, row, request_id=None):
    from .statemachine import _passes
    from .object_security import require_signature
    name = row.label_override or row.label
    if not row.active: s.fail('TRANSITION_DISABLED', f'"{name}" 상태 변경은 사용 중지되었습니다.', 409)
    if effective(key, obj) not in row.from_values: s.fail('TRANSITION_NOT_ALLOWED', f'현재 상태에서는 "{name}"을(를) 실행할 수 없습니다.', 409)
    refusal = _passes(person, key, row, obj, None)
    if refusal: s.fail(*refusal)
    require_signature(person, key, 'STATUS:' + row.action, obj)
    value = set_detail(person, key, obj, row.to_value, request_id, source='TRANSITION:' + row.action)
    return {'id': str(obj.id), 'action': row.action, 'status': _status(obj), FIELD: value}
