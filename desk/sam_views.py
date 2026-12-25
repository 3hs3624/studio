"""Server-rendered pages for licenses, reports and HR sync (roadmap phase F, ADR-010)."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render

from . import downloads, services as s, sam, reports, hr_sync
from .models import ConfigurationItem, Contract, Entitlement, HRSyncRun, LicenseAssignment, Person, SoftwareInstall, SoftwareProduct, SoftwareRule
from .sam_api import assignment_data
from .views import context


def _render(request, template, build):
    try:
        c = context(request)
        build(c, c['actor'])
        return render(request, 'desk/' + template, c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def licenses(request):
    def build(c, p):
        sam.require_manager(p)
        org = p.organization
        c.update(position=sam.position(org),
                 products=[sam.product_data(x) for x in SoftwareProduct.objects.filter(organization=org).order_by('publisher', 'name', 'version')],
                 rules=SoftwareRule.objects.filter(organization=org).select_related('product').order_by('priority', 'pattern'),
                 entitlements=[{**sam.entitlement_data(e), 'label': sam.product_data(e.product)['label'], 'used': e.assignments.filter(revoked_at__isnull=True).count()}
                               for e in Entitlement.objects.filter(organization=org).select_related('product', 'contract').order_by('-starts_on')[:200]],
                 assignments=[assignment_data(a) for a in LicenseAssignment.objects.filter(organization=org, revoked_at__isnull=True).select_related('entitlement__product', 'person', 'ci').order_by('-created_at')[:200]],
                 unmatched=SoftwareInstall.objects.filter(organization=org, product__isnull=True).select_related('ci').order_by('raw_name')[:100],
                 contracts=Contract.objects.filter(organization=org).order_by('code'),
                 people=Person.objects.filter(organization=org, active=True).select_related('profile').order_by('profile__full_name')[:500],
                 cis=ConfigurationItem.objects.filter(organization=org, status='ACTIVE').order_by('ci_no')[:500])
    return _render(request, 'licenses.html', build)


@login_required
def report_list(request):
    def build(c, p):
        from . import report_designer
        objects = report_designer.objects_for(p)
        c.update(datasets=reports.available(p), designer_objects=objects, designer_buckets=report_designer.BUCKETS.items(),
                 designer_funcs=report_designer.FUNCS.items(), designer_charts=report_designer.CHARTS.items(), designer_sorts=report_designer.SORTS.items(), designer_layouts=report_designer.LAYOUTS.items(), reports=[reports.definition_data(d, p) for d in reports.visible(p).order_by('code')[:200]],
                 people=Person.objects.filter(organization=p.organization, active=True).select_related('profile').order_by('profile__full_name')[:500])
    return _render(request, 'reports.html', build)


@login_required
def report_detail(request, id):
    def build(c, p):
        d = reports.get(p, id)
        readable = reports.can_read(p, d.dataset, d.params)
        last = d.runs.select_related('actor').order_by('-created_at').first() if readable else None
        last = reports.run_data(last) if last else None
        from . import report_designer
        c.update(report=reports.definition_data(d, p), last=last, readable=readable,
                 chart=report_designer.chart(d.params, last) if d.dataset == 'DESIGNER' else None,
                 pivot=report_designer.crosstab(d.params, last) if d.dataset == 'DESIGNER' else None,
                 runs=[reports.run_data(r, False) for r in d.runs.select_related('actor').order_by('-created_at')[:20]])
    return _render(request, 'report-detail.html', build)


@login_required
def report_xlsx(request, id, run):
    try:
        p = context(request)['actor']
        d = reports.get_results(p, id)
        r = d.runs.filter(id=s.identifier(run), status='OK').first()
        if not r: s.fail('NOT_FOUND', '실행 결과를 찾을 수 없습니다.', 404)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
    downloads.record(p, 'REPORT', f'{d.name} (엑셀)', len(r.rows), request)
    response = HttpResponse(reports.xlsx_bytes(d, r), content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    response['Content-Disposition'] = f'attachment; filename="report-{d.code}-{r.created_at:%Y%m%d%H%M}.xlsx"'
    response['Cache-Control'] = 'no-store'
    return response


@login_required
def report_csv(request, id, run):
    try:
        p = context(request)['actor']
        d = reports.get_results(p, id)
        r = d.runs.filter(id=s.identifier(run), status='OK').first()
        if not r: s.fail('NOT_FOUND', '실행 결과를 찾을 수 없습니다.', 404)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
    downloads.record(p, 'REPORT', f'{d.name} (CSV)', len(r.rows), request)
    response = HttpResponse(reports.csv_bytes(r), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="report-{d.code}-{r.created_at:%Y%m%d%H%M}.csv"'
    response['Cache-Control'] = 'no-store'
    return response


@login_required
def slm_live(request):
    """Realtime SLM board (ADR-032); the page refreshes its numbers from /api/v1/slm/live every minute."""
    def build(c, p):
        from . import slm_live as live
        c.update(board=live.board(p))
    return _render(request, 'slm-live.html', build)


@login_required
def hr(request):
    def build(c, p):
        hr_sync.authorize(p, 'hr_sync', None)
        c.update(runs=[hr_sync.run_data(r) for r in HRSyncRun.objects.filter(organization=p.organization).select_related('actor').order_by('-created_at')[:30]])
    return _render(request, 'hr-sync.html', build)


@login_required
def cti(request):
    """CTI screen pop (ADR-025): caller lookup by number for service staff."""
    from . import cti as cti_module
    def build(c, p):
        if not cti_module.can_lookup(p): s.fail('FORBIDDEN', '발신자 조회는 서비스 담당자만 할 수 있습니다.', 403)
        ani = request.GET.get('ani', '')[:40]
        c.update(ani=ani, lookup=cti_module.lookup(p, ani, getattr(request, 'request_id', None)) if ani else None)
    return _render(request, 'cti.html', build)
