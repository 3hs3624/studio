"""Operating policies: the values operators change without a deployment, kept as versions (ADR-071).

A policy is a small set of values (periods, limits, switches) registered in POLICIES. Each change is a PolicyValue:

  DRAFT      written, nothing has changed yet
  REVIEW     waiting for a policy approver who is not the author
  APPROVED   waiting for its start time (reserved)
  APPLIED    in force; one per policy
  PAST       was in force before; kept for good
  REJECTED / CANCELLED / FAILED   never came into force

Two kinds of control: NOW is applied by the operator, REVIEW needs the approval of another person. Rules that must not be
opened at all are listed in policy_rules.FIXED and only shown.

Which value applies. A policy whose effect is "at once" uses the version in force. The others look up the version that
was in force when the record entered the stage the policy is about (`at`), so shortening a period never closes a record
that is already waiting. Without any version the value is the one of the workflow stage setting (stage_actions), of the
published SLA policy, or the default here: installing this feature changes nothing by itself.

A customer (고객사, ADR-081) can set its own value. Everything it did not set follows the common value, and a version
without values says "follow the common value again". On the screens a value belongs to the customer that is chosen at the
top of the page, or is the common one when none is chosen.

Reading goes through value(); stage settings are overlaid in stage_actions.profile(). Values are read from the database
on every request (memoized within a GET), so every server uses a new version at once.
"""
import uuid
from datetime import timedelta

from django.db import transaction
from django.utils import timezone

from . import services as s, tenancy
from .access_cache import read_cached
from .models import Notification, Organization, PolicyValue, Tenant
from .policy_rules import FIXED, POLICIES, PROCESS_POLICIES

LABELS = {'DRAFT': '초안', 'REVIEW': '승인 대기', 'APPROVED': '적용 예약', 'APPLIED': '적용', 'PAST': '지난 값',
          'REJECTED': '승인 반려', 'CANCELLED': '취소', 'FAILED': '적용 실패'}
CONTROLS = {'NOW': '바로 적용', 'REVIEW': '승인 뒤 적용', 'LAUNCH': '시작 전 확정', 'FIXED': '고정 원칙'}
CHANGEABLE = {'NOW': '언제든 변경', 'REVIEW': '언제든 변경', 'LAUNCH': '첫 건 이후 변경 불가', 'FIXED': '변경 불가(고정 원칙)'}
OPEN = ('DRAFT', 'REVIEW', 'APPROVED')
MAX_AHEAD = timedelta(days=366)


# ---------------------------------------------------------------- reading

@read_cached('policy_versions')
def _versions(organization, tenant_id=None):
    """key -> [(applied_at, values)] of the common values or of one customer, the newest first."""
    out = {}
    for key, at, values in PolicyValue._base_manager.filter(organization=organization, tenant_id=tenant_id, status__in=('APPLIED', 'PAST')).order_by('-applied_at', '-version').values_list('key', 'applied_at', 'values'):
        out.setdefault(key, []).append((at, values))
    return out


def _source(source): return source if isinstance(source, Organization) else source.organization


def _tenant(source):
    """The customer whose values apply: of the record or the person, or the one this request is about."""
    if isinstance(source, Tenant): return source.id
    return tenancy.current() if isinstance(source, Organization) else tenancy.of(source)


def _saved(source, key):
    """Values of the version that applies to this record (or to a new one), None when no version does."""
    entered = POLICIES[key].get('at')
    when = entered(source) if entered and not isinstance(source, (Organization, Tenant)) else None
    def version(organization, tenant_id=None): return next((values for at, values in _versions(organization, tenant_id).get(key, ()) if when is None or at <= when), None)
    organization, tenant_id = _source(source), _tenant(source)
    return (version(organization, tenant_id) if tenant_id else None) or version(organization) or (version(organization.common) if organization.common_id else None) or None


def defaults(source, key):
    """The values without any version: the workflow setting of the stage, or the default of the field."""
    definition = POLICIES[key]
    if definition.get('process'):
        from .stage_actions import stage_profile
        if isinstance(source, Tenant): source = source.organization  # a new record; the workflows are common to every customer
        current = stage_profile(source, definition['process'])
        return {name: current.get(name, field['default']) for name, field in definition['fields'].items()}
    found = {name: field['default'] for name, field in definition['fields'].items()}
    return {**found, **definition['earlier'](_source(source))} if 'earlier' in definition else found


def values(source, key):
    out = {**defaults(source, key), **(_saved(source, key) or {})}
    for name, field in POLICIES[key]['fields'].items():
        if field.get('gone'): out[name] = [x for x in out[name] if x not in field['gone']]  # chosen before this choice was taken away
    return out


