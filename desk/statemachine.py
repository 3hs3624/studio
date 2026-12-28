"""Configurable state machines on catalog objects (engine phase P2, ADR-012).

Statuses are the SYNONYM domains of the catalog. Transitions are MetaStatusTransition rows registered from
the business code below. Every business command that changes a status passes `guard`, called from
services.execute for all buttons, APIs, no-code actions, workflows and imports:

- an inactive transition is refused (TRANSITION_DISABLED),
- a transition restricted to roles requires one of them (TRANSITION_FORBIDDEN),
- a transition condition must hold for the object (TRANSITION_CONDITION).

The screens' allowed-action lists drop disabled transitions through `disabled()`. Business invariants
(required inputs, approvals, freezes ...) stay in the commands.

Custom objects (ENT_<code>, K3, ADR-045) have no business command: the operator names a choice/code
attribute as the object's status attribute and defines the transitions (system=False rows). Every write
path of a custom record (entity screens, generated apps, no-code SET_ATTRIBUTE, workflows, imports) passes
`check_change`: once transitions exist, a status change needs an active transition from the old to the new
value whose roles and condition hold, and a new record starts only in a status that a creation transition
(empty from_values) allows, if any is defined. `run` executes one named transition (screen button, no-code
CHANGE_STATUS action, workflow).
"""
import re
import uuid

from . import services as s
from .models import MetaObject, MetaStatusTransition

