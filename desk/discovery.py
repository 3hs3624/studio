"""CI auto-discovery collectors (ADR-028).

A collector is a push entry point for a discovery tool (Ansible, AWS, Kubernetes, an in-house agent):
``POST /api/discovery/<collector id>`` with ``Authorization: Bearer <token>``. The token is stored as SHA-256
only, issued once after the idempotent create/update is stored, and rotatable. Calls are rate limited per
hour. The body is either normalized ``{"records": [...]}`` (the CMDB reconciliation record format) or, when
the collector names a discovery adapter plugin, the tool's raw JSON output. The records are reconciled into
the CMDB as the collector's discovery source (ADR-008: source priority, identification, conflicts for review)
with the run-as account's rights; the run-as account must hold ``cmdb.manage``.
"""
import hashlib
import json
import re
import secrets

from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import services as s
from .models import DiscoveryCollector, DiscoverySource, Organization, Person

FIELDS = ['code', 'name', 'source', 'adapter', 'run_as_id', 'rate_limit', 'active']
MAX_BODY = 1048576


def can_manage(p): return s.has_permission(p, 'cmdb.manage')


def _require(p):
    if not can_manage(p): s.fail('FORBIDDEN', 'CI 수집기는 구성 관리자가 관리합니다.', 403)


def collector_data(c):
    run = c.last_run
    return dict(id=str(c.id), code=c.code, name=c.name, source=c.source.code, adapter=c.adapter, run_as=s.person_data(c.run_as),
                rate_limit=c.rate_limit, active=c.active, issued=c.issued, version=c.row_version, endpoint=f'/api/discovery/{c.id}',
                last_run=dict(id=str(run.id), at=run.created_at.isoformat(), counts=run.counts) if run else None)


def adapters():
    from .plugins.bundled import REGISTRY
    return [x for x in REGISTRY.values() if x.kind == 'discovery_adapter']


def get_collector(p, ident, lock=False):
    qs = DiscoveryCollector.objects.filter(organization=p.organization).select_related('run_as', 'source', 'last_run')
    if lock: qs = qs.select_for_update(of=('self',))
    c = qs.filter(id=s.identifier(ident)).first()
    if not c: s.fail('NOT_FOUND', 'CI 수집기를 찾을 수 없습니다.', 404)
    return c


def _fields(p, c, data, creating):
    if creating:
        c.code = s.text(data, 'code', 40)
        if not re.fullmatch(r'[A-Z0-9_-]{2,40}', c.code): s.fail('INVALID_CODE', '코드는 영문 대문자·숫자·_- 2~40자입니다.')
        if DiscoveryCollector.objects.filter(organization=p.organization, code=c.code).exists(): s.fail('DUPLICATE_CODE', '같은 코드의 수집기가 있습니다.', 409)
    if 'name' in data: c.name = s.text(data, 'name', 200)
    if 'source' in data:
        source = DiscoverySource.objects.filter(organization=p.organization, code=str(data['source']).upper()).first()
        if not source: s.fail('INVALID_SOURCE', '등록된 수집 출처 코드를 지정하십시오.')
        c.source = source
    if 'run_as_id' in data:
        person = Person.objects.filter(organization=p.organization, id=s.identifier(data['run_as_id']), active=True, user__is_active=True).first()
        if not person or not can_manage(person): s.fail('INVALID_PERSON', '실행 계정은 구성 관리 권한이 있는 같은 조직의 활성 사용자여야 합니다.')
        c.run_as = person
    if 'adapter' in data:
        value = data['adapter']
        if value not in (None, '') and (not isinstance(value, str) or value not in {x.plugin_id for x in adapters()}):
            s.fail('INVALID_ADAPTER', '설치된 CI 수집 어댑터가 아닙니다.')
        c.adapter = value or ''
    if 'rate_limit' in data:
        if type(data['rate_limit']) is not int or not 1 <= data['rate_limit'] <= 600: s.fail('INVALID_RATE', '시간당 호출 한도는 1~600입니다.')
        c.rate_limit = data['rate_limit']
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 boolean이어야 합니다.')
        c.active = data['active']


def create(p, data, request_id, target):
    _require(p)
    s.check_fields(data, FIELDS, ['code', 'name', 'source', 'run_as_id'])
    c = DiscoveryCollector(organization=p.organization, updated_by=p)
    _fields(p, c, data, True)
    c.save()
    s.record(p, c, 'DISCOVERY_COLLECTOR_CREATED', request_id, after=collector_data(c))
    return collector_data(c), 201


