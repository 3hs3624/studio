"""Left menu as configuration (ADR-062).

ITEMS is the catalogue of menu entries the product ships: label, address and who can use it. DEFAULTS arranges them
into groups per area. An organization can store its own arrangement (MenuLayout: group titles, icons, order, labels,
entries left out or hidden, links to its own apps and lists) in the console; without one it gets DEFAULTS, so upgrades keep reaching it.

A layout only arranges. Whether a person sees an entry is always decided by the entry's own rule and the role menus
(menu_access.path_allowed), and the pages check access again, so a layout can never open a screen.
"""
import re

from . import services as s
from .menu_icons import ICONS, group_icon

PATH = re.compile(r'/[A-Za-z0-9_\-/]{0,199}')
AREAS = {'HOME': '통합 홈', 'SERVICE': 'IT서비스', 'ASSET': 'IT자산', 'RESOURCE': 'IT자원'}
KEYS = {'service': 'SERVICE', 'asset': 'ASSET', 'resource': 'RESOURCE'}  # navigation area -> layout area (others: HOME)
MAX_GROUPS, MAX_ITEMS = 20, 30


def _everyone(c): return True
def _flag(name): return lambda c: bool(c.get(name, False))
def _process(flag, path):
    # An entry that lives on a self-service address but belongs to a process: only with that process's menu.
    def visible(c):
        from .menu_access import path_allowed
        return bool(c.get(flag, False)) and path_allowed(c['actor'], path)
    return visible
def _requests(c): return c['can_work'] or c.get('is_admin', False)


def _request_url(suffix):
    # Administrators audit every request without processing rights: the portal list shows them the organization's.
    return lambda c: ('/work/requests' if c['can_work'] else '/portal/requests') + suffix


