"""Pages of the service level menu (ADR-077): overall scores, services, KPI Pool and the monthly report."""
import json

from django.contrib.auth.decorators import login_required
from django.http import HttpResponse
from django.utils import timezone

from . import downloads, services as s, slm
from .models import SlaKpiDefinition, SlaServiceNode
from .sam_views import _render


def _year(request):
    raw, now = request.GET.get('year', ''), timezone.localdate().year
    return int(raw) if raw.isdigit() and 2000 <= int(raw) <= 2100 else now


def _page(request, build):
    def fill(c, p):
        slm.require_read(p)
        from .app_runtime import placed
        built = build(p)
        c.update(built, **placed(built.get('extra_sections', []), built.get('extra_commands', [])))
    return _render(request, 'slm-page.html', fill)


@login_required
def scores(request):
    """Score of every month for each contract that applies, and the indicators that missed their target last."""
    def build(p):
        from . import slm_evaluation as ev
        year, rows, missed = _year(request), [], []
        for c in slm.query(p).filter(status='ACTIVE').order_by('code'):
            months, total = slm.month_scores(c, year)
            rows.append([dict(text=f'{c.name} ({c.degree}차)', url=f'/slm/contracts/{c.id}'), c.customer or '-', *[slm._dec(months[m]['score']) if m in months else '-' for m in range(1, 13)],
                         f'{slm._dec(total)} · {slm.grade(total)}' if total is not None else '-'])
            last = ev.query(p).filter(contract=c, month__year=year).exclude(status__in=['COLLECT', 'RESULT_APPROVAL']).order_by('-month', '-revision').first()
            for line in ev.missed(last.lines) if last else []:
                missed.append([dict(text=f'{c.name} · {last.month:%Y-%m}', url=f'/slm/evaluations/{last.id}'), line['service'], line['kpi'], f"{line['value']} {line['unit']}", f"{line['target']} {line['unit']}", slm.LEVEL_LABELS[line['level']]])
        return dict(title='종합점수 현황', note='적용 중인 계약의 월 종합점수입니다. 확정한 평가는 확정한 점수를, 그 밖의 달은 지금까지의 실적으로 계산한 점수를 보입니다.', year=year, extra_commands=[], extra_sections=[
            dict(title=f'계약별 월 점수 ({year}년)', related=dict(kind='table', columns=['계약', '고객', *[f'{m}월' for m in range(1, 13)], '연 점수'], rows=rows, empty='적용 중인 계약이 없습니다.')),
            dict(title='최근 평가의 미달 지표', related=dict(kind='table', columns=['계약 · 월', '서비스', '지표', '실적', '목표', '판정'], rows=missed, empty='목표에 못 미친 지표가 없습니다.'))])
    return _page(request, build)


@login_required
def services(request):
    """The services that the contracts name, with the number of their indicators."""
    def build(p):
        nodes = SlaServiceNode.objects.filter(contract__in=slm.query(p).exclude(status='CLOSED'), level='SERVICE').select_related('contract', 'parent').order_by('contract__code', 'contract__degree', 'order')
        rows = [[dict(text=f'{n.contract.name} ({n.contract.degree}차)', url=f'/slm/contracts/{n.contract_id}'), slm.STATUS_LABELS[n.contract.status], n.parent.name if n.parent_id else '-', n.name, n.description or '-', n.kpis.count()] for n in nodes]
        return dict(title='서비스 목록', note='계약에 넣은 서비스입니다. 서비스는 작성 중인 계약의 화면에서 더하고, 적용한 계약은 다음 차수에서 바꿉니다.', extra_commands=[],
                    extra_sections=[dict(title='계약의 서비스', related=dict(kind='table', columns=['계약', '상태', '서비스그룹', '서비스', '설명', 'KPI'], rows=rows, empty='등록한 서비스가 없습니다.'))])
    return _page(request, build)


