"""CTI screen pop (ADR-025): an incoming caller number (ANI) is matched to people by their mobile and office phone, and the
agent sees who is calling and that person's recent incidents and service requests within the agent's own scope.

Each lookup that matches someone is recorded as a privacy access event (looking a person up by phone number
reads personal data). Only service staff may look up callers. The CTI middleware opens
``/work/cti?ani=<number>`` in the agent's browser, or calls ``GET /api/v1/cti/lookup?ani=`` with the agent's session.
"""
import re
import uuid

from django.db.models import Q

from . import services as s
from .models import Person, PrivacyAccessEvent

MAX_PEOPLE = 5


def normalize(raw):
    digits = re.sub(r'\D', '', raw or '')
    if digits.startswith('0082'): digits = digits[2:]
    # +82 national numbers (8-10 digits: 2-123-4567 .. 10-1234-5678) -> domestic form with leading 0.
    # Domestic numbers start with 0 or 1 (e.g. 1588-...), never 82, so this is unambiguous.
    if digits.startswith('82') and 10 <= len(digits) <= 12: digits = '0' + digits[2:]
    return digits


def can_lookup(p):
    return s.manager(p) or s.has_permission(p, 'service.work') or s.has_permission(p, 'change.manage')


def lookup(p, ani, request_id=None):
    if not can_lookup(p): s.fail('FORBIDDEN', '발신자 조회는 서비스 담당자만 할 수 있습니다.', 403)
    number = normalize(ani)
    if not 7 <= len(number) <= 15: s.fail('INVALID_NUMBER', '발신 번호를 확인하십시오.')
    from .phone_numbers import bare
    candidates = (Person.objects.filter(organization=p.organization, active=True)
                  .filter(Q(profile__mobile_phone__contains=number[-4:]) | Q(profile__office_phone__contains=number[-4:]))
                  .select_related('profile', 'department').order_by('id')[:500])
    people = [x for x in candidates if number in (bare(x.profile.mobile_phone), bare(x.profile.office_phone))][:MAX_PEOPLE]
    from .catalog import request_query
    rid = uuid.UUID(str(request_id)) if request_id else uuid.uuid4()
    result = []
    for person in people:
        PrivacyAccessEvent.objects.create(organization=p.organization, actor=p, subject=person, action='CTI_LOOKUP', request_id=rid)
        incidents = s.ticket_query(p, True).filter(requested_by=person).order_by('-created_at')[:10]
        requests = request_query(p).filter(requested_by=person).order_by('-created_at')[:10]
        row = lambda t, base: dict(id=str(t.id), number=t.number, title=t.title, status=t.status, created_at=t.created_at.isoformat(), url=f'{base}/{t.id}')
        result.append(dict(id=str(person.id), display_name=person.display_name, department=person.department.name if person.department_id else '',
                           incidents=[row(t, '/work/incidents') for t in incidents], requests=[row(t, '/portal/requests') for t in requests]))
    return dict(ani=number, people=result, screen=f'/work/cti?ani={number}')