# key: (label, url or url(flags), visible(flags), other addresses that belong to the entry, badge counter in my_work)
# An address ending in '/' covers only the pages below it.
ITEMS = {
    'my-todo': ('내 할 일', '/tasks/todo', _everyone, (), 'todo'),
    'my-approvals': ('결재함', '/tasks/approvals', _everyone, ('/approvals', '/processes'), 'approvals'),
    'my-requests': ('내 요청 현황', '/tasks/requests', _everyone, ('/portal/requests', '/portal/incidents'), 'requests'),
    'my-work': ('내 처리 현황', '/tasks/work', _everyone, (), 'work'),
    'request-open': ('서비스요청 현황', _request_url('/open'), _requests, (), None),
    'request-all': ('서비스요청 관리 목록', _request_url(''), _requests, ('/portal/requests/',), None),
    'catalog': ('서비스 카탈로그', '/catalog', _everyone, (), None),
    'documents': ('웹 문서함', '/documents', _everyone, (), None),
    'feedback': ('피드백', '/feedback', _everyone, (), None),
    'incident-open': ('장애 현황', '/work/incidents/open', _flag('can_work'), (), None),
    'incident-all': ('장애 관리 목록', '/work/incidents', _flag('can_work'), (), None),
    'incident-new': ('장애 등록', '/portal/incidents/new', _process('can_work', '/work/incidents'), (), None),
    'cti': ('발신자 조회 (CTI)', '/work/cti', _flag('can_work'), (), None),
    'problem-open': ('문제 현황', '/work/problems/open', _flag('can_change'), (), None),
    'problem-all': ('문제 관리 목록', '/work/problems', _flag('can_change'), (), None),
    'kedb': ('알려진 오류', '/knowledge/kedb', _process('can_change', '/work/problems'), (), None),
    'change-open': ('변경 현황', '/work/changes/open', _flag('can_change'), (), None),
    'change-all': ('변경 관리 목록', '/work/changes', _flag('can_change'), (), None),
    'change-calendar': ('변경 달력', '/work/changes/calendar', _flag('can_change'), (), None),
    'change-tasks-open': ('작업 현황', '/work/change-tasks/open', _flag('can_work'), (), None),
    'change-tasks': ('작업 목록', '/work/change-tasks', _flag('can_work'), (), None),
    'releases': ('릴리스 관리', '/work/releases', _flag('can_change'), (), None),
    'ci': ('구성항목 대장', '/cis', _everyone, (), None),
    'cmdb': ('CMDB 대사·영향·기준선', '/work/cmdb', _flag('can_cmdb'), (), None),
    'sla-contracts': ('SLA 계약 · KPI 실적', '/slm/contracts', _flag('can_slm'), (), None),
    'sla-evaluations': ('SLA 실적 관리 · 월 평가', '/slm/evaluations', _flag('can_slm'), (), None),
    'sla-live': ('실시간 SLA 현황', '/slm/live', _flag('can_slm'), (), None),
    'sla-scores': ('종합점수 현황', '/slm/scores', _flag('can_slm'), (), None),
    'sla-services': ('서비스 목록', '/slm/services', _flag('can_slm'), (), None),
    'kpi-pool': ('KPI Pool', '/slm/kpis', _flag('can_slm'), (), None),
    'notices': ('공지', '/notices', _everyone, (), None),
    'reports': ('보고서', '/reports', _everyone, (), None),
    'notifications': ('알림함', '/notifications', _everyone, (), None),
    'knowledge': ('지식 · FAQ', '/knowledge', _everyone, (), None),
    'service-home': ('서비스 현황', '/systems/service', _everyone, (), None),
    'asset-home': ('자산 현황', '/systems/asset', _everyone, (), None),
    'assets': ('자산 대장', '/assets', _everyone, (), None),
    'my-assets': ('내 지급 자산', '/my-assets', _everyone, (), None),
    'requisitions': ('구매 요청 · 승인', '/procurement/requisitions', _flag('can_purchase_request'), (), None),
    'orders': ('발주 · 입고', '/procurement/orders', _flag('can_stock_read'), (), None),
    'contracts': ('공급업체 · 계약', '/contracts', _flag('can_contract_read'), (), None),
    'costs': ('비용 현황', '/procurement/costs', _flag('is_buyer'), (), None),
    'inventory': ('창고 · 재고', '/inventory', _flag('can_stock_read'), (), None),
    'movements': ('재고 이동 이력', '/inventory/movements', _flag('can_stock_read'), (), None),
    'counts': ('재고 실사', '/inventory/counts', _flag('is_stock_manager'), (), None),
    'licenses': ('소프트웨어 라이선스', '/work/licenses', _flag('can_license'), (), None),
    'resource-home': ('자원 현황', '/systems/resource', _everyone, (), None),
    'source': ('소스 변경 목록', '/resources/changes', _flag('delivery_can_read'), (), None),
    'deployments': ('배포 목록', '/resources/deployments', _flag('delivery_can_read'), (), None),
}
SUBMENUS = {'change-tasks-open': '작업 지시', 'change-tasks': '작업 지시'}  # entries shown under a heading inside their group
MY = ('할 일', ['my-todo', 'my-approvals', 'my-requests', 'my-work'])
DEFAULTS = {
    'HOME': [MY, ('내 자산', ['my-assets'])],
    'SERVICE': [MY,
                ('서비스요청 관리', ['request-open', 'request-all', 'catalog', 'documents', 'feedback']),
                ('장애 관리', ['incident-open', 'incident-all', 'incident-new', 'cti']),
                ('문제 관리', ['problem-open', 'problem-all', 'kedb']),
                ('변경 관리', ['change-open', 'change-all', 'change-calendar', 'change-tasks-open', 'change-tasks', 'releases']),
                ('구성 관리', ['ci', 'cmdb']),
                ('서비스 수준 관리', ['sla-scores', 'sla-evaluations', 'sla-contracts', 'sla-services', 'kpi-pool', 'sla-live']),
                ('지식 관리', ['knowledge']), ('보고 · 공지', ['reports', 'notices'])],
    'ASSET': [('자산 관리', ['asset-home', 'assets', 'my-assets']), ('구매 · 계약', ['requisitions', 'orders', 'contracts', 'costs']),
              ('재고 관리', ['inventory', 'movements', 'counts']), ('소프트웨어 자산', ['licenses'])],
    'RESOURCE': [('소스 · 배포 관리', ['resource-home', 'source', 'deployments'])],
}


