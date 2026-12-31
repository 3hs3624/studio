"""Start centers: role-based home pages (I1, ADR-040).

A start center is an ordered list of portlets. People see, as tabs on '/', every active start center that names
one of their roles (built-in role code, custom role id, or EVERYONE), lowest priority first. With none, '/' keeps
the standard portal. Portlets never widen access: result sets and KPIs run a designed list (List designer,
ObjectList) as the signed-in reader (row restrictions and hidden attributes applied), links are shown only when
the reader's menus allow the path, and the inbox is the existing "my tasks" panel.

A start center belongs to one area (D1, ADR-060): HOME is '/', SERVICE/ASSET/RESOURCE are the system pages
'/systems/<area>'. An area with no applicable center keeps its standard page. A center may carry up to three
header actions ({"label", "path", "roles"?}) shown when the reader holds one of the roles and the menus allow the path.

Every portlet takes an optional "width": THIRD, HALF or FULL (default FULL for INBOX/RESULT_SET/METRICS/MENU,
THIRD otherwise), and may be limited to an audience (D3): "requires" (a permission code the reader must hold), "lacks" (a permission code the reader
must not hold, for "ask for access" notices) and/or "audience" WORKERS (people who process service work: a work group member or service manager) or REQUESTERS (the others).
A portlet whose audience does not match is left out, not shown as an error.
"hidden": true keeps a portlet in the definition and shows it to nobody, until it is shown again (ADR-112).
"per_row": 1..8 on METRICS and on LINKS as CARDS is how many cards stand in one row at most; a narrow block takes
fewer (ADR-116). Without it METRICS have 3 and CARDS as many as fit.

Portlet types
- INBOX:      {"type": "INBOX"}
- RESULT_SET: {"type": "RESULT_SET", "title", "object": "INCIDENT", "list": "<ObjectList code>", "limit": 1..20}
- KPI:        {"type": "KPI", "title", "object", "list", "warn": n, "alarm": n, "higher_is_worse": true}
- LINKS:      {"type": "LINKS", "title", "style": "LIST"|"CARDS", "links": [{"label", "path": "/...", "description"?}]}
- NOTICE:     {"type": "NOTICE", "title", "text"}
- METRICS:    {"type": "METRICS", "title"?, "items": [{"label", "object", "list", "warn"?, "alarm"?, "higher_is_worse"?, "path"?}
                                                     | {"label", "metric": <SYSTEM_METRICS key>, "path"?}]}  (1..8 counters)
- MENU:       {"type": "MENU", "title"?, "area": "HOME"|"SERVICE"|"ASSET"|"RESOURCE"}  the area's side menu, as the reader sees it
- REPORT:     {"type": "REPORT", "title", "report": "<ReportDefinition code>", "limit": 1..50}  run live as the reader (D5)
- SLA_LIVE:   {"type": "SLA_LIVE", "title"?}  realtime SLA summary per active contract (D5, service managers)
- BOARD:      {"type": "BOARD", "title"?, "object": "ASSET"}  the count board of 자산현황: its rows, cards and folding are arranged
              in the Application Designer (count_board, ADR-117)
"""
import re

from . import services as s
from .models import ObjectList, StartCenter

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
PATH = re.compile(r'/[A-Za-z0-9_\-/?=&.%]{0,199}')
TYPES = ('INBOX', 'RESULT_SET', 'KPI', 'LINKS', 'NOTICE', 'METRICS', 'MENU', 'REPORT', 'SLA_LIVE', 'BOARD')
MAX_PORTLETS = 12
AREAS = {'HOME': '/', 'SERVICE': '/systems/service', 'ASSET': '/systems/asset', 'RESOURCE': '/systems/resource'}
AREA_LABELS = {'HOME': '통합 홈', 'SERVICE': 'IT서비스 현황', 'ASSET': 'IT자산 현황', 'RESOURCE': 'IT자원 현황'}
WIDTHS = ('THIRD', 'HALF', 'FULL')
MAX_PER_ROW = 8
MAX_METRICS = 8  # as many as fit in the longest row
WIDE = ('INBOX', 'RESULT_SET', 'METRICS', 'MENU', 'REPORT', 'SLA_LIVE', 'BOARD')
MAX_ACTIONS = 3
AUDIENCES = ('WORKERS', 'REQUESTERS')


