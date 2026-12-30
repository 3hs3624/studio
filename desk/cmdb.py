"""CMDB: CI maintenance, discovery reconciliation, impact analysis and baselines (roadmap phase D, ADR-008).

Commands go through ``services.execute`` like every other business command (idempotency key,
row_version, audit + outbox). ``cmdb.manage`` (built-in CONFIGURATION_MANAGER) maintains CIs,
relations, sources, conflicts and baselines; ``resource.read`` holders can read relations, impact
and baselines.

Reconciliation rules (``reconcile``)
1. Identification: CI number, then serial number, then name + type. Merged CIs resolve to their
   survivor. More than one candidate -> AMBIGUOUS conflict, nothing is written for that record.
2. No candidate -> a new CI owned by the source.
3. Attribute authority: every attribute (name, type, serial number, discovered attributes) records
   the source that last set it. A source may overwrite an attribute when its priority number is
   lower than or equal to the owner's; manual edits own with priority 0. Otherwise a differing
   value becomes an ATTRIBUTE conflict. A value a manager already rejected for the same CI,
   attribute and source is not raised again.
   Where the operators chose to list only (policy ``ci.collect``, ADR-076) nothing is written: a new CI, a value and a
   relation each become a difference, and a record that could not be read stays as one to look at.
4. Another active CI with the same serial number -> DUPLICATE conflict (merge or dismiss).
5. Relations in a record are created when the target CI is known; unknown targets are errors.
"""
import uuid
from collections import deque

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import resource_rules as rules, resource_steps as steps, services as s
from .models import (Asset, Group, ChangeCI, CIBaseline, CIRelation, ConfigurationItem, DiscoverySource,
                     ReconciliationConflict, ReconciliationRun, TicketResource, CI_RELATION_TYPES)

CI_STATUSES = ['ACTIVE', 'INACTIVE', 'RETIRED']
CORE = ('name', 'type', 'serial_number')
MANUAL = 'MANUAL'
MAX_RECORDS = 1000
MAX_ERRORS = 200
MAX_ATTRIBUTES = 100
MAX_DEPTH = 6
MAX_NODES = 500
MAX_BASELINE_CIS = 20000  # [추정] snapshot size kept in one JSON row
SYMMETRIC = {'CONNECTS_TO'}
RELATION_LABELS = {'DEPENDS_ON': '의존', 'RUNS_ON': '실행 기반', 'USES': '사용', 'HOSTED_BY': '호스팅', 'CONNECTS_TO': '연결'}
DONE_TICKET = ['TRANSFERRED', 'RESOLVED', 'CLOSED', 'FULFILLED', 'REJECTED', 'CANCELLED']
BUSY_CHANGE = ['APPROVAL', 'SCHEDULED', 'IMPLEMENTING']


# ---------------------------------------------------------------- permissions and lookups

def manager(p): return s.has_permission(p, 'cmdb.manage')
def reader(p): return manager(p) or s.has_permission(p, 'resource.read')


def require_manager(p):
    if not manager(p): s.fail('FORBIDDEN', 'CMDB 관리 권한이 필요합니다.', 403)


def require_reader(p):
    if not reader(p): s.fail('FORBIDDEN', '구성항목 조회 권한이 필요합니다.', 403)


DEPENDENCY_TYPES = ('RUNS_ON', 'HOSTED_BY', 'DEPENDS_ON')
RELATION_GROUP = 'CI_RELATION'  # common code group with the kinds an organization adds; they carry an impact like a dependency


def relation_types(organization):
    """{code: label} of the kinds in use: the built-in ones and those of the common code group."""
    from .models import CommonCodeItem
    added = CommonCodeItem.objects.filter(organization=organization, group__code=RELATION_GROUP, group__active=True, active=True)
    return {**RELATION_LABELS, **{x.code: x.label for x in added if len(x.code) <= 20}}


def dependency(kind): return kind in DEPENDENCY_TYPES or kind not in CI_RELATION_TYPES


def ci_query(p):
    """CIs the actor may see in CMDB screens: resource readers and managers see the organization's CIs."""
    from .object_security import row_filter
    if not reader(p): return ConfigurationItem.objects.none()
    return row_filter(p, 'CI', ConfigurationItem.objects.filter(organization=p.organization))


def get_ci(p, ident, lock=False):
    query = ci_query(p)
    if lock: query = query.select_for_update(of=('self',))
    obj = query.filter(id=s.identifier(ident) if isinstance(ident, str) else ident).first()
    if not obj: s.fail('NOT_FOUND', '구성항목을 찾을 수 없습니다.', 404)
    return obj


def _survivor(ci):
    seen = set()
    while ci.status == 'MERGED' and ci.merged_into_id and ci.id not in seen:
        seen.add(ci.id); ci = ci.merged_into
    return ci


def _priority(org, owner, cache):
    if owner in (None, ''): return 1000
    if owner == MANUAL: return 0
    if owner not in cache:
        row = DiscoverySource.objects.filter(organization=org, code=owner, active=True).first()
        cache[owner] = row.priority if row else 1000
    return cache[owner]


def _value(ci, attribute):
    return getattr(ci, attribute) if attribute in CORE else ci.attributes.get(attribute)


def _set(ci, attribute, value, owner):
    if attribute in CORE: setattr(ci, attribute, value if value is not None else '')
    elif value is None: ci.attributes.pop(attribute, None)
    else: ci.attributes[attribute] = value
    ci.attribute_sources[attribute] = owner


# ---------------------------------------------------------------- serializers

def ci_data(p, ci, detail=False):
    data = {'id': str(ci.id), 'ci_no': ci.ci_no, 'name': ci.name, 'type': ci.type, 'status': ci.status,
            'serial_number': ci.serial_number, 'source': ci.source, 'portal_visible': ci.portal_visible, 'critical': ci.critical,
            'asset_id': str(ci.asset_id) if ci.asset_id else None, 'version': ci.row_version, 'owner_group': {'id': str(ci.owner_group_id), 'name': ci.owner_group.name} if ci.owner_group_id else None,
            'merged_into': str(ci.merged_into_id) if ci.merged_into_id else None}
    if detail:
        data['attributes'] = [{'key': k, 'value': v, 'source': ci.attribute_sources.get(k, '')} for k, v in sorted(ci.attributes.items())]
        data['core_sources'] = {k: ci.attribute_sources.get(k, '') for k in CORE}
        # The other end of a relation is shown only when the reader may see that CI (ROW restrictions).
        visible = ci_query(p).values('id')
        data['outgoing'] = [relation_data(r) for r in CIRelation.objects.filter(source=ci, target_id__in=visible).select_related('target').order_by('type', 'target__ci_no')]
        data['incoming'] = [relation_data(r) for r in CIRelation.objects.filter(target=ci, source_id__in=visible).select_related('source').order_by('type', 'source__ci_no')]
        data['open_conflicts'] = ReconciliationConflict.objects.filter(ci=ci, status='OPEN').count()
        data['can_manage'] = manager(p)
    return data


