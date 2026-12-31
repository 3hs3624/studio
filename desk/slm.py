"""Service level management (SLM, ADR-021).

- SLA contract (계약) by revision (차수): renewal copies the service catalog and KPIs into the next 차수 as a draft;
  activating it closes the previous active 차수 of the same contract code.
- Service catalog in three levels: service group (1) → service (2) → KPI (3, a contract KPI line that picks an
  indicator from the KPI Pool and sets target, minimum level and weight).
- KPI Pool: reusable indicators. AUTO indicators are calculated from ITSM records by a built-in metric; MANUAL
  indicators (satisfaction surveys, report submission …) are entered by the service manager.
- Results per measurement period (month; quarter / year for such indicators). Monthly aggregation (manual command
  or the platform worker for the previous month) calculates AUTO indicators and never touches MANUAL results.
- Score per KPI: target met → 100, between minimum and target → 60..100 linear, below minimum → 0. Contract score
  for a month = weight-averaged score of the KPIs that have data; the year score averages the monthly scores.
"""
import calendar
import re
from datetime import date, datetime, time, timedelta
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from django.db import transaction
from django.db.models import Avg, Count, F, Max, Q
from django.utils import timezone

from . import numbers, services as s, tenancy
from .models import (ChangeRequest, Group, SlaContract, SlaContractKpi, SlaKpiDefinition, SlaKpiResult, SlaServiceNode,
                     SLAInstance, Ticket, TimelinessTarget, Incident, KPI_MEASURES, KPI_PERIODS)
from .slm_metrics import NOTES, STANDARD

STATUS_LABELS = {'DRAFT': '계약 작성', 'APPLYING': '계약 적용', 'ACTIVE': '적용 중', 'CLOSED': '종료', 'CANCELLED': '작성 취소'}
MEASURE_LABELS = {'AUTO': '자동 집계', 'MANUAL': '수기 입력'}
PERIOD_LABELS = {'MONTHLY': '월', 'QUARTERLY': '분기', 'YEARLY': '연'}
DIRECTION_LABELS = {'HIGHER': '높을수록 좋음', 'LOWER': '낮을수록 좋음'}
LEVEL_LABELS = {'MET': '목표 달성', 'MINIMUM': '최소 충족', 'BELOW': '미달', 'NODATA': '대상 없음', 'EXCLUDED': '제외'}
SCORING = {'LEVEL': '목표·최소 수준 (달성 100점, 최소~목표 60~100점)', 'RATIO': '비율 (실적 ÷ 목표 × 100, 최대 100점)'}
EVIDENCE = {'OPTIONAL': '선택', 'REQUIRED': '필수'}
EXCLUSIONS = {'DISASTER': '천재지변', 'CUSTOMER': '고객 사유', 'AGREED_WORK': '합의한 작업', 'MEASURE_ERROR': '측정 오류', 'DUPLICATE': '중복', 'OTHER': '기타'}
CODE = re.compile(r'[A-Z0-9][A-Z0-9_-]{1,39}')
MONTH = re.compile(r'(\d{4})-(\d{2})')
HUNDRED = Decimal('100')
TWO = Decimal('0.01')


# ---------------------------------------------------------------- built-in metrics (AUTO indicators)

def _bounds(start, end):
    """Local-time [start, end) datetimes for a date range (end inclusive)."""
    tz = timezone.get_current_timezone()
    return (timezone.make_aware(datetime.combine(start, time.min), tz), timezone.make_aware(datetime.combine(end + timedelta(days=1), time.min), tz))


def _ratio(met, total):
    return (Decimal(met), Decimal(total), (Decimal(met) * HUNDRED / Decimal(total)).quantize(TWO, ROUND_HALF_UP) if total else None)


def _tickets(org, kind, group):
    qs = Ticket.objects.filter(organization=org, type=kind)
    return qs.filter(group=group) if group else qs


def _inc_response(org, lo, hi, group):
    qs = SLAInstance.objects.filter(organization=org, response_completed_at__gte=lo, response_completed_at__lt=hi)
    if group: qs = qs.filter(ticket__group=group)
    return _ratio(qs.filter(response_completed_at__lte=F('response_due_at')).count(), qs.count())


def _inc_resolution(org, lo, hi, group):
    qs = SLAInstance.objects.filter(organization=org, resolved_at__gte=lo, resolved_at__lt=hi)
    if group: qs = qs.filter(ticket__group=group)
    return _ratio(qs.filter(resolved_at__lte=F('resolution_due_at')).count(), qs.count())


def _inc_mttr(org, lo, hi, group):
    qs = SLAInstance.objects.filter(organization=org, resolved_at__gte=lo, resolved_at__lt=hi).values_list('ticket__created_at', 'resolved_at')
    if group: qs = qs.filter(ticket__group=group)
    rows = list(qs)
    if not rows: return (Decimal(0), Decimal(0), None)
    hours = sum((b - a).total_seconds() for a, b in rows) / 3600
    return (Decimal(str(round(hours, 2))), Decimal(len(rows)), (Decimal(str(hours)) / len(rows)).quantize(TWO, ROUND_HALF_UP))


def _inc_count(org, lo, hi, group):
    n = _tickets(org, 'INCIDENT', group).filter(created_at__gte=lo, created_at__lt=hi).count()
    return (Decimal(n), None, Decimal(n))


def _inc_major(org, lo, hi, group):
    qs = Incident.objects.filter(ticket__organization=org, ticket__created_at__gte=lo, ticket__created_at__lt=hi, priority=1)
    if group: qs = qs.filter(ticket__group=group)
    n = qs.count()
    return (Decimal(n), None, Decimal(n))


