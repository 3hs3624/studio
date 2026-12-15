"""REST endpoints for the CMDB: CIs, relations, discovery sources, reconciliation, impact and baselines (ADR-008)."""
from .api import endpoint, command, query
from . import services as s, cmdb
from .models import CIBaseline, DiscoverySource, ReconciliationConflict, ReconciliationRun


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
