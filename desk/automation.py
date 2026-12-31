"""Communication templates, actions/action groups and escalations (Maximo-style automation, no code).

- CommTemplate: subject/body with {{attribute}} placeholders replaced by plain text values only, and
  recipient rules. Sending creates in-app TEMPLATE notifications; outbound e-mail/messenger delivery
  reuses the notification channels, retries and privacy rules (shared rooms get no subject/body).
- ActionDefinition: SET_ATTRIBUTE (extension attributes only), NOTIFY, START_WORKFLOW, GROUP.
- Escalation: object + condition + schedule + escalation points (elapsed attribute, minutes, repeat,
  point condition, actions, template). EscalationLog's unique key makes each firing happen once.
Escalations run in the platform worker as the person who last saved them (their account must stay active).
"""
import re
import uuid
from datetime import date, datetime, timedelta
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from . import services as s

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
PLACEHOLDER = re.compile(r'\{\{\s*([a-z][a-z0-9_]{0,39}(?:\.[a-z][a-z0-9_]{0,39})?)\s*\}\}')
SPECIAL = {'object_label', 'object_url'}
ACTION_KINDS = ('SET_ATTRIBUTE', 'NOTIFY', 'START_WORKFLOW', 'CHANGE_STATUS', 'GROUP')
MAX_OBJECTS_PER_RUN = 2000


def _code(data):
    value = data.get('code')
    if not isinstance(value, str) or not CODE.fullmatch(value): s.fail('INVALID_CODE', '코드는 대문자 영문·숫자·밑줄입니다.')
    return value


def _version(row, data):
    expected = data.get('expected_version')
    s.current(expected, row, '구성이 변경되었습니다. 다시 확인하십시오.')


def _object_key(actor, data, row):
    from .objects import spec
    key = data.get('object_key') or ''
    if not key: s.fail('INVALID_OBJECT', '대상 업무 객체를 선택하십시오.')
    spec(key, actor.organization)
    if row and row.object_key != key: s.fail('IMMUTABLE_OBJECT', '대상 객체는 변경할 수 없습니다.')
    return key


# ---- communication templates ----

def validate_recipients(actor, key, raw):
    from .process_engine import selector
    from .objects import spec, fields
    if not isinstance(raw, list) or not 1 <= len(raw) <= 20: s.fail('INVALID_RECIPIENTS', '수신자 규칙은 1~20개입니다.')
    result = []
    for item in raw:
        if not isinstance(item, dict): s.fail('INVALID_RECIPIENTS', '수신자 규칙을 확인하십시오.')
        kind = item.get('kind')
        if kind == 'OBJECT_ROLE':
            s.check_fields(item, ['kind', 'role'], ['kind', 'role'])
            if item['role'] not in spec(key)['people']: s.fail('INVALID_RECIPIENTS', '이 객체에서 지원하는 관계(요청자·담당자 등)를 선택하십시오.')
            result.append(dict(kind=kind, role=item['role']))
        elif kind == 'ATTRIBUTE':
            s.check_fields(item, ['kind', 'key'], ['kind', 'key'])
            if not any(f['key'] == item['key'] and f['type'] == 'person' for f in fields(actor.organization, key)): s.fail('INVALID_RECIPIENTS', '사용자 자료형 속성을 선택하십시오.')
            result.append(dict(kind=kind, key=item['key']))
        else:
            result.append(selector(actor, item))
    return result


def validate_template(actor, data, row):
    from .objects import fields
    key = _object_key(actor, data, row)
    known = {f['key'] for f in fields(actor.organization, key, relations=True)} | SPECIAL
    subject = s.text(data, 'subject', 200); body = s.text(data, 'body', 4000)
    unknown = sorted({m for m in PLACEHOLDER.findall(subject + '\n' + body) if m not in known})
    if unknown: s.fail('INVALID_PLACEHOLDER', '알 수 없는 치환 항목: ' + ', '.join(unknown))
    return key, subject, body, validate_recipients(actor, key, data.get('recipients'))


def _display(organization, field_types, key, value):
    from .models import Person
    if value is None or value == '': return '-'
    if field_types.get(key) == 'person':
        person = Person.objects.filter(organization=organization, id=value).first() if re.fullmatch(r'[0-9a-f-]{36}', str(value)) else None
        return person.display_name if person else '-'
    if isinstance(value, bool): return '예' if value else '아니오'
    return str(value)[:500]


