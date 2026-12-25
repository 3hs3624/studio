"""Outbound notification delivery: e-mail and messenger channels behind one adapter interface.

The in-app Notification row stays the source of truth for *who* may see an alert (the
creators already apply ticket visibility). This module only fans each new Notification
out to the organization's active channels and delivers them from a worker, outside the
HTTP request. Adding a messenger means adding one adapter to ADAPTERS.

Privacy: personal channels (e-mail, KakaoWork) go to the recipient, who already passed
the visibility check, so they may carry the ticket title. Shared channels (Slack, Teams,
generic webhook) post into a room whose members are unknown, so they carry only the
ticket number, the alert label and a link; the title stays behind the login.
"""
import hashlib, hmac, json, re, time
from datetime import timedelta
from django.conf import settings
from django.core.mail import send_mail
from django.db import transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone
from .models import Notification, NotificationChannel, NotificationDelivery, NOTIFICATION_CHANNEL_KINDS
from .integrations.transport import request as http_request, seal, unseal, address, TransportError
from . import mail_rules, services as s

MAX_ATTEMPTS = 5  # default of system property notification.max_attempts
EVENT_KINDS = ['SLA', 'APPROVAL_REQUESTED', 'APPROVAL_DECIDED', 'REQUEST_READY', 'REQUEST_FULFILLED', 'REQUEST_CANCELLED', 'TEMPLATE', 'CONTRACT_EXPIRY', 'REPORT_READY', 'INCIDENT_BROADCAST', 'WORK_ASSIGNED', 'RECORD_NOTICE', 'SLM_ALERT']
KAKAOWORK_URL = 'https://api.kakaowork.com/v1/messages.send_by_email'


class DeliveryError(Exception):
    def __init__(self, code, retryable=False):
        self.code = code; self.retryable = retryable; super().__init__(code)


def base_url():
    return getattr(settings, 'STUDIO_BASE_URL', '').rstrip('/')


def record_number(notification):
    """Number of the ticket, problem or change the notification is about; '' when it is about none of them."""
    if notification.ticket_id: return notification.ticket.number
    from .models import ChangeRequest, Problem
    model = {'PROBLEM': Problem, 'CHANGE': ChangeRequest}.get(notification.object_key)
    if model is None or notification.object_id is None: return ''
    return model.objects.filter(organization_id=notification.organization_id, id=notification.object_id).values_list('number', flat=True).first() or ''


def message(notification):
    """Channel-neutral content. `personal` carries the title; `shared` never does."""
    if notification.kind == 'TEMPLATE':
        # Template subject/body may contain personal data: only personal channels receive them;
        # shared rooms get the template name and the link, which re-checks visibility after login.
        link = base_url() + notification.link if base_url() and notification.link.startswith('/') else notification.link
        name = notification.template.name
        return {'kind': 'TEMPLATE', 'label': name, 'number': notification.object_key, 'url': link,
                'subject': f'[통합 ITSM] {notification.subject}', 'personal': f'{notification.subject}\n\n{notification.body}\n{link}',
                'shared': f'{name}\n{link}'}
    if notification.kind in ('INCIDENT_BROADCAST', 'WORK_ASSIGNED', 'RECORD_NOTICE'):
        # Shared rooms get only the incident number, the label and the link; the title stays in personal content.
        link = base_url() + notification.link if base_url() else notification.link
        number = record_number(notification)
        label = {'INCIDENT_BROADCAST': '장애 전파', 'WORK_ASSIGNED': '업무 배정'}.get(notification.kind, '처리 안내')
        return {'kind': notification.kind, 'label': label, 'number': number, 'url': link,
                'subject': f'[통합 ITSM] {notification.subject}', 'personal': f'{notification.subject}\n\n{notification.body}\n{link}',
                'shared': f'[{label}] {number}\n{link}'}
    if notification.kind in ('CONTRACT_EXPIRY', 'REPORT_READY', 'SLM_ALERT'):
        # Recipients hold the capability; shared rooms get only the subject (contract code / report name / SLA code) and link.
        link = base_url() + notification.link if base_url() else notification.link
        return {'kind': notification.kind, 'label': {'CONTRACT_EXPIRY': '계약 만료 예정', 'SLM_ALERT': 'SLA KPI 경보'}.get(notification.kind, '보고서 준비'), 'number': notification.subject, 'url': link,
                'subject': f'[통합 ITSM] {notification.subject}', 'personal': f'{notification.subject}\n\n{notification.body}\n{link}',
                'shared': f'{notification.subject}\n{link}'}
    from .secret_incidents import title
    from .sla import notification_data
    data = notification_data(notification)
    link = base_url() + data['ticket_url'] if base_url() else data['ticket_url']
    number = notification.ticket.number
    return {
        'kind': notification.kind, 'label': data['label'], 'number': number, 'url': link,
        'subject': f'[통합 ITSM] {data["label"]} · {number}',
        'personal': f'{data["label"]}\n{number} {title(notification.ticket)}\n{link}',
        'shared': f'{data["label"]} · {number}\n{link}',
    }


