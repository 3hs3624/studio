"""What every business list shares (ADR-095): pages with a total, sorting by a column head, the conditions in use shown as
labels, a period between two dates, and the colours of a stage, a status and a priority.

A list is ordered by its registration time, the latest first, until a column head is chosen. Stages, statuses, priorities
and risks sort by their defined order, not by their letters; rows with the same value stand in the order of their number.
"""
from datetime import date, datetime, time, timedelta
from urllib.parse import urlencode

from django.core.exceptions import FieldDoesNotExist
from django.db.models import Case, DateTimeField, F, IntegerField, Value, When
from django.utils import timezone

from . import services as s

SIZES = (25, 50, 100)
RISKS = ('LOW', 'MEDIUM', 'HIGH')

# colour of a state: blue in progress, green done or kept, yellow on hold or soon, red over or refused, gray cancelled or unused
TONES = {
    'green': ('CLOSED', 'DONE', 'RESOLVED', 'FULFILLED', 'MET', 'PUBLISHED', 'RECEIVED', 'COMPLETED', 'SUCCESSFUL', 'OPERATE', 'IN_USE', 'STOCK', 'ACTIVE'),
    'yellow': ('PENDING', 'PAUSED', 'AT_RISK', 'UNVERIFIED', 'EXPIRING', 'PART_RECEIVED', 'PARTIAL'),
    'red': ('OVERDUE', 'REJECTED', 'RETURNED', 'FAILED', 'EXPIRED'),
    'gray': ('CANCELLED', 'TRANSFERRED', 'RETIRED', 'INACTIVE', 'RENEWED', 'MERGED'),
}
TONE = {status: tone for tone, statuses in TONES.items() for status in statuses}


def tone(key, status):
    if key == 'ASSET' and status == 'RETURNED': return 'blue'  # 반납 is a stage of an asset, not a refusal
    if key == 'SERVICE_REQUEST' and status == 'FULFILLED': return 'blue'  # it still waits for its requester
    if key == 'PROBLEM' and status == 'RESOLVED': return 'blue'  # watched for a recurrence
    return TONE.get(status, 'blue') if status else ''


def priority_class(value):
    """P1 to P4 look the same on every screen; anything else is not a priority."""
    text = str(value or '').removeprefix('P')
    return f'priority-{text}' if text in ('1', '2', '3', '4', '5') else ''


# ---------------------------------------------------------------- order

def _ranked(field, values):
    return Case(*[When(**{f'{field}__in': group}, then=Value(i)) for i, group in enumerate(values)], default=Value(len(values)), output_field=IntegerField())


def ordering(key, model, column, statuses):
    """The expression a column sorts by, or None for a column that is worked out row by row."""
    from .process_status import PRIORITY, SLA
    from .service_desk import STAGES
    if column in ('stage', 'status'):
        if key in STAGES: return _ranked('status', [names for _, _, names in STAGES[key] if names])
        return _ranked('status', [[v] for v in statuses]) if statuses and _field(model, 'status') else None
    if column == 'priority' and key in PRIORITY: return F(PRIORITY[key])
    if column == 'risk' and _field(model, 'risk'): return _ranked('risk', [[v] for v in RISKS])
    if column in ('sla_due', 'remaining', 'due') and key in SLA: return F(SLA[key][1])
    if column in ('number', 'title', 'name', 'created_at') and key in ('INCIDENT', 'SERVICE_REQUEST') and _field(model, column): return F(column)
    field = _field(model, column)
    if field is None or field.get_internal_type() in ('JSONField', 'BinaryField'): return None
    if not field.is_relation: return F(column)
    target = field.related_model
    if target.__name__ == 'Person': return F(f'{column}__profile__full_name')
    return next((F(f'{column}__{name}') for name in ('name', 'title', 'number') if _field(target, name)), None)


def _field(model, name):
    try: field = model._meta.get_field(name)
    except FieldDoesNotExist: return None
    return field if field.concrete else None


def ordered(qs, key, params, columns, statuses):
    """(rows in order, column, descending). A column the reader may not sort by is ignored like an unknown one."""
    chosen = params.get('sort', '')
    column, down = chosen.removeprefix('-'), chosen.startswith('-')
    way = ordering(key, qs.model, column, statuses) if column in columns else None
    last = ['-number', '-id'] if _field(qs.model, 'number') else ['-id']
    if way is None: return qs.order_by('-created_at', *last), 'created_at' if 'created_at' in columns else '', True
    return qs.order_by(way.desc(nulls_last=True) if down else way.asc(nulls_last=True), *last), column, down


