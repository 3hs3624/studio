"""admin 역할·그룹 자동 배정 (ADR-107): the first administrator account holds every role, work group and customer.

It gets them as ordinary assignments, so the normal rules decide what it may do and the role and group screens show and
remove them. `enroll` runs at every start of an installation and gives what the account was never offered before; groups,
roles and customers made later follow at once. What an administrator takes away stays away: the row below is kept with
`kept=False` and never offered again. The system property `admin.join_all` stops new ones.

An assignment made here must not change the work of the others, so it does not count where people are counted:
- the duties that others stand in for while nobody holds the role (duties.assigned),
- steps in which everybody or the majority has to agree, the CAB, automatic assignment, and the last person of a queue.
An assignment an administrator makes on a screen has no row here and counts as any other.
"""
import uuid

from django.db import transaction
from django.db.models import Exists, OuterRef
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from . import services as s
from .access_cache import cached, clear
from .models import (AdminAccess, CustomRoleGrant, Group, Membership, Organization, Person, RoleDefinition, RoleGrant, Tenant, TenantMember)

PROPERTY = 'admin.join_all'
REASON = 'admin 자동 배정'
LEFT_OUT = ('ORG_ADMIN', 'EVERYONE')


def account():
    """The administrator account of the installer, while it is a system administrator."""
    from .first_accounts import ADMIN, current
    return Person.objects.filter(user__username=current(ADMIN), rolegrant__role='ORG_ADMIN', active=True, user__is_active=True).select_related('organization', 'user').first()


def wanted(organization):
    from .metadata import prop
    return prop(organization, PROPERTY)


# ---------------------------------------------------------------- giving

def _offer(person, **what):
    """Remembers that this was offered. False: it was before, so the decision of an administrator stands."""
    return AdminAccess.objects.get_or_create(organization=person.organization, person=person, **what)[1]


def _record(person, obj, action, after): s.record(person, obj, action, uuid.uuid4(), after={**after, 'reason': REASON})


def _role(person, key):
    held = RoleGrant.objects.filter(person=person, role=key) if key in _builtin() else CustomRoleGrant.objects.filter(person=person, role_id=key, active=True)
    if held.exists() or not _offer(person, role_key=key): return False
    if key in _builtin(): RoleGrant.objects.create(organization=person.organization, person=person, role=key)
    else: CustomRoleGrant.objects.update_or_create(person=person, role_id=key, defaults=dict(organization=person.organization, active=True))
    return True


def _group(person, group):
    if Membership.objects.filter(person=person, group=group).exists() or not _offer(person, group=group): return False
    Membership.objects.create(organization=person.organization, group=group, person=person)
    _record(person, group, 'MEMBERSHIP_CHANGED', {'person_id': str(person.id), 'active': True})
    return True


def _customer(person, tenant):
    home = tenant.is_default if person.tenant_id is None else person.tenant_id == tenant.id
    if home or TenantMember.objects.filter(person=person, tenant=tenant).exists() or not _offer(person, customer=tenant): return False
    TenantMember.objects.create(organization=person.organization, person=person, tenant=tenant)
    _record(person, tenant, 'CUSTOMER_ASSIGNED', {'person_id': str(person.id), 'role': 'HANDLES'})
    return True


def _builtin():
    from .permissions import BUILTIN
    return BUILTIN


@transaction.atomic
def enroll():
    """Everything the account was not offered yet. Returns the names of what it got."""
    from . import tenancy
    from .role_members import role_names
    person = account()
    if not person: return []
    organization = Organization.objects.select_for_update().get(id=person.organization_id)
    if not wanted(organization): return []
    clear()
    names, got = role_names(organization), []
    with tenancy.everything():
        roles = [key for key in names if key not in LEFT_OUT and _role(person, key)]
        got += [names[key] for key in roles]
        got += [f'그룹 {g.name}' for g in Group.objects.filter(organization=organization, active=True).order_by('name') if _group(person, g)]
        got += [f'고객사 {t.name}' for t in Tenant.objects.filter(organization=organization, active=True).order_by('name') if _customer(person, t)]
        if roles: _record(person, person, 'ROLES_CHANGED', {'added': roles})
    if got: person.session_epoch = uuid.uuid4(); s.bump(person)
    clear()
    return got


def _follower(organization_id):
    """The account, once it was enrolled and while new groups are wanted."""
    first = AdminAccess.objects.filter(organization_id=organization_id).select_related('person__organization').first()
    if not first or not wanted(first.person.organization): return None
    person = account()
    return person if person and person.organization_id == organization_id else None


