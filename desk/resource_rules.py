"""Rules of the standard process for assets and configuration items (ADR-070), switched by settings of their workflows.

- 지급 대상 (`issue_to`): a person, or a person or a department.
- 수리 (`repair`): from the stock or from a holder, who keeps the asset; it returns to where it came from.
- 반납 확인 (`return_check`): a returned asset waits until its condition is checked, then goes to the stock or is retired.
- 요청 항목 연동: a catalog item says whether an asset is issued or returned; the request is fulfilled once that was done.
- 직접 수정 제한 (`ci_edit`): the owner group keeps the name, place and description; the rest needs a change in progress.
- 폐기 조건 (`retire_check`): a CI that a running service depends on is not retired.
"""
from . import services as s
from .models import AssetHistory, ChangeRequest, ConfigurationItem, Membership

ISSUE_TO = {'PERSON': '사람', 'DEPARTMENT': '사람 또는 부서'}
CI_EDIT = {'OPEN': '모든 항목', 'CHANGE_ONLY': '이름·위치·설명·담당 그룹·자산 연결만 · 나머지는 처리 중인 변경으로만'}
RETIRE_CHECK = {'OFF': '제한 없음', 'SERVICE': '가동 중인 서비스가 의존하면 폐기 불가'}
ASSET_ACTIONS = {'NONE': '처리 없음', 'ISSUE': '자산 지급', 'RETURN': '자산 반납'}
CONDITIONS = {'GOOD': '정상', 'DAMAGED': '파손', 'UNUSABLE': '사용 불가'}
SERVICE = 'SERVICE'  # type of the configuration items that stand for a service
OWN = ('location', 'description')  # attributes the owner group may write


def setting(organization, key, name):
    from .stage_actions import profile
    return profile(organization, key)[name]


# ---------------------------------------------------------------- assets

def asset_actions(a):
    """Actions the state of an asset allows, before roles."""
    on = lambda name: setting(a.organization, 'ASSET', name) == 'ON'
    held = bool(a.custodian_id or a.department_id)
    found = {'UNVERIFIED': ['VERIFY', 'MOVE'], 'STOCK': ['ISSUE', 'MOVE', 'RETIRE'], 'IN_USE': ['RETURN', 'MOVE'],
             'IN_REPAIR': ['REPAIRED', 'RETURN' if held else 'RETIRE'], 'RETURNED': ['CHECK', 'RETIRE'], 'RETIRED': []}[a.status]
    if a.status in ('STOCK', 'IN_USE') and on('repair'): found = found[:1] + ['REPAIR'] + found[1:]
    return found


def returned_status(a): return 'RETURNED' if setting(a.organization, 'ASSET', 'return_check') == 'ON' else 'STOCK'


def asset_done(t):
    """The asset work of the catalog item of a request, needed before [처리완료]."""
    wanted = t.service_request.catalog_version.asset_action
    if wanted == 'NONE': return True
    events = AssetHistory.objects.filter(organization_id=t.organization_id, request=t)
    if wanted == 'ISSUE': return events.filter(kind='ISSUE').exists()
    back = set(events.filter(kind='RETURN').values_list('asset_id', flat=True))
    return bool(back) and not events.filter(asset_id__in=back, asset__status='RETURNED').exists()


def need_asset(t):
    if not asset_done(t):
        name = ASSET_ACTIONS[t.service_request.catalog_version.asset_action]
        s.fail('ASSET_REQUIRED', f'이 서비스는 {name} 처리가 끝나야 완료할 수 있습니다. 자산 화면이나 요청 화면에서 이 요청에 연결해 처리하십시오.', 409)


def asset_requested(p, t):
    """The asset managers learn that a received request waits for them."""
    from .permissions import people_with
    from .process_marks import tell
    wanted = t.service_request.catalog_version.asset_action
    if wanted != 'NONE':
        tell('SERVICE_REQUEST', t, list(people_with(t.organization, 'asset.manage')), f'{ASSET_ACTIONS[wanted]} 요청', f'{t.requested_by.display_name}님의 요청입니다. 자산을 처리하고 이 요청에 연결하십시오.', skip=p.id)


# ---------------------------------------------------------------- configuration items

def owns(p, ci): return ci.owner_group_id is not None and Membership.objects.filter(person=p, group_id=ci.owner_group_id).exists()


def change_only(organization): return setting(organization, 'CI', 'ci_edit') == 'CHANGE_ONLY'


def under_change(p, ident, cis):
    """The approved change in progress that covers a direct correction of what only changes may touch."""
    if not ident: s.fail('CHANGE_REQUIRED', '상태·유형·일련번호·구성 속성·관계는 변경으로만 바꿉니다. 처리 중인 변경을 고르거나 변경에 구성정보 변경을 등록하십시오.', 409)
    c = ChangeRequest.objects.filter(organization=p.organization, id=s.identifier(ident), status__in=['SCHEDULED', 'IMPLEMENTING']).first()
    if not c or not c.ci_links.filter(ci__in=cis).exists(): s.fail('INVALID_CHANGE', '이 구성항목을 대상으로 처리 중인 변경을 고르십시오.', 409)
    return c


def running_changes(p, ci):
    """[(id, label)] of the changes in progress that cover the CI; one the person may not open shows its number only."""
    from .change_control import change_query
    rows = list(ChangeRequest.objects.filter(organization=p.organization, status__in=['SCHEDULED', 'IMPLEMENTING'], ci_links__ci=ci).distinct().order_by('number')[:100])
    seen = set(change_query(p).filter(id__in=[c.id for c in rows]).values_list('id', flat=True))
    return [(str(c.id), f'{c.number} · {c.title}' if c.id in seen else c.number) for c in rows]


def retirable(ci):
    if setting(ci.organization, 'CI', 'retire_check') == 'OFF': return
    from .cmdb import MAX_DEPTH, _walk
    found, _ = _walk(ci.organization, [ci.id], 'impacted', MAX_DEPTH)
    services = ConfigurationItem.objects.filter(id__in=found, type=SERVICE, status='ACTIVE').values_list('ci_no', flat=True)[:5]
    if services: s.fail('CI_IN_USE', '가동 중인 서비스가 의존하고 있어 폐기할 수 없습니다: ' + ', '.join(services), 409)

