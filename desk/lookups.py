"""Choosing one record out of many: the screen searches on the server instead of listing the first few hundred (ADR-090).

A screen that offers people or configuration items calls `options`. The result is a list that holds only what is already
chosen, so that a form shows it, and a `token` that names the source and its limits. The token is signed for the person who
was given the screen: `GET /api/v1/lookups` answers it for nobody else, and only for a working day. Which candidates there
are is worked out again at every search, and the command that receives the choice checks it as before.
"""
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.paginator import Paginator
from django.db.models import Q
from django.utils import timezone

from . import services as s
from .models import ChangeCI, ConfigurationItem, Membership, Person

SALT, MAX_AGE, PAGE = 'desk.lookups', 12 * 3600, 20


class Options(list):
    """The options of a select: the chosen ones, and the token to search for the others."""
    token = noun = ''


def words(rows, text, *columns):
    """Every word has to be in one of the columns."""
    for word in str(text or '')[:150].split():
        found = Q()
        for column in columns: found |= Q(**{column + '__icontains': word})
        rows = rows.filter(found)
    return rows


def holding(organization, *permissions):
    """People whose roles give one of the permissions, worked out per role: `people_with` asks person by person."""
    from .access_graph import role_capabilities
    from .menu_access import mapped_capabilities
    from .role_members import Holders, role_names
    wanted, found = set(permissions), Q(pk__in=[])
    for key in role_names(organization):
        if not wanted & (role_capabilities(organization, key) | mapped_capabilities(organization, key)): continue
        if key == 'EVERYONE': return Q()
        found |= Q(id__in=Holders(organization, key).people().order_by().values('id'))
    return found


def members(organization, group_id):
    """People of a working group, those of its departments included (as in access_graph.effective_groups)."""
    from .models import Group, GroupDepartment
    from .role_members import Holders
    from .work_groups import serving
    group = Group.objects.filter(organization=organization, id=group_id, deleted_at__isnull=True).first()
    if not group or not serving(group): return Q(pk__in=[])
    links = dict(GroupDepartment.objects.filter(organization=organization, group=group).values_list('department_id', 'include_children'))
    return Q(id__in=Membership.objects.filter(organization=organization, group=group).values('person_id')) | Q(department_id__in=Holders(organization, '').reached(links))


def around(organization, ticket):
    """Everyone who can be staff of the ticket (services.staff), to be checked one by one: managers, its group, delegates."""
    from .models import Delegation
    from .role_members import Holders
    now = timezone.now()
    return Person.objects.filter(organization=organization, active=True, user__is_active=True).filter(
        Q(id__in=Holders(organization, 'SERVICE_MANAGER').people().order_by().values('id')) | members(organization, ticket.group_id)
        | Q(id__in=Delegation.objects.filter(organization=organization, person_id=ticket.assignee_id, active=True, starts_at__lte=now, ends_at__gt=now).values('delegate_id')))


def _people(actor, limits):
    from .role_members import people
    rows = people(actor.organization).filter(active=True)
    if not limits.get('stopped'): rows = rows.filter(user__is_active=True)
    if limits.get('permissions'): rows = rows.filter(holding(actor.organization, *limits['permissions']))
    if limits.get('grouped'): rows = rows.filter(id__in=Person.objects.filter(membership__group__active=True).values('id'))
    if limits.get('group'): rows = rows.filter(members(actor.organization, limits['group']))
    if limits.get('not_in_group'): rows = rows.exclude(id__in=Membership.objects.filter(group_id=limits['not_in_group']).values('person_id'))
    if limits.get('exclude'): rows = rows.exclude(id=limits['exclude'])
    return rows


def _cis(actor, limits):
    if limits.get('all'): rows = ConfigurationItem.objects.filter(organization=actor.organization)
    else: rows = s.resources_query(actor, ConfigurationItem)
    if limits.get('status'): rows = rows.filter(status=limits['status'])
    if limits.get('not_in_change'): rows = rows.exclude(id__in=ChangeCI.objects.filter(change_id=limits['not_in_change']).values('ci_id'))
    return rows.order_by('ci_no', 'id')


def _assets(actor, limits):
    """Assets a CI can stand for: still owned, and free where the workflow says one asset stands for one CI."""
    from . import resource_rules as rules
    from .models import Asset
    rows = Asset.objects.filter(organization=actor.organization).exclude(status__in=['RETIRED', 'CANCELLED'])
    if rules.setting(actor.organization, 'CI', 'asset_link') != 'MANY':
        taken = ConfigurationItem.objects.filter(organization=actor.organization, asset__isnull=False).exclude(status__in=['RETIRED', 'MERGED'])
        rows = rows.exclude(id__in=taken.values('asset_id'))
    return rows.order_by('asset_no', 'id')


def _asset(a): return dict(id=str(a.id), name=f'{a.asset_no} · {a.name}', note='', detail='')


def _person(p): return dict(id=str(p.id), name=p.display_name, note=p.user.username, detail=p.department.name if p.department_id else '')


def _ci(c): return dict(id=str(c.id), name=f'{c.ci_no} · {c.name}', note='', detail='')


SOURCES = {'person': (_people, ('profile__full_name', 'user__username', 'department__name'), _person, '이름·ID·부서'),
           'ci': (_cis, ('ci_no', 'name'), _ci, '번호·이름'), 'asset': (_assets, ('asset_no', 'name', 'serial_number'), _asset, '자산번호·이름·일련번호')}


def label(item): return item['name'] + (f" ({item['note']})" if item['note'] else '')


def token(actor, source, **limits):
    return signing.dumps([str(actor.id), source, limits], salt=SALT, compress=True)


def options(actor, source, chosen=(), **limits):
    """For a form field: `chosen` are the records (not ids) that the field already holds, whatever the limits say of them."""
    found = Options()
    for record in chosen:
        if record is None: continue
        item = SOURCES[source][2](record)
        found.append(dict(value=item['id'], label=label(item), id=item['id'], name=label(item)))
    found.token, found.noun = token(actor, source, **limits), SOURCES[source][3]
    return found


def person_field(actor, value, **limits):
    """What a field of the type "person" needs: its options and the name to show."""
    try: chosen = Person.objects.filter(organization=actor.organization, id=value).select_related('user', 'profile').first() if value else None
    except (ValidationError, ValueError): chosen = None
    return dict(options=options(actor, 'person', [chosen], **limits), display_value=chosen.display_name if chosen else '-')


def find(actor, params):
    """GET /api/v1/lookups: a page of candidates."""
    try: owner, source, limits = signing.loads(params.get('token', ''), salt=SALT, max_age=MAX_AGE)
    except signing.SignatureExpired: s.fail('LOOKUP_EXPIRED', '화면을 연 지 오래되었습니다. 새로 고친 뒤 다시 검색하십시오.', 403)
    except signing.BadSignature: s.fail('INVALID_QUERY', '조회 조건을 확인하십시오.', 400)
    if owner != str(actor.id): s.fail('FORBIDDEN', '화면을 새로 고친 뒤 다시 검색하십시오.', 403)
    rows, columns, item, _ = SOURCES[source]
    pages = Paginator(words(rows(actor, limits), params.get('q'), *columns), PAGE)
    page = pages.get_page(params.get('page'))
    return dict(total=pages.count, next=page.next_page_number() if page.has_next() else None, items=[item(x) for x in page.object_list])
