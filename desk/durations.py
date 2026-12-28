"""How a length of time is written (ADR-095): units that are zero are left out, and time measured by a business calendar
says so and is never turned into days, because a working day is not 24 hours."""


def span(minutes, days=False):
    minutes = int(abs(minutes))
    day, minutes = divmod(minutes, 1440) if days else (0, minutes)
    hour, minute = divmod(minutes, 60)
    return ' '.join(f'{n}{unit}' for n, unit in ((day, '일'), (hour, '시간'), (minute, '분')) if n) or '0분'


def round_the_clock(calendar):
    """A calendar without closed hours: its time is ordinary time."""
    return len(calendar['weekdays']) == 7 and calendar['starts_at'] == '00:00' and calendar['ends_at'] == '24:00' and not calendar['holidays']


def by_calendar(minutes, calendar):
    return span(minutes, True) if round_the_clock(calendar) else f'업무 시간 {span(minutes)}'