def relation_data(r):
    return {'id': str(r.id), 'type': r.type, 'label': RELATION_LABELS.get(r.type) or relation_types(r.source.organization).get(r.type, r.type), 'origin': r.origin,
            'source': {'id': str(r.source_id), 'ci_no': r.source.ci_no, 'name': r.source.name},
            'target': {'id': str(r.target_id), 'ci_no': r.target.ci_no, 'name': r.target.name}}


def source_data(row):
    return {'id': str(row.id), 'code': row.code, 'name': row.name, 'priority': row.priority, 'active': row.active, 'version': row.row_version}


def conflict_data(c):
    return {'id': str(c.id), 'kind': c.kind, 'status': c.status, 'source': c.source.code if c.source_id else '직접 확인', 'attribute': c.attribute,
            'ci': {'id': str(c.ci_id), 'ci_no': c.ci.ci_no, 'name': c.ci.name} if c.ci_id else None,
            'current_value': c.current_value, 'incoming_value': c.incoming_value, 'record': c.record,
            'candidates': c.candidates, 'resolution': c.resolution, 'version': c.row_version,
            'created_at': c.created_at.isoformat(), 'resolved_at': c.resolved_at.isoformat() if c.resolved_at else None}


def baseline_data(b):
    return {'id': str(b.id), 'name': b.name, 'note': b.note, 'counts': b.counts, 'created_at': b.created_at.isoformat(),
            'created_by': b.created_by.display_name}


# ---------------------------------------------------------------- command plumbing

def authorize(p, op, target):
    if op == 'cmdb_ci_update':
        if not rules.owns(p, get_ci(p, target, lock=True)): require_manager(p)  # what the owner group may write is checked in update_ci
    else: require_manager(p)


def replay(p, op, data, result, target):
    if op in ('cmdb_ci_create', 'cmdb_ci_update') and 'id' in result: return ci_data(p, get_ci(p, result['id']), True)
    return result


def mutate(p, op, data, request_id, target):
    handlers = {'cmdb_ci_create': create_ci, 'cmdb_ci_update': update_ci, 'cmdb_relation': save_relation,
                'cmdb_source': save_source, 'cmdb_import': import_records, 'cmdb_conflict': resolve_conflict,
                'cmdb_merge': merge_command, 'cmdb_baseline': create_baseline, 'cmdb_check': steps.check_ci, 'cmdb_review': steps.round_command}
    from . import ci_attributes
    handlers.update(cmdb_type_attr_create=ci_attributes.create, cmdb_type_attr_update=ci_attributes.update)
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 CMDB 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)


def _attributes(raw):
    if raw is None: return {}
    if not isinstance(raw, dict) or len(raw) > MAX_ATTRIBUTES: s.fail('INVALID_ATTRIBUTES', f'속성은 키-값 객체로 최대 {MAX_ATTRIBUTES}개입니다.')
    result = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not key.replace('_', '').isalnum() or not 1 <= len(key) <= 80 or key in CORE:
            s.fail('INVALID_ATTRIBUTES', f'속성 키를 확인하십시오: {key}')
        if value is not None and not isinstance(value, (str, int, float, bool)): s.fail('INVALID_ATTRIBUTES', f'속성 값은 문자·숫자·참거짓만 가능합니다: {key}')
        if isinstance(value, str) and len(value) > 2000: s.fail('INVALID_ATTRIBUTES', f'속성 값이 너무 깁니다: {key}')
        result[key] = value
    return result


TYPE_LABELS = {'SERVICE': '서비스', 'APPLICATION': '애플리케이션', 'DATABASE': '데이터베이스', 'MIDDLEWARE': '미들웨어', 'SERVER': '서버', 'VIRTUAL_MACHINE': '가상 머신',
               'NETWORK': '네트워크', 'STORAGE': '스토리지', 'SECURITY': '보안'}


def type_choices(organization):
    """What the type of a new CI suggests: the usual types and the ones already in use. Another type can be typed."""
    used = set(ConfigurationItem.objects.filter(organization=organization).values_list('type', flat=True))
    return [*TYPE_LABELS.items(), *((x, x) for x in sorted(used - set(TYPE_LABELS)))]


def _asset(p, raw):
    if raw in (None, ''): return None
    asset = Asset.objects.filter(organization=p.organization, id=s.identifier(raw)).first()
    if not asset: s.fail('NOT_FOUND', '연결할 자산을 찾을 수 없습니다.', 404)
    return asset


def _group(p, raw):
    if raw in (None, ''): return None
    group = Group.objects.filter(organization=p.organization, id=s.identifier(raw), active=True).first()
    if not group: s.fail('INVALID_GROUP', '활성 작업그룹을 선택하십시오.')
    return group


def _status(raw):
    if raw not in CI_STATUSES: s.fail('INVALID_STATUS', 'CI 상태는 ACTIVE, INACTIVE, RETIRED 중 하나입니다.')
    return raw


def registration(p):
    """What the form [구성항목 등록] offers: groups, the services in operation and the fields of each type (CI-01)."""
    from . import ci_attributes
    from .models import CiTypeAttribute
    ci_attributes.ensure(p.organization)
    rows = CiTypeAttribute.objects.filter(organization=p.organization, active=True).order_by('ci_type', 'order', 'key')
    services = ConfigurationItem.objects.filter(organization=p.organization, type='SERVICE').exclude(status__in=['RETIRED', 'MERGED']).order_by('name')
    return dict(owner_groups=list(Group.objects.filter(organization=p.organization, active=True).order_by('name')), services=list(services),
                type_fields=[dict(key=d.key, label=d.label, type={'NUMBER': 'number', 'DATE': 'date', 'BOOLEAN': 'boolean'}.get(d.data_type, 'text'), ci_type=d.ci_type, required=d.required) for d in rows])


