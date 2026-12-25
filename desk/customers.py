"""고객사 관리 (C-40, ADR-079): the organizations of this installation and where their policy values come from.

Every record and setting already belongs to an organization and nobody reads another one's, so an organization is a
customer or an affiliate. The platform operator (STUDIO_PLATFORM_OPERATORS) registers customers here and names the
organization that gives the common policy values. The page shows counts and settings, never the records of a customer.
"""
import re

from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.core.exceptions import ValidationError
from django.db.models import Count, Q

from . import services as s
from .api import command, endpoint, query
from .models import Group, Organization, Person, RoleGrant
from .sam_views import _render

CODE = re.compile(r'[A-Z][A-Z0-9_-]{1,29}')
FIELDS = ['code', 'name', 'common_id', 'reason']


def require(p):
    from .scheduler import operator
    if not operator(p): s.fail('FORBIDDEN', '고객사는 플랫폼 운영자(STUDIO_PLATFORM_OPERATORS)가 관리합니다.', 403)


def _rows(): return Organization.objects.select_related('common').annotate(people=Count('person', filter=Q(person__active=True), distinct=True)).order_by('name')


def data(o):
    return dict(id=str(o.id), code=o.code, name=o.name, active=o.active, common=dict(id=str(o.common_id), name=o.common.name) if o.common_id else None, version=o.row_version)


def _common(raw, own=None):
    """One level only: the organization that gives the common values follows nobody."""
    if not raw: return None
    found = Organization.objects.filter(id=s.identifier(raw), active=True).first()
    if not found: s.fail('NOT_FOUND', '공통 값을 주는 조직을 찾을 수 없습니다.', 404)
    if found.common_id or own and (found.id == own.id or own.followers.exists()): s.fail('COMMON_CHAIN', '공통 값은 한 단계만 이어집니다. 다른 조직의 값을 따르지 않는 조직을 고르십시오.', 409)
    return found


def _named(given, own=None):
    code = s.text(given, 'code', 30).upper()
    if not CODE.fullmatch(code): s.fail('INVALID_FIELD', '고객사 코드는 영문 대문자로 시작하고 영문, 숫자, -, _로 2~30자입니다.')
    if Organization.objects.filter(code=code).exclude(id=own.id if own else None).exists(): s.fail('CODE_EXISTS', '이미 쓰고 있는 코드입니다.', 409)
    return code, s.text(given, 'name', 200)


def create(p, given, request_id, target):
    """A customer with its first administrator, who changes the password at the first login."""
    first = ['admin_username', 'admin_name', 'admin_password']
    s.check_fields(given, [*FIELDS, *first], ['code', 'name', 'reason', *first])
    from .security_policy import change_password
    code, name = _named(given)
    username, User = s.text(given, 'admin_username', 150), get_user_model()
    try: User._meta.get_field('username').run_validators(username)
    except ValidationError: s.fail('INVALID_INPUT', '로그인 ID 형식을 확인하십시오.')
    if User.objects.filter(username=username).exists(): s.fail('USER_EXISTS', '이미 사용 중인 로그인 ID입니다.', 409)
    o = Organization.objects.create(code=code, name=name, common=_common(given.get('common_id')))
    person = Person.objects.create(organization=o, user=User.objects.create_user(username=username, password=None), display_name=s.text(given, 'admin_name', 200))
    try: change_password(person, given['admin_password'] if isinstance(given['admin_password'], str) else '', force=True)
    except ValidationError as exc: s.fail('INVALID_PASSWORD', ' '.join(exc.messages))
    RoleGrant.objects.create(organization=o, person=person, role='ORG_ADMIN')
    Group.objects.create(organization=o, name='IT 서비스 데스크', triage=True)
    s.record(p, o, 'CUSTOMER_CREATED', request_id, after=dict(data(o), reason=s.text(given, 'reason', 500), admin=username))
    return data(o), 201


def update(p, given, request_id, target):
    s.check_fields(given, [*FIELDS, 'active', 'expected_version'], [*FIELDS, 'active', 'expected_version'])
    o = Organization.objects.select_for_update().filter(id=s.identifier(target)).first()
    if not o: s.fail('NOT_FOUND', '고객사를 찾을 수 없습니다.', 404)
    s.version(o, given)
    if type(given['active']) is not bool: s.fail('INVALID_FIELD', '사용 여부를 확인하십시오.')
    if not given['active'] and o.id == p.organization_id: s.fail('SELF_LOCKOUT', '내가 속한 조직은 사용 중지할 수 없습니다.', 409)
    if not given['active'] and o.followers.filter(active=True).exists(): s.fail('IN_USE', '이 조직의 공통 값을 쓰는 고객사가 있습니다.', 409)
    before = data(o)
    o.code, o.name = _named(given, o)
    o.common, o.active = _common(given['common_id'], o), given['active']
    o.row_version += 1
    o.save()
    s.record(p, o, 'CUSTOMER_CHANGED', request_id, before=before, after=dict(data(o), reason=s.text(given, 'reason', 500)))
    return data(o), 200


OPS = {'cus_create': create, 'cus_update': update}


def authorize(p, op, target): require(p)


def mutate(p, op, given, request_id, target): return OPS[op](p, given, request_id, target)


@endpoint(['GET', 'POST', 'PATCH'])
def api(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'cus_create')
    if request.method == 'PATCH' and id: return command(request, 'cus_update', id)
    if request.method != 'GET' or id: s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    require(request.actor)
    query(request, [])
    return dict(items=[dict(data(o), people=o.people) for o in _rows()])


@login_required
def page(request):
    from .policies import differences
    def build(c, p):
        require(p)
        rows = [dict(data(o), people=o.people, own=o.id == p.organization_id, differences=differences(o) if o.common_id else []) for o in _rows()]
        c.update(customers=rows, sources=[r for r in rows if r['active'] and not r['common']])
    return _render(request, 'customers.html', build)
