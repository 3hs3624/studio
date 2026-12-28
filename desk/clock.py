"""The time zone a page is written in (ADR-095): the one of the customer the reader is working for, never the one of the
reader's device. The zone is that of the customer's business calendar; without a calendar of its own, and in a list of
several customers, the installation's zone counts."""
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from django.conf import settings
from django.utils import timezone


def of_customer(tenant_id):
    from .models import Tenant
    return Tenant.objects.filter(id=tenant_id).values_list('calendar__timezone', flat=True).first()


def activate(tenant_id):
    name = of_customer(tenant_id) if tenant_id else None
    try:
        if name and name != settings.TIME_ZONE: return timezone.activate(ZoneInfo(name))
    except ZoneInfoNotFoundError: pass
    timezone.deactivate()


def elsewhere():
    return timezone.get_current_timezone_name() != settings.TIME_ZONE
