"""REST endpoints for the CMDB: CIs, relations, discovery sources, reconciliation, impact and baselines (ADR-008)."""
from django.views.decorators.csrf import csrf_exempt

from .api import endpoint, command, query, body, error
from . import services as s, cmdb
from .models import CIBaseline, DiscoverySource, ReconciliationConflict, ReconciliationRun
from .inbound import guarded


@endpoint(['GET', 'POST'])
def cis(request):
    if request.method == 'POST': return command(request, 'cmdb_ci_create')
    cmdb.require_reader(request.actor)
    params = query(request, ['cursor', 'limit', 'status', 'type', 'q'])
    qs = cmdb.ci_query(request.actor)
    for key in ('status', 'type'):
        if params.get(key): qs = qs.filter(**{key: params[key]})
    if params.get('q'): qs = qs.filter(name__icontains=params['q'][:200]) | qs.filter(ci_no__icontains=params['q'][:200])
    return s.page(request.actor, qs, params, lambda x: cmdb.ci_data(request.actor, x), 'cmdb-cis')


@endpoint(['GET', 'POST'])
def ci(request, id):
    if request.method == 'POST': return command(request, 'cmdb_ci_update', id)
    cmdb.require_reader(request.actor)
    return cmdb.ci_data(request.actor, cmdb.get_ci(request.actor, id), True)


@endpoint(['GET'])
def impact(request, id):
    cmdb.require_reader(request.actor)
    params = query(request, ['direction', 'depth'])
    try: depth = int(params.get('depth', 4))
    except ValueError: s.fail('INVALID_DEPTH', 'depth는 정수입니다.', 400)
    return cmdb.impact(request.actor, cmdb.get_ci(request.actor, id), params.get('direction', 'impacted'), depth)


@endpoint(['POST'])
def relations(request):
    return command(request, 'cmdb_relation')


@endpoint(['GET', 'POST'])
def sources(request):
    if request.method == 'POST': return command(request, 'cmdb_source')
    cmdb.require_reader(request.actor)
    return {'items': [cmdb.source_data(x) for x in DiscoverySource.objects.filter(organization=request.actor.organization).order_by('priority', 'code')]}


@endpoint(['GET', 'POST'])
def reconcile(request):
    if request.method == 'POST': return command(request, 'cmdb_import')
    cmdb.require_manager(request.actor)
    rows = ReconciliationRun.objects.filter(organization=request.actor.organization).select_related('source', 'actor').order_by('-created_at')[:50]
    return {'items': [{'id': str(r.id), 'source': r.source.code, 'actor': r.actor.display_name, 'dry_run': r.dry_run, 'counts': r.counts,
                       'errors': r.errors[:20], 'created_at': r.created_at.isoformat()} for r in rows]}


@endpoint(['GET'])
def conflicts(request):
    cmdb.require_manager(request.actor)
    params = query(request, ['cursor', 'limit', 'status', 'kind'])
    qs = ReconciliationConflict.objects.filter(organization=request.actor.organization, status=params.get('status', 'OPEN')).select_related('source', 'ci')
    if params.get('kind'): qs = qs.filter(kind=params['kind'])
    return s.page(request.actor, qs, params, cmdb.conflict_data, 'cmdb-conflicts')


@endpoint(['POST'])
def conflict(request, id):
    return command(request, 'cmdb_conflict', id)


@endpoint(['POST'])
def check(request, id):
    return command(request, 'cmdb_check', id)


@endpoint(['GET', 'POST'])
def review(request):
    """The round of 구성 정보 확인: the open one and the past ones; POST starts or ends one."""
    if request.method == 'POST': return command(request, 'cmdb_review')
    from . import resource_steps as steps
    from .models import CIReview
    cmdb.require_reader(request.actor)
    return {'items': [steps.review_data(x) for x in CIReview.objects.filter(organization=request.actor.organization).order_by('-created_at')[:12]]}


@endpoint(['GET', 'POST'])
def failed_updates(request):
    """Values of closed changes that could not be written to their CI (ADR-082); POST applies one again or drops it."""
    if request.method == 'POST': return command(request, 'wo_ci_failed')
    from . import change_work as cw
    cmdb.require_manager(request.actor)
    return {'items': [dict(id=str(u.id), change=u.change.number, ci=u.ci.ci_no, attribute=u.attribute, proposed=u.proposed, reason=u.note) for u in cw.failed_updates(request.actor)[:200]]}


