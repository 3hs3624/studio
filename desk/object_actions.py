"""Status-change adapters and user-invocable actions (with dialogs) for fixed business objects.

A no-code status change never writes the status column. It runs the object's existing business
command (incident transition, request action, purchase decision ...) as the acting person, so every
invariant, permission check, history row and audit event of that command still applies.
"""
import uuid
from . import services as s
from .process_marks import HOLD_REASONS

# object key -> action -> (operation, how the action is passed, inputs the command accepts, required inputs)
# 'field' names the payload key that carries the action ('action' or 'decision'); None = operation only.
_PLAN = ('implementation_plan', 'backout_plan', 'test_plan', 'planned_start', 'planned_end', 'override_reason')
STATUS_ACTIONS = {
    'INCIDENT': {
        'START': ('transition', 'action', ('impact', 'urgency', 'group_id', 'assignee_id', 'broadcast', 'broadcast_message', 'broadcast_reason'), ()), 'WAIT': ('transition', 'action', ('hold_reason', 'resume_on', 'reason'), ('hold_reason', 'resume_on')),
        'RETURN': ('transition', 'action', ('reason',), ('reason',)), 'RESUBMIT': ('transition', 'action', ('title', 'description', 'reason'), ()),
        'CANCEL': ('transition', 'action', ('reason',), ('reason',)),
        'RESUME': ('transition', 'action', ('reason',), ()), 'RESOLVE': ('transition', 'action', ('resolution', 'reason'), ('resolution',)),
        'CLOSE': ('transition', 'action', ('reason',), ()), 'REOPEN': ('transition', 'action', ('reason',), ('reason',)),
    },
    'SERVICE_REQUEST': {
        'START': ('req_action', 'action', ('group_id', 'assignee_id', 'reason'), ()),
        'WAIT': ('req_action', 'action', ('hold_reason', 'resume_on', 'reason'), ('hold_reason', 'resume_on')), 'RESUME': ('req_action', 'action', ('reason',), ()),
        'RETURN': ('req_action', 'action', ('reason',), ('reason',)), 'RESUBMIT': ('req_action', 'action', ('reason',), ()), 'FULFILL': ('req_action', 'action', ('reason',), ('reason',)),
        'CLOSE': ('req_action', 'action', ('satisfaction', 'comment'), ('satisfaction',)), 'EXPIRE': ('req_action', 'action', ('reason',), ('reason',)),
        'REOPEN': ('req_action', 'action', ('reason',), ('reason',)), 'CANCEL': ('req_action', 'action', ('reason',), ('reason',)),
        'APPROVE': ('req_decision', 'decision', ('reason',), ()), 'REJECT': ('req_decision', 'decision', ('reason',), ('reason',)),
    },
    'ASSET': {
        'VERIFY': ('asset_action', 'action', ('location', 'reason'), ('location', 'reason')),
        'MOVE': ('asset_action', 'action', ('location', 'reason'), ('location', 'reason')),
        'RETIRE': ('asset_action', 'action', ('reason',), ('reason',)),
        'REPAIR': ('asset_action', 'action', ('reason', 'vendor'), ('reason',)), 'REPAIRED': ('asset_action', 'action', ('reason', 'vendor', 'cost'), ('reason',)),
        'CHECK': ('asset_action', 'action', ('condition', 'location', 'reason'), ('condition', 'reason')),
    },
    'PURCHASE_REQUISITION': {
        'APPROVE': ('buy_decide', 'decision', ('reason',), ()), 'REJECT': ('buy_decide', 'decision', ('reason',), ('reason',)),
        'CANCEL': ('buy_cancel_request', None, ('reason',), ('reason',)),
    },
    'PURCHASE_ORDER': {
        'RELEASE': ('buy_order_action', 'action', ('reason',), ('reason',)),
        'CANCEL': ('buy_order_action', 'action', ('reason',), ('reason',)),
    },
    'PROBLEM': {
        'START': ('prb_action', 'action', ('impact', 'urgency', 'group_id', 'assignee_id', 'reason'), ()),
        'RETURN': ('prb_action', 'action', ('reason',), ('reason',)), 'RESUBMIT': ('prb_action', 'action', ('title', 'description', 'reason'), ()),
        'KNOWN_ERROR': ('prb_action', 'action', ('root_cause', 'workaround', 'known_error', 'reason'), ('root_cause', 'workaround')),
        'RESOLVE': ('prb_action', 'action', ('resolution', 'resolution_kind', 'reason'), ('resolution',)),
        'REOPEN': ('prb_action', 'action', ('reason',), ('reason',)),
        'CLOSE': ('prb_action', 'action', ('reason',), ()), 'CANCEL': ('prb_action', 'action', ('reason',), ('reason',)),
    },
    'CHANGE': {
        'SUBMIT': ('chg_action', 'action', ('type', 'pre_approved_id', 'emergency_kind', 'emergency_ref', 'emergency_reason', 'start_report', 'group_id', 'assignee_id', 'reason'), ()),
        'RETURN': ('chg_action', 'action', ('reason',), ('reason',)), 'RESUBMIT': ('chg_action', 'action', ('title', 'description', 'reason'), ()),
        'REQUEST_APPROVAL': ('chg_action', 'action', ('approver_ids', 'cab_review', 'cab_skip_reason', *_PLAN, 'decide_by', 'reason'), ('approver_ids',)),
        'SCHEDULE': ('chg_action', 'action', (*_PLAN, 'decide_by', 'reason'), ()),
        'COMPLETE': ('chg_action', 'action', ('outcome', 'outcome_notes', 'actual_start', 'reason'), ('outcome',)),
        'CLOSE': ('chg_action', 'action', ('review_notes', 'reason'), ()),
        'CANCEL': ('chg_action', 'action', ('reason',), ('reason',)),
        'APPROVE': ('chg_decide', 'decision', ('reason',), ()), 'REJECT': ('chg_decide', 'decision', ('reason',), ('reason',)),
    },
    'RELEASE': {
        **{a: ('rel_action', 'action', ('reason',), ()) for a in ('BUILD', 'BUILT', 'DEPLOY', 'APPROVE', 'CLOSE')},
        **{a: ('rel_action', 'action', ('reason',), ('reason',)) for a in ('REJECT', 'CANCEL')},
        'TESTED': ('rel_action', 'action', ('test_result', 'test_notes', 'reason'), ('test_result', 'test_notes')),
        'DEPLOYED': ('rel_action', 'action', ('outcome', 'outcome_notes', 'actual_start', 'actual_end', 'reason'), ('outcome',)),
        'FINISH': ('rel_action', 'action', ('review_notes', 'reason'), ('review_notes',)),
    },
}
INPUT_LABELS = {'reason': '사유', 'resolution': '해결 내용', 'location': '위치', 'root_cause': '근본 원인',
                'workaround': '임시 해결책', 'review_notes': '사후 검토 의견', 'group_id': '처리그룹', 'assignee_id': '담당자',
                'approver_ids': '승인자(쉼표로 구분)', 'implementation_plan': '작업 계획', 'backout_plan': '복구 계획', 'test_plan': '시험 계획',
                'planned_start': '작업 시작 예정', 'planned_end': '작업 종료 예정', 'override_reason': '일정 충돌 시 진행 사유', 'outcome': '결과(SUCCESSFUL·PARTIAL·FAILED)',
                'outcome_notes': '결과 설명', 'test_result': '시험 결과(PASS·FAIL)', 'test_notes': '시험 내용', 'actual_end': '실제 작업 종료', 'actual_start': '실제 작업 시작', 'satisfaction': '만족도(1~5)', 'comment': '의견',
                'hold_reason': '보류 사유', 'resume_on': '재개 예정일', 'title': '제목', 'description': '상세 내용', 'impact': '영향도', 'urgency': '긴급도',
                'condition': '확인한 상태', 'vendor': '수리 업체', 'cost': '비용', 'broadcast': '전파 여부', 'broadcast_message': '전파 내용', 'broadcast_reason': '전파하지 않는 사유', 'known_error': '알려진 오류 여부', 'resolution_kind': '해결 구분',
                'cab_skip_reason': 'CAB 심의를 하지 않는 사유(1·2등급)', 'emergency_kind': '긴급 기준', 'emergency_ref': '장애 번호 또는 근거', 'decide_by': '되돌리기 결정 시각',
                'cab_review': 'CAB 심의 여부', 'type': '변경 유형', 'pre_approved_id': '허용된 작업(단순 변경)', 'emergency_reason': '긴급 사유(긴급 변경)', 'start_report': '착수 보고 · 누구에게, 언제(긴급 변경)'}
