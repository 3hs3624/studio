"""Start centers: role-based home pages (I1, ADR-040).

A start center is an ordered list of portlets. People see, as tabs on '/', every active start center that names
one of their roles (built-in role code, custom role id, or EVERYONE), lowest priority first. With none, '/' keeps
the standard portal. Portlets never widen access: result sets and KPIs run a designed list (List designer,
ObjectList) as the signed-in reader (row restrictions and hidden attributes applied), links are shown only when
the reader's menus allow the path, and the inbox is the existing "my tasks" panel.

Portlet types
- INBOX:      {"type": "INBOX"}
- RESULT_SET: {"type": "RESULT_SET", "title", "object": "INCIDENT", "list": "<ObjectList code>", "limit": 1..20}
- KPI:        {"type": "KPI", "title", "object", "list", "warn": n, "alarm": n, "higher_is_worse": true}
- LINKS:      {"type": "LINKS", "title", "links": [{"label", "path": "/..."}]}
- NOTICE:     {"type": "NOTICE", "title", "text"}
"""
import re

from . import services as s
from .models import ObjectList, StartCenter

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
PATH = re.compile(r'/[A-Za-z0-9_\-/?=&.%]{0,199}')
TYPES = ('INBOX', 'RESULT_SET', 'KPI', 'LINKS', 'NOTICE')
MAX_PORTLETS = 12


def require(p):
    from .permissions import require as permission
    permission(p, 'config.manage')


def person_roles(p):
    from .access_graph import role_rows
    return {row['key'] for row in role_rows(p)} | {'EVERYONE'}


def applicable(p):
    mine = person_roles(p)
    return [c for c in StartCenter.objects.filter(organization=p.organization, active=True).order_by('priority', 'code') if mine & set(c.roles)]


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
                   'LINKS': {'type', 'title', 'links'}, 'NOTICE': {'type', 'title', 'text'}}[t]
        extra = set(item) - allowed
        if extra: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿에 쓸 수 없는 항목: ' + ', '.join(sorted(extra)))
        if t == 'INBOX':
            out.append({'type': t, 'title': _title(item, False) or '내가 할 일'})
        elif t == 'RESULT_SET':
            obj, code = _list(p, item, n)
            limit = item.get('limit', 5)
            if type(limit) is not int or not 1 <= limit <= 20: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 표시 건수는 1~20입니다.')
            out.append({'type': t, 'title': _title(item), 'object': obj, 'list': code, 'limit': limit})
        elif t == 'KPI':
            obj, code = _list(p, item, n)
            warn, alarm, worse = item.get('warn'), item.get('alarm'), item.get('higher_is_worse', True)
            if any(v is not None and (type(v) is not int or not 0 <= v <= 10**9) for v in (warn, alarm)) or type(worse) is not bool:
                s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 경고·위험 기준은 0 이상 정수, higher_is_worse는 참/거짓입니다.')
            if warn is not None and alarm is not None and (alarm < warn if worse else alarm > warn):
                s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 위험 기준이 경고 기준보다 {"작을" if worse else "클"} 수 없습니다.')
            out.append({'type': t, 'title': _title(item), 'object': obj, 'list': code, 'warn': warn, 'alarm': alarm, 'higher_is_worse': worse})
        elif t == 'LINKS':
            links = item.get('links')
            if not isinstance(links, list) or not 1 <= len(links) <= 12: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 바로가기는 1~12개입니다.')
            clean = []
            for link in links:
                if (not isinstance(link, dict) or set(link) != {'label', 'path'} or not isinstance(link['label'], str) or not 1 <= len(link['label'].strip()) <= 60
                        or not isinstance(link['path'], str) or not PATH.fullmatch(link['path']) or link['path'].startswith('//')):
                    s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 바로가기는 이름(60자 이내)과 "/"로 시작하는 내부 경로입니다.')
                clean.append({'label': link['label'].strip(), 'path': link['path']})
            out.append({'type': t, 'title': _title(item), 'links': clean})
        else:
            text = item.get('text')
            if not isinstance(text, str) or not 1 <= len(text.strip()) <= 2000: s.fail('INVALID_PORTLET', f'{n}번째 포틀릿: 공지 내용은 2000자 이내입니다.')
            out.append({'type': t, 'title': _title(item), 'text': text.strip()})
    return out


# ---- rendering ---------------------------------------------------------------------------------------------

def _definition(p, portlet):
    return ObjectList.objects.filter(organization=p.organization, object_key=portlet['object'], code=portlet['list'], active=True).first()


def _kpi_state(value, portlet):
    worse = portlet['higher_is_worse']
    def past(limit): return limit is not None and (value >= limit if worse else value <= limit)
    return 'ALARM' if past(portlet['alarm']) else 'WARN' if past(portlet['warn']) else 'OK'


def render(p, center, request=None):
    """Portlet data for one reader. Never raises for a broken portlet: it shows an error line instead."""
    from .menu_access import path_allowed
    from .object_lists import run_list
    out = []
    for portlet in center.portlets:
        t, view = portlet['type'], dict(portlet)
        try:
            if t in ('RESULT_SET', 'KPI'):
                definition = _definition(p, portlet)
                list_path = f"/objects/{portlet['object']}/lists/{portlet['list']}"
                if not definition or not path_allowed(p, list_path):
                    view['error'] = '목록을 사용할 수 없습니다.'
                else:
                    if t == 'RESULT_SET': definition.page_size = portlet['limit']  # in memory only
                    result = run_list(p, definition)
                    view.update(url=list_path, total=result['total'], truncated=result['truncated'])
                    if t == 'RESULT_SET': view.update(columns=result['columns'], rows=result['rows'])
                    else: view['state'] = _kpi_state(result['total'], portlet)
            elif t == 'LINKS':
                view['links'] = [link for link in portlet['links'] if path_allowed(p, link['path'].split('?')[0])]
        except s.BusinessError as exc:
            view['error'] = exc.message
        out.append(view)
    return out


def center_data(c):
    return dict(id=str(c.id), code=c.code, name=c.name, roles=c.roles, priority=c.priority, portlets=c.portlets, active=c.active, version=c.row_version)


# ---- commands ----------------------------------------------------------------------------------------------

def _apply(p, c, data):
    if 'name' in data: c.name = s.text(data, 'name', 100)
    if 'roles' in data: c.roles = _roles(p, data['roles'])
    if 'portlets' in data: c.portlets = _portlets(p, data['portlets'])
    if 'priority' in data:
        if type(data['priority']) is not int or not 0 <= data['priority'] <= 999: s.fail('INVALID_PRIORITY', '순서는 0~999입니다.')
        c.priority = data['priority']
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        c.active = data['active']


def create(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'roles', 'priority', 'portlets', 'active'], ['code', 'name', 'roles', 'portlets'])
    if not isinstance(data['code'], str) or not CODE.fullmatch(data['code']): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    if StartCenter.objects.filter(organization=p.organization, code=data['code']).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    c = StartCenter(organization=p.organization, code=data['code'], updated_by=p)
    _apply(p, c, data)
    c.save()
    s.record(p, c, 'START_CENTER_CREATED', request_id, after=center_data(c))
    return center_data(c), 201


def update(p, data, request_id, target):
    s.check_fields(data, ['name', 'roles', 'priority', 'portlets', 'active', 'expected_version'], ['expected_version'])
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