@endpoint(['POST'])
def merge(request):
    return command(request, 'cmdb_merge')


@endpoint(['GET', 'POST'])
def baselines(request):
    if request.method == 'POST': return command(request, 'cmdb_baseline')
    cmdb.require_reader(request.actor)
    return {'items': [cmdb.baseline_data(b) for b in CIBaseline.objects.filter(organization=request.actor.organization).select_related('created_by').order_by('-created_at')[:100]]}


@endpoint(['GET'])
def baseline_compare(request, id):
    cmdb.require_reader(request.actor)
    params = query(request, ['with'])
    org = request.actor.organization
    base = CIBaseline.objects.filter(organization=org, id=s.identifier(id)).select_related('created_by').first()
    if not base: s.fail('NOT_FOUND', '기준선을 찾을 수 없습니다.', 404)
    other = None
    if params.get('with') not in (None, '', 'current'):
        other = CIBaseline.objects.filter(organization=org, id=s.identifier(params['with'])).select_related('created_by').first()
        if not other: s.fail('NOT_FOUND', '비교할 기준선을 찾을 수 없습니다.', 404)
    return cmdb.compare(request.actor, base, other)


@endpoint(['GET', 'POST'])
def type_attributes(request):
    """CI base items and per-type attribute definitions (ADR-023)."""
    if request.method == 'POST': return command(request, 'cmdb_type_attr_create')
    cmdb.require_reader(request.actor)
    params = query(request, ['ci_type'])
    from . import ci_attributes
    from .models import CiTypeAttribute
    ci_attributes.ensure(request.actor.organization)
    if 'ci_type' in params: rows = ci_attributes.definitions(request.actor.organization, params['ci_type'], active=False)
    else: rows = CiTypeAttribute.objects.filter(organization=request.actor.organization).order_by('ci_type', 'order', 'key')
    return {'items': [ci_attributes.data(d) for d in rows]}


@endpoint(['POST'])
def type_attribute(request, id):
    return command(request, 'cmdb_type_attr_update', id)


def _collector_token(request, op, target=None):
    from django.http import JsonResponse
    from . import discovery
    data = body(request)
    result, status = s.execute(request.actor, op, data, request.headers.get('Idempotency-Key'), request.request_id, target)
    # The token is issued after the idempotent response is stored, so a replay never returns it.
    token = discovery.issue_token(request.actor, result['id'])
    return JsonResponse({**result, 'token': token, 'issued': True} if token else result, status=status)


@endpoint(['GET', 'POST'])
def collectors(request, id=None):
    """CI auto-discovery collectors (ADR-028). Tokens are shown once, when issued."""
    from . import discovery
    from .models import DiscoveryCollector
    if request.method == 'POST': return _collector_token(request, 'dc_update' if id else 'dc_create', id)
    discovery._require(request.actor)
    query(request, [])
    if id: return discovery.collector_data(discovery.get_collector(request.actor, id))
    rows = DiscoveryCollector.objects.filter(organization=request.actor.organization).select_related('run_as', 'source', 'last_run').order_by('code')
    return {'items': [discovery.collector_data(c) for c in rows], 'adapters': [{'id': x.plugin_id, 'name': x.name} for x in discovery.adapters()]}


@csrf_exempt
@guarded('DISCOVERY', 'collector_id')
def discovery_receive(request, collector_id):
    """Machine endpoint: a discovery tool pushes CI records with the collector's bearer token. Never cookie-authenticated."""
    from django.http import JsonResponse
    from . import discovery
    try:
        if request.method != 'POST': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        from .inbound import bearer
        token = bearer(request)
        result, status = discovery.receive(collector_id, token, request.body, getattr(request, 'request_id', ''))
        return JsonResponse(result, status=status)
    except s.BusinessError as exc:
        return error(request, exc.code, exc.message, exc.status)
    except (ValueError, TypeError, KeyError):
        return error(request, 'INVALID_PAYLOAD', 'JSON 입력을 확인하십시오.', 400)