def _sr_timely(org, lo, hi, group):
    qs = TimelinessTarget.objects.filter(organization=org, ticket__type='SERVICE_REQUEST', completed_at__gte=lo, completed_at__lt=hi, due_at__isnull=False)
    if group: qs = qs.filter(ticket__group=group)
    return _ratio(qs.filter(completed_at__lte=F('due_at')).count(), qs.count())


def _changes(org, group):
    qs = ChangeRequest.objects.filter(organization=org)
    return qs.filter(group=group) if group else qs


def _chg_success(org, lo, hi, group):
    qs = _changes(org, group).filter(status='CLOSED', actual_end__gte=lo, actual_end__lt=hi).exclude(outcome='')
    return _ratio(qs.filter(outcome='SUCCESSFUL').count(), qs.count())


def _chg_emergency(org, lo, hi, group):
    qs = _changes(org, group).filter(created_at__gte=lo, created_at__lt=hi)
    return _ratio(qs.filter(type='EMERGENCY').count(), qs.count())


# metric -> (label, unit, direction, calculation, formula)
METRICS = {
    'INC_RESPONSE_SLA': ('장애 응답 SLA 준수율', '%', 'HIGHER', _inc_response, '응답 기한 내 응답 건수 ÷ 기간 내 응답 건수 × 100'),
    'INC_RESOLUTION_SLA': ('장애 해결 SLA 준수율', '%', 'HIGHER', _inc_resolution, '해결 기한 내 해결 건수 ÷ 기간 내 해결 건수 × 100'),
    'INC_MTTR': ('장애 평균 복구 시간', '시간', 'LOWER', _inc_mttr, 'Σ(해결 시각 − 등록 시각) ÷ 해결 건수'),
    'INC_COUNT': ('장애 발생 건수', '건', 'LOWER', _inc_count, '기간 내 접수된 장애 건수'),
    'INC_MAJOR_COUNT': ('중대 장애(우선순위 1) 건수', '건', 'LOWER', _inc_major, '기간 내 접수된 우선순위 1 장애 건수'),
    'SR_TIMELINESS': ('서비스요청 적기 처리율', '%', 'HIGHER', _sr_timely, '처리 기한 내 완료 건수 ÷ 기간 내 완료 건수(기한 있는 건) × 100'),
    'CHG_SUCCESS': ('변경 성공률', '%', 'HIGHER', _chg_success, '성공 종료 변경 ÷ 결과가 기록된 종료 변경 × 100'),
    'CHG_EMERGENCY_RATIO': ('긴급 변경 비율', '%', 'LOWER', _chg_emergency, '긴급 변경 건수 ÷ 기간 내 등록 변경 건수 × 100'),
}
METRICS.update(STANDARD)  # K-01 ~ K-12 of the process standard; the package puts them into the KPI Pool
MANUAL_DEFAULTS = [('CSAT', '고객 만족도', '점', 'HIGHER', 'QUARTERLY', '만족도 조사 평균 점수(5점 척도)'),
                   ('REPORT_ONTIME', '정기 보고서 적기 제출률', '%', 'HIGHER', 'MONTHLY', '기한 내 제출 보고서 ÷ 제출 대상 보고서 × 100')]


def ensure(org):
    """Seed the KPI Pool with the built-in indicators the first time an organization opens SLM."""
    if SlaKpiDefinition.objects.filter(organization=org).exists(): return
    for code, (label, unit, direction, _, formula) in METRICS.items():
        if code in STANDARD: continue
        SlaKpiDefinition.objects.create(organization=org, code=code, name=label, measure='AUTO', metric=code, unit=unit, direction=direction, formula=formula)
    for code, label, unit, direction, period, formula in MANUAL_DEFAULTS:
        SlaKpiDefinition.objects.create(organization=org, code=code, name=label, measure='MANUAL', unit=unit, direction=direction, period=period, formula=formula)


# ---------------------------------------------------------------- access

def can_manage(p):
    return s.manager(p)


def require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '서비스 수준 관리 권한(서비스 관리자)이 필요합니다.', 403)


def confirms(p):
    """서비스 책임자: applies contracts, confirms and corrects evaluations (ADR-077)."""
    from .duties import may
    return may(p, 'SLA_CONFIRM')


def enters(p):
    """실적 입력자 or a service manager types the results of the manual indicators."""
    return can_manage(p) or s.has_permission(p, 'sla.enter')


def reads(p):
    return enters(p) or s.has_permission(p, 'sla.confirm')


def require_read(p):
    if not reads(p): s.fail('FORBIDDEN', '서비스 수준 관리 권한이 필요합니다.', 403)


def require_entry(p):
    if not enters(p): s.fail('FORBIDDEN', '실적을 입력할 권한이 없습니다.', 403)


def query(p):
    from .object_security import row_filter
    qs = SlaContract.objects.filter(organization=p.organization)
    if not reads(p): return qs.none()
    return row_filter(p, 'SLA_CONTRACT', qs)


def get(p, ident, lock=False):
    qs = query(p)
    if lock: qs = qs.select_for_update(of=('self',))
    row = qs.filter(id=ident).first()
    if not row: s.fail('NOT_FOUND', 'SLA 계약을 찾을 수 없습니다.', 404)
    return row


# ---------------------------------------------------------------- input helpers

def _date(data, key):
    value = data.get(key)
    try:
        parsed = date.fromisoformat(value)
        if parsed.isoformat() != value: raise ValueError
        return parsed
    except (TypeError, ValueError):
        s.fail('INVALID_FIELD', f'{key}는 YYYY-MM-DD 날짜입니다.')


