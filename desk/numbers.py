"""건 번호 (C-39, ADR-079, ADR-080): 약자-연도-순번, or the random form the product used before.

The sequential form is the default. An organization can choose another one before its first record is registered: system
properties `number.sequential`, `number.year` and `number.digits`. Records keep the number they have. A number is taken from a counter inside the transaction that creates
the record, and a cancelled record keeps its number, so no number is used twice.
"""
import re
import uuid

from django.utils import timezone

PROPERTIES = ('number.sequential', 'number.year', 'number.digits')
INCIDENT = re.compile(r'INC-[0-9A-F]{32}|INC-(?:\d{4}-)?\d{4,10}(?![0-9A-Za-z])')  # as it stands in the subject of a mail

SEQUENTIAL = r'^[A-Z]+-([0-9]{4}-)?[0-9]{4,8}$'  # the random form is longer: 10 or 32 characters


def new(organization, prefix, length=10):
    from .launch_checks import starting
    from .metadata import prop
    starting(organization, prefix)
    if not prop(organization, 'number.sequential'): return f'{prefix}-{uuid.uuid4().hex[:length].upper()}'
    from .models import NumberCounter
    year = timezone.localdate().year if prop(organization, 'number.year') else 0
    NumberCounter.objects.get_or_create(prefix=prefix, year=year)
    counter = NumberCounter.objects.select_for_update().get(prefix=prefix, year=year)
    counter.last += 1
    counter.save(update_fields=['last'])
    return '-'.join([prefix, *([str(year)] if year else []), str(counter.last).zfill(prop(organization, 'number.digits'))])


def fixed(organization):
    """Records have been registered with the sequential form: from then on it does not change."""
    from .models import ChangeRequest, ChangeWorkOrder, Problem, Release, Ticket
    return any(m.objects.filter(organization=organization, number__regex=SEQUENTIAL).exists() for m in (Ticket, Problem, ChangeRequest, Release, ChangeWorkOrder))
