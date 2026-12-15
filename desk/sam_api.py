"""REST endpoints for software asset management, reports and HR sync (roadmap phase F, ADR-010)."""
from .api import endpoint, command, query
from . import services as s, sam, reports, hr_sync
from .models import Entitlement, HRSyncRun, LicenseAssignment, SoftwareInstall, SoftwareProduct, SoftwareRule


@endpoint(['GET', 'POST'])
def products(request):
    if request.method == 'POST': return command(request, 'sam_product')
    sam.require_manager(request.actor)
    return {'items': [sam.product_data(x) for x in SoftwareProduct.objects.filter(organization=request.actor.organization).order_by('publisher', 'name', 'version')]}


@endpoint(['POST'])
def product(request, id):
    return command(request, 'sam_product', id)


@endpoint(['GET', 'POST'])
def rules(request):
    if request.method == 'POST': return command(request, 'sam_rule')
    sam.require_manager(request.actor)
    rows = SoftwareRule.objects.filter(organization=request.actor.organization).select_related('product').order_by('priority', 'pattern')
    return {'items': [{'id': str(r.id), 'pattern': r.pattern, 'version_prefix': r.version_prefix, 'priority': r.priority, 'active': r.active,
                       'product': sam.product_data(r.product)} for r in rows]}


@endpoint(['GET', 'POST'])
def installs(request):
    if request.method == 'POST': return command(request, 'sam_install')
    sam.require_manager(request.actor)
    params = query(request, ['cursor', 'limit', 'unmatched'])
    qs = SoftwareInstall.objects.filter(organization=request.actor.organization).select_related('ci', 'product')
    if params.get('unmatched') == '1': qs = qs.filter(product__isnull=True)
    return s.page(request.actor, qs, params, lambda x: {'id': str(x.id), 'ci': x.ci.ci_no, 'raw_name': x.raw_name, 'raw_version': x.raw_version,
                                                         'product': sam.product_data(x.product)['label'] if x.product_id else None,
                                                         'source': x.source, 'last_seen_at': x.last_seen_at.isoformat()}, 'sam-installs')


@endpoint(['GET', 'POST'])
def entitlements(request):
    if request.method == 'POST': return command(request, 'sam_entitlement')
    sam.require_manager(request.actor)
    return {'items': [sam.entitlement_data(e) for e in Entitlement.objects.filter(organization=request.actor.organization).select_related('contract').order_by('-starts_on')[:500]]}


@endpoint(['POST'])
def entitlement(request, id):
    return command(request, 'sam_entitlement', id)


@endpoint(['GET', 'POST'])
def assignments(request):
    if request.method == 'POST': return command(request, 'sam_assign')
    sam.require_manager(request.actor)
    rows = LicenseAssignment.objects.filter(organization=request.actor.organization, revoked_at__isnull=True).select_related('entitlement__product', 'person', 'ci')
    return {'items': [assignment_data(a) for a in rows.order_by('-created_at')[:500]]}


def assignment_data(a):
    return {'id': str(a.id), 'product': sam.product_data(a.entitlement.product)['label'], 'entitlement': str(a.entitlement_id),
            'person': a.person.display_name if a.person_id else None, 'ci': a.ci.ci_no if a.ci_id else None, 'reason': a.reason,
            'created_at': a.created_at.isoformat()}


@endpoint(['POST'])
def revoke(request, id):
    return command(request, 'sam_revoke', id)


@endpoint(['GET'])
def position(request):
    sam.require_manager(request.actor)
    return sam.position(request.actor.organization)


@endpoint(['GET', 'POST'])
def report_list(request):
    if request.method == 'POST': return command(request, 'rpt_save')
    return {'datasets': reports.available(request.actor),
            'items': [reports.definition_data(d, request.actor) for d in reports.visible(request.actor).order_by('code')[:200]]}


@endpoint(['GET', 'POST'])
def report(request, id):
    if request.method == 'POST': return command(request, 'rpt_save', id)
    d = reports.get(request.actor, id)
    return {**reports.definition_data(d, request.actor), 'runs': [reports.run_data(r, False) for r in d.runs.select_related('actor').order_by('-created_at')[:20]]}


@endpoint(['GET'])
def report_designer(request):
    """Report designer catalogue (ADR-031): objects the person may report on, or, with ?object=KEY, the
    attributes they may group/measure/filter on and the saved conditions usable for that object."""
    from . import report_designer as rd
    params = query(request, ['object'])
    p = request.actor
    if not params.get('object'): return {'objects': rd.objects_for(p)}
    key = params['object']
    if key not in {o['key'] for o in rd.objects_for(p)}: s.fail('FORBIDDEN', '이 업무 객체의 보고서를 만들 권한이 없습니다.', 403)
    return {'object': key, 'fields': rd.fields_for(p, key), 'conditions': rd.conditions_for(p, key)}


@endpoint(['POST'])
def report_run(request, id):
    return command(request, 'rpt_run', id)


@endpoint(['GET'])
def report_result(request, id, run):
    d = reports.get_results(request.actor, id)
    r = d.runs.select_related('actor').filter(id=s.identifier(run)).first()
    if not r: s.fail('NOT_FOUND', '실행 결과를 찾을 수 없습니다.', 404)
    return reports.run_data(r)


@endpoint(['GET', 'POST'])
def hr(request):
    if request.method == 'POST': return command(request, 'hr_sync')
    hr_sync.authorize(request.actor, 'hr_sync', None)
    return {'items': [hr_sync.run_data(r) for r in HRSyncRun.objects.filter(organization=request.actor.organization).select_related('actor').order_by('-created_at')[:50]]}