# object key -> action -> (from statuses, to status, label). Mirrors the commands in services, catalog,
# assets, procurement and change_control; `to` equal to a from status means the status does not change.
TRANSITIONS = {
    'INCIDENT': {
        'START': (['NEW', 'ASSIGNED'], 'IN_PROGRESS', '접수'), 'WAIT': (['IN_PROGRESS'], 'PENDING', '보류'),
        'RESUME': (['PENDING'], 'IN_PROGRESS', '보류 해제'), 'RESOLVE': (['IN_PROGRESS'], 'CLOSED', '처리완료'),
        'CLOSE': (['RESOLVED'], 'CLOSED', '종료'), 'REOPEN': (['CLOSED'], 'IN_PROGRESS', '재처리 요청'),
        'RETURN': (['NEW', 'ASSIGNED'], 'RETURNED', '접수 반려'), 'RESUBMIT': (['RETURNED'], 'NEW', '다시 등록'),
        'CANCEL': (['NEW', 'ASSIGNED', 'RETURNED'], 'CANCELLED', '취소'),
    },
    'SERVICE_REQUEST': {
        'APPROVE': (['PENDING_APPROVAL'], 'APPROVED', '승인'), 'REJECT': (['PENDING_APPROVAL'], 'RETURNED', '승인 반려'),
        'RETURN': (['APPROVED'], 'RETURNED', '접수 반려'), 'RESUBMIT': (['RETURNED'], 'PENDING_APPROVAL', '다시 등록'),
        'WAIT': (['IN_PROGRESS'], 'PENDING', '보류'), 'RESUME': (['PENDING'], 'IN_PROGRESS', '보류 해제'),
        'START': (['APPROVED'], 'IN_PROGRESS', '접수'), 'FULFILL': (['IN_PROGRESS'], 'FULFILLED', '처리완료'),
        'CLOSE': (['FULFILLED'], 'CLOSED', '만족도조사완료'), 'EXPIRE': (['FULFILLED'], 'CLOSED', '응답 없이 종료'),
        'REOPEN': (['FULFILLED'], 'IN_PROGRESS', '재처리 요청'), 'CANCEL': (['PENDING_APPROVAL', 'APPROVED', 'IN_PROGRESS', 'PENDING', 'RETURNED'], 'CANCELLED', '취소'),
    },
    'ASSET': {
        'VERIFY': (['UNVERIFIED'], 'STOCK', '입고 확인'), 'ISSUE': (['STOCK'], 'IN_USE', '지급'), 'RETURN': (['IN_USE', 'IN_REPAIR'], 'STOCK', '반납'),
        'CANCEL': (['UNVERIFIED'], 'CANCELLED', '입고 취소'), 'RETIRE': (['STOCK', 'IN_REPAIR', 'RETURNED', 'IN_USE'], 'RETIRED', '폐기'), 'REPAIR': (['STOCK', 'IN_USE'], 'IN_REPAIR', '수리 시작'),
        'REPAIRED': (['IN_REPAIR'], 'STOCK', '수리 완료'), 'CHECK': (['RETURNED'], 'STOCK', '반납 확인'),
    },
    'PURCHASE_REQUISITION': {
        'APPROVE': (['PENDING'], 'APPROVED', '승인'), 'REJECT': (['PENDING'], 'REJECTED', '반려'),
        'CANCEL': (['PENDING', 'APPROVED'], 'CANCELLED', '취소'),
    },
    'PURCHASE_ORDER': {
        'RELEASE': (['DRAFT'], 'ORDERED', '발주 확정'), 'CANCEL': (['DRAFT', 'ORDERED'], 'CANCELLED', '발주 취소'),
    },
    'PROBLEM': {
        'START': (['NEW'], 'ANALYSIS', '접수'), 'KNOWN_ERROR': (['ANALYSIS'], 'KNOWN_ERROR', '원인분석완료'),
        'RESOLVE': (['KNOWN_ERROR'], 'CLOSED', '해결'), 'REOPEN': (['CLOSED'], 'ANALYSIS', '재분석'),
        'CLOSE': (['RESOLVED'], 'CLOSED', '관찰 종료'), 'RECUR': (['RESOLVED'], 'ANALYSIS', '재발'), 'GIVE_UP': (['ANALYSIS'], 'CLOSED', '원인 미확인'),
        'ACCEPT_RISK': (['KNOWN_ERROR'], 'CLOSING', '위험 수용'), 'CONFIRM': (['CLOSING'], 'CLOSED', '종료 확인'), 'REANALYSE': (['CLOSING'], 'ANALYSIS', '다시 분석'),
        'CANCEL': (['NEW', 'ANALYSIS', 'RETURNED'], 'CANCELLED', '취소'),
        'RETURN': (['NEW'], 'RETURNED', '접수 반려'), 'RESUBMIT': (['RETURNED'], 'NEW', '다시 등록'),
    },
    'CHANGE': {
        'SUBMIT': (['DRAFT'], 'ASSESSMENT', '접수'), 'REQUEST_APPROVAL': (['ASSESSMENT'], 'APPROVAL', '계획완료'),
        'SCHEDULE': (['ASSESSMENT'], 'SCHEDULED', '계획완료(승인 없음)'), 'APPROVE': (['APPROVAL'], 'SCHEDULED', '승인'),
        'REJECT': (['APPROVAL'], 'ASSESSMENT', '승인 반려'),
        'RETURN': (['DRAFT'], 'RETURNED', '접수 반려'), 'RESUBMIT': (['RETURNED'], 'DRAFT', '다시 등록'),
        'COMPLETE': (['SCHEDULED', 'IMPLEMENTING'], 'REVIEW', '처리완료'), 'CLOSE': (['REVIEW'], 'CLOSED', '검토완료'),
        'REPLAN': (['APPROVAL', 'SCHEDULED'], 'ASSESSMENT', '계획 변경'),
        'DECIDE': (['SCHEDULED', 'IMPLEMENTING'], 'IMPLEMENTING', '되돌리기 결정'), 'CONFIRM_CONTINUE': (['SCHEDULED', 'IMPLEMENTING'], 'IMPLEMENTING', '계속 진행 확인'),
        'CANCEL': (['RETURNED', 'DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED'], 'CANCELLED', '취소'),
    },
    'RELEASE': {
        'BUILD': (['PLANNING'], 'BUILD', '빌드 단계로'), 'BUILT': (['BUILD'], 'TESTING', '빌드완료'), 'DEPLOY': (['BUILD'], 'DEPLOYMENT', '배포 단계로'),
        'TESTED': (['TESTING'], 'DEPLOY_APPROVAL', '시험완료'), 'APPROVE': (['DEPLOY_APPROVAL'], 'DEPLOYMENT', '승인'), 'REJECT': (['DEPLOY_APPROVAL'], 'TESTING', '승인 반려'),
        'DEPLOYED': (['DEPLOYMENT'], 'DEPLOY_REVIEW', '배포완료'), 'CLOSE': (['DEPLOYMENT'], 'CLOSED', '릴리스 종료'), 'FINISH': (['DEPLOY_REVIEW'], 'CLOSED', '검토완료'),
        'CANCEL': (['PLANNING', 'BUILD', 'TESTING', 'DEPLOY_APPROVAL', 'DEPLOYMENT'], 'CANCELLED', '릴리스 취소'),
    },
    'WORK_ORDER': {
        'START': (['OPEN'], 'IN_PROGRESS', '작업 시작'), 'DONE': (['IN_PROGRESS'], 'DONE', '작업 완료'),
        'GIVE_BACK': (['OPEN', 'IN_PROGRESS'], 'OPEN', '그룹에 되돌리기'), 'CANCEL': (['OPEN'], 'CANCELLED', '작업지시 취소'),
        'FOLLOW_UP': (['DONE'], 'DONE', '실패 처리 결정'),
    },
    'KNOWLEDGE': {
        'SUBMIT': (['DRAFT'], 'REVIEW', '검토 요청'), 'APPROVE': (['REVIEW'], 'PUBLISHED', '공개 승인'), 'REJECT': (['REVIEW'], 'DRAFT', '승인 반려'),
        'PUBLISH': (['DRAFT'], 'PUBLISHED', '게시'), 'REVISE': (['PUBLISHED'], 'DRAFT', '개정'),
        'CONFIRM': (['PUBLISHED'], 'PUBLISHED', '유효 확인'), 'RETIRE': (['DRAFT', 'PUBLISHED'], 'RETIRED', '폐기'),
    },
    'FEEDBACK': {
        'ACCEPT': (['NEW'], 'ACCEPTED', '검토 시작'), 'COMPLETE': (['ACCEPTED'], 'DONE', '반영 완료'), 'REJECT': (['NEW', 'ACCEPTED'], 'REJECTED', '반려'),
    },
    'SLA_CONTRACT': {
        'APPLY': (['DRAFT'], 'APPLYING', '적용 요청'), 'REJECT': (['APPLYING'], 'DRAFT', '승인 반려'),
        'ACTIVATE': (['DRAFT', 'APPLYING'], 'ACTIVE', '적용(이전 차수 종료)'), 'CLOSE': (['ACTIVE'], 'CLOSED', '계약 종료'),
        'CANCEL': (['DRAFT'], 'CANCELLED', '작성 취소'),
    },
    'SLA_EVALUATION': {
        'SUBMIT': (['COLLECT'], 'RESULT_APPROVAL', '승인 요청'), 'APPROVE': (['RESULT_APPROVAL'], 'EVALUATE', '승인'), 'REJECT': (['RESULT_APPROVAL'], 'COLLECT', '승인 반려'),
        'REQUEST': (['EVALUATE'], 'FINALIZE', '확정 요청'), 'FINALIZE': (['FINALIZE'], 'REPORT', '확정'), 'SEND_BACK': (['FINALIZE'], 'EVALUATE', '승인 반려'),
        'COMPLETE': (['REPORT'], 'CLOSED', '보고 완료'),
    },
}

