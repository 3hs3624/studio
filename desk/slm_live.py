"""Realtime SLM (ADR-032): live KPI status of active SLA contracts and alerts while the period is still running.

- The monthly aggregation (ADR-021) stores final results after a period ends. This module computes the
  current period to date on request, without storing anything: AUTO indicators use the same built-in
  metrics over [period start, now); MANUAL indicators show their latest recorded result.
- Each line gets the same score/level rule as the stored results; the contract's live score is the
  weighted average of the lines that have data.
- Open incident SLA clocks in a line's scope (its work group or all) are counted as at risk (resolution
  due within the warning window) or breached (past due, still open), so service managers see trouble
  before it shows up in the monthly result.
- The platform worker alerts service managers once per line, period and level when a line falls to
  BELOW (or MINIMUM) during the period (Notification kind SLM_ALERT, contract code + link only on shared channels).
Only service managers (slm.can_manage) read live data; numbers are organization-wide aggregates.
"""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

from django.utils import timezone

from . import services as s, slm, tenancy
from .models import Notification, SLAInstance, SlaContract, SlaKpiResult

WARN_HOURS = 4
LEVEL_RANK = {'MET': 0, 'NODATA': 0, 'MINIMUM': 1, 'BELOW': 2}


def current_period(kpi, today):
    """[start, end] of the measurement period that contains `today` for this indicator."""
    if kpi.period == 'MONTHLY': return date(today.year, today.month, 1), slm._month_end(today.year, today.month)
    if kpi.period == 'QUARTERLY':
        first = (today.month - 1) // 3 * 3 + 1
        return date(today.year, first, 1), slm._month_end(today.year, first + 2)
    return date(today.year, 1, 1), date(today.year, 12, 31)


def _risk(contract, groups, now):
    """(at risk, breached) open incident clocks in the given work groups ({None} = whole organization),
    each clock counted once however many scopes contain it."""
    qs = SLAInstance.objects.filter(organization=contract.organization, resolved_at__isnull=True, paused_at__isnull=True, ticket__type='INCIDENT')
    qs = qs.exclude(ticket__status__in=['RESOLVED', 'CLOSED', 'CANCELLED', 'TRANSFERRED'])
    if None not in groups: qs = qs.filter(ticket__group_id__in=groups)
    # the process status board counts the same way (process_status.py)
    breached = qs.filter(resolution_due_at__lte=now).count()
    at_risk = qs.filter(resolution_due_at__gt=now, resolution_due_at__lte=now + timedelta(hours=WARN_HOURS)).count()
    return at_risk, breached


def snapshot(contract, now=None):
    with tenancy.only(tenancy.of(contract)): return _snapshot(contract, now)


