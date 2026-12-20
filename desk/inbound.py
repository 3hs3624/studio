"""External systems and the common inbound gate (H3b, ADR-039).

Studio already had five machine entry points, each with its own credential: published API clients (Bearer or
HMAC), intake channels and discovery collectors (Bearer), pipeline callbacks (studio HMAC or GitHub signature)
and the groupware decision callback (HMAC). An ExternalSystem groups the entry points one outside system uses so
operators can switch them off together, restrict the source networks, and see every call in one place.

`guarded(kind, arg)` wraps each machine view. Before the endpoint's own authentication it refuses calls to a bound
endpoint whose system is switched off (403 SYSTEM_SUSPENDED) or that come from outside the allowed networks
(403 SOURCE_NOT_ALLOWED); afterwards it records the HTTP status and error code (InboundCall). Unbound endpoints
behave exactly as before. Bodies and credentials are never logged.
"""
import hashlib
import ipaddress
import json
import re
from datetime import timedelta
from functools import wraps

from django.db.models import Count, Max, Q
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from . import services as s
from .models import (INBOUND_KINDS, ChatOpsConnector, VulnFeed, DiscoveryCollector, ExternalSystem, ExternalSystemEndpoint, GroupwareConnector,
                     InboundCall, IntakeChannel, IntegrationClient, PipelineConnector)

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
MAX_NETWORKS = 50
KEEP_DAYS = 30
KIND_LABELS = {'API_CLIENT': '게시 API 호출 계정', 'INTAKE': '메일·이벤트 접수 채널', 'DISCOVERY': 'CI 자동 수집기',
               'PIPELINE': '배포 파이프라인 회신', 'GROUPWARE': '그룹웨어 결재 회신', 'CHATOPS': '메신저 명령(ChatOps)', 'VULN_FEED': '취약점 점검 결과 수신'}


# ---- common authentication helpers (used by every Bearer entry point) -------------------------------------

def bearer(request):
    value = request.headers.get('Authorization', '')
    return value[7:] if value.startswith('Bearer ') else ''


def token_matches(token, token_hash):
    """Constant-time check of a presented bearer token against the stored SHA-256 digest."""
    return bool(token) and bool(token_hash) and constant_time_compare(hashlib.sha256(token.encode()).hexdigest(), token_hash)


# ---- endpoint catalog --------------------------------------------------------------------------------------

def _rows(org):
    """Every machine entry point of an organization: (kind, id, name, authentication, usable)."""
    out = []
    for c in IntegrationClient.objects.filter(organization=org).select_related('version__definition'):
        out.append(('API_CLIENT', c.id, f'{c.version.definition.code} · {c.name}', 'HMAC 서명' if c.auth_mode == 'HMAC_SHA256' else 'Bearer 토큰', c.active and c.issued))
    for c in IntakeChannel.objects.filter(organization=org):
        out.append(('INTAKE', c.id, f'{c.code} · {c.name}', 'Bearer 토큰', c.active and c.issued))
    for c in DiscoveryCollector.objects.filter(organization=org):
        out.append(('DISCOVERY', c.id, f'{c.code} · {c.name}', 'Bearer 토큰', c.active and c.issued))
    for c in PipelineConnector.objects.filter(organization=org):
        out.append(('PIPELINE', c.id, f'{c.code} · {c.name}', 'GitHub 서명' if c.kind == 'GITHUB' else 'HMAC 서명', c.active))
    for c in GroupwareConnector.objects.filter(organization=org):
        out.append(('GROUPWARE', c.id, '그룹웨어 결재', 'HMAC 서명', c.active))
    for c in VulnFeed.objects.filter(organization=org):
        out.append(('VULN_FEED', c.id, f'{c.code} · {c.name}', 'Bearer 토큰', c.active and c.issued))
    for c in ChatOpsConnector.objects.filter(organization=org):
        out.append(('CHATOPS', c.id, f'{c.kind} · {c.name}', 'Slack 서명' if c.kind == 'SLACK' else 'Teams HMAC', c.active))
    return out


def endpoints(org):
    bound = {(b.kind, b.endpoint_id): b.system for b in ExternalSystemEndpoint.objects.filter(organization=org).select_related('system')}
    return [dict(kind=k, kind_label=KIND_LABELS[k], id=str(i), name=n, auth=a, usable=u,
                 system=dict(id=str(bound[(k, i)].id), code=bound[(k, i)].code) if (k, i) in bound else None)
            for k, i, n, a, u in _rows(org)]


