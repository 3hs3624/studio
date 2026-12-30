"""Who holds a role, and giving or taking it back for some people at a time (ADR-088).

A role reaches a person directly, through the department, or through a group. `access_graph.role_rows` answers that for one
person; `Holders` answers it for one role in a few queries, however many people there are. The same rules apply to both, and
a test compares them.

Every change names only the people it adds or removes. Nobody else is touched, so a list that is shown in part, searched or
paged can never take a role away from the people it does not show.
"""
import csv
import hashlib
import io
import json

from django.db.models import Q
from django.utils import timezone

from . import services as s
from .access_cache import clear
from .models import (AuditEvent, CustomRoleGrant, Department, Group, GroupDepartment, Membership, Person, RoleDefinition, RoleGrant,
                     ScopedRoleGrant, Ticket)
from .permissions import BUILTIN

PAGE = 50
FOUND = 20
MAX_ROWS = 1000
MAX_PICKED = 500
ROUTES = {'direct': '직접', 'department': '부서', 'group': '그룹'}
ACTIONS = ('role-members', 'role-scopes', 'person-roles', 'role-copy', 'role-bulk', 'role-give')


def people(organization):
    return Person.objects.filter(organization=organization).select_related('user', 'profile', 'department').order_by('profile__full_name', 'user__username', 'id')


def usable(rows): return rows.filter(active=True, user__is_active=True)


def search(rows, text):
    """Every word has to be in the name, the login ID or the department."""
    for word in str(text or '')[:150].split():
        rows = rows.filter(Q(profile__full_name__icontains=word) | Q(user__username__icontains=word) | Q(department__name__icontains=word))
    return rows


def direct_grants(organization, key):
    if key in BUILTIN: return RoleGrant.objects.filter(organization=organization, role=key)
    return CustomRoleGrant.objects.filter(organization=organization, role_id=key, active=True)


class Holders:
    """The people who hold one role and the way each of them got it."""

    def __init__(self, organization, key, every=False):
        """`every`: also what is given to groups and departments while the policy lets only people hold roles (C-46)."""
        from .access_graph import grouped_roles
        from .work_groups import serving
        self.organization, self.key = organization, key
        self.departments = {d.id: d for d in Department.objects.filter(organization=organization)}
        grants = list(ScopedRoleGrant.objects.filter(organization=organization, role_key=key).select_related('department', 'group'))
        self.grouped = every or grouped_roles(organization.id)
        self.by_department = {g.department_id: g.include_children for g in grants if g.department_id}
        self.groups = {g.group_id: g.group for g in grants if g.group_id and g.group.deleted_at is None and serving(g.group)}
        self.group_departments = {}
        for link in GroupDepartment.objects.filter(organization=organization, group_id__in=self.groups):
            self.group_departments.setdefault(link.group_id, {})[link.department_id] = link.include_children

    def chain(self, ident):
        """The department and those above it; nothing when one of them is not in use (as in access_graph.chain)."""
        found = []
        while ident:
            row = self.departments.get(ident)
            if not row or not row.active or row in found: return []
            found.append(row)
            ident = row.parent_id
        return found

    def reached(self, granted):
        """Departments whose people get what was given to `granted` ({department id: with sub-departments})."""
        if not granted: return []
        return [ident for ident in self.departments if any(d.id in granted and (not i or granted[d.id]) for i, d in enumerate(self.chain(ident)))]

    def _route(self, route, group=None):
        if route == 'direct': return Q(id__in=direct_grants(self.organization, self.key).values('person_id'))
        if route in ('department', 'group') and not group and not self.grouped: return Q(pk__in=[])
        if route == 'department': return Q(department_id__in=self.reached(self.by_department))
        groups = [group] if group else list(self.groups)
        found = Q(id__in=Membership.objects.filter(organization=self.organization, group_id__in=groups).values('person_id'))
        for ident in groups: found |= Q(department_id__in=self.reached(self.group_departments.get(ident, {})))
        return found

    def people(self, route=None):
        found = self._route(route) if route in ROUTES else self._route('direct') | self._route('department') | self._route('group')
        return people(self.organization).filter(found)

    def in_department(self, ident): return people(self.organization).filter(department_id__in=self.reached({ident: self.by_department[ident]})).count()

    def in_group(self, ident): return people(self.organization).filter(self._route('group', ident)).count()

    def rows(self, persons):
        """For the table and the file: each person with the paths and, for a direct assignment, its date."""
        persons = list(persons)
        ids = [p.id for p in persons]
        dates, inside = {}, {}
        for start in range(0, len(ids), 500):
            part = ids[start:start + 500]
            dates.update(direct_grants(self.organization, self.key).filter(person_id__in=part).values_list('person_id', 'created_at'))
            for person_id, group_id in Membership.objects.filter(organization=self.organization, group_id__in=self.groups, person_id__in=part).values_list('person_id', 'group_id'):
                inside.setdefault(person_id, set()).add(group_id)
        from .admin_access import added
        automatic = {person_id for person_id, key in added(self.organization)[1] if key == str(self.key)}
        return [dict(person=p, direct=p.id in dates, automatic=p.id in automatic, since=dates.get(p.id), paths=self._paths(p, p.id in dates, inside.get(p.id, ()))) for p in persons]

    def _paths(self, person, direct, member_of):
        if not self.grouped: return ['직접 배정'] if direct else []
        def through(granted):
            return ['부서 ' + d.name + (' (하위 포함)' if i else '') for i, d in enumerate(chain) if d.id in granted and (not i or granted[d.id])]
        chain = self.chain(person.department_id)
        found = (['직접 배정'] if direct else []) + through(self.by_department)
        for ident, group in self.groups.items():
            ways = (['직접 배정'] if ident in member_of else []) + through(self.group_departments.get(ident, {}))
            if ways: found.append('그룹 ' + group.name + ' ← ' + ', '.join(ways))
        return found


