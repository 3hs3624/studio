"""The board on top of a process status list (OO 현황) and the default period of a management list (ADR-062).

The board is drawn with the start center METRICS portlet, and a chart of the last six months: registered and finished. Its numbers count the list's own query, so they follow the
reader's access, and every card opens the same list filtered to exactly those records.
"""
from datetime import timedelta

from django.db.models import Count, Q
from django.utils import timezone

from . import list_view
from .slm_live import WARN_HOURS  # one meaning of "SLA due soon" across the product

PRIORITY = {'INCIDENT': 'incident__priority', 'SERVICE_REQUEST': 'request_priority__priority', 'PROBLEM': 'priority'}
# Open target clocks: incident SLA (paused clocks do not run) and the request's timeliness target.
SLA = {'INCIDENT': (Q(sla_instance__resolved_at__isnull=True, sla_instance__paused_at__isnull=True), 'sla_instance__resolution_due_at'),
       'SERVICE_REQUEST': (Q(timelinesstarget__completed_at__isnull=True) & ~Q(status='RETURNED'), 'timelinesstarget__due_at')}
SLA_LABELS = {'SOON': f'SLA 임박 ({WARN_HOURS}시간 이내)', 'OVER': 'SLA 초과'}
STAGE_LISTS = ('SERVICE_REQUEST', 'INCIDENT', 'PROBLEM', 'CHANGE')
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
    if key == 'PROBLEM':
        out.append(dict(param='target', label='목표일', values=['OVER'], apply=lambda p, qs, chosen: qs.filter(id__in=_past_target(p.organization)), error='목표일 조건을 확인하십시오.', labels={'OVER': '목표일 초과'}.get))
    if key in SLA:
        out.append(dict(param='sla', label='SLA', values=list(SLA_LABELS), apply=_by_sla(key), error='SLA 조건을 확인하십시오.', labels=SLA_LABELS.get))
    return out


def _by_stage(key):
    from .service_desk import STAGES, STOPPED
    behind = {code: list(statuses) for code, _, statuses in STAGES[key]}
    behind['REGISTER'] = ['RETURNED']  # registration ends when a record is saved; only a returned one is there again
    behind['CLOSE'] += sorted(STOPPED)
    return behind


def stage_filters(person, key, status):
    """The stage filter of a process list, from the values its status filter offers. A stage is what the reader sees on the
    record; a hold and a recurrence watch are marks on a stage (process_lists), not stages of their own (ADR-098)."""
    from .service_desk import STAGES, stage_names
    if key not in STAGE_LISTS or not _readable(person, key, 'status'): return []
    behind, offered = _by_stage(key), set(status['values'])
    names = stage_names(person.organization, key)
    out = [dict(param='stage', label='단계', values=[c for c, _, _ in STAGES[key] if offered & set(behind[c])], labels=lambda v: names.get(v, v) + (' · 반려됨' if v == 'REGISTER' else ''),
                apply=lambda p, qs, chosen: qs.filter(status__in=behind[chosen]), error='단계를 확인하십시오.')]
    return out


def _past_target(organization):
    """Problems that are not solved and whose target date is over."""
    from .models import ObjectExtension, Problem
    today = timezone.localdate().isoformat()
    open_ones = Problem.objects.filter(organization=organization, status__in=['NEW', 'ANALYSIS', 'KNOWN_ERROR']).values('id')
    rows = ObjectExtension.objects.filter(organization=organization, object_key='PROBLEM', object_id__in=open_ones).values_list('object_id', 'values')
    return [ident for ident, values in rows if (values.get('target_date') or today) < today]


def period_filter(default='3M'):
    def apply(p, qs, chosen):
        days = PERIODS[chosen][1]
        return qs if days is None else qs.filter(created_at__gte=timezone.now() - timedelta(days=days))
    return dict(param='period', label='조회 기간', values=list(PERIODS), default=default, apply=apply, error='조회 기간을 확인하십시오.', labels=lambda v: PERIODS[v][0])


