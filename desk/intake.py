"""Intake channels (ADR-023): e-mail and monitoring events become incidents.

- A channel is a machine entry point with its own bearer token (stored as SHA-256 only, issued once,
  rotatable). Calls are rate limited per channel and every received item is logged once per
  (channel, external id): a repeated delivery returns the first outcome and creates nothing.
- E-mail: the sender is matched to an active person by e-mail address. A subject carrying an existing
  incident number adds a public comment as that person when they may comment on it; anything else opens
  a new incident with the sender (or, when unknown and the channel accepts unknown senders, the channel's
  run-as account) as requester. Routing then follows the normal triage group and assignment rules.
- Event: severity maps to impact/urgency. While an incident opened for the same alert key is still open,
  repeats are added to it as comments (dedupe) and an OK/clear event adds a clear note; otherwise an event
  at or above the channel's minimum severity opens an incident linked to the named CI when the run-as
  account can see that CI.
All writes go through the normal business commands with the acting person's own rights.
"""
import hashlib
import re
import secrets
from datetime import timedelta

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import services as s, tenancy
from .numbers import INCIDENT
from .models import (IntakeChannel, IntakeMessage, Person, Ticket, ConfigurationItem, Organization,
                     INTAKE_KINDS, INTAKE_SEVERITIES)

BUNDLED = '이벤트 묶음'  # start of the note of an event kept on the incident that stands for a storm (ADR-073)
KIND_LABELS = {'EMAIL': '메일 접수', 'EVENT': '이벤트 수신'}
SEVERITY = {'CRITICAL': (1, 1), 'MAJOR': (1, 2), 'MINOR': (2, 2), 'WARNING': (2, 3), 'INFO': (3, 3)}
SEVERITY_LABELS = {'CRITICAL': '치명', 'MAJOR': '주요', 'MINOR': '경미', 'WARNING': '경고', 'INFO': '정보'}
OUTCOME_LABELS = {'CREATED': '장애 등록', 'COMMENTED': '기존 장애에 추가', 'CLEARED': '해소 기록', 'IGNORED': '무시', 'REJECTED': '거부'}
BODY_LIMIT = 9000  # business commands accept 10,000 characters; the rest is room for generated prefixes and notes
FIELDS = ['code', 'name', 'kind', 'run_as_id', 'impact', 'urgency', 'min_severity', 'accept_unknown', 'rate_limit', 'active', 'adapter']
MAX_BODY = 262144


def can_manage(p): return s.manager(p)


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '접수 채널은 서비스 관리자가 관리합니다.', 403)


def channel_data(c):
    return dict(id=str(c.id), code=c.code, name=c.name, kind=c.kind, kind_label=KIND_LABELS[c.kind], run_as=s.person_data(c.run_as),
                impact=c.impact, urgency=c.urgency, min_severity=c.min_severity, accept_unknown=c.accept_unknown,
                rate_limit=c.rate_limit, active=c.active, adapter=c.adapter, issued=c.issued, version=c.row_version,
                endpoint=f'/api/intake/{c.id}/{c.kind.lower()}')


def message_data(m):
    return dict(id=str(m.id), external_id=m.external_id, alert_key=m.alert_key, severity=m.severity, sender=m.sender, subject=m.subject,
                outcome=m.outcome, outcome_label=OUTCOME_LABELS[m.outcome], note=m.note, created_at=m.created_at.isoformat(),
                ticket=dict(id=str(m.ticket_id), number=m.ticket.number, status=m.ticket.status) if m.ticket_id else None)


def get_channel(p, ident, lock=False):
    qs = IntakeChannel.objects.filter(organization=p.organization).select_related('run_as')
    if lock: qs = qs.select_for_update(of=('self',))
    c = qs.filter(id=s.identifier(ident)).first()
    if not c: s.fail('NOT_FOUND', '접수 채널을 찾을 수 없습니다.', 404)
    return c


def _level(data, key):
    v = data[key]
    if type(v) is not int or v not in (1, 2, 3): s.fail('INVALID_PRIORITY', '영향도와 긴급도는 1~3입니다.')
    return v