def _snapshot(contract, now):
    now = now or timezone.now()
    today = timezone.localdate(now)
    scoring = slm.setting(contract.organization, 'scoring')
    lines, total_w, acc_w, acc = [], Decimal(0), Decimal(0), Decimal(0)
    risk_cache = {}
    for line in contract.kpis.select_related('kpi', 'group', 'service').order_by('created_at'):
        kpi = line.kpi
        total_w += line.weight
        start, end = current_period(kpi, today)
        row = dict(id=str(line.id), service=line.service.name, kpi=kpi.name, code=kpi.code, unit=kpi.unit, measure=kpi.measure,
                   direction=kpi.direction, target=slm._dec(line.target), minimum=slm._dec(line.minimum), weight=slm._dec(line.weight),
                   scope=line.group.name if line.group_id else '전체', period_start=start.isoformat(), period_end=end.isoformat())
        value = None
        if kpi.measure == 'AUTO' and kpi.metric in slm.METRICS:
            lo_date = max(start, contract.starts_on)
            if lo_date <= min(today, contract.ends_on):
                lo, _ = slm._bounds(lo_date, lo_date)
                hi = min(now, slm._bounds(contract.ends_on, contract.ends_on)[1])
                numerator, denominator, value = slm.METRICS[kpi.metric][3](contract.organization, lo, hi, line.group)
                row.update(numerator=slm._dec(numerator), denominator=slm._dec(denominator))
            row['source'] = '실시간'
            if kpi.metric.startswith('INC_'):
                key = line.group_id
                if key not in risk_cache: risk_cache[key] = _risk(contract, {key}, now)
                row['at_risk'], row['breached'] = risk_cache[key]
        else:
            last = SlaKpiResult.objects.filter(contract_kpi=line).order_by('-period_end').first()
            value = last.value if last else None
            row['source'] = f'수기 · {last.period_end:%Y-%m}' if last else '수기 · 미입력'
        sc, level = slm.score(line, value, scoring)
        row.update(value=slm.shown(kpi, value), score=slm._dec(sc), level=level, level_label=slm.LEVEL_LABELS[level])
        if sc is not None:
            acc += sc * line.weight; acc_w += line.weight
        lines.append(row)
    live = (acc / acc_w).quantize(slm.TWO, ROUND_HALF_UP) if acc_w else None
    # contract totals count each open clock once even when line scopes overlap (whole organization + a group)
    at_risk, breached = _risk(contract, set(risk_cache), now) if risk_cache else (0, 0)
    return dict(id=str(contract.id), number=contract.number, code=contract.code, name=contract.name, degree=contract.degree,
                title=f'{contract.name} ({contract.degree}차)', as_of=now.isoformat(), score=slm._dec(live), grade=slm.grade(live),
                coverage=slm._dec((acc_w * slm.HUNDRED / total_w).quantize(slm.TWO, ROUND_HALF_UP)) if total_w else None,
                below=sum(1 for r in lines if r['level'] == 'BELOW'), minimum=sum(1 for r in lines if r['level'] == 'MINIMUM'),
                at_risk=at_risk, breached=breached, lines=lines)


def active(p):
    return slm.query(p).filter(status='ACTIVE').order_by('code')


def board(p, now=None):
    slm.require_read(p)
    now = now or timezone.now()
    return {'as_of': now.isoformat(), 'warn_hours': WARN_HOURS, 'items': [snapshot(c, now) for c in active(p)]}


def contract_live(p, ident, now=None):
    slm.require_read(p)
    c = slm.get(p, ident)
    if c.status != 'ACTIVE': s.fail('INVALID_STATE', '적용 중인 계약만 실시간 현황을 봅니다.', 409)
    return snapshot(c, now)


def alert_due(now=None):
    """Worker: notify service managers once per line, period and level when an AUTO line drops to MINIMUM or BELOW."""
    from .permissions import people_with
    now = now or timezone.now()
    created = 0
    for c in SlaContract.objects.filter(status='ACTIVE', organization__active=True).select_related('organization'):
        today = timezone.localdate(now)
        if not c.starts_on <= today <= c.ends_on: continue
        for row in snapshot(c, now)['lines']:
            if row['measure'] != 'AUTO' or LEVEL_RANK[row['level']] == 0: continue
            key = f"{row['id'][:16]}:{row['period_start']}:{row['level']}"
            subject = f"SLA KPI {row['level_label']} · {c.code}"
            body = (f"{c.name} ({c.degree}차) · {row['service']} · {row['kpi']}: 현재 {row['value']}{row['unit']} "
                    f"(목표 {row['target']}, 최소 {row['minimum']}, 기간 {row['period_start']}~{row['period_end']}).")
            for person in tenancy.handlers(people_with(c.organization, 'service.manage'), c):
                # only managers who may read this contract (ROW restrictions on SLA_CONTRACT apply, as in slm.query)
                if not s.manager(person) or not slm.query(person).filter(id=c.id).exists(): continue
                _, made = Notification.objects.get_or_create(organization=c.organization, recipient=person, kind='SLM_ALERT', dispatch_key=key,
                                                             defaults=dict(subject=subject[:200], body=body[:2000], link=f'/slm/live#{c.id}',
                                                                           object_key='SLA_CONTRACT', object_id=c.id))
                created += int(made)
    return created