def create_ci(p, data, request_id, target):
    s.check_fields(data, ['ci_no', 'name', 'type', 'status', 'serial_number', 'asset_id', 'attributes', 'portal_visible', 'owner_group_id', 'service_id', 'reason'], ['ci_no', 'name', 'type', 'reason'])
    ci_no = s.text(data, 'ci_no', 80)
    if ConfigurationItem.objects.filter(organization=p.organization, ci_no=ci_no).exists(): s.fail('DUPLICATE_CI', '같은 CI 번호가 있습니다.', 409)
    visible = data.get('portal_visible', False)
    if type(visible) is not bool: s.fail('INVALID_VISIBILITY', '공개 여부는 boolean이어야 합니다.')
    attributes = {k: v for k, v in _attributes(data.get('attributes')).items() if v not in (None, '')}
    from .ci_attributes import check
    check(p.organization, s.text(data, 'type', 80), attributes, True)
    if rules.owner_needed(p.organization) and not data.get('owner_group_id'): s.fail('REQUIRED_FIELD', '담당 그룹을 선택하십시오.')
    service = get_ci(p, data['service_id']) if data.get('service_id') else None
    if service and (service.type != 'SERVICE' or service.status in ('RETIRED', 'MERGED')): s.fail('INVALID_SERVICE', '연결 서비스는 운영 중인 서비스 구성항목에서 고르십시오.')
    asset = _asset(p, data.get('asset_id'))
    rules.linkable(asset)
    ci = ConfigurationItem(organization=p.organization, ci_no=ci_no, name=s.text(data, 'name', 200), type=s.text(data, 'type', 80),
                           status=_status(data.get('status', 'ACTIVE')), serial_number=s.text(data, 'serial_number', 200, False),
                           asset=asset, portal_visible=visible, attributes=attributes, source=MANUAL, owner_group=_group(p, data.get('owner_group_id')))
    ci.attribute_sources = {k: MANUAL for k in [*CORE, *attributes]}
    ci.save()
    s.record(p, ci, 'CI_CREATED', request_id, after={'ci_no': ci.ci_no, 'reason': s.text(data, 'reason', 500)})
    from .objects import created
    created(p, 'CI', ci)
    if service:  # what uses it is told at registration; later relations follow the rules of a change (CI-02)
        row = CIRelation.objects.create(organization=p.organization, source=service, target=ci, type='DEPENDS_ON', created_by=p)
        s.record(p, row, 'CI_RELATION_ADDED', request_id, after={'source': service.ci_no, 'target': ci.ci_no, 'type': row.type, 'reason': '등록할 때 연결'})
    return ci_data(p, ci, True), 201


def update_ci(p, data, request_id, target):
    s.check_fields(data, ['name', 'type', 'status', 'serial_number', 'asset_id', 'attributes', 'portal_visible', 'critical', 'owner_group_id', 'change_id', 'reason', 'expected_version'], ['expected_version', 'reason'])
    ci = get_ci(p, target, lock=True)
    s.version(ci, data)
    if ci.status == 'MERGED': s.fail('INVALID_STATE', '병합된 CI는 수정할 수 없습니다.', 409)
    change = _allowed(p, ci, data)
    before = {'status': ci.status, **({'critical': ci.critical} if 'critical' in data else {}), 'owner_group': ci.owner_group.name if ci.owner_group_id else None, **{k: _value(ci, k) for k in CORE},
              **{k: ci.attributes.get(k) for k in (data.get('attributes') or {})}}
    for key, limit in (('name', 200), ('type', 80)):
        if key in data: _set(ci, key, s.text(data, key, limit), MANUAL)
    if 'serial_number' in data: _set(ci, 'serial_number', s.text(data, 'serial_number', 200, False), MANUAL)
    warned, gone = '', False
    if 'status' in data:
        gone = _status(data['status']) == 'RETIRED' and ci.status != 'RETIRED'
        if gone: warned = rules.retirable(ci); ci.retired_at = timezone.now()
        ci.status = data['status']
    if 'owner_group_id' in data: ci.owner_group = _group(p, data['owner_group_id'])
    if 'asset_id' in data:
        ci.asset = _asset(p, data['asset_id'])
        rules.linkable(ci.asset, ci)
    if 'portal_visible' in data:
        if type(data['portal_visible']) is not bool: s.fail('INVALID_VISIBILITY', '공개 여부는 boolean이어야 합니다.')
        ci.portal_visible = data['portal_visible']
    if 'critical' in data:
        if type(data['critical']) is not bool: s.fail('INVALID_FIELD', '핵심 서비스 여부는 참/거짓입니다.')
        ci.critical = data['critical']
    values = _attributes(data.get('attributes'))
    if values or ci.type != before['type']:
        from .ci_attributes import check
        if ci.type != before['type']:  # new type: the whole resulting attribute set must satisfy its definitions
            check(p.organization, ci.type, {**ci.attributes, **values}, True)
        else:
            check(p.organization, ci.type, values, False, ci.attributes)
    for key, value in values.items(): _set(ci, key, value, MANUAL)
    s.bump(ci); ci.save()
    s.record(p, ci, 'CI_UPDATED', request_id, before=before, after={
        'status': ci.status, **({'critical': ci.critical} if 'critical' in data else {}), 'owner_group': ci.owner_group.name if ci.owner_group_id else None, **{k: _value(ci, k) for k in CORE}, **{k: ci.attributes.get(k) for k in values},
        'reason': s.text(data, 'reason', 500), **({'change': change.number} if change else {}), **({'warning': warned} if warned else {})})
    if gone: steps.retired(p, ci, warned)
    return ci_data(p, ci, True), 200


def _allowed(p, ci, data):
    """Who may write what: the owner group its own fields; everything else the configuration managers, and only under a
    change in progress where the workflow says so. Returns that change."""
    controlled = {k for k in ('type', 'status', 'serial_number') if k in data and data[k] != getattr(ci, k)}
    given = data.get('attributes') if isinstance(data.get('attributes'), dict) else {}
    controlled |= {k for k, v in given.items() if k not in rules.OWN and v != ci.attributes.get(k)}
    if not manager(p) and (controlled or {'asset_id', 'portal_visible', 'critical', 'owner_group_id'} & set(data)):
        s.fail('FORBIDDEN', '담당 그룹은 이름·위치·설명만 고칠 수 있습니다.', 403)
    if controlled and rules.change_only(p.organization) or data.get('change_id'): return rules.under_change(p, data.get('change_id'), [ci])
    return None


