"""REST endpoints for service desk common functions (ADR-022)."""
from .api import endpoint, command, query
from . import services as s, service_desk as sd


@endpoint(['GET', 'POST'])
def request_priority(request, id):
    if request.method == 'POST': return command(request, 'sd_priority', id)
    from .catalog import get_request
    t = get_request(request.actor, id)
    return {'ticket_id': str(t.id), 'priority': sd.priority_of(t)}


@endpoint(['GET', 'POST'])
def rules(request):
    if request.method == 'POST': return command(request, 'sd_rule_create')
    if not sd.can_rules(request.actor): s.fail('FORBIDDEN', '자동 할당 규칙은 서비스 관리자가 관리합니다.', 403)
    query(request, [])
    from .models import AssignmentRule
    rows = AssignmentRule.objects.filter(organization=request.actor.organization).select_related('group', 'assignee', 'department').order_by('object_key', 'order', 'created_at')
    return {'items': [sd.rule_data(r) for r in rows]}


@endpoint(['POST'])
def rule(request, id):
    return command(request, 'sd_rule_update', id)


@endpoint(['GET', 'POST'])
def feedback(request):
    if request.method == 'POST': return command(request, 'fb_create')
    params = query(request, ['cursor', 'limit', 'status', 'kind'])
    qs = sd.feedback_query(request.actor)
    for key, values in (('status', sd.FEEDBACK_LABELS), ('kind', sd.FEEDBACK_KINDS)):
        if params.get(key):
            if params[key] not in values: s.fail('INVALID_QUERY', f'{key} 값을 확인하십시오.', 400)
            qs = qs.filter(**{key: params[key]})
    return s.page(request.actor, qs.order_by('-created_at', '-id'), params, lambda f: sd.feedback_data(request.actor, f), 'feedback')


@endpoint(['GET'])
def feedback_item(request, id):
    return sd.feedback_data(request.actor, sd.feedback_get(request.actor, id), True)


@endpoint(['POST'])
def feedback_action(request, id):
    return command(request, 'fb_action', id)


@endpoint(['GET'])
def cti_lookup(request):
    """Caller lookup for CTI middleware (ADR-025), with the agent's own session."""
    from . import cti
    params = query(request, ['ani'])
    return cti.lookup(request.actor, params.get('ani', ''), request.request_id)