def value(source, key, name): return values(source, key)[name]


def on(source, key): return value(source, key, 'use') == 'ON'


def overlay(source, process, current):
    """The stage settings of a process with the policy values that apply to this record."""
    for key in PROCESS_POLICIES.get(process, ()):
        saved = _saved(source, key)
        if saved: current.update({name: saved[name] for name in POLICIES[key]['fields'] if name in saved})
    return current


def origin(tenant, key):
    """Where the value of a customer comes from; empty for the common value itself."""
    if not tenant: return ''
    own, common = (next((values for at, values in _versions(tenant.organization, t).get(key, ())), None) for t in (tenant.id, None))
    return '고객사 값' if own else '공통 값' if common else '기본값'


def followers(organization, key):
    """The customers whose value changes with the common one."""
    if not tenancy.several(organization.id) or POLICIES[key].get('shared'): return []
    return [t for t in Tenant.objects.filter(organization=organization, active=True).select_related('organization').order_by('name') if origin(t, key) != '고객사 값']


def _now(owner, key):
    """The values in force for a customer, or the common ones for the organization."""
    return values(owner, key) if isinstance(owner, Tenant) else common(owner, key)


def common(organization, key):
    """The common values, whichever customer is chosen."""
    with tenancy.everything(): return values(organization, key)


def differences(tenant):
    """The policies this customer set for itself, beside the common value."""
    return [dict(key=key, no=d['no'], label=d['label'], own=text_of(key, values(tenant, key)), common=text_of(key, common(tenant.organization, key)))
            for key, d in POLICIES.items() if origin(tenant, key) == '고객사 값']


def target(actor, key=None):
    """The customer whose values the person is looking at; None: the common ones, for those who handle several customers.
    A policy marked `shared` has one value for everybody."""
    if key and POLICIES[key].get('shared'): return None
    chosen = tenancy.current()
    return Tenant.objects.select_related('organization').get(id=chosen) if chosen else None


def show(key, given):
    """The values as the screen writes them."""
    out = []
    for name, field in POLICIES[key]['fields'].items():
        raw = given.get(name)
        if 'choices' in field: text = ', '.join(label for value, label in field['choices'].items() if value in (raw or ())) or '없음'
        elif 'text' in field: text = raw or '없음'
        else: text = field['options'].get(raw, raw) if 'options' in field else field.get('none', '정하지 않음') if raw is None else f"{raw}{field.get('unit', '')}"
        out.append(dict(name=name, label=field['label'], text=str(text), value=raw))
    return out


def text_of(key, given): return '공통 값을 따름' if not given else ' · '.join(f"{x['label']} {x['text']}" for x in show(key, given))


# ---------------------------------------------------------------- checks and impact

def _open_options(field): return {k: v for k, v in field['options'].items() if k not in field.get('apart', ())}


def checked(key, given, exception=None):
    """The complete, valid set of values; a value outside its range is refused, unless an approved 표준 예외 says exactly these."""
    if exception and given == exception.policy_values: return dict(given)
    fields = POLICIES[key]['fields']
    if not isinstance(given, dict) or set(given) != set(fields): s.fail('INVALID_FIELD', '정책 값의 항목을 모두 입력하십시오.')
    out = {}
    for name, field in fields.items():
        raw = given[name]
        if 'choices' in field:  # several of them, kept in the order of the definition
            if not isinstance(raw, list) or any(not isinstance(x, str) or x not in field['choices'] and x not in field.get('gone', ()) for x in raw): s.fail('OUT_OF_RANGE', f"{field['label']}: {', '.join(field['choices'].values())} 중에서 고르십시오.", 422)
            raw = [x for x in field['choices'] if x in raw]
        elif 'text' in field:
            if not isinstance(raw, str) or len(raw.strip()) > field['text']: s.fail('OUT_OF_RANGE', f"{field['label']}: {field['text']}자 안으로 입력하십시오.", 422)
            raw = raw.strip()
        elif 'options' in field:
            if not isinstance(raw, str) or raw not in field['options']: s.fail('OUT_OF_RANGE', f"{field['label']}: {', '.join(_open_options(field).values())} 중에서 고르십시오.", 422)
            if raw in field.get('apart', ()): s.fail('OUT_OF_RANGE', f"{field['label']}: \"{field['options'][raw]}\"은(는) 표준 예외를 승인받아야 쓸 수 있습니다.", 422, dict(standard=POLICIES[key]['no'], exception_allowed=True))
        elif type(raw) is not int or not field['min'] <= raw <= field['max']:
            s.fail('OUT_OF_RANGE', f"{field['label']}: {field['min']}~{field['max']}{field.get('unit', '')} 사이로 입력하십시오.", 422, dict(standard=POLICIES[key]['no'], exception_allowed=type(raw) is int))
        out[name] = raw
    problem = POLICIES[key].get('check', lambda v: None)(out)
    if problem: s.fail('OUT_OF_RANGE', problem, 422)
    return out