def save_relation(p, data, request_id, target):
    s.check_fields(data, ['action', 'source_id', 'target_id', 'type', 'reason', 'change_id'], ['action', 'source_id', 'target_id', 'type', 'reason'])
    kinds = relation_types(p.organization)
    if data['type'] not in kinds and data['action'] != 'REMOVE': s.fail('INVALID_RELATION', '관계 유형을 확인하십시오: ' + ', '.join(kinds))
    source, dest = get_ci(p, data['source_id']), get_ci(p, data['target_id'])
    if source.id == dest.id: s.fail('INVALID_RELATION', '자기 자신과는 관계를 맺을 수 없습니다.')
    if 'MERGED' in (source.status, dest.status): s.fail('INVALID_STATE', '병합된 CI에는 관계를 둘 수 없습니다.', 409)
    reason = s.text(data, 'reason', 500)
    if rules.change_only(p.organization) or data.get('change_id'):
        reason = f"{reason} · 변경 {rules.under_change(p, data.get('change_id'), [source, dest]).number}"
    existing = CIRelation.objects.filter(source=source, target=dest, type=data['type']).first()
    if data['action'] == 'ADD':
        if existing: s.fail('DUPLICATE_RELATION', '이미 있는 관계입니다.', 409)
        if dependency(data['type']) and dest.id in _walk(p.organization, [source.id], 'impacted', MAX_DEPTH)[0]:
            s.fail('RELATION_CYCLE', '의존 관계가 순환합니다.', 409)
        row = CIRelation.objects.create(organization=p.organization, source=source, target=dest, type=data['type'], created_by=p)
        s.record(p, row, 'CI_RELATION_ADDED', request_id, after={'source': source.ci_no, 'target': dest.ci_no, 'type': row.type, 'reason': reason})
        return relation_data(row), 201
    if data['action'] != 'REMOVE': s.fail('INVALID_RELATION', '동작은 ADD 또는 REMOVE입니다.')
    if not existing: s.fail('NOT_FOUND', '관계를 찾을 수 없습니다.', 404)
    s.record(p, existing, 'CI_RELATION_REMOVED', request_id, before={'source': source.ci_no, 'target': dest.ci_no, 'type': existing.type}, after={'reason': reason})
    existing.delete()
    return {'removed': True}, 200


def save_source(p, data, request_id, target):
    s.check_fields(data, ['code', 'name', 'priority', 'active', 'expected_version', 'reason'], ['code', 'name', 'priority', 'active', 'expected_version', 'reason'])
    code = s.text(data, 'code', 40).upper()
    if code == MANUAL or not code.replace('_', '').isalnum(): s.fail('INVALID_SOURCE', '출처 코드는 영문·숫자·밑줄이며 MANUAL은 예약어입니다.')
    priority = data['priority']
    if type(priority) is not int or not 1 <= priority <= 999: s.fail('INVALID_SOURCE', '우선순위는 1~999 정수입니다(작을수록 우선).')
    if type(data['active']) is not bool: s.fail('INVALID_SOURCE', '사용 여부를 확인하십시오.')
    row = DiscoverySource.objects.select_for_update().filter(organization=p.organization, code=code).first()
    if type(data['expected_version']) is not int or data['expected_version'] != (row.row_version if row else 0):
        s.fail('VERSION_CONFLICT', '출처 설정이 변경되었습니다. 다시 확인하십시오.', 409)
    before = source_data(row) if row else {}
    row = row or DiscoverySource(organization=p.organization, code=code, row_version=0, updated_by=p)
    row.name = s.text(data, 'name', 200); row.priority = priority; row.active = data['active']; row.updated_by = p
    row.row_version += 1; row.save()
    s.record(p, row, 'DISCOVERY_SOURCE_SAVED', request_id, before=before, after={**source_data(row), 'reason': s.text(data, 'reason', 500)})
    return source_data(row), 200


# ---------------------------------------------------------------- reconciliation

def _identify(org, record):
    base = ConfigurationItem.objects.filter(organization=org).select_related('merged_into')
    if record.get('ci_no'):
        found = base.filter(ci_no=record['ci_no']).first()
        if found: return [_survivor(found)]
    live = base.exclude(status='MERGED')
    if record.get('serial_number'):
        found = list(live.filter(serial_number=record['serial_number'])[:5])
        if found: return found
    if record.get('name') and record.get('type'):
        return list(live.filter(name=record['name'], type=record['type'])[:5])
    return []


def _clean_record(raw, kinds=CI_RELATION_TYPES):
    if not isinstance(raw, dict): s.fail('INVALID_RECORD', '레코드는 객체여야 합니다.')
    unknown = set(raw) - {'ci_no', 'name', 'type', 'serial_number', 'attributes', 'relations', 'software'}
    if unknown: s.fail('INVALID_RECORD', '알 수 없는 항목: ' + ', '.join(sorted(unknown)))
    record = {}
    for key, limit in (('ci_no', 80), ('name', 200), ('type', 80), ('serial_number', 200)):
        value = raw.get(key)
        if value in (None, ''): continue
        if not isinstance(value, (str, int)) or len(str(value)) > limit: s.fail('INVALID_RECORD', f'{key} 값을 확인하십시오.')
        record[key] = str(value).strip()
    if not (record.get('ci_no') or record.get('serial_number') or (record.get('name') and record.get('type'))):
        s.fail('INVALID_RECORD', 'CI 번호, 일련번호, 이름+유형 중 하나는 있어야 식별할 수 있습니다.')
    record['attributes'] = _attributes(raw.get('attributes'))
    relations = raw.get('relations') or []
    if not isinstance(relations, list) or len(relations) > 50: s.fail('INVALID_RECORD', '관계는 최대 50개입니다.')
    for rel in relations:
        if not isinstance(rel, dict) or rel.get('type') not in kinds or not isinstance(rel.get('target_ci_no'), str):
            s.fail('INVALID_RECORD', '관계는 {"type", "target_ci_no"} 형식입니다.')
    record['relations'] = [{'type': r['type'], 'target_ci_no': r['target_ci_no']} for r in relations]
    if 'software' in raw:  # SAM (phase F): installed software reported by the same discovery source
        if not isinstance(raw['software'], list): s.fail('INVALID_RECORD', 'software는 목록입니다.')
        record['software'] = raw['software']
    return record