# ---------------------------------------------------------------- screens

def screen(actor, key, params):
    """The role tab: groups and departments first, then the people who hold the role."""
    from django.core.paginator import Paginator
    from .organization_management import delegation
    org, holders = actor.organization, Holders(actor.organization, key)
    try: delegation(actor, key); may_change = True
    except s.BusinessError: may_change = False
    route = params.get('route', '') if params.get('route') in ROUTES else ''
    text = params.get('q', '')[:150]
    page = Paginator(search(holders.people(route), text), PAGE).get_page(params.get('page'))
    taken = {}
    for group_id, other in ScopedRoleGrant.objects.filter(organization=org, group__isnull=False).values_list('group_id', 'role_key'): taken.setdefault(group_id, other)
    scoped = {g.id for g in Group.objects.filter(organization=org, active=True, scopedrolegrant__role_key=key)}
    names = role_names(org)
    from .duties import notice
    return dict(
        duty_notice=notice(org, key),
        may_change=may_change, scopable=key != 'ORG_ADMIN', role_grouped=holders.grouped, holder_page=page, holder_rows=holders.rows(page.object_list), holder_q=text, holder_route=route, routes=ROUTES.items(),
        counts=[('전체', holders.people().count())] + [(label, holders.people(r).count()) for r, label in ROUTES.items()],
        role_groups=[dict(id=g.id, name=g.name, active=g.active, people=holders.in_group(g.id), removable=g.id in scoped) for g in sorted(holders.groups.values(), key=lambda g: g.name)],
        role_departments=[dict(id=ident, name=holders.departments[ident].name, children=children, people=holders.in_department(ident)) for ident, children in
                          sorted(holders.by_department.items(), key=lambda x: holders.departments[x[0]].name)],
        with_children=any(holders.by_department.values()),
        group_choices=[dict(id=g.id, name=g.name, other=names.get(taken.get(g.id), '') if g.id in taken else '') for g in Group.objects.filter(organization=org, active=True).order_by('name') if g.id not in scoped],
        department_taken=set(holders.by_department),
        copy_targets=[dict(key=k, name=name) for k, name in names.items() if k not in (key, 'EVERYONE')])


def duty_note(organization, key):
    """Beside a role in the list of a person: that the first holder takes the work from the managers who do it now."""
    from .duties import notice
    found = notice(organization, key)
    return '처음 주면 지금 대신하는 관리자는 이 업무를 할 수 없습니다' if found and not found['taken'] else ''


def role_names(organization):
    from .templatetags.desk_tags import role_label
    return {**{k: '기본 사용자' if k == 'EVERYONE' else role_label(k) for k in BUILTIN},
            **{str(r.id): r.name for r in RoleDefinition.objects.filter(organization=organization, active=True).order_by('name')}}


