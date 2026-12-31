"""Metadata catalog: the single place that describes every business object (ADR-011, engine phase P0).

Maximo keeps objects, attributes, relationships and domains in its Database Configuration tables and
system settings in System Properties. Studio does the same here:

- MetaObject / MetaAttribute / MetaRelationship / MetaDomain / MetaDomainValue describe SYSTEM objects
  (the ten business objects implemented as Django models) and CUSTOM objects (published entities).
- SYSTEM rows are registered from code by `sync`; it is idempotent and runs whenever the fingerprint of
  the code definitions or of the configuration rows (extension attributes, relationships, entities,
  common code groups) changes (`ensure`). Operators may override labels and descriptions; sync keeps
  those overrides and never deletes rows (missing definitions become inactive).
- Status attributes point at SYNONYM domains whose internal values are the statuses business rules use.
  Phase P2 makes transitions configurable on top of these domains.
- System properties are registered in PROPERTIES with type, range and default; SystemProperty rows hold
  organization values. `prop()` is the only reader.
"""
import hashlib
import json
from django.db import IntegrityError, transaction
from django.db.models import Count, Max, Q, Sum
from django.utils import timezone
from . import services as s
from .access_cache import read_cached
from .models import (Tenant, MetaObject, MetaAttribute, MetaRelationship, MetaDomain, MetaDomainValue, MetaCatalogState,
                     SystemProperty, ObjectAttribute, ObjectRelationship, EntityDefinition, EntitySchemaVersion,
                     CommonCodeGroup, STATUSES, REQUEST_STATUSES, ASSET_STATUSES, PROBLEM_STATUSES, CHANGE_STATUSES,
                     RELEASE_STATUSES, WORK_ORDER_STATUSES, KNOWLEDGE_STATUSES, SLA_CONTRACT_STATUSES, SLA_EVALUATION_STATUSES, FEEDBACK_STATUSES)

CATALOG_VERSION = 18  # bump when the shape of registered system definitions changes

PACKAGES = {
    'CORE': '플랫폼 공통', 'ITSM': 'IT 서비스 관리', 'ITAM': 'IT 자산 관리', 'CMDB': '구성 관리',
    'PROCUREMENT': '구매·계약', 'CUSTOM': '사용자 정의',
}
OBJECT_PACKAGES = {
    'INCIDENT': 'ITSM', 'SERVICE_REQUEST': 'ITSM', 'PROBLEM': 'ITSM', 'CHANGE': 'ITSM', 'RELEASE': 'ITSM', 'WORK_ORDER': 'ITSM', 'KNOWLEDGE': 'ITSM', 'SLA_CONTRACT': 'ITSM', 'SLA_EVALUATION': 'ITSM', 'FEEDBACK': 'CORE',
    'ASSET': 'ITAM', 'CI': 'CMDB',
    'PURCHASE_REQUISITION': 'PROCUREMENT', 'PURCHASE_ORDER': 'PROCUREMENT', 'CONTRACT': 'PROCUREMENT',
    'SOURCE_CHANGE': 'CORE', 'DEPLOYMENT': 'CORE',  # IT resources (ADR-060 D2)
}

CI_STATUSES = ['ACTIVE', 'INACTIVE', 'RETIRED', 'MERGED']
REQUISITION_STATUSES = ['PENDING', 'APPROVED', 'REJECTED', 'ORDERED', 'CANCELLED']
ORDER_STATUSES = ['DRAFT', 'ORDERED', 'PART_RECEIVED', 'RECEIVED', 'CANCELLED']
EXTRA_LABELS = {'TRANSFERRED': '이관'}


def _label_functions():
    from .templatetags import desk_tags as t
    from .knowledge import STATUS_LABELS as knowledge
    from .slm import STATUS_LABELS as contract
    from .slm_evaluation import STATUS_LABELS as evaluation
    return dict(knowledge=lambda v: knowledge.get(v, v), contract=lambda v: contract.get(v, v), evaluation=lambda v: evaluation.get(v, v), state=t.state_label, change=t.change_label, asset=t.asset_label, cmdb=t.cmdb_label, purchase=t.purchase_label)


