"""Per-stage rules of the attributes added in the form designer (ADR-070).

The standard workflow of a process gives every stage, 등록 included, a rule for each extension attribute:
- REQUIRED: asked in the dialog that completes the stage; the record does not move on without it,
- INPUT: asked there, may stay empty,
- READ: shown, refused when somebody sends a new value,
- HIDDEN: neither shown nor accepted.
Attributes without a rule stay as they are: edited in the 추가 정보 panel. The rules are enforced here for every caller
(dialogs, APIs, imports), not only on the screen. Values live with the record's other extension attributes.
"""
from contextlib import contextmanager
from contextvars import ContextVar

from . import services as s
from .access_cache import read_cached

RULES = {'REQUIRED': '필수', 'INPUT': '입력', 'READ': '읽기 전용', 'HIDDEN': '숨김'}
REGISTER = 'REGISTER'
CREATES = {'create': 'INCIDENT', 'req_create': 'SERVICE_REQUEST', 'prb_create': 'PROBLEM', 'chg_create': 'CHANGE', 'rel_create': 'RELEASE', 'kb_create': 'KNOWLEDGE', 'asset_create': 'ASSET', 'cmdb_ci_create': 'CI', 'slm_create': 'SLA_CONTRACT'}


_unattended = ContextVar('registration_without_a_person', default=False)


@contextmanager
def unattended():
    """A record a channel registers by itself: what is missing is asked when it is received."""
    token = _unattended.set(True)
    try: yield
    finally: _unattended.reset(token)


def validate(organization, key, raw):
    """Normalized rules of one node."""
    from .objects import attributes
    if not isinstance(raw, dict): s.fail('INVALID_STAGE_FIELD', '단계별 입력 항목 설정을 확인하십시오.')
    known = {a.key: a for a in attributes(organization, key)}
    for name, value in raw.items():
        if value not in RULES: s.fail('INVALID_STAGE_FIELD', f'{name}: 필수·입력·읽기 전용·숨김 중에서 고르십시오.')
        if name not in known: s.fail('INVALID_STAGE_FIELD', f'사용 중인 속성이 아닙니다: {name}. 폼 디자이너의 속성을 확인하십시오.')
        if value in ('REQUIRED', 'INPUT') and 'formula' in known[name].options: s.fail('INVALID_STAGE_FIELD', f'{known[name].label}: 계산 속성은 입력할 수 없습니다.')
    return dict(raw)


def rules(source, key):
    """stage code -> {attribute: rule}, for a new record (organization) or for this record. A status inside a stage
    (assigned, on hold) follows the stage."""
    from .stage_actions import SPEC, _organization, workflow
    return _rules(_organization(source), key, workflow(source, key)) if key in SPEC else {}


@read_cached('stage_fields')
def _rules(organization, key, version):
    from .stage_actions import untouched
    if not version or untouched(version): return {}
    from .objects import attributes
    from .service_desk import STAGES
    active, found = {a.key for a in attributes(organization, key)}, {}
    code_of = {st: code for code, _, statuses in STAGES[key] for st in statuses[:1]}
    for node in version.graph['nodes']:
        code = REGISTER if node['type'] == 'START' else code_of.get(node.get('status'))
        if code and node.get('fields'): found[code] = {k: v for k, v in node['fields'].items() if k in active}
    return found


def stage_code(key, status):
    from .service_desk import STAGES, stage_index
    at = stage_index(key, status)
    return REGISTER if at is None else STAGES[key][at][0]


def of(key, obj):
    from .service_desk import STAGES, complete, stage_index
    found, at = rules(obj, key).get(stage_code(key, obj.status), {}), stage_index(key, obj.status)
    if at is not None and complete(key, obj.status) and STAGES[key][at][2][0] != obj.status:  # the stage is over: what it asked for is read-only
        return {k: 'READ' if v in ('REQUIRED', 'INPUT') else v for k, v in found.items()}
    return found


def hidden(key, obj): return {k for k, v in of(key, obj).items() if v == 'HIDDEN'}
def locked(key, obj): return {k for k, v in of(key, obj).items() if v in ('READ', 'HIDDEN')}


def inputs(person, key, stage, obj=None):
    """Dialog fields of the attributes a stage asks for."""
    from .contacts import shown
    from .lookups import person_field
    from .objects import attribute_field, attributes, domain_options, extension
    asked = rules(obj or person.organization, key).get(stage, {})
    if not asked: return []
    row = extension(person.organization, key, obj.id) if obj else None
    values, out = (shown(person, obj, row.values) if row else {}), []
    for a in attributes(person.organization, key):
        rule = asked.get(a.key)
        if rule not in ('REQUIRED', 'INPUT'): continue
        field = attribute_field(a)
        out.append(dict(field, ext=True, bag='fields', required=rule == 'REQUIRED', choices=_choices(field, person, domain_options), value=_shown(values.get(a.key, field.get('default')))))
        if field['type'] == 'person': out[-1].update(person_field(person, out[-1]['value']))
    return out