def render(template, organization, key, obj, hidden=(), reader=None):
    """Subject, body and link. hidden: attribute keys the reader may not see; they render as empty.
    Relationship placeholders ({{contract.amount}}) follow the reader's view of the related object."""
    from .objects import values, fields, spec
    from .object_lists import relation_values
    data = {k: v for k, v in values(organization, key, obj).items() if k not in hidden}
    data.update(relation_values(organization, key, obj, reader))
    types = {f['key']: f['type'] for f in fields(organization, key, relations=True)}
    data.update(object_label=spec(key)['label'], object_url=spec(key)['url'](obj))
    sub = lambda text: PLACEHOLDER.sub(lambda m: data[m.group(1)] if m.group(1) in SPECIAL else _display(organization, types, m.group(1), data.get(m.group(1))), text)
    return sub(template.subject), sub(template.body), data['object_url']


def recipients(actor, template, key, obj):
    from .models import Person
    from .process_engine import recipients as selector_people
    from .objects import values, spec
    ids = set()
    current = None
    for rule in template.recipients:
        if rule['kind'] == 'OBJECT_ROLE':
            value = obj
            for part in spec(key)['people'][rule['role']].split('__'): value = getattr(value, part, None) if value is not None else None
            if value: ids.add(value)
        elif rule['kind'] == 'ATTRIBUTE':
            current = current or values(actor.organization, key, obj)
            if current.get(rule['key']): ids.add(current[rule['key']])
        else:
            ids.update(selector_people(actor, rule))
    return list(Person.objects.filter(organization=actor.organization, active=True, user__is_active=True, id__in=[str(i) for i in ids]))


def send(actor, template, key, obj, extra_people=()):
    """Create one TEMPLATE notification per recipient; channels deliver them from the worker."""
    from .contacts import shown
    from .models import Notification, Ticket
    from .objects import hidden_keys
    people = {p.id: p for p in recipients(actor, template, key, obj)}
    for person in extra_people: people.setdefault(person.id, person)
    dispatch = uuid.uuid4().hex
    ticket = obj if isinstance(obj, Ticket) else None
    rendered = {}  # one rendering per set of restricted attributes, so prices never reach readers who may not see them
    uses_relations = any('.' in m for m in PLACEHOLDER.findall(template.subject + template.body))
    created = []
    from . import tenancy
    for person in tenancy.handlers(people.values(), obj):
        hidden = frozenset(hidden_keys(person, key, obj))
        if uses_relations: subject, body, link = render(template, actor.organization, key, obj, hidden, person)
        else:
            if hidden not in rendered: rendered[hidden] = render(template, actor.organization, key, obj, hidden)
            subject, body, link = rendered[hidden]
        subject, body = shown(person, obj, [subject, body])
        created.append(Notification.objects.create(organization=actor.organization, recipient=person, ticket=ticket, kind='TEMPLATE', template=template,
                                                   subject=subject, body=body, link=link, object_key=key, object_id=obj.id, dispatch_key=dispatch))
    s.record(actor, obj, 'COMMUNICATION_SENT', uuid.uuid4(), after={'template': template.code, 'object_key': key, 'recipients': len(created)})
    return created


# ---- actions ----

def validate_dialog(actor, raw, invocable):
    """Dialog designer: input fields shown before an invocable action runs (same rules as screen fields)."""
    from .process_engine import fields_validate
    if raw in (None, []): return []
    if not invocable: s.fail('INVALID_ACTION', '대화상자는 화면에서 실행하는 액션에만 둘 수 있습니다.')
    if not isinstance(raw, list) or len(raw) > 10: s.fail('INVALID_ACTION', '대화상자 항목은 최대 10개입니다.')
    return fields_validate(raw, actor)


