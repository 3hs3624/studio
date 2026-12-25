"""REST endpoints for ITSM work handling (ADR-018) and stage actions (ADR-063):
/api/v1/itsm/<incidents|requests|problems|changes>/<id>/<assign|transfer|decisions|knowledge|knowledge-links|major|children|security|priority|finish|duplicate|hold|rework|correct|correction>."""
from django.http import JsonResponse

from .api import endpoint, body
from . import services as s, itsm_flow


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