def workbook(actor, key, params, request):
    """The people of the table, all pages, as a spreadsheet; the download leaves a record (ADR-078)."""
    from . import downloads, xlsx
    holders, name = Holders(actor.organization, key), role_names(actor.organization)[key]
    rows = holders.rows(search(holders.people(params.get('route')), params.get('q', '')))
    downloads.record(actor, 'ROLE', f'역할 배정 사용자 · {name}', len(rows), request)
    return xlsx.workbook([(name, [['이름', '로그인 ID', '부서', '상태', '배정 경로', '직접 배정일']] + [
        [r['person'].display_name, r['person'].user.username, r['person'].department.name if r['person'].department_id else '',
         '사용' if r['person'].active and r['person'].user.is_active else '중지', ' / '.join(r['paths']),
         f"{timezone.localtime(r['since']):%Y-%m-%d}" if r['since'] else ''] for r in rows])])


def person_screen(actor, person):
    """The [보유 역할] tab of a user: every role with its paths, and the roles that can be added."""
    from .access_graph import role_rows
    from .organization_management import delegation
    since = {r.role: r.created_at for r in RoleGrant.objects.filter(organization=actor.organization, person=person)}
    since.update({str(r.role_id): r.created_at for r in CustomRoleGrant.objects.filter(organization=actor.organization, person=person, active=True)})
    def allowed(key):
        try: delegation(actor, key); return True
        except s.BusinessError: return False
    from .admin_access import added
    automatic = {key for person_id, key in added(actor.organization)[1] if person_id == person.id}
    held = [dict(row, automatic=row['key'] in automatic, direct=row['key'] in since, since=since.get(row['key']), removable=row['key'] in since and allowed(row['key'])) for row in role_rows(person)]
    return dict(held_roles=held, addable_roles=[dict(key=k, name=name, note=duty_note(actor.organization, k)) for k, name in role_names(actor.organization).items() if k not in since and k != 'EVERYONE' and allowed(k)])


def find(actor, key, params):
    """GET /api/v1/organization-access/people: people to give the role to, a page at a time."""
    from django.core.paginator import Paginator
    s.require_admin(actor)
    if key not in role_names(actor.organization): s.fail('NOT_FOUND', '역할을 찾을 수 없습니다.', 404)
    pages = Paginator(search(usable(people(actor.organization)), params.get('q')), FOUND)
    page = pages.get_page(params.get('page'))
    rows = list(page.object_list)
    held = set(direct_grants(actor.organization, key).filter(person_id__in=[p.id for p in rows]).values_list('person_id', flat=True))
    return dict(total=pages.count, next=page.next_page_number() if page.has_next() else None,
                items=[dict(id=str(p.id), name=p.display_name, note=p.user.username, detail=p.department.name if p.department_id else '', taken='이미 직접 배정됨' if p.id in held else '') for p in rows])


# ---------------------------------------------------------------- changes

def _check(actor, key, add, remove):
    """Refuses what must not happen, before anything is written. `add` and `remove` are sets of person ids."""
    from .organization_management import delegation
    delegation(actor, key)
    if add & remove: s.fail('INVALID_SELECTION', '같은 사용자를 한 번에 배정하고 회수할 수 없습니다.')
    if add and usable(Person.objects.filter(organization=actor.organization, id__in=add)).count() != len(add): s.fail('INVALID_SELECTION', '현재 조직의 활성 사용자만 선택하십시오.')
    held = direct_grants(actor.organization, key)
    if remove and held.filter(person_id__in=remove).count() != len(remove): s.fail('INVALID_SELECTION', '직접 배정된 사용자만 회수할 수 있습니다. 새로고침하십시오.', 409)
    if key == 'ORG_ADMIN' and remove:
        if actor.id in remove: s.fail('SELF_LOCKOUT', '현재 관리자의 시스템 관리자 역할은 이 화면에서 회수할 수 없습니다.', 409)
        if not held.filter(person__active=True, person__user__is_active=True).exclude(person_id__in=remove).exists(): s.fail('LAST_ADMIN', '시스템 관리자를 최소 한 명 유지하십시오.', 409)