LEVELS = [('1', '높음'), ('2', '보통'), ('3', '낮음')]
YES_NO = [('Y', '예'), ('N', '아니오')]

INPUT_CHOICES = {'condition': [('GOOD', '정상'), ('DAMAGED', '파손'), ('UNUSABLE', '사용 불가')], 'type': [('NORMAL', '일반'), ('EMERGENCY', '긴급'), ('STANDARD', '단순')], 'impact': LEVELS, 'urgency': LEVELS, 'broadcast': [('Y', '전파함'), ('N', '전파 안 함')], 'known_error': YES_NO, 'cab_review': YES_NO,
                 'emergency_kind': [('INCIDENT', 'P1·P2 장애 복구'), ('SECURITY', '보안 취약점 조치'), ('LEGAL', '법규 기한')],
                 'resolution_kind': [('PERMANENT', '영구 해결'), ('RISK_ACCEPTED', '위험 수용')],
                 'hold_reason': list(HOLD_REASONS.items()), 'outcome': [('SUCCESSFUL', '성공'), ('PARTIAL', '부분 성공'), ('FAILED', '실패')],
                 'satisfaction': [('5', '5 · 매우 만족'), ('4', '4 · 만족'), ('3', '3 · 보통'), ('2', '2 · 불만족'), ('1', '1 · 매우 불만족')]}