def _fields(p, c, data, creating):
    if creating:
        c.code = s.text(data, 'code', 40)
        if not re.fullmatch(r'[A-Z0-9_-]{2,40}', c.code): s.fail('INVALID_CODE', '코드는 영문 대문자·숫자·_- 2~40자입니다.')
        if IntakeChannel.objects.filter(organization=p.organization, code=c.code).exists(): s.fail('DUPLICATE_CODE', '같은 코드의 채널이 있습니다.', 409)
        if data['kind'] not in INTAKE_KINDS: s.fail('INVALID_KIND', '채널 종류는 EMAIL 또는 EVENT입니다.')
        c.kind = data['kind']
    if 'name' in data: c.name = s.text(data, 'name', 200)
    if 'run_as_id' in data:
        person = Person.objects.filter(organization=p.organization, id=s.identifier(data['run_as_id']), active=True, user__is_active=True).first()
        if not person: s.fail('INVALID_PERSON', '실행 계정은 같은 조직의 활성 사용자여야 합니다.')
        c.run_as = person
    for key in ('impact', 'urgency'):
        if key in data: setattr(c, key, _level(data, key))
    if 'min_severity' in data:
        if data['min_severity'] not in INTAKE_SEVERITIES: s.fail('INVALID_SEVERITY', '최소 심각도를 확인하십시오.')
        c.min_severity = data['min_severity']
    for key in ('accept_unknown', 'active'):
        if key in data:
            if type(data[key]) is not bool: s.fail('INVALID_FLAG', f'{key}는 boolean이어야 합니다.')
            setattr(c, key, data[key])
    if 'adapter' in data:
        c.adapter = adapter_for(c.kind, data['adapter'])
    if 'rate_limit' in data:
        if type(data['rate_limit']) is not int or not 1 <= data['rate_limit'] <= 6000: s.fail('INVALID_RATE', '분당 호출 한도는 1~6000입니다.')
        c.rate_limit = data['rate_limit']


def adapters(kind):
    """Installed intake adapter plugins for a channel kind (ADR-024)."""
    from .plugins.bundled import REGISTRY
    return [x for x in REGISTRY.values() if x.kind == 'intake_adapter' and x.intake_kind == kind]


def adapter_for(kind, value):
    if value in (None, ''): return ''
    if not isinstance(value, str) or value not in {x.plugin_id for x in adapters(kind)}:
        s.fail('INVALID_ADAPTER', '이 채널 종류에 맞는 설치된 접수 어댑터가 아닙니다.')
    return value


def channel_create(p, data, request_id, target):
    _require(p)
    s.check_fields(data, FIELDS, ['code', 'name', 'kind', 'run_as_id'])
    c = IntakeChannel(organization=p.organization, updated_by=p)
    _fields(p, c, data, True)
    c.save()
    s.record(p, c, 'INTAKE_CHANNEL_CREATED', request_id, after=channel_data(c))
    return channel_data(c), 201


def channel_update(p, data, request_id, target):
    _require(p)
    s.check_fields(data, [*FIELDS[1:2], *FIELDS[3:], 'rotate', 'expected_version'], ['expected_version'])
    c = get_channel(p, target, lock=True)
    s.version(c, data)
    before = channel_data(c)
    _fields(p, c, data, False)
    rotate = data.get('rotate', False)
    if type(rotate) is not bool: s.fail('INVALID_FLAG', 'rotate는 boolean이어야 합니다.')
    if rotate: c.issued, c.token_hash = False, ''
    c.updated_by = p
    s.bump(c); c.save()
    s.record(p, c, 'INTAKE_CHANNEL_UPDATED', request_id, before=before, after={**channel_data(c), 'rotated': rotate})
    return channel_data(c), 200


OPS = {'in_create': channel_create, 'in_update': channel_update}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    _require(p)


def replay(p, op, data, result, target):
    _require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


def issue_token(p, ident):
    """Issue a token once, after the command (and its idempotent response) is stored: never kept in replays."""
    with transaction.atomic():
        c = IntakeChannel.objects.select_for_update().filter(organization=p.organization, id=s.identifier(ident)).first()
        if not c or c.issued or not can_manage(p): return None
        token = secrets.token_urlsafe(40)
        c.token_hash, c.issued = hashlib.sha256(token.encode()).hexdigest(), True
        c.save(update_fields=['token_hash', 'issued'])
        return token


# ---- receiving -------------------------------------------------------------------------------------------