def change(actor, key, add, remove, reason, request_id):
    """Gives the role to `add` and takes the direct assignment back from `remove`. Returns the two lists that changed."""
    from .organization_management import role_object
    org, add, remove = actor.organization, set(add), set(remove)
    _check(actor, key, add, remove)
    held = direct_grants(org, key)
    add -= set(held.filter(person_id__in=add).values_list('person_id', flat=True))
    held.filter(person_id__in=remove).delete() if key in BUILTIN else held.filter(person_id__in=remove).update(active=False)
    if key not in BUILTIN and remove:
        from .admin_access import custom_role_changed
        custom_role_changed(key, remove)
    if key in BUILTIN: RoleGrant.objects.bulk_create([RoleGrant(organization=org, person_id=i, role=key) for i in add])
    else:
        role = role_object(actor, key)
        before = CustomRoleGrant.objects.filter(organization=org, role=role, person_id__in=add)
        again = set(before.values_list('person_id', flat=True))
        before.update(active=True, created_at=timezone.now())
        CustomRoleGrant.objects.bulk_create([CustomRoleGrant(organization=org, person_id=i, role=role) for i in add - again])
    clear()
    if key == 'AGENT' and remove: _check_work(org, remove)
    name = role_names(org)[key]
    AuditEvent.objects.bulk_create([AuditEvent(organization=org, actor=actor, action=action, entity_type='Person', entity_id=i, request_id=request_id,
                                               after_data={'role_key': key, 'role_name': name, 'reason': reason}) for action, ids in (('ROLE_ASSIGNED', add), ('ROLE_REVOKED', remove)) for i in sorted(ids)])
    return sorted(add), sorted(remove)


def _check_work(organization, ids):
    """Someone who can no longer process work must not be left as the assignee of open work."""
    busy = Ticket.objects.filter(organization=organization, assignee_id__in=ids).exclude(status__in=['CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED']).values_list('assignee_id', flat=True)
    names = [p.display_name for p in people(organization).filter(id__in=set(busy)) if 'AGENT' not in s.roles(p)]
    if names: s.fail('OPEN_ASSIGNMENTS', f"진행 중인 업무의 담당자입니다. 그 업무를 먼저 다른 담당자에게 넘기십시오: {', '.join(names[:5])}" + (f' 외 {len(names) - 5}명' if len(names) > 5 else ''), 409)


def run(actor, action, data, request_id, target, reason):
    """The commands of ACTIONS, called by organization_management.mutate. Returns what the history keeps."""
    from .organization_management import ids
    base, org = ['expected_version', 'reason'], actor.organization
    names = role_names(org)
    if action != 'person-roles' and action != 'role-bulk' and target not in names: s.fail('NOT_FOUND', '활성 역할을 찾을 수 없습니다.', 404)
    def picked(name): return {s.identifier(v) for v in ids(data, name)}
    if action == 'role-give':  # people, groups and departments chosen in one window (G-08): all of it or nothing
        parts = {'role-members': ['add_ids'], 'role-scopes': ['add_group_ids', 'add_department_ids', 'include_children']}
        s.check_fields(data, [*base, *parts['role-members'], *parts['role-scopes']], base)
        asked = {name: {k: data[k] for k in (*base, *given) if k in data} for name, given in parts.items() if any(data.get(k) for k in given if k != 'include_children')}
        if not asked: s.fail('INVALID_SELECTION', '역할을 받을 사용자, 그룹, 부서를 고르십시오.')
        after = {}
        for name, given in asked.items(): after.update(run(actor, name, given, request_id, target, reason))
        return after
    if action == 'role-members':
        s.check_fields(data, [*base, 'add_ids', 'remove_ids'], base)
        add, remove = picked('add_ids'), picked('remove_ids')
        if not add and not remove: s.fail('INVALID_SELECTION', '사용자를 선택하십시오.')
        changes = {target: (add, remove)}
    elif action == 'person-roles':
        from .identity_management import person
        s.check_fields(data, [*base, 'add_keys', 'remove_keys'], base)
        member, add, remove = person(actor, target), ids(data, 'add_keys'), ids(data, 'remove_keys')
        if not add and not remove: s.fail('INVALID_SELECTION', '역할을 선택하십시오.')
        if set(add) & set(remove): s.fail('INVALID_SELECTION', '같은 역할을 한 번에 배정하고 회수할 수 없습니다.')
        changes = {key: ({member.id}, set()) for key in add}
        changes.update({key: (set(), {member.id}) for key in remove})
    elif action == 'role-copy':
        s.check_fields(data, [*base, 'target_key', 'route', 'digest'], [*base, 'target_key', 'route', 'digest'])
        found = copy_preview(actor, target, data['target_key'], data['route'])
        if data['digest'] != found['digest']: s.fail('COPY_CHANGED', '대상자가 바뀌었습니다. 대상을 다시 확인하십시오.', 409)
        if not found['add']: s.fail('INVALID_SELECTION', '새로 배정할 사용자가 없습니다.')
        changes = {data['target_key']: (found['add'], set())}
    elif action == 'role-bulk':
        s.check_fields(data, [*base, 'csv', 'digest'], [*base, 'csv', 'digest'])
        found = bulk_preview(actor, data['csv'])
        if found['errors']: s.fail('INVALID_ROWS', f"오류가 있는 행이 {found['errors']}개입니다. 파일을 고친 뒤 다시 확인하십시오.")
        if data['digest'] != found['digest']: s.fail('COPY_CHANGED', '배정 상태가 바뀌었습니다. 파일을 다시 확인하십시오.', 409)
        changes = found['changes']
        if not changes: s.fail('INVALID_SELECTION', '바뀌는 배정이 없습니다.')
    else: return _scopes(actor, target, data, base, names, picked)
    done = {key: change(actor, key, add, remove, reason, request_id) for key, (add, remove) in changes.items()}
    after = dict(added=sum(len(a) for a, _ in done.values()), removed=sum(len(r) for _, r in done.values()), roles=[names[k] for k in done], role_keys=list(done),
                 people={k: dict(added=[str(i) for i in a], removed=[str(i) for i in r]) for k, (a, r) in done.items()})
    if action == 'role-copy': after['copied_from'] = names[target]
    if action == 'person-roles': after['person_id'] = str(target)
    return after


