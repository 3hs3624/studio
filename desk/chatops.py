"""Two-way ChatOps with Slack and Microsoft Teams (COL-01, ADR-052).

Outbound alerts to Slack and Teams already go through the notification channels (ADR-002). This module adds the
way back: a person types a command in the messenger, studio checks the signature of the request, finds the
studio person linked to that messenger account, and runs the command as that person, with that person's rights.

- Slack: a slash command (e.g. `/itsm`) posts a form to `/api/chatops/<connector id>`. Studio verifies the Slack
  signature (`v0=` HMAC-SHA256 over `v0:<timestamp>:<body>` with the signing secret) and refuses requests older
  than five minutes. The reply is ephemeral (only the caller sees it), so it may carry the record title.
- Teams: an outgoing webhook posts the message activity. Studio verifies `Authorization: HMAC <base64>` (HMAC-SHA256
  of the body with the base64 security token) and refuses activities older than five minutes. The reply is posted in
  the channel, which other people read, so it carries only the number, status and link (no title), like the shared
  notification channels.

Linking: a person creates a one-time code on the account security page (current password required, valid ten
minutes) and types `link <code>` in the messenger. One messenger account links to one person per connector.
`unlink` in the messenger or on the account page ends the link; a deactivated person's links stop working and are
revoked on the next use. Each event id is processed once (re-delivered events get the stored reply), and the
business command itself runs with an idempotency key derived from the event id.

Commands: help, link <code>, unlink, mine, show <number>, take <number>, comment <number> <text>.
"""
import base64
import binascii
import hashlib
import hmac
import json
import re
import secrets
import time
import uuid
from datetime import datetime, timedelta
from urllib.parse import parse_qs

from django.db import IntegrityError, transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import services as s, tenancy
from .models import AuditEvent, ChatAccountLink, ChatEvent, ChatLinkCode, ChatOpsConnector, CHATOPS_KINDS, Ticket

KIND_LABELS = {'SLACK': 'Slack', 'TEAMS': 'Microsoft Teams'}
MAX_AGE = 300
CODE_MINUTES = 10
CODE_ALPHABET = 'ABCDEFGHJKLMNPQRSTUVWXYZ23456789'
KEYS = ('INCIDENT', 'SERVICE_REQUEST')
OPEN = {'INCIDENT': ('ASSIGNED', 'IN_PROGRESS', 'PENDING'), 'SERVICE_REQUEST': ('APPROVED', 'IN_PROGRESS', 'PENDING')}
HELP = ('명령: help · link <코드> · unlink · mine(내 담당 진행 건) · show <번호> · take <번호>(담당 접수) · comment <번호> <내용>(내부 댓글)')
STATUS_LABELS = {'NEW': '접수', 'ASSIGNED': '접수 · 배정됨', 'IN_PROGRESS': '처리', 'PENDING': '보류', 'RETURNED': '반려됨', 'RESOLVED': '해결', 'CLOSED': '종료',
                 'PENDING_APPROVAL': '요청승인', 'APPROVED': '접수', 'FULFILLED': '요청자 확인', 'REJECTED': '반려', 'CANCELLED': '취소', 'TRANSFERRED': '이관'}


class ChatError(Exception):
    def __init__(self, code, message):
        self.code, self.message = code, message
        super().__init__(code)


# ---------------------------------------------------------------- configuration (integration managers)

def can_manage(p):
    return s.has_permission(p, 'integration.manage')


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '메신저 연동은 연계 관리자가 설정합니다.', 403)


def connector_data(c):
    return dict(id=str(c.id), kind=c.kind, kind_label=KIND_LABELS[c.kind], name=c.name, active=c.active, version=c.row_version,
                endpoint=f'/api/chatops/{c.id}', links=c.links.filter(active=True).count())


