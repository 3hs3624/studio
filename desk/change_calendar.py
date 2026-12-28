"""Change calendar: planned work and freeze periods by month or week (ADR-070)."""
from calendar import Calendar
from datetime import date, datetime, time, timedelta

from django.contrib.auth.decorators import login_required
from django.utils import timezone

from . import change_control as cc, tenancy
from .metadata_views import _runtime
from .models import ChangeCI, ChangeFreeze

WEEKDAYS = ['일', '월', '화', '수', '목', '금', '토']
SHOWN = ('PLANNING', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'POST_APPROVAL', 'REVIEW', 'CLOSED')
LIMIT = 500
PER_DAY = 3  # shown in a cell of the month; the others open with "외 N건"


def _day(raw, default):
    try: return date.fromisoformat(raw or '')
    except ValueError: return default


def _start(day): return timezone.make_aware(datetime.combine(day, time.min))


def span(view, day):
    """The days a view shows, always whole weeks from Sunday."""
    if view == 'week':
        first = day - timedelta(days=(day.weekday() + 1) % 7)
        return [first + timedelta(days=i) for i in range(7)]
    return list(Calendar(firstweekday=6).itermonthdates(day.year, day.month))


def step(view, day, direction):
    if view == 'week': return day + timedelta(days=7 * direction)
    first = day.replace(day=1)
    return first - timedelta(days=1) if direction < 0 else first + timedelta(days=32)


def _holidays(p):
    from .models import BusinessCalendar
    chosen = tenancy.calendar(p.organization) or BusinessCalendar.objects.filter(organization=p.organization).order_by('created_at').first()
    return {d: (chosen.holiday_names or {}).get(d, '휴일') for d in chosen.holidays} if chosen else {}


def _overlap(rows):
    """Changes still to be done that share a configuration item with another one in the same hours: {id: [numbers]}."""
    busy = {c.id: c for c in rows if c.status in cc.BUSY_CHANGE}
    by_ci = {}
    for change_id, ci_id in ChangeCI.objects.filter(change_id__in=busy).values_list('change_id', 'ci_id'):
        by_ci.setdefault(ci_id, []).append(busy[change_id])
    clash = {}
    for group in by_ci.values():
        for a in group:
            for b in group:
                if a.id != b.id and a.planned_start < b.planned_end and b.planned_start < a.planned_end:
                    clash.setdefault(a.id, set()).add(b.number)
    return {k: sorted(v) for k, v in clash.items()}


def _rows(p, kind, low, high):
    if kind == 'work':
        from . import change_work as cw
        rows = cw.work_query(p).exclude(status='CANCELLED')
    else: rows = cc.change_query(p).filter(status__in=SHOWN)
    return list(rows.filter(planned_start__lt=high, planned_end__gt=low).order_by('planned_start', 'number')[:LIMIT + 1])


def weeks(p, view, day, kind='change'):
    days = span(view, day)
    low, high = _start(days[0]), _start(days[-1] + timedelta(days=1))
    rows = _rows(p, kind, low, high)
    cut, rows = len(rows) > LIMIT, rows[:LIMIT]
    frozen = list(ChangeFreeze.objects.filter(organization=p.organization, active=True, starts_at__lt=high, ends_at__gt=low).order_by('starts_at'))
    clash, today = _overlap(rows) if kind == 'change' else {}, timezone.localdate()
    free, cells = _holidays(p), []
    for d in days:
        begin, end = _start(d), _start(d + timedelta(days=1))
        shown = [dict(id=c.id, number=c.number, title=c.title, type=getattr(c, 'type', ''), status=c.status, starts=c.planned_start if c.planned_start >= begin else None,
                      clash=clash.get(c.id)) for c in rows if c.planned_start < end and c.planned_end > begin]
        fits = len(shown) if view == 'week' or len(shown) == PER_DAY + 1 else PER_DAY
        cells.append(dict(date=d, holiday=free.get(d.isoformat()), name=WEEKDAYS[(d.weekday() + 1) % 7], today=d == today, outside=view == 'month' and d.month != day.month,
                          freezes=[dict(name=f.name, reason=f.reason) for f in frozen if f.starts_at < end and f.ends_at > begin],
                          changes=shown[:fits], more=shown[fits:]))
    return [cells[i:i + 7] for i in range(0, len(cells), 7)], cut


@login_required
def page(request):
    def build(c, p):
        cc.require_staff(p)
        view = 'week' if request.GET.get('view') == 'week' else 'month'
        today = timezone.localdate()
        day = _day(request.GET.get('date'), today)
        if not 2000 <= day.year <= 2100: day = today
        kind = 'work' if request.GET.get('kind') == 'work' else 'change'
        rows, cut = weeks(p, view, day, kind)
        first, last = rows[0][0]['date'], rows[-1][-1]['date']
        title = f'{day.year}년 {day.month}월' if view == 'month' else f'{first:%Y-%m-%d} ~ {last:%Y-%m-%d}'
        c.update(weeks=rows, weekdays=WEEKDAYS, view=view, day=day, today=today, period=title, cut=cut, limit=LIMIT, kind=kind,
                 previous=step(view, day, -1), following=step(view, day, 1), _template='change-calendar.html')
    return _runtime(request, build)