def default_groups(area):
    return [dict(title=title, items=[dict(key=key) for key in keys]) for title, keys in DEFAULTS[area]]


def saved(organization, area):
    from .models import MenuLayout
    return MenuLayout.objects.filter(organization=organization, area=area).first()


def groups_of(organization, area):
    row = saved(organization, area)
    return row.groups if row and row.groups is not None else default_groups(area)


def title_of(organization, path, title):
    """The name of a list or status screen: what the organization calls it in its menu, or `title` when the menu keeps
    the shipped name. A menu entry and the screen it opens never have two names."""
    for area in DEFAULTS:
        for group in groups_of(organization, area):
            for item in group['items']:
                if not item.get('label') or 'key' not in item: continue
                url = ITEMS[item['key']][1]
                if (url(dict(can_work=True)) if callable(url) else url) == path: return item['label']
    return title


def _matches(path, prefix):
    if prefix.endswith('/'): return path.startswith(prefix)
    return path == prefix or path.startswith(prefix + '/')


def build(area, path, c, placed=None):
    """Menu groups for the reader: [{title, icon, links: [{label, url, active, counter}]}]; exactly one active link at most.
    `placed` collects every address of the layout, shown or hidden: the common menu does not bring a hidden entry back (ADR-119)."""
    from .menu_access import path_allowed
    groups, best = [], None
    for group in groups_of(c['org'], area):
        links = []
        for item in group['items']:
            if 'key' in item:
                if item['key'] not in ITEMS: continue  # entry dropped by a later version
                label, url, visible, others, counter = ITEMS[item['key']]
                if not visible(c): continue
                if callable(url): url = url(c)
                label = item.get('label') or label
            else: label, url, others, counter = item['label'], item['path'], (), None
            if placed is not None: placed.add(url)
            if group.get('hidden') or item.get('hidden'): continue
            if not path_allowed(c['actor'], url): continue
            link = dict(label=label, url=url, active=False, counter=counter)
            if SUBMENUS.get(item.get('key')):
                link['sub'] = SUBMENUS[item['key']]
                link['sub_head'] = not links or links[-1].get('sub') != link['sub']
            links.append(link)
            # a home page is active only on its own address; the longest matching address wins, then an exact one, then the later entry
            for prefix in (url,) + tuple(others):
                if (path == prefix) if prefix.startswith('/systems/') else _matches(path, prefix):
                    score = (len(prefix.rstrip('/')), path == prefix or prefix.endswith('/'))
                    if best is None or score >= best[0]: best = (score, link)
        if links: groups.append(dict(title=group['title'], icon=group_icon(group), links=links))
    if best: best[1]['active'] = True
    return groups


# ---- console command ----------------------------------------------------------------------------------------

def require(p):
    from .permissions import require as permission
    s.require_console(p)
    permission(p, 'config.manage')


def _hidden(raw, title):
    """Hidden entries and groups keep their place in the console and are not drawn; only True is stored (ADR-119)."""
    if type(raw.get('hidden', False)) is not bool: s.fail('INVALID_MENU', f'{title}: 숨김(hidden)은 true 또는 false입니다.')
    return {'hidden': True} if raw.get('hidden') else {}


def _text(value, size, message):
    if not isinstance(value, str) or not 1 <= len(value.strip()) <= size: s.fail('INVALID_MENU', message)
    return value.strip()


