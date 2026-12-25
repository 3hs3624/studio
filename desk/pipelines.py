"""Deployment pipeline integration: Jenkins jobs and GitHub Actions workflows (ADR-027).

Outbound: the assignee of an in-progress change work order starts a registered pipeline. The command only
queues a PipelineRun; the platform worker posts it (no network I/O inside a business transaction):

* Jenkins: ``POST <job url>/buildWithParameters`` with Basic auth (user + API token) and the form parameters
  STUDIO_RUN, STUDIO_CHANGE, STUDIO_WORK_ORDER.
* GitHub: ``POST <.../actions/workflows/<id>/dispatches>`` with a bearer token and
  ``{"ref": ..., "inputs": {"studio_run", "studio_change", "studio_work_order"}}``.

Inbound: ``/api/pipeline/<connector id>/event`` takes status callbacks.

* GitHub ``workflow_run`` webhooks, verified with ``X-Hub-Signature-256`` (HMAC-SHA256 over the raw body).
  The run is matched by the studio run id in the workflow's ``run-name`` (display_title), because the
  webhook does not carry dispatch inputs.
* Jenkins (or any other tool): ``{"run", "status", "url"}`` signed with the studio scheme
  (``X-Studio-Timestamp`` + ``X-Studio-Signature`` over ``timestamp + '.' + body``, 5 minute window).

A finished run is final: later callbacks are acknowledged as duplicates and change nothing. A pipeline result
never completes the work order by itself; the assignee records the work result.
"""
import base64
import hashlib
import hmac
import json
import re
import time
from datetime import timedelta
from urllib.parse import urlencode, urlsplit

from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import services as s
from .models import PIPELINE_KINDS, PipelineConnector, PipelineRun

MAX_ATTEMPTS = 5
BATCH = 20
ACTIVE = ['QUEUED', 'TRIGGERED', 'RUNNING']
FINAL = ['SUCCESS', 'FAILURE', 'CANCELLED', 'ERROR']
LABELS = {'QUEUED': '요청 대기', 'TRIGGERED': '실행 요청됨', 'RUNNING': '실행 중', 'SUCCESS': '성공', 'FAILURE': '실패',
          'CANCELLED': '취소', 'ERROR': '요청 실패', 'UNKNOWN': '요청 결과 불명 · 파이프라인에서 확인'}
# Only explicit refusals are resent. Any other failure may have reached the pipeline after it accepted the
# request (lost response, gateway error), and resending would start a second deployment: UNKNOWN instead.
RESEND_STATUSES = (429, 503)
KIND_LABELS = {'JENKINS': 'Jenkins', 'GITHUB': 'GitHub Actions'}
CODE = re.compile(r'^[A-Z][A-Z0-9_]{1,39}$')
UUID = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
GITHUB_PATH = re.compile(r'^(/api/v3)?/repos/[^/]+/[^/]+/actions/workflows/[^/]+/dispatches$')
JENKINS_STATUS = {'STARTED': 'RUNNING', 'RUNNING': 'RUNNING', 'SUCCESS': 'SUCCESS', 'FAILURE': 'FAILURE', 'UNSTABLE': 'FAILURE',
                  'ABORTED': 'CANCELLED', 'NOT_BUILT': 'CANCELLED'}


def can_manage(p): return s.has_permission(p, 'integration.manage')


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', '배포 파이프라인은 연계 관리자가 등록합니다.', 403)


def connector_data(c):
    return dict(id=str(c.id), code=c.code, name=c.name, kind=c.kind, kind_label=KIND_LABELS[c.kind], url=c.url, ref=c.ref, active=c.active,
                version=c.row_version, callback=f'/api/pipeline/{c.id}/event')


def run_data(r):
    return dict(id=str(r.id), pipeline={'id': str(r.connector_id), 'code': r.connector.code, 'name': r.connector.name}, status=r.status,
                status_label=LABELS[r.status], external_url=r.external_url, attempts=r.attempts, last_error=r.last_error,
                requested_by=s.person_data(r.requested_by), created_at=r.created_at.isoformat(),
                finished_at=r.finished_at.isoformat() if r.finished_at else None,
                work_order={'id': str(r.work_order_id), 'number': r.work_order.number})


# ---- connector settings ---------------------------------------------------------------------------------

