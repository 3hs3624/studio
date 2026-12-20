"""Object structures and publish channels: console pages and API (ADR-038)."""
import json

from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import objects, publishing as pub, services as s
from .models import IntegrationDefinition, ObjectStructure, PublishChannel
from .sam_views import _render


def _channel(p, id):
    c = PublishChannel.objects.filter(organization=p.organization, id=id).select_related('structure', 'integration__run_as').first()
    if not c: s.fail('NOT_FOUND', '발행 채널을 찾을 수 없습니다.', 404)
    return c


@endpoint(['GET', 'POST', 'PATCH'])
def structures(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'pub_structure_create')
    if request.method == 'PATCH' and id is not None: return command(request, 'pub_structure_update', str(id))
    if request.method != 'GET': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    pub.require(request.actor)
    query(request, [])
    org = request.actor.organization
    if id is None: return {'items': [pub.structure_data(x) for x in ObjectStructure.objects.filter(organization=org).order_by('code')]}
    x = ObjectStructure.objects.filter(organization=org, id=id).first()
    if not x: s.fail('NOT_FOUND', '객체 구조를 찾을 수 없습니다.', 404)
    return pub.structure_data(x)


@endpoint(['GET', 'POST', 'PATCH'])
def channels(request, id=None):
    if request.method == 'POST' and id is None: return command(request, 'pub_channel_create')
    if request.method == 'PATCH' and id is not None: return command(request, 'pub_channel_update', str(id))
    if request.method != 'GET': s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    pub.require(request.actor)
    query(request, [])
    org = request.actor.organization
    if id is None: return {'items': [pub.channel_data(c) for c in PublishChannel.objects.filter(organization=org).select_related('structure', 'integration').order_by('code')]}
    c = _channel(request.actor, id)
    return {**pub.channel_data(c), 'messages': pub.recent(c)}


@endpoint(['GET'])
def preview(request, id):
    pub.require(request.actor)
    params = query(request, ['record'])
    if not params.get('record'): s.fail('INVALID_QUERY', '미리 볼 기록(record)을 지정하십시오.', 400)
    return pub.preview(request.actor, _channel(request.actor, id), s.identifier(params['record']))


@login_required
def page(request):
    def build(c, p):
        pub.require(p)
        org = p.organization
        c.update(structures=[pub.structure_data(x) for x in ObjectStructure.objects.filter(organization=org).order_by('code')],
                 channels=[pub.channel_data(x) for x in PublishChannel.objects.filter(organization=org).select_related('structure', 'integration').order_by('code')],
                 objects=[dict(key=k, label=v['label']) for k, v in objects.OBJECTS.items()],
                 integrations=IntegrationDefinition.objects.filter(organization=org, protocol__in=['REST', 'GRAPHQL'], published__isnull=False).order_by('code'))
    return _render(request, 'publish-channels.html', build)


@login_required
def channel_page(request, id):
    def build(c, p):
        pub.require(p)
        ch = _channel(p, id)
        c.update(channel=pub.channel_data(ch), actions_json=json.dumps(ch.actions, ensure_ascii=False), messages=pub.recent(ch), condition_json=json.dumps(ch.condition, ensure_ascii=False, indent=2) if ch.condition else '',
                 fields=objects.fields(p.organization, ch.structure.object_key, relations=True))
    return _render(request, 'publish-channel-detail.html', build)