# business command -> (object key, payload key that carries the action, fixed action for single-purpose commands)
COMMANDS = {
    'transition': ('INCIDENT', 'action', None),
    'req_action': ('SERVICE_REQUEST', 'action', None), 'req_decision': ('SERVICE_REQUEST', 'decision', None),
    'asset_action': ('ASSET', 'action', None),
    'buy_decide': ('PURCHASE_REQUISITION', 'decision', None), 'buy_cancel_request': ('PURCHASE_REQUISITION', None, 'CANCEL'),
    'buy_order_action': ('PURCHASE_ORDER', 'action', None),
    'prb_action': ('PROBLEM', 'action', None),
    'chg_action': ('CHANGE', 'action', None), 'chg_decide': ('CHANGE', 'decision', None),
    'rel_action': ('RELEASE', 'action', None),
    'wo_action': ('WORK_ORDER', 'action', None),
    'kb_action': ('KNOWLEDGE', 'action', None),
    'slm_action': ('SLA_CONTRACT', 'action', None), 'slm_eval_action': ('SLA_EVALUATION', 'action', None),
    'fb_action': ('FEEDBACK', 'action', None),
}


def sync(organization, objects_by_key):
    """Register SYSTEM transitions (called by metadata.sync); keeps operator settings."""
    from .metadata import _upsert, _deactivate
    count = 0
    for key, actions in TRANSITIONS.items():
        obj = objects_by_key.get(key)
        if not obj: continue
        seen = []
        for action, (sources, target, label) in actions.items():
            row, changed = _upsert(MetaStatusTransition, dict(object=obj, action=action),
                                   dict(organization=organization, from_values=sources, to_value=target, label=label, system=True))
            seen.append(row.id); count += changed
        MetaStatusTransition.objects.filter(object=obj, system=True).exclude(id__in=seen).update(active=False)
    return count