def _conflict(run, ci, kind, record, attribute='', current=None, incoming=None, candidates=()):
    if kind in ('ATTRIBUTE', 'RELATION', 'NEW'):
        same = ReconciliationConflict.objects.filter(organization=run.organization, ci=ci, kind=kind, attribute=attribute, source=run.source,
                                                     status__in=['OPEN', 'REJECTED'], **({'incoming_value__isnull': True} if incoming is None else {'incoming_value': incoming}))
        if same.exists(): return False
    if kind == 'DUPLICATE':
        ids = sorted(candidates)
        if ReconciliationConflict.objects.filter(organization=run.organization, kind='DUPLICATE', status__in=['OPEN', 'REJECTED'], candidates=ids).exists(): return False
        candidates = ids
    ReconciliationConflict.objects.create(organization=run.organization, run=run, source=run.source, kind=kind, ci=ci, attribute=attribute,
                                          current_value=current, incoming_value=incoming, record=record, candidates=list(candidates))
    return True


def list_record(run, record, counts, errors, label):
    """Compares one cleaned record with the register and writes nothing but the differences (ADR-076)."""
    org = run.organization
    def add(ci, kind, *args, **kwargs):
        if _conflict(run, ci, kind, record, *args, **kwargs): counts['conflicts'] += 1
    found = _identify(org, record)
    if len(found) > 1: add(None, 'AMBIGUOUS', candidates=[str(c.id) for c in found]); return
    if not found: add(None, 'NEW', record.get('ci_no') or record.get('serial_number') or record['name']); return
    ci, before = found[0], counts['conflicts']
    values = {**{k: record[k] for k in CORE if k in record}, **record['attributes']}
    differs = [k for k, v in values.items() if _value(ci, k) != v and not (k in CORE and v in (None, '') and not _value(ci, k))]
    for key in differs: add(ci, 'ATTRIBUTE', key, _value(ci, key), values[key])
    for rel in record['relations']:
        dest = ConfigurationItem.objects.filter(organization=org, ci_no=rel['target_ci_no']).select_related('merged_into').first()
        dest = _survivor(dest) if dest else None
        if not dest or dest.id == ci.id:
            if len(errors) < MAX_ERRORS: errors.append({'row': label, 'code': 'RELATION_TARGET', 'message': f"관계 대상 {rel['target_ci_no']}을(를) 찾을 수 없습니다."})
        elif not CIRelation.objects.filter(source=ci, target=dest, type=rel['type']).exists():
            differs.append(rel['type']); add(ci, 'RELATION', rel['type'], None, dest.ci_no)
    if 'software' in record:
        from .sam import record_installs
        counts['software'] = counts.get('software', 0) + record_installs(org, ci, record['software'], run.source.code)
    if counts['conflicts'] == before: counts['unchanged'] += 1
    review = None if run.dry_run else steps.open_review(org)
    if review and ci.status in steps.LIVE: steps.note_check(review, ci, 'DIFFERENT' if differs else 'SAME', source=run.source.code)


def apply_record(run, record, ci=None, counts=None, errors=None, label=''):
    """Apply one cleaned record. `ci` forces the target (manager resolved an AMBIGUOUS conflict)."""
    org, code = run.organization, run.source.code
    counts = counts if counts is not None else {}
    errors = errors if errors is not None else []
    cache = {}
    if ci is None:
        found = _identify(org, record)
        if len(found) > 1:
            if _conflict(run, None, 'AMBIGUOUS', record, candidates=[str(c.id) for c in found]): counts['conflicts'] = counts.get('conflicts', 0) + 1
            return None
        ci = found[0] if found else None
    if ci is None:
        ci_no = record.get('ci_no') or 'CI-' + uuid.uuid4().hex[:10].upper()
        ci = ConfigurationItem(organization=org, ci_no=ci_no, name=record.get('name') or ci_no, type=record.get('type') or 'UNKNOWN',
                               serial_number=record.get('serial_number', ''), attributes=dict(record['attributes']), source=code)
        ci.attribute_sources = {k: code for k in [*CORE, *record['attributes']]}
        ci.save()
        counts['created'] = counts.get('created', 0) + 1
        changed = True
    else:
        ci = ConfigurationItem.objects.select_for_update(of=('self',)).get(id=ci.id)
        incoming_priority = _priority(org, code, cache)
        changed = False
        values = {k: record[k] for k in CORE if k in record}
        values.update(record['attributes'])
        for attribute, value in values.items():
            current = _value(ci, attribute)
            if current == value or (attribute in CORE and value in (None, '') and not current): continue
            # CIs created before per-attribute ownership (pre-0028) fall back to the CI's source (MANUAL).
            owner = ci.attribute_sources.get(attribute) or ci.source
            if current in (None, '') or incoming_priority <= _priority(org, owner, cache):
                _set(ci, attribute, value, code); changed = True
            elif _conflict(run, ci, 'ATTRIBUTE', record, attribute, current, value):
                counts['conflicts'] = counts.get('conflicts', 0) + 1
        if changed:
            s.bump(ci); ci.save(); counts['updated'] = counts.get('updated', 0) + 1
        else: counts['unchanged'] = counts.get('unchanged', 0) + 1
    if ci.serial_number:
        others = list(ConfigurationItem.objects.filter(organization=org, serial_number=ci.serial_number).exclude(status='MERGED').exclude(id=ci.id).values_list('id', flat=True)[:5])
        if others and _conflict(run, ci, 'DUPLICATE', record, 'serial_number', candidates=[str(ci.id), *map(str, others)]):
            counts['conflicts'] = counts.get('conflicts', 0) + 1
    if 'software' in record:
        from .sam import record_installs
        counts['software'] = counts.get('software', 0) + record_installs(org, ci, record['software'], code)
    for rel in record['relations']:
        dest = ConfigurationItem.objects.filter(organization=org, ci_no=rel['target_ci_no']).select_related('merged_into').first()
        dest = _survivor(dest) if dest else None
        if not dest or dest.id == ci.id:
            if len(errors) < MAX_ERRORS: errors.append({'row': label, 'code': 'RELATION_TARGET', 'message': f"관계 대상 {rel['target_ci_no']}을(를) 찾을 수 없습니다."})
            continue
        if dependency(rel['type']) and not CIRelation.objects.filter(source=ci, target=dest, type=rel['type']).exists() \
                and dest.id in _walk(org, [ci.id], 'impacted', MAX_DEPTH)[0]:
            if len(errors) < MAX_ERRORS: errors.append({'row': label, 'code': 'RELATION_CYCLE', 'message': f"{ci.ci_no} → {dest.ci_no} 의존 관계가 순환합니다."})
            continue
        _, made = CIRelation.objects.get_or_create(organization=org, source=ci, target=dest, type=rel['type'], defaults={'origin': code})
        if made: counts['relations'] = counts.get('relations', 0) + 1
    return ci