def _number(data, key, minimum=None, maximum=None):
    value = data.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float, str)): s.fail('INVALID_FIELD', f'{key}는 숫자입니다.')
    try:
        d = Decimal(str(value).strip())
        if not d.is_finite(): raise InvalidOperation
    except InvalidOperation:
        s.fail('INVALID_FIELD', f'{key}는 숫자입니다.')
    if (minimum is not None and d < minimum) or (maximum is not None and d > maximum) or abs(d) >= Decimal('1e11'):
        s.fail('INVALID_FIELD', f'{key} 값의 범위를 확인하십시오.')
    return d.quantize(TWO, ROUND_HALF_UP)


def _month(value):
    m = MONTH.fullmatch(value or '') if isinstance(value, str) else None
    if not m or not 1 <= int(m.group(2)) <= 12: s.fail('INVALID_FIELD', '측정 월은 YYYY-MM 형식입니다.')
    return int(m.group(1)), int(m.group(2))


def _month_end(y, m):
    return date(y, m, calendar.monthrange(y, m)[1])


def period_for(kpi, y, m):
    """Measurement period that ends in month y-m for this indicator, or None (quarterly/yearly off-months)."""
    if kpi.period == 'MONTHLY': return date(y, m, 1), _month_end(y, m)
    if kpi.period == 'QUARTERLY': return (date(y, m - 2, 1), _month_end(y, m)) if m % 3 == 0 else None
    return (date(y, 1, 1), date(y, 12, 31)) if m == 12 else None


def _group(p, value):
    if value in (None, ''): return None
    g = Group.objects.filter(organization=p.organization, id=s.identifier(value), active=True).first()
    if not g: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    return g


# ---------------------------------------------------------------- scoring

def setting(organization, name):
    """A setting of the workflow of the monthly evaluation (ADR-070)."""
    from .stage_actions import profile
    return profile(organization, 'SLA_EVALUATION')[name]


def score(line, value, scoring=None):
    """(points, level). The level compares the value with the target and the minimum; the points come from the band table
    of the line, or else from the method the workflow sets."""
    if value is None: return None, 'NODATA'
    points, level = _by_level(line, value)
    if line.bands: return _by_band(line, value), level
    if (scoring or setting(line.organization, 'scoring')) == 'RATIO': return _by_ratio(line, value), level
    return points, level


def _by_ratio(line, value):
    part, whole = (value, line.target) if line.kpi.direction == 'HIGHER' else (line.target, value)
    if whole <= 0: return HUNDRED  # nothing to reach, or nothing happened where less is better
    return max(Decimal(0), min(HUNDRED, part * HUNDRED / whole)).quantize(TWO, ROUND_HALF_UP)


def _by_band(line, value):
    higher = line.kpi.direction == 'HIGHER'
    reached = [Decimal(points) for edge, points in line.bands if (value >= Decimal(edge) if higher else value <= Decimal(edge))]
    return max(reached, default=Decimal(0)).quantize(TWO, ROUND_HALF_UP)


def bands(raw, kpi):
    """The band table typed as `99.9=100, 99=80, 95=60`: value reached = points."""
    if raw in (None, ''): return None
    rows = []
    for part in s.text(dict(bands=raw), 'bands', 500).split(','):
        edge, mark, points = part.partition('=')
        if not mark: s.fail('INVALID_BANDS', '구간표는 "99.9=100, 99=80"처럼 값=점수를 쉼표로 적습니다.')
        rows.append((_number({'구간 값': edge}, '구간 값'), _number({'구간 점수': points}, '구간 점수', Decimal(0), HUNDRED)))
    rows.sort(reverse=kpi.direction == 'HIGHER')
    if len(rows) > 10 or len({e for e, _ in rows}) != len(rows) or any(a[1] <= b[1] for a, b in zip(rows, rows[1:])):
        s.fail('INVALID_BANDS', '구간표는 10개 이내이며, 더 좋은 값일수록 점수가 높아야 합니다.')
    return [[_dec(e), _dec(x)] for e, x in rows]


def bands_text(rows): return ', '.join(f'{e}={x}' for e, x in rows or [])


def _by_level(line, value):
    target, minimum = line.target, line.minimum
    higher = line.kpi.direction == 'HIGHER'
    met = value >= target if higher else value <= target
    if met: return HUNDRED, 'MET'
    within = value >= minimum if higher else value <= minimum
    if not within: return Decimal('0.00'), 'BELOW'
    span = (target - minimum) if higher else (minimum - target)
    gained = (value - minimum) if higher else (minimum - value)
    return (Decimal(60) + Decimal(40) * gained / span).quantize(TWO, ROUND_HALF_UP) if span else HUNDRED, 'MINIMUM'


def _save_result(line, start, end, values, source, actor=None, note='', evidence=''):
    numerator, denominator, value = values
    sc, level = score(line, value)
    row, created = SlaKpiResult.objects.get_or_create(organization=line.organization, contract_kpi=line, period_start=start,
                                                      defaults=dict(period_end=end, source=source))
    row.period_end, row.value, row.numerator, row.denominator = end, value, numerator, denominator
    if row.excluded: sc, level = None, 'EXCLUDED'
    else: row.note = note[:500]
    row.score, row.level, row.source, row.evidence, row.recorded_by = sc, level, source, evidence, actor
    if not created: row.row_version += 1
    row.save()
    return row


