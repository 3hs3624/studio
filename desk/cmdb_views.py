"""Server-rendered CMDB pages: CI register, reconciliation queue, impact analysis and baselines (ADR-008)."""
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.shortcuts import render

from . import assets, cmdb, lookups, policies, resource_rules, resource_steps as steps, services as s
from .models import CIBaseline, CIReview, DiscoverySource, ReconciliationConflict, ReconciliationRun
from .views import context

KIND_LABELS = {'AMBIGUOUS': '식별 모호', 'ATTRIBUTE': '속성 충돌', 'DUPLICATE': '중복 의심', 'NEW': '새 항목', 'RELATION': '관계 차이', 'FAILED': '수집 실패', 'MISSING': '확인 안 됨', 'CHECK': '확인에서 차이'}
STATUS_LABELS = {'ACTIVE': '가동', 'INACTIVE': '중지', 'RETIRED': '폐기', 'MERGED': '병합됨'}


def _render(request, template, build):
    try:
        c = context(request)
        cmdb.require_reader(c['actor'])
        c.update(is_cmdb_manager=cmdb.manager(c['actor']), kind_labels=KIND_LABELS, ci_status_labels=STATUS_LABELS,
                 relation_types=list(cmdb.relation_types(c['actor'].organization).items()))
        build(c, c['actor'])
        return render(request, 'desk/' + template, c)
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)


@login_required
def home(request):
    def build(c, p):
        qs = cmdb.ci_query(p)
        q = request.GET.get('q', '')[:200]
        status = request.GET.get('status', '')
        if q: qs = qs.filter(name__icontains=q) | qs.filter(ci_no__icontains=q)
        if status in STATUS_LABELS: qs = qs.filter(status=status)
        params = {k: v for k, v in request.GET.dict().items() if k in ('cursor', 'limit')}
        c.update(s.page(p, qs, params, lambda x: cmdb.ci_data(p, x), 'cmdb-home'), q=q, status=status,
                 sources=[cmdb.source_data(x) for x in DiscoverySource.objects.filter(organization=p.organization).order_by('priority', 'code')],
                 baselines=[cmdb.baseline_data(b) for b in CIBaseline.objects.filter(organization=p.organization).select_related('created_by').order_by('-created_at')[:20]])
        reviews = list(CIReview.objects.filter(organization=p.organization).order_by('-created_at')[:5])
        c.update(reviews=[steps.review_data(x) for x in reviews], review_on=policies.value(p.organization, 'ci.review', 'months') != '0')
        if reviews and not reviews[0].closed_at: c.update(review=c['reviews'][0], unchecked=steps.unchecked(reviews[0]).order_by('ci_no')[:50])
        if c['is_cmdb_manager']:
            c.update(asset_options=lookups.options(p, 'asset'), ci_types=cmdb.type_choices(p.organization), owner_needed=resource_rules.owner_needed(p.organization), **cmdb.registration(p))
            c.update(change_only=resource_rules.change_only(p.organization), conflicts=[dict(cmdb.conflict_data(x), changes=resource_rules.running_changes(p, x.ci) if x.ci_id and x.kind in ('ATTRIBUTE', 'RELATION') else []) for x in ReconciliationConflict.objects.filter(organization=p.organization, status='OPEN').select_related('source', 'ci').order_by('created_at')[:50]],
                     runs=ReconciliationRun.objects.filter(organization=p.organization).select_related('source', 'actor').order_by('-created_at')[:10])
            from . import discovery
            from .models import DiscoveryCollector
            from .permissions import people_with
            c.update(collectors=[discovery.collector_data(x) for x in DiscoveryCollector.objects.filter(organization=p.organization)
                                 .select_related('run_as', 'source', 'last_run').order_by('code')],
                     discovery_adapters=discovery.adapters(), collector_people=people_with(p.organization, 'cmdb.manage'))
    return _render(request, 'cmdb.html', build)


@login_required
def ci_detail(request, id):
    def build(c, p):
        item = cmdb.get_ci(p, id)
        review = steps.open_review(p.organization)
        if review and item.status in steps.LIVE: c.update(review=steps.review_data(review), check=review.checks.filter(ci=item).select_related('actor').first(), check_labels=steps.RESULTS)
        c.update(linked_asset=item.asset, asset_visible=item.asset_id and assets.query(p).filter(id=item.asset_id).exists())
        c.update(change_only=resource_rules.change_only(p.organization), changes=resource_rules.running_changes(p, item), item=cmdb.ci_data(p, item, True), impacted=cmdb.impact(p, item, 'impacted', 4), dependencies=cmdb.impact(p, item, 'dependencies', 4),
                 others=[x for x in cmdb.ci_query(p).exclude(status='MERGED').exclude(id=item.id).order_by('ci_no')[:500]])
    return _render(request, 'cmdb-ci.html', build)


@login_required
def baseline(request, id):
    def build(c, p):
        base = CIBaseline.objects.filter(organization=p.organization, id=id).select_related('created_by').first()
        if not base: s.fail('NOT_FOUND', '기준선을 찾을 수 없습니다.', 404)
        other_id = request.GET.get('with', '')
        other = CIBaseline.objects.filter(organization=p.organization, id=s.identifier(other_id)).select_related('created_by').first() if other_id else None
        c.update(diff=cmdb.compare(p, base, other), base=base, other=other,
                 baselines=CIBaseline.objects.filter(organization=p.organization).exclude(id=base.id).order_by('-created_at')[:50])
    return _render(request, 'cmdb-baseline.html', build)
