"""Duties an organization can give to people of their own (ADR-077).

A duty has its own permission, which only its role carries. While nobody holds it, the people of the wider permission do
the work, as they always did; the first person who gets the role takes the duty over. So a small team needs no extra
roles, and naming a 문제 관리자 is enough to separate that duty from the change managers.
"""
from .access_cache import cached

# duty -> (its permission, the wider permissions that stand in while nobody holds it)
DUTIES = {
    'PROBLEM': ('problem.manage', ('change.manage',)),
    'CHANGE': ('change.manage', ()),
    'RELEASE': ('release.manage', ('change.manage',)),
    'KNOWLEDGE': ('knowledge.review', ('service.manage', 'change.manage')),
    'SLA_CONFIRM': ('sla.confirm', ('service.manage',)),
}
PROCESS_MANAGERS = ('change.manage', 'problem.manage', 'release.manage')  # 업무 관리자: they see each other's records


@cached('duty_assigned')
def assigned(organization, permission):
    """Does somebody hold the role of this duty? Asked for every list, so it reads the grants, not the people."""
    from .models import CustomRoleGrant, RoleDefinition, RoleGrant, ScopedRoleGrant
    from .access_graph import grouped_roles
    from .permissions import BUILTIN, people_with
    system = [key for key, codes in BUILTIN.items() if permission in codes]
    from .admin_access import added, only_added
    automatic = {key for _, key in added(organization)[1]}  # admin holds every role without taking a duty over (ADR-107)
    people = RoleGrant.objects.filter(organization=organization, role__in=system, person__active=True, person__user__is_active=True)
    if any(not only_added(row.person, [row.role]) if row.role in automatic else True for row in people.select_related('person__organization')): return True
    own = [role.id for role in RoleDefinition.objects.filter(organization=organization, active=True) if permission in role.permissions]
    given = CustomRoleGrant.objects.filter(organization=organization, role_id__in=own, active=True, person__active=True, person__user__is_active=True) if own else ()
    if any(not only_added(row.person, [row.role_id]) if str(row.role_id) in automatic else True for row in given): return True
    # a role given to a department or a group counts when that has a member
    return (ScopedRoleGrant.objects.filter(organization=organization, role_key__in=[*system, *map(str, own)]).exists() and grouped_roles(organization.id)
            and any(not only_added(x, [*system, *own]) for x in people_with(organization, permission)))


def _codes(organization, duty):
    own, wider = DUTIES[duty]
    return (own,) if not wider or assigned(organization, own) else wider


def may(person, duty):
    from .permissions import allowed
    return any(allowed(person, code) for code in {DUTIES[duty][0], *_codes(person.organization, duty)})


def people(organization, duty):
    """Who does the duty now, each person once."""
    from .permissions import people_with
    found = {x.id: x for code in _codes(organization, duty) for x in people_with(organization, code)}
    return list(found.values())


WORK = {'PROBLEM': ('PROBLEM_MANAGER', '문제의 접수와 배정, 취소, 관찰 종료, 종료 확인'), 'RELEASE': ('RELEASE_MANAGER', '릴리스 계획과 배포 검토'),
        'KNOWLEDGE': ('KNOWLEDGE_REVIEWER', '지식의 공개 승인, 승인 반려, 유효 확인, 폐기'), 'SLA_CONFIRM': ('SERVICE_OWNER', 'SLA 계약 적용과 평가 확정')}


def notice(organization, role):
    """What giving this role changes for others: the people who stood in stop doing the duty. None for the other roles."""
    from .admin_access import permitted_only
    from .permissions import people_with
    duty = next((duty for duty, (key, _) in WORK.items() if key == role), None)
    if not duty: return None
    own, wider = DUTIES[duty]
    holders = {x.id for x in people_with(organization, own) if not permitted_only(x, own)}
    others = {x.id: x for code in wider for x in people_with(organization, code) if x.id not in holders and not permitted_only(x, own)}
    others = [x for x in others.values() if not may(x, duty) or not holders]
    names = ', '.join(x.display_name for x in others[:5]) + (f' 외 {len(others) - 5}명' if len(others) > 5 else '')
    if not others: return None
    if holders: return dict(taken=True, text=f'이 업무는 역할을 가진 사람만 합니다: {WORK[duty][1]}. 역할이 없어 할 수 없는 관리자: {names}')
    return dict(taken=False, text=f'지금은 이 역할을 가진 사람이 없어 다음 관리자가 대신합니다: {names}. 역할을 주면 받은 사람만 할 수 있으므로, 계속할 사람에게도 함께 주십시오. 업무: {WORK[duty][1]}')


def process_manager(person):
    from .permissions import allowed
    return any(allowed(person, code) for code in PROCESS_MANAGERS)