# ---------------------------------------------------------------- the standard and its exceptions (ADR-101)

MOST = 100000  # the largest number an exception can give a policy


def outside(key, given):
    """Values an exception can be asked for: complete, of the right kind, and at least one number beyond its range or option set apart."""
    fields, beyond, near = _definition(key)['fields'], [], {}
    if not isinstance(given, dict) or set(given) != set(fields): s.fail('INVALID_FIELD', '정책 값의 항목을 모두 입력하십시오.')
    for name, field in fields.items():
        raw = given[name]
        near[name] = raw
        if raw in field.get('apart', ()):
            beyond.append(name)
            near[name] = next(iter(_open_options(field)))
        if 'min' not in field or type(raw) is not int or field['min'] <= raw <= field['max']: continue
        if not 0 <= raw <= MOST: s.fail('OUT_OF_RANGE', f"{field['label']}: 예외로도 0~{MOST}{field.get('unit', '')} 사이만 쓸 수 있습니다.", 422)
        beyond.append(name)
        near[name] = field['max'] if raw > field['max'] else field['min']
    checked(key, near)  # everything else has to be valid
    if not beyond: s.fail('NOT_EXCEPTION', '고를 수 있는 값입니다. 표준 예외로 신청하지 말고 정책 설정에서 바꾸십시오.', 422)
    return dict(given)


def held(organization, tenant, key): return _now(tenant or organization, key)


def standard_installed(organization):
    from .models import InstalledPackage
    from .standard_process import CODE
    return InstalledPackage.objects.filter(organization=organization, code=CODE).exists()


def standard(key):
    """The values the standard process starts with."""
    from .standard_process import POLICY_VALUES, SETTINGS
    definition = POLICIES[key]
    stages = {name: value for stage in SETTINGS.get(definition.get('process'), {}).values() for name, value in stage.items()}
    return {name: POLICY_VALUES.get(key, {}).get(name, stages.get(name, field['default'])) for name, field in definition['fields'].items()}


def inside(organization, key, before):
    """Where the way back from an exception leads: the standard, or the earlier value when no standard is installed and it still may be chosen."""
    if standard_installed(organization): return standard(key)
    try: return checked(key, before)
    except s.BusinessError: return standard(key)


def exceptional(actor, exception, new, reason, request_id, linked=True, restored=False):
    """Puts the values of an approved exception in force, or takes them back; the approval of the exception was the approval.
    `restored`: what was in force before an exception nobody approved, also when it may no longer be chosen."""
    key, tenant = exception.policy_key, exception.tenant
    mine = PolicyValue.objects.filter(organization=exception.organization, tenant=tenant, key=key)
    waiting = mine.filter(status__in=OPEN).first()
    if waiting: s.fail('POLICY_WAITING', f'정책 설정에 {LABELS[waiting.status]} 중인 값이 있습니다. 끝나거나 취소한 뒤에 하십시오.', 409)
    owner, last = tenant or exception.organization, mine.order_by('-version').values_list('version', flat=True).first() or 0
    row = PolicyValue(organization=exception.organization, tenant=tenant, key=key, version=last + 1, values=new, reason=reason[:500], created_by=actor, status='REVIEW', exception=exception if linked else None)
    row.restored = restored
    with tenancy.everything():
        row.impact = impact(owner, key, new)
        _apply(actor, row, request_id)
    return row


def _exception(row):
    from .standard_exceptions import allows
    return allows(row.organization, row.tenant_id, row.key, row.values) if row.values else None


def _not_expired(organization, tenant, key, new):
    """Past the end date of its exception a value only changes back to the standard."""
    from .standard_exceptions import expired_for, refuse_expired
    found = expired_for(organization, tenant.id if tenant else None, key)
    if found and _now(tenant or organization, key) == found.policy_values and (new or None) != inside(organization, key, found.before_values): refuse_expired(found)


def compared(organization, key, current, exception=None):
    """(label, note) of the column 표준과의 차이; empty without an installed standard and for what every installation chooses."""
    if exception and exception.policy_values == current: return '표준 예외', f'{exception.number} · {exception.expires_on.isoformat()}까지'
    if POLICIES[key].get('environment') or not standard_installed(organization): return '', ''
    return ('표준값', '') if current == standard(key) else ('표준값과 다름', f'표준값: {text_of(key, standard(key))}')