def _pending_approvals(p):
    from .catalog import pending_approval_requests
    return pending_approval_requests(p).count()


def _unread_notifications(p):
    from .sla import visible_notifications
    return visible_notifications(p).filter(read_at__isnull=True).count()


def _worker(p):
    return bool(s.group_ids(p)) or s.manager(p)  # same rule as the service menus (navigation.person_flags can_work)


def _open_incidents(p):
    # Workers count their work queue, requesters their own incidents: the classic IT service page rule (D3).
    from .my_work import in_progress
    return in_progress('INCIDENT', s.ticket_query(p, _worker(p))).count()


def _open_requests(p):
    from .catalog import request_query
    from .my_work import in_progress
    return in_progress('SERVICE_REQUEST', request_query(p, 'queue' if _worker(p) else 'mine')).count()


# Counters that a designed list cannot express. Each runs with the reader's own access rules. The path may depend on
# the reader (work queue for workers, portal for requesters).
SYSTEM_METRICS = {
    'PENDING_APPROVALS': ('내 승인 대기', '/approvals', _pending_approvals),
    'UNREAD_NOTIFICATIONS': ('읽지 않은 알림', '/notifications', _unread_notifications),
    'OPEN_INCIDENTS': ('진행 중 장애(내 업무 기준)', lambda p: '/work/incidents/open' if _worker(p) else '/portal/incidents/open', _open_incidents),
    'OPEN_REQUESTS': ('진행 중 서비스 요청(내 업무 기준)', lambda p: '/work/requests/open' if _worker(p) else '/portal/requests/open', _open_requests),
}


def require(p):
    from .permissions import require as permission
    permission(p, 'config.manage')


def person_roles(p):
    from .access_graph import role_rows
    return {row['key'] for row in role_rows(p)} | {'EVERYONE'}


def area_of(c):
    return c.area or 'HOME'


def applicable(p, area='HOME'):
    mine = person_roles(p)
    rows = StartCenter.objects.filter(organization=p.organization, active=True).order_by('priority', 'code')
    return [c for c in rows if area_of(c) == area and mine & set(c.roles)]


# ---- validation --------------------------------------------------------------------------------------------

def _roles(p, raw):
    from .permissions import BUILTIN
    from .models import RoleDefinition
    if not isinstance(raw, list) or not 1 <= len(raw) <= 30 or len(set(map(str, raw))) != len(raw):
        s.fail('INVALID_ROLES', '대상 역할을 1~30개, 중복 없이 고르십시오.')
    custom = {str(i) for i in RoleDefinition.objects.filter(organization=p.organization, active=True).values_list('id', flat=True)}
    unknown = [r for r in raw if not isinstance(r, str) or (r not in BUILTIN and r not in custom)]
    if unknown: s.fail('INVALID_ROLES', '알 수 없는 역할입니다: ' + ', '.join(map(str, unknown[:5])))
    return list(raw)


def _title(item, required=True):
    v = item.get('title', '')
    if not isinstance(v, str) or len(v) > 100 or (required and not v.strip()): s.fail('INVALID_PORTLET', '포틀릿 제목(100자 이내)을 입력하십시오.')
    return v.strip()


def _list(p, item, n):
    obj, code = item.get('object'), item.get('list')
    if not isinstance(obj, str) or not isinstance(code, str) or not ObjectList.objects.filter(organization=p.organization, object_key=obj, code=code).exists():
        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 목록 설계에 있는 업무 객체와 목록 코드를 지정하십시오.')
    return obj, code


