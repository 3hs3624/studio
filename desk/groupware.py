"""Groupware approval bridge (ADR-026).

Outbound: the worker finds pending studio approvals (service request approvers, change approvers of the
current round), records one GroupwareApproval per approver and posts an approval document to the
organization's groupware endpoint. The body is signed with HMAC-SHA256 over ``timestamp + '.' + body``
(same scheme as the generic webhook channel). Failed posts are retried with backoff up to MAX_ATTEMPTS.

Inbound: the groupware posts the decision to ``/api/groupware/<connector id>/decision`` signed the same way
(timestamp within 5 minutes). The decision is applied by the normal business command executed *as the
designated approver*, so every rule (approval authority, state, freeze windows) is re-checked; the
groupware cannot decide for anyone else, and the approver named in the callback must match.
Approvals decided or closed in studio first are reported back as ``ALREADY_CLOSED``.
"""
import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import services as s
from .models import (ChangeApproval, GroupwareApproval, GroupwareConnector, Organization, Person, RequestApproval)

MAX_ATTEMPTS = 6
BATCH = 20


def can_manage(p): return s.has_permission(p, 'integration.manage')


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '그룹웨어 연계는 연계 관리자가 설정합니다.', 403)


def connector_data(c):
    return dict(id=str(c.id), url=c.url, active=c.active, version=c.row_version, callback=f'/api/groupware/{c.id}/decision')


def approval_data(a):
    target = a.ticket if a.kind == 'REQUEST' else a.change
    return dict(id=str(a.id), kind=a.kind, number=getattr(target, 'number', ''), approver=s.person_data(a.approver), round=a.round,
                status=a.status, decision=a.decision, external_id=a.external_id, attempts=a.attempts, last_error=a.last_error,
                updated_at=a.updated_at.isoformat())


