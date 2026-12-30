"""What a hidden button does is refused by the server too (standard P-09, ADR-113).

The application designer hides a button of a generated screen ("화면에서 숨김", MetaApp.dialogs, ADR-055). A signed-in person
then cannot do the same through the address of the command either: api.endpoint asks check() before the command runs. Nothing
else asks: jobs, workflow steps, intake channels, API clients and callbacks call the command itself or come in through
their own entry points, so work that is done without a button goes on.

The address and the body say which button a request stands for. Several commands may share one address (ci_owner and
ci_retire): they are told apart by the values they send, among those the record offers right now. When a button that is
still shown sends the same request, the request is allowed.
"""
import json
import re
from functools import lru_cache

from . import services as s

ID = '[0-9a-fA-F-]{36}'
ALSO = {'/api/v1/itsm/incidents/{id}/assign': '/api/v1/incidents/{id}/assign', '/api/v1/itsm/requests/{id}/assign': '/api/v1/requests/{id}/assign'}  # the same command at an earlier address
IDLE = ()  # a button the record does not offer at the moment
VERSIONS = {'expected_version', 'version', 'expected_request_version', 'fields'}  # say nothing about the button; `fields`: attributes a stage asks for


@lru_cache(maxsize=1)
def _index():
    """[(address pattern, object key, group, name, body field of an action, command or edit form)] of the generated screens."""
    from .app_runtime import SCREENS, screen
    pattern = lambda url: re.compile('^' + re.sub(r'\\\{(\w+)\\\}', lambda m: f'(?P<{m[1]}>{ID})', re.escape(url)) + '$')
    rows = []
    for key in SCREENS:
        sc = screen(key)
        spec = sc.get('actions')
        if spec:
            rows.append((pattern(spec['url']), key, 'actions', None, spec['field'], None))
            if spec.get('decision'): rows.append((pattern(spec['decision']['url']), key, 'actions', None, 'decision', None))
        for c in sc.get('commands', []): rows.append((pattern(c['url'] or c['url_template']), key, 'commands', c['key'], None, c))
        for c in sc.get('commands', []):
            if c['url'] in ALSO: rows.append((pattern(ALSO[c['url']]), key, 'commands', c['key'], None, c))
        for c in sc.get('commands', []):  # the chosen row is in the address (연결 해제)
            if c['url'] and c.get('url_template'): rows.append((pattern(c['url_template']), key, 'commands', c['key'], None, c))
        if sc.get('edit'): rows.append((pattern(sc['edit']['url']), key, 'edit', 'edit', None, sc['edit']))
    return rows


def _sent(request):
    if request.method == 'DELETE': return request.GET.dict()
    if request.content_type != 'application/json': return request.POST.dict()
    try: value = json.loads(request.body)
    except (ValueError, UnicodeDecodeError): return {}
    return value if isinstance(value, dict) else {}


def _record_id(command, found, body):
    """The record a command belongs to: in the address, or in the body. '' when this request names none, None when it cannot say."""
    if 'ticket' in found: return found['ticket']
    if command['url'] and '{id}' in command['url'] and command['key'] != 'recommendation': return found.get('id')
    for name, value in (command.get('hidden') or {}).items():
        if value == '{id}': return body.get(name) or ''
    if command['key'] in ('issue', 'take_back'): return body.get('service_request_id') or ''
    if command['key'] == 'wo_keep': return body.get('from_id') or ''
    return None


def _load(person, key, ident, cache):
    from .app_runtime import screen, values
    if (key, ident) not in cache:
        sc = screen(key)
        try:
            obj = sc['get'](person, ident)
            cache[key, ident] = values(person, key, obj, sc)[0]
        except (s.BusinessError, ValueError): cache[key, ident] = None
    return cache[key, ident]


def _candidate(person, key, command, group, found, body, cache):
    """(keys it may send or None when open, sends this request, names itself by a fixed value, no value speaks against it) of a button the record
    offers now; IDLE when the record does not offer it now, None when the request is not about it."""
    constants, data = {}, None
    if group == 'commands':
        ident = _record_id(command, found, body)
        if ident == '': return None
        if ident:
            data = _load(person, key, ident, cache)
            if data is None: return None  # the command refuses it itself
            try:
                if not command['when'](person, data): return IDLE
                constants = command['constants'](person, data) if command.get('constants') else {}
            except KeyError: return IDLE
    fixed = {k: v for k, v in constants.items() if k not in VERSIONS}
    fields = [f for f in command['fields'] if not f.get('url_param') and not (data is not None and f.get('when') and not data.get(f['when']))]
    options = all(str(body[f['key']]) in {str(o['value']) for o in f['options']} for f in fields
                  if isinstance(f.get('options'), list) and body.get(f['key']) not in (None, ''))
    known = all(body.get(k) == v for k, v in fixed.items()) and options
    opened = bool(command.get('asks')) or any(f.get('extra_only') for f in fields)
    sent = lambda f: f.get('bag') or f['key']
    keys = {sent(f) for f in fields} | set(constants) | set(command.get('hidden') or {})
    asked = all(body.get(sent(f)) not in (None, '') for f in fields if f.get('required') and not f.get('extra_only') and not f.get('when'))
    return None if opened else keys, known and asked and (opened or set(body) - VERSIONS <= keys), known and bool(fixed), known


def check(request):
    """Refuses the request of a signed-in person that a hidden button stands for."""
    if request.method in ('GET', 'HEAD', 'OPTIONS'): return
    rows = [(m.groupdict(), *row) for pattern, *row in _index() if (m := pattern.match(request.path))]
    if not rows: return
    from .models import MetaApp
    apps = {a.object.key: a.dialogs or {} for a in MetaApp.objects.filter(organization=request.actor.organization, kind='SYSTEM', object__key__in={r[1] for r in rows}).select_related('object')}
    over = lambda key, group, name: ((apps.get(key) or {}).get(group) or {}).get(name) or {}
    body = _sent(request)
    if not any(over(key, group, name or str(body.get(field))).get('hidden') for _, key, group, name, field, _ in rows if group != 'edit'): return
    shown, hidden, idle, cache = [], [], [], {}
    for found, key, group, name, field, command in rows:
        if group == 'actions': name, candidate = str(body.get(field)), (None, True, True, True)
        else: candidate = _candidate(request.actor, key, command, group, found, body, cache)
        if candidate is None: continue
        entry = {} if group == 'edit' else over(key, group, name)
        if candidate is IDLE:
            idle.append((key, group, name, entry)); continue
        (hidden if entry.get('hidden') else shown).append((key, group, name, entry, *candidate))
    def refuse(key, group, name, entry):
        from . import app_dialogs
        label = entry.get('label') or app_dialogs.defaults(key)[group][name]['label']
        s.fail('BUTTON_HIDDEN', f'[{label}] 버튼은 쓰지 않도록 설정되어 있어 처리할 수 없습니다. 필요하면 시스템 관리자에게 문의하십시오.', 403)
    if not shown and not hidden and idle and all(row[3].get('hidden') for row in idle): refuse(*idle[0])
    same = any(sends for *_, sends, _, _ in shown)
    for key, group, name, entry, keys, sends, fixed, known in hidden:
        others = [row[4] for row in shown]
        own = set() if keys is None or None in others else keys - set().union(*others) - VERSIONS - {'reason'}
        if known and (own & set(body) or not same and (sends or fixed)): refuse(key, group, name, entry)