def aggregate_month(contract, y, m, actor=None):
    """Calculate the AUTO indicators of a contract for the periods ending in month y-m. Returns the result rows."""
    out = []
    month_start, month_end = date(y, m, 1), _month_end(y, m)
    if month_end < contract.starts_on or month_start > contract.ends_on: return out
    for line in contract.kpis.select_related('kpi', 'group').filter(kpi__measure='AUTO'):
        period = period_for(line.kpi, y, m)
        if not period or line.kpi.metric not in METRICS: continue
        start, end = max(period[0], contract.starts_on), min(period[1], contract.ends_on)
        lo, hi = _bounds(start, end)
        with tenancy.only(tenancy.of(contract)):  # the records of the customer the contract is with
            out.append(_save_result(line, period[0], period[1], METRICS[line.kpi.metric][3](contract.organization, lo, hi, line.group), 'AUTO', actor,
                                    NOTES[line.kpi.metric](contract.organization, lo, hi, line.group) if line.kpi.metric in NOTES else ''))
    return out


def month_scores(contract, year):
    """Contract score per month of a year: weight-averaged KPI scores of the periods that end in that month."""
    lines = {l.id: l for l in contract.kpis.all()}
    results = SlaKpiResult.objects.filter(contract_kpi__contract=contract, period_end__year=year)
    months = {}
    for r in results:
        if r.score is None: continue
        bucket = months.setdefault(r.period_end.month, [Decimal(0), Decimal(0)])
        w = lines[r.contract_kpi_id].weight
        bucket[0] += r.score * w; bucket[1] += w
    total = sum((l.weight for l in lines.values()), Decimal(0))
    scores = {mo: dict(score=(a / w).quantize(TWO, ROUND_HALF_UP), coverage=(w * HUNDRED / total).quantize(TWO, ROUND_HALF_UP) if total else None)
              for mo, (a, w) in months.items() if w}
    from .slm_evaluation import confirmed
    scores.update(confirmed(contract, year))  # a confirmed month keeps the score it was confirmed with
    year_score = (sum(v['score'] for v in scores.values()) / len(scores)).quantize(TWO, ROUND_HALF_UP) if scores else None
    return scores, year_score


def grade(value):
    if value is None: return '-'
    return '탁월' if value >= 95 else '우수' if value >= 90 else '보통' if value >= 80 else '미흡' if value >= 70 else '불량'


# ---------------------------------------------------------------- serializers

def _dec(v): return format(v, 'f') if v is not None else None


def shown(kpi, value):
    """A result as it is read: the indicators of the standard have one decimal."""
    return _dec(value.quantize(Decimal('0.1'), ROUND_HALF_UP) if value is not None and kpi.metric in STANDARD else value)


def kpi_data(k):
    return dict(id=str(k.id), code=k.code, name=k.name, description=k.description, formula=k.formula, measure=k.measure, metric=k.metric,
                unit=k.unit, direction=k.direction, period=k.period, active=k.active, version=k.row_version)


def line_data(l):
    return dict(id=str(l.id), service_id=str(l.service_id), kpi=kpi_data(l.kpi), target=_dec(l.target), minimum=_dec(l.minimum), weight=_dec(l.weight), bands=bands_text(l.bands),
                group=dict(id=str(l.group_id), name=l.group.name) if l.group_id else None)


def actions(p, c):
    manages = can_manage(p)
    acts = {'DRAFT': [] if not manages else ['APPLY' if approval_used(c) else 'ACTIVATE', 'CANCEL'], 'APPLYING': ['ACTIVATE', 'REJECT'] if applies(p, c) else [],
            'ACTIVE': ['CLOSE'] if manages else [], 'CLOSED': [], 'CANCELLED': []}[c.status]
    from .statemachine import disabled
    off = disabled(p.organization, 'SLA_CONTRACT')
    from .approval_lines import adjust
    return [a for a in adjust(p, 'SLA_CONTRACT', c, acts) if a not in off]


def approval_used(c):
    from .stage_actions import profile
    return profile(c.organization, 'SLA_CONTRACT')['apply_approval'] == 'ON'


def applies(p, c):
    """The writer of a contract and who asked to apply it do not apply it themselves. A delegate may do it for who confirms."""
    from .delegations import by_role
    return bool(by_role(p, 'SLA_CONTRACT', c, lambda x: applier(x, c)))


def applier(p, c):
    return confirms(p) and p.id not in (c.created_by_id, c.requested_by_id)


def waiting(p):
    """Contracts this person may apply now."""
    from .approval_lines import mine
    rows = query(p).filter(status='APPLYING')
    from .delegations import standing_for
    if standing_for(p, 'SLA_CONTRACT'): return mine(p, 'SLA_CONTRACT', rows, rows.filter(id__in=[c.id for c in rows if applies(p, c)]))
    return mine(p, 'SLA_CONTRACT', rows, rows.exclude(created_by=p).exclude(requested_by=p) if confirms(p) else rows.none())


def can_renew(c):
    """The last degree in use; a draft that was cancelled does not count (ADR-082)."""
    return c.status in ('ACTIVE', 'CLOSED') and not SlaContract.objects.filter(organization=c.organization, code=c.code, degree__gt=c.degree).exclude(status='CANCELLED').exists()


def next_degree(organization, code):
    """Numbers are not used again: a cancelled degree keeps its own."""
    return (SlaContract.objects.filter(organization=organization, code=code).aggregate(last=Max('degree'))['last'] or 0) + 1