def impact(owner, key, given, now=None):
    """What the new values change: records that use them at once, records that keep the old ones, and the last 30 days.
    `owner` is a customer, or the organization for the common value, which also counts for the customers that follow it."""
    definition, organization = POLICIES[key], _source(owner)
    kept, replay, since = bool(definition.get('at')), definition.get('replay'), (now or timezone.now()) - timedelta(days=30)
    others = [] if isinstance(owner, Tenant) else followers(organization, key)
    if isinstance(owner, Tenant) or tenancy.several(organization.id): scopes = [tenancy.only(t) for t in ([owner] if isinstance(owner, Tenant) else others)]
    else: scopes = [tenancy.everything()]
    count = 0
    for scope in scopes:
        with scope: count += definition['count'](organization)
    with tenancy.only(owner) if isinstance(owner, Tenant) else tenancy.everything(): story = replay(organization, given, since) if replay else ''
    return dict(new=0 if kept else count, kept=count if kept else 0, customers=[t.name for t in others], replay=story)


# ---------------------------------------------------------------- screens

def _name(person): return person.display_name if person else None


def data(row):
    return dict(id=str(row.id), key=row.key, version=row.version, values=row.values, shown=show(row.key, row.values) if row.values else [], text=text_of(row.key, row.values),
                status=row.status, status_label=LABELS[row.status], reason=row.reason, starts_at=_iso(row.starts_at), reverts_to=row.reverts_to.version if row.reverts_to_id else None,
                impact=row.impact, created_by=_name(row.created_by), created_at=_iso(row.created_at), decided_by=_name(row.decided_by), decided_at=_iso(row.decided_at),
                decision_reason=row.decision_reason, applied_at=_iso(row.applied_at), ended_at=_iso(row.ended_at), error=row.error, row_version=row.row_version)


def _iso(at): return at.isoformat() if at else None


def _owner(row): return row.tenant if row.tenant_id else row.organization


def _rows(owner, **where):
    return PolicyValue.objects.filter(organization=_source(owner), tenant=owner if isinstance(owner, Tenant) else None, **where).select_related('created_by', 'decided_by', 'reverts_to').order_by('-version')


def listing(actor):
    organization, tenant = actor.organization, target(actor)
    owner = tenant or organization
    applied = {row.key: row for row in _rows(owner, status='APPLIED')}
    waiting = {row.key: row for row in _rows(owner, status__in=OPEN)}
    from .standard_exceptions import by_policy
    exceptions = {**by_policy(organization), **by_policy(organization, tenant.id)} if tenant else by_policy(organization)
    out = []
    if tenant:  # one value for everybody, whichever customer is chosen
        shared = [key for key, d in POLICIES.items() if d.get('shared')]
        applied.update({row.key: row for row in _rows(organization, status='APPLIED', key__in=shared)})
        waiting.update({row.key: row for row in _rows(organization, status__in=OPEN, key__in=shared)})
    for key, d in POLICIES.items():
        row, now = applied.get(key), _now(organization if d.get('shared') else owner, key)
        found = exceptions.get(key)
        mark, note = compared(organization, key, now, found)
        out.append(dict(standard=mark, standard_note=note, exception_url=f'/console/standard-exceptions/{found.id}' if mark == '표준 예외' else '', key=key, no=d['no'], area=d['area'], label=d['label'], control=d['control'], control_label=CONTROLS[d['control']], effect=d['effect'], changeable=CHANGEABLE[d['control']], url=f'/console/policies/{key}',
                        current=text_of(key, now), range=_range(d), changed_by=_name(row.created_by) if row else None, changed_at=_iso(row.applied_at) if row else None,
                        waiting=LABELS[waiting[key].status] if key in waiting else '', reason='', origin='' if d.get('shared') else origin(tenant, key)))
    from .launch_checks import policy_rows
    out.extend(dict(row, standard='', standard_note='', exception_url='', control='LAUNCH', control_label=CONTROLS['LAUNCH'], changeable=CHANGEABLE['LAUNCH'], waiting='', origin='') for row in policy_rows(organization))
    has_standard = standard_installed(organization)
    for d in FIXED:
        kept = d['kept'](organization) if d.get('kept') else True
        out.append(dict(standard='' if d.get('kept') is None or not has_standard else '표준값' if kept else '표준값과 다름', standard_note='', exception_url='', key='', no=d['no'], area=d['area'], label=d['label'], control='FIXED', control_label=CONTROLS['FIXED'], effect='', changeable=CHANGEABLE['FIXED'], url='', current='지킴' if kept else '워크플로우 설정에서 다르게 정함',
                        range='', changed_by=None, changed_at=None, waiting='', reason=d['reason'], origin=''))
    return out