def _shown(value): return '' if value is None else value


def _choices(field, person, domain_options):
    found = domain_options(field, person.organization, person)
    if found is None and field['type'] == 'choice': return [dict(code=o, label=o) for o in field.get('options') or []]
    return found


def asks(key, action):
    """Whether an action completes a stage and so asks for its fields."""
    from .stage_actions import SETTINGS
    for given in SETTINGS.get(key, {}).values():
        actions = given.get('button', ((),))[0]
        if action in ((actions,) if isinstance(actions, str) else actions): return True
    return action in ('SCHEDULE', 'RESUBMIT')


def take(p, operation, data):
    """Splits the stage fields off the business command."""
    from .stage_actions import SPEC
    from .statemachine import COMMANDS
    key = CREATES.get(operation) or COMMANDS.get(operation, ('',))[0]
    if not isinstance(data, dict) or 'fields' not in data or key not in SPEC: return data, None
    data = dict(data)
    given = data.pop('fields')
    if not isinstance(given, dict): s.fail('INVALID_VALUES', '단계 입력 항목을 확인하십시오.')
    return data, given


def save(p, operation, data, ident, given, request_id):
    """Stores the fields of a dialog with the attribute rules; the command that follows sees them."""
    from .objects import store, system_get
    from .statemachine import COMMANDS
    key, name, _ = COMMANDS[operation]
    obj = system_get(p.organization, key, ident)
    if given and not asks(key, data.get(name)): s.fail('INVALID_VALUES', '이 동작에서는 단계 입력 항목을 보내지 않습니다.')
    asked = {k for k, v in of(key, obj).items() if v in ('REQUIRED', 'INPUT')}
    if set(given) - asked: s.fail('INVALID_VALUES', '이 단계에서 입력하는 항목만 보내십시오.')
    if given: store(p, key, obj, given, source='STAGE', request_id=request_id)


def missing(key, obj, stage, given=None):
    """Names the required attributes of a stage without a value, or ''; `given` are answers that are not stored yet."""
    asked = [k for k, v in rules(obj, key).get(stage, {}).items() if v == 'REQUIRED']
    if not asked: return ''
    from .objects import attributes, extension
    row = extension(obj.organization, key, obj.id)
    values = {**(row.values if row else {}), **(given or {})}
    names = [a.label for a in attributes(obj.organization, key) if a.key in asked and values.get(a.key) in (None, '')]
    return ', '.join(names) + ' 항목을 입력하십시오.' if names else ''


def check(key, obj, stage):
    """The required attributes of a stage have a value."""
    if stage == 'CONFIRM':  # closed without an answer: there is nobody to ask
        from .catalog import survey_data
        if (survey_data(obj) or {}).get('rating') is None: return
    message = missing(key, obj, stage)
    if message: s.fail('REQUIRED_FIELD', message)


def created(p, operation, ident, given, request_id):
    """After a registration through a screen or API: the fields of the 등록 stage."""
    key = CREATES[operation]
    if REGISTER not in rules(p.organization, key):
        if given: s.fail('INVALID_VALUES', '등록 단계에서 입력하는 항목이 아닙니다.')
        return
    from .objects import store, system_get
    obj = system_get(p.organization, key, ident)
    asked = {k for k, v in rules(p.organization, key)[REGISTER].items() if v in ('REQUIRED', 'INPUT')}
    if set(given or {}) - asked: s.fail('INVALID_VALUES', '등록 단계에서 입력하는 항목만 보내십시오.')
    if given: store(p, key, obj, given, source='STAGE', request_id=request_id)
    if not _unattended.get(): check(key, obj, REGISTER)


def carry(p, source_key, source, key, obj, request_id):
    """A transferred record takes over the attributes both processes ask for at registration (e.g. 대상 서비스)."""
    from .objects import attributes, extension, store
    row = extension(p.organization, source_key, source.id)
    if not row: return
    kinds = {a.key: (a.type, a.options.get('domain'), a.options.get('code_group_id')) for a in attributes(p.organization, source_key)}
    asked = {k for k, v in rules(p.organization, key).get(REGISTER, {}).items() if v in ('REQUIRED', 'INPUT')}
    same = {a.key: row.values[a.key] for a in attributes(p.organization, key) if a.key in asked and row.values.get(a.key) not in (None, '')
            and kinds.get(a.key) == (a.type, a.options.get('domain'), a.options.get('code_group_id'))}
    if same: store(p, key, obj, same, source='TRANSFER', request_id=request_id)