def save(p, data, request_id, target):
    """Create (no target) or update a pipeline. Credentials are write-only: sealed, never returned."""
    _require(p)
    from .integrations.transport import seal, unseal, address, TransportError
    s.check_fields(data, ['code', 'name', 'kind', 'url', 'ref', 'user', 'token', 'secret', 'active', 'expected_version'],
                   ['name', 'url', 'active', 'expected_version'] + ([] if target else ['code', 'kind']))
    if target:
        c = PipelineConnector.objects.select_for_update().filter(organization=p.organization, id=target).first()
        if not c: s.fail('NOT_FOUND', '배포 파이프라인을 찾을 수 없습니다.', 404)
        if data['expected_version'] != c.row_version: s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
        if data.get('kind', c.kind) != c.kind or data.get('code', c.code) != c.code: s.fail('IMMUTABLE_FIELD', '코드와 종류는 바꿀 수 없습니다.')
        before, stored = connector_data(c), unseal(c.encrypted_credentials)
    else:
        if data['expected_version'] != 0: s.fail('VERSION_CONFLICT', '새 파이프라인은 expected_version 0으로 등록합니다.', 409)
        code = s.text(data, 'code', 40)
        if not CODE.match(code): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 2~40자(대문자·숫자·_)입니다.')
        if PipelineConnector.objects.filter(organization=p.organization, code=code).exists(): s.fail('DUPLICATE_CODE', '같은 코드가 있습니다.', 409)
        if data['kind'] not in PIPELINE_KINDS: s.fail('INVALID_KIND', '종류는 JENKINS 또는 GITHUB입니다.')
        c, before, stored = PipelineConnector(organization=p.organization, code=code, kind=data['kind'], row_version=0), {}, {}
    url = s.text(data, 'url', 500)
    try: address(p.organization, url, False)
    except TransportError: s.fail('HOST_NOT_ALLOWED', 'HTTPS 주소의 호스트를 API · 데이터 연계 > 허용 호스트에 먼저 등록하십시오.')
    if c.kind == 'GITHUB' and not GITHUB_PATH.match(urlsplit(url).path):
        s.fail('INVALID_URL', 'GitHub 주소는 .../repos/<소유자>/<저장소>/actions/workflows/<워크플로>/dispatches 형식입니다.')
    ref = (data.get('ref') or '').strip()
    if c.kind == 'GITHUB' and not ref: s.fail('INVALID_REF', 'GitHub 워크플로를 실행할 브랜치(ref)가 필요합니다.')
    if len(ref) > 100: s.fail('INVALID_REF', 'ref는 100자 이내입니다.')
    if type(data['active']) is not bool: s.fail('INVALID_FIELD', 'active는 참/거짓입니다.')
    creds = dict(stored)
    for key, low, high in (('user', 1, 100), ('token', 8, 500), ('secret', 16, 200)):
        value = data.get(key)
        if value in (None, ''): continue
        if not isinstance(value, str) or not low <= len(value) <= high: s.fail('INVALID_SECRET', f'{key} 값의 길이를 확인하십시오 ({low}~{high}자).')
        creds[key] = value
    needed = ['token', 'secret'] + (['user'] if c.kind == 'JENKINS' else [])
    missing = [k for k in needed if not creds.get(k)]
    if missing: s.fail('INVALID_SECRET', '처음 등록할 때는 ' + ', '.join(missing) + ' 값이 필요합니다.')
    c.name, c.url, c.ref, c.active, c.updated_by = s.text(data, 'name', 100), url, ref if c.kind == 'GITHUB' else '', data['active'], p
    c.encrypted_credentials = seal(creds)
    c.row_version += 1
    c.save()
    s.record(p, c, 'PIPELINE_SAVED', request_id, before=before,
             after={**connector_data(c), 'credentials_changed': sorted(k for k in ('user', 'token', 'secret') if data.get(k))})
    return connector_data(c), 201 if not before else 200


# ---- run request ----------------------------------------------------------------------------------------

def pipelines_for(p):
    return PipelineConnector.objects.filter(organization=p.organization, active=True).order_by('code')


def _running(w):
    """The record of the work order is being worked on; a change also needs its approved start time to have come."""
    from .change_work import RUNNING, window_open
    if not w.change_id: return w.parent.status in RUNNING[w.parent_key]
    c = w.change
    return c.status == 'IMPLEMENTING' or c.status == 'SCHEDULED' and window_open(c)


def can_run(p, w):
    from .change_work import can_do
    return w.status == 'IN_PROGRESS' and _running(w) and can_do(p, w)