def data(p, c, detail=False):
    nodes = list(c.nodes.order_by('order', 'created_at'))
    lines = list(c.kpis.select_related('kpi', 'group').order_by('created_at'))
    weight = sum((l.weight for l in lines), Decimal(0))
    d = dict(id=str(c.id), number=c.number, code=c.code, degree=c.degree, name=c.name, customer=c.customer, provider=c.provider,
             starts_on=c.starts_on.isoformat(), ends_on=c.ends_on.isoformat(), description=c.description, status=c.status,
             title=f'{c.name} ({c.degree}차)', previous_id=str(c.previous_id) if c.previous_id else None,
             activated_at=c.activated_at.isoformat() if c.activated_at else None, closed_at=c.closed_at.isoformat() if c.closed_at else None,
             updated_at=c.updated_at.isoformat(), created_at=c.created_at.isoformat(), version=c.row_version,
             allowed_actions=actions(p, c), can_edit=can_manage(p) and c.status == 'DRAFT', can_measure=can_manage(p) and c.status in ('ACTIVE', 'CLOSED'), can_enter=enters(p) and c.status in ('ACTIVE', 'CLOSED'),
             can_renew=can_manage(p) and can_renew(c), kpi_count=len(lines), weight_total=_dec(weight))
    from .slm_evaluation import used
    d['evaluated'] = used(c.organization)
    if detail:
        d['services'] = [dict(id=str(n.id), level=n.level, name=n.name, description=n.description, parent_id=str(n.parent_id) if n.parent_id else None) for n in nodes]
        d['kpis'] = [line_data(l) for l in lines]
    return d


# ---------------------------------------------------------------- commands

CONTRACT_FIELDS = ['code', 'name', 'customer', 'provider', 'starts_on', 'ends_on', 'description']


def _contract_fields(c, data, create):
    if create:
        code = data.get('code')
        if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_FIELD', '계약 코드는 영문 대문자·숫자·_·- 2~40자입니다.')
        c.code = code
    if 'name' in data or create: c.name = s.text(data, 'name', 200)
    for key in ('customer', 'provider'):
        if key in data: setattr(c, key, s.text(data, key, 200, False))
    if 'description' in data: c.description = s.text(data, 'description', 10000, False)
    if 'starts_on' in data or create: c.starts_on = _date(data, 'starts_on')
    if 'ends_on' in data or create: c.ends_on = _date(data, 'ends_on')
    if c.ends_on < c.starts_on: s.fail('INVALID_PERIOD', '계약 종료일은 시작일 이후여야 합니다.')


def _history(p, c):
    from .change_control import history
    history(p, 'SLA_CONTRACT', c, '')


def create(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, CONTRACT_FIELDS, ['code', 'name', 'starts_on', 'ends_on'])
    c = SlaContract(organization=p.organization, number=numbers.new(p.organization, 'SLA', 8), created_by=p)
    _contract_fields(c, payload, True)
    if SlaContract.objects.filter(organization=p.organization, code=c.code).exclude(status='CANCELLED').exists():
        s.fail('DUPLICATE_CODE', '같은 계약 코드가 있습니다. 기존 계약의 [차수 갱신]으로 다음 차수를 만드십시오.', 409)
    c.degree = next_degree(p.organization, c.code)
    c.save()
    _history(p, c)
    s.record(p, c, 'SLA_CONTRACT_CREATED', request_id, after={'number': c.number, 'code': c.code, 'degree': c.degree})
    return data(p, c, True), 201


def update(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, [*CONTRACT_FIELDS[1:], 'expected_version'], ['expected_version'])
    c = get(p, target, True); s.version(c, payload)
    if c.status != 'DRAFT': s.fail('INVALID_STATE', '작성 중인 차수만 수정할 수 있습니다.', 409)
    before = {k: str(getattr(c, k)) for k in CONTRACT_FIELDS[1:]}
    _contract_fields(c, payload, False)
    s.bump(c)
    s.record(p, c, 'SLA_CONTRACT_UPDATED', request_id, before=before, after={k: str(getattr(c, k)) for k in CONTRACT_FIELDS[1:]})
    return data(p, c, True), 200


def managers(organization):
    from .permissions import people_with
    return list(people_with(organization, 'service.manage'))


def owners(organization):
    """Who is asked to apply a contract or to confirm an evaluation."""
    from .duties import people
    return people(organization, 'SLA_CONFIRM')


def action(p, payload, request_id, target):
    require_read(p)
    from .change_control import history, move
    s.check_fields(payload, ['action', 'reason', 'expected_version'], ['action', 'expected_version'])
    c = get(p, target, True); s.version(c, payload)
    act = payload['action']
    if act not in actions(p, c): s.fail('INVALID_TRANSITION', '현재 상태에서 수행할 수 없는 동작입니다.', 409)
    old, closed = c.status, []
    reason = s.text(payload, 'reason', 2000, act in ('REJECT', 'CANCEL'))
    if act in ('APPLY', 'ACTIVATE'):
        lines = list(c.kpis.all())
        if not lines: s.fail('INVALID_STATE', 'KPI를 1개 이상 등록해야 적용할 수 있습니다.', 409)
        if sum((l.weight for l in lines), Decimal(0)) != HUNDRED: s.fail('INVALID_WEIGHT', 'KPI 가중치 합계가 100이어야 적용할 수 있습니다.', 409)
        if act == 'APPLY' and not c.customer.strip(): s.fail('REQUIRED_FIELD', '고객(수요 기관)을 입력하십시오.')
    from .approval_lines import decide, open_round
    act = decide(p, 'SLA_CONTRACT', c, act, reason, request_id)
    if not act:
        s.bump(c)
        return data(p, c, True), 200
    if act == 'APPLY': c.requested_by = p
    if act == 'ACTIVATE':
        for prev in SlaContract.objects.select_for_update().filter(organization=c.organization, code=c.code, status='ACTIVE').exclude(id=c.id):
            prev.status, prev.closed_at = 'CLOSED', timezone.now(); s.bump(prev); closed.append(prev.number)
            history(p, 'SLA_CONTRACT', prev, 'ACTIVE', f'{c.degree}차 적용으로 종료')
            s.record(p, prev, 'SLA_CONTRACT_CLOSE', request_id, before={'status': 'ACTIVE'}, after={'status': 'CLOSED', 'superseded_by': c.number})
        c.activated_at = timezone.now()
    if act == 'CLOSE': c.closed_at = timezone.now()
    move(p, 'SLA_CONTRACT', c, {'APPLY': 'APPLYING', 'ACTIVATE': 'ACTIVE', 'REJECT': 'DRAFT', 'CLOSE': 'CLOSED', 'CANCEL': 'CANCELLED'}[act], request_id, reason, f'SLA_CONTRACT_{act}',
         {'closed_previous': closed})
    from .process_marks import record_return, tell
    from .delegations import with_deputies
    if act == 'APPLY' and not open_round('SLA_CONTRACT', c):
        tell('SLA_CONTRACT', c, with_deputies([x for x in owners(c.organization) if applier(x, c)], 'SLM'), '계약 적용 요청', f'{p.display_name}님이 {c.degree}차 계약의 적용을 요청했습니다.')
    if act == 'REJECT': record_return(p, 'SLA_CONTRACT', c, 'APPROVAL', old, reason)
    if old == 'APPLYING': tell('SLA_CONTRACT', c, [c.requested_by], '계약 적용' if act == 'ACTIVATE' else '계약 적용 반려', f'{p.display_name}님이 처리했습니다.' + (f'\n사유: {reason}' if reason else ''), skip=p.id)
    return data(p, c, True), 200


