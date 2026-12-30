"""Dialog definitions of generated SYSTEM screens as application metadata (engine R2, ADR-055).

The code registry (app_runtime.SCREENS) still supplies the default dialogs of each system application:
which processing actions, commands and create/edit forms exist, which business API they call and
which inputs the command reads. The Application Designer stores the operator's presentation changes
in MetaApp.dialogs, and the runtime merges them over the defaults:

    {"actions":  {"START": {"label": .., "note": .., "hidden": bool, "inputs": [field, ...]}},
     "commands": {"assign": {"label": .., "title": .., "note": .., "hidden": bool, "inputs": [...]}},
     "create":   {"title": .., "note": .., "inputs": [...]},
     "edit":     {"title": .., "inputs": [...]}}

    field = {"key": .., "label": .., "help": .., "required": bool, "hidden": bool}

Rules (Maximo Application Designer "input required" is likewise a presentation rule):
- Only dialogs and input keys that the code defines can be changed; nothing new is sent to a command.
- The order of "inputs" is the display order; inputs left out keep their default place after them.
- An input the command requires stays required and visible. Optional inputs may be made required
  (enforced by the screen) or hidden (not shown, not sent; the command keeps its value or default).
- Hiding an action or a command only removes its dialog from the screen. Who may run it is decided by
  the business command, signature options and status transition settings, not here.
"""
from . import services as s

GROUPS = ('actions', 'commands', 'create', 'edit')
DIALOG_KEYS = {'actions': {'label', 'note', 'hidden', 'inputs'}, 'commands': {'label', 'title', 'note', 'hidden', 'inputs'},
               'create': {'title', 'note', 'inputs'}, 'edit': {'title', 'inputs'}}
FIELD_KEYS = {'key', 'label', 'help', 'required', 'hidden'}
GONE = {('KNOWLEDGE', 'commands', 'kb_scope')}  # dialogs of earlier versions (ADR-108): a definition or package that still names one is taken without it
FIXED_TYPES = {'hidden'}  # inputs that carry a value the screen sets; never shown, never changed


# ---- defaults from the code registry ----

def _fields(fields):
    out = []
    for f in fields or []:
        if f.get('type') in FIXED_TYPES or not f.get('key'): continue
        if any(o['key'] == f['key'] for o in out): continue  # variants of one input; the screen shows the one that applies (배정 방식)
        out.append(dict(key=f['key'], label=f.get('label') or f['key'], type=f.get('type', 'text'), required=bool(f.get('required')), help=f.get('help') or ''))
    return out


def defaults(key):
    """The dialogs of a generated system application as the code defines them (no operator changes)."""
    from .app_runtime import screen
    from .statemachine import TRANSITIONS
    from .templatetags.desk_tags import asset_label
    sc = screen(key)
    result = {'actions': {}, 'commands': {}, 'create': None, 'edit': None}
    spec = sc.get('actions')
    if spec:
        codes = list(spec['inputs']) + [a for a in (spec.get('labels') or {}) if a not in spec['inputs']]
        codes += [a for a in TRANSITIONS.get(key, {}) if a not in codes]
        for action in codes:
            label = (spec.get('labels') or {}).get(action) or (TRANSITIONS.get(key, {}).get(action) or (None, None, None))[2] or asset_label(action)
            result['actions'][action] = dict(label=label, inputs=_fields(spec['inputs'].get(action, [])))
    for command in sc.get('commands', []):
        result['commands'][command['key']] = dict(label=command.get('label') or command['key'], title=command.get('title') or '',
                                                  note=command['note'] if isinstance(command.get('note'), str) else '',
                                                  inputs=_fields(command.get('fields')))
    for group in ('create', 'edit'):
        form = sc.get(group)
        if form: result[group] = dict(title=form.get('title') or '', note=form.get('description') if group == 'create' else '', inputs=_fields(form.get('fields')))
    return result


# buttons that change the status without completing a stage: ending the record, going back, an occasional step
NOT_ENDING = {'RETIRE', 'GIVE_BACK', 'REVISE', 'REPAIR'}
ENDING_TOO = {('KNOWLEDGE', 'PUBLISH')}  # completes 작성 while the review stage is off


