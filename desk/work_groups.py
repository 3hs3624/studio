"""Work groups: role -> group -> member (ADR-069).

- A group belongs to one role (its ScopedRoleGrant). Members get that role through the group and lose only that when
  they leave; the graph is computed (access_graph), so nothing is copied to the person.
- Inactive: no new record can be sent to the group, but its members keep the group and its role until the records it
  already has are finished.
- Deleted: the group is kept as a row (`deleted_at`) because finished records and the history show its name. Records in
  progress go to the successor group first; a finished record that is reopened later goes there as well.
- A group cannot be deactivated or deleted while it is the last active group of its role or while a process names it.
- Assignment mode (배정 방식): what the [접수] dialog asks, per process, a setting of the receiving stage in the workflow.
"""
import json

from django.db.models import F
from django.utils import timezone

from . import services as s, tenancy
from .access_cache import cached, clear
from .models import (AssignmentRule, CatalogVersion, ChangeRequest, ChangeWorkOrder, CommTemplate, DecisionTable, DocumentFolder, Group,
                     GroupDepartment, Membership, Organization, Problem, ProcessDefinition, ProcessRun, ProcessTask, ProcessVersion, ScopedRoleGrant,
                     Ticket, WorkAssignment)

MODES = {'BOTH': '그룹과 담당자', 'STRICT': '그룹과 담당자(담당자 필수)', 'GROUP': '그룹만', 'PERSON': '담당자만'}
MODE_HELP = {'BOTH': '처리그룹과 담당자를 고릅니다. 담당자를 비우면 그룹 작업함으로 갑니다.',
             'STRICT': '처리그룹과 담당자를 모두 골라야 접수됩니다.',
             'GROUP': '처리그룹만 고릅니다. 그룹 작업함에서 담당자가 가져갑니다.',
             'PERSON': '담당자만 고릅니다. 그 담당자에게 바로 갑니다.'}
UNGROUPABLE = ('ORG_ADMIN', 'EVERYONE')  # the administrator role is granted to people only; everyone has the basic role


# ---------------------------------------------------------------- work of a group

def _open(organization):
    """(object key, records in progress) of everything a group works on."""
    done = ['CLOSED', 'REJECTED', 'CANCELLED', 'TRANSFERRED']
    tickets = Ticket.objects.filter(organization=organization).exclude(status__in=done)
    return [('INCIDENT', tickets.filter(type='INCIDENT')), ('SERVICE_REQUEST', tickets.filter(type='SERVICE_REQUEST')),
            ('PROBLEM', Problem.objects.filter(organization=organization).exclude(status__in=done)),
            ('CHANGE', ChangeRequest.objects.filter(organization=organization).exclude(status__in=done)),
            ('WORK_ORDER', ChangeWorkOrder.objects.filter(organization=organization, status__in=['OPEN', 'IN_PROGRESS']))]


def open_work(group):
    return [(key, rows.filter(group=group)) for key, rows in _open(group.organization)]


def open_counts(group):
    from .itsm_flow import LABELS
    found = [(({**LABELS, 'WORK_ORDER': '작업 지시'})[key], rows.count()) for key, rows in open_work(group)]
    return [(label, n) for label, n in found if n]


def has_open_work(group):
    return any(rows.exists() for _, rows in open_work(group))


def assigned_work(group, person_ids):
    """True when one of these people is the assignee of a record in progress of the group."""
    return any(rows.filter(assignee_id__in=person_ids).exists() for _, rows in open_work(group))


@cached('group_serving')
def serving(group):
    """The group gives membership and its role: while it is active, and after that until its records are finished."""
    return group.active or group.deleted_at is None and has_open_work(group)


# ---------------------------------------------------------------- role of a group

def role_keys(group):
    return sorted(ScopedRoleGrant.objects.filter(organization=group.organization, group=group).values_list('role_key', flat=True))


def _works(organization, keys):
    from .access_graph import role_capabilities
    return any(role_capabilities(organization, key) & {'service.work', 'service.manage', 'change.manage'} for key in keys)


def work_groups(organization, current=None):
    """Groups a record can be sent to: active, and not limited to a role that has nothing to do with processing."""
    found = {}
    for group_id, key in ScopedRoleGrant.objects.filter(organization=organization, group__active=True).values_list('group_id', 'role_key'):
        found.setdefault(group_id, []).append(key)
    known = {}
    def works(keys):
        for key in keys:
            if key not in known: known[key] = _works(organization, [key])
        return any(known[key] for key in keys)
    rows = [g for g in Group.objects.filter(organization=organization, active=True).order_by('name') if g.id not in found or works(found[g.id])]
    if current and all(g.id != current.id for g in rows): rows.insert(0, current)  # its own group stays selectable for a record
    return rows