def _str(data, key, limit, required=True):
    v = data.get(key)
    if v is None or v == '':
        if required: s.fail('INVALID_PAYLOAD', f'{key} 값이 필요합니다.')
        return ''
    if not isinstance(v, str): s.fail('INVALID_PAYLOAD', f'{key}는 문자열이어야 합니다.')
    return v.strip()[:limit]


def _key(c, external_id, step):
    return 'intake-' + hashlib.sha256(f'{c.id}:{external_id}:{step}'.encode()).hexdigest()[:48]


def _log(c, external_id, outcome, ticket=None, note='', **extra):
    m = IntakeMessage.objects.create(organization=c.organization, channel=c, external_id=external_id, outcome=outcome,
                                     ticket=ticket, note=note[:300], **extra)
    return message_data(m)


def _usable(person):
    return person and person.active and person.user.is_active


def _create(c, actor, external_id, title, description, impact, urgency, request_id, resources=()):
    payload = dict(title=title[:200] or '(제목 없음)', description=description or title or '(내용 없음)', impact=impact, urgency=urgency)
    if resources: payload['resources'] = list(resources)
    from .stage_fields import unattended
    from .incident_rules import arriving
    with unattended(), arriving({'EMAIL': 'MAIL'}.get(c.kind, 'EVENT')):  # a mail or an event cannot answer the questions of the 등록 stage
        result, _ = s.execute(actor, 'create', payload, _key(c, external_id, 'create'), request_id)
    return Ticket.objects.get(id=s.identifier(result['id']))


def _comment(c, actor, t, external_id, body, request_id):
    s.execute(actor, 'comment', dict(body=body, visibility='PUBLIC', expected_version=t.row_version), _key(c, external_id, 'comment'), request_id, str(t.id))


def _email(c, data, request_id):
    s.check_fields(data, ['message_id', 'from', 'subject', 'body'], ['message_id', 'from'])
    external_id = _str(data, 'message_id', 200)
    sender = _str(data, 'from', 254).lower()
    subject, body = _str(data, 'subject', 500, False), _str(data, 'body', BODY_LIMIT, False)
    previous = IntakeMessage.objects.filter(channel=c, external_id=external_id).select_related('ticket').first()
    if previous: return {**message_data(previous), 'duplicate': True}, 200
    if '@' not in sender: s.fail('INVALID_PAYLOAD', 'from은 메일 주소여야 합니다.')
    matches = list(Person.objects.filter(organization=c.organization, active=True, user__is_active=True, profile__email__iexact=sender).select_related('user')[:2])
    person = matches[0] if len(matches) == 1 else None
    log = dict(sender=sender, subject=subject[:200])
    found = INCIDENT.search(subject)
    from .record_comments import closed
    if found and person:
        t = Ticket.objects.filter(organization=c.organization, type='INCIDENT', number=found.group(0)).first()
        if t and not closed('INCIDENT', t):
            try:
                _comment(c, person, t, external_id, f'[메일 회신] {subject[:200]}\n\n{body}'.strip(), request_id)
                return _log(c, external_id, 'COMMENTED', t, '보낸 사람의 기존 장애에 댓글로 추가', **log), 201
            except s.BusinessError:
                pass  # no right to comment: handled as a new mail below
    from .incident_rules import channel_open
    if not channel_open(c.organization, 'MAIL'):
        return _log(c, external_id, 'REJECTED', note='메일 접수를 사용하지 않는 설정', **log), 200
    if not person and not c.accept_unknown:
        return _log(c, external_id, 'REJECTED', note='등록되지 않은 보낸 사람', **log), 200
    actor = person if _usable(person) else c.run_as
    description = f'{body}\n\n[메일 접수] 보낸 사람: {sender}'.strip()
    t = _create(c, actor, external_id, subject, description, c.impact, c.urgency, request_id)
    return _log(c, external_id, 'CREATED', t, '보낸 사람 확인' if person else '등록되지 않은 보낸 사람 · 실행 계정으로 등록', **log), 201