# object key -> (domain code, domain name, internal values, label function name, default internal value)
STATUS_DOMAINS = {
    'INCIDENT': ('INCIDENTSTATUS', '장애 상태', STATUSES, 'state', 'NEW'),
    'SERVICE_REQUEST': ('SRSTATUS', '서비스 요청 상태', REQUEST_STATUSES, 'state', None),
    'PROBLEM': ('PROBLEMSTATUS', '문제 상태', PROBLEM_STATUSES, 'change', 'NEW'),
    'CHANGE': ('CHANGESTATUS', '변경 상태', CHANGE_STATUSES, 'change', 'DRAFT'),
    'RELEASE': ('RELEASESTATUS', '릴리스 상태', RELEASE_STATUSES, 'change', 'PLANNING'),
    'WORK_ORDER': ('WOSTATUS', '작업지시 상태', WORK_ORDER_STATUSES, 'change', 'OPEN'),
    'KNOWLEDGE': ('KBSTATUS', '지식 상태', KNOWLEDGE_STATUSES, 'knowledge', 'DRAFT'),
    'FEEDBACK': ('FBSTATUS', '피드백 상태', FEEDBACK_STATUSES, 'change', 'NEW'),
    'SLA_CONTRACT': ('SLACSTATUS', 'SLA 계약 상태', SLA_CONTRACT_STATUSES, 'contract', 'DRAFT'),
    'SLA_EVALUATION': ('SLAESTATUS', '월 평가 상태', SLA_EVALUATION_STATUSES, 'evaluation', 'COLLECT'),
    'ASSET': ('ASSETSTATUS', '자산 상태', ASSET_STATUSES, 'asset', 'UNVERIFIED'),
    'CI': ('CISTATUS', '구성항목 상태', CI_STATUSES, 'cmdb', 'ACTIVE'),
    'PURCHASE_REQUISITION': ('PRSTATUS', '구매 요청 상태', REQUISITION_STATUSES, 'purchase', 'PENDING'),
    'PURCHASE_ORDER': ('POSTATUS', '발주 상태', ORDER_STATUSES, 'purchase', 'DRAFT'),
}


# ---- System properties (Maximo System Properties) ----