def update(p, data, request_id, target):
    _require(p)
    s.check_fields(data, [*FIELDS[1:], 'rotate', 'expected_version'], ['expected_version'])
    c = get_collector(p, target, lock=True)
    s.version(c, data)
    before = collector_data(c)
    _fields(p, c, data, False)
    rotate = data.get('rotate', False)
    if type(rotate) is not bool: s.fail('INVALID_FLAG', 'rotate는 boolean이어야 합니다.')
    if rotate: c.issued, c.token_hash = False, ''
    c.updated_by = p
    s.bump(c); c.save()
    s.record(p, c, 'DISCOVERY_COLLECTOR_UPDATED', request_id, before=before, after={**collector_data(c), 'rotated': rotate})
    return collector_data(c), 200


OPS = {'dc_create': create, 'dc_update': update}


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
        c = DiscoveryCollector.objects.select_for_update().filter(organization=p.organization, id=s.identifier(ident)).first()
        if not c or c.issued or not can_manage(p): return None
        token = secrets.token_urlsafe(40)
        c.token_hash, c.issued = hashlib.sha256(token.encode()).hexdigest(), True
        c.save(update_fields=['token_hash', 'issued'])
        return token


# ---- receiving -------------------------------------------------------------------------------------------

def _records(c, raw):
    if len(raw) > MAX_BODY: s.fail('PAYLOAD_TOO_LARGE', '본문이 너무 큽니다.', 413)
    try: text = raw.decode('utf-8')
    except UnicodeDecodeError: s.fail('INVALID_PAYLOAD', '본문은 UTF-8이어야 합니다.')
    if c.adapter:
        from .plugin_service import require_active
        plugin, binding = require_active(c.run_as, c.adapter)
        if plugin.kind != 'discovery_adapter': s.fail('INVALID_ADAPTER', '수집기에 맞지 않는 어댑터입니다.', 409)
        value = plugin.execute({'text': text}, plugin.validate_configuration(binding.configuration))
    else:
        value = json.loads(text)
    records = value.get('records') if isinstance(value, dict) else None
    from .cmdb import MAX_RECORDS
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_RECORDS:
        s.fail('INVALID_SCHEMA', f'records 목록(1~{MAX_RECORDS}건)이 필요합니다.' if not c.adapter else '어댑터 변환 결과를 확인하십시오.', 422 if not c.adapter else 502)
    return records


def receive(collector_id, token, raw, request_id):
    from .cmdb import reconcile
    c = DiscoveryCollector.objects.select_related('organization').filter(id=collector_id, active=True, issued=True).first()
    if not c or not c.organization.active or not token or not constant_time_compare(hashlib.sha256(token.encode()).hexdigest(), c.token_hash):
        s.fail('COLLECTOR_AUTH_FAILED', 'CI 수집기 인증에 실패했습니다.', 401)
    with transaction.atomic():
        c = DiscoveryCollector.objects.select_for_update().select_related('organization', 'source', 'run_as__user').get(pk=c.id)
        # Re-check the token on the locked row: a rotation committed while this call waited revokes it.
        if not c.active or not c.issued or not constant_time_compare(hashlib.sha256(token.encode()).hexdigest(), c.token_hash):
            s.fail('COLLECTOR_AUTH_FAILED', 'CI 수집기 인증에 실패했습니다.', 401)
        actor = c.run_as
        if not actor.active or not actor.user.is_active or not can_manage(actor):
            s.fail('COLLECTOR_SUSPENDED', '수집기 실행 계정이 중지되었거나 구성 관리 권한이 없습니다.', 401)
        if not c.source.active: s.fail('INVALID_SOURCE', '수집 출처가 사용 중지되었습니다.', 409)
        now = timezone.now()
        if not c.window_started or (now - c.window_started).total_seconds() >= 3600: c.calls, c.window_started = 0, now
        if c.calls >= c.rate_limit: s.fail('RATE_LIMITED', '시간당 호출 한도를 초과했습니다.', 429)
        c.calls += 1
        c.save(update_fields=['calls', 'window_started'])
    # The call counter commits on its own; the reconciliation keeps each record in its own savepoint.
    records = _records(c, raw)
    run = reconcile(actor, c.source, records, request_id=request_id or None, reason=f'자동 수집 · {c.code}')
    DiscoveryCollector.objects.filter(id=c.id).update(last_run=run)
    return {'run': str(run.id), 'source': c.source.code, 'adapter': c.adapter, 'counts': run.counts, 'errors': run.errors[:20]}, 200