def _range(definition):
    return definition.get('range') or ' · '.join(' / '.join(_open_options(f).values()) if 'options' in f else f"{f['min']}~{f['max']}{f.get('unit', '')}" for f in definition['fields'].values())


def detail(actor, key):
    definition = _definition(key)
    from .permissions import allowed
    organization, tenant = actor.organization, target(actor, key)
    owner = tenant or organization
    current = _now(owner, key)
    rows = list(_rows(owner, key=key))
    waiting = next((r for r in rows if r.status in OPEN), None)
    can_edit = allowed(actor, 'config.manage')
    fields = [dict(name=name, label=f['label'], value=(waiting.values if waiting and waiting.values and waiting.status == 'DRAFT' else current).get(name), minimum=f.get('min'), maximum=f.get('max'), unit=f.get('unit', ''),
                   options=[dict(value=k, label=v + (' (표준 예외 필요)' if k in f.get('apart', ()) else '')) for k, v in f['options'].items()] if 'options' in f else None,
                   choices=[dict(value=k, label=v) for k, v in f['choices'].items()] if 'choices' in f else None, text=f.get('text'), help=f.get('help', '')) for name, f in definition['fields'].items()]
    fresh = impact(owner, key, _given(waiting)) if waiting else None
    came = origin(tenant, key)
    from .standard_exceptions import by_policy, may_ask
    found = by_policy(organization, tenant.id if tenant else None).get(key)
    mark, mark_note = compared(organization, key, current, found)
    waiting_free = bool(waiting) and waiting.status == 'DRAFT' and bool(_exception(waiting))
    return dict(standard=mark, standard_note=mark_note, exception=dict(number=found.number, expires_on=found.expires_on.isoformat(), url=f'/console/standard-exceptions/{found.id}', in_force=found.policy_values == current, text=text_of(key, found.policy_values)) if found else None,
                can_ask=may_ask(actor) and any('min' in f for f in definition['fields'].values()) and not found, approved_exception=waiting_free, key=key, no=definition['no'], area=definition['area'], label=definition['label'], control=definition['control'], control_label=CONTROLS[definition['control']],
                effect=definition['effect'], changeable=CHANGEABLE[definition['control']], note=definition['note'], range=_range(definition), current=show(key, current), origin=came, common=text_of(key, common(organization, key)) if came else '', customer=tenant.name if tenant else '', can_follow=came == '고객사 값', fields=fields, history=[data(r) for r in rows if r.status not in OPEN],
                waiting=dict(data(waiting), impact=fresh, before=text_of(key, current)) if waiting else None, can_edit=can_edit and (not waiting or waiting.status == 'DRAFT'),
                can_submit=bool(waiting) and can_edit and waiting.status == 'DRAFT', can_cancel=bool(waiting) and can_edit,
                can_decide=bool(waiting) and waiting.status == 'REVIEW' and allowed(actor, 'policy.approve') and waiting.created_by_id != actor.id,
                versions=[dict(id=str(r.id), version=r.version, text=text_of(key, r.values)) for r in rows if r.status == 'PAST' and (r.values or came)])


def export(actor, key=None):
    """CSV (UTF-8 with BOM) of the list, or of the history of one policy."""
    import csv, io
    from .privacy_log import _cell
    out = io.StringIO(); writer = csv.writer(out)
    if key is None:
        writer.writerow(['번호', '업무', '정책', '현재 값', '범위', '관리 방식', '변경 가능 여부', '적용 시점', '표준과의 차이', '바꾼 사람', '바꾼 일시'])
        lines = [(r['no'], r['area'], r['label'], r['current'], r['range'], r['control_label'], r['changeable'], r['effect'], ' · '.join(x for x in (r['standard'], r['standard_note']) if x), r['changed_by'] or '', r['changed_at'] or '') for r in listing(actor)]
    else:
        _definition(key)
        writer.writerow(['버전', '상태', '값', '사유', '바꾼 사람', '바꾼 일시', '승인자', '승인 일시', '승인 의견', '적용 일시', '끝난 일시'])
        lines = [(r['version'], r['status_label'], r['text'], r['reason'], r['created_by'], r['created_at'], r['decided_by'] or '', r['decided_at'] or '', r['decision_reason'],
                  r['applied_at'] or '', r['ended_at'] or '') for r in map(data, _rows(target(actor, key) or actor.organization, key=key))]
    for line in lines: writer.writerow([_cell(x) for x in line])
    return ('\ufeff' + out.getvalue()).encode('utf-8')