def set_role(actor, group, key):
    """Moves the group to one role. True when something changed."""
    from .organization_management import delegation, role_object
    if not isinstance(key, str) or not key: s.fail('INVALID_ROLE', '그룹의 역할을 선택하십시오.')
    if key in UNGROUPABLE: s.fail('INVALID_ROLE', '시스템 관리자와 기본 사용자 역할은 그룹에 지정하지 않습니다.')
    old = role_keys(group)
    if old == [key]: return False
    role = role_object(actor, key)
    for each in {key, *old}: delegation(actor, each)
    if old and _works(actor.organization, old) and not _works(actor.organization, [key]) and has_open_work(group):
        s.fail('OPEN_ASSIGNMENTS', '진행 중인 건이 있는 그룹은 업무를 처리할 수 없는 역할로 바꿀 수 없습니다.', 409)
    ScopedRoleGrant.objects.filter(organization=actor.organization, group=group).delete()
    ScopedRoleGrant.objects.create(organization=actor.organization, group=group, role_key=key, role=role)
    _access_changed(actor.organization)
    return True


def _access_changed(organization):
    """Open role and group screens notice the change (their expected version), and this request reads the new graph."""
    Organization.objects.filter(id=organization.id).update(access_version=F('access_version') + 1)
    clear()


# ---------------------------------------------------------------- deactivating and deleting

def _mentions(value, ident):
    return ident in json.dumps(value, ensure_ascii=False, default=str)


def _graphs(organization):
    """(name, graph) of every workflow and approval line in force: published definitions, versions running records are
    on, versions the catalog uses, and the versions those refer to."""
    versions = {v.id: v for v in ProcessVersion.objects.filter(organization=organization).select_related('definition')}
    pending = {d for d in ProcessDefinition.objects.filter(organization=organization, active=True, published__isnull=False).values_list('published_id', flat=True)}
    pending |= set(ProcessRun.objects.filter(organization=organization, status__in=['ACTIVE', 'BLOCKED']).values_list('version_id', flat=True))
    pending |= {v.workflow_version_id for v in _catalog(organization) if v.workflow_version_id}
    by_text, seen = {str(k): k for k in versions}, set()
    while pending:
        ident = pending.pop()
        if ident in seen or ident not in versions: continue
        seen.add(ident)
        v = versions[ident]
        yield v.definition.name, v.graph
        for node in v.graph.get('nodes', []):
            for name in ('version_id', 'approval_version_id'):
                if by_text.get(node.get(name)): pending.add(by_text[node[name]])


def _catalog(organization):
    from types import SimpleNamespace
    from .catalog import latest_versions
    return [v for v in latest_versions(SimpleNamespace(organization=organization), eligible=False) if v.available]


def designations(group):
    """Where the settings in force name this group. Deactivating it would leave that work without anyone."""
    org, ident, out = group.organization, str(group.id), []
    if group.triage: out.append('장애 기본 접수 그룹')
    from .secret_incidents import only_group
    if only_group(group): out.append('보안 사고를 볼 수 있는 유일한 보안 그룹')
    for v in _catalog(org):
        if v.fulfillment_group_id == group.id: out.append(f'서비스 "{v.name}"의 처리 그룹')
        if v.audiences.filter(group=group).exists(): out.append(f'서비스 "{v.name}"의 신청 대상')
    out += [f'워크플로우·결재선 "{name}"' for name, graph in _graphs(org) if _mentions(graph, ident)]
    out += [f'진행 중인 워크플로우 업무 "{t.label}"' for t in ProcessTask.objects.filter(organization=org, status='OPEN', selector__kind='GROUP') if ident in t.selector['ids']]
    out += [f'자동 할당 규칙 "{r.name}"' for r in AssignmentRule.objects.filter(organization=org, group=group, active=True)]
    out += [f'결정 테이블 "{t.name}"' for t in DecisionTable.objects.filter(organization=org, active=True, purpose='ASSIGNMENT') if _mentions(t.rows, ident)]
    return list(dict.fromkeys(out))


