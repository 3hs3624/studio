"""Rules of the standard process for assets and configuration items (ADR-070), switched by settings of their workflows.

- 지급 대상 (`issue_to`): a person, or a person or a department.
- 수리 (`repair`): from the stock or from a holder, who keeps the asset; it returns to where it came from.
- 반납 확인 (`return_check`): a returned asset waits until its condition is checked, then goes to the stock or is retired.
- 요청 항목 연동: a catalog item says whether an asset is issued or returned; the request is fulfilled once that was done.
- 직접 수정 제한 (`ci_edit`): the owner group keeps the name, place and description; the rest needs a change in progress.
- 폐기 조건 (`retire_check`): a CI that a running service depends on is not retired. An asset is not retired while its CI runs (`asset_retire`).
- 입고 (`receipt`): a registered asset is checked before it is stock. 자산 연결 (`asset_link`): one asset stands for one CI.

What people do with an asset in use and the periodic check of the CIs are in resource_steps (ADR-076).
"""
from . import services as s
from .models import AssetHistory, ChangeRequest, ConfigurationItem, Membership

ISSUE_TO = {'PERSON': '사람', 'DEPARTMENT': '사람 또는 부서'}
CI_EDIT = {'OPEN': '모든 항목', 'CHANGE_ONLY': '이름·위치·설명·담당 그룹·자산 연결만 · 나머지는 처리 중인 변경으로만'}
RETIRE_CHECK = {'OFF': '제한 없음', 'SERVICE': '가동 중인 서비스가 의존하면 폐기 불가', 'WARN': '가동 중인 서비스가 의존하면 이력에 남기고 진행'}
ASSET_RETIRE = {'OFF': '제한 없음', 'CI': '연결된 구성항목을 먼저 폐기'}
ASSET_LINK = {'MANY': '한 자산에 여러 구성항목', 'ONE': '한 자산에 구성항목 하나'}
RECEIPT = {'DIRECT': '등록하면 바로 재고', 'CHECK': '입고 확인을 마친 뒤 재고'}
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
    from . import resource_steps as steps
    on = lambda name: setting(a.organization, 'ASSET', name) == 'ON'
    held = bool(a.custodian_id or a.department_id)
    if a.lost_at and a.status == 'IN_USE': return ['FOUND', 'RETIRE']
    found = {'UNVERIFIED': ['VERIFY', 'MOVE', 'CANCEL'], 'STOCK': ['ISSUE', 'MOVE', 'RETIRE'], 'IN_USE': ['RETURN', *steps.in_use(a), 'MOVE'],
             'IN_REPAIR': ['REPAIRED', 'RETURN' if held else 'RETIRE'], 'RETURNED': ['CHECK', 'RETIRE'], 'RETIRED': [], 'CANCELLED': []}[a.status]
    if a.status in ('STOCK', 'IN_USE') and on('repair'): found = found[:1] + ['REPAIR'] + found[1:]
    return found


def checked(organization): return setting(organization, 'ASSET', 'receipt') == 'CHECK'  # [입고 확인] gives the place (AST-02)


def model_needed(organization): return setting(organization, 'ASSET', 'asset_model') == 'REQUIRED'


def identity_locked(a):
    """(model, manufacturer and serial number) stay as they were received: the standard asks them at 입고 and shows them after it."""
    received = a.status != 'UNVERIFIED' and setting(a.organization, 'ASSET', 'asset_edit') == 'RECEIVE'
    return received, received or a.status == 'IN_USE'


def owner_needed(organization): return setting(organization, 'CI', 'ci_owner') == 'REQUIRED'


def returned_status(a): return 'RETURNED' if setting(a.organization, 'ASSET', 'return_check') == 'ON' else 'STOCK'


def disposable(a):
    """An asset whose CI is still in operation stays."""
    if setting(a.organization, 'ASSET', 'asset_retire') == 'OFF': return
    running = list(ConfigurationItem.objects.filter(asset=a, status__in=['ACTIVE', 'INACTIVE']).values_list('ci_no', flat=True)[:5])
    if running: s.fail('ASSET_LINKED', '연결된 구성항목이 운영 단계여서 폐기할 수 없습니다. 구성항목을 먼저 폐기하십시오: ' + ', '.join(running), 409)


def linkable(asset, ci=None):
    """The asset of a CI, unless another CI already stands for it."""
    if asset is None or setting(asset.organization, 'CI', 'asset_link') == 'MANY': return
    other = ConfigurationItem.objects.filter(asset=asset).exclude(status__in=['RETIRED', 'MERGED']).exclude(id=ci.id if ci else None).first()
    if other: s.fail('ASSET_LINKED', f'자산 {asset.asset_no}은(는) 이미 구성항목 {other.ci_no}에 연결되어 있습니다.', 409)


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
    """Refuses, or answers what to note in the history where the operators chose a warning."""
    mode = setting(ci.organization, 'CI', 'retire_check')
    if mode == 'OFF': return ''
    from .cmdb import MAX_DEPTH, _walk
    found, _ = _walk(ci.organization, [ci.id], 'impacted', MAX_DEPTH)
    services = ConfigurationItem.objects.filter(id__in=found, type=SERVICE, status='ACTIVE').values_list('ci_no', flat=True)[:5]
    if services and mode == 'SERVICE': s.fail('CI_IN_USE', '가동 중인 서비스가 의존하고 있어 폐기할 수 없습니다: ' + ', '.join(services), 409)
    return '의존하는 가동 서비스: ' + ', '.join(services) if services else ''