# ---------------------------------------------------------------- notices

def approvers(organization, *without):
    from .permissions import people_with
    return [x for x in people_with(organization, 'policy.approve') if x.id not in without]


def _tell(row, people, what, skip=None):
    from .permissions import allowed
    label = POLICIES[row.key]['label']
    for person in {x.id: x for x in people if x and x.active and x.id != skip}.values():
        link = f'/console/policies/{row.key}' if allowed(person, 'config.manage') or allowed(person, 'policy.approve') else ''
        Notification.objects.create(organization_id=row.organization_id, recipient=person, kind='RECORD_NOTICE', subject=f'[{what}] {POLICIES[row.key]["no"]} {label}'[:200],
                                    body=f'{text_of(row.key, row.values)}\n사유: {row.reason}' + (f'\n승인 의견: {row.decision_reason}' if row.decision_reason else '') + (f'\n오류: {row.error}' if row.error else ''),
                                    link=link, object_key='POLICY', object_id=row.id, dispatch_key=uuid.uuid4().hex)


def _concerned(row):
    from .permissions import people_with
    return [row.created_by, row.decided_by, *people_with(row.organization, POLICIES[row.key].get('owner', 'service.manage'))]


# ---------------------------------------------------------------- commands

def _definition(key):
    if key not in POLICIES: s.fail('NOT_FOUND', '등록되지 않은 정책입니다.', 404)
    return POLICIES[key]


def _given(row):
    """The values a version stands for: its own, or the common ones it follows."""
    return row.values or common(row.organization, row.key)


def _checked(row):
    """Follows the common value when it has none of its own; anything else is checked against the ranges again."""
    if row.values and getattr(row, 'restored', False): return row.values
    if row.values: return checked(row.key, row.values, _exception(row))
    if not row.tenant_id: s.fail('NO_COMMON', '공통 값 자신은 따를 값이 없습니다. 값을 직접 정하십시오.', 409)
    return {}


def _get(actor, ident, statuses, data):
    row = PolicyValue.objects.select_for_update().filter(organization=actor.organization, id=s.identifier(ident)).first()
    if not row: s.fail('NOT_FOUND', '정책 값을 찾을 수 없습니다.', 404)
    s.version(row, data)
    if row.status not in statuses: s.fail('INVALID_STATE', f'{LABELS[row.status]} 상태에서는 할 수 없습니다.', 409)
    return row


def draft(actor, given, request_id, key):
    """Writes the draft of a policy: new values, those of an earlier version (`reverts_to`), or the common ones (`follow`)."""
    _definition(key)
    s.check_fields(given, ['values', 'reverts_to', 'follow', 'reason', 'starts_at', 'expected_version'], ['reason'])
    organization, tenant = actor.organization, target(actor, key)
    owner = tenant or organization
    mine = PolicyValue.objects.filter(organization=organization, tenant=tenant, key=key)
    row = mine.select_for_update().filter(status__in=OPEN).first()
    if row:
        if row.status != 'DRAFT': s.fail('POLICY_WAITING', f'{LABELS[row.status]} 중인 값이 있습니다. 끝나거나 취소한 뒤에 바꾸십시오.', 409)
        s.version(row, given)
    earlier = None
    if given.get('reverts_to'):
        earlier = mine.filter(status='PAST', id=s.identifier(given['reverts_to'])).first()
        if not earlier: s.fail('NOT_FOUND', '되돌릴 버전을 찾을 수 없습니다.', 404)
    follow = given.get('follow') is True or bool(earlier) and not earlier.values
    if follow and origin(tenant, key) != '고객사 값': s.fail('NOTHING_CHANGED' if tenant else 'NO_COMMON', '이 정책에 고객사 값이 없습니다.', 409)
    from .standard_exceptions import allows
    wanted = earlier.values if earlier else given.get('values')
    try: new = {} if follow else checked(key, wanted, allows(organization, tenant.id if tenant else None, key, wanted))
    except s.BusinessError as refused:
        if not (refused.details or {}).get('exception_allowed'): raise
        import json
        from urllib.parse import urlencode
        raise s.BusinessError(refused.code, refused.message, refused.status, dict(refused.details, exception_url='/console/standard-exceptions?' + urlencode(dict(new=1, policy=key, values=json.dumps(wanted))))) from None
    _not_expired(organization, tenant, key, new)
    if new and new == _now(owner, key) and (not tenant or origin(tenant, key) == '고객사 값'): s.fail('NOTHING_CHANGED', '현재 값과 같습니다.', 409)
    from .change_control import moment
    starts = moment(given.get('starts_at'), 'starts_at')
    now = timezone.now()
    if starts and not now < starts <= now + MAX_AHEAD: s.fail('INVALID_DATETIME', '적용 시작 일시는 지금부터 1년 안의 시각이어야 합니다.')
    created = row is None
    if created:
        last = mine.order_by('-version').values_list('version', flat=True).first() or 0
        row = PolicyValue(organization=organization, tenant=tenant, key=key, version=last + 1)
    else: row.row_version += 1
    row.values, row.reason, row.starts_at, row.reverts_to, row.created_by = new, s.text(given, 'reason', 500), starts, earlier, actor
    row.impact = impact(owner, key, _given(row))
    row.save()
    s.record(actor, row, 'POLICY_DRAFTED', request_id, before=_now(owner, key), after=dict(policy=key, customer=tenant.name if tenant else '', version=row.version, values=new, reason=row.reason))
    return data(row), 201 if created else 200