def _draft(p, payload, target):
    c = get(p, target, True); s.version(c, payload)
    if c.status != 'DRAFT': s.fail('INVALID_STATE', '서비스 카탈로그와 KPI는 작성 중인 차수에서만 바꿀 수 있습니다. [차수 갱신]으로 다음 차수를 만드십시오.', 409)
    return c


def add_node(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, ['level', 'name', 'description', 'parent_id', 'expected_version'], ['level', 'name', 'expected_version'])
    c = _draft(p, payload, target)
    level = payload['level']
    if level not in ('GROUP', 'SERVICE'): s.fail('INVALID_FIELD', '수준은 GROUP(서비스그룹) 또는 SERVICE(서비스)입니다.')
    parent = None
    if level == 'SERVICE':
        parent = c.nodes.filter(id=s.identifier(payload.get('parent_id')), level='GROUP').first() if payload.get('parent_id') else None
        if not parent: s.fail('INVALID_PARENT', '서비스는 이 계약의 서비스그룹 아래에 등록합니다.')
    elif payload.get('parent_id'):
        s.fail('INVALID_PARENT', '서비스그룹은 상위 항목이 없습니다.')
    node = SlaServiceNode.objects.create(organization=p.organization, contract=c, parent=parent, level=level, name=s.text(payload, 'name', 200),
                                         description=s.text(payload, 'description', 500, False), order=c.nodes.count())
    s.bump(c)
    s.record(p, c, 'SLA_SERVICE_ADDED', request_id, after={'node': str(node.id), 'level': level, 'name': node.name})
    return data(p, c, True), 201


def add_kpi(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, ['service_id', 'kpi_id', 'target', 'minimum', 'weight', 'group_id', 'bands', 'expected_version'],
                   ['service_id', 'kpi_id', 'target', 'minimum', 'weight', 'expected_version'])
    c = _draft(p, payload, target)
    service = c.nodes.filter(id=s.identifier(payload['service_id']), level='SERVICE').first()
    if not service: s.fail('INVALID_SERVICE', '이 계약의 서비스(2단계)를 선택하십시오.')
    kpi = SlaKpiDefinition.objects.filter(organization=p.organization, id=s.identifier(payload['kpi_id']), active=True).first()
    if not kpi: s.fail('INVALID_KPI', 'KPI Pool의 사용 중인 지표를 선택하십시오.')
    goal, minimum, weight = _number(payload, 'target'), _number(payload, 'minimum'), _number(payload, 'weight', Decimal('0.01'), HUNDRED)
    if (kpi.direction == 'HIGHER' and minimum > goal) or (kpi.direction == 'LOWER' and minimum < goal):
        s.fail('INVALID_LEVEL', '최소 수준은 목표보다 완화된 값이어야 합니다(높을수록 좋은 지표는 목표 이하, 낮을수록 좋은 지표는 목표 이상).')
    if SlaContractKpi.objects.filter(service=service, kpi=kpi).exists(): s.fail('DUPLICATE_KPI', '이 서비스에 같은 KPI가 이미 있습니다.', 409)
    total = sum((l.weight for l in c.kpis.all()), Decimal(0)) + weight
    if total > HUNDRED: s.fail('INVALID_WEIGHT', f'가중치 합계가 100을 넘습니다(등록 후 {total}).')
    line = SlaContractKpi.objects.create(organization=p.organization, contract=c, service=service, kpi=kpi, target=goal, minimum=minimum, weight=weight, bands=bands(payload.get('bands'), kpi),
                                         group=_group(p, payload.get('group_id')) if kpi.measure == 'AUTO' else None)
    s.bump(c)
    s.record(p, c, 'SLA_KPI_ADDED', request_id, after={'line': str(line.id), 'kpi': kpi.code, 'target': str(goal), 'minimum': str(minimum), 'weight': str(weight)})
    return data(p, c, True), 201