def _endpoint(org, kind, ident):
    for k, i, n, a, u in _rows(org):
        if k == kind and i == ident: return dict(kind=k, id=str(i), name=n, auth=a, usable=u)
    return None


# ---- the gate ----------------------------------------------------------------------------------------------

def _source_allowed(system, request):
    if not system.allowed_networks: return True
    from .security_policy import client_ip
    try:
        address = ipaddress.ip_address(client_ip(request))
    except ValueError:
        return False
    return any(address in ipaddress.ip_network(n, strict=False) for n in system.allowed_networks)


def _log(binding, request, status, code):
    from .security_policy import client_ip
    InboundCall.objects.create(organization_id=binding.organization_id, system_id=binding.system_id, kind=binding.kind,
                               endpoint_id=binding.endpoint_id, status=status, error_code=(code or '')[:40], source_ip=client_ip(request)[:45])


def _code(response):
    if response.status_code < 400: return ''
    try:
        return str(json.loads(response.content)['error']['code'])
    except (ValueError, KeyError, TypeError):
        return ''


def guarded(kind, arg):
    """Decorate a machine view whose URL carries the endpoint id in keyword `arg`."""
    def decorate(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            from .api import error
            binding = ExternalSystemEndpoint.objects.select_related('system').filter(kind=kind, endpoint_id=kwargs.get(arg)).first()
            if binding:
                refusal = None
                if not binding.system.active: refusal = ('SYSTEM_SUSPENDED', '외부 시스템 연계가 중지되었습니다.')
                elif not _source_allowed(binding.system, request): refusal = ('SOURCE_NOT_ALLOWED', '허용되지 않은 발신 주소입니다.')
                if refusal:
                    _log(binding, request, 403, refusal[0])
                    return error(request, refusal[0], refusal[1], 403)
            response = view(request, *args, **kwargs)
            if binding: _log(binding, request, response.status_code, _code(response))
            return response
        return wrapper
    return decorate


def purge():
    """Scheduled job: keep inbound call records for KEEP_DAYS days."""
    deleted, _ = InboundCall.objects.filter(created_at__lt=timezone.now() - timedelta(days=KEEP_DAYS)).delete()
    from .chatops import purge as chat_purge  # messenger command log and link codes (ADR-052)
    return deleted + chat_purge(KEEP_DAYS)


# ---- configuration -----------------------------------------------------------------------------------------

def require(p):
    from .permissions import require as permission
    permission(p, 'integration.manage')


def _stats(system):
    since = timezone.now() - timedelta(hours=24)
    rows = system.calls.filter(created_at__gte=since).values('kind', 'endpoint_id').annotate(
        ok=Count('id', filter=Q(status__lt=400)), failed=Count('id', filter=Q(status__gte=400)),
        refused=Count('id', filter=Q(status=403, error_code__in=['SYSTEM_SUSPENDED', 'SOURCE_NOT_ALLOWED'])), last=Max('created_at'))
    return {(r['kind'], r['endpoint_id']): r for r in rows}


def system_data(x, detail=False):
    data = dict(id=str(x.id), code=x.code, name=x.name, description=x.description, active=x.active,
                allowed_networks=x.allowed_networks, version=x.row_version, endpoints=x.endpoints.count())
    if detail:
        stats = _stats(x)
        bound = []
        for b in x.endpoints.order_by('kind', 'created_at'):
            e = _endpoint(x.organization, b.kind, b.endpoint_id) or dict(kind=b.kind, id=str(b.endpoint_id), name='(삭제됨)', auth='', usable=False)
            st = stats.get((b.kind, b.endpoint_id), {})
            last = x.calls.filter(kind=b.kind, endpoint_id=b.endpoint_id).order_by('-created_at').first()
            bound.append(dict(e, kind_label=KIND_LABELS[b.kind], ok_24h=st.get('ok', 0), failed_24h=st.get('failed', 0), refused_24h=st.get('refused', 0),
                              last_at=last.created_at.isoformat() if last else None, last_status=last.status if last else None,
                              last_error=last.error_code if last else ''))
        data.update(bound=bound, calls=[dict(at=c.created_at.isoformat(), kind=c.kind, endpoint_id=str(c.endpoint_id), status=c.status,
                                             error_code=c.error_code, source_ip=c.source_ip) for c in x.calls.order_by('-created_at')[:50]])
    return data


def _networks(raw):
    if not isinstance(raw, list) or len(raw) > MAX_NETWORKS: s.fail('INVALID_NETWORKS', f'허용 네트워크는 CIDR 목록(최대 {MAX_NETWORKS}개)입니다.')
    out = []
    for item in raw:
        try:
            out.append(str(ipaddress.ip_network(str(item).strip(), strict=False)))
        except ValueError:
            s.fail('INVALID_NETWORKS', f'CIDR 형식이 아닙니다: {str(item)[:50]}')
    return sorted(set(out))


def _get(p, target, lock=False):
    qs = ExternalSystem.objects.select_for_update() if lock else ExternalSystem.objects
    x = qs.filter(organization=p.organization, id=s.identifier(target)).first()
    if not x: s.fail('NOT_FOUND', '외부 시스템을 찾을 수 없습니다.', 404)
    return x


def create(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'description', 'allowed_networks', 'active'], ['code', 'name'])
    if not isinstance(data['code'], str) or not CODE.fullmatch(data['code']): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    if ExternalSystem.objects.filter(organization=p.organization, code=data['code']).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    x = ExternalSystem(organization=p.organization, code=data['code'], name=s.text(data, 'name', 200), updated_by=p)
    _apply(x, data)
    x.save()
    s.record(p, x, 'EXTERNAL_SYSTEM_CREATED', request_id, after=system_data(x))
    return system_data(x), 201


