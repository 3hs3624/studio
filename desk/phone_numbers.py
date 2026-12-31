"""휴대전화 and 사무실 전화 of a person (ADR-122).

Text messages go to the mobile number only; an incoming call is looked up in both. A feed or a file made before the two were
separate still sends one `phone`: `sort` puts it where its form belongs. People change their own two numbers in the profile
window (`own_contacts`) unless the company switched it off (system property profile.own_contacts), e.g. because its HR system
owns them.
"""
import re

from . import services as s
from .cti import normalize

FIELDS = {'mobile_phone': '휴대전화', 'office_phone': '사무실 전화'}
LABELS = {'full_name': '이름', 'given_name': '이름(명)', 'family_name': '성', 'email': '이메일', **FIELDS, 'employee_id': '사번'}
PROPERTY = 'profile.own_contacts'
MAX = 40
EXTENSION = re.compile(r'\s*[(,]?\s*(?:내선|ext\.?|#|~)\s*(\d{1,6})\s*\)?\s*$', re.I)


def bare(raw):
    """The digits of a number without its extension, in the domestic form."""
    return normalize(EXTENSION.sub('', raw or ''))


def is_office(raw):
    """A domestic landline, a service number such as 1588-1234 or a short extension. Any other form, also one from abroad,
    may be a mobile. Migration 0107 carries a copy of this rule."""
    digits = bare(raw)
    return bool(digits) and (len(digits) < 9 or (digits.startswith('0') and digits[1:2] not in ('0', '1')))


def sort(phone):
    """The one number of an older feed -> the field it belongs to. An empty one says nothing about either field."""
    phone = (phone or '').strip()
    return {('office_phone' if is_office(phone) else 'mobile_phone'): phone} if phone else {}


def check(values, current=None):
    """Refuses a number that could not be used; one that was there before may stay."""
    for key, label in FIELDS.items():
        raw = values.get(key)
        if not raw or (current is not None and raw == getattr(current, key)): continue
        base = EXTENSION.sub('', raw)
        if not re.fullmatch(r'\+?[\d\s().-]+', base): s.fail('INVALID_PHONE', f'{label}는 숫자와 하이픈(-)으로 입력하십시오. 예: ' + ('010-1234-5678' if key == 'mobile_phone' else '02-123-4567'))
        digits = bare(raw)
        if key == 'mobile_phone' and (base != raw or is_office(raw) or not 9 <= len(digits) <= 15):
            s.fail('INVALID_PHONE', '휴대전화 번호를 확인하십시오. 예: 010-1234-5678. 유선 번호는 사무실 전화에 입력합니다.')
        if key == 'office_phone' and not 3 <= len(digits) <= 15: s.fail('INVALID_PHONE', '사무실 전화 번호를 확인하십시오. 예: 02-123-4567, 02-123-4567 내선 12')


def changed(values, current):
    return [key for key, value in values.items() if getattr(current, key) != value]


def own_allowed(organization):
    from .metadata import prop
    return prop(organization, PROPERTY)


def authorize_own(actor):
    if not own_allowed(actor.organization): s.fail('FORBIDDEN', '회사 설정에 따라 본인이 전화번호를 수정할 수 없습니다. 사용자 관리 담당자에게 요청하십시오.', 403)


def save_own(actor, data, request_id):
    """The two numbers of the person at the keyboard. The history names the fields, never the numbers."""
    from .models import PrivacyAccessEvent, UserProfile
    s.check_fields(data, [*FIELDS, 'expected_version'], [*FIELDS, 'expected_version'])
    s.version(actor, data)
    profile = UserProfile.objects.select_for_update().get(person=actor)
    values = {key: s.text(data, key, MAX, required=False) for key in FIELDS}
    check(values, profile)
    fields = changed(values, profile)
    if fields:
        UserProfile.objects.filter(pk=profile.pk).update(**{key: values[key] for key in fields})
        s.bump(actor)
        PrivacyAccessEvent.objects.create(organization=actor.organization, actor=actor, subject=actor, action='UPDATE', request_id=request_id)
        s.record(actor, actor, 'OWN_CONTACTS_CHANGED', request_id, after={'reason': '본인 수정', 'profile_fields': fields})
    return {'id': str(actor.id), 'version': actor.row_version, 'changed': fields}, 200