@receiver(post_save, sender=Group, dispatch_uid='admin_access_group')
def _new_group(instance, created, raw=False, **kwargs):
    person = created and not raw and _follower(instance.organization_id)
    if person and _group(person, instance): clear()


@receiver(post_save, sender=RoleDefinition, dispatch_uid='admin_access_role')
def _new_role(instance, created, raw=False, **kwargs):
    person = created and not raw and _follower(instance.organization_id)
    if person and _role(person, str(instance.id)):
        _record(person, person, 'ROLES_CHANGED', {'added': [str(instance.id)]})
        clear()


@receiver(post_save, sender=Tenant, dispatch_uid='admin_access_customer')
def _new_customer(instance, created, raw=False, **kwargs):
    person = created and not raw and _follower(instance.organization_id)
    if person: _customer(person, instance)


# ---------------------------------------------------------------- taken away on a screen

def _given_up(person_id, **what): AdminAccess.objects.filter(person_id=person_id, **what).update(kept=False)


@receiver(post_delete, sender=RoleGrant, dispatch_uid='admin_access_role_gone')
def _role_gone(instance, **kwargs): _given_up(instance.person_id, role_key=instance.role)


@receiver(post_delete, sender=Membership, dispatch_uid='admin_access_group_gone')
def _group_gone(instance, **kwargs): _given_up(instance.person_id, group_id=instance.group_id)


@receiver(post_delete, sender=TenantMember, dispatch_uid='admin_access_customer_gone')
def _customer_gone(instance, **kwargs): _given_up(instance.person_id, customer_id=instance.tenant_id)


def custom_role_changed(role_id, person_ids):
    """A role of the organization is taken back without deleting the grant (role_members.change)."""
    AdminAccess.objects.filter(role_key=str(role_id), person_id__in=person_ids).update(kept=False)


# ---------------------------------------------------------------- not counted

@cached('admin_access_added')
def added(organization):
    """(person ids, {(person id, role key)}, {(person id, group id)}) of the automatic assignments."""
    rows = list(AdminAccess.objects.filter(organization=organization, kept=True).values_list('person_id', 'role_key', 'group_id'))
    return {p for p, _, _ in rows}, {(p, r) for p, r, _ in rows if r}, {(p, g) for p, _, g in rows if g}


def regular(memberships):
    """Members of groups without the automatic ones (a Membership query)."""
    return memberships.exclude(Exists(AdminAccess.objects.filter(kept=True, person_id=OuterRef('person_id'), group_id=OuterRef('group_id'))))


def only_added(person, roles=(), groups=()):
    """Whether this person has these roles, or is in these groups, through nothing but automatic assignments."""
    people, by_role, by_group = added(person.organization)
    if person.id not in people: return False
    from .access_graph import chain, effective_groups
    from .models import GroupDepartment, ScopedRoleGrant
    departments = {d.id: at for at, d in enumerate(chain(person))}
    def linked(rows): return any(r.department_id in departments and (not departments[r.department_id] or r.include_children) for r in rows)
    def in_group(ident):
        direct = Membership.objects.filter(person=person, group_id=ident).exists() and (person.id, ident) not in by_group
        return direct or linked(GroupDepartment.objects.filter(group_id=ident))
    roles, groups = {str(r) for r in roles}, {str(g) for g in groups}
    mine = [e['group'].id for e in effective_groups(person).values()]
    if any(str(g) in groups and in_group(g) for g in mine): return False
    if roles:
        direct = {*RoleGrant.objects.filter(person=person, role__in=roles).values_list('role', flat=True),
                  *(str(x) for x in CustomRoleGrant.objects.filter(person=person, active=True).values_list('role_id', flat=True))} & roles
        if any((person.id, key) not in by_role for key in direct): return False
        scoped = ScopedRoleGrant.objects.filter(organization=person.organization, role_key__in=roles)
        if linked(scoped.filter(department__isnull=False)): return False
        if any(in_group(g) for g in scoped.filter(group_id__in=mine).values_list('group_id', flat=True)): return False
    return True


def permitted_only(person, permission):
    """Whether this person has the permission through nothing but automatic assignments."""
    if person.id not in added(person.organization)[0]: return False
    from .access_graph import role_capabilities, role_rows
    return only_added(person, [r['key'] for r in role_rows(person) if permission in role_capabilities(person.organization, r['key'])])


def without(people, roles=(), groups=(), permission=None):
    """These people without those who are among them only through automatic assignments; everybody when nobody else is left."""
    people = list(people)
    if not people or not added(people[0].organization)[0]: return people
    if permission: return [x for x in people if not permitted_only(x, permission)] or people
    return [x for x in people if not only_added(x, roles, groups)] or people