# ---- adapters: send(channel, config, recipient, content) -> None, raise DeliveryError ----

def _post_json(channel, url, payload, headers=None):
    body = payload if isinstance(payload, bytes) else json.dumps(payload, ensure_ascii=False).encode()
    try:
        _, response, _ = http_request(channel.organization, 'POST', url,
                                      {'Content-Type': 'application/json', **(headers or {})}, body, 10)
    except TransportError as exc:
        raise DeliveryError(exc.code + (f'_{exc.status}' if exc.status else ''), exc.retryable) from None
    return response


def send_email(channel, config, recipient, content):
    email = getattr(getattr(recipient, 'profile', None), 'email', '') if recipient else ''
    if not email:
        raise DeliveryError('NO_EMAIL')
    try:
        send_mail(content['subject'], content['personal'], None, [email], fail_silently=False)
    except Exception as exc:  # SMTP errors may echo addresses; keep the class name only.
        raise DeliveryError('SMTP_' + type(exc).__name__[:60], True) from None


def send_slack(channel, config, recipient, content):
    _post_json(channel, config['url'], {'text': content['shared']})


def send_teams(channel, config, recipient, content):
    # Teams "Workflows" webhook (Power Automate) expects an Adaptive Card attachment;
    # the retired Office 365 connector MessageCard format is not used.
    card = {'type': 'AdaptiveCard', '$schema': 'http://adaptivecards.io/schemas/adaptive-card.json', 'version': '1.4',
            'body': [{'type': 'TextBlock', 'text': content['label'], 'weight': 'Bolder', 'wrap': True},
                     {'type': 'TextBlock', 'text': content['number'], 'wrap': True}],
            'actions': [{'type': 'Action.OpenUrl', 'title': '열기', 'url': content['url']}] if content['url'].startswith('https://') else []}
    _post_json(channel, config['url'], {'type': 'message', 'attachments': [
        {'contentType': 'application/vnd.microsoft.card.adaptive', 'content': card}]})


def send_kakaowork(channel, config, recipient, content):
    email = getattr(getattr(recipient, 'profile', None), 'email', '') if recipient else ''
    if not email:
        raise DeliveryError('NO_EMAIL')
    response = _post_json(channel, KAKAOWORK_URL, {'email': email, 'text': content['personal']},
                          {'Authorization': 'Bearer ' + config['app_key']})
    try:
        result = json.loads(response)
    except ValueError:
        raise DeliveryError('KAKAOWORK_BAD_RESPONSE', True) from None
    if not result.get('success'):
        code = str((result.get('error') or {}).get('code', 'unknown'))[:40]
        raise DeliveryError('KAKAOWORK_' + re.sub(r'[^A-Za-z0-9_]', '', code).upper(), code in ('rate_limited', 'internal_error'))