def stage_ends(organization, key):
    """Buttons whose hiding leaves a record where it is: {'actions': {action: stage names}, 'commands': {...}}. The designer
    says so before it hides one. The workflow settings name the completing button of a stage; for the other statuses it is
    the transition that leads on (or resumes a paused record)."""
    from .app_runtime import _place, screen, status_labels
    from .service_desk import STAGES
    from .stage_actions import SETTINGS, SPEC, profile
    from .statemachine import TRANSITIONS
    named, found = {}, {}
    for status, given in SETTINGS.get(key, {}).items():
        codes = given.get('button', ((),))[0]
        for action in (codes,) if isinstance(codes, str) else codes: named.setdefault(action, []).append(status)
    completed = {status for statuses in named.values() for status in statuses}
    for action, (sources, target, _) in TRANSITIONS.get(key, {}).items():
        if action in named: found[action] = named[action]; continue
        if action in NOT_ENDING or (_place(key, action) != 'main' and action != 'RESUME'): continue
        left = [x for x in sources if x != target and (x not in completed or (key, action) in ENDING_TOO)]
        if left: found[action] = left
    labels = status_labels(organization, key)
    if key in SPEC:
        names = profile(organization, key)['names']
        for code, _, statuses in STAGES[key]:
            labels.update({x: names[code] for x in statuses if x != 'PENDING'})
    return dict(actions={a: list(dict.fromkeys(labels.get(x, x) for x in statuses)) for a, statuses in found.items()},
                commands={c['key']: [] for c in screen(key).get('commands', []) if c.get('main')})


# ---- validation (designer save, package import) ----

def _text(value, limit, what):
    if not isinstance(value, str) or len(value.strip()) > limit: s.fail('INVALID_APP', f'{what}은(는) {limit}자 이내의 문자열입니다.')
    return value.strip()


def _validate_fields(where, given, base):
    if not isinstance(given, list): s.fail('INVALID_APP', f'{where}: inputs는 목록입니다.')
    known = {f['key']: f for f in base}
    out, seen = [], set()
    for item in given:
        if not isinstance(item, dict) or set(item) - FIELD_KEYS or item.get('key') not in known or item['key'] in seen:
            s.fail('INVALID_APP', f'{where}: 입력 항목은 이 대화상자에 있는 키를 한 번씩만 지정합니다(key, label, help, required, hidden).')
        seen.add(item['key'])
        default = known[item['key']]
        row = dict(key=item['key'])
        if 'label' in item:
            label = _text(item['label'], 100, '입력 항목 이름')
            if label: row['label'] = label
        if 'help' in item: row['help'] = _text(item['help'], 300, '도움말')
        for flag in ('required', 'hidden'):
            if flag in item and type(item[flag]) is not bool: s.fail('INVALID_APP', f'{where}: {flag}는 true/false입니다.')
        if item.get('required') is False and default['required']:
            s.fail('INVALID_APP', f"{where}: '{default['label']}'은(는) 업무 명령이 요구하는 입력이라 필수를 해제할 수 없습니다.")
        if item.get('hidden') and (default['required'] or item.get('required')):
            s.fail('INVALID_APP', f"{where}: 필수 입력 '{default['label']}'은(는) 숨길 수 없습니다.")
        if item.get('required') and default['type'] in ('checkbox', 'hidden'): s.fail('INVALID_APP', f"{where}: 선택 상자 '{default['label']}'은(는) 필수로 지정할 수 없습니다.")
        if item.get('required'): row['required'] = True
        if item.get('hidden'): row['hidden'] = True
        out.append(row)
    return out


