"""REST endpoints for ITSM work handling (ADR-018) and stage actions (ADR-063):
/api/v1/itsm/<incidents|requests|problems|changes>/<id>/<assign|transfer|decisions|knowledge|knowledge-links|major|children|security|priority|finish|duplicate|hold|rework|correct|correction>."""
from django.http import JsonResponse

from .api import endpoint, body
from . import services as s, itsm_flow


@endpoint(['POST'])
def groups(request, kind):
    """Several records of a list to another group: {group_id, reason, ids} or {group_id, reason, all: {conditions, mode, open}}."""
    from django.http import QueryDict
    from . import app_runtime, bulk_assign
    key, data = itsm_flow.API.get(kind), body(request)
    if key not in itsm_flow.ASSIGNABLE: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    if not bulk_assign.offered(request.actor, key, True): s.fail('FORBIDDEN', '배정 권한이 없습니다.', 403)
    s.check_fields(data, ['group_id', 'reason', 'ids', 'all'], ['group_id'])
    ids = data.get('ids')
    if 'all' in data:
        asked = data['all']
        if not isinstance(asked, dict) or ids is not None or not isinstance(asked.get('conditions', ''), str): s.fail('INVALID_SCHEMA', '고른 건을 확인하십시오.', 400)
        mode = asked.get('mode') or None
        if mode and mode not in app_runtime.screen(key).get('modes', {}): s.fail('INVALID_SCHEMA', '목록을 확인하십시오.', 400)
        params = {k: ','.join(v for v in values if v) for k, values in QueryDict(asked.get('conditions', '')).lists()}
        ids = bulk_assign.matching(request.actor, key, mode, bool(asked.get('open')), params)
    return bulk_assign.move(request.actor, key, ids, data['group_id'], data.get('reason'), request.headers.get('Idempotency-Key'), request.request_id)


@endpoint(['POST'])
def command(request, kind, id, action):
    ops = {'assign': 'itsm_assign', 'transfer': 'itsm_transfer', 'decisions': 'itsm_decide', 'knowledge': 'kb_register', 'knowledge-links': 'kb_link',
           'major': 'itsm_major', 'children': 'itsm_children', 'priority': 'itsm_priority', 'finish': 'itsm_finish', 'risk': 'itsm_risk', 'security': 'itsm_security',
           'duplicate': 'itsm_duplicate', 'hold': 'itsm_hold', 'rework': 'itsm_rework', 'correct': 'itsm_correct', 'correction': 'itsm_correction'}
    if kind not in itsm_flow.API or action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    data = body(request)
    data['object'] = itsm_flow.API[kind]
    result, status = s.execute(request.actor, ops[action], data, request.headers.get('Idempotency-Key'), request.request_id, id)
    return JsonResponse(result, status=status)
