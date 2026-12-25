"""The board on top of a process status list (OO 현황) and the default period of a management list (ADR-062).

The board is drawn with the start center METRICS portlet. Its numbers count the list's own query, so they follow the
reader's access, and every card opens the same list filtered to exactly those records.
"""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from .slm_live import WARN_HOURS  # one meaning of "SLA due soon" across the product

PRIORITY = {'INCIDENT': 'incident__priority', 'SERVICE_REQUEST': 'request_priority__priority', 'PROBLEM': 'priority'}
# Open target clocks: incident SLA (paused clocks do not run) and the request's timeliness target.
SLA = {'INCIDENT': (Q(sla_instance__resolved_at__isnull=True, sla_instance__paused_at__isnull=True), 'sla_instance__resolution_due_at'),
       'SERVICE_REQUEST': (Q(timelinesstarget__completed_at__isnull=True) & ~Q(status='RETURNED'), 'timelinesstarget__due_at')}
SLA_LABELS = {'SOON': f'SLA 임박 ({WARN_HOURS}시간 이내)', 'OVER': 'SLA 초과'}
PERIODS = {'3M': ('최근 3개월', 92), '6M': ('최근 6개월', 183), '1Y': ('최근 1년', 365), 'ALL': ('전체 기간', None)}


def _priority_label(value):
    return '우선순위 미지정' if value == 'NONE' else f'P{value}'


def _by_priority(field):
    return lambda p, qs, chosen: qs.filter(**({field + '__isnull': True} if chosen == 'NONE' else {field: int(chosen)}))


def _by_sla(key):
    running, due = SLA[key]

    def apply(p, qs, chosen):
        now = timezone.now()
        qs = qs.filter(running)
        if key == 'SERVICE_REQUEST':
            from .process_marks import stopped_tickets
            qs = qs.exclude(id__in=stopped_tickets(p.organization))
        if chosen == 'OVER': return qs.filter(**{due + '__lte': now})
        return qs.filter(**{due + '__gt': now, due + '__lte': now + timedelta(hours=WARN_HOURS)})
    return apply


def _readable(person, key, attribute):
    from .object_security import hidden_candidates
    return attribute not in hidden_candidates(person, key)


def filters(person, key):
    """Priority (first) and SLA filters of a process list; an attribute that may be hidden from the reader is not offered."""
    out = []
    if key in PRIORITY and _readable(person, key, 'priority'):
        values = ['1', '2', '3', '4', '5'] + (['NONE'] if key == 'SERVICE_REQUEST' else [])
        out.append(dict(param='priority', label='우선순위', values=values, apply=_by_priority(PRIORITY[key]), error='우선순위를 확인하십시오.', labels=_priority_label))
    if key in SLA:
        out.append(dict(param='sla', label='SLA', values=list(SLA_LABELS), apply=_by_sla(key), error='SLA 조건을 확인하십시오.', labels=SLA_LABELS.get))
    return out


def period_filter(default='3M'):
    def apply(p, qs, chosen):
        days = PERIODS[chosen][1]
        return qs if days is None else qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    return dict(param='period', label='조회 기간', values=list(PERIODS), default=default, apply=apply, error='조회 기간을 확인하십시오.', labels=lambda v: PERIODS[v][0])


def summary(person, key, qs, available):
    """METRICS portlets over the records in progress: by status, by priority (changes: by risk) and SLA."""
    from .app_runtime import status_labels
    by = {f['param']: f for f in available}

    def counts(field):
        return {row[field]: row['n'] for row in qs.order_by().values(field).annotate(n=Count('id', distinct=True))}

    def card(param, value, label, number, state='OK'):
        return dict(label=label, value=number, url=f'?{param}={value}', state=state)
    boards = []
    if _readable(person, key, 'status'):
        found, names = counts('status'), status_labels(person.organization, key)
        label = by['status'].get('labels') or (lambda v: names.get(v, v))
        boards.append(('상태별', [card('status', v, label(v), found.get(v, 0)) for v in by['status']['values']]))
    if 'priority' in by:
        found = counts(PRIORITY[key])
        cards = [card('priority', v, _priority_label(v), found.get(None if v == 'NONE' else int(v), 0)) for v in by['priority']['values']]
        boards.append(('우선순위별', [c for c in cards if c['value'] or c['label'] != _priority_label('NONE')]))
    elif 'risk' in by and _readable(person, key, 'risk'):
        found = counts('risk')
        boards.append(('위험도별', [card('risk', v, by['risk']['labels'](v), found.get(v, 0)) for v in reversed(by['risk']['values'])]))
    if 'sla' in by:
        cards = []
        for value, state in (('SOON', 'WARN'), ('OVER', 'ALARM')):
            number = by['sla']['apply'](person, qs, value).count()
            cards.append(card('sla', value, SLA_LABELS[value], number, state if number else 'OK'))
        boards.append(('SLA', cards))
    return [dict(type='METRICS', title=title, width='FULL', metrics=cards) for title, cards in boards]