def reconcile(p, source, records, dry_run=False, request_id=None, reason=''):
    run = ReconciliationRun.objects.create(organization=p.organization, source=source, actor=p, dry_run=dry_run)
    counts = dict(records=len(records), created=0, updated=0, unchanged=0, conflicts=0, relations=0, failed=0)
    errors = []
    listing, kinds = steps.lists_only(p.organization), relation_types(p.organization)
    review = None if dry_run or listing else steps.open_review(p.organization)
    for index, raw in enumerate(records, start=1):
        try:
            with transaction.atomic():
                record, before = _clean_record(raw, kinds), counts['conflicts']
                if listing: list_record(run, record, counts, errors, index)
                else:
                    ci = apply_record(run, record, counts=counts, errors=errors, label=index)
                    if review and ci and ci.status in steps.LIVE: steps.note_check(review, ci, 'DIFFERENT' if counts['conflicts'] > before else 'SAME', source=source.code)
                if dry_run: transaction.set_rollback(True)
        except s.BusinessError as exc:
            counts['failed'] += 1
            if listing and not dry_run: _failed(run, raw, exc.message)
            if len(errors) < MAX_ERRORS: errors.append({'row': index, 'code': exc.code, 'message': exc.message})
    run.counts = counts; run.errors = errors; run.save(update_fields=['counts', 'errors'])
    s.record(p, run, 'CMDB_RECONCILE_DRY_RUN' if dry_run else 'CMDB_RECONCILED', request_id or uuid.uuid4(),
             after={'source': source.code, 'counts': counts, 'reason': reason})
    if not dry_run: steps.collected(run)
    return run


def _failed(run, raw, message):
    """A target that could not be collected is no retired one: it stays to be looked at."""
    record = raw if isinstance(raw, dict) and len(str(raw)) < 10000 else {}
    name = str(record.get('ci_no') or record.get('serial_number') or record.get('name') or '')[:80]
    if ReconciliationConflict.objects.filter(organization=run.organization, kind='FAILED', source=run.source, attribute=name, status='OPEN').exists(): return
    ci = ConfigurationItem.objects.filter(organization=run.organization, ci_no=name).exclude(status='MERGED').first() if name else None
    ReconciliationConflict.objects.create(organization=run.organization, run=run, source=run.source, kind='FAILED', ci=ci, attribute=name, incoming_value=message, record=record)
    review = steps.open_review(run.organization)
    if review and ci and ci.status in steps.LIVE and not review.checks.filter(ci=ci).exists(): steps.note_check(review, ci, 'FAILED', message, run.source.code)


def import_records(p, data, request_id, target):
    s.check_fields(data, ['source', 'records', 'dry_run', 'reason'], ['source', 'records', 'reason'])
    source = DiscoverySource.objects.filter(organization=p.organization, code=str(data['source']).upper(), active=True).first()
    if not source: s.fail('INVALID_SOURCE', '사용 중인 수집 출처를 지정하십시오.')
    records = data['records']
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_RECORDS: s.fail('INVALID_RECORD', f'레코드는 1~{MAX_RECORDS}건입니다.')
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_RECORD', '검증만 실행 여부를 확인하십시오.')
    run = reconcile(p, source, records, dry_run, request_id, s.text(data, 'reason', 500))
    return {'id': str(run.id), 'dry_run': dry_run, 'counts': run.counts, 'errors': run.errors}, 200


def integration_sink(job, data, settings, actor):
    """Integration (webhook) target ``cmdb_source``: discovery tools post CI records with run_as rights."""
    from .integrations.mapping import path, MISSING, MappingError
    if not manager(actor): raise MappingError('CMDB_FORBIDDEN')
    source = DiscoverySource.objects.filter(organization=job.organization, code=settings['cmdb_source'], active=True).first()
    if not source: raise MappingError('CMDB_SOURCE_INACTIVE')
    rows = path(data, settings.get('items_path', ''))
    if rows is MISSING: raise MappingError('MISSING_ITEMS')
    if not isinstance(rows, list): rows = [rows]
    if len(rows) > MAX_RECORDS: raise MappingError('ITEM_LIMIT')
    return reconcile(actor, source, rows, reason='연계 수집').counts


def resolve_conflict(p, data, request_id, target):
    s.check_fields(data, ['decision', 'ci_id', 'survivor_id', 'change_id', 'expected_version', 'reason'], ['decision', 'expected_version', 'reason'])
    c = ReconciliationConflict.objects.select_for_update(of=('self',)).select_related('source', 'run').filter(organization=p.organization, id=s.identifier(target)).first()
    if not c: s.fail('NOT_FOUND', '대사 충돌을 찾을 수 없습니다.', 404)
    s.version(c, data)
    if c.status != 'OPEN': s.fail('INVALID_STATE', '이미 처리한 충돌입니다.', 409)
    decision = data['decision']
    if decision not in ('ACCEPT', 'REJECT'): s.fail('INVALID_DECISION', 'ACCEPT 또는 REJECT를 지정하십시오.')
    reason = s.text(data, 'reason', 500)
    outcome = {}
    if decision == 'ACCEPT':
        if c.kind == 'ATTRIBUTE':
            ci = get_ci(p, c.ci_id, lock=True)
            if rules.change_only(p.organization) and c.attribute != 'name' and c.attribute not in rules.OWN or data.get('change_id'):
                outcome['change'] = rules.under_change(p, data.get('change_id'), [ci]).number
            _set(ci, c.attribute, c.incoming_value, c.source.code); s.bump(ci); ci.save()
            outcome.update(ci=ci.ci_no, attribute=c.attribute)
        elif c.kind == 'NEW':
            c.ci = _create_found(p, c, _clean_record(c.record, relation_types(p.organization)))
            outcome = {'ci': c.ci.ci_no}
        elif c.kind == 'RELATION':
            dest = ConfigurationItem.objects.filter(organization=p.organization, ci_no=c.incoming_value).first()
            save_relation(p, dict(action='ADD', source_id=str(c.ci_id), target_id=str(dest.id if dest else ''), type=c.attribute, reason=reason, **({'change_id': data['change_id']} if data.get('change_id') else {})), request_id, None)
            outcome = {'ci': c.ci.ci_no, 'relation': c.attribute, 'target': c.incoming_value}
        elif c.kind in ('FAILED', 'MISSING', 'CHECK'): outcome = {'ci': c.ci.ci_no if c.ci_id else c.attribute}  # what was done about it is in the reason
        elif c.kind == 'AMBIGUOUS':
            chosen = data.get('ci_id')
            if chosen not in (None, '') and chosen not in c.candidates: s.fail('INVALID_DECISION', '후보 CI 중에서 선택하십시오.')
            forced = get_ci(p, chosen) if chosen else None
            record = _clean_record(c.record, relation_types(p.organization))
            if forced is None:  # create: identification would find the same candidates again, so bypass it
                forced = _create_found(p, c, record)
            if steps.lists_only(p.organization): list_record(c.run, dict(record, ci_no=forced.ci_no), {'conflicts': 0, 'unchanged': 0}, [], '')
            else: apply_record(c.run, record, ci=forced)
            c.ci = forced
            outcome = {'ci': forced.ci_no}
        else:
            survivor = data.get('survivor_id')
            if survivor not in c.candidates: s.fail('INVALID_DECISION', '남길 CI(survivor_id)를 후보 중에서 선택하십시오.')
            kept = get_ci(p, survivor, lock=True)
            for other in c.candidates:
                if other != survivor:
                    dup = get_ci(p, other, lock=True)
                    if dup.status != 'MERGED': merge(p, kept, dup, request_id, reason)
            outcome = {'survivor': kept.ci_no}
    c.status = 'ACCEPTED' if decision == 'ACCEPT' else 'REJECTED'
    c.resolved_by = p; c.resolved_at = timezone.now(); c.resolution = reason; s.bump(c); c.save()
    s.record(p, c, 'CMDB_CONFLICT_RESOLVED', request_id, after={'kind': c.kind, 'decision': decision, 'reason': reason, **outcome})
    return conflict_data(c), 200