def validate_action(actor, data, row):
    from .models import ActionDefinition, CommTemplate
    from .objects import attributes, validate_value, attribute_field
    from .object_actions import validate_inputs
    key = _object_key(actor, data, row)
    kind = data.get('kind')
    if kind not in ACTION_KINDS: s.fail('INVALID_ACTION', '지원하는 액션 유형을 선택하십시오.')
    if row and row.kind != kind: s.fail('IMMUTABLE_ACTION', '액션 유형은 변경할 수 없습니다.')
    params = data.get('params', {})
    if not isinstance(params, dict): s.fail('INVALID_ACTION', '액션 설정을 확인하십시오.')
    invocable = data.get('invocable', False)
    if type(invocable) is not bool: s.fail('INVALID_ACTION', '화면 실행 여부를 확인하십시오.')
    dialog = validate_dialog(actor, data.get('dialog'), invocable)
    dialog_types = {f['key']: f['type'] for f in dialog}
    if kind == 'SET_ATTRIBUTE':
        s.check_fields(params, ['attribute', 'value'], ['attribute', 'value'])
        target = next((a for a in attributes(actor.organization, key) if a.key == params['attribute']), None)
        if not target: s.fail('INVALID_ACTION', '대상 객체의 사용 중인 확장 속성을 선택하십시오.')
        value = params['value']
        if isinstance(value, dict):
            s.check_fields(value, ['dialog'], ['dialog'])
            if dialog_types.get(value['dialog']) != target.type: s.fail('INVALID_ACTION', '같은 자료형의 대화상자 항목을 연결하십시오.')
            return key, kind, dict(attribute=target.key, value={'dialog': value['dialog']}), invocable, dialog
        return key, kind, dict(attribute=target.key, value=validate_value(actor.organization, dict(attribute_field(target), required=False), value, actor)), invocable, dialog
    if kind == 'NOTIFY':
        s.check_fields(params, ['template'], ['template'])
        if not CommTemplate.objects.filter(organization=actor.organization, code=params['template'], object_key=key, active=True).exists(): s.fail('INVALID_ACTION', '같은 객체의 사용 중인 커뮤니케이션 템플릿을 선택하십시오.')
        return key, kind, dict(template=params['template']), invocable, dialog
    if kind == 'START_WORKFLOW':
        s.check_fields(params, [])
        return key, kind, {}, invocable, dialog
    if kind == 'CHANGE_STATUS':
        s.check_fields(params, ['action', 'inputs'], ['action'])
        from .objects import is_custom
        if is_custom(key):  # custom objects run their configured transitions (K3, ADR-045); they take no inputs
            from .models import MetaStatusTransition
            if params.get('inputs') or not MetaStatusTransition.objects.filter(organization=actor.organization, object__key=key, action=params['action'], system=False).exists():
                s.fail('INVALID_ACTION', '이 사용자 객체에 정의된 상태 전이를 선택하십시오(입력 없음).')
            return key, kind, dict(action=params['action'], inputs={}), invocable, dialog
        inputs = validate_inputs(key, params['action'], params.get('inputs', {}))
        for value in inputs.values():
            if isinstance(value, dict) and value['dialog'] not in dialog_types: s.fail('INVALID_ACTION', '대화상자에 있는 항목만 연결하십시오.')
        return key, kind, dict(action=params['action'], inputs=inputs), invocable, dialog
    s.check_fields(params, ['actions'], ['actions'])
    members = params['actions']
    if not isinstance(members, list) or not 1 <= len(members) <= 20 or len(set(members)) != len(members): s.fail('INVALID_ACTION', '그룹에는 중복 없이 1~20개의 액션이 필요합니다.')
    found = {a.code: a for a in ActionDefinition.objects.filter(organization=actor.organization, code__in=members, active=True)}
    if set(found) != set(members) or any(a.kind == 'GROUP' or a.object_key != key for a in found.values()):
        s.fail('INVALID_ACTION', '같은 객체의 사용 중인 단일 액션만 그룹에 넣을 수 있습니다.')
    return key, kind, dict(actions=members), invocable, dialog