def remove(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, ['item_id', 'expected_version'], ['item_id', 'expected_version'])
    c = _draft(p, payload, target)
    ident = s.identifier(payload['item_id'])
    line = c.kpis.filter(id=ident).first()
    if line:
        removed = dict(kpi=line.kpi.code); line.delete()
    else:
        node = c.nodes.filter(id=ident).first()
        if not node: s.fail('NOT_FOUND', '삭제할 서비스 또는 KPI를 찾을 수 없습니다.', 404)
        if node.children.exists() or node.kpis.exists(): s.fail('INVALID_STATE', '하위 서비스나 KPI가 있는 항목은 먼저 하위 항목을 삭제하십시오.', 409)
        removed = dict(node=node.name); node.delete()
    s.bump(c)
    s.record(p, c, 'SLA_ITEM_REMOVED', request_id, before=removed)
    return data(p, c, True), 200


def _measurable(p, payload, target):
    c = get(p, target, True); s.version(c, payload)
    if c.status not in ('ACTIVE', 'CLOSED'): s.fail('INVALID_STATE', '적용 중이거나 종료된 차수만 실적을 집계·입력합니다.', 409)
    return c


def _check_month(c, y, m):
    today = timezone.localdate()
    if (y, m) > (today.year, today.month): s.fail('INVALID_PERIOD', '미래 월은 집계할 수 없습니다.')
    if _month_end(y, m) < c.starts_on or date(y, m, 1) > c.ends_on: s.fail('INVALID_PERIOD', '계약 기간 밖의 월입니다.')


def aggregate(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, ['month', 'expected_version'], ['month', 'expected_version'])
    c = _measurable(p, payload, target)
    y, m = _month(payload['month'])
    _check_month(c, y, m)
    _collecting(c, y, m)
    rows = aggregate_month(c, y, m, p)
    s.bump(c)
    s.record(p, c, 'SLA_RESULTS_AGGREGATED', request_id, after={'month': f'{y:04d}-{m:02d}', 'results': len(rows)})
    return dict(data(p, c, True), aggregated=len(rows)), 200


def _collecting(c, y, m):
    from .slm_evaluation import collecting
    if not collecting(c, date(y, m, 1)): s.fail('RESULTS_LOCKED', '승인 요청했거나 승인된 실적입니다. 실적 승인을 반려하거나, 확정된 평가는 정정 차수로 고치십시오.', 409)


def record_result(p, payload, request_id, target):
    require_entry(p)
    s.check_fields(payload, ['line_id', 'month', 'value', 'note', 'evidence', 'expected_version'], ['line_id', 'month', 'value', 'expected_version'])
    c = _measurable(p, payload, target)
    enter(p, c, payload, *_month(payload['month']), request_id)
    s.bump(c)
    return data(p, c, True), 200


def enter(p, c, payload, y, m, request_id):
    """A result typed by a person, with its evidence."""
    line = c.kpis.select_related('kpi').filter(id=s.identifier(payload['line_id'])).first()
    if not line: s.fail('NOT_FOUND', '이 계약의 KPI를 선택하십시오.', 404)
    if line.kpi.measure != 'MANUAL': s.fail('INVALID_KPI', '자동 집계 지표는 [월 실적 집계]로 계산합니다.', 409)
    _check_month(c, y, m)
    _collecting(c, y, m)
    period = period_for(line.kpi, y, m)
    if not period: s.fail('INVALID_PERIOD', f'{PERIOD_LABELS[line.kpi.period]} 단위 지표입니다. 기간이 끝나는 월(분기 말·12월)로 입력하십시오.')
    value, evidence = _number(payload, 'value'), s.text(payload, 'evidence', 500, False)
    if not evidence and setting(c.organization, 'evidence') == 'REQUIRED': s.fail('EVIDENCE_REQUIRED', '증빙(문서 이름과 보관 위치)을 입력하십시오.')
    row = _save_result(line, period[0], period[1], (None, None, value), 'MANUAL', p, s.text(payload, 'note', 500, False), evidence)
    s.record(p, c, 'SLA_RESULT_RECORDED', request_id, after={'kpi': line.kpi.code, 'period': period[0].isoformat(), 'value': str(value), 'score': _dec(row.score), 'evidence': evidence})
    return row


def renew(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, ['starts_on', 'ends_on', 'name', 'expected_version'], ['starts_on', 'ends_on', 'expected_version'])
    c = get(p, target, True); s.version(c, payload)
    if not can_renew(c): s.fail('INVALID_STATE', '적용 중이거나 종료된 마지막 차수만 갱신할 수 있습니다.', 409)
    n = SlaContract(organization=p.organization, number=numbers.new(p.organization, 'SLA', 8), code=c.code, degree=next_degree(p.organization, c.code), name=c.name,
                    customer=c.customer, provider=c.provider, description=c.description, previous=c, created_by=p)
    _contract_fields(n, {k: v for k, v in payload.items() if k in ('starts_on', 'ends_on', 'name')}, False)
    if n.starts_on <= c.starts_on: s.fail('INVALID_PERIOD', '다음 차수의 시작일은 이전 차수 시작일 이후여야 합니다.')
    n.save()
    mapping = {}
    for node in c.nodes.order_by('level', 'order', 'created_at'):  # GROUP before SERVICE
        mapping[node.id] = SlaServiceNode.objects.create(organization=p.organization, contract=n, parent=mapping.get(node.parent_id), level=node.level,
                                                         name=node.name, description=node.description, order=node.order)
    for line in c.kpis.all():
        SlaContractKpi.objects.create(organization=p.organization, contract=n, service=mapping[line.service_id], kpi=line.kpi, target=line.target,
                                      minimum=line.minimum, weight=line.weight, group=line.group, bands=line.bands)
    s.bump(c)
    _history(p, n)
    s.record(p, n, 'SLA_CONTRACT_RENEWED', request_id, after={'number': n.number, 'degree': n.degree, 'previous': c.number})
    return data(p, n, True), 201


KPI_FIELDS = ['code', 'name', 'description', 'formula', 'measure', 'metric', 'unit', 'direction', 'period', 'active']