def transition(organization, key, action):
    """The registered transition of a business status action (detail transitions, R3, never guard business commands)."""
    return MetaStatusTransition.objects.filter(organization=organization, object__key=key, action=action, system=True).first()


def disabled(organization, key):
    """Actions an operator switched off; screens drop them from their allowed-action lists."""
    return set(MetaStatusTransition.objects.filter(organization=organization, object__key=key, active=False, system=True).values_list('action', flat=True))


def command_of(operation, data):
    """(object key, action) of a business command."""
    key, field, fixed = COMMANDS[operation]
    if fixed: return key, fixed
    action = data.get(field) if isinstance(data, dict) else None
    return key, action if isinstance(action, str) else None


def guard(person, operation, data, target):
    """Apply the configured state machine to a business command before it runs."""
    if operation not in COMMANDS or not target: return
    key, action = command_of(operation, data)
    if not action: return
    row = transition(person.organization, key, action)
    if not row: return
    if not row.active: s.fail('TRANSITION_DISABLED', f'"{row.label_override or row.label}" 상태 변경은 사용 중지되었습니다.', 409)
    from .stages import check_command
    check_command(person, key, target, row)
    if not row.roles and not row.condition: return
    from .object_security import role_keys, _holds
    if row.roles and not (set(row.roles) & role_keys(person)): s.fail('TRANSITION_FORBIDDEN', f'"{row.label_override or row.label}" 상태 변경 권한이 없습니다.', 403)
    if row.condition:
        from .objects import queryset
        obj = queryset(person.organization, key).filter(id=target).first()
        if obj and not _holds(row.condition, person.organization, key, obj, person=person):
            s.fail('TRANSITION_CONDITION', f'"{row.label_override or row.label}" 상태 변경 조건을 만족하지 않습니다.', 409)


def rows(organization, key):
    return list(MetaStatusTransition.objects.filter(organization=organization, object__key=key))


def data(row):
    return dict(action=row.action, label=row.label_override or row.label, default_label=row.label, label_override=row.label_override, from_values=row.from_values, to_value=row.to_value,
                roles=row.roles, condition=row.condition, system=row.system, active=row.active, version=row.row_version)