def execute(actor, action, key, obj, source='ESCALATION', dialog=None, request_id=None):
    """Run one action (or group, in order) against one object. Failures raise BusinessError to roll back.
    dialog: values entered in the invoking action's dialog (members of a group share them)."""
    from .models import ActionDefinition, CommTemplate, ObjectProcessBinding
    from .objects import store, active_run, start_workflow
    if action.object_key != key: s.fail('OBJECT_MISMATCH', '액션 대상 객체가 다릅니다.')
    if action.kind == 'GROUP':
        members = {a.code: a for a in ActionDefinition.objects.filter(organization=actor.organization, code__in=action.params['actions'], active=True)}
        for code in action.params['actions']:
            if code in members: execute(actor, members[code], key, obj, source, dialog, request_id)
        return
    if action.kind == 'SET_ATTRIBUTE':
        value = action.params['value']
        if isinstance(value, dict): value = (dialog or {}).get(value['dialog'])
        store(actor, key, obj, {action.params['attribute']: value}, source=source)
    elif action.kind == 'CHANGE_STATUS':
        from .object_actions import change_status, resolve_inputs
        change_status(actor, key, obj, action.params['action'], resolve_inputs(action.params.get('inputs', {}), dialog), request_id)
    elif action.kind == 'NOTIFY':
        template = CommTemplate.objects.filter(organization=actor.organization, code=action.params['template'], active=True).first()
        if template: send(actor, template, key, obj)
    elif action.kind == 'START_WORKFLOW':
        binding = ObjectProcessBinding.objects.filter(organization=actor.organization, object_key=key, active=True).first()
        if binding and not active_run(actor.organization, key, obj.id): start_workflow(actor, key, obj, binding)


# ---- escalations ----

def validate_escalation(actor, data, row):
    from .models import ActionDefinition, CommTemplate
    from .objects import fields
    from .conditions import validate as validate_condition
    key = _object_key(actor, data, row)
    object_fields = fields(actor.organization, key, relations=True)
    condition = data.get('condition')
    normalized = validate_condition(condition, object_fields, actor) if condition else None
    interval = data.get('interval_minutes')
    if type(interval) is not int or not 5 <= interval <= 10080: s.fail('INVALID_ESCALATION', '실행 주기는 5분~7일입니다.')
    points = data.get('points')
    if not isinstance(points, list) or not 1 <= len(points) <= 10: s.fail('INVALID_ESCALATION', '에스컬레이션 지점은 1~10개입니다.')
    elapsed_fields = {f['key'] for f in object_fields if f['type'] in ('datetime', 'date')}
    result = []; keys = set()
    for point in points:
        if not isinstance(point, dict): s.fail('INVALID_ESCALATION', '에스컬레이션 지점을 확인하십시오.')
        s.check_fields(point, ['key', 'elapsed_attribute', 'elapsed_minutes', 'repeat_minutes', 'condition', 'actions', 'template'], ['key', 'elapsed_attribute', 'elapsed_minutes'])
        name = point['key']
        if not isinstance(name, str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,39}', name) or name in keys: s.fail('INVALID_ESCALATION', '지점 키는 중복 없는 영문 소문자입니다.')
        keys.add(name)
        if point['elapsed_attribute'] not in elapsed_fields: s.fail('INVALID_ESCALATION', '경과 기준은 날짜·시각 속성이어야 합니다.')
        minutes = point['elapsed_minutes']
        if type(minutes) is not int or not -525600 <= minutes <= 525600: s.fail('INVALID_ESCALATION', '경과 분은 ±1년 이내 정수입니다(음수는 기준 시각 이전).')
        repeat = point.get('repeat_minutes', 0)
        if type(repeat) is not int or not (repeat == 0 or 5 <= repeat <= 43200): s.fail('INVALID_ESCALATION', '반복 간격은 0(반복 없음) 또는 5분~30일입니다.')
        actions = point.get('actions', [])
        if not isinstance(actions, list) or len(actions) > 10 or len(set(actions)) != len(actions): s.fail('INVALID_ESCALATION', '지점 액션은 최대 10개입니다.')
        if ActionDefinition.objects.filter(organization=actor.organization, code__in=actions, object_key=key, active=True).count() != len(actions): s.fail('INVALID_ESCALATION', '같은 객체의 사용 중인 액션만 선택하십시오.')
        template = point.get('template') or ''
        if template and not CommTemplate.objects.filter(organization=actor.organization, code=template, object_key=key, active=True).exists(): s.fail('INVALID_ESCALATION', '같은 객체의 사용 중인 템플릿을 선택하십시오.')
        if not actions and not template: s.fail('INVALID_ESCALATION', '지점마다 액션 또는 템플릿이 하나 이상 필요합니다.')
        item = dict(key=name, elapsed_attribute=point['elapsed_attribute'], elapsed_minutes=minutes, repeat_minutes=repeat, actions=actions, template=template)
        if point.get('condition'): item['condition'] = validate_condition(point['condition'], object_fields, actor)
        result.append(item)
    return key, dict(condition=normalized, points=result), interval