def _scopes(actor, key, data, base, names, picked):
    """Departments and groups of a role, added and removed one by one."""
    from .access_graph import grouped_roles, role_capabilities
    from .organization_management import delegation, role_object, selected
    from .work_groups import UNGROUPABLE, has_open_work
    org = actor.organization
    s.check_fields(data, [*base, 'add_group_ids', 'remove_group_ids', 'add_department_ids', 'remove_department_ids', 'include_children'], base)
    delegation(actor, key)
    if (data.get('add_group_ids') or data.get('add_department_ids')) and not grouped_roles(org.id): s.fail('ROLE_SCOPE_PERSON', '정책 "그룹·부서 단위 역할 부여"가 "사용자만"이어서 그룹이나 부서에 역할을 줄 수 없습니다.', 409)
    if key in UNGROUPABLE: s.fail('PROTECTED_ADMIN', '시스템 관리자는 사용자에게 직접 배정하십시오.')
    if 'include_children' in data and type(data['include_children']) is not bool: s.fail('INVALID_INPUT', '하위 부서 포함 여부를 확인하십시오.')
    grants, role = ScopedRoleGrant.objects.filter(organization=org, role_key=key), role_object(actor, key)
    out, after = {}, {}
    for name, model, field in (('group', Group, 'group_id'), ('department', Department, 'department_id')):
        add, remove = picked(f'add_{name}_ids'), picked(f'remove_{name}_ids')
        rows = selected(actor, model, [str(i) for i in add])
        held = grants.filter(**{f'{field}__in': remove})
        if held.count() != len(remove) or add & remove: s.fail('INVALID_SELECTION', '배정 상태가 바뀌었습니다. 새로고침하십시오.', 409)
        out[name] = (rows, held)
        after.update({f'added_{name}s': [r.name for r in rows], f'removed_{name}s': list(model.objects.filter(id__in=remove).values_list('name', flat=True))})
    groups, leaving = out['group']
    for group in groups:  # a group belongs to one role (ADR-069)
        if ScopedRoleGrant.objects.filter(organization=org, group=group).exists(): s.fail('GROUP_HAS_ROLE', f'"{group.name}" 그룹은 이미 역할에 속합니다. 그룹 화면에서 역할을 바꾸십시오.', 409)
    if 'service.work' in role_capabilities(org, key):
        for grant in leaving.select_related('group'):
            if has_open_work(grant.group): s.fail('OPEN_ASSIGNMENTS', f'"{grant.group.name}" 그룹에 진행 중인 건이 있어 이 역할에서 뺄 수 없습니다.', 409)
    children = data.get('include_children', grants.filter(include_children=True).exists())  # one value per role: packages carry it that way (ADR-067)
    changed = 'include_children' in data and grants.filter(department__isnull=False).exclude(include_children=children).exists()
    if not any(after.values()) and not changed: s.fail('INVALID_SELECTION', '바꿀 그룹이나 부서를 선택하십시오.')
    for rows, held in out.values(): held.delete()
    grants.filter(department__isnull=False).update(include_children=children)
    ScopedRoleGrant.objects.bulk_create([ScopedRoleGrant(organization=org, role_key=key, role=role, group=g) for g in groups] +
                                        [ScopedRoleGrant(organization=org, role_key=key, role=role, department=d, include_children=children) for d in out['department'][0]])
    clear()
    return dict(role_keys=[key], roles=[names[key]], include_children=children, **after)