PROPERTIES = {
    'escalation.batch_size': dict(label='에스컬레이션 1회 점검 건수', category='자동화', type='integer', default=2000, minimum=10, maximum=2000,
                                  description='에스컬레이션 한 번 실행에서 점검하는 객체 수. 나머지는 다음 실행에서 이어서 점검합니다.'),
    'notification.max_attempts': dict(label='외부 알림 최대 발송 시도', category='알림', type='integer', default=5, minimum=1, maximum=10,
                                      description='메일·메신저 발송이 일시 오류일 때 재시도를 포함한 최대 시도 횟수.'),
    'import.max_rows': dict(label='CSV 가져오기 최대 행 수', category='데이터', type='integer', default=1000, minimum=1, maximum=1000,
                            description='업무 객체 CSV 가져오기 한 번에 처리하는 최대 행 수.'),
    'change.max_approvers': dict(label='변경 승인자 최대 인원', category='변경 관리', type='integer', default=5, minimum=1, maximum=10,
                                 description='변경 요청 한 건에 지정할 수 있는 승인자 수.'),
    'change.cab_group': dict(label='CAB 작업그룹 코드', category='변경 관리', type='text', default='CAB',
                             description='위험도별 승인선이 변경자문위원회(CAB)로 쓰는 작업그룹의 코드. 구성원이 승인 요청을 받습니다.'),
    'report.max_rows': dict(label='보고서 최대 행 수', category='보고서', type='integer', default=2000, minimum=10, maximum=2000,
                            description='보고서 실행 결과로 보관하는 최대 행 수.'),
    'nav.home_link': dict(label='왼쪽 메뉴에 통합 홈 표시', category='메뉴', type='boolean', default=False,
                          description='사용하면 왼쪽 메뉴 위에 통합 홈으로 가는 줄을 보입니다. 사용하지 않아도 화면 왼쪽 위의 제품 이름을 누르면 통합 홈으로 갑니다.'),
    'profile.own_contacts': dict(label='본인이 전화번호 수정', category='사용자', type='boolean', default=True,
                                 description='사용하면 화면 위의 이름을 누르면 나오는 내 사용자 정보에서 본인이 휴대전화와 사무실 전화를 고칩니다. 인사 시스템의 번호를 기준으로 쓰는 회사는 사용 안 함으로 바꾸십시오. 사용하는 동안에도 인사 연동이 번호를 보내면 그 번호로 바뀝니다.'),
    'number.sequential': dict(label='건 번호를 순번으로', category='건 번호', type='boolean', default=True,
                              description='사용하면 새 건의 번호를 INC-2026-000123처럼 약자와 순번으로 만들고, 사용하지 않으면 임의 문자로 만듭니다. 이미 있는 건의 번호는 바뀌지 않습니다. 패키지로 옮겨지지 않습니다.'),
    'number.year': dict(label='건 번호에 연도 넣기', category='건 번호', type='boolean', default=True, description='순번 앞에 연도를 넣고 해마다 1번부터 시작합니다. 순번을 사용할 때만 적용됩니다.'),
    'number.digits': dict(label='건 번호의 순번 자릿수', category='건 번호', type='integer', default=6, minimum=4, maximum=8, description='순번을 0으로 채우는 자릿수입니다. 순번을 사용할 때만 적용됩니다.'),
    'customer.several': dict(label='여러 고객사 사용', category='고객사', type='boolean', default=True,
                             description='사용하면 고객사마다 건과 설정을 나누고, 운영 중에도 고객사를 추가할 수 있습니다. 사용하지 않으면 한 고객사로만 씁니다. 첫 건을 등록하면 바꿀 수 없습니다. 패키지로 옮겨지지 않습니다.'),
    'role.minimums': dict(label='역할별 최소 인원', category='권한', type='role_minimums', default='ORG_ADMIN=2, POLICY_APPROVER=2, STANDARD_MANAGER=2, INTAKE=2, CHANGE_MANAGER=2, PROBLEM_MANAGER=2, KNOWLEDGE_REVIEWER=2, RELEASE_MANAGER=1, SERVICE_MANAGER=1, SERVICE_OWNER=1, CONFIGURATION_MANAGER=1, ASSET_MANAGER=1',
                          description='운영을 시작하기 전에 확인하는 인원입니다. 역할=인원을 쉼표로 잇습니다. 그룹이나 부서로 받은 사람도 실제 사람 수로 셉니다. 여기에 없는 역할은 확인하지 않습니다.'),
    'admin.join_all': dict(label='admin을 모든 역할·그룹에 넣기', category='권한', type='boolean', default=True,
                           description='사용하면 설치할 때 만든 admin 계정에 모든 역할, 작업그룹, 고객사를 배정하고, 나중에 만든 것에도 자동으로 넣습니다. 화면에서 뺀 것은 다시 넣지 않습니다. 사용하지 않으면 새로 넣지 않으며, 이미 넣은 것은 역할·그룹 화면에서 뺍니다. 운영 환경에서는 등록과 승인을 한 사람이 모두 할 수 있으므로 끄는 것을 권합니다. 패키지로 옮겨지지 않습니다.'),
    'package.approval_required': dict(label='구성 이관 승인 필수', category='구성 패키지', type='boolean', default=True,
                                      description='사용하면 구성 패키지를 이관 요청(비교·승인·적용)으로만 적용합니다. 혼자 쓰는 개발계는 사용 안 함으로 바꾸면 바로 가져올 수 있습니다. 패키지로 옮겨지지 않습니다.'),
}
from .code_rules import properties as _code_rules, terms_of, valid_rule  # noqa: E402
PROPERTIES.update(_code_rules())
LAUNCH = {'number.sequential': 'number', 'number.year': 'number', 'number.digits': 'number', 'customer.several': 'customers'}  # locked by the first record -> item of launch_checks

DEPLOYMENT_SETTINGS = [  # read-only, set by environment variables at deployment (never secrets)
    ('AUTH_MODE', '인증 방식'), ('TIME_ZONE', '시간대'), ('LANGUAGE_CODE', '언어'),
]


def _parse(definition, raw):
    if definition['type'] == 'integer':
        try: value = int(raw)
        except (TypeError, ValueError): return None
        return value if definition['minimum'] <= value <= definition['maximum'] else None
    if definition['type'] == 'boolean':
        return {'true': True, 'false': False}.get(str(raw).lower())
    if definition['type'] == 'code_rule': return raw if isinstance(raw, str) and valid_rule(definition['target'], raw) else None
    if definition['type'] == 'code_terms' and (not isinstance(raw, str) or terms_of(raw) is None): return None
    if definition['type'] == 'role_minimums':
        from .launch_checks import minimums
        if not isinstance(raw, str) or minimums(raw) is None: return None
    return raw if isinstance(raw, str) and len(raw) <= 500 else None