def _moment(value):
    if not value: return None
    try:
        if 'T' in str(value):
            parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
            return parsed if parsed.tzinfo else None
        day = date.fromisoformat(str(value))
        return timezone.make_aware(datetime(day.year, day.month, day.day))
    except ValueError:
        return None


def process(escalation, now=None, actor=None):
    """Evaluate one escalation once. Returns the number of point firings."""
    from .models import ActionDefinition, CommTemplate, EscalationLog
    from .objects import queryset, values, fields
    from .conditions import evaluate
    now = now or timezone.now()
    actor = actor or escalation.updated_by
    if not (actor.active and actor.user.is_active and actor.organization.active):
        escalation.last_error = 'RUN_AS_INACTIVE'; escalation.save(update_fields=['last_error']); return 0
    key = escalation.object_key
    object_fields = fields(escalation.organization, key, relations=True)
    definition = escalation.definition
    actions = {a.code: a for a in ActionDefinition.objects.filter(organization=escalation.organization, object_key=key, active=True)}
    templates = {t.code: t for t in CommTemplate.objects.filter(organization=escalation.organization, object_key=key, active=True)}
    fired = 0; errors = []
    # Walk the whole population in (created_at, id) order across runs; scan_cursor marks where the last batch stopped.
    rows = queryset(escalation.organization, key).order_by('created_at', 'id')
    cursor = escalation.scan_cursor or {}
    if cursor.get('created_at') and cursor.get('id'):
        moment = _moment(cursor['created_at'])
        if moment: rows = rows.filter(Q(created_at__gt=moment) | Q(created_at=moment, id__gt=cursor['id']))
    from .metadata import prop
    limit = min(MAX_OBJECTS_PER_RUN, prop(escalation.organization, 'escalation.batch_size'))
    batch = list(rows[:limit])
    more = len(batch) == limit
    for obj in batch:
        data = values(escalation.organization, key, obj, relations=True)
        if definition.get('condition') and not evaluate(definition['condition'], data, object_fields): continue
        for point in definition['points']:
            base = _moment(data.get(point['elapsed_attribute']))
            if not base or now < base + timedelta(minutes=point['elapsed_minutes']): continue
            if point.get('condition') and not evaluate(point['condition'], data, object_fields): continue
            logs = EscalationLog.objects.filter(escalation=escalation, point_key=point['key'], object_id=obj.id)
            last = logs.order_by('-sequence').first()
            if last and (not point['repeat_minutes'] or now < last.fired_at + timedelta(minutes=point['repeat_minutes'])): continue
            sequence = last.sequence + 1 if last else 0
            try:
                with transaction.atomic():
                    EscalationLog.objects.create(organization=escalation.organization, escalation=escalation, point_key=point['key'], object_id=obj.id, sequence=sequence, fired_at=now)
                    for code in point['actions']:
                        if code in actions: execute(actor, actions[code], key, obj)
                    if point['template'] and point['template'] in templates: send(actor, templates[point['template']], key, obj)
                fired += 1
            except s.BusinessError as exc:
                errors.append(exc.code)
    escalation.last_run_at = now
    # A full batch means objects remain: continue on the next worker cycle instead of waiting a whole interval.
    escalation.next_run_at = now if more else now + timedelta(minutes=escalation.interval_minutes)
    escalation.scan_cursor = dict(created_at=batch[-1].created_at.isoformat(), id=str(batch[-1].id)) if more else {}
    escalation.last_error = ','.join(sorted(set(errors)))[:200]
    escalation.save(update_fields=['last_run_at', 'next_run_at', 'last_error', 'scan_cursor'])
    return fired


def run_due(now=None, limit=20):
    """Worker entry point: escalations whose schedule is due."""
    from django.db.models import Q
    from .models import Escalation, Organization
    now = now or timezone.now()
    ids = list(Escalation.objects.filter(active=True).filter(Q(next_run_at__isnull=True) | Q(next_run_at__lte=now)).order_by('next_run_at').values_list('id', flat=True)[:limit])
    total = 0
    for ident in ids:
        with transaction.atomic():
            item = Escalation.objects.select_related('organization', 'updated_by__user').get(id=ident)
            Organization.objects.select_for_update().get(pk=item.organization_id)
            item = Escalation.objects.select_for_update().get(id=ident)
            if not item.active or (item.next_run_at and item.next_run_at > now): continue
            total += process(item, now)
    return total