def save(actor, target, payload, request_id):
    from .object_security import _roles, _condition
    key, _, action = target.partition(':')
    custom = _custom_object(actor.organization, key)
    existing = MetaStatusTransition.objects.filter(organization=actor.organization, object__key=key, action=action).first()
    from .status_detail import keys as detail_keys, check_transition
    # R3: detail transition of a system object (a new one is defined by sending its from/to values)
    detail = not custom and key in detail_keys() and ((existing is None and isinstance(payload, dict) and 'to_value' in payload) or (existing is not None and not existing.system))
    shape = ['from_values', 'to_value', 'label'] if custom or detail else []
    s.check_fields(payload, ['active', 'label_override', 'roles', 'condition', 'expected_version', 'reason'] + shape,
                   ['active', 'label_override', 'roles', 'expected_version', 'reason'] + shape)
    row = MetaStatusTransition.objects.select_for_update().filter(organization=actor.organization, object__key=key, action=action).first()
    if not row and not custom and not detail: s.fail('NOT_FOUND', '상태 전이를 찾을 수 없습니다.', 404)
    expected = payload.get('expected_version')
    if type(expected) is not int or expected != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.', 409)
    before = data(row) if row else {}
    if custom:
        if not ACTION_CODE.match(action or ''): s.fail('INVALID_TRANSITION', '전이 코드는 영문 대문자로 시작하는 2~40자(대문자·숫자·_)입니다.')
        field = status_field(actor.organization, key)
        if not field: s.fail('STATUS_ATTRIBUTE_REQUIRED', '먼저 상태 속성(선택 목록 속성)을 지정하십시오.', 409)
        allowed = set(status_values(actor.organization, field))
        sources, to_value, default_label = payload['from_values'], payload['to_value'], payload['label']
        if (not isinstance(sources, list) or len(sources) > 30 or len(set(map(str, sources))) != len(sources)
                or any(not isinstance(v, str) or v not in allowed for v in sources)):
            s.fail('INVALID_TRANSITION', '시작 상태는 상태 속성의 값 목록에서 중복 없이 고르십시오(비우면 등록 시 시작 상태).')
        if not isinstance(to_value, str) or to_value not in allowed or to_value in sources:
            s.fail('INVALID_TRANSITION', '결과 상태는 시작 상태와 다른 상태 속성의 값이어야 합니다.')
        if not isinstance(default_label, str) or not 0 < len(default_label.strip()) <= 100: s.fail('INVALID_TRANSITION', '전이 이름은 1~100자입니다.')
        if row is None:
            row = MetaStatusTransition(organization=actor.organization, object=custom, action=action, system=False, row_version=0)
        row.from_values, row.to_value, row.label = sources, to_value, default_label.strip()
    elif detail:
        if not ACTION_CODE.match(action or ''): s.fail('INVALID_TRANSITION', '전이 코드는 영문 대문자로 시작하는 2~40자(대문자·숫자·_)입니다.')
        sources, to_value, default_label = payload['from_values'], payload['to_value'], payload['label']
        check_transition(actor.organization, key, sources, to_value)
        if not isinstance(default_label, str) or not 0 < len(default_label.strip()) <= 100: s.fail('INVALID_TRANSITION', '전이 이름은 1~100자입니다.')
        if row is None:
            from .models import MetaObject
            row = MetaStatusTransition(organization=actor.organization, object=MetaObject.objects.get(organization=actor.organization, key=key),
                                       action=action, system=False, row_version=0)
        row.from_values, row.to_value, row.label = sources, to_value, default_label.strip()
    if type(payload['active']) is not bool: s.fail('INVALID_TRANSITION', '사용 여부를 확인하십시오.')
    label = payload['label_override']
    if not isinstance(label, str) or len(label.strip()) > 100: s.fail('INVALID_TRANSITION', '표시 이름은 100자 이내입니다.')
    roles = _roles(actor, payload['roles']); condition = _condition(actor, key, payload.get('condition'))
    reason = s.text(payload, 'reason', 500)
    row.active, row.label_override, row.roles, row.condition = payload['active'], label.strip(), roles, condition
    row.row_version += 1; row.save()
    s.record(actor, row, 'STATUS_TRANSITION_SAVED', request_id, before=before, after=dict(data(row), object_key=key, reason=reason))
    return data(row), 200