def _portlets(p, raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_PORTLETS: s.fail('INVALID_PORTLET', f'포틀릿을 1~{MAX_PORTLETS}개 구성하십시오.')
    out = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, dict) or item.get('type') not in TYPES: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿 종류는 {", ".join(TYPES)} 중 하나입니다.')
        t = item['type']
        allowed = {'INBOX': {'type', 'title'}, 'RESULT_SET': {'type', 'title', 'object', 'list', 'limit'},
                   'KPI': {'type', 'title', 'object', 'list', 'warn', 'alarm', 'higher_is_worse'},
                   'LINKS': {'type', 'title', 'links', 'style', 'per_row'}, 'NOTICE': {'type', 'title', 'text'},
                   'METRICS': {'type', 'title', 'items', 'per_row'}, 'MENU': {'type', 'title', 'area'},
                   'REPORT': {'type', 'title', 'report', 'limit'}, 'SLA_LIVE': {'type', 'title'}, 'BOARD': {'type', 'title', 'object'}}[t] | {'width', 'requires', 'lacks', 'audience', 'hidden'}
        extra = set(item) - allowed
        if extra: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿에 쓸 수 없는 항목: ' + ', '.join(sorted(extra)))
        width = item.get('width')
        if width is not None and width not in WIDTHS: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 폭은 {", ".join(WIDTHS)} 중 하나입니다.')
        if type(item.get('hidden', False)) is not bool: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 숨김은 참/거짓입니다.')
        per_row = item.get('per_row')
        if per_row is not None:
            if type(per_row) is not int or not 1 <= per_row <= MAX_PER_ROW: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 한 행의 카드 수는 1~{MAX_PER_ROW}입니다.')
            if t == 'LINKS' and item.get('style') != 'CARDS': s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 한 행의 카드 수는 표시 방식이 카드일 때만 정합니다.')
        requires, lacks, audience = item.get('requires'), item.get('lacks'), item.get('audience')
        from .permissions import PERMISSIONS
        if requires is not None and requires not in PERMISSIONS: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 필요 권한 코드를 확인하십시오.')
        if lacks is not None and lacks not in PERMISSIONS: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 제외 권한 코드를 확인하십시오.')
        if requires is not None and requires == lacks: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 필요 권한과 제외 권한이 같습니다.')
        if audience is not None and audience not in AUDIENCES: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 대상은 {", ".join(AUDIENCES)} 중 하나입니다.')
        start = len(out)
        if t == 'INBOX':
            out.append({'type': t, 'title': _title(item, False) or '내가 할 일'})
        elif t == 'RESULT_SET':
            obj, code = _list(p, item, n)
            limit = item.get('limit', 5)
            if type(limit) is not int or not 1 <= limit <= 20: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 표시 건수는 1~20입니다.')
            out.append({'type': t, 'title': _title(item), 'object': obj, 'list': code, 'limit': limit})
        elif t == 'KPI':
            obj, code = _list(p, item, n)
            out.append({'type': t, 'title': _title(item), 'object': obj, 'list': code, **_thresholds(item, n)})
        elif t == 'LINKS':
            links = item.get('links')
            if not isinstance(links, list) or not 1 <= len(links) <= 12: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 바로가기는 1~12개입니다.')
            style = item.get('style', 'LIST')
            if style not in ('LIST', 'CARDS'): s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 표시 방식은 LIST 또는 CARDS입니다.')
            clean = []
            for link in links:
                if not isinstance(link, dict) or not {'label', 'path'} <= set(link) <= {'label', 'path', 'description'}:
                    s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 바로가기는 이름·경로(·설명)입니다.')
                row = {'label': _label(link, n), 'path': _path(link['path'], n)}
                if 'description' in link:
                    if not isinstance(link['description'], str) or len(link['description']) > 120: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 바로가기 설명은 120자 이내입니다.')
                    if link['description'].strip(): row['description'] = link['description'].strip()
                clean.append(row)
            out.append({'type': t, 'title': _title(item), 'links': clean, **({'style': style} if style != 'LIST' else {})})
        elif t == 'METRICS':
            items = item.get('items')
            if not isinstance(items, list) or not 1 <= len(items) <= MAX_METRICS: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 지표는 1~{MAX_METRICS}개입니다.')
            clean = []
            for metric in items:
                if not isinstance(metric, dict): s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 지표 형식을 확인하십시오.')
                if 'metric' in metric:
                    if not set(metric) <= {'label', 'metric', 'path'} or metric['metric'] not in SYSTEM_METRICS:
                        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 시스템 지표는 {", ".join(SYSTEM_METRICS)} 중 하나입니다.')
                    row = {'label': _label(metric, n), 'metric': metric['metric']}
                else:
                    if not {'label', 'object', 'list'} <= set(metric) <= {'label', 'object', 'list', 'warn', 'alarm', 'higher_is_worse', 'path'}:
                        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 목록 지표는 이름·업무 객체·목록 코드(·경고·위험 기준·경로)입니다.')
                    obj, code = _list(p, metric, n)
                    row = {'label': _label(metric, n), 'object': obj, 'list': code, **_thresholds(metric, n)}
                if 'path' in metric: row['path'] = _path(metric['path'], n)
                clean.append(row)
            out.append({'type': t, 'title': _title(item, False), 'items': clean})
        elif t == 'REPORT':
            from .models import ReportDefinition
            code = item.get('report')
            if not isinstance(code, str) or not ReportDefinition.objects.filter(organization=p.organization, code=code).exists():
                s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 보고서 코드를 확인하십시오.')
            limit = item.get('limit', 10)
            if type(limit) is not int or not 1 <= limit <= 50: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 표시 행 수는 1~50입니다.')
            out.append({'type': t, 'title': _title(item), 'report': code, 'limit': limit})
        elif t == 'SLA_LIVE':
            out.append({'type': t, 'title': _title(item, False) or '실시간 SLA 현황'})
        elif t == 'BOARD':
            if item.get('object') != 'ASSET': s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 건수 현황은 자산(ASSET)만 놓을 수 있습니다.')
            out.append({'type': t, 'title': _title(item, False) or '자산 현황', 'object': 'ASSET'})
        elif t == 'MENU':
            area = item.get('area')
            if area not in AREAS: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 메뉴 영역은 {", ".join(AREAS)} 중 하나입니다.')
            out.append({'type': t, 'title': _title(item, False) or '업무 바로가기', 'area': area})
        else:
            text = item.get('text')
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 공지 내용은 2000자 이내입니다.')
            out.append({'type': t, 'title': _title(item), 'text': text.strip()})
        if width: out[start]['width'] = width
        if per_row: out[start]['per_row'] = per_row
        if requires: out[start]['requires'] = requires
        if lacks: out[start]['lacks'] = lacks
        if audience: out[start]['audience'] = audience
        if item.get('hidden'): out[start]['hidden'] = True
    return out