def save(p, data, request_id, target):
    """Create or update the organization's connector. The secret is write-only (sealed, never returned)."""
    _require(p)
    from .integrations.transport import seal, address, TransportError
    s.check_fields(data, ['url', 'secret', 'active', 'expected_version'], ['url', 'active', 'expected_version'])
    c = GroupwareConnector.objects.select_for_update().filter(organization=p.organization).first()
    if data['expected_version'] != (c.row_version if c else 0): s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
    url = s.text(data, 'url', 500)
    try: address(p.organization, url, False)
    except TransportError: s.fail('HOST_NOT_ALLOWED', 'HTTPS 주소의 호스트를 API · 데이터 연계 > 허용 호스트에 먼저 등록하십시오.')
    if type(data['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
    secret = data.get('secret')
    if secret is not None and (not isinstance(secret, str) or not 16 <= len(secret) <= 200):
        s.fail('INVALID_SECRET', '서명 비밀값은 16~200자입니다.')
    if not c and not secret: s.fail('INVALID_SECRET', '처음 저장할 때는 서명 비밀값이 필요합니다.')
    before = connector_data(c) if c else {}
    if not c: c = GroupwareConnector(organization=p.organization, updated_by=p, row_version=0)
    c.url, c.active, c.updated_by = url, data['active'], p
    if secret: c.encrypted_secret = seal({'secret': secret})
    c.row_version += 1
    c.save()
    s.record(p, c, 'GROUPWARE_CONNECTOR_SAVED', request_id, before=before, after={**connector_data(c), 'secret_changed': bool(secret)})
    return connector_data(c), 200


OPS = {'gw_save': save}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    _require(p)


def replay(p, op, data, result, target):
    _require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


def _secret(c):
    from .integrations.transport import unseal
    return unseal(c.encrypted_secret)['secret']


def sign(secret, stamp, body):
    return 'sha256=' + hmac.new(secret.encode(), stamp.encode() + b'.' + body, hashlib.sha256).hexdigest()


# ---- outbound -------------------------------------------------------------------------------------------

def _discover(org):
    """Queue a row for every pending approval of this organization that has none yet."""
    from .catalog import without_own_flow
    from .change_control import current_round
    # Workflow-managed requests are approved in the workflow inbox, not through req_decision: not mirrored.
    from .approval_lines import running
    # A request on an approval line has several approvers in turn: it is decided in studio.
    pending = RequestApproval.objects.filter(organization=org, status='PENDING', ticket__status='PENDING_APPROVAL').exclude(ticket_id__in=running('SERVICE_REQUEST')).filter(without_own_flow('ticket__service_request__catalog_version__'))
    from django.db.models import Count, Exists, OuterRef, Subquery
    from django.db.models.functions import Coalesce
    from .models import ApprovalDecision
    # a returned and registered again request (ADR-070) is asked once more: every decision ends a round
    decided = ApprovalDecision.objects.filter(approval=OuterRef('pk')).order_by().values('approval').annotate(n=Count('id')).values('n')
    pending = pending.annotate(turn=Coalesce(Subquery(decided), 0) + 1)
    mirrored = GroupwareApproval.objects.filter(kind='REQUEST', ticket_id=OuterRef('ticket_id'), approver_id=OuterRef('approver_id'), round=OuterRef('turn'))
    for a in pending.exclude(Exists(mirrored)).select_related('ticket')[:200]:
        GroupwareApproval.objects.get_or_create(organization=org, kind='REQUEST', ticket=a.ticket, round=a.turn, approver_id=a.approver_id)
    mirrored = GroupwareApproval.objects.filter(kind='CHANGE', change_id=OuterRef('change_id'), round=OuterRef('round'), approver_id=OuterRef('approver_id'))
    rows = ChangeApproval.objects.filter(organization=org, decision='PENDING', change__status__in=['APPROVAL', 'POST_APPROVAL']).exclude(Exists(mirrored)).select_related('change')[:200]
    for a in rows:
        if a.round == current_round(a.change):
            GroupwareApproval.objects.get_or_create(organization=org, kind='CHANGE', change=a.change, round=a.round, approver_id=a.approver_id)


def _document(a):
    base = getattr(settings, 'STUDIO_BASE_URL', '').rstrip('/')
    if a.kind == 'REQUEST':
        t = a.ticket
        title, number, url = t.title, t.number, f'/portal/requests/{t.id}'
    else:
        t = a.change
        title, number, url = t.title, t.number, f'/work/changes/{t.id}'
    profile = getattr(a.approver, 'profile', None)
    return {'ref': str(a.id), 'kind': a.kind, 'round': a.round, 'number': number, 'title': title, 'url': base + url,
            'approver': {'employee_id': getattr(profile, 'employee_id', ''), 'email': getattr(profile, 'email', '')},
            'callback': base + f'/api/groupware/{a.organization.groupware.id}/decision', 'sent_at': timezone.now().isoformat()}


def _still_pending(a):
    if a.kind == 'REQUEST':
        found = RequestApproval.objects.filter(ticket=a.ticket, approver=a.approver, status='PENDING').first()
        return found is not None and found.decisions.count() + 1 == a.round
    return ChangeApproval.objects.filter(change=a.change, round=a.round, approver=a.approver, decision='PENDING', change__status__in=['APPROVAL', 'POST_APPROVAL']).exists()


def send_one(a):
    from .integrations.transport import request as http_request, TransportError
    c = a.organization.groupware
    if not _still_pending(a):
        a.status = 'CLOSED'; a.save(update_fields=['status', 'updated_at']); return
    body = json.dumps(_document(a), ensure_ascii=False, separators=(',', ':')).encode()
    stamp = str(int(time.time()))
    a.attempts += 1
    try:
        _, payload, _ = http_request(a.organization, 'POST', c.url, {'Content-Type': 'application/json', 'X-Studio-Timestamp': stamp,
                                                                       'X-Studio-Signature': sign(_secret(c), stamp, body)}, body, 10)
    except TransportError as exc:
        a.last_error = (exc.code + (f'_{exc.status}' if exc.status else ''))[:100]
        if exc.retryable and a.attempts < MAX_ATTEMPTS:
            a.next_attempt_at = timezone.now() + timedelta(minutes=2 ** a.attempts)
        else:
            a.status = 'FAILED'
        a.save(); return
    try: document = json.loads(payload or b'{}')
    except ValueError: document = {}
    a.external_id = str(document.get('document_id', ''))[:200] if isinstance(document, dict) else ''
    a.status, a.last_error, a.next_attempt_at = 'SENT', '', None
    a.save()


def run_due():
    """Worker hook: queue new approvals and post due ones. Returns the number of rows handled."""
    handled = 0
    for c in GroupwareConnector.objects.filter(active=True, organization__active=True).select_related('organization'):
        with transaction.atomic():
            _discover(c.organization)
            # Approvals decided, cancelled or superseded in studio: close their mirrored documents.
            for a in GroupwareApproval.objects.filter(organization=c.organization, status__in=['QUEUED', 'SENT']).select_related('ticket', 'change')[:200]:
                # Conditional update: a callback that already recorded DECIDED must not be overwritten.
                if not _still_pending(a):
                    handled += GroupwareApproval.objects.filter(id=a.id, status__in=['QUEUED', 'SENT']).update(
                        status='CLOSED', updated_at=timezone.now())
        due = (GroupwareApproval.objects.filter(organization=c.organization, status='QUEUED')
               .filter(models_q_due()).select_related('organization__groupware', 'ticket', 'change', 'approver__profile')[:BATCH])
        for a in due:
            with transaction.atomic():
                a = GroupwareApproval.objects.select_for_update(skip_locked=True, of=('self',)).filter(id=a.id, status='QUEUED').filter(models_q_due()).first()
                if a: send_one(a); handled += 1
    return handled


def models_q_due():
    from django.db.models import Q
    return Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now())


# ---- inbound --------------------------------------------------------------------------------------------

def receive(connector_id, headers, raw, request_id):
    c = GroupwareConnector.objects.select_related('organization').filter(id=connector_id, active=True).first()
    stamp, signature = headers.get('X-Studio-Timestamp', ''), headers.get('X-Studio-Signature', '')
    try: recent = abs(time.time() - int(stamp)) <= 300
    except ValueError: recent = False
    if not c or not c.organization.active or not recent or not constant_time_compare(sign(_secret(c), stamp, raw), signature):
        s.fail('GROUPWARE_AUTH_FAILED', '그룹웨어 회신 서명을 확인할 수 없습니다.', 401)
    data = json.loads(raw)
    if not isinstance(data, dict): s.fail('INVALID_SCHEMA', 'JSON 객체가 필요합니다.')
    s.check_fields(data, ['ref', 'decision', 'reason', 'approver'], ['ref', 'decision', 'approver'])
    if data['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_DECISION', 'decision은 APPROVE 또는 REJECT입니다.')
    reason = data.get('reason') or ''
    if not isinstance(reason, str) or len(reason) > 5000: s.fail('INVALID_FIELD', 'reason을 확인하십시오.')
    try: ref = uuid.UUID(str(data['ref']))
    except ValueError: s.fail('NOT_FOUND', '결재 문서를 찾을 수 없습니다.', 404)
    with transaction.atomic():
        Organization.objects.select_for_update().get(pk=c.organization_id)
        a = GroupwareApproval.objects.select_for_update(of=('self',)).select_related('approver__profile', 'ticket', 'change').filter(id=ref, organization=c.organization).first()
        if not a: s.fail('NOT_FOUND', '결재 문서를 찾을 수 없습니다.', 404)
        claimed = data['approver'] if isinstance(data['approver'], dict) else {}
        profile = getattr(a.approver, 'profile', None)
        matches = ((claimed.get('employee_id') and profile and profile.employee_id and claimed['employee_id'] == profile.employee_id) or
                   (claimed.get('email') and profile and profile.email and str(claimed['email']).lower() == profile.email.lower()))
        if not matches: s.fail('APPROVER_MISMATCH', '지정된 승인자의 결재가 아닙니다.', 403)
        if a.status == 'DECIDED':
            if a.decision == data['decision']: return {**approval_data(a), 'duplicate': True}, 200
            s.fail('ALREADY_CLOSED', '이미 다른 결정이 반영된 결재입니다.', 409)
        if not _still_pending(a):  # the worker sweep marks the row CLOSED
            s.fail('ALREADY_CLOSED', '이미 처리되었거나 취소된 결재입니다.', 409)
        approver = Person.objects.select_related('user').get(id=a.approver_id)
        key = 'groupware-' + hashlib.sha256(f'{a.id}:{data["decision"]}'.encode()).hexdigest()[:48]
        note = (reason + '\n' if reason else '') + '[그룹웨어 결재]'
        if a.kind == 'REQUEST':
            t = a.ticket
            s.execute(approver, 'req_decision', {'decision': data['decision'], 'reason': note, 'expected_version': t.row_version}, key, request_id, str(t.id))
        else:
            ch = a.change
            s.execute(approver, 'chg_decide', {'decision': data['decision'], 'reason': note, 'expected_version': ch.row_version}, key, request_id, str(ch.id))
        a.status, a.decision = 'DECIDED', data['decision']
        a.save(update_fields=['status', 'decision', 'updated_at'])
        return approval_data(a), 200