# ---- custom objects (K3, ADR-045) ----

ACTION_CODE = re.compile(r'^[A-Z][A-Z0-9_]{1,39}$')


def _custom_object(organization, key):
    from .objects import is_custom
    if not is_custom(key): return None
    from .models import MetaObject
    return MetaObject.objects.filter(organization=organization, key=key, kind='CUSTOM', active=True).first()


def status_field(organization, key):
    """The status attribute of a custom object as a schema field, or None (no state machine)."""
    obj = _custom_object(organization, key)
    if not obj or not obj.status_attribute: return None
    from .objects import attributes, attribute_field
    field = next((attribute_field(a) for a in attributes(organization, key) if a.key == obj.status_attribute), None)
    return field if field and field['type'] in ('choice', 'code') else None


def status_values(organization, field):
    if field.get('code_group_id'):
        from .models import CommonCodeItem
        return list(CommonCodeItem.objects.filter(organization=organization, group_id=field['code_group_id'], active=True).values_list('code', flat=True))
    return list(field.get('options') or [])


def custom_rows(organization, key):
    return list(MetaStatusTransition.objects.filter(organization=organization, object__key=key, system=False))


def _passes(person, key, row, obj, data):
    """None when the transition may run for person on these values, else the refusal (code, message, status)."""
    from .object_security import role_keys, _holds
    name = row.label_override or row.label
    if row.roles and not (set(row.roles) & role_keys(person)): return ('TRANSITION_FORBIDDEN', f'"{name}" 상태 변경 권한이 없습니다.', 403)
    if row.condition and not _holds(row.condition, person.organization, key, obj, data, person):
        return ('TRANSITION_CONDITION', f'"{name}" 상태 변경 조건을 만족하지 않습니다.', 409)
    return None


def check_change(person, key, before, after, obj=None, create=False):
    """Refuse a write of a custom record that the configured state machine does not allow."""
    field = status_field(person.organization, key)
    if not field: return
    rows = custom_rows(person.organization, key)
    if not rows: return
    attribute = field['key']
    new = after.get(attribute)
    if create:
        initial = [r for r in rows if not r.from_values]
        if not initial: return
        candidates = [r for r in initial if r.active and r.to_value == new]
        if not candidates: s.fail('TRANSITION_NOT_ALLOWED', f'{field["label"]}: 등록할 때 시작할 수 없는 상태입니다.', 409)
        condition_data = after
    else:
        old = before.get(attribute)
        if old == new: return
        if obj is not None:
            from .stages import check_direct
            check_direct(person, key, obj.id, old, new)
        candidates = [r for r in rows if r.active and old in r.from_values and r.to_value == new]
        if not candidates: s.fail('TRANSITION_NOT_ALLOWED', f'{field["label"]}: {old or "(없음)"}에서 {new or "(없음)"}(으)로 바꾸는 전이가 없습니다.', 409)
        condition_data = before  # like system transitions, the condition is checked on the record before the change
    refusals = [_passes(person, key, r, obj, condition_data) for r in candidates]
    if all(refusals):
        code, message, status = refusals[0]
        s.fail(code, message, status)


def available(person, key, obj, current):
    """Transitions this person may run on the record now (screen buttons)."""
    field = status_field(person.organization, key)
    if not field: return []
    from .object_security import signature_allows
    status = current.get(field['key'])
    result = []
    for row in sorted(custom_rows(person.organization, key), key=lambda r: r.action):
        if not row.active or status not in row.from_values: continue
        if _passes(person, key, row, obj, current) or not signature_allows(person, key, 'STATUS:' + row.action, obj, current): continue
        result.append(dict(action=row.action, label=row.label_override or row.label, to_value=row.to_value))
    return result