def submit(actor, given, request_id, target):
    """The author has seen the impact: applied, reserved, or sent to the approvers."""
    s.check_fields(given, ['confirmed', 'expected_version'], ['expected_version'])
    row = _get(actor, target, ('DRAFT',), given)
    row.values = _checked(row)
    given_ = _given(row)
    missing = POLICIES[row.key].get('ready', lambda o, v: None)(actor.organization, given_)
    if missing: s.fail('POLICY_NOT_READY', missing, 409)
    row.impact = impact(_owner(row), row.key, given_)
    if (row.impact['new'] or row.impact['kept']) and given.get('confirmed') is not True:
        s.fail('IMPACT_NOT_CONFIRMED', '영향을 받는 건이 있습니다. 영향을 확인했다는 표시를 한 뒤 진행하십시오.', 409)
    if row.starts_at and row.starts_at <= timezone.now(): row.starts_at = None
    row.created_by, row.exception = actor, _exception(row)
    if row.exception: return _settle(actor, row, request_id)  # approved as an exception: not approved twice
    if POLICIES[row.key]['control'] == 'NOW': return _settle(actor, row, request_id)
    people = approvers(actor.organization, actor.id)
    if not people: s.fail('NO_APPROVER', '정책 값을 승인할 다른 사람이 없습니다. 역할 "정책 승인자"를 먼저 지정하십시오.', 409)
    row.status = 'REVIEW'
    s.bump(row)
    s.record(actor, row, 'POLICY_SUBMITTED', request_id, after=dict(policy=row.key, version=row.version, impact=row.impact))
    _tell(row, people, '정책 값 승인 요청')
    return data(row), 200


def decide(actor, given, request_id, target):
    s.check_fields(given, ['decision', 'reason', 'expected_version'], ['decision', 'expected_version'])
    row = _get(actor, target, ('REVIEW',), given)
    if row.created_by_id == actor.id: s.fail('SELF_APPROVAL', '값을 바꾼 사람은 직접 승인할 수 없습니다.', 403)
    if given['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_INPUT', '승인 또는 승인 반려를 선택하십시오.')
    row.decided_by, row.decided_at = actor, timezone.now()
    row.decision_reason = s.text(given, 'reason', 500, required=given['decision'] == 'REJECT') or ''
    if given['decision'] == 'APPROVE': return _settle(actor, row, request_id)
    row.status = 'REJECTED'
    s.bump(row)
    s.record(actor, row, 'POLICY_REJECTED', request_id, after=dict(policy=row.key, version=row.version, reason=row.decision_reason))
    _tell(row, [row.created_by], '정책 값 승인 반려')
    return data(row), 200


def cancel(actor, given, request_id, target):
    s.check_fields(given, ['reason', 'expected_version'], ['reason', 'expected_version'])
    row = _get(actor, target, OPEN, given)
    row.status, row.ended_at = 'CANCELLED', timezone.now()
    s.bump(row)
    s.record(actor, row, 'POLICY_CANCELLED', request_id, after=dict(policy=row.key, version=row.version, reason=s.text(given, 'reason', 500)))
    return data(row), 200


def _settle(actor, row, request_id):
    """Allowed to come into force: now, or at its start time."""
    if row.starts_at and row.starts_at > timezone.now():
        row.status = 'APPROVED'
        s.bump(row)
        s.record(actor, row, 'POLICY_RESERVED', request_id, after=dict(policy=row.key, version=row.version, starts_at=row.starts_at.isoformat()))
        return data(row), 200
    _apply(actor, row, request_id)
    return data(row), 200