def _create_found(p, c, record):
    """Registers what a collection found, under its number unless that is taken."""
    number = record.get('ci_no')
    if not number or ConfigurationItem.objects.filter(organization=p.organization, ci_no=number).exists(): number = 'CI-' + uuid.uuid4().hex[:10].upper()
    ci = ConfigurationItem(organization=p.organization, ci_no=number, name=record.get('name') or 'UNKNOWN', type=record.get('type') or 'UNKNOWN',
                           serial_number=record.get('serial_number', ''), attributes=dict(record['attributes']), source=c.source.code)
    ci.attribute_sources = {k: c.source.code for k in [*CORE, *record['attributes']]}
    ci.save()
    return ci


def merge(p, survivor, duplicate, request_id, reason):
    """Move links and relations from `duplicate` to `survivor`; the duplicate stays as a MERGED tombstone."""
    if survivor.id == duplicate.id: s.fail('INVALID_MERGE', '같은 CI끼리는 병합할 수 없습니다.')
    if 'MERGED' in (survivor.status, duplicate.status): s.fail('INVALID_STATE', '이미 병합된 CI입니다.', 409)
    moved = dict(tickets=0, changes=0, relations=0)
    for link in TicketResource.objects.filter(ci=duplicate):
        if TicketResource.objects.filter(ticket=link.ticket, ci=survivor).exists(): link.delete()
        else: link.ci = survivor; link.save(update_fields=['ci']); moved['tickets'] += 1
    for link in ChangeCI.objects.filter(ci=duplicate):
        if ChangeCI.objects.filter(change=link.change, ci=survivor).exists(): link.delete()
        else: link.ci = survivor; link.save(update_fields=['ci']); moved['changes'] += 1
    for rel in CIRelation.objects.filter(Q(source=duplicate) | Q(target=duplicate)):
        src = survivor if rel.source_id == duplicate.id else rel.source
        dst = survivor if rel.target_id == duplicate.id else rel.target
        if src.id == dst.id or CIRelation.objects.filter(source=src, target=dst, type=rel.type).exclude(id=rel.id).exists(): rel.delete()
        else: rel.source, rel.target = src, dst; rel.save(update_fields=['source', 'target']); moved['relations'] += 1
    for key, value in duplicate.attributes.items():
        if key not in survivor.attributes:
            survivor.attributes[key] = value; survivor.attribute_sources[key] = duplicate.attribute_sources.get(key, duplicate.source)
    if not survivor.asset_id and duplicate.asset_id: survivor.asset_id = duplicate.asset_id; duplicate.asset = None
    s.bump(survivor); survivor.save()
    duplicate.status = 'MERGED'; duplicate.merged_into = survivor; s.bump(duplicate); duplicate.save()
    s.record(p, duplicate, 'CI_MERGED', request_id, after={'survivor': survivor.ci_no, 'duplicate': duplicate.ci_no, 'moved': moved, 'reason': reason})
    return moved


def merge_command(p, data, request_id, target):
    s.check_fields(data, ['survivor_id', 'duplicate_id', 'reason'], ['survivor_id', 'duplicate_id', 'reason'])
    survivor, duplicate = get_ci(p, data['survivor_id'], lock=True), get_ci(p, data['duplicate_id'], lock=True)
    moved = merge(p, survivor, duplicate, request_id, s.text(data, 'reason', 500))
    return {'survivor': ci_data(p, survivor), 'duplicate': ci_data(p, duplicate), 'moved': moved}, 200


# ---------------------------------------------------------------- impact analysis

def _walk(org, start_ids, direction, depth):
    """Breadth-first walk. 'impacted': CIs that rely on the start CIs; 'dependencies': what they rely on."""
    seen = {i: (0, None, None) for i in start_ids}
    frontier = deque(start_ids)
    truncated = False
    while frontier:
        current = frontier.popleft()
        level = seen[current][0]
        if level >= depth: continue
        if direction == 'impacted':
            edges = CIRelation.objects.filter(organization=org).filter(Q(target_id=current) | Q(source_id=current, type__in=SYMMETRIC))
        else:
            edges = CIRelation.objects.filter(organization=org).filter(Q(source_id=current) | Q(target_id=current, type__in=SYMMETRIC))
        for rel in edges.values('source_id', 'target_id', 'type'):
            nxt = rel['source_id'] if rel['target_id'] == current else rel['target_id']
            if nxt in seen: continue
            if len(seen) >= MAX_NODES: truncated = True; break
            seen[nxt] = (level + 1, current, rel['type'])
            frontier.append(nxt)
    for i in start_ids: seen.pop(i, None)
    return seen, truncated