def _apply(x, data):
    if 'name' in data: x.name = s.text(data, 'name', 200)
    if 'description' in data:
        if not isinstance(data['description'], str) or len(data['description']) > 500: s.fail('INVALID_TEXT', '설명은 500자 이내입니다.')
        x.description = data['description']
    if 'allowed_networks' in data: x.allowed_networks = _networks([] if data['allowed_networks'] == {} else data['allowed_networks'])
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        x.active = data['active']


def update(p, data, request_id, target):
    s.check_fields(data, ['name', 'description', 'allowed_networks', 'active', 'reason', 'expected_version'], ['expected_version', 'reason'])
    reason = s.text(data, 'reason', 500)
    x = _get(p, target, lock=True)
    s.version(x, data)
    before = system_data(x)
    _apply(x, data)
    x.updated_by = p
    s.bump(x)
    s.record(p, x, 'EXTERNAL_SYSTEM_UPDATED', request_id, before=before, after={**system_data(x), 'reason': reason})
    return system_data(x), 200


def bind(p, data, request_id, target):
    s.check_fields(data, ['kind', 'endpoint_id', 'expected_version'], ['kind', 'endpoint_id', 'expected_version'])
    if data['kind'] not in INBOUND_KINDS: s.fail('INVALID_KIND', '연결할 수신 경로 종류를 확인하십시오.')
    x = _get(p, target, lock=True)
    s.version(x, data)
    ident = s.identifier(data['endpoint_id'])
    endpoint = _endpoint(p.organization, data['kind'], ident)
    if not endpoint: s.fail('NOT_FOUND', '수신 경로를 찾을 수 없습니다.', 404)
    if ExternalSystemEndpoint.objects.filter(kind=data['kind'], endpoint_id=ident).exists(): s.fail('ALREADY_BOUND', '이미 다른 외부 시스템에 연결된 수신 경로입니다.', 409)
    ExternalSystemEndpoint.objects.create(organization=p.organization, system=x, kind=data['kind'], endpoint_id=ident)
    s.bump(x)
    s.record(p, x, 'EXTERNAL_SYSTEM_BOUND', request_id, after={'kind': data['kind'], 'endpoint_id': str(ident), 'name': endpoint['name']})
    return system_data(x), 200


def unbind(p, data, request_id, target):
    s.check_fields(data, ['kind', 'endpoint_id', 'expected_version'], ['kind', 'endpoint_id', 'expected_version'])
    x = _get(p, target, lock=True)
    s.version(x, data)
    b = ExternalSystemEndpoint.objects.filter(system=x, kind=data['kind'], endpoint_id=s.identifier(data['endpoint_id'])).first()
    if not b: s.fail('NOT_FOUND', '이 외부 시스템에 연결된 수신 경로가 아닙니다.', 404)
    b.delete()
    s.bump(x)
    s.record(p, x, 'EXTERNAL_SYSTEM_UNBOUND', request_id, before={'kind': data['kind'], 'endpoint_id': str(b.endpoint_id)})
    return system_data(x), 200


OPS = {'xs_create': create, 'xs_update': update, 'xs_bind': bind, 'xs_unbind': unbind}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
