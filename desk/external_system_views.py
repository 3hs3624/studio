"""External systems: console pages and API (ADR-039)."""
import json

from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import inbound, services as s
from .models import ExternalSystem
from .sam_views import _render


@endpoint(['GET', 'POST', 'PATCH'])
def api(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'xs_create')
    if request.method == 'PATCH' and id is not None: return command(request, 'xs_update', str(id))
    if request.method != 'GET': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    inbound.require(request.actor)
    query(request, [])
    org = request.actor.organization
    if id is None:
        return {'items': [inbound.system_data(x) for x in ExternalSystem.objects.filter(organization=org).order_by('code')],
                'endpoints': inbound.endpoints(org)}
    x = ExternalSystem.objects.filter(organization=org, id=id).first()
    if not x: s.fail('NOT_FOUND', '외부 시스템을 찾을 수 없습니다.', 404)
    return inbound.system_data(x, detail=True)


@endpoint(['POST'])
def endpoints(request, id):
    return command(request, 'xs_bind', str(id))


@endpoint(['POST'])
def unbind(request, id):
    return command(request, 'xs_unbind', str(id))


@login_required
def page(request):
    def build(c, p):
        inbound.require(p)
        org = p.organization
        c.update(systems=[inbound.system_data(x) for x in ExternalSystem.objects.filter(organization=org).order_by('code')],
                 endpoints=inbound.endpoints(org))
    return _render(request, 'external-systems.html', build)


@login_required
def detail_page(request, id):
    def build(c, p):
        inbound.require(p)
        x = ExternalSystem.objects.filter(organization=p.organization, id=id).first()
        if not x: s.fail('NOT_FOUND', '외부 시스템을 찾을 수 없습니다.', 404)
        c.update(system=inbound.system_data(x, detail=True), networks_json=json.dumps(x.allowed_networks) if x.allowed_networks else '',
                 unbound=[e for e in inbound.endpoints(p.organization) if not e['system']])
    return _render(request, 'external-system-detail.html', build)