def impacted_ids(org, ci_ids, depth=3):
    found, _ = _walk(org, list(ci_ids), 'impacted', depth)
    return set(ConfigurationItem.objects.filter(id__in=found).filter(status='ACTIVE').values_list('id', flat=True))  # one that is stopped does not count


def impact(p, ci, direction='impacted', depth=4):
    if direction not in ('impacted', 'dependencies'): s.fail('INVALID_DIRECTION', 'direction은 impacted 또는 dependencies입니다.', 400)
    if type(depth) is not int or not 1 <= depth <= MAX_DEPTH: s.fail('INVALID_DEPTH', f'depth는 1~{MAX_DEPTH}입니다.', 400)
    found, truncated = _walk(p.organization, [ci.id], direction, depth)
    labels = relation_types(p.organization)
    if direction == 'impacted':  # an item that is stopped or gone does not suffer (CI-03)
        live = set(ConfigurationItem.objects.filter(id__in=found, status='ACTIVE').values_list('id', flat=True))
        found = {k: v for k, v in found.items() if k in live}
    visible = {c.id: c for c in ci_query(p).filter(id__in=found).exclude(status='MERGED')}
    tickets = {}
    for row in TicketResource.objects.filter(ci_id__in=visible).exclude(ticket__status__in=DONE_TICKET).values('ci_id'):
        tickets[row['ci_id']] = tickets.get(row['ci_id'], 0) + 1
    changes = {}
    for row in ChangeCI.objects.filter(ci_id__in=visible, change__status__in=BUSY_CHANGE).values('ci_id'):
        changes[row['ci_id']] = changes.get(row['ci_id'], 0) + 1
    nodes = []
    for ident, (level, parent, kind) in sorted(found.items(), key=lambda x: (x[1][0], str(x[0]))):
        if ident not in visible: continue
        c = visible[ident]
        nodes.append({'id': str(c.id), 'ci_no': c.ci_no, 'name': c.name, 'type': c.type, 'status': c.status, 'depth': level,
                      'via': kind, 'via_label': labels.get(kind, kind), 'parent': str(parent),
                      'open_tickets': tickets.get(ident, 0), 'active_changes': changes.get(ident, 0)})
    return {'ci': ci_data(p, ci), 'direction': direction, 'depth': depth, 'count': len(nodes), 'truncated': truncated,
            'hidden': len(found) - len(nodes), 'nodes': nodes}


# ---------------------------------------------------------------- baselines

def _snapshot(org):
    rows = ConfigurationItem.objects.filter(organization=org).exclude(status='MERGED').order_by('ci_no')
    if rows.count() > MAX_BASELINE_CIS: s.fail('BASELINE_TOO_LARGE', f'기준선은 CI {MAX_BASELINE_CIS}건까지 저장합니다.')
    cis = {str(c.id): {'ci_no': c.ci_no, 'name': c.name, 'type': c.type, 'status': c.status, 'serial_number': c.serial_number,
                       'attributes': c.attributes} for c in rows}
    relations = sorted([str(r['source_id']), str(r['target_id']), r['type']]
                       for r in CIRelation.objects.filter(organization=org).values('source_id', 'target_id', 'type'))
    return {'cis': cis, 'relations': relations}


def create_baseline(p, data, request_id, target):
    s.check_fields(data, ['name', 'note'], ['name'])
    snap = _snapshot(p.organization)
    b = CIBaseline.objects.create(organization=p.organization, name=s.text(data, 'name', 200), note=s.text(data, 'note', 2000, False),
                                  created_by=p, snapshot=snap, counts={'cis': len(snap['cis']), 'relations': len(snap['relations'])})
    s.record(p, b, 'CI_BASELINE_CREATED', request_id, after={'name': b.name, 'counts': b.counts})
    return baseline_data(b), 201


def compare(p, baseline, other=None, limit=500):
    """Differences from `baseline` to `other` (another baseline) or to the current configuration."""
    old = baseline.snapshot
    new = other.snapshot if other else _snapshot(p.organization)
    # Only CIs the reader may see now (ROW restrictions) appear in the comparison, relations included.
    visible = {str(i) for i in ci_query(p).values_list('id', flat=True)}
    old_cis = {k: v for k, v in old.get('cis', {}).items() if k in visible}
    new_cis = {k: v for k, v in new.get('cis', {}).items() if k in visible}
    added = [dict(id=k, **new_cis[k]) for k in new_cis.keys() - old_cis.keys()]
    removed = [dict(id=k, **old_cis[k]) for k in old_cis.keys() - new_cis.keys()]
    changed = []
    for key in old_cis.keys() & new_cis.keys():
        before, after = old_cis[key], new_cis[key]
        fields = [f for f in ('name', 'type', 'status', 'serial_number') if before.get(f) != after.get(f)]
        attrs = sorted(k for k in set(before.get('attributes', {})) | set(after.get('attributes', {}))
                       if before.get('attributes', {}).get(k) != after.get('attributes', {}).get(k))
        if fields or attrs:
            changed.append({'id': key, 'ci_no': after['ci_no'], 'name': after['name'],
                            'changes': [{'field': f, 'before': before.get(f), 'after': after.get(f)} for f in fields] +
                                       [{'field': 'attributes.' + a, 'before': before.get('attributes', {}).get(a), 'after': after.get('attributes', {}).get(a)} for a in attrs]})
    names = {**{k: v['ci_no'] for k, v in old_cis.items()}, **{k: v['ci_no'] for k, v in new_cis.items()}}
    def rel(r): return {'source': names.get(r[0], r[0]), 'target': names.get(r[1], r[1]), 'type': r[2]}
    old_rel = {tuple(r) for r in old.get('relations', []) if r[0] in visible and r[1] in visible}
    new_rel = {tuple(r) for r in new.get('relations', []) if r[0] in visible and r[1] in visible}
    rel_added, rel_removed = sorted(new_rel - old_rel), sorted(old_rel - new_rel)
    by_no = lambda x: x.get('ci_no', '')
    return {'baseline': baseline_data(baseline), 'against': baseline_data(other) if other else 'CURRENT',
            'counts': {'added': len(added), 'removed': len(removed), 'changed': len(changed), 'relations_added': len(rel_added), 'relations_removed': len(rel_removed)},
            'added': sorted(added, key=by_no)[:limit], 'removed': sorted(removed, key=by_no)[:limit], 'changed': sorted(changed, key=by_no)[:limit],
            'relations_added': [rel(r) for r in rel_added[:limit]], 'relations_removed': [rel(r) for r in rel_removed[:limit]]}