def send_webhook(channel, config, recipient, content):
    payload = {'event': 'notification', 'kind': content['kind'], 'label': content['label'],
               'ticket_number': content['number'], 'url': content['url'], 'sent_at': timezone.now().isoformat()}
    body = json.dumps(payload, ensure_ascii=False, separators=(',', ':'))
    stamp = str(int(time.time()))
    signature = hmac.new(config['signing_secret'].encode(), (stamp + '.' + body).encode(), hashlib.sha256).hexdigest()
    # Send exactly the bytes that were signed so receivers can verify timestamp + '.' + raw body.
    _post_json(channel, config['url'], body.encode(), {'X-Studio-Timestamp': stamp, 'X-Studio-Signature': 'sha256=' + signature})


def sms_text(content):
    """Short personal text: subject and link only (body text stays behind the login). Returns (type, text)."""
    text = content['subject'].replace('[통합 ITSM] ', '[ITSM] ') + ('\n' + content['url'] if content['url'] else '')
    text = text[:1000]
    return ('SMS' if len(text.encode('cp949', 'replace')) <= 90 else 'LMS'), text


def send_sms(channel, config, recipient, content):
    """Generic HTTPS SMS gateway (ADR-025): JSON {to, from, type, text} with a Bearer API key. Provider-specific
    formats (NHN Cloud, Aligo, ...) go through a relay or an additional adapter."""
    from .cti import normalize
    phone = normalize(getattr(getattr(recipient, 'profile', None), 'phone', '') if recipient else '')
    if not 9 <= len(phone) <= 15:
        raise DeliveryError('NO_PHONE')
    kind, text = sms_text(content)
    _post_json(channel, config['url'], {'to': phone, 'from': config['sender'], 'type': kind, 'text': text},
               {'Authorization': 'Bearer ' + config['api_key']})


ADAPTERS = {
    # kind: (label, personal?, required secret fields, sender)
    'EMAIL': ('이메일', True, set(), send_email),
    'KAKAOWORK': ('카카오워크', True, {'app_key'}, send_kakaowork),
    'SLACK': ('Slack', False, {'url'}, send_slack),
    'TEAMS': ('Microsoft Teams', False, {'url'}, send_teams),
    'WEBHOOK': ('일반 웹훅', False, {'url', 'signing_secret'}, send_webhook),
    'SMS': ('문자(SMS·LMS)', True, {'url', 'api_key', 'sender'}, send_sms),
}
assert set(ADAPTERS) == set(NOTIFICATION_CHANNEL_KINDS)


def personal(kind):
    return ADAPTERS[kind][1]


# ---- fan-out ----

def dedupe_key(channel, notification):
    if personal(channel.kind):
        return 'P:' + str(notification.id)
    source = notification.dispatch_key if notification.kind in ('TEMPLATE', 'CONTRACT_EXPIRY', 'REPORT_READY', 'INCIDENT_BROADCAST', 'WORK_ASSIGNED', 'RECORD_NOTICE', 'SLM_ALERT') else notification.alert_id or notification.event_id
    return f'S:{notification.kind}:{source}'


def enqueue(notification):
    channels = NotificationChannel.objects.filter(organization_id=notification.organization_id, active=True)
    for channel in channels:
        if channel.event_kinds and notification.kind not in channel.event_kinds:
            continue
        NotificationDelivery.objects.get_or_create(channel=channel, dedupe_key=dedupe_key(channel, notification),
            defaults=dict(organization_id=notification.organization_id, notification=notification, next_attempt_at=mail_rules.send_at(notification, channel) if channel.kind == 'EMAIL' else None))


@receiver(post_save, sender=Notification, dispatch_uid='desk.notification_fanout')
def fanout(sender, instance, created, raw=False, **kwargs):
    if created and not raw:
        enqueue(instance)


# ---- worker ----