def references(group):
    """Settings that keep working without the group; shown so the operator can tidy them."""
    org, ident = group.organization, str(group.id)
    return [f'알림 템플릿 "{t.name}"의 수신자' for t in CommTemplate.objects.filter(organization=org, active=True) if _mentions(t.recipients, ident)] + \
           [f'문서함 폴더 "{f.name}"' for f in DocumentFolder.objects.filter(organization=org, group=group, active=True)]


def successors(group):
    """Other active groups of the same role; any active group that can process work when the group has no role."""
    keys = role_keys(group)
    if not keys: return [g for g in work_groups(group.organization) if g.id != group.id]
    return list(Group.objects.filter(organization=group.organization, active=True, scopedrolegrant__role_key__in=keys).exclude(id=group.id).distinct().order_by('name'))


def blocked(group):
    """Why this group cannot be deactivated or deleted now, or ''."""
    if group.active:
        for key in role_keys(group):
            if not Group.objects.filter(organization=group.organization, active=True, scopedrolegrant__role_key=key).exclude(id=group.id).exists():
                return f'"{role_name(group.organization, key)}" 역할에 활성 그룹이 이 그룹 하나뿐입니다. 같은 역할의 다른 그룹을 먼저 만들거나 활성화하십시오.'
    used = designations(group)
    if used:
        return '담당으로 지정된 곳이 있습니다. 먼저 다른 그룹으로 바꾸십시오: ' + ', '.join(used[:5]) + (f' 외 {len(used) - 5}곳' if len(used) > 5 else '')
    return ''


def role_name(organization, key):
    from .models import RoleDefinition
    from .permissions import BUILTIN
    from .templatetags.desk_tags import role_label
    if key in BUILTIN: return role_label(key)
    role = RoleDefinition.objects.filter(organization=organization, id=key).first()
    return role.name if role else key


def check_blocked(group):
    reason = blocked(group)
    if reason: s.fail('GROUP_REQUIRED', reason, 409)


def deactivate(group):
    if group.active:
        check_blocked(group)
        group.active = False


def _successor(group, raw):
    if raw in (None, ''): return None
    found = next((g for g in successors(group) if str(g.id) == str(raw)), None)
    if not found: s.fail('INVALID_SUCCESSOR', '넘겨받을 그룹은 같은 역할의 활성 그룹 가운데에서 선택하십시오.')
    return found


def fits(key, group, person):
    """May this person be the assignee of a record of the group?"""
    if not person or not person.active or not person.user.is_active or not Membership.objects.filter(group=group, person=person).exists(): return False
    return key not in ('INCIDENT', 'SERVICE_REQUEST') or 'AGENT' in s.roles(person)


def _move(actor, key, obj, group, reason, request_id):
    """One record to another group. The assignee stays when also a member there, otherwise the group's queue has it."""
    before = {'group_id': str(obj.group_id), 'assignee_id': str(obj.assignee_id) if obj.assignee_id else None}
    keep = obj.assignee if fits(key, group, obj.assignee) else None
    WorkAssignment.objects.create(organization=actor.organization, object_key=key, object_id=obj.id, kind='PERSON' if keep else 'GROUP', from_group_id=obj.group_id,
                                  to_group=group, from_person_id=obj.assignee_id, to_person=keep, reason=reason, actor=actor)
    obj.group, obj.assignee = group, keep
    s.record(actor, obj, f'{key}_REASSIGNED', request_id, before, {'group_id': str(group.id), 'assignee_id': str(keep.id) if keep else None, 'kind': 'GROUP', 'handover': True})


def delete(actor, group, successor_id, reason, request_id):
    """Hands the records in progress over and closes the group. Returns how many records moved."""
    from .stages import refresh_people
    check_blocked(group)
    successor = _successor(group, successor_id)
    moving = [(key, obj) for key, rows in open_work(group) for obj in rows.select_for_update(of=('self',)).select_related('assignee__user')]
    if moving and not successor: s.fail('SUCCESSOR_REQUIRED', f'진행 중인 {len(moving)}건을 넘겨받을 그룹을 선택하십시오.', 409)
    for key, obj in moving:
        _move(actor, key, obj, successor, f'그룹 삭제에 따른 인계: {group.name}. {reason}', request_id)
        s.bump(obj)
    group.successor = successor or next(iter(successors(group)), None)
    group.active, group.triage, group.security, group.deleted_at = False, False, False, timezone.now()
    group.row_version += 1
    group.save()
    for model in (Membership, GroupDepartment, ScopedRoleGrant): model.objects.filter(organization=actor.organization, group=group).delete()
    _access_changed(actor.organization)
    for key, obj in moving: refresh_people(actor, actor.organization, key, obj.id)
    return len(moving), successor