def _label(item, n, size=60):
    v = item.get('label')
    if not isinstance(v, str) or not 1 <= len(v.strip()) <= size: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 이름은 {size}자 이내입니다.')
    return v.strip()


def _path(v, n):
    if not isinstance(v, str) or not PATH.fullmatch(v) or v.startswith('//'):
        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 경로는 "/"로 시작하는 내부 경로입니다.')
    return v


def _thresholds(item, n):
    warn, alarm, worse = item.get('warn'), item.get('alarm'), item.get('higher_is_worse', True)
    if any(v is not None and (type(v) is not int or not 0 <= v <= 10**9) for v in (warn, alarm)) or type(worse) is not bool:
        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 경고·위험 기준은 0 이상 정수, higher_is_worse는 참/거짓입니다.')
    if warn is not None and alarm is not None and (alarm < warn if worse else alarm > warn):
        s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 위험 기준이 경고 기준보다 {"작을" if worse else "클"} 수 없습니다.')
    return {'warn': warn, 'alarm': alarm, 'higher_is_worse': worse}


def _actions(p, raw):
    if not isinstance(raw, list) or len(raw) > MAX_ACTIONS: s.fail('INVALID_ACTIONS', f'머리 버튼은 0~{MAX_ACTIONS}개입니다.')
    out = []
    for n, item in enumerate(raw, 1):
        if not isinstance(item, dict) or not {'label', 'path'} <= set(item) <= {'label', 'path', 'roles'}:
            s.fail('INVALID_ACTIONS', f'{n}번째 머리 버튼은 이름·경로(·대상 역할)입니다.')
        row = {'label': _label(item, n, 40), 'path': _path(item['path'], n)}
        if 'roles' in item: row['roles'] = _roles(p, item['roles'])
        out.append(row)
    return out


# ---- rendering ---------------------------------------------------------------------------------------------

def _definition(p, portlet):
    return ObjectList.objects.filter(organization=p.organization, object_key=portlet['object'], code=portlet['list'], active=True).first()


