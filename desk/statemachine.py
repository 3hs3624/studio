"""Configurable state machines on catalog objects (engine phase P2, ADR-012).

Statuses are the SYNONYM domains of the catalog. Transitions are MetaStatusTransition rows registered from
the business code below. Every business command that changes a status passes `guard`, called from
services.execute for all buttons, APIs, no-code actions, workflows and imports:

- an inactive transition is refused (TRANSITION_DISABLED),
- a transition restricted to roles requires one of them (TRANSITION_FORBIDDEN),
- a transition condition must hold for the object (TRANSITION_CONDITION).

The screens' allowed-action lists drop disabled transitions through `disabled()`. Business invariants
(required inputs, approvals, freezes ...) stay in the commands.
"""
from . import services as s
from .models import MetaObject, MetaStatusTransition

# object key -> action -> (from statuses, to status, label). Mirrors the commands in services, catalog,
# assets, procurement and change_control; `to` equal to a from status means the status does not change.
TRANSITIONS = {
    'INCIDENT': {
        'START': (['ASSIGNED'], 'IN_PROGRESS', '처리 시작'), 'WAIT': (['IN_PROGRESS'], 'PENDING', '대기'),
        'RESUME': (['PENDING'], 'IN_PROGRESS', '처리 재개'), 'RESOLVE': (['IN_PROGRESS'], 'RESOLVED', '해결'),
        'CLOSE': (['RESOLVED'], 'CLOSED', '종료'), 'REOPEN': (['RESOLVED'], 'IN_PROGRESS', '재개방'),
    },
    'SERVICE_REQUEST': {
        'APPROVE': (['PENDING_APPROVAL'], 'APPROVED', '승인'), 'REJECT': (['PENDING_APPROVAL'], 'REJECTED', '반려'),
        'START': (['APPROVED'], 'IN_PROGRESS', '처리 시작'), 'FULFILL': (['IN_PROGRESS'], 'FULFILLED', '처리 완료'),
        'CLOSE': (['FULFILLED'], 'CLOSED', '종료'), 'CANCEL': (['PENDING_APPROVAL', 'APPROVED'], 'CANCELLED', '취소'),
    },
    'ASSET': {
        'VERIFY': (['UNVERIFIED'], 'STOCK', '입고 확인'), 'ISSUE': (['STOCK'], 'IN_USE', '지급'), 'RETURN': (['IN_USE'], 'STOCK', '반납'),
        'RETIRE': (['STOCK'], 'RETIRED', '폐기'),
    },
    'PURCHASE_REQUISITION': {
        'APPROVE': (['PENDING'], 'APPROVED', '승인'), 'REJECT': (['PENDING'], 'REJECTED', '반려'),
        'CANCEL': (['PENDING', 'APPROVED'], 'CANCELLED', '취소'),
    },
    'PURCHASE_ORDER': {
        'RELEASE': (['DRAFT'], 'ORDERED', '발주 확정'), 'CANCEL': (['DRAFT', 'ORDERED'], 'CANCELLED', '발주 취소'),
    },
    'PROBLEM': {
        'START': (['NEW'], 'ANALYSIS', '분석 시작'), 'KNOWN_ERROR': (['ANALYSIS'], 'KNOWN_ERROR', '알려진 오류로 등록'),
        'RESOLVE': (['ANALYSIS', 'KNOWN_ERROR'], 'RESOLVED', '해결'), 'REOPEN': (['RESOLVED'], 'ANALYSIS', '재분석'),
        'CLOSE': (['RESOLVED'], 'CLOSED', '종료'), 'CANCEL': (['NEW', 'ANALYSIS', 'KNOWN_ERROR'], 'CANCELLED', '취소'),
    },
    'CHANGE': {
        'SUBMIT': (['DRAFT'], 'ASSESSMENT', '평가 요청(제출)'), 'REQUEST_APPROVAL': (['ASSESSMENT'], 'APPROVAL', '승인 요청'),
        'SCHEDULE': (['ASSESSMENT'], 'SCHEDULED', '일정 확정(표준 변경)'), 'APPROVE': (['APPROVAL'], 'SCHEDULED', '승인'),
        'REJECT': (['APPROVAL'], 'REJECTED', '반려'), 'START': (['SCHEDULED'], 'IMPLEMENTING', '작업 착수'),
        'COMPLETE': (['IMPLEMENTING'], 'REVIEW', '작업 완료 · 결과 등록'), 'CLOSE': (['REVIEW'], 'CLOSED', '사후 검토 · 종료'),
        'CANCEL': (['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED'], 'CANCELLED', '변경 취소'),
    },
    'RELEASE': {
        'BUILD': (['PLANNING'], 'BUILD', '빌드 단계로'), 'DEPLOY': (['BUILD'], 'DEPLOYMENT', '배포 단계로'),
        'CLOSE': (['DEPLOYMENT'], 'CLOSED', '릴리스 종료'), 'CANCEL': (['PLANNING', 'BUILD'], 'CANCELLED', '릴리스 취소'),
    },
    'WORK_ORDER': {
        'START': (['OPEN'], 'IN_PROGRESS', '작업 시작'), 'DONE': (['IN_PROGRESS'], 'DONE', '작업 완료'),
        'CANCEL': (['OPEN', 'IN_PROGRESS'], 'CANCELLED', '작업지시 취소'),
    },
    'KNOWLEDGE': {
        'PUBLISH': (['DRAFT'], 'PUBLISHED', '게시'), 'REVISE': (['PUBLISHED'], 'DRAFT', '개정(초안으로)'),
        'RETIRE': (['PUBLISHED'], 'RETIRED', '폐기'),
    },
    'FEEDBACK': {
        'ACCEPT': (['NEW'], 'ACCEPTED', '검토 시작'), 'COMPLETE': (['ACCEPTED'], 'DONE', '반영 완료'), 'REJECT': (['NEW', 'ACCEPTED'], 'REJECTED', '반려'),
    },
    'SLA_CONTRACT': {
        'ACTIVATE': (['DRAFT'], 'ACTIVE', '적용(이전 차수 종료)'), 'CLOSE': (['ACTIVE'], 'CLOSED', '계약 종료'),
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
    'slm_action': ('SLA_CONTRACT', 'action', None),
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
    return MetaStatusTransition.objects.filter(organization=organization, object__key=key, action=action).first()


def disabled(organization, key):
    """Actions an operator switched off; screens drop them from their allowed-action lists."""
    return set(MetaStatusTransition.objects.filter(organization=organization, object__key=key, active=False).values_list('action', flat=True))


def _action(operation, data):
    key, field, fixed = COMMANDS[operation]
    if fixed: return key, fixed
    action = data.get(field) if isinstance(data, dict) else None
    return key, action if isinstance(action, str) else None


def guard(person, operation, data, target):
    """Apply the configured state machine to a business command before it runs."""
    if operation not in COMMANDS or not target: return
    key, action = _action(operation, data)
    if not action: return
    row = transition(person.organization, key, action)
    if not row: return
    if not row.active: s.fail('TRANSITION_DISABLED', f'"{row.label_override or row.label}" 상태 변경은 사용 중지되었습니다.', 409)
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
    return dict(action=row.action, label=row.label_override or row.label, default_label=row.label, from_values=row.from_values, to_value=row.to_value,
                roles=row.roles, condition=row.condition, system=row.system, active=row.active, version=row.row_version)


def save(actor, target, payload, request_id):
    from .object_security import _roles, _condition
    s.check_fields(payload, ['active', 'label_override', 'roles', 'condition', 'expected_version', 'reason'], ['active', 'label_override', 'roles', 'expected_version', 'reason'])
    key, _, action = target.partition(':')
    row = MetaStatusTransition.objects.select_for_update().filter(organization=actor.organization, object__key=key, action=action).first()
    if not row: s.fail('NOT_FOUND', '상태 전이를 찾을 수 없습니다.', 404)
    expected = payload.get('expected_version')
    if type(expected) is not int or expected != row.row_version: s.fail('VERSION_CONFLICT', '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.', 409)
    if type(payload['active']) is not bool: s.fail('INVALID_TRANSITION', '사용 여부를 확인하십시오.')
    label = payload['label_override']
    if not isinstance(label, str) or len(label.strip()) > 100: s.fail('INVALID_TRANSITION', '표시 이름은 100자 이내입니다.')
    roles = _roles(actor, payload['roles']); condition = _condition(actor, key, payload.get('condition'))
    reason = s.text(payload, 'reason', 500)
    before = data(row)
    row.active, row.label_override, row.roles, row.condition = payload['active'], label.strip(), roles, condition
    row.row_version += 1; row.save()
    s.record(actor, row, 'STATUS_TRANSITION_SAVED', request_id, before=before, after=dict(data(row), object_key=key, reason=reason))
    return data(row), 200
