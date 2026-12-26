"""Object structures and publish channels (H3a, ADR-038).

Every audited change already writes an OutboxEvent (services.record). The outbox job (scheduler OUTBOX) now hands
each event to dispatch(): channels of the same organization whose object structure matches the changed record,
whose action filter and condition hold, build a message and queue it as an IntegrationJob on the channel's
published outbound integration. Delivery, retries, logs and the operations console are the existing API
integration machinery (ADR-033), so nothing here talks to the network.

Message: {"structure", "object", "id", "number", "action", "occurred_at", "data": {listed fields}}. Field values
are read as the integration's run-as person (objects.readable_values): a record that person cannot see is skipped,
and hidden attributes are left out. The target integration's published version must accept any JSON input.
"""
import re

from django.db import IntegrityError, transaction

from . import conditions, objects, services as s, tenancy
from .models import IntegrationDefinition, ObjectStructure, PublishChannel, PublishMessage

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
MAX_FIELDS = 100
ACTION = re.compile(r'[A-Z][A-Z0-9_]{0,79}')


def require(p):
    from .permissions import require as permission
    permission(p, 'integration.manage')


def _system_objects():
    return [k for k in objects.OBJECTS]


def object_key_for(model_name, obj):
    """The system object key of a model instance (Ticket -> INCIDENT / SERVICE_REQUEST), or None."""
    for key, spec in objects.OBJECTS.items():
        if spec['model'].__name__ != model_name: continue
        if all(getattr(obj, f) == v for f, v in spec['filter'].items()): return key
    return None


# ---- message -----------------------------------------------------------------------------------------------

def message(structure, obj, action, occurred_at, reader):
    data = objects.readable_values(reader, structure.object_key, obj, relations=any('.' in f for f in structure.fields))
    natural = objects.OBJECTS[structure.object_key].get('natural')
    return {'structure': structure.code, 'object': structure.object_key, 'id': str(obj.id),
            'number': getattr(obj, natural, None) if natural else None, 'action': action,
            'occurred_at': occurred_at.isoformat(), 'data': {f: data[f] for f in structure.fields if f in data}}


def _visible(reader, key, obj):
    try:
        objects.visible(reader, key, obj.id)
        return True
    except s.BusinessError:
        return False


def _skip(channel, event, key, obj_id, reason):
    PublishMessage.objects.create(organization=channel.organization, channel=channel, event_id=event.id, action=event.event_type,
                                  object_key=key, object_id=obj_id, status='SKIPPED', reason=reason[:200])


def dispatch(event):
    """Queue integration jobs for the channels that publish this outbox event. Returns messages queued."""
    model_name = (event.payload or {}).get('entity_type')
    if not model_name: return 0
    candidates = list(PublishChannel.objects.filter(organization=event.organization, active=True, structure__active=True)
                      .select_related('structure', 'integration__run_as__user', 'integration__published'))
    if not candidates: return 0
    keys = {c.structure.object_key for c in candidates}
    obj, key = None, None
    for k in keys:
        spec = objects.OBJECTS.get(k)
        if not spec or spec['model'].__name__ != model_name: continue
        found = spec['model'].objects.filter(organization=event.organization, id=event.entity_id, **spec['filter']).first()
        if found: obj, key = found, k; break
    if obj is None: return 0
    from .integrations.service import enqueue
    queued = 0
    for channel in candidates:
        if channel.structure.object_key != key: continue
        if channel.actions and event.event_type not in channel.actions: continue
        if event.created_at < channel.created_at: continue  # never publish changes made before the channel existed
        if PublishMessage.objects.filter(channel=channel, event_id=event.id).exists(): continue  # retried outbox delivery
        definition = channel.integration
        reader = definition.run_as
        if not definition.published_id or not definition.active:
            _skip(channel, event, key, obj.id, '게시된 활성 연계가 없습니다.'); continue
        if not tenancy.handlers([reader], obj) or not _visible(reader, key, obj):
            _skip(channel, event, key, obj.id, '연계 실행 계정이 이 기록을 볼 수 없습니다.'); continue
        if channel.condition:
            values = objects.readable_values(reader, key, obj, relations=True)
            if not conditions.evaluate(channel.condition, values, objects.fields(event.organization, key, relations=True)):
                continue  # filtered out: not a message, not worth a log row
        body = message(channel.structure, obj, event.event_type, event.created_at, reader)
        try:
            with transaction.atomic():
                job = enqueue(reader, definition.published, body, f'publish:{channel.id}:{event.id}')
                PublishMessage.objects.create(organization=channel.organization, channel=channel, event_id=event.id, action=event.event_type,
                                              object_key=key, object_id=obj.id, status='QUEUED', job=job)
            queued += 1
        except s.BusinessError as exc:
            _skip(channel, event, key, obj.id, f'{exc.code}: {exc.message}')
        except IntegrityError:
            pass  # another worker recorded this event for the channel
    return queued


