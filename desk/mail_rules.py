"""알림 메일의 양과 실패 (policy `notice.mail`, ADR-072). The app notice always comes at once; only e-mail waits or is bundled.

- 묶음: assignment and comment mails to one person within the window go out as one mail.
- 업무 시간 밖: with URGENT only P1·P2 incidents and emergency changes are mailed at once, the rest at the next opening.
- A person may turn their e-mails off; approval requests are mailed anyway.
"""
import re
from datetime import timedelta
from zoneinfo import ZoneInfo

from django.utils import timezone

from .business_time import window
from .models import BusinessCalendar, ChangeRequest, NotificationDelivery

RETRY_MINUTES = (1, 5, 30)
ASKS = re.compile(r'^\[[^\]]*(승인 요청|결재)')
COMMENT = '[댓글]'


def _policy(organization):
    from .policies import values
    return values(organization, 'notice.mail')


def asks_decision(n): return n.kind == 'APPROVAL_REQUESTED' or bool(ASKS.match(n.subject))


def bundled(n): return n.kind in ('WORK_ASSIGNED', 'REQUEST_READY') or n.kind == 'RECORD_NOTICE' and n.subject.startswith(COMMENT)


def urgent(n):
    if n.ticket_id: return n.ticket.type == 'INCIDENT' and n.ticket.incident.priority <= 2
    return n.object_key == 'CHANGE' and ChangeRequest.objects.filter(id=n.object_id, type='EMERGENCY').exists()


def _opening(person, now):
    """None inside working hours, else when they begin again. Without a calendar with working days: Monday to Friday 9 to 18."""
    from .tenancy import calendar
    row = calendar(person) or next((c for c in BusinessCalendar.objects.filter(organization=person.organization).order_by('-created_at')[:20] if len(c.weekdays) < 7), None)
    calendar = dict(weekdays=row.weekdays, starts_at=row.starts_at, ends_at=row.ends_at) if row else dict(weekdays=[0, 1, 2, 3, 4], starts_at='09:00', ends_at='18:00')
    zone, holidays = ZoneInfo(row.timezone) if row else timezone.get_default_timezone(), set(row.holidays) if row else set()
    day = now.astimezone(zone).date()
    for _ in range(60):
        hours = window(day, calendar, zone, holidays)
        if hours and now < hours[1]: return hours[0] if now < hours[0] else None
        day += timedelta(days=1)
    return None


def send_at(notification, channel, now=None):
    """When the first attempt of an e-mail is due; None: at once."""
    now, given = now or timezone.now(), _policy(notification.organization)
    at = None
    if given['after_hours'] == 'URGENT' and not urgent(notification): at = _opening(notification.recipient, now)
    if at is None and given['bundle_minutes'] and bundled(notification):
        waiting = NotificationDelivery.objects.filter(channel=channel, status='PENDING', attempts=0, next_attempt_at__gt=now, notification__recipient_id=notification.recipient_id).select_related('notification')
        first = next((d for d in waiting.order_by('next_attempt_at') if bundled(d.notification)), None)
        at = first.next_attempt_at if first else now + timedelta(minutes=given['bundle_minutes'])
    return at


def attempts(organization):
    """(how often a mail is tried, minutes before each retry) or None: the system property and its back-off."""
    chosen = _policy(organization)['attempts']
    return None if chosen is None else (chosen, RETRY_MINUTES)


def refused(notification):
    profile = getattr(notification.recipient, 'profile', None)
    return bool(getattr(profile, 'mail_off', None)) and not asks_decision(notification)


def siblings(delivery, now):
    """The other mails that wait for the same person in the same window."""
    if not _policy(delivery.organization)['bundle_minutes'] or not bundled(delivery.notification): return []
    rows = NotificationDelivery.objects.select_for_update(skip_locked=True, of=('self',)).filter(channel_id=delivery.channel_id, status='PENDING', attempts=0, next_attempt_at__lte=now, notification__recipient_id=delivery.notification.recipient_id)
    return [d for d in rows.exclude(id=delivery.id).order_by('created_at')[:50] if bundled(d.notification)]


def together(contents):
    """One mail out of several."""
    first = contents[0]
    return {**first, 'subject': f"{first['subject']} 외 {len(contents) - 1}건"[:200], 'personal': '\n\n----------\n\n'.join(c['personal'] for c in contents)}
