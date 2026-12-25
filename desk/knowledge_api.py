"""REST endpoints for knowledge management and incident broadcast (ADR-020)."""
from .api import endpoint, command, query
from . import services as s, knowledge as kb


@endpoint(['GET', 'POST'])
def articles(request):
    if request.method == 'POST': return command(request, 'kb_create')
    params = query(request, ['cursor', 'limit', 'q', 'kind', 'status'])
    if params.get('kind') and params['kind'] not in kb.KIND_LABELS: s.fail('INVALID_KIND', '지식 유형을 확인하십시오.')
    qs = kb.search(request.actor, params.get('q'), params.get('kind'))
    if params.get('status'): qs = qs.filter(status=params['status'])
    return s.page(request.actor, qs.order_by('-updated_at', '-id'), params, lambda a: kb.data(request.actor, a), 'knowledge')


@endpoint(['GET'])
def article(request, id):
    return kb.data(request.actor, kb.get(request.actor, id), True)


@endpoint(['POST'])
def article_command(request, id, action):
    ops = {'update': 'kb_update', 'actions': 'kb_action', 'ratings': 'kb_rate'}
    if action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, ops[action], id)


@endpoint(['GET', 'POST'])
def broadcasts(request, id):
    if request.method == 'POST': return command(request, 'brd_send', id)
    t = s.get_ticket(request.actor, id)
    if not (s.staff(request.actor, t) or s.manager(request.actor)): s.fail('FORBIDDEN', '장애 전파 이력 조회 권한이 없습니다.', 403)
    return {'items': [dict(id=str(b.id), message=b.message, recipients=b.recipients, group_ids=b.group_ids, person_ids=b.person_ids,
                           sent_by=s.person_data(b.sent_by), created_at=b.created_at.isoformat()) for b in kb.broadcasts(t)]}