def _kpi_state(value, portlet):
    worse = portlet['higher_is_worse']
    def past(limit): return limit is not None and (value >= limit if worse else value <= limit)
    return 'ALARM' if past(portlet['alarm']) else 'WARN' if past(portlet['warn']) else 'OK'


def _count(p, portlet, limit=None):
    """Run a designed list as the reader: (result, list path) or (None, path) when the list is unusable."""
    from .menu_access import path_allowed
    from .object_lists import run_list
    definition = _definition(p, portlet)
    list_path = f"/objects/{portlet['object']}/lists/{portlet['list']}"
    if not definition or not path_allowed(p, list_path): return None, list_path
    if limit: definition.page_size = limit  # in memory only
    return run_list(p, definition), list_path


def _reader_links(p, key, rows):
    """Row links the reader can open: a requester gets the portal page of an incident instead of the work page."""
    from .objects import OBJECTS
    portal = OBJECTS.get(key, {}).get('portal_path')
    for row in rows:
        if row.get('url') and not _allowed(p, row['url']):
            alt = portal.format(id=row['id']) if portal else None
            row['url'] = alt if alt and _allowed(p, alt) else None
    return rows


def _allowed(p, path):
    from .menu_access import path_allowed
    return path_allowed(p, path.split('?')[0].split('#')[0])


def _metric(p, item):
    view = {'label': item['label']}
    if 'metric' in item:
        _, path, fn = SYSTEM_METRICS[item['metric']]
        path = item.get('path') or (path(p) if callable(path) else path)
        if not _allowed(p, path): return None
        view.update(value=fn(p), url=path, state='OK')
        return view
    result, list_path = _count(p, item)
    if result is None:
        view['error'] = '목록을 사용할 수 없습니다.'
        return view
    url = item.get('path', list_path)
    view.update(value=result['total'], truncated=result['truncated'], url=url if _allowed(p, url) else list_path, state=_kpi_state(result['total'], item))
    return view


def _menu(p, area):
    from .navigation import navigation, person_flags
    home = AREAS[area]
    groups = navigation(home, person_flags(p))['nav_groups']
    for g in groups: g['links'] = [link for link in g['links'] if link['url'] != home]
    return [g for g in groups if g['links']]


def _report(p, portlet):
    """A report designer / dataset report computed now as the reader: never the owner's stored results (D5)."""
    from . import reports
    from .models import ReportDefinition
    d = ReportDefinition.objects.filter(organization=p.organization, code=portlet['report'], active=True).first()
    if not d or not _allowed(p, '/reports') or not reports.can_read(p, d.dataset, d.params):
        return {'error': '보고서를 사용할 수 없습니다.'}
    params = reports._params(d.dataset, d.params, p)
    columns, rows = reports.DATASETS[d.dataset][2](p, params)
    run = {'status': 'OK', 'columns': columns, 'rows': [[v if isinstance(v, (int, float, str)) or v is None else str(v) for v in row] for row in rows[:portlet['limit']]]}
    view = {'columns': columns, 'rows': run['rows'], 'total': len(rows), 'truncated': len(rows) > portlet['limit']}
    if reports.visible(p).filter(id=d.id).exists(): view['url'] = f'/reports/{d.id}'
    if d.dataset == 'DESIGNER':
        from . import report_designer
        view.update(chart=report_designer.chart(d.params, run), pivot=report_designer.crosstab(d.params, run))
    return view


def _sla_live(p):
    from . import slm_live
    if not _allowed(p, '/slm/live'): return {'error': '실시간 SLA 현황을 볼 권한이 없습니다.'}
    board = slm_live.board(p)
    return {'contracts': [dict(id=c['id'], title=c['title'], score=c.get('score'), grade=c.get('grade'), below=c.get('below'), minimum=c.get('minimum'),
                                at_risk=c.get('at_risk'), breached=c.get('breached')) for c in board['items']], 'url': '/slm/live'}


def actions(p, center):
    mine = person_roles(p)
    return [a for a in (center.actions or []) if (not a.get('roles') or mine & set(a['roles'])) and _allowed(p, a['path'])]