def restore_owner(actor, key, obj, request_id):
    """A finished record of a deleted group is reopened: the group that took over the work handles it."""
    group, seen = obj.group, set()
    while group.deleted_at and group.successor_id and group.id not in seen: seen.add(group.id); group = group.successor
    if group.deleted_at: group = Group.objects.filter(organization=obj.organization, active=True, triage=True).first() or next(iter(work_groups(obj.organization)), None)
    if not group: s.fail('INVALID_GROUP', '담당 그룹이 삭제되어 재처리할 그룹이 없습니다. 관리자에게 문의하십시오.', 409)
    if group.id != obj.group_id: _move(actor, key, obj, group, f'재처리: 삭제된 그룹 {obj.group.name}의 업무 인계', request_id)


# ---------------------------------------------------------------- members

def change_members(actor, group, add, remove):
    """Adds and removes direct members. A person with records in progress in the group has to hand them over first."""
    from .organization_management import group_delegation
    from .models import Person
    group_delegation(actor, group)
    if add and not group.active: s.fail('INACTIVE_GROUP', '비활성 그룹에는 담당자를 넣을 수 없습니다.', 409)
    people = list(Person.objects.filter(organization=actor.organization, id__in=add, active=True, user__is_active=True))
    if len(people) != len(set(add)): s.fail('INVALID_MEMBER', '활성 사용자를 선택하십시오.')
    leaving = Membership.objects.filter(organization=actor.organization, group=group, person_id__in=remove)
    if leaving.count() != len(set(remove)) or set(add) & set(remove): s.fail('INVALID_MEMBER', '그룹의 담당자를 확인하십시오.')
    if remove and assigned_work(group, remove): s.fail('OPEN_ASSIGNMENTS', '진행 중인 업무의 담당자입니다. 그 업무의 담당자를 먼저 바꾸십시오.', 409)
    leaving.delete()
    for person in people: Membership.objects.get_or_create(organization=actor.organization, group=group, person=person)


# ---------------------------------------------------------------- receiving

def mode(source, key):
    from .stage_actions import profile
    return profile(source, key).get('assign', 'BOTH')


def check_queue(group):
    """A record without a person waits in the queue of the group, so somebody has to be there."""
    from .admin_access import regular
    if not regular(Membership.objects.filter(group=group, person__active=True, person__user__is_active=True)).exists() and not GroupDepartment.objects.filter(group=group).exists():
        s.fail('EMPTY_GROUP', f'"{group.name}" 그룹에 담당자가 없습니다. 담당자를 넣거나 다른 그룹을 선택하십시오.')


def receive_choices(p, key, obj):
    """Groups and people of the [접수] dialog; each person carries the groups they can be chosen in."""
    groups = work_groups(p.organization, obj.group)
    people = {}
    rows = tenancy.members(Membership.objects.filter(group__in=groups, person__active=True, person__user__is_active=True), obj).select_related('person__profile', 'person__user', 'group').order_by('person__profile__full_name')
    for m in rows:
        if key in ('INCIDENT', 'SERVICE_REQUEST') and 'AGENT' not in s.roles(m.person): continue
        people.setdefault(m.person_id, (m.person, []))[1].append(m.group)
    def label(person, member_of):
        name = person.display_name + (' (나)' if person.id == p.id else '')
        return name if mode(obj, key) in ('BOTH', 'STRICT') else f'{name} · {_group_of(obj, member_of).name}'
    return [dict(value=str(g.id), label=g.name) for g in groups], \
           [dict(value=str(person.id), label=label(person, member_of), groups=' '.join(str(g.id) for g in member_of)) for person, member_of in people.values()]


def _group_of(obj, groups):
    return next((g for g in groups if g.id == obj.group_id), groups[0])


def group_for(p, key, obj, person_id):
    """The group a record goes to when only the person was chosen: its present group if the person is there."""
    ids = {g.id for g in work_groups(p.organization, obj.group)}
    member_of = [m.group for m in Membership.objects.filter(organization=p.organization, person_id=s.identifier(person_id), group_id__in=ids).select_related('group').order_by('group__name')]
    if not member_of: s.fail('INVALID_ASSIGNEE', '작업그룹에 소속된 활성 담당자를 선택하십시오.')
    return _group_of(obj, member_of)
