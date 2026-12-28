"""고객사 관리 (C-40, ADR-081): the customers this installation is run for, and the people who handle each of them.

A customer is a Tenant of the organization. The system administrator registers it with a code, a name and a working
calendar, and says who belongs to it (소속) and who handles it besides the own one (담당). The page counts records and
shows where the settings of a customer differ from the common ones; it never shows the records themselves, so an
administrator can manage a customer without handling it.
"""
import re

from django.contrib.auth.decorators import login_required
from django.db.models import Q

from . import lookups, services as s, tenancy
from .api import command, endpoint, query
from .models import BusinessCalendar, Person, Tenant, TenantMember
from .sam_views import _render

CODE = re.compile(r'[A-Z][A-Z0-9_-]{1,29}')
FIELDS = ['code', 'name', 'calendar_id', 'reason']
ROLES = {'HOME': '소속', 'HANDLES': '담당', 'NONE': '제외'}


def require(p):
    from .permissions import require as need
    need(p, 'iam.manage')


def data(t):
    return dict(id=str(t.id), code=t.code, name=t.name, is_default=t.is_default, active=t.active, calendar=dict(id=str(t.calendar_id), name=t.calendar.name) if t.calendar_id else None, version=t.row_version)


def _rows(organization): return Tenant.objects.filter(organization=organization).select_related('calendar').order_by('-is_default', 'name')


def _home(t): return Q(tenant=t) | Q(tenant__isnull=True) if t.is_default else Q(tenant=t)


def people(t):
    """[(person, 소속 or 담당)] of a customer. Called outside the scope of the person who asks."""
    active = Person.objects.filter(organization_id=t.organization_id, active=True).select_related('user', 'profile').order_by('profile__full_name')
    home = active.filter(_home(t))
    return [(x, 'HOME') for x in home] + [(x, 'HANDLES') for x in active.filter(handled_tenants__tenant=t).exclude(id__in=home.values('id'))]


def _named(p, given, own=None):
    code = s.text(given, 'code', 30).upper()
    if not CODE.fullmatch(code): s.fail('INVALID_FIELD', '고객사 코드는 영문 대문자로 시작하고 영문, 숫자, -, _로 2~30자입니다.')
    if Tenant.objects.filter(organization=p.organization, code=code).exclude(id=own.id if own else None).exists(): s.fail('DUPLICATE_CODE', '이미 쓰고 있는 코드입니다.', 409)
    return code, s.text(given, 'name', 200)


def _calendar(p, raw):
    if not raw: return None
    found = BusinessCalendar.objects.filter(organization=p.organization, id=s.identifier(raw)).first()
    if not found: s.fail('NOT_FOUND', '업무 달력을 찾을 수 없습니다.', 404)
    return found


def create(p, given, request_id, target):
    s.check_fields(given, FIELDS, ['code', 'name', 'reason'])
    from .metadata import prop
    if not prop(p.organization, 'customer.several'): s.fail('SINGLE_CUSTOMER', '한 고객사로 쓰도록 정해 고객사를 추가할 수 없습니다. 첫 건을 등록하기 전이면 시스템 속성 "여러 고객사 사용"에서 바꿀 수 있습니다.', 409)
    code, name = _named(p, given)
    t = Tenant.objects.create(organization=p.organization, code=code, name=name, calendar=_calendar(p, given.get('calendar_id')))
    s.record(p, t, 'CUSTOMER_CREATED', request_id, after=dict(data(t), reason=s.text(given, 'reason', 500)))
    return data(t), 201


def _get(p, target):
    t = Tenant.objects.select_for_update(of=('self',)).select_related('organization').filter(organization=p.organization, id=s.identifier(target)).first()
    if not t: s.fail('NOT_FOUND', '고객사를 찾을 수 없습니다.', 404)
    return t


def update(p, given, request_id, target):
    s.check_fields(given, [*FIELDS, 'active', 'expected_version'], [*FIELDS, 'active', 'expected_version'])
    t = _get(p, target)
    s.version(t, given)
    if type(given['active']) is not bool: s.fail('INVALID_FIELD', '사용 여부를 확인하십시오.')
    if t.is_default and not given['active']: s.fail('DEFAULT_CUSTOMER', '기본 고객사는 사용을 중지할 수 없습니다.', 409)
    before = data(t)
    t.code, t.name = _named(p, given, t)
    t.calendar, t.active = _calendar(p, given['calendar_id']), given['active']
    s.bump(t)
    s.record(p, t, 'CUSTOMER_CHANGED', request_id, before=before, after=dict(data(t), reason=s.text(given, 'reason', 500)))
    return data(t), 200


def _still(person, t):
    """What the person has to hand over before leaving a customer."""
    from .handover import open_approvals, open_records
    with tenancy.only(t):
        return sum(rows.count() for _, rows in open_records(person)) + sum(rows.count() for rows in open_approvals(person).values())