def validate(key, data):
    """Normalize the dialogs of an application; unknown dialogs or inputs are refused."""
    if data in (None, {}): return {}
    if not isinstance(data, dict) or set(data) - set(GROUPS): s.fail('INVALID_APP', '대화상자 정의는 actions, commands, create, edit 항목으로 구성합니다.')
    base = defaults(key)
    out = {}
    for group in GROUPS:
        given = data.get(group)
        if given in (None, {}): continue
        entries = {'_': given} if group in ('create', 'edit') else given
        if not isinstance(given, dict): s.fail('INVALID_APP', f'{group} 형식을 확인하십시오.')
        if group in ('create', 'edit') and base[group] is None: s.fail('INVALID_APP', f'이 앱에는 {group} 양식이 없습니다.')
        normalized = {}
        for name, entry in entries.items():
            if (key, group, name) in GONE: continue
            default = base[group] if group in ('create', 'edit') else base[group].get(name)
            where = group if group in ('create', 'edit') else f'{group}.{name}'
            if default is None: s.fail('INVALID_APP', f'{where}: 이 앱에 없는 대화상자입니다.')
            if not isinstance(entry, dict) or set(entry) - DIALOG_KEYS[group]: s.fail('INVALID_APP', f'{where}: 허용 항목은 {", ".join(sorted(DIALOG_KEYS[group]))}입니다.')
            row = {}
            for field, limit in (('label', 100), ('title', 100), ('note', 500)):
                if field in entry:
                    value = _text(entry[field], limit, field)
                    if field == 'label' and not value: s.fail('INVALID_APP', f'{where}: 이름은 비울 수 없습니다.')
                    if value: row[field] = value
            if 'hidden' in entry:
                if type(entry['hidden']) is not bool: s.fail('INVALID_APP', f'{where}: hidden은 true/false입니다.')
                if entry['hidden']: row['hidden'] = True
            if 'inputs' in entry:
                fields = _validate_fields(where, entry['inputs'], default['inputs'])
                if fields: row['inputs'] = fields
            if row: normalized[name] = row
        if normalized: out[group] = normalized['_'] if group in ('create', 'edit') else normalized
    return out


# ---- runtime merge ----

def _override(app):
    return (getattr(app, 'dialogs', None) or {}) if app is not None else {}


def entry(app, group, name=None):
    data = _override(app).get(group) or {}
    return data if group in ('create', 'edit') else (data.get(name) or {})


def merge_fields(fields, override):
    """Apply input overrides to rendered fields: order, labels, help, required, hidden. Unknown keys are ignored
    (a code change removed the input after the definition was saved)."""
    if not override or not override.get('inputs'): return list(fields)
    by_key = {}
    for f in fields:
        by_key.setdefault(f.get('key'), f)
    rules = [r for r in override['inputs'] if r['key'] in by_key]
    placed = {r['key'] for r in rules}
    out = []
    for r in rules:
        f = by_key[r['key']]
        if f.get('type') in FIXED_TYPES: out.append(f); continue
        if r.get('hidden') and not f.get('required'): continue
        f = dict(f)
        if r.get('label'): f['label'] = r['label']
        if 'help' in r: f['help'] = r['help']
        if r.get('required'): f['required'] = True
        out.append(f)
    # inputs without a rule (or repeated keys) keep their default order after the arranged ones
    out += [f for f in fields if f.get('key') not in placed or (f is not by_key.get(f.get('key')))]
    return out


def effective(app, key):
    """Defaults with the application's changes, for the designer."""
    base = defaults(key)
    result = {}
    for group in GROUPS:
        if group in ('create', 'edit'):
            if base[group] is None: continue
            over = entry(app, group)
            result[group] = dict(base[group], title=over.get('title') or base[group]['title'], note=over.get('note', base[group]['note']),
                                 inputs=merge_fields(base[group]['inputs'], over), changed=bool(over))
        else:
            result[group] = {}
            for name, d in base[group].items():
                over = entry(app, group, name)
                result[group][name] = dict(d, label=over.get('label') or d['label'], hidden=bool(over.get('hidden')),
                                           inputs=merge_fields(d['inputs'], over), changed=bool(over),
                                           **({'title': over.get('title') or d['title'], 'note': over.get('note', d['note'])} if group == 'commands' else {'note': over.get('note', '')}))
    return result


def stale(app, key):
    """Saved changes that the code no longer offers (shown as a warning in the designer)."""
    base = defaults(key)
    found = []
    for group in GROUPS:
        data = _override(app).get(group) or {}
        if group in ('create', 'edit'):
            if data and base[group] is None: found.append(group); continue
            keys = {f['key'] for f in (base[group] or {}).get('inputs', [])}
            found += [f"{group}.{r['key']}" for r in data.get('inputs', []) if r['key'] not in keys]
        else:
            for name, over in data.items():
                if name not in base[group]: found.append(f'{group}.{name}'); continue
                keys = {f['key'] for f in base[group][name]['inputs']}
                found += [f"{group}.{name}.{r['key']}" for r in over.get('inputs', []) if r['key'] not in keys]
    return found