def trigger(p, data, request_id, target):
    """Queue a pipeline run for an in-progress work order of an implementing change (op pl_run)."""
    from .change_work import get_work
    s.check_fields(data, ['pipeline_id', 'expected_version'], ['pipeline_id', 'expected_version'])
    w = get_work(p, target, lock=True)
    if data['expected_version'] != w.row_version: s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
    if not can_run(p, w): s.fail('INVALID_STATE', '진행 중인 건의 작업 중인 작업지시를 맡은 작업자만 배포를 실행할 수 있습니다.', 409)
    c = pipelines_for(p).filter(id=s.identifier(data['pipeline_id'])).first()
    if not c: s.fail('NOT_FOUND', '사용 중인 배포 파이프라인을 찾을 수 없습니다.', 404)
    if PipelineRun.objects.filter(work_order=w, connector=c, status__in=ACTIVE).exists():
        s.fail('RUN_IN_PROGRESS', '이 작업지시에서 같은 파이프라인이 이미 실행 중입니다.', 409)
    r = PipelineRun.objects.create(organization=p.organization, connector=c, work_order=w, requested_by=p)
    s.record(p, r, 'PIPELINE_RUN_REQUESTED', request_id, after={'pipeline': c.code, 'work_order': w.number, 'change': w.parent.number})
    return run_data(r), 201


OPS = {'pl_save': save, 'pl_run': trigger}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    if op == 'pl_save': _require(p)
    else:
        from .change_work import get_work
        get_work(p, target)


def replay(p, op, data, result, target):
    if op == 'pl_save': _require(p)
    else:
        from .change_work import get_work
        get_work(p, target)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)


# ---- outbound -------------------------------------------------------------------------------------------

def _credentials(c):
    from .integrations.transport import unseal
    return unseal(c.encrypted_credentials)


def sign(secret, stamp, body):
    return 'sha256=' + hmac.new(secret.encode(), stamp.encode() + b'.' + body, hashlib.sha256).hexdigest()


def github_signature(secret, body):
    return 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def _request(r):
    c, w = r.connector, r.work_order
    creds = _credentials(c)
    params = {'studio_run': str(r.id), 'studio_change': w.parent.number, 'studio_work_order': w.number}
    if c.kind == 'JENKINS':
        auth = base64.b64encode(f"{creds['user']}:{creds['token']}".encode()).decode()
        body = urlencode({k.upper(): v for k, v in params.items()}).encode()
        return c.url.rstrip('/') + '/buildWithParameters', {'Content-Type': 'application/x-www-form-urlencoded', 'Authorization': f'Basic {auth}'}, body
    body = json.dumps({'ref': c.ref, 'inputs': params}, separators=(',', ':')).encode()
    return c.url, {'Content-Type': 'application/json', 'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2022-11-28',
                   'Authorization': f"Bearer {creds['token']}", 'User-Agent': 'studio-pipeline'}, body


def send_one(r):
    from .integrations.transport import request as http_request, TransportError
    from .models import ChangeWorkOrder
    if not r.connector.active:
        r.status, r.last_error, r.finished_at = 'ERROR', 'PIPELINE_INACTIVE', timezone.now(); r.save(); return
    # Lock the work order (cancel paths lock it too) and re-check that the deployment may still run: a change or
    # work order cancelled or finished while the request waited must not start a deployment.
    w = ChangeWorkOrder.objects.select_for_update(of=('self',)).select_related('change', 'release', 'ticket').get(id=r.work_order_id)
    if w.status != 'IN_PROGRESS' or not _running(w):
        r.status, r.last_error, r.finished_at = 'CANCELLED', 'WORK_NOT_RUNNABLE', timezone.now(); r.save(); return
    r.work_order = w
    url, headers, body = _request(r)
    r.attempts += 1
    try:
        http_request(r.organization, 'POST', url, headers, body, 10)
    except TransportError as exc:
        r.last_error = (exc.code + (f'_{exc.status}' if exc.status else ''))[:100]
        if exc.retryable and exc.status in RESEND_STATUSES and r.attempts < MAX_ATTEMPTS:
            r.next_attempt_at = timezone.now() + timedelta(minutes=2 ** r.attempts)
        elif exc.retryable:
            r.status, r.next_attempt_at = 'UNKNOWN', None  # a callback can still report the real outcome
        else:
            r.status, r.finished_at = 'ERROR', timezone.now()
        r.save(); return
    r.status, r.last_error, r.next_attempt_at = 'TRIGGERED', '', None
    r.save()


def _due():
    return Q(next_attempt_at__isnull=True) | Q(next_attempt_at__lte=timezone.now())