def run(person, key, obj, action, request_id=None):
    """Execute one named transition of a custom record (screen button, no-code action, workflow)."""
    from .objects import store, values
    from .object_security import require_signature
    field = status_field(person.organization, key)
    row = MetaStatusTransition.objects.filter(organization=person.organization, object__key=key, action=action, system=False).first()
    from .status_detail import keys as detail_keys, run as run_detail
    if row and not field and key in detail_keys():  # R3: detail transition of a system object
        return run_detail(person, key, obj, row, request_id)
    if not field or not row: s.fail('INVALID_ACTION', '이 객체에 정의된 상태 전이가 아닙니다.')
    name = row.label_override or row.label
    if not row.active: s.fail('TRANSITION_DISABLED', f'"{name}" 상태 변경은 사용 중지되었습니다.', 409)
    current = values(person.organization, key, obj)
    if current.get(field['key']) not in row.from_values: s.fail('TRANSITION_NOT_ALLOWED', f'현재 상태에서는 "{name}"을(를) 실행할 수 없습니다.', 409)
    refusal = _passes(person, key, row, obj, current)
    if refusal: s.fail(*refusal)
    require_signature(person, key, 'STATUS:' + action, obj)
    request_id = request_id or uuid.uuid4()
    store(person, key, obj, {field['key']: row.to_value}, source='TRANSITION', request_id=request_id)
    s.record(person, obj, 'OBJECT_STATUS_CHANGED', request_id,
             before={'status': current.get(field['key'])}, after={'object_key': key, 'action': action, 'status': row.to_value})
    return {'id': str(obj.id), 'action': action, 'status': row.to_value}


def set_status_attribute(actor, key, payload, request_id):
    """Command meta_status: choose (or clear) the status attribute of a custom object."""
    from .models import MetaObject
    s.check_fields(payload, ['status_attribute', 'expected_version', 'reason'], ['status_attribute', 'expected_version', 'reason'])
    obj = MetaObject.objects.select_for_update().filter(organization=actor.organization, key=key, kind='CUSTOM').first()
    if not obj: s.fail('UNSUPPORTED_FOR_SYSTEM', '상태 속성은 사용자 객체에서만 지정합니다. 시스템 객체의 상태는 업무 명령이 정합니다.', 409)
    expected = payload['expected_version']
    if type(expected) is not int or expected != obj.row_version: s.fail('VERSION_CONFLICT', '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.', 409)
    reason = s.text(payload, 'reason', 500)
    attribute = payload['status_attribute']
    if not isinstance(attribute, str): s.fail('INVALID_STATUS_ATTRIBUTE', '상태 속성을 확인하십시오.')
    before = obj.status_attribute
    obj.status_attribute = attribute
    if attribute:
        obj.save(update_fields=['status_attribute'])  # status_field reads the row
        field = status_field(actor.organization, key)
        if not field: s.fail('INVALID_STATUS_ATTRIBUTE', '상태 속성은 사용자 객체의 선택 목록(choice) 또는 공통 코드(code) 속성이어야 합니다.')
        allowed = set(status_values(actor.organization, field))
        stale = sorted({v for r in custom_rows(actor.organization, key) for v in r.from_values + [r.to_value]} - allowed)
        if stale: s.fail('INVALID_STATUS_ATTRIBUTE', '정의된 전이가 쓰는 상태값이 이 속성에 없습니다: ' + ', '.join(stale), 409)
    obj.row_version += 1; obj.save(update_fields=['status_attribute', 'row_version'])
    s.record(actor, obj, 'OBJECT_STATUS_ATTRIBUTE_SAVED', request_id, before={'status_attribute': before},
             after={'object_key': key, 'status_attribute': attribute, 'reason': reason})
    return {'key': key, 'status_attribute': attribute, 'version': obj.row_version}, 200