def _storm(c, given):
    """The incident that stands for all of them once more events than the policy allows came within its minutes (INC-18)."""
    if not given['count']: return None
    recent = IntakeMessage.objects.filter(organization=c.organization, channel__kind='EVENT', ticket__isnull=False, created_at__gte=timezone.now() - timedelta(minutes=given['minutes']))
    recent = recent.filter(Q(outcome='CREATED') | Q(outcome='COMMENTED', note__startswith=BUNDLED))
    if recent.count() < given['count']: return None
    rows = recent.filter(ticket__status__in=['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING']).select_related('ticket').order_by('created_at')
    row = rows.filter(outcome='COMMENTED').last() or rows.first()
    return row and Ticket.objects.get(id=row.ticket_id)


def _tell_recovery(t, summary):
    from .models import Membership
    from .process_marks import tell
    people = [t.assignee] if t.assignee_id else [m.person for m in Membership.objects.filter(group=t.group, person__active=True, person__user__is_active=True).select_related('person')]
    tell('INCIDENT', t, people, '복구 이벤트', f'{summary}\n모니터링에서 복구를 알려 왔습니다. 장애는 자동으로 끝나지 않으므로 확인한 뒤 처리완료하십시오.')


def _event(c, data, request_id):
    s.check_fields(data, ['event_id', 'alert_key', 'severity', 'status', 'summary', 'detail', 'ci'], ['event_id', 'alert_key', 'summary'])
    external_id = _str(data, 'event_id', 200)
    alert_key = _str(data, 'alert_key', 200)
    severity = data.get('severity', 'MINOR')
    status = data.get('status', 'PROBLEM')
    if severity not in SEVERITY: s.fail('INVALID_PAYLOAD', 'severity는 ' + ', '.join(INTAKE_SEVERITIES) + ' 중 하나입니다.')
    if status not in ('PROBLEM', 'OK'): s.fail('INVALID_PAYLOAD', 'status는 PROBLEM 또는 OK입니다.')
    summary, detail, ci_ref = _str(data, 'summary', 200), _str(data, 'detail', BODY_LIMIT, False), _str(data, 'ci', 200, False)
    previous = IntakeMessage.objects.filter(channel=c, external_id=external_id).select_related('ticket').first()
    if previous: return {**message_data(previous), 'duplicate': True}, 200
    log = dict(alert_key=alert_key, severity=severity, subject=summary)
    from .incident_rules import channel_open
    from .policies import values
    given = values(c.organization, 'incident.events')
    open_ = (IntakeMessage.objects.filter(channel=c, alert_key=alert_key, outcome__in=('CREATED', 'COMMENTED'), ticket__isnull=False)
             .exclude(ticket__status__in=['RESOLVED', 'CLOSED', 'CANCELLED', 'TRANSFERRED']).select_related('ticket').order_by('-created_at').first())
    actor = c.run_as
    if open_:
        t = Ticket.objects.get(id=open_.ticket_id)
        label = '이벤트 해소' if status == 'OK' else f'이벤트 재발생 · {SEVERITY_LABELS[severity]}'
        try:
            _comment(c, actor, t, external_id, f'[{label}] {summary}\n{detail}'.strip(), request_id)
        except s.BusinessError as exc:
            return _log(c, external_id, 'IGNORED', t, f'기존 장애에 기록하지 못함: {exc.code}', **log), 200
        if status == 'OK' and given['recovery'] == 'ON': _tell_recovery(t, summary)
        return _log(c, external_id, 'CLEARED' if status == 'OK' else 'COMMENTED', t, '같은 경보 키의 열린 장애에 기록', **log), 201
    if status == 'OK':
        return _log(c, external_id, 'IGNORED', note='해소 이벤트 · 열린 장애 없음', **log), 200
    if not channel_open(c.organization, 'EVENT'):
        return _log(c, external_id, 'IGNORED', note='이벤트 접수를 사용하지 않는 설정', **log), 200
    if INTAKE_SEVERITIES.index(severity) > INTAKE_SEVERITIES.index(c.min_severity):
        return _log(c, external_id, 'IGNORED', note=f'최소 심각도({SEVERITY_LABELS[c.min_severity]}) 미만', **log), 200
    leading = _storm(c, given)
    if leading:
        _comment(c, actor, leading, external_id, f'[이벤트 묶음 · {SEVERITY_LABELS[severity]}] {summary}\n경보 키: {alert_key}\n{detail}'.strip(), request_id)
        return _log(c, external_id, 'COMMENTED', leading, f'{BUNDLED} · {given["minutes"]}분에 {given["count"]}건을 넘음', **log), 201
    resources, note = [], ''
    if ci_ref:
        ci = s.resources_query(actor, ConfigurationItem).filter(Q(ci_no=ci_ref) | Q(name=ci_ref)).exclude(status='MERGED').order_by('ci_no').first()
        if ci: resources = [dict(resource_type='CI', resource_id=str(ci.id))]
        else: note = f' · CI {ci_ref} 미확인'
    impact, urgency = SEVERITY[severity]
    description = f'{detail}\n\n[이벤트 수신] 경보 키: {alert_key} · 심각도: {SEVERITY_LABELS[severity]}' + (f' · CI: {ci_ref}' if ci_ref else '')
    t = _create(c, actor, external_id, f'[{SEVERITY_LABELS[severity]}] {summary}', description.strip(), impact, urgency, request_id, resources)
    return _log(c, external_id, 'CREATED', t, '이벤트로 장애 등록' + note, **log), 201