def summary(person, key, qs, available):
    """METRICS portlets over the records in progress: by stage (of work orders the status is the stage), by priority (changes: by risk) and SLA."""
    from .app_runtime import status_labels
    by = {f['param']: f for f in available}

    def counts(field):
        return {row[field]: row['n'] for row in qs.order_by().values(field).annotate(n=Count('id', distinct=True))}

    def card(param, value, label, number, state='OK'):
        return dict(label=label, value=number, url=f'?{param}={value}', state=state)
    boards = []
    if 'stage' in by:
        found, behind = counts('status'), _by_stage(key)
        boards.append(('단계별', [card('stage', v, by['stage']['labels'](v), sum(found.get(st, 0) for st in behind[v])) for v in by['stage']['values']]))
        if 'mark' in by: boards.append(('표시', [card('mark', v, by['mark']['labels'](v), by['mark']['apply'](person, qs, v).count()) for v in by['mark']['values']]))
    elif _readable(person, key, 'status'):
        found, names = counts('status'), status_labels(person.organization, key)
        label = by['status'].get('labels') or (lambda v: names.get(v, v))
        boards.append(('단계별' if key == 'WORK_ORDER' else '상태별', [card('status', v, label(v), found.get(v, 0)) for v in by['status']['values']]))
    if 'priority' in by:
        found = counts(PRIORITY[key])
        cards = [card('priority', v, _priority_label(v), found.get(None if v == 'NONE' else int(v), 0)) for v in by['priority']['values']]
        boards.append(('우선순위별', [c for c in cards if c['value'] or c['label'] != _priority_label('NONE')]))
    elif 'risk' in by and _readable(person, key, 'risk'):
        found = counts('risk')
        boards.append(('위험도별', [card('risk', v, by['risk']['labels'](v), found.get(v, 0)) for v in reversed(by['risk']['values'])]))
    if 'target' in by:
        number = by['target']['apply'](person, qs, 'OVER').count()
        boards.append(('목표일', [card('target', 'OVER', '목표일 초과', number, 'ALARM' if number else 'OK')]))
    if 'sla' in by:
        cards = []
        for value, state in (('SOON', 'WARN'), ('OVER', 'ALARM')):
            number = by['sla']['apply'](person, qs, value).count()
            cards.append(card('sla', value, SLA_LABELS[value], number, state if number else 'OK'))
        boards.append(('SLA', cards))
    return [dict(type='METRICS', title=title, width='FULL', metrics=cards) for title, cards in boards]


MONTHS, PLOT, BAR = 6, 120, 22  # months shown, height of the highest bar and width of a bar in the drawing


def _ends(key, organization, records, since):
    """(record, moment) of every record that ended since then; the last end counts."""
    from .models import ChangeHistory, StatusHistory
    from .my_work import FINAL
    from django.db.models import Max
    ended = records.filter(status__in=FINAL[key]).order_by().values('id')
    if key in SLA:
        rows = StatusHistory.objects.filter(ticket_id__in=ended, to_status__in=FINAL[key], created_at__gte=since).order_by().values_list('ticket_id')
    else:
        rows = ChangeHistory.objects.filter(organization=organization, object_key=key, object_id__in=ended, to_status__in=FINAL[key], created_at__gte=since).order_by().values_list('object_id')
    return [at for _, at in rows.annotate(last=Max('created_at'))]


def trend(person, key, records, now=None, base=''):
    """Registered and finished records per month, of the records the reader may open."""
    if not _readable(person, key, 'status'): return []
    today = timezone.localtime(now).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    numbers = [today.year * 12 + today.month - 1 - n for n in reversed(range(MONTHS))]
    since = today.replace(year=numbers[0] // 12, month=numbers[0] % 12 + 1)
    counts = {'등록': [0] * MONTHS, '종료': [0] * MONTHS}
    ends = _ends(key, person.organization, records, since) if key != 'WORK_ORDER' else [w for w in records.filter(status='DONE', actual_end__gte=since).values_list('actual_end', flat=True)]
    for name, moments in (('등록', records.filter(created_at__gte=since).order_by().values_list('created_at', flat=True)), ('종료', ends)):
        for at in moments:
            at = timezone.localtime(at)
            counts[name][at.year * 12 + at.month - 1 - numbers[0]] += 1
    top = max(max(row) for row in counts.values())
    if not top: return []
    months = []
    for i, number in enumerate(numbers):
        bars = []
        for n, (name, row) in enumerate(counts.items()):
            height = max(round(PLOT * row[i] / top), 2 if row[i] else 0)
            x = i * 100 + 26 + n * (BAR + 2)
            first = today.replace(year=number // 12, month=number % 12 + 1).date()
            url = list_view.link([], **{'from': first.isoformat(), 'to': ((first + timedelta(days=32)).replace(day=1) - timedelta(days=1)).isoformat()}) if n == 0 and base and row[i] else ''
            bars.append(dict(url=base + url if url else '', name=name, value=row[i], series=n + 1, x=x, y=20 + PLOT - height, height=height, width=BAR, middle=x + BAR // 2, text=14 + PLOT - height))
        months.append(dict(label=f'{number // 12}-{number % 12 + 1:02d}', middle=i * 100 + 49, bars=bars))
    return [dict(type='TREND', title=f'월별 추이 (최근 {MONTHS}개월)', width='FULL', months=months, legend=[dict(name=name, series=n) for n, name in enumerate(counts, 1)], base=20 + PLOT, foot=38 + PLOT, height=46 + PLOT)]