# ---------------------------------------------------------------- many at once

def _digest(changes):
    return hashlib.sha256(json.dumps([[key, sorted(map(str, a)), sorted(map(str, r))] for key, (a, r) in sorted(changes.items())]).encode()).hexdigest()


def copy_preview(actor, source, target, route):
    """Everyone with the role `source` gets `target` as well: who would be added."""
    from .organization_management import delegation
    s.require_admin(actor)
    names = role_names(actor.organization)
    if source not in names or target not in names or source == target or source == 'EVERYONE': s.fail('INVALID_ROLE', '복사할 역할을 선택하십시오.')
    if route not in ('ALL', 'DIRECT'): s.fail('INVALID_INPUT', '대상 범위를 선택하십시오.')
    delegation(actor, target)
    found = usable(Holders(actor.organization, source).people('direct' if route == 'DIRECT' else None))
    everyone = {p.id: p for p in found}
    held = set(direct_grants(actor.organization, target).values_list('person_id', flat=True))
    add = {i for i in everyone if i not in held}
    return dict(add=add, total=len(everyone), names=[f'{p.display_name} ({p.user.username})' for i, p in everyone.items() if i in add], digest=_digest({target: (add, set())}))


def give_preview(actor, data):
    """Who would hold the role through what is chosen, and how many of them do not hold it yet."""
    from .organization_management import delegation, ids
    s.require_admin(actor)
    org, key = actor.organization, data['role']
    if key not in role_names(org): s.fail('NOT_FOUND', '역할을 찾을 수 없습니다.', 404)
    delegation(actor, key)
    picked, groups, departments = ({s.identifier(v) for v in ids(data, name)} for name in ('add_ids', 'add_group_ids', 'add_department_ids'))
    holders = Holders(org, key)
    links = {}
    for link in GroupDepartment.objects.filter(organization=org, group_id__in=groups): links.setdefault(link.group_id, {})[link.department_id] = link.include_children
    reached = set(holders.reached({i: bool(data.get('include_children')) for i in departments}))
    for granted in links.values(): reached |= set(holders.reached(granted))
    everyone = usable(Person.objects.filter(organization=org))
    chosen = set(everyone.filter(Q(id__in=picked) | Q(department_id__in=reached) | Q(id__in=Membership.objects.filter(organization=org, group_id__in=groups).values('person_id'))).values_list('id', flat=True))
    held = set(holders.people().filter(id__in=chosen).values_list('id', flat=True))
    return dict(total=len(chosen), new=len(chosen - held))


HEADERS = {'로그인 ID': 'username', '로그인ID': 'username', 'username': 'username', '역할': 'role', 'role': 'role', '구분': 'action', 'action': 'action'}
WORDS = {'배정': 'ADD', 'add': 'ADD', '회수': 'REMOVE', 'remove': 'REMOVE'}