@login_required
def kpis(request):
    """KPI Pool: the indicators a contract can pick, how they are calculated, and the forms that change them."""
    def build(p):
        slm.ensure(p.organization)
        pool = list(SlaKpiDefinition.objects.filter(organization=p.organization).order_by('code'))
        section = dict(title='KPI Pool', add=['kpidef'], edit=[[f'kpidef_{k.code.lower()}'] for k in pool], related=dict(kind='table', columns=['코드', '지표', '측정', '주기', '단위', '방향', '산식', '사용'], empty='',
                       rows=[[k.code, k.name, slm.MEASURE_LABELS[k.measure], slm.PERIOD_LABELS[k.period], k.unit, slm.DIRECTION_LABELS[k.direction], k.formula or '-', '사용' if k.active else '중지'] for k in pool]))
        return dict(title='KPI Pool', note='계약의 KPI는 이 목록에서 고릅니다. 자동 집계 지표는 기록에서 매월 계산하고, 수기 지표는 월 평가에서 실적과 증빙을 입력합니다. 자동 집계의 계산식은 바꿀 수 없습니다.',
                    extra_sections=[section], extra_commands=_forms(pool) if slm.can_manage(p) else [])
    return _page(request, build)


def _forms(pool):
    chosen = lambda names: [dict(value=k, label=v) for k, v in names.items()]
    out = [dict(key='kpidef', label='KPI 등록', title='KPI Pool · 지표 등록', url='/api/v1/slm/kpis',
                inputs=[dict(key='measured', label='집계 방법', type='select', no_blank=True, required=True, extra_only=True,
                             options=[dict(value='MANUAL', label='수기 입력', extra={'measure': 'MANUAL'})]
                             + [dict(value=k, label=f'자동 집계 · {v[0]} ({v[1]})', extra={'measure': 'AUTO', 'metric': k}) for k, v in slm.METRICS.items()]),
                        dict(key='code', label='코드', type='text', code_target='sla_kpi', required=True), dict(key='name', label='지표명', type='text', required=True),
                        dict(key='unit', label='단위 (%, 점, 건, 시간 …)', type='text', required=True, value='%'),
                        dict(key='direction', label='방향 (자동 집계는 정해진 방향)', type='select', no_blank=True, required=True, options=chosen(slm.DIRECTION_LABELS)),
                        dict(key='period', label='측정 주기', type='select', no_blank=True, required=True, options=chosen(slm.PERIOD_LABELS)),
                        dict(key='formula', label='산식 · 측정 방법 (자동 집계는 비우면 기본 산식)', type='text'), dict(key='description', label='설명', type='textarea')])]
    for k in pool:
        out.append(dict(key=f'kpidef_{k.code.lower()}', label='저장', title=f'KPI · {k.name}', url=f'/api/v1/slm/kpis/{k.id}', constants=json.dumps({'expected_version': k.row_version}),
                        inputs=[dict(key='name', label='지표명', type='text', required=True, value=k.name),
                                dict(key='period', label='측정 주기', type='select', no_blank=True, required=True, options=chosen(slm.PERIOD_LABELS), value=k.period),
                                dict(key='formula', label='산식 · 측정 방법', type='text', value=k.formula), dict(key='active', label='사용', type='checkbox', value=k.active)]))
    return out


FILES = {'xlsx': 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'docx': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document'}


@login_required
def report(request, id, kind=None):
    """The monthly service report; the page prints as a PDF."""
    from . import slm_evaluation as ev, slm_report
    if kind is None:
        def build(c, p):
            slm.require_read(p)
            c.update(evaluation_id=id, r=slm_report.data(p, ev.get(p, id)))
        return _render(request, 'slm-report.html', build)
    try:
        p = s.actor_for(request.user)
        slm.require_read(p)
        if kind not in FILES: s.fail('NOT_FOUND', '엑셀이나 워드로 내려받을 수 있습니다.', 404)
        d = slm_report.data(p, ev.get(p, id))
    except s.BusinessError as exc:
        return HttpResponse(exc.message, status=exc.status)
    from .docx import document
    from .xlsx import workbook
    downloads.record(p, 'SERVICE_REPORT', f'월간 서비스 보고서 {d["month"]} ({kind})', 1, request)
    response = HttpResponse(workbook(slm_report.sheets(d)) if kind == 'xlsx' else document(slm_report.blocks(d)), content_type=FILES[kind])
    response['Content-Disposition'] = f'attachment; filename="service-report-{d["month"]}.{kind}"'
    response['Cache-Control'] = 'private, no-store'
    return response