def run_due():
    """Worker hook: post queued runs whose retry time has come. Returns the number of runs handled."""
    handled = 0
    due = list(PipelineRun.objects.filter(status='QUEUED', organization__active=True).filter(_due()).values_list('id', flat=True)[:BATCH])
    for run_id in due:
        with transaction.atomic():
            # Re-check state and due time under the lock: another worker may have sent or backed it off.
            r = (PipelineRun.objects.select_for_update(skip_locked=True, of=('self',)).filter(id=run_id, status='QUEUED').filter(_due())
                 .select_related('organization', 'connector', 'work_order__change', 'work_order__release', 'work_order__ticket').first())
            if r: send_one(r); handled += 1
    return handled


# ---- inbound --------------------------------------------------------------------------------------------

def _github(c, headers, raw, creds):
    if not constant_time_compare(github_signature(creds['secret'], raw), headers.get('X-Hub-Signature-256', '')):
        s.fail('PIPELINE_AUTH_FAILED', '파이프라인 회신 서명을 확인할 수 없습니다.', 401)
    data = json.loads(raw)
    if not isinstance(data, dict): s.fail('INVALID_SCHEMA', 'JSON 객체가 필요합니다.')
    event = headers.get('X-GitHub-Event', '')
    if event != 'workflow_run': return None, None, None
    wr = data.get('workflow_run')
    if not isinstance(wr, dict): s.fail('INVALID_SCHEMA', 'workflow_run 객체가 필요합니다.')
    if wr.get('status') == 'completed':
        status = {'success': 'SUCCESS', 'cancelled': 'CANCELLED', 'skipped': 'CANCELLED'}.get(wr.get('conclusion'), 'FAILURE')
    else:
        status = 'RUNNING'
    match = UUID.search(str(wr.get('display_title') or ''))
    return (match.group(0) if match else None), status, wr.get('html_url')


def _studio(c, headers, raw, creds):
    stamp, signature = headers.get('X-Studio-Timestamp', ''), headers.get('X-Studio-Signature', '')
    try: recent = abs(time.time() - int(stamp)) <= 300
    except ValueError: recent = False
    if not recent or not constant_time_compare(sign(creds['secret'], stamp, raw), signature):
        s.fail('PIPELINE_AUTH_FAILED', '파이프라인 회신 서명을 확인할 수 없습니다.', 401)
    data = json.loads(raw)
    if not isinstance(data, dict): s.fail('INVALID_SCHEMA', 'JSON 객체가 필요합니다.')
    status = JENKINS_STATUS.get(str(data.get('status', '')).upper())
    if not status: s.fail('INVALID_STATUS', 'status는 STARTED, SUCCESS, FAILURE, UNSTABLE, ABORTED 중 하나입니다.')
    match = UUID.fullmatch(str(data.get('run', '')))
    return (match.group(0) if match else None), status, data.get('url')


def receive(connector_id, headers, raw, request_id):
    c = PipelineConnector.objects.select_related('organization').filter(id=connector_id).first()
    if not c or not c.organization.active: s.fail('PIPELINE_AUTH_FAILED', '파이프라인 회신 서명을 확인할 수 없습니다.', 401)
    creds = _credentials(c)
    run_id, status, url = (_github if c.kind == 'GITHUB' else _studio)(c, headers, raw, creds)
    if status is None: return {'ignored': True}, 202
    if not run_id: s.fail('RUN_NOT_FOUND', '요청 번호(studio_run)를 찾을 수 없습니다. 워크플로 run-name에 inputs.studio_run을 넣으십시오.', 404)
    with transaction.atomic():
        r = PipelineRun.objects.select_for_update(of=('self',)).select_related('requested_by', 'work_order').filter(id=run_id, connector=c).first()
        if not r: s.fail('RUN_NOT_FOUND', '이 파이프라인의 실행 요청을 찾을 수 없습니다.', 404)
        if r.status in FINAL: return {'id': str(r.id), 'status': r.status, 'duplicate': True}, 200
        before = r.status
        if isinstance(url, str) and url.startswith('https://') and len(url) <= 500 and not any(ch in url for ch in '\r\n\x00'):
            r.external_url = url
        r.status, r.next_attempt_at = status, None
        if status in FINAL: r.finished_at = timezone.now()
        r.save()
        if status in FINAL:
            s.record(r.requested_by, r, 'PIPELINE_RUN_FINISHED', request_id, before={'status': before}, after={'status': status, 'url': r.external_url})
    return {'id': str(r.id), 'status': r.status}, 200