# ---------------------------------------------------------------- pages

def paged(qs, params, total):
    """(rows, what the foot of the list shows)"""
    try:
        size, number = int(params.get('limit') or SIZES[0]), int(params.get('page') or 1)
        if not 1 <= size <= 100 or number < 1: raise ValueError
    except ValueError: s.fail('INVALID_LIMIT', '쪽 번호와 한 쪽의 건수(1~100)를 확인하십시오.', 400)
    last = max(1, -(-total // size))
    number = min(number, last)
    start = (number - 1) * size
    near = sorted({1, last, *range(max(1, number - 2), min(last, number + 2) + 1)})
    steps = []
    for n in near:
        if steps and n - steps[-1] > 1: steps.append(0)  # a gap
        steps.append(n)
    return qs[start:start + size], dict(number=number, last=last, size=size, first=start + 1 if total else 0, to=min(start + size, total), total=total,
                                        steps=steps, previous=number - 1, next=number + 1 if number < last else 0, sizes=SIZES)


# ---------------------------------------------------------------- period

def spans(today=None):
    """The periods chosen at one click; a week starts on Sunday."""
    today = today or timezone.localdate()
    week = today - timedelta(days=(today.weekday() + 1) % 7)
    month = today.replace(day=1)
    before = (month - timedelta(days=1)).replace(day=1)
    after = (month + timedelta(days=32)).replace(day=1)
    return [('오늘', today, today), ('이번 주', week, week + timedelta(days=6)), ('이번 달', month, after - timedelta(days=1)), ('지난달', before, month - timedelta(days=1))]


def between(params):
    """(from, to) of the registration date; either may be open. The last day belongs to the period."""
    def day(name):
        given = (params.get(name) or '').strip()
        if not given: return None
        try: return date.fromisoformat(given) if '-' in given else datetime.strptime(given, '%Y%m%d').date()
        except ValueError: s.fail('INVALID_DATE', '없는 날짜입니다. 2026-12-28 형식으로 입력하십시오.', 400)
    start, end = day('from'), day('to')
    if start and end and end < start: s.fail('INVALID_PERIOD', '종료일이 시작일보다 앞섭니다.', 400)
    return start, end


def within(qs, start, end):
    zone = timezone.get_current_timezone()
    if start: qs = qs.filter(created_at__gte=datetime.combine(start, time.min, zone))
    if end: qs = qs.filter(created_at__lt=datetime.combine(end + timedelta(days=1), time.min, zone))
    return qs


# ---------------------------------------------------------------- conditions

ONE_VALUE = ('q', 'page', 'limit', 'sort', 'from', 'to', 'export')


def given(query):
    """The address of a list as plain values. A condition named more than once has several values, joined by commas; for the rest the
    last one counts, so an address like ?page=1&page=2 opens page 2."""
    return {k: values[-1] if k in ONE_VALUE else ','.join(v for v in values if v) for k, values in query.lists() if values}


def turns(pairs, pages):
    """The addresses at the foot of the list: each page, the one before and after, and each number of rows (from the first page again)."""
    return dict(steps=[dict(number=n, url=link(pairs, page=n)) for n in pages['steps']], previous=pages['previous'] and link(pairs, page=pages['previous']),
                next=pages['next'] and link(pairs, page=pages['next']), sizes=[dict(number=n, url=link(pairs, limit=n)) for n in pages['sizes']])


def link(pairs, **changes):
    """The query of this list with some of its values replaced (None removes one). It is never empty, so more can follow."""
    return '?' + (urlencode([(k, v) for k, v in [*((k, v) for k, v in pairs if k not in changes), *changes.items()] if v not in ('', None)]) or 'page=1')


def conditions(pairs, q, controls, start, end):
    """The conditions in use as labels, each with the address of the list without it."""
    out = [dict(label='검색', value=q, off=link(pairs, q=None))] if q else []
    for c in controls:
        if not c['selected'] or c['selected'] == c['default'] or c['param'] == 'period' and (start or end): continue
        out.append(dict(label=c['label'], value=', '.join(str(o['label']) for o in c['options'] if o['on']), off=link(pairs, **{c['param']: None})))
    if start or end: out.append(dict(label='등록일', value=f"{start or ''} ~ {end or ''}", off=link(pairs, **{'from': None, 'to': None})))
    return out