def bulk_preview(actor, text):
    """Reads the file and says for each line what would happen. Nothing is written."""
    s.require_admin(actor)
    if not isinstance(text, str) or not text.strip(): s.fail('INVALID_FILE', 'CSV 파일을 선택하십시오.')
    try: lines = [(n, [c.strip() for c in row]) for n, row in enumerate(csv.reader(io.StringIO(text.lstrip('\ufeff'), newline=''), strict=True), 1) if any(c.strip() for c in row)]
    except csv.Error: s.fail('INVALID_FILE', 'CSV 형식을 확인하십시오.')
    head = [HEADERS.get(c) for c in lines[0][1]] if lines else []
    if sorted(h for h in head if h) != ['action', 'role', 'username']: s.fail('INVALID_FILE', '첫 줄에 "로그인 ID, 역할, 구분" 열이 하나씩 있어야 합니다.')
    lines = lines[1:]
    if not lines: s.fail('INVALID_FILE', '배정할 행이 없습니다.')
    if len(lines) > MAX_ROWS: s.fail('INVALID_FILE', f'한 번에 {MAX_ROWS}행까지 처리합니다. 파일을 나누십시오.')
    org, names = actor.organization, role_names(actor.organization)
    known = {}
    for key, name in names.items(): known.setdefault(name, set()).add(key)
    for key in BUILTIN: known.setdefault(key, set()).add(key)
    for role in RoleDefinition.objects.filter(organization=org, active=True): known.setdefault(role.code, set()).add(str(role.id))
    rows = [dict(line=n, **{h: (cells[i] if i < len(cells) else '') for i, h in enumerate(head) if h}) for n, cells in lines]
    found = {p.user.username: p for p in people(org).filter(user__username__in={r['username'] for r in rows})}
    held = {}
    changes, seen = {}, set()
    for r in rows:
        person, keys, word = found.get(r['username']), known.get(r['role'], set()), WORDS.get(r['action'].lower())
        r['name'] = person.display_name if person else ''
        def result(status, note): r.update(status=status, note=note)
        if not person: result('ERROR', '사용자를 찾을 수 없습니다.'); continue
        if len(keys) != 1: result('ERROR', '이름이 같은 역할이 여럿입니다. 역할 코드를 쓰십시오.' if keys else '활성 역할을 찾을 수 없습니다.'); continue
        if not word: result('ERROR', '구분에는 배정 또는 회수를 쓰십시오.'); continue
        key = next(iter(keys))
        r['role'] = names[key]
        if (person.id, key) in seen: result('ERROR', '같은 사용자와 역할이 앞에 있습니다.'); continue
        seen.add((person.id, key))
        if key not in held: held[key] = set(direct_grants(org, key).values_list('person_id', flat=True))
        if word == 'ADD' and not (person.active and person.user.is_active): result('ERROR', '중지된 사용자입니다.'); continue
        if (word == 'ADD') == (person.id in held[key]): result('SAME', '이미 직접 배정됨' if word == 'ADD' else '직접 배정이 없음'); continue
        changes.setdefault(key, (set(), set()))[word == 'REMOVE'].add(person.id)
        r['key'] = key
        result(word, '배정' if word == 'ADD' else '회수')
    for key, (add, remove) in changes.items():
        try: _check(actor, key, add, remove)
        except s.BusinessError as exc:
            for r in rows:
                if r.get('key') == key: r.update(status='ERROR', note=exc.message)
    count = {status: sum(r['status'] == status for r in rows) for status in ('ADD', 'REMOVE', 'SAME', 'ERROR')}
    return dict(rows=rows, changes=changes, errors=count['ERROR'], count=count, digest=_digest(changes))


# ---------------------------------------------------------------- history

LABELS = {'ORGANIZATION_ROLE_MEMBERS': '역할 배정 변경', 'ORGANIZATION_ROLE_SCOPES': '역할의 그룹·부서 변경', 'ORGANIZATION_PERSON_ROLES': '사용자의 보유 역할 변경', 'ORGANIZATION_ROLE_COPY': '역할 복사',
          'ORGANIZATION_ROLE_BULK': '역할 일괄 배정', 'ORGANIZATION_ROLE_GIVE': '역할 부여', 'ORGANIZATION_ROLE_TARGETS': '역할 배정 저장', 'ORGANIZATION_GROUP_TARGETS': '그룹의 부서 저장', 'ORGANIZATION_MENUS': '메뉴·콘솔 권한 저장',
          'ORGANIZATION_DEPARTMENT': '부서 저장'}


def describe(event):
    """What the change did, in words, for the history tab."""
    data, out = event.after_data, []
    if data.get('roles'): out.append(', '.join(data['roles'][:5]) + (f" 외 {len(data['roles']) - 5}개" if len(data['roles']) > 5 else ''))
    if data.get('copied_from'): out.append(f"{data['copied_from']} 역할의 사용자에게")
    for name, label in (('added', '배정'), ('removed', '회수')):
        if data.get(name): out.append(f'{label} {data[name]}명' if 'person_id' not in data else f'{label} {data[name]}개')
        for kind, word in (('groups', '그룹'), ('departments', '부서')):
            if data.get(f'{name}_{kind}'): out.append(f"{word} {label}: {', '.join(data[f'{name}_{kind}'])}")
    return ' · '.join(out)