def prop(organization, key):
    """Effective value of a system property for an organization (stored value, else the registered default)."""
    definition = PROPERTIES[key]
    raw = SystemProperty.objects.filter(organization=organization, key=key).values_list('value', flat=True).first()
    if raw is None or raw == '': return definition['default']
    value = _parse(definition, raw)
    return definition['default'] if value is None else value


def properties(organization):
    stored = {row.key: row for row in SystemProperty.objects.filter(organization=organization).select_related('updated_by')}
    from .launch_checks import badge
    launches = {item: badge(organization, item) for item in dict.fromkeys(LAUNCH.values())}
    rows = []
    for key, d in PROPERTIES.items():
        row = stored.get(key)
        launch = launches.get(LAUNCH.get(key))  # decided before the first record (ADR-092)
        rows.append(dict(key=key, label=d['label'], category=d['category'], type=d['type'], default=d['default'],
                         minimum=d.get('minimum'), maximum=d.get('maximum'), description=d['description'],
                         locked=bool(launch and launch['state'] == 'CLOSED'), launch=launch and dict(state=launch['state'], text=launch['text'], why=launch['why']),
                         value=prop(organization, key), customized=bool(row and row.value != ''), version=row.row_version if row else 0,
                         updated_by=row.updated_by.display_name if row else None, updated_at=row.updated_at.isoformat() if row else None))
    return sorted(rows, key=lambda r: (r['category'], r['key']))


def deployment_settings():
    from django.conf import settings
    return [dict(key=k, label=label, value=str(getattr(settings, k, ''))) for k, label in DEPLOYMENT_SETTINGS]


# ---- Catalog synchronisation ----

def _system_definitions():
    """Code definitions of the SYSTEM objects in a JSON-serialisable form (also the code part of the fingerprint)."""
    from .objects import OBJECTS
    result = []
    for key, item in OBJECTS.items():
        model = item['model']
        columns = item.get('columns', {})
        attributes = []
        for position, (name, label, type_, _) in enumerate(item['base']):
            column = columns.get(name, '')
            required = False
            field_name = column[:-3] if column.endswith('_id') else column
            if field_name and '__' not in field_name:
                try:
                    field = model._meta.get_field(field_name)
                    required = not field.null and not field.blank and not field.has_default() and not getattr(field, 'auto_now_add', False) and not getattr(field, 'auto_now', False)
                except Exception:
                    required = False
            attributes.append(dict(key=name, label=label, type=type_, column=column, required=required, position=position * 10,
                                   status=name == 'status' and key in STATUS_DOMAINS))
        result.append(dict(key=key, label=item['label'], package=OBJECT_PACKAGES.get(key, 'CORE'),
                           source=f'{model._meta.app_label}.{model.__name__}' + (''.join(f'[{k}={v}]' for k, v in item['filter'].items())),
                           natural=item.get('natural') or '', table=model._meta.db_table, attributes=attributes))
    return result


def _status_definitions():
    labels = _label_functions()
    return {key: dict(code=code, name=name, values=[(v, EXTRA_LABELS.get(v) or labels[fn](v)) for v in values], default=default)
            for key, (code, name, values, fn, default) in STATUS_DOMAINS.items()}


def _stamp(queryset, *fields):
    aggregates = {'n': Count('id')}
    for f in fields: aggregates[f] = Max(f) if not f.startswith('sum_') else Sum(f[4:])
    return {k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in queryset.aggregate(**aggregates).items()}


def _shape(type_, options):
    """Column shape options kept on the catalog attribute (decimal precision/scale, ADR-011)."""
    if type_ != 'decimal': return {}
    options = options or {}
    return dict(precision=options.get('precision', 18), scale=options.get('scale', 2))