def validate(raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_GROUPS: s.fail('INVALID_MENU', f'메뉴 그룹은 1~{MAX_GROUPS}개입니다.')
    out, used, titles = [], set(), set()
    for group in raw:
        if not isinstance(group, dict) or set(group) - {'icon', 'hidden'} != {'title', 'items'}: s.fail('INVALID_MENU', '메뉴 그룹은 이름(title), 메뉴(items), 아이콘(icon, 선택), 숨김(hidden, 선택)으로 구성합니다.')
        title = _text(group['title'], 40, '그룹 이름은 1~40자입니다.')
        if title in titles: s.fail('INVALID_MENU', f'그룹 이름이 중복되었습니다: {title}')
        titles.add(title)
        icon = group.get('icon')  # none: the icon of the first entry
        if icon is not None and (not isinstance(icon, str) or icon not in ICONS): s.fail('INVALID_MENU', f'{title}: 목록에 있는 아이콘을 고르십시오.')
        if not isinstance(group['items'], list) or len(group['items']) > MAX_ITEMS: s.fail('INVALID_MENU', f'{title}: 메뉴는 {MAX_ITEMS}개 이하입니다.')
        items = []
        for item in group['items']:
            if not isinstance(item, dict): s.fail('INVALID_MENU', f'{title}: 메뉴 형식을 확인하십시오.')
            flag = _hidden(item, title); item = {k: v for k, v in item.items() if k != 'hidden'}
            if 'key' in item and set(item) <= {'key', 'label'}:
                ident = item['key']
                if not isinstance(ident, str) or ident not in ITEMS: s.fail('INVALID_MENU', f'{title}: 알 수 없는 메뉴입니다.')
                clean = dict(key=ident)
                if item.get('label'):
                    label = _text(item['label'], 40, f'{title}: 메뉴 이름은 40자 이내입니다.')
                    if label != ITEMS[ident][0]: clean['label'] = label
            elif set(item) == {'path', 'label'}:
                ident = item['path']
                if not isinstance(ident, str) or not PATH.fullmatch(ident) or ident.startswith('//'):
                    s.fail('INVALID_MENU', f'{title}: 링크는 "/"로 시작하는 내부 경로입니다(조회 조건 제외).')
                clean = dict(path=ident, label=_text(item['label'], 40, f'{title}: 링크 이름은 1~40자입니다.'))
            else: s.fail('INVALID_MENU', f'{title}: 메뉴는 key(·label) 또는 path·label입니다.')
            if ident in used: s.fail('INVALID_MENU', f'{title}: 같은 메뉴가 두 번 배치되었습니다.')
            used.add(ident); items.append(dict(clean, **flag))
        out.append(dict(title=title, items=items, **({'icon': icon} if icon else {}), **_hidden(group, title)))
    return out


def data(organization, area):
    row = saved(organization, area)
    return dict(area=area, customized=bool(row and row.groups is not None), groups=groups_of(organization, area), version=row.row_version if row else 0)


def save(p, payload, request_id, area):
    """Store an area's arrangement; groups=null returns the area to the shipped default."""
    from .models import MenuLayout
    s.check_fields(payload, ['groups', 'expected_version', 'reason'], ['groups', 'expected_version', 'reason'])
    if area not in AREAS: s.fail('INVALID_AREA', f'영역은 {", ".join(AREAS)} 중 하나입니다.')
    row = MenuLayout.objects.select_for_update().filter(organization=p.organization, area=area).first()
    expected = payload['expected_version']
    if type(expected) is not int or expected != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '메뉴 구성이 변경되었습니다. 다시 확인하십시오.', 409)
    groups = None if payload['groups'] is None else validate(payload['groups'])
    reason = s.text(payload, 'reason', 500)
    before = data(p.organization, area)
    row = row or MenuLayout(organization=p.organization, area=area, row_version=0)
    row.groups = groups; row.updated_by = p; row.row_version += 1; row.save()
    after = data(p.organization, area)
    s.record(p, row, 'MENU_LAYOUT_SAVED', request_id, before=before, after=dict(after, reason=reason))
    return after, 200


def authorize(p, op, target):
    if op != 'nav_save': s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, payload, result, target):
    require(p)
    return result


def mutate(p, op, payload, request_id, target):
    return save(p, payload, request_id, target)