def _apply(actor, row, request_id, quiet=False):
    now, before = timezone.now(), _now(_owner(row), row.key)
    row.values = _checked(row)
    PolicyValue.objects.filter(organization_id=row.organization_id, tenant_id=row.tenant_id, key=row.key, status='APPLIED').update(status='PAST', ended_at=now)
    row.status, row.applied_at, row.error = 'APPLIED', now, ''
    s.bump(row)
    after = POLICIES[row.key].get('applied')
    if after:
        with tenancy.only(row.tenant) if row.tenant_id else tenancy.everything(): after(row.organization, now)
    s.record(actor, row, 'POLICY_APPLIED', request_id, before=before, after=dict(policy=row.key, version=row.version, values=row.values, reason=row.reason))
    if not quiet: _tell(row, _concerned(row), '정책 값 적용')


def imported(actor, key, given, reason, reviewer, request_id):
    """A value that comes with a configuration package is applied at once; the review of the package is its approval."""
    from .permissions import require
    require(actor, 'config.manage')
    if _definition(key).get('environment'): s.fail('ENVIRONMENT_POLICY', f"{POLICIES[key]['label']}은(는) 환경마다 따로 정하는 정책이라 패키지로 바꿀 수 없습니다.", 422)
    from .standard_exceptions import allows, expired_for, refuse_expired
    if isinstance(given, dict) and 'earlier' in POLICIES[key]: given = {**common(actor.organization, key), **given}  # a package made before the policy had all its fields
    exception = allows(actor.organization, None, key, given) if isinstance(given, dict) else None
    try: new = checked(key, given, exception)
    except s.BusinessError as refused:
        if not (refused.details or {}).get('exception_allowed'): raise
        late = expired_for(actor.organization, None, key)
        if late and late.policy_values == given: refuse_expired(late)
        raise s.BusinessError('EXCEPTION_REQUIRED', f'{POLICIES[key]["no"]} {refused.message} 이관 파일에 승인된 표준 예외가 없습니다.', 422, refused.details) from None
    last = PolicyValue.objects.filter(organization=actor.organization, tenant__isnull=True, key=key).order_by('-version').values_list('version', flat=True).first() or 0
    reviewed = POLICIES[key]['control'] == 'REVIEW' and reviewer.id != actor.id
    row = PolicyValue(organization=actor.organization, key=key, version=last + 1, values=new, reason=reason, created_by=actor, status='REVIEW', exception=exception,
                      decided_by=reviewer if reviewed else None, decided_at=timezone.now() if reviewed else None)
    row.impact = impact(actor.organization, key, new)
    _apply(actor, row, request_id, quiet=True)
    return row


def apply_due(now=None):
    """Scheduled job: applies the reserved values whose time has come. A failure keeps the value in force and is told."""
    now, done = now or timezone.now(), 0
    for ident, organization_id in list(PolicyValue.objects.filter(status='APPROVED', key__in=list(POLICIES), starts_at__lte=now, organization__active=True).order_by('starts_at').values_list('id', 'organization_id')):
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=organization_id)
            row = PolicyValue.objects.select_for_update().select_related(None).get(id=ident)
            if row.status != 'APPROVED': continue
            actor = row.decided_by or row.created_by
            try:
                with transaction.atomic(): _apply(actor, row, uuid.uuid4())
            except Exception as exc:  # noqa: BLE001 - whatever went wrong, the value in force stays and people hear about it
                row = PolicyValue.objects.get(id=ident)
                row.status, row.ended_at = 'FAILED', timezone.now()
                row.error = (exc.message if isinstance(exc, s.BusinessError) else f'{type(exc).__name__}: {exc}')[:300]
                s.bump(row)
                s.record(actor, row, 'POLICY_FAILED', uuid.uuid4(), after=dict(policy=row.key, version=row.version, error=row.error))
                _tell(row, _concerned(row), '정책 값 적용 실패')
            done += 1
    return done


OPS = {'pol_draft': draft, 'pol_submit': submit, 'pol_decide': decide, 'pol_cancel': cancel}


def require_reader(actor):
    from .permissions import allowed, require
    if not allowed(actor, 'policy.approve'): require(actor, 'config.manage')


def authorize(actor, operation, target):
    from .permissions import require
    if operation not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 정책 작업입니다.')
    require(actor, 'policy.approve' if operation == 'pol_decide' else 'config.manage')


def mutate(actor, operation, data, request_id, target): return OPS[operation](actor, data, request_id, target)