def assign(p, given, request_id, target):
    """HOME: the person belongs to this customer. HANDLES: handles it besides the own one. NONE: no longer handles it."""
    s.check_fields(given, ['person_id', 'role', 'reason'], ['person_id', 'role', 'reason'])
    t, role = _get(p, target), given['role']
    if role not in ROLES: s.fail('INVALID_FIELD', '소속, 담당, 제외 가운데 고르십시오.')
    person = Person.objects.select_for_update().filter(organization=p.organization, id=s.identifier(given['person_id']), active=True).first()
    if not person: s.fail('NOT_FOUND', '사용 중인 사용자를 찾을 수 없습니다.', 404)
    if not t.active and role != 'NONE': s.fail('TENANT_INACTIVE', '사용을 중지한 고객사입니다.', 409)
    home = Tenant.objects.get(id=person.tenant_id or tenancy.default_id(p.organization_id))
    if home.id == t.id:
        if role == 'HOME': s.fail('NOTHING_CHANGED', '이미 이 고객사 소속입니다.', 409)
        s.fail('HOME_CUSTOMER', '소속 고객사입니다. 다른 고객사를 소속으로 정하면 바뀝니다.', 409)
    member = TenantMember.objects.filter(person=person, tenant=t)
    if role == 'HANDLES':
        if member.exists(): s.fail('NOTHING_CHANGED', '이미 이 고객사를 맡고 있습니다.', 409)
        TenantMember.objects.create(organization=p.organization, person=person, tenant=t)
    else:
        left = home if role == 'HOME' else t
        if role == 'NONE' and not member.exists(): s.fail('NOTHING_CHANGED', '이 고객사를 맡고 있지 않습니다.', 409)
        count = 0 if role == 'HOME' and TenantMember.objects.filter(person=person, tenant=left).exists() else _still(person, left)
        if count: s.fail('STILL_HOLDS', f'{person.display_name}님이 {left.name}에서 맡고 있는 건과 결재가 {count}건 있습니다. 인계한 뒤에 바꾸십시오.', 409)
        member.delete()
        if role == 'HOME':
            person.tenant = t
            s.bump(person)
    s.record(p, person, 'CUSTOMER_ASSIGNED', request_id, before=dict(home=home.code), after=dict(customer=t.code, role=role, reason=s.text(given, 'reason', 500)))
    return dict(person=s.person_data(person), customer=t.code, role=role), 200


OPS = {'cus_create': create, 'cus_update': update, 'cus_assign': assign}


def authorize(p, op, target): require(p)


def mutate(p, op, given, request_id, target):
    with tenancy.everything(): return OPS[op](p, given, request_id, target)


@endpoint(['GET', 'POST', 'PATCH'])
def api(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'cus_create')
    if request.method == 'PATCH' and id: return command(request, 'cus_update', id)
    if request.method != 'GET' or id: s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    require(request.actor)
    query(request, [])
    with tenancy.everything(): return dict(items=[dict(data(t), people=[dict(s.person_data(x), role=role) for x, role in people(t)]) for t in _rows(request.actor.organization)])


@endpoint(['POST'])
def assignment(request, id): return command(request, 'cus_assign', id)


@login_required
def page(request):
    from .launch_checks import badge
    from .policies import differences
    def build(c, p):
        require(p)
        with tenancy.everything():
            c.update(customers=[dict(data(t), people=[dict(name=x.display_name, role=role, label=ROLES[role]) for x, role in people(t)], differences=differences(t)) for t in _rows(p.organization)],
                     calendars=list(BusinessCalendar.objects.filter(organization=p.organization).order_by('name')),
                     staff=lookups.options(p, 'person', stopped=True))
        from .metadata import prop
        c['divided'], c['may_add'] = len(c['customers']) > 1, prop(p.organization, 'customer.several')
        c['launch_badge'] = row = badge(p.organization, 'customers')
        if c['may_add']: c['launch_badge'] = dict(row, tone='FREE', text='고객사 추가는 언제든')  # only the way of dividing is locked, not this page
    return _render(request, 'customers.html', build)


@login_required
def choose(request):
    """The customer picked at the top of the screen, kept until the person picks another one or signs out."""
    from django.http import HttpResponseNotAllowed
    from django.shortcuts import redirect
    from django.utils.http import url_has_allowed_host_and_scheme
    if request.method != 'POST': return HttpResponseNotAllowed(['POST'])
    chosen = request.POST.get('tenant', '')
    if chosen in {str(t.id) for t in tenancy.choices()}: request.session['tenant'] = chosen
    else: request.session.pop('tenant', None)
    back = request.POST.get('next', '/')
    return redirect(back if url_has_allowed_host_and_scheme(back, allowed_hosts={request.get_host()}, require_https=request.is_secure()) else '/')