# ---- commands (auto_*) ----

def authorize(actor, operation, target):
    from .permissions import require
    if operation not in ('auto_template', 'auto_action', 'auto_escalation', 'auto_run'): s.fail('INVALID_OPERATION', '지원하지 않는 자동화 작업입니다.')
    require(actor, 'config.manage')


def mutate(actor, operation, data, request_id, target):
    from .models import CommTemplate, ActionDefinition, Escalation
    if operation == 'auto_run':
        s.check_fields(data, ['reason'], ['reason'])
        row = Escalation.objects.select_for_update().filter(organization=actor.organization, code=target).first()
        if not row: s.fail('NOT_FOUND', '에스컬레이션을 찾을 수 없습니다.', 404)
        fired = process(row, actor=row.updated_by)
        s.record(actor, row, 'ESCALATION_RUN', request_id, after={'fired': fired, 'reason': s.text(data, 'reason', 500)})
        return {'id': str(row.id), 'code': row.code, 'fired': fired, 'error': row.last_error}, 200
    common = ['code', 'name', 'object_key', 'active', 'expected_version', 'reason']
    model = {'auto_template': CommTemplate, 'auto_action': ActionDefinition, 'auto_escalation': Escalation}[operation]
    extra = {'auto_template': ['subject', 'body', 'recipients'], 'auto_action': ['kind', 'params', 'invocable', 'dialog'], 'auto_escalation': ['condition', 'interval_minutes', 'points']}[operation]
    s.check_fields(data, common + extra, common)
    code = _code(data)
    row = model.objects.select_for_update().filter(organization=actor.organization, code=code).first()
    _version(row, data)
    if type(data['active']) is not bool: s.fail('INVALID_FIELD', '사용 여부를 확인하십시오.')
    reason = s.text(data, 'reason', 500)
    if operation == 'auto_template':
        key, subject, body, rules = validate_template(actor, data, row)
        row = row or CommTemplate(organization=actor.organization, code=code, object_key=key, row_version=0, updated_by=actor)
        row.subject = subject; row.body = body; row.recipients = rules
        after = dict(subject=subject, recipients=rules)
    elif operation == 'auto_action':
        key, kind, params, invocable, dialog = validate_action(actor, data, row)
        row = row or ActionDefinition(organization=actor.organization, code=code, object_key=key, kind=kind, row_version=0, updated_by=actor)
        row.params = params; row.invocable = invocable; row.dialog = dialog
        after = dict(kind=kind, params=params, invocable=invocable, dialog=[f['key'] for f in dialog])
    else:
        key, definition, interval = validate_escalation(actor, data, row)
        row = row or Escalation(organization=actor.organization, code=code, object_key=key, row_version=0, updated_by=actor)
        row.definition = definition; row.interval_minutes = interval
        if data['active'] and not row.active: row.next_run_at = None
        after = dict(definition=definition, interval_minutes=interval)
    row.name = s.text(data, 'name', 200); row.active = data['active']; row.updated_by = actor; row.row_version += 1; row.save()
    s.record(actor, row, operation.upper() + '_SAVED', request_id, after=dict(after, code=code, object_key=key, active=row.active, reason=reason))
    return {'id': str(row.id), 'code': code, 'version': row.row_version}, 200


# ---- workflow delegation (dlg_*) ----

def delegation_authorize(actor, operation, target):
    if operation not in ('dlg_save', 'dlg_end'): s.fail('INVALID_OPERATION', '지원하지 않는 위임 작업입니다.')
    # everybody may name who stands in for them; delegation_mutate asks for more where it is about somebody else


def _registers_for_others(actor):
    from .permissions import allowed
    return allowed(actor, 'users.manage') or allowed(actor, 'workflow.manage')