def render(p, center, request=None):
    """Portlet data for one reader. Never raises for a broken portlet: it shows an error line instead."""
    out = []
    worker = None
    for portlet in center.portlets:
        if portlet.get('hidden'): continue
        if portlet.get('requires'):
            if not s.has_permission(p, portlet['requires']): continue
        if portlet.get('lacks'):  # e.g. "ask for access" notices shown only to people without it
            if s.has_permission(p, portlet['lacks']): continue
        if portlet.get('audience'):
            if worker is None: worker = _worker(p)
            if worker != (portlet['audience'] == 'WORKERS'): continue
        t, view = portlet['type'], dict(portlet)
        view['width'] = portlet.get('width') or ('FULL' if t in WIDE else 'THIRD')
        try:
            if t in ('RESULT_SET', 'KPI'):
                result, list_path = _count(p, portlet, portlet['limit'] if t == 'RESULT_SET' else None)
                if result is None:
                    view['error'] = '목록을 사용할 수 없습니다.'
                else:
                    view.update(url=list_path, total=result['total'], truncated=result['truncated'])
                    if t == 'RESULT_SET': view.update(columns=result['columns'], rows=_reader_links(p, portlet['object'], result['rows']))
                    else: view['state'] = _kpi_state(result['total'], portlet)
            elif t == 'LINKS':
                view['links'] = [link for link in portlet['links'] if _allowed(p, link['path'])]
            elif t == 'METRICS':
                view['metrics'] = [m for m in (_metric(p, item) for item in portlet['items']) if m is not None]
            elif t == 'BOARD':
                from .count_board import asset_board
                view['board'] = asset_board(p)
            elif t == 'MENU':
                view['groups'] = _menu(p, portlet['area'])
            elif t == 'REPORT':
                view.update(_report(p, portlet))
            elif t == 'SLA_LIVE':
                view.update(_sla_live(p))
        except s.BusinessError as exc:
            view['error'] = exc.message
        out.append(view)
    return out


def center_data(c):
    return dict(id=str(c.id), code=c.code, name=c.name, area=area_of(c), roles=c.roles, priority=c.priority, portlets=c.portlets,
                actions=c.actions or [], active=c.active, version=c.row_version)


# ---- commands ----------------------------------------------------------------------------------------------

def _apply(p, c, data):
    if 'name' in data: c.name = s.text(data, 'name', 100)
    if 'roles' in data: c.roles = _roles(p, data['roles'])
    if 'portlets' in data: c.portlets = _portlets(p, data['portlets'])
    if 'actions' in data: c.actions = _actions(p, data['actions'])
    if 'area' in data:
        if data['area'] not in AREAS: s.fail('INVALID_AREA', f'영역은 {", ".join(AREAS)} 중 하나입니다.')
        c.area = data['area']
    if 'priority' in data:
        if type(data['priority']) is not int or not 0 <= data['priority'] <= 999: s.fail('INVALID_PRIORITY', '순서는 0~999입니다.')
        c.priority = data['priority']
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        c.active = data['active']


def create(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'area', 'roles', 'priority', 'portlets', 'actions', 'active', 'reason'], ['code', 'name', 'roles', 'portlets'])
    if not isinstance(data['code'], str) or not CODE.fullmatch(data['code']): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    if StartCenter.objects.filter(organization=p.organization, code=data['code']).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    c = StartCenter(organization=p.organization, code=data['code'], area='HOME', actions=[], updated_by=p)
    _apply(p, c, data)
    c.save()
    s.record(p, c, 'START_CENTER_CREATED', request_id, after=center_data(c))
    return center_data(c), 201


def update(p, data, request_id, target):
    s.check_fields(data, ['name', 'area', 'roles', 'priority', 'portlets', 'actions', 'active', 'expected_version', 'reason'], ['expected_version'])
    c = StartCenter.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
    if not c: s.fail('NOT_FOUND', '시작 센터를 찾을 수 없습니다.', 404)
    s.version(c, data)
    before = center_data(c)
    _apply(p, c, data)
    c.updated_by = p
    s.bump(c)
    s.record(p, c, 'START_CENTER_UPDATED', request_id, before=before, after=center_data(c))
    return center_data(c), 200


OPS = {'sc_create': create, 'sc_update': update}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