# ---- configuration -----------------------------------------------------------------------------------------

def structure_data(x):
    return dict(id=str(x.id), code=x.code, name=x.name, object_key=x.object_key, object_label=objects.spec(x.object_key)['label'],
                fields=x.fields, active=x.active, version=x.row_version, channels=x.channels.count())


def channel_data(c):
    return dict(id=str(c.id), code=c.code, name=c.name, structure=dict(id=str(c.structure_id), code=c.structure.code, object_key=c.structure.object_key),
                integration=dict(id=str(c.integration_id), code=c.integration.code, name=c.integration.name), actions=c.actions,
                condition=c.condition, active=c.active, version=c.row_version)


def _fields(p, key, raw):
    if not isinstance(raw, list) or not 1 <= len(raw) <= MAX_FIELDS or len(set(map(str, raw))) != len(raw):
        s.fail('INVALID_FIELDS', f'보낼 항목을 1~{MAX_FIELDS}개, 중복 없이 고르십시오.')
    known = {f['key'] for f in objects.fields(p.organization, key, relations=True)}
    unknown = [f for f in raw if f not in known]
    if unknown: s.fail('INVALID_FIELDS', '이 객체에 없는 항목입니다: ' + ', '.join(map(str, unknown[:5])))
    return list(raw)


def structure_create(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'object_key', 'fields'], ['code', 'name', 'object_key', 'fields'])
    if not isinstance(data['code'], str) or not CODE.fullmatch(data['code']): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    if data['object_key'] not in _system_objects(): s.fail('UNKNOWN_OBJECT', '시스템 업무 객체를 선택하십시오.', 404)
    if ObjectStructure.objects.filter(organization=p.organization, code=data['code']).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    x = ObjectStructure(organization=p.organization, code=data['code'], name=s.text(data, 'name', 200), object_key=data['object_key'], updated_by=p)
    x.fields = _fields(p, x.object_key, data['fields'])
    x.save()
    s.record(p, x, 'OBJECT_STRUCTURE_CREATED', request_id, after=structure_data(x))
    return structure_data(x), 201


def structure_update(p, data, request_id, target):
    s.check_fields(data, ['name', 'fields', 'active', 'expected_version'], ['expected_version'])
    x = ObjectStructure.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).first()
    if not x: s.fail('NOT_FOUND', '객체 구조를 찾을 수 없습니다.', 404)
    s.version(x, data)
    before = structure_data(x)
    if 'name' in data: x.name = s.text(data, 'name', 200)
    if 'fields' in data: x.fields = _fields(p, x.object_key, data['fields'])
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        x.active = data['active']
    x.updated_by = p
    s.bump(x)
    s.record(p, x, 'OBJECT_STRUCTURE_UPDATED', request_id, before=before, after=structure_data(x))
    return structure_data(x), 200