def _kpi_fields(k, data, create):
    if create:
        code = data.get('code')
        if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_FIELD', 'KPI 코드는 영문 대문자·숫자·_·- 2~40자입니다.')
        k.code = code
        k.measure = data.get('measure', 'MANUAL')
        if k.measure not in KPI_MEASURES: s.fail('INVALID_FIELD', '측정 유형은 AUTO 또는 MANUAL입니다.')
        if k.measure == 'AUTO':
            if data.get('metric') not in METRICS: s.fail('INVALID_METRIC', f"자동 지표는 기본 산식 중 하나입니다: {', '.join(METRICS)}")
            k.metric = data['metric']
            k.direction = METRICS[k.metric][2]
        elif data.get('metric'):
            s.fail('INVALID_METRIC', '수기 지표에는 자동 산식을 지정하지 않습니다.')
    if 'name' in data or create: k.name = s.text(data, 'name', 200)
    for key, size in (('description', 4000), ('formula', 500)):
        if key in data: setattr(k, key, s.text(data, key, size, False))
    if 'unit' in data: k.unit = s.text(data, 'unit', 20)
    if 'period' in data:
        if data['period'] not in KPI_PERIODS: s.fail('INVALID_FIELD', '측정 주기는 MONTHLY·QUARTERLY·YEARLY 중 하나입니다.')
        k.period = data['period']
    if 'direction' in data and k.measure == 'MANUAL':
        if data['direction'] not in DIRECTION_LABELS: s.fail('INVALID_FIELD', '방향은 HIGHER 또는 LOWER입니다.')
        k.direction = data['direction']
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
        k.active = data['active']


def kpi_create(p, payload, request_id, target):
    require(p)
    ensure(p.organization)
    s.check_fields(payload, KPI_FIELDS, ['code', 'name', 'measure'])
    k = SlaKpiDefinition(organization=p.organization, updated_by=p)
    _kpi_fields(k, payload, True)
    if SlaKpiDefinition.objects.filter(organization=p.organization, code=k.code).exists(): s.fail('DUPLICATE_CODE', '같은 KPI 코드가 있습니다.', 409)
    if k.measure == 'AUTO' and not k.formula: k.formula = METRICS[k.metric][4]
    k.save()
    s.record(p, k, 'SLA_KPI_DEFINED', request_id, after=kpi_data(k))
    return kpi_data(k), 201


def kpi_update(p, payload, request_id, target):
    require(p)
    s.check_fields(payload, [*KPI_FIELDS[1:], 'expected_version'], ['expected_version'])
    if 'measure' in payload or 'metric' in payload: s.fail('INVALID_FIELD', '측정 유형과 자동 산식은 바꿀 수 없습니다. 새 KPI로 등록하십시오.')
    k = SlaKpiDefinition.objects.select_for_update().filter(organization=p.organization, id=target).first()
    if not k: s.fail('NOT_FOUND', 'KPI를 찾을 수 없습니다.', 404)
    s.version(k, payload)
    if 'period' in payload and payload['period'] != k.period and SlaContractKpi.objects.filter(kpi=k).exists():
        # results are stored per measurement period; changing it under existing contract lines would mix periods
        s.fail('KPI_IN_USE', '계약에서 사용 중인 KPI는 측정 주기를 바꿀 수 없습니다. 새 KPI로 등록하십시오.', 409)
    before = kpi_data(k)
    _kpi_fields(k, payload, False)
    k.updated_by = p
    s.bump(k)
    s.record(p, k, 'SLA_KPI_UPDATED', request_id, before=before, after=kpi_data(k))
    return kpi_data(k), 200


# ---------------------------------------------------------------- worker

def run_due(now=None):
    """Platform worker: once the month is over, calculate the AUTO indicators of active contracts for that month."""
    today = timezone.localdate(now)
    first = today.replace(day=1)
    prev = first - timedelta(days=1)
    done = 0
    from .slm_evaluation import collecting, open_months
    done += open_months(first)
    for c in SlaContract.objects.filter(status='ACTIVE', starts_on__lte=prev, ends_on__gte=prev.replace(day=1)):
        if not collecting(c, prev.replace(day=1)): continue
        # only a calculation made after the month closed is final; one made during the month is provisional
        closed_at = _bounds(first, first)[0]
        if SlaKpiResult.objects.filter(contract_kpi__contract=c, source='AUTO', period_end=_month_end(prev.year, prev.month), updated_at__gte=closed_at).exists(): continue
        if not c.kpis.filter(kpi__measure='AUTO').exists(): continue
        with transaction.atomic():
            aggregate_month(c, prev.year, prev.month)
        done += 1
    return done


# ---------------------------------------------------------------- command plumbing

OPS = {'slm_create': create, 'slm_update': update, 'slm_action': action, 'slm_node': add_node, 'slm_kpi': add_kpi, 'slm_remove': remove,
       'slm_aggregate': aggregate, 'slm_result': record_result, 'slm_renew': renew, 'slm_kpidef_create': kpi_create, 'slm_kpidef_update': kpi_update}


def _ops():
    from .slm_evaluation import OPS as EVALUATION
    return {**OPS, **EVALUATION}


def authorize(p, op, target):
    if op not in _ops(): s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require_read(p)


def replay(p, op, data, result, target):
    require_read(p)
    if target and op.startswith('slm_eval') and op != 'slm_eval_start':
        from .slm_evaluation import get as evaluation
        evaluation(p, target)
    elif target and not op.startswith('slm_kpidef'): get(p, target)
    return result


def mutate(p, op, data, request_id, target):
    return _ops()[op](p, data, request_id, target)