def delegation_mutate(actor, operation, data, request_id, target):
    from .models import Delegation, Person
    if operation == 'dlg_end':
        s.check_fields(data, ['reason'], ['reason'])
        row = Delegation.objects.select_for_update().filter(organization=actor.organization, id=s.identifier(target)).first()
        if not row or (row.person_id != actor.id and not _registers_for_others(actor)): s.fail('NOT_FOUND', '위임을 찾을 수 없습니다.', 404)
        row.active = False; row.save(update_fields=['active'])
        if row.person_id != actor.id:
            from .delegations import told_end
            told_end(row, actor)
        s.record(actor, row, 'DELEGATION_ENDED', request_id, after={'reason': s.text(data, 'reason', 500)})
        from .delegations import hand_open_steps
        hand_open_steps(actor.organization)
        return {'id': str(row.id), 'active': False}, 200
    from .delegations import PROCESSES, hand_open_steps, told
    s.check_fields(data, ['person_id', 'delegate_id', 'processes', 'starts_at', 'ends_at', 'reason'], ['starts_at', 'ends_at', 'reason'])
    person = actor
    if data.get('person_id') and str(data['person_id']) != str(actor.id):
        if not _registers_for_others(actor): s.fail('FORBIDDEN', '다른 사용자의 대결은 사용자 관리 권한이 있는 관리자만 등록할 수 있습니다.', 403)
        person = Person.objects.filter(organization=actor.organization, id=s.identifier(data['person_id']), active=True).first()
        if not person: s.fail('NOT_FOUND', '사용자를 찾을 수 없습니다.', 404)
    chosen = data.get('processes') or {}
    if not isinstance(chosen, dict) or set(chosen) - set(PROCESSES): s.fail('INVALID_PROCESS', '프로세스를 확인하십시오.')
    given = {'': data.get('delegate_id'), **chosen}
    given = {key: s.identifier(value) for key, value in given.items() if value}
    if not given: s.fail('REQUIRED_FIELD', '모든 업무의 대결자를 고르거나, 프로세스별 대결자를 한 명 이상 고르십시오.')
    people = {str(x.id): x for x in Person.objects.filter(organization=actor.organization, id__in=given.values(), active=True, user__is_active=True).exclude(id=person.id).select_related('user')}
    if any(str(x) not in people for x in given.values()): s.fail('INVALID_DELEGATE', '본인이 아닌 현재 조직의 활성 사용자를 대결자로 지정하십시오.')
    if not data['starts_at'] or not data['ends_at']: s.fail('REQUIRED_FIELD', '시작과 종료를 입력하십시오.')
    try:
        starts = datetime.fromisoformat(str(data['starts_at']).replace('Z', '+00:00')); ends = datetime.fromisoformat(str(data['ends_at']).replace('Z', '+00:00'))
    except ValueError:
        s.fail('INVALID_PERIOD', '위임 기간은 ISO 8601 시각으로 입력하십시오.')
    if timezone.is_naive(starts): starts = timezone.make_aware(starts)
    if timezone.is_naive(ends): ends = timezone.make_aware(ends)
    from .policies import value
    longest = value(actor.organization, 'delegation', 'days')
    if ends <= starts or ends - starts > timedelta(days=longest) or ends <= timezone.now(): s.fail('INVALID_PERIOD', f'위임 기간은 미래를 포함하는 {longest}일 이내여야 합니다.')
    reason, rows = s.text(data, 'reason', 500), []
    # one delegate at a time for the same scope: an overlap is refused, so that nobody is left standing in by mistake
    held = Delegation.objects.select_for_update().filter(organization=actor.organization, person=person, process__in=given, active=True, starts_at__lt=ends, ends_at__gt=max(starts, timezone.now())).first()
    if held: s.fail('OVERLAPPING_DELEGATION', f'{PROCESSES.get(held.process, "모든 업무")}의 대결이 이 기간에 이미 있습니다. 먼저 그 대결을 종료하십시오.', 409)
    for process, ident in given.items():
        row = Delegation.objects.create(organization=actor.organization, person=person, delegate=people[str(ident)], process=process, starts_at=starts, ends_at=ends, reason=reason, created_by=actor)
        s.record(actor, row, 'DELEGATION_CREATED', request_id, after={'person_id': str(person.id), 'delegate_id': str(ident), 'process': process, 'starts_at': starts.isoformat(), 'ends_at': ends.isoformat()})
        rows.append(row)
    told(rows)
    hand_open_steps(actor.organization)
    return {'id': str(rows[0].id), 'version': 1, 'ids': [str(x.id) for x in rows]}, 201
