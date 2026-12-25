"""REST endpoints for service level management (ADR-021)."""
from django.utils import timezone

from .api import endpoint, command, query
from . import services as s, slm


@endpoint(['GET', 'POST'])
def contracts(request):
    if request.method == 'POST': return command(request, 'slm_create')
    slm.require_read(request.actor)
    params = query(request, ['cursor', 'limit', 'status', 'code'])
    qs = slm.query(request.actor)
    if params.get('status'):
        if params['status'] not in slm.STATUS_LABELS: s.fail('INVALID_STATUS', '상태를 확인하십시오.')
        qs = qs.filter(status=params['status'])
    if params.get('code'): qs = qs.filter(code=params['code'])
    return s.page(request.actor, qs.order_by('-created_at', '-id'), params, lambda c: slm.data(request.actor, c), 'slm_contracts')


@endpoint(['GET'])
def contract(request, id):
    slm.require_read(request.actor)
    return slm.data(request.actor, slm.get(request.actor, id), True)


OPS = {'update': 'slm_update', 'actions': 'slm_action', 'services': 'slm_node', 'kpis': 'slm_kpi', 'remove': 'slm_remove',
       'aggregate': 'slm_aggregate', 'results': 'slm_result', 'renew': 'slm_renew', 'evaluations': 'slm_eval_start'}


@endpoint(['GET', 'POST'])
def contract_command(request, id, action):
    if action not in OPS: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    if request.method == 'GET':
        if action != 'results': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
        slm.require_read(request.actor)
        c = slm.get(request.actor, id)
        params = query(request, ['year'])
        year = _year(params)
        from .models import SlaKpiResult
        rows = SlaKpiResult.objects.filter(contract_kpi__contract=c, period_end__year=year).select_related('contract_kpi__kpi').order_by('period_start')
        return {'items': [result_data(r) for r in rows]}
    return command(request, OPS[action], id)


def _year(params):
    try:
        year = int(params.get('year') or timezone.localdate().year)
        if not 2000 <= year <= 2100: raise ValueError
    except ValueError:
        s.fail('INVALID_QUERY', 'year는 2000~2100입니다.', 400)
    return year


def result_data(r):
    d = slm._dec
    return dict(id=str(r.id), line_id=str(r.contract_kpi_id), kpi=r.contract_kpi.kpi.code, period_start=r.period_start.isoformat(),
                period_end=r.period_end.isoformat(), value=d(r.value), numerator=d(r.numerator), denominator=d(r.denominator), score=d(r.score),
                level=r.level, source=r.source, note=r.note, evidence=r.evidence, excluded=r.excluded, updated_at=r.updated_at.isoformat())


@endpoint(['GET'])
def live_board(request):
    """Realtime SLM (ADR-032): current-period KPI status of every active contract."""
    from . import slm_live
    query(request, [])
    return slm_live.board(request.actor)


@endpoint(['GET'])
def live(request, id):
    from . import slm_live
    query(request, [])
    return slm_live.contract_live(request.actor, id)


@endpoint(['GET'])
def scores(request, id):
    slm.require_read(request.actor)
    c = slm.get(request.actor, id)
    year = _year(query(request, ['year']))
    months, total = slm.month_scores(c, year)
    return {'year': year, 'score': slm._dec(total), 'grade': slm.grade(total),
            'months': [dict(month=f'{year:04d}-{m:02d}', score=slm._dec(v['score']), coverage=slm._dec(v['coverage']), grade=slm.grade(v['score']))
                       for m, v in sorted(months.items())]}


@endpoint(['GET', 'POST'])
def kpis(request):
    if request.method == 'POST': return command(request, 'slm_kpidef_create')
    slm.require_read(request.actor)
    query(request, [])
    slm.ensure(request.actor.organization)
    from .models import SlaKpiDefinition
    return {'items': [slm.kpi_data(k) for k in SlaKpiDefinition.objects.filter(organization=request.actor.organization).order_by('code')],
            'metrics': [dict(code=k, name=v[0], unit=v[1], direction=v[2], formula=v[4]) for k, v in slm.METRICS.items()]}


@endpoint(['POST'])
def kpi(request, id):
    return command(request, 'slm_kpidef_update', id)


# ---- monthly evaluation (ADR-070) ----

EVALUATION_OPS = {'actions': 'slm_eval_action', 'results': 'slm_eval_result', 'aggregate': 'slm_eval_aggregate', 'exclusions': 'slm_eval_exclude',
                  'corrections': 'slm_eval_correct', 'improvements': 'slm_eval_improve', 'improvement-results': 'slm_eval_improved', 'report': 'slm_eval_report'}


@endpoint(['GET'])
def evaluations(request):
    from . import slm_evaluation as ev
    slm.require_read(request.actor)
    params = query(request, ['cursor', 'limit', 'status', 'month', 'contract'])
    qs = ev.query(request.actor)
    if params.get('status'):
        if params['status'] not in ev.STATUS_LABELS: s.fail('INVALID_STATUS', '상태를 확인하십시오.')
        qs = qs.filter(status=params['status'])
    if params.get('month'):
        y, m = slm._month(params['month'])
        qs = qs.filter(month__year=y, month__month=m)
    if params.get('contract'): qs = qs.filter(contract_id=s.identifier(params['contract']))
    return s.page(request.actor, qs.order_by('-created_at', '-id'), params, lambda e: ev.data(request.actor, e), 'slm_evaluations')


@endpoint(['GET'])
def evaluation(request, id):
    from . import slm_evaluation as ev
    slm.require_read(request.actor)
    return ev.data(request.actor, ev.get(request.actor, id), True)


@endpoint(['POST'])
def evaluation_command(request, id, action):
    if action not in EVALUATION_OPS: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, EVALUATION_OPS[action], id)