def _channel_fields(p, c, data):
    if 'name' in data: c.name = s.text(data, 'name', 200)
    if 'integration_id' in data:
        d = IntegrationDefinition.objects.filter(organization=p.organization, id=s.identifier(data['integration_id'])).select_related('published').first()
        if not d: s.fail('NOT_FOUND', '연계 정의를 찾을 수 없습니다.', 404)
        if d.protocol not in ('REST', 'GRAPHQL') or not d.published_id or not d.published.settings.get('accept_any_json'):
            s.fail('INVALID_INTEGRATION', '대상은 게시된 REST·GraphQL 연계이며 "임의 JSON 입력"을 허용해야 합니다.')
        if d.published.settings.get('effect') == 'READ' or d.published.settings.get('method') == 'GET':
            s.fail('INVALID_INTEGRATION', '발행 대상은 외부로 보내는(POST 등) 연계여야 합니다.')
        c.integration = d
    if 'actions' in data:
        v = data['actions']
        if not isinstance(v, list) or len(v) > 50 or any(not isinstance(a, str) or not ACTION.fullmatch(a) for a in v):
            s.fail('INVALID_ACTIONS', '동작 코드 목록(대문자, 최대 50개)을 입력하십시오. 비우면 모든 변경을 보냅니다.')
        c.actions = sorted(set(v))
    if 'condition' in data:
        v = data['condition']
        c.condition = None if v in (None, {}) else conditions.validate(v, objects.fields(p.organization, c.structure.object_key, relations=True), p, p.organization)
    if 'active' in data:
        if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
        c.active = data['active']


def channel_create(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'structure_id', 'integration_id', 'actions', 'condition', 'active'], ['code', 'name', 'structure_id', 'integration_id'])
    if not isinstance(data['code'], str) or not CODE.fullmatch(data['code']): s.fail('INVALID_CODE', '코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    if PublishChannel.objects.filter(organization=p.organization, code=data['code']).exists(): s.fail('DUPLICATE_CODE', '이미 있는 코드입니다.', 409)
    x = ObjectStructure.objects.filter(organization=p.organization, id=s.identifier(data['structure_id'])).first()
    if not x: s.fail('NOT_FOUND', '객체 구조를 찾을 수 없습니다.', 404)
    c = PublishChannel(organization=p.organization, code=data['code'], structure=x, updated_by=p)
    _channel_fields(p, c, data)
    c.save()
    s.record(p, c, 'PUBLISH_CHANNEL_CREATED', request_id, after=channel_data(c))
    return channel_data(c), 201


def channel_update(p, data, request_id, target):
    s.check_fields(data, ['name', 'integration_id', 'actions', 'condition', 'active', 'expected_version'], ['expected_version'])
    c = PublishChannel.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target)).select_related('structure').first()
    if not c: s.fail('NOT_FOUND', '발행 채널을 찾을 수 없습니다.', 404)
    s.version(c, data)
    before = channel_data(c)
    _channel_fields(p, c, data)
    c.updated_by = p
    s.bump(c)
    s.record(p, c, 'PUBLISH_CHANNEL_UPDATED', request_id, before=before, after=channel_data(c))
    return channel_data(c), 200


def preview(p, channel, record_id):
    """The message this channel would send for an existing record now (nothing is queued)."""
    key = channel.structure.object_key
    obj = objects.visible(p, key, record_id)
    reader = channel.integration.run_as
    if not tenancy.handlers([reader], obj) or not _visible(reader, key, obj): s.fail('NOT_VISIBLE', '연계 실행 계정이 이 기록을 볼 수 없어 발행되지 않습니다.', 409)
    from django.utils import timezone
    body = message(channel.structure, obj, 'PREVIEW', timezone.now(), reader)
    # the operator sees no more than they may read, relationship fields included (ROW and HIDDEN of related objects)
    own = objects.readable_values(p, key, obj, relations=True)
    body['data'] = {k: own[k] for k in body['data'] if k in own}
    return body


def recent(channel, limit=50):
    return [dict(created_at=m.created_at.isoformat(), action=m.action, object_key=m.object_key, object_id=str(m.object_id), status=m.status,
                 reason=m.reason, job_id=str(m.job_id) if m.job_id else None)
            for m in channel.messages.order_by('-created_at')[:limit]]


OPS = {'pub_structure_create': structure_create, 'pub_structure_update': structure_update,
       'pub_channel_create': channel_create, 'pub_channel_update': channel_update}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