INPUT_TYPES = {'resume_on': 'date', 'title': 'text', 'planned_start': 'datetime-local', 'planned_end': 'datetime-local', 'decide_by': 'datetime-local', 'actual_start': 'datetime-local'}

# operation -> (object key, payload key that names the action); used to apply signature options to the
# existing buttons and APIs, not only to no-code actions.
COMMAND_OPTIONS = {}
for _key, _actions in STATUS_ACTIONS.items():
    for _action, (_op, _field, _, _) in _actions.items():
        COMMAND_OPTIONS.setdefault(_op, (_key, _field))


def status_actions(key):
    return STATUS_ACTIONS.get(key, {})


def command_option(operation, data):
    """(object key, signature option) for an existing business command, or None."""
    entry = COMMAND_OPTIONS.get(operation)
    if not entry: return None
    key, field = entry
    if field is None:
        action = next((a for a, spec in STATUS_ACTIONS[key].items() if spec[0] == operation), None)
    else:
        action = data.get(field) if isinstance(data, dict) else None
        if action not in STATUS_ACTIONS[key] or STATUS_ACTIONS[key][action][0] != operation: return None
    return (key, 'STATUS:' + action) if action else None


def validate_inputs(key, action, inputs):
    """Inputs for a status action: literal text or {"dialog": "<dialog field key>"}."""
    if action not in status_actions(key): s.fail('INVALID_ACTION', '이 객체에서 지원하는 상태 변경 동작을 선택하십시오.')
    _, _, accepted, _ = STATUS_ACTIONS[key][action]
    if not isinstance(inputs, dict) or set(inputs) - set(accepted): s.fail('INVALID_ACTION', '상태 변경 입력은 ' + (', '.join(accepted) or '없음') + '만 지정할 수 있습니다.')
    result = {}
    for name, value in inputs.items():
        if isinstance(value, dict):
            s.check_fields(value, ['dialog'], ['dialog'])
            if not isinstance(value['dialog'], str): s.fail('INVALID_ACTION', '대화상자 항목 키를 확인하십시오.')
            result[name] = {'dialog': value['dialog']}
        elif isinstance(value, str) and 0 < len(value) <= 2000: result[name] = value
        else: s.fail('INVALID_ACTION', INPUT_LABELS.get(name, name) + ' 입력을 확인하십시오.')
    return result


def resolve_inputs(inputs, dialog_values):
    result = {}
    for name, value in inputs.items():
        if isinstance(value, dict):
            raw = (dialog_values or {}).get(value['dialog'])
            if raw not in (None, '', []): result[name] = ','.join(map(str, raw)) if isinstance(raw, list) else str(raw)
        else: result[name] = value
    return result


def change_status(actor, key, obj, action, inputs, request_id=None):
    """Run the object's business command for `action` as `actor`. Raises BusinessError on any refusal."""
    from .object_security import require_signature
    from .objects import is_custom
    if is_custom(key):  # custom objects: the configured transition itself (K3, ADR-045)
        from .statemachine import run
        result = run(actor, key, obj, action, request_id)
        obj.refresh_from_db()
        return result
    if action not in status_actions(key): s.fail('INVALID_ACTION', '이 객체에서 지원하지 않는 상태 변경입니다.')
    operation, field, accepted, required = STATUS_ACTIONS[key][action]
    from .stages import DESIGNATES, engine_moves, follow
    engine = engine_moves(key, obj.id)
    # a workflow may name the approvers in its own steps instead of here
    from .incident_rules import unasked
    off = unasked(obj, key) if key == 'CHANGE' else ()
    missing = [INPUT_LABELS.get(n, n) for n in required if not inputs.get(n) and n not in off and not (engine and n in DESIGNATES)]
    if missing: s.fail('REQUIRED_FIELD', ', '.join(missing) + ' 입력이 필요합니다.')
    require_signature(actor, key, 'STATUS:' + action, obj)
    obj.refresh_from_db(fields=['row_version'])
    payload = {k: v for k, v in inputs.items() if k in accepted}
    if isinstance(payload.get('approver_ids'), str): payload['approver_ids'] = [x.strip() for x in payload['approver_ids'].split(',') if x.strip()]
    payload['expected_version'] = obj.row_version
    if field: payload[field] = action
    if not engine: s.authorize_command(actor, operation, obj.id)
    from .statemachine import guard
    guard(actor, operation, payload, obj.id)  # no-code actions and workflows obey the configured state machine too
    result, _ = s.mutate(actor, operation, payload, request_id or uuid.uuid4(), obj.id, None)
    follow(actor, key, obj.id)
    obj.refresh_from_db()
    return result