def deliver(delivery, others=()):
    """`others`: waiting e-mails to the same person that go out in the same mail (mail_rules)."""
    channel = delivery.channel
    notification = delivery.notification
    recipient = notification.recipient
    if not channel.active:
        raise DeliveryError('CHANNEL_INACTIVE')
    if not (recipient.active and recipient.user.is_active):
        raise DeliveryError('RECIPIENT_INACTIVE')
    if personal(channel.kind):
        # Access may have changed since the alert was queued (group removal, request scope):
        # re-run the inbox visibility rule before any title leaves the system.
        from .sla import visible_notifications
        if not visible_notifications(recipient).filter(id=notification.id).exists():
            raise DeliveryError('NOT_VISIBLE')
    content = message(notification)
    if channel.kind == 'EMAIL':
        if mail_rules.refused(notification): raise DeliveryError('MAIL_OFF')
        if others: content = mail_rules.together([content, *(message(d.notification) for d in others)])
    config = unseal(channel.encrypted_config) if channel.encrypted_config else {}
    ADAPTERS[channel.kind][3](channel, config, recipient if personal(channel.kind) else None, content)


def _shown(delivery):
    from .sla import visible_notifications
    return visible_notifications(delivery.notification.recipient).filter(id=delivery.notification_id).exists()


def process_one(delivery_id):
    with transaction.atomic():
        # Lock only the delivery row: Notification.alert is nullable, and PostgreSQL rejects
        # FOR UPDATE on the nullable side of an outer join. Related rows are read afterwards.
        delivery = NotificationDelivery.objects.select_for_update(skip_locked=True, of=('self',)).filter(id=delivery_id).first()
        now = timezone.now()
        if not delivery or delivery.status != 'PENDING' or (delivery.next_attempt_at and delivery.next_attempt_at > now):
            return None
        delivery.attempts += 1
        from .metadata import prop
        email = delivery.channel.kind == 'EMAIL'
        chosen = mail_rules.attempts(delivery.organization) if email else None
        max_attempts = chosen[0] if chosen else prop(delivery.organization, 'notification.max_attempts')
        wait = lambda: timedelta(minutes=chosen[1][min(delivery.attempts, len(chosen[1])) - 1] if chosen else min(2 ** delivery.attempts, 60))
        others = [d for d in mail_rules.siblings(delivery, now) if _shown(d)] if email else []
        try:
            deliver(delivery, others)
            for d in others:
                d.status, d.sent_at, d.attempts, d.next_attempt_at = 'SENT', now, 1, None
                d.save()
            delivery.status = 'SENT'; delivery.sent_at = now; delivery.last_error = ''; delivery.next_attempt_at = None
        except DeliveryError as exc:
            delivery.last_error = exc.code[:80]
            if exc.code in ('NO_EMAIL', 'MAIL_OFF', 'CHANNEL_INACTIVE', 'RECIPIENT_INACTIVE', 'NOT_VISIBLE'):
                delivery.status = 'SKIPPED'
            elif exc.retryable and delivery.attempts < max_attempts:
                delivery.next_attempt_at = now + wait()
            else:
                delivery.status = 'FAILED'; delivery.next_attempt_at = None
        except Exception as exc:  # unexpected adapter bug: keep the class name, retry with backoff
            delivery.last_error = type(exc).__name__[:80]
            if delivery.attempts < max_attempts:
                delivery.next_attempt_at = now + wait()
            else:
                delivery.status = 'FAILED'
        delivery.save()
        return delivery


def drain(limit=100):
    now = timezone.now()
    ids = list(NotificationDelivery.objects.filter(status='PENDING')
               .filter(Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=now))
               .order_by('created_at').values_list('id', flat=True)[:limit])
    return sum(1 for i in ids if (d := process_one(i)) and d.status == 'SENT')


# ---- console commands (ntf_*) ----

def authorize(actor, operation, target):
    from .permissions import require
    from .security_policy import require_recent
    require(actor, 'integration.manage')
    require_recent(actor)


def channel_for(actor, target):
    value = NotificationChannel.objects.filter(organization=actor.organization, id=s.identifier(target)).first()
    if not value:
        s.fail('NOT_FOUND', '알림 채널을 찾을 수 없습니다.', 404)
    return value