def _items(c, raw):
    """Normalized items of one call: the JSON object itself, or what the channel's adapter plugin makes of the raw body."""
    if len(raw) > MAX_BODY: s.fail('PAYLOAD_TOO_LARGE', '본문이 너무 큽니다.', 413)
    # Raw mail keeps its bytes (surrogateescape) so the MIME parser decodes each part by its declared charset.
    errors = 'surrogateescape' if c.adapter and c.kind == 'EMAIL' else 'strict'
    try: text = raw.decode('utf-8', errors)
    except UnicodeDecodeError: s.fail('INVALID_PAYLOAD', '본문은 UTF-8이어야 합니다.')
    if not c.adapter:
        import json
        value = json.loads(text)
        if not isinstance(value, dict): s.fail('INVALID_SCHEMA', 'JSON 객체가 필요합니다.')
        return [value], False
    from .plugin_service import require_active
    plugin, binding = require_active(c.run_as, c.adapter)
    if plugin.kind != 'intake_adapter' or plugin.intake_kind != c.kind: s.fail('INVALID_ADAPTER', '채널에 맞지 않는 어댑터입니다.', 409)
    items = plugin.execute({'text': text}, plugin.validate_configuration(binding.configuration))['items']
    if not isinstance(items, list) or not 1 <= len(items) <= 50 or not all(isinstance(i, dict) for i in items):
        s.fail('INVALID_ADAPTER_OUTPUT', '어댑터 변환 결과를 확인하십시오.', 502)
    return items, True


def receive(channel_id, kind, token, raw, request_id):
    """Authenticate the channel token and handle one call atomically. Returns (result, status).
    A call through an adapter may carry several items; each is deduped on its own external id."""
    c = IntakeChannel.objects.select_related('organization').filter(id=channel_id, active=True, issued=True).first()
    from .inbound import token_matches
    if not c or not c.organization.active or c.kind != kind or not token_matches(token, c.token_hash):
        s.fail('CHANNEL_AUTH_FAILED', '접수 채널 인증에 실패했습니다.', 401)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=c.organization_id)
        c = IntakeChannel.objects.select_for_update().select_related('organization', 'run_as__user').get(pk=c.id)
        if not c.active or not c.issued: s.fail('CHANNEL_AUTH_FAILED', '접수 채널 인증에 실패했습니다.', 401)
        if not _usable(c.run_as): s.fail('CHANNEL_SUSPENDED', '채널 실행 계정이 중지되었습니다.', 401)
        now = timezone.now()
        if not c.window_started or (now - c.window_started).total_seconds() >= 60: c.calls, c.window_started = 0, now
        if c.calls >= c.rate_limit: s.fail('RATE_LIMITED', '분당 호출 한도를 초과했습니다.', 429)
        c.calls += 1
        c.save(update_fields=['calls', 'window_started'])
        with tenancy.only(c.tenant_id) if c.tenant_id else tenancy.acting(c.run_as): return _receive(c, kind, raw, request_id)


def _receive(c, kind, raw, request_id):
    items, adapted = _items(c, raw)
    handle = _email if kind == 'EMAIL' else _event
    if not adapted: return handle(c, items[0], request_id)
    results = [handle(c, item, request_id) for item in items]
    return {'adapter': c.adapter, 'items': [r for r, _ in results]}, max(code for _, code in results)