def fingerprint(organization):
    from .stages import seeds
    data = dict(version=CATALOG_VERSION, system=_system_definitions(), status=_status_definitions(), stages=seeds(),
                attributes=_stamp(ObjectAttribute.objects.filter(organization=organization), 'updated_at'),
                relationships=_stamp(ObjectRelationship.objects.filter(organization=organization), 'updated_at'),
                entities=_stamp(EntitySchemaVersion.objects.filter(organization=organization), 'created_at'),
                entity_defs=_stamp(EntityDefinition.objects.filter(organization=organization), 'sum_row_version'),
                code_groups=_stamp(CommonCodeGroup.objects.filter(organization=organization), 'sum_row_version'))
    return hashlib.sha256(json.dumps(data, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def ensure(organization):
    """Synchronise the catalog when code or configuration definitions changed since the last sync."""
    digest = fingerprint(organization)
    state = MetaCatalogState.objects.filter(organization=organization).first()
    if state and state.digest == digest: return False
    try:
        with transaction.atomic():
            state = MetaCatalogState.objects.select_for_update().filter(organization=organization).first()
            if state and state.digest == digest: return False
            sync(organization)
            if state:
                state.digest, state.synced_at = digest, timezone.now(); state.save()
            else:
                MetaCatalogState.objects.create(organization=organization, digest=digest, synced_at=timezone.now())
    except IntegrityError:  # another request created the state row first; its sync is equivalent
        return False
    return True


def _upsert(model, lookup, values):
    row = model.objects.filter(**lookup).first()
    if row is None:
        return model.objects.create(**lookup, **values), True
    changed = [k for k, v in values.items() if getattr(row, k) != v and not (k.endswith('_id') and str(getattr(row, k)) == str(v))]
    if changed:
        for k in changed: setattr(row, k, values[k])
        if hasattr(row, 'row_version'): row.row_version += 1
        row.save()
    return row, bool(changed)


def _deactivate(queryset):
    return queryset.filter(active=True).update(active=False)


def sync(organization):
    """Register SYSTEM objects, status domains, ALN domains, extension attributes, relationships and CUSTOM objects."""
    counts = dict(objects=0, attributes=0, domains=0, relationships=0)
    # ALN domains: one per common code group (values are read from the group itself, no copy).
    aln = {}
    for group in CommonCodeGroup.objects.filter(organization=organization):
        domain, changed = _upsert(MetaDomain, dict(organization=organization, code='CC_' + group.code),
                                  dict(name=group.name, type='ALN', code_group=group, system=False, active=group.active))
        aln[str(group.id)] = domain; counts['domains'] += changed
    _deactivate(MetaDomain.objects.filter(organization=organization, type='ALN').exclude(id__in=[d.id for d in aln.values()]))
    # Operator NUMERIC/TABLE domains (R4, ADR-059) are rows of their own; attributes refer to them by code.
    operator = {d.code: d for d in MetaDomain.objects.filter(organization=organization, type__in=('NUMERIC', 'TABLE'), system=False)}
    # Status (SYNONYM) domains with fixed internal values.
    status_domains = {}
    for key, item in _status_definitions().items():
        domain, changed = _upsert(MetaDomain, dict(organization=organization, code=item['code']),
                                  dict(name=item['name'], type='SYNONYM', code_group=None, system=True, active=True))
        status_domains[key] = domain; counts['domains'] += changed
        seen = []
        for position, (value, label) in enumerate(item['values']):
            row, _ = _upsert(MetaDomainValue, dict(domain=domain, value=value),
                             dict(organization=organization, internal_value=value, label=label, position=position * 10,
                                  is_default=value == item['default'], system=True, active=True))
            seen.append(row.id)
        _deactivate(MetaDomainValue.objects.filter(domain=domain, system=True).exclude(id__in=seen))
    # SYSTEM objects and their native + extension attributes.
    objects_by_key = {}
    for item in _system_definitions():
        obj, changed = _upsert(MetaObject, dict(organization=organization, key=item['key']),
                               dict(label=item['label'], kind='SYSTEM', package=item['package'], storage='NATIVE', source=item['source'],
                                    natural_key=item['natural'], status_attribute='status' if item['key'] in status_domains else '', table=item['table'], active=True))
        objects_by_key[item['key']] = obj; counts['objects'] += changed
        seen = []
        for a in item['attributes']:
            row, changed = _upsert(MetaAttribute, dict(object=obj, key=a['key']),
                                   dict(organization=organization, label=a['label'], type=a['type'], persistence='NATIVE', column=a['column'],
                                        required=a['required'], domain=status_domains.get(item['key']) if a['status'] else None,
                                        position=a['position'], system=True, searchable=bool(a['column']), active=True))
            seen.append(row.id); counts['attributes'] += changed
        for ext in ObjectAttribute.objects.filter(organization=organization, object_key=item['key']):
            domain = aln.get(str(ext.options.get('code_group_id'))) if ext.options.get('code_group_id') else operator.get(ext.options.get('domain'))
            row, changed = _upsert(MetaAttribute, dict(object=obj, key=ext.key),
                                   dict(organization=organization, label=ext.label, type=ext.type, persistence='EXTENSION',
                                        options=_shape(ext.type, ext.options), required=ext.required, domain=domain, position=1000 + ext.position, system=False,
                                        searchable=True, active=ext.active))
            seen.append(row.id); counts['attributes'] += changed
        _deactivate(MetaAttribute.objects.filter(object=obj).exclude(id__in=seen))
    _deactivate(MetaObject.objects.filter(organization=organization, kind='SYSTEM').exclude(id__in=[o.id for o in objects_by_key.values()]))
    from .statemachine import sync as sync_transitions
    counts['transitions'] = sync_transitions(organization, objects_by_key)
    from .stages import sync as sync_stages
    sync_stages(organization, objects_by_key)
    from .applications import sync as sync_apps
    sync_apps(organization, counts)
    # CUSTOM objects: published entities (latest schema version).
    custom = []
    for entity in EntityDefinition.objects.filter(organization=organization):
        version = EntitySchemaVersion.objects.filter(entity=entity).order_by('-version').first()
        if not version: continue
        obj, changed = _upsert(MetaObject, dict(organization=organization, key='ENT_' + entity.code),
                               dict(label=version.name, kind='CUSTOM', package='CUSTOM', storage='ENTITY', source=str(entity.id),
                                    natural_key='', active=True))  # status_attribute is the operator's choice (K3, ADR-045)
        custom.append(obj.id); counts['objects'] += changed
        seen = []
        for position, f in enumerate(version.fields):
            domain = aln.get(str(f.get('code_group_id'))) if f.get('code_group_id') else operator.get(f.get('domain'))
            row, changed = _upsert(MetaAttribute, dict(object=obj, key=f['key']),
                                   dict(organization=organization, label=f.get('label') or f['key'], type=f.get('type', 'text'), persistence='ENTITY',
                                        options=_shape(f.get('type', 'text'), f), required=bool(f.get('required')), domain=domain, position=position * 10, system=False,
                                        searchable=False, active=True))
            seen.append(row.id); counts['attributes'] += changed
        _deactivate(MetaAttribute.objects.filter(object=obj).exclude(id__in=seen))
    _deactivate(MetaObject.objects.filter(organization=organization, kind='CUSTOM').exclude(id__in=custom))
    # Relationships configured on objects (code-level joins stay available as templates in object_lists.BUILTIN).
    from .object_lists import BUILTIN
    for obj in objects_by_key.values():
        seen = []
        for rel in ObjectRelationship.objects.filter(organization=organization, object_key=obj.key):
            target = objects_by_key.get(rel.target_key)
            if not target: continue
            many = rel.source == 'BUILTIN' and BUILTIN.get(rel.object_key, {}).get(rel.source_name, (None, None, False))[2]
            row, changed = _upsert(MetaRelationship, dict(object=obj, key=rel.key),
                                   dict(organization=organization, label=rel.name, target=target, many=bool(many), source=rel.source,
                                        source_name=rel.source_name, system=False, active=rel.active))
            seen.append(row.id); counts['relationships'] += changed
        _deactivate(MetaRelationship.objects.filter(object=obj).exclude(id__in=seen))
    return counts


# ---- Reads ----

def label(row):
    return row.label_override or row.label


@read_cached('label_overrides')
def label_overrides(organization, key):
    """Operator label overrides of an object's attributes, applied by objects.fields for the no-code layer."""
    return dict(MetaAttribute.objects.filter(organization=organization, object__key=key, active=True).exclude(label_override='')
                .values_list('key', 'label_override'))


def object_rows(organization):
    ensure(organization)
    counts = {row['object_id']: row for row in MetaAttribute.objects.filter(organization=organization, active=True)
              .values('object_id').annotate(total=Count('id'), native=Count('id', filter=Q(persistence='NATIVE')))}
    rows = []
    for obj in MetaObject.objects.filter(organization=organization):
        c = counts.get(obj.id, {})
        rows.append(dict(key=obj.key, label=label(obj), kind=obj.kind, package=obj.package, package_label=PACKAGES.get(obj.package, obj.package),
                         storage=obj.storage, source=obj.source, active=obj.active, attributes=c.get('total', 0),
                         native=c.get('native', 0), extension=c.get('total', 0) - c.get('native', 0), version=obj.row_version))
    return rows


def get_object(organization, key, sync_first=True):
    if sync_first: ensure(organization)
    obj = MetaObject.objects.filter(organization=organization, key=key).first()
    if not obj: s.fail('UNKNOWN_OBJECT', '카탈로그에 없는 객체입니다.', 404)
    return obj


def domain_data(domain, values=True):
    data = dict(code=domain.code, name=domain.name, type=domain.type, system=domain.system, active=domain.active)
    if domain.type in ('NUMERIC', 'TABLE'):
        data.update(definition=domain.definition or {}, version=domain.row_version)
        if values: data['values'] = [dict(value=v['value'], internal_value=v['value'], label=v['label'], active=True, default=False, system=False)
                                     for v in (domain.definition or {}).get('values', [])]
        return data
    if values:
        if domain.type == 'ALN' and domain.code_group_id:
            data['values'] = [dict(value=i.code, internal_value=i.code, label=i.label, active=i.active, default=False, system=False)
                              for i in domain.code_group.items.all()]
        else:
            data['values'] = [dict(value=v.value, internal_value=v.internal_value, label=v.label, active=v.active, default=v.is_default, system=v.system)
                              for v in domain.values.all()]
    return data


def attribute_data(a):
    return dict(key=a.key, label=label(a), default_label=a.label, description=a.description, type=a.type, persistence=a.persistence,
                column=a.column, applied=a.applied, required=a.required, domain=a.domain.code if a.domain_id else None, system=a.system,
                searchable=a.searchable, active=a.active, version=a.row_version)


def object_data(organization, key):
    from .statemachine import data as transition_data
    obj = get_object(organization, key)
    attributes = obj.attributes.select_related('domain').all()
    return dict(key=obj.key, label=label(obj), default_label=obj.label, description=obj.description, kind=obj.kind,
                package=obj.package, storage=obj.storage, source=obj.source, table=obj.table, natural_key=obj.natural_key,
                status_attribute=obj.status_attribute, active=obj.active, version=obj.row_version,
                attributes=[attribute_data(a) for a in attributes],
                transitions=[transition_data(t) for t in obj.transitions.all()],
                relationships=[dict(key=r.key, label=r.label, target=r.target.key, many=r.many, source=r.source, source_name=r.source_name, active=r.active)
                               for r in obj.relationships.select_related('target')])


def domains(organization):
    ensure(organization)
    return list(MetaDomain.objects.filter(organization=organization).annotate(used=Count('attributes')))


def get_domain(organization, code):
    ensure(organization)
    domain = MetaDomain.objects.filter(organization=organization, code=code).select_related('code_group').first()
    if not domain: s.fail('NOT_FOUND', '도메인을 찾을 수 없습니다.', 404)
    return domain


# ---- Commands (meta_object, meta_attribute, meta_property) ----

def authorize(actor, operation, target):
    from .permissions import require
    require(actor, 'config.manage')
    if operation == 'meta_object': get_object(actor.organization, target)
    elif operation == 'meta_attribute':
        key, _, attr = (target or '').partition(':')
        if not get_object(actor.organization, key).attributes.filter(key=attr).exists(): s.fail('NOT_FOUND', '속성을 찾을 수 없습니다.', 404)
    elif operation in ('meta_apply', 'meta_app'):
        pass
    elif operation == 'meta_transition':
        key, _, action = (target or '').partition(':')
        obj = get_object(actor.organization, key)
        from .status_detail import keys as detail_keys
        if obj.kind != 'CUSTOM' and obj.key not in detail_keys() and not obj.transitions.filter(action=action).exists(): s.fail('NOT_FOUND', '상태 전이를 찾을 수 없습니다.', 404)
    elif operation == 'meta_synonym':
        get_object(actor.organization, (target or '').partition(':')[0])
    elif operation == 'meta_status':
        get_object(actor.organization, target)
    elif operation == 'meta_domain':
        pass
    elif operation == 'meta_property':
        if target not in PROPERTIES: s.fail('NOT_FOUND', '등록되지 않은 시스템 속성입니다.', 404)
    else:
        s.fail('INVALID_OPERATION', '지원하지 않는 카탈로그 작업입니다.')


def _version(row, data):
    expected = data.get('expected_version')
    s.current(expected, row, '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.')


def _overrides(row, data):
    for key, maximum in (('label_override', 200), ('description', 500)):
        value = data[key]
        if not isinstance(value, str) or len(value.strip()) > maximum: s.fail('INVALID_FIELD', f'{key} 입력값을 확인하십시오.')
        setattr(row, key, value.strip())


def mutate(actor, operation, data, request_id, target):
    org = actor.organization
    if operation == 'meta_apply':
        from .physical import apply
        return apply(actor, data, request_id)
    if operation == 'meta_transition':
        from .statemachine import save
        return save(actor, target, data, request_id)
    if operation == 'meta_synonym':
        from .status_detail import save_synonym
        return save_synonym(actor, target, data, request_id)
    if operation == 'meta_domain':
        from .domains import save as save_domain
        return save_domain(actor, target, data, request_id)
    if operation == 'meta_status':
        from .statemachine import set_status_attribute
        return set_status_attribute(actor, target, data, request_id)
    if operation == 'meta_app':
        from .applications import save
        return save(actor, target, data, request_id)
    if operation in ('meta_object', 'meta_attribute'):
        s.check_fields(data, ['label_override', 'description', 'expected_version', 'reason'], ['label_override', 'description', 'expected_version', 'reason'])
        if operation == 'meta_object':
            row = MetaObject.objects.select_for_update().get(organization=org, key=target)
        else:
            key, _, attr = target.partition(':')
            row = MetaAttribute.objects.select_for_update().get(organization=org, object__key=key, key=attr)
        _version(row, data)
        reason = s.text(data, 'reason', 500)
        before = dict(label_override=row.label_override, description=row.description)
        _overrides(row, data); row.row_version += 1; row.save()
        s.record(actor, row, 'META_OBJECT_SAVED' if operation == 'meta_object' else 'META_ATTRIBUTE_SAVED', request_id, before=before,
                 after=dict(target=target, label_override=row.label_override, description=row.description, reason=reason))
        return {'key': target, 'label': label(row), 'version': row.row_version}, 200
    if operation == 'meta_property':
        s.check_fields(data, ['value', 'expected_version', 'reason'], ['value', 'expected_version', 'reason'])
        definition = PROPERTIES[target]
        row = SystemProperty.objects.select_for_update().filter(organization=org, key=target).first()
        _version(row, data)
        if target in LAUNCH:
            from .launch_checks import refuse_locked
            refuse_locked(org, LAUNCH[target])
        if target == 'customer.several' and str(data['value']).lower() == 'false' and Tenant.objects.filter(organization=org).count() > 1:
            s.fail('SEVERAL_CUSTOMERS', '고객사가 둘 이상 있어 한 고객사로 바꿀 수 없습니다.', 409)
        reason = s.text(data, 'reason', 500)
        before = {'value': prop(org, target), 'customized': bool(row and row.value != '')}
        if data['value'] is None:  # reset to the registered default; the row stays so the version keeps increasing
            if row and row.value != '':
                row.value = ''; row.updated_by = actor; row.row_version += 1; row.save()
                s.record(actor, row, 'SYSTEM_PROPERTY_RESET', request_id, before=before, after={'key': target, 'value': definition['default'], 'reason': reason})
            return {'key': target, 'value': definition['default'], 'customized': False, 'version': row.row_version if row else 0}, 200
        raw = data['value']
        if isinstance(raw, bool) or not isinstance(raw, (str, int)) or _parse(definition, raw) is None:
            limits = f" ({definition['minimum']}~{definition['maximum']})" if definition['type'] == 'integer' else {'code_rule': " ('형식 | 예시'로 적고, 예시는 형식의 접두어로 시작하며 쓸 수 있는 문자만 씁니다)", 'code_terms': " ('용어=약어'를 쉼표로 이어 적습니다)"}.get(definition['type'], '')
            s.fail('INVALID_PROPERTY', f"{definition['label']} 값을 확인하십시오{limits}.")
        value = _parse(definition, raw)
        row = row or SystemProperty(organization=org, key=target, row_version=0, updated_by=actor)
        row.value = str(value).lower() if isinstance(value, bool) else str(value); row.updated_by = actor; row.row_version += 1; row.save()
        s.record(actor, row, 'SYSTEM_PROPERTY_CHANGED', request_id, before=before, after={'key': target, 'value': value, 'reason': reason})
        return {'key': target, 'value': value, 'customized': True, 'version': row.row_version}, 200
    s.fail('INVALID_OPERATION', '지원하지 않는 카탈로그 작업입니다.')