def save(p, data, request_id, target):
    """Create (no target) or update a connector. The secret is write-only: sealed, never returned."""
    _require(p)
    from .integrations.transport import seal
    s.check_fields(data, ['kind', 'name', 'secret', 'active', 'expected_version'], ['name', 'active', 'expected_version'])
    if target:
        c = ChatOpsConnector.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
        if not c: s.fail('NOT_FOUND', '메신저 연동을 찾을 수 없습니다.', 404)
        s.version(c, data)
        if 'kind' in data and data['kind'] != c.kind: s.fail('INVALID_FIELD', '메신저 종류는 바꿀 수 없습니다.')
    else:
        if data.get('kind') not in CHATOPS_KINDS: s.fail('INVALID_FIELD', '메신저 종류는 SLACK 또는 TEAMS입니다.')
        if data['expected_version'] != 0: s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
        if ChatOpsConnector.objects.filter(organization=p.organization, kind=data['kind']).exists():
            s.fail('DUPLICATE', '이 메신저 연동이 이미 있습니다. 기존 연동을 고치십시오.', 409)
        c = ChatOpsConnector(organization=p.organization, kind=data['kind'], updated_by=p, row_version=0)
    if type(data['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
    secret = data.get('secret')
    if secret is not None:
        if not isinstance(secret, str) or not 16 <= len(secret) <= 300: s.fail('INVALID_SECRET', '서명 비밀값은 16~300자입니다.')
        if c.kind == 'TEAMS':
            try: base64.b64decode(secret, validate=True)
            except (binascii.Error, ValueError): s.fail('INVALID_SECRET', 'Teams 보안 토큰(base64)을 그대로 넣으십시오.')
    if not c.pk and not secret: s.fail('INVALID_SECRET', '처음 저장할 때는 서명 비밀값이 필요합니다.')
    before = connector_data(c) if c.pk else {}
    c.name, c.active, c.updated_by = s.text(data, 'name', 100), data['active'], p
    if secret: c.encrypted_secret = seal({'secret': secret})
    c.row_version += 1
    c.save()
    s.record(p, c, 'CHATOPS_CONNECTOR_SAVED', request_id, before=before, after={**connector_data(c), 'secret_changed': bool(secret)})
    return connector_data(c), 200


def link_data(link):
    return dict(id=str(link.id), connector=dict(id=str(link.connector_id), kind=link.connector.kind, name=link.connector.name),
                external_user=link.external_user, person=s.person_data(link.person), active=link.active, created_at=link.created_at.isoformat(),
                revoked_at=link.revoked_at.isoformat() if link.revoked_at else None, revoked_reason=link.revoked_reason)


def links(p):
    """Own links for everyone; every link of the organization for integration managers."""
    qs = ChatAccountLink.objects.filter(organization=p.organization).select_related('connector', 'person__profile').order_by('-created_at')
    return qs if can_manage(p) else qs.filter(person=p)


def _revoke(link, reason):
    link.active, link.revoked_at, link.revoked_reason = False, timezone.now(), reason
    link.save(update_fields=['active', 'revoked_at', 'revoked_reason'])


def revoke(p, data, request_id, target):
    s.check_fields(data, [])
    link = links(p).filter(id=s.identifier(target)).first()
    if not link: s.fail('NOT_FOUND', '연결을 찾을 수 없습니다.', 404)
    if not link.active: s.fail('NO_CHANGE', '이미 해제된 연결입니다.', 409)
    _revoke(link, 'USER_UNLINKED' if link.person_id == p.id else 'ADMIN_REVOKED')
    s.record(p, link, 'CHAT_UNLINKED', request_id, after={'reason': link.revoked_reason, 'person_id': str(link.person_id)})
    return link_data(link), 200


OPS = {'cx_save': save, 'cx_revoke': revoke}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if op == 'cx_save': _require(p)


def replay(p, op, data, result, target):
    if op == 'cx_save': _require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


def _hash(code):
    return hashlib.sha256(code.strip().upper().encode()).hexdigest()


def issue_code(person):
    """A new one-time link code for `person`; earlier unused codes stop working. Shown once, stored as a hash."""
    now = timezone.now()
    ChatLinkCode.objects.filter(person=person, used_at__isnull=True).update(used_at=now)
    code = ''.join(secrets.choice(CODE_ALPHABET) for _ in range(8))
    ChatLinkCode.objects.create(organization=person.organization, person=person, code_hash=_hash(code), expires_at=now + timedelta(minutes=CODE_MINUTES))
    AuditEvent.objects.create(organization=person.organization, actor=person, action='CHAT_LINK_CODE_ISSUED', entity_type='Person', entity_id=person.id,
                              before_data={}, after_data={'expires_minutes': CODE_MINUTES}, request_id=uuid.uuid4())
    return code


# ---------------------------------------------------------------- inbound

def _secret(c):
    from .integrations.transport import unseal
    return unseal(c.encrypted_secret)['secret']


def slack_signature(secret, stamp, raw):
    return 'v0=' + hmac.new(secret.encode(), b'v0:' + stamp.encode() + b':' + raw, hashlib.sha256).hexdigest()


def teams_signature(secret, raw):
    return 'HMAC ' + base64.b64encode(hmac.new(base64.b64decode(secret), raw, hashlib.sha256).digest()).decode()


def _recent(epoch):
    return abs(time.time() - epoch) <= MAX_AGE


def _parse(c, headers, raw):
    """Verify the request and return (event id, messenger user, text)."""
    secret = _secret(c)
    if c.kind == 'SLACK':
        stamp = headers.get('X-Slack-Request-Timestamp', '')
        try: fresh = _recent(int(stamp))
        except ValueError: fresh = False
        if not fresh or not constant_time_compare(slack_signature(secret, stamp, raw), headers.get('X-Slack-Signature', '')):
            s.fail('CHATOPS_AUTH_FAILED', '메신저 요청 서명을 확인할 수 없습니다.', 401)
        form = {k: v[0] for k, v in parse_qs(raw.decode('utf-8'), keep_blank_values=True).items()}
        event, user = form.get('trigger_id', ''), form.get('user_id', '')
        text = form.get('text', '')
    else:
        if not constant_time_compare(teams_signature(secret, raw), headers.get('Authorization', '')):
            s.fail('CHATOPS_AUTH_FAILED', '메신저 요청 서명을 확인할 수 없습니다.', 401)
        activity = json.loads(raw)
        if not isinstance(activity, dict): s.fail('INVALID_SCHEMA', 'JSON 객체가 필요합니다.')
        try: fresh = _recent(datetime.fromisoformat(str(activity.get('timestamp', '')).replace('Z', '+00:00')).timestamp())
        except ValueError: fresh = False
        if not fresh: s.fail('CHATOPS_AUTH_FAILED', '오래된 메신저 요청입니다.', 401)
        sender = activity.get('from') if isinstance(activity.get('from'), dict) else {}
        event, user = str(activity.get('id', '')), str(sender.get('aadObjectId') or sender.get('id') or '')
        text = re.sub(r'<at>.*?</at>', ' ', str(activity.get('text', '')))
        text = re.sub(r'<[^>]+>', ' ', text).replace('&nbsp;', ' ')
    if not event or not user or len(event) > 200 or len(user) > 200: s.fail('INVALID_SCHEMA', '이벤트 ID와 사용자 ID가 필요합니다.')
    return event, user, ' '.join(text.split())[:2000]


def _reply(c, text):
    return {'response_type': 'ephemeral', 'text': text} if c.kind == 'SLACK' else {'type': 'message', 'text': text}


def receive(connector_id, headers, raw, request_id):
    c = ChatOpsConnector.objects.select_related('organization').filter(id=connector_id, active=True).first()
    if not c or not c.organization.active: s.fail('CHATOPS_AUTH_FAILED', '메신저 요청 서명을 확인할 수 없습니다.', 401)
    event, user, text = _parse(c, headers, raw)
    done = ChatEvent.objects.filter(connector=c, event_id=event).first()
    if done: return {**_reply(c, done.reply), 'duplicate': True}, 200
    words = text.split(' ', 2) if text else []
    command = words[0].lower() if words else 'help'
    person, status, code = None, 'OK', ''
    try:
        reply, person = _run(c, user, command, words[1:], event, request_id)
    except ChatError as exc:
        reply, status, code = exc.message, 'REFUSED', exc.code
    except s.BusinessError as exc:
        reply, status, code = exc.message, 'FAILED', exc.code
    try:
        with transaction.atomic():
            ChatEvent.objects.create(organization=c.organization, connector=c, event_id=event, external_user=user, person=person,
                                     command=command[:20], status=status, error_code=code[:40], reply=reply)
    except IntegrityError:  # the same event processed concurrently: answer with the stored reply
        done = ChatEvent.objects.get(connector=c, event_id=event)
        return {**_reply(c, done.reply), 'duplicate': True}, 200
    return _reply(c, reply), 200


def _linked(c, user):
    link = ChatAccountLink.objects.select_related('person__user', 'person__profile').filter(connector=c, external_user=user, active=True).first()
    if not link: raise ChatError('NOT_LINKED', '연결된 계정이 없습니다. 통합 ITSM의 내 계정 보안에서 연결 코드를 만든 뒤 "link <코드>"를 입력하십시오.')
    p = link.person
    if not (p.active and p.user.is_active):
        _revoke(link, 'PERSON_INACTIVE')
        raise ChatError('LINK_REVOKED', '사용할 수 없는 계정이라 연결을 해제했습니다.')
    p._recent_auth = 0  # messenger commands never count as a recent sign-in: sensitive operations stay refused
    return link, p


def _link(c, user, code):
    with transaction.atomic():
        row = ChatLinkCode.objects.select_for_update().filter(organization=c.organization, code_hash=_hash(code), used_at__isnull=True).first()
        person = row and row.person
        if not row or row.expires_at < timezone.now() or not (person.active and person.user.is_active):
            raise ChatError('INVALID_CODE', '연결 코드가 맞지 않거나 만료되었습니다. 새 코드를 만드십시오.')
        row.used_at = timezone.now()
        row.save(update_fields=['used_at'])
        for old in ChatAccountLink.objects.select_for_update().filter(connector=c, external_user=user, active=True):
            _revoke(old, 'RELINKED')
        link = ChatAccountLink.objects.create(organization=c.organization, connector=c, external_user=user, person=person)
        AuditEvent.objects.create(organization=c.organization, actor=person, action='CHAT_LINKED', entity_type='ChatAccountLink', entity_id=link.id,
                                  before_data={}, after_data={'connector': c.kind, 'external_user': user}, request_id=uuid.uuid4())
    return person


def _url(key, t):
    from .itsm_flow import url
    from .notification_delivery import base_url
    return base_url() + url(key, t.id)


def _find(p, number):
    t = Ticket.objects.filter(organization=p.organization, number__iexact=(number or '').strip()).only('id', 'type').first()
    if not t or t.type not in KEYS: raise ChatError('NOT_FOUND', '그 번호의 건을 찾을 수 없습니다.')
    from .itsm_flow import _load
    try: return t.type, _load(p, t.type, t.id)
    except s.BusinessError: raise ChatError('NOT_FOUND', '그 번호의 건을 찾을 수 없습니다.')


def _line(c, p, key, t):
    from .objects import hidden_keys
    parts = [t.number, STATUS_LABELS.get(t.status, t.status)]
    if c.kind == 'SLACK' and 'title' not in hidden_keys(p, key, t): parts.append(t.title)  # ephemeral reply only
    return ' · '.join(parts) + f' · {_url(key, t)}'


def _run(c, user, command, args, event, request_id):
    if command == 'help': return HELP, None
    if command == 'link':
        if not args: raise ChatError('INVALID_COMMAND', '사용법: link <코드>')
        person = _link(c, user, args[0])
        return f'{person.display_name} 계정과 연결했습니다. "help"로 명령을 확인하십시오.', person
    link, p = _linked(c, user)
    with tenancy.acting(p): return _command(c, link, p, command, args, event, request_id)


def _command(c, link, p, command, args, event, request_id):
    if command == 'unlink':
        _revoke(link, 'USER_UNLINKED')
        AuditEvent.objects.create(organization=p.organization, actor=p, action='CHAT_UNLINKED', entity_type='ChatAccountLink', entity_id=link.id,
                                  before_data={}, after_data={'reason': 'USER_UNLINKED'}, request_id=uuid.uuid4())
        return '연결을 해제했습니다.', p
    if command == 'mine':
        from .catalog import request_query
        rows = [('INCIDENT', t) for t in s.ticket_query(p, True).filter(assignee=p, status__in=OPEN['INCIDENT']).order_by('-created_at')[:10]]
        rows += [('SERVICE_REQUEST', t) for t in request_query(p, 'queue').filter(assignee=p, status__in=OPEN['SERVICE_REQUEST']).order_by('-created_at')[:10]]
        if not rows: return '담당 중인 진행 건이 없습니다.', p
        return '\n'.join(_line(c, p, k, t) for k, t in rows[:15]), p
    if command not in ('show', 'take', 'comment'): raise ChatError('INVALID_COMMAND', '모르는 명령입니다. ' + HELP)
    if not args: raise ChatError('INVALID_COMMAND', f'사용법: {command} <번호>' + (' <내용>' if command == 'comment' else ''))
    key, t = _find(p, args[0])
    if command == 'show':
        extra = []
        if t.group_id: extra.append(f'그룹 {t.group.name}')
        if t.assignee_id: extra.append(f'담당 {t.assignee.display_name}')
        return _line(c, p, key, t) + ('\n' + ' · '.join(extra) if extra else ''), p
    idem = 'chatops-' + hashlib.sha256(f'{c.id}:{event}'.encode()).hexdigest()[:48]
    if command == 'take':
        s.execute(p, 'itsm_assign', {'object': key, 'group_id': str(t.group_id), 'assignee_id': str(p.id), 'expected_version': t.row_version},
                  idem, request_id, str(t.id))
        return f'{t.number} 담당으로 접수했습니다. {_url(key, t)}', p
    body = args[1].strip() if len(args) > 1 else ''
    if not body: raise ChatError('INVALID_COMMAND', '사용법: comment <번호> <내용>')
    op = 'comment' if key == 'INCIDENT' else 'req_comment'
    s.execute(p, op, {'body': body[:5000] + '\n[메신저]', 'visibility': 'INTERNAL', 'expected_version': t.row_version}, idem, request_id, str(t.id))
    return f'{t.number}에 내부 댓글을 남겼습니다.', p


def purge(days=30):
    """Scheduled with the inbound call purge: old events and used or expired link codes."""
    cut = timezone.now() - timedelta(days=days)
    n, _ = ChatEvent.objects.filter(created_at__lt=cut).delete()
    m, _ = ChatLinkCode.objects.filter(created_at__lt=cut).delete()
    return n + m