def validate_config(actor, kind, config):
    names = ADAPTERS[kind][2]
    if not isinstance(config, dict) or set(config) - names or any(
            not isinstance(v, str) or not v or len(v) > 2048 or any(c in v for c in '\r\n') for v in config.values()) or set(config) != names:
        s.fail('INVALID_CHANNEL', '채널 설정 항목을 확인하십시오.')
    urls = [config['url']] if 'url' in config else [KAKAOWORK_URL] if kind == 'KAKAOWORK' else []
    for url in urls:
        try:
            address(actor.organization, url, False)
        except TransportError:
            s.fail('HOST_NOT_ALLOWED', 'HTTPS 주소의 호스트를 API · 데이터 연계 > 허용 호스트에 먼저 등록하십시오.')


def mutate(actor, operation, data, request_id, target):
    if operation == 'ntf_channel':
        s.check_fields(data, ['name', 'kind', 'active', 'event_kinds', 'config', 'expected_version', 'reason'],
                       ['name', 'kind', 'active', 'event_kinds', 'expected_version', 'reason'])
        reason = s.text(data, 'reason', 500)
        if data['kind'] not in ADAPTERS or type(data['active']) is not bool:
            s.fail('INVALID_CHANNEL', '채널 유형과 사용 여부를 확인하십시오.')
        if not isinstance(data['event_kinds'], list) or set(data['event_kinds']) - set(EVENT_KINDS):
            s.fail('INVALID_CHANNEL', '알림 종류를 확인하십시오.')
        value = channel_for(actor, target) if target else None
        if data['expected_version'] != (value.row_version if value else 0):
            s.fail('VERSION_CONFLICT', '알림 채널이 변경되었습니다.', 409)
        if value and value.kind != data['kind']:
            s.fail('INVALID_CHANNEL', '채널 유형은 바꿀 수 없습니다. 새 채널을 만드십시오.')
        if not value:
            value = NotificationChannel(organization=actor.organization, kind=data['kind'], updated_by=actor, row_version=0)
        name = s.text(data, 'name', 100)
        if NotificationChannel.objects.filter(organization=actor.organization, name=name).exclude(id=value.id).exists():
            s.fail('DUPLICATE_NAME', '같은 이름의 채널이 있습니다.', 409)
        config = data.get('config')
        if config is None:
            if ADAPTERS[data['kind']][2] and not value.encrypted_config:
                s.fail('SECRET_REQUIRED', '채널 연결 정보를 입력하십시오.')
        else:
            if isinstance(config, dict) and value.encrypted_config:  # blank field = keep the stored value
                stored = unseal(value.encrypted_config)
                config = {k: (v or stored.get(k, '')) for k, v in config.items()}
            validate_config(actor, data['kind'], config)
            value.encrypted_config = seal(config) if config else ''
        value.name = name; value.active = data['active']; value.event_kinds = sorted(set(data['event_kinds']))
        value.updated_by = actor; value.row_version += 1; value.save()
        s.record(actor, value, 'NOTIFICATION_CHANNEL_CHANGED', request_id,
                 after={'kind': value.kind, 'active': value.active, 'event_kinds': value.event_kinds, 'reason': reason})
        return {'id': str(value.id), 'version': value.row_version}, 200
    if operation == 'ntf_test':
        s.check_fields(data, ['reason'], [])
        value = channel_for(actor, target)
        config = unseal(value.encrypted_config) if value.encrypted_config else {}
        content = {'kind': 'TEST', 'label': '테스트 알림', 'number': 'TEST', 'url': base_url() + '/notifications' if base_url() else '/notifications',
                   'subject': '[통합 ITSM] 알림 채널 테스트', 'personal': f'{value.name} 채널 테스트 알림입니다.', 'shared': f'{value.name} 채널 테스트 알림입니다.'}
        try:
            ADAPTERS[value.kind][3](value, config, actor if personal(value.kind) else None, content)
            result = {'status': 'SENT'}
        except DeliveryError as exc:
            result = {'status': 'FAILED', 'error': exc.code}
        s.record(actor, value, 'NOTIFICATION_CHANNEL_TESTED', request_id, after=result)
        return result, 200
    s.fail('INVALID_OPERATION', '지원하지 않는 작업입니다.')
