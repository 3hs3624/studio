"""Approval of a settings change before it applies (ADR-085).

With the policy `settings.approval` on, the commands in OPS no longer write. The command runs once as a trial inside a
savepoint: a mistake is told at once, and the rows it would change are kept as a SettingChange:

  DRAFT      the person sees what changes and how many records are concerned; nothing has changed yet
  REVIEW     waiting for a policy approver who did not ask for it
  APPROVED   waiting for its start time (reserved)
  APPLIED    the command was carried out in the name of the person who asked
  PAST       applied, and undone by a later change
  REJECTED / CANCELLED / FAILED   never came into force

A definition (workflow, approval line, screen) already has an independent review of its draft. Its publication therefore
needs no second approval; it gets the start time, the count and the undoing.

The rows of the trial are compared again when the change is applied. If the setting was changed meanwhile, what was
approved is no longer what would happen, so nothing is applied. Undoing is a change of its own: it writes back the rows as
they were, or publishes the previous version again where versions are never edited.

The rows are found by comparing the settings tables of the command before and after it, whichever way it writes them.
"""
import json
import uuid
from contextlib import contextmanager
from datetime import timedelta

from django.apps import apps
from django.core.exceptions import ObjectDoesNotExist
from django.core.serializers.json import DjangoJSONEncoder
from django.db import transaction
from django.db.models import ProtectedError
from django.utils import timezone

from . import metadata, services as s, tenancy
from .models import Notification, Organization, SettingChange

KEY = 'settings.approval'
LABELS = {'DRAFT': '확인 전', 'REVIEW': '승인 대기', 'APPROVED': '적용 예약', 'APPLIED': '적용', 'PAST': '되돌림', 'REJECTED': '승인 반려', 'CANCELLED': '취소', 'FAILED': '적용 실패'}
OPEN = ('DRAFT', 'REVIEW', 'APPROVED')
MAX_AHEAD = timedelta(days=366)
NOISE = {'id', 'created_at', 'updated_at', 'row_version', 'updated_by_id', 'published_by_id', 'reviewed_by_id', 'organization_id', 'reason'}  # written by every command, not part of the setting

FLOW = ['ProcessDefinition', 'ProcessVersion', 'ProcessRetirement', 'CommTemplate']
# operation -> (family, what is changed, tables it writes)
OPS = {
    'obj_attribute': ('화면·양식', '추가 속성', ['ObjectAttribute']), 'obj_screen': ('화면·양식', '화면 연결', ['ObjectScreen']),
    'meta_app': ('화면·양식', '애플리케이션 화면', ['MetaApp']), 'meta_attribute': ('화면·양식', '속성 표시', ['MetaAttribute']), 'meta_object': ('화면·양식', '객체 표시', ['MetaObject']),
    'code_group': ('코드·분류', '공통코드 그룹', ['CommonCodeGroup', 'CommonCodeItem']), 'code_items': ('코드·분류', '공통코드 값', ['CommonCodeGroup', 'CommonCodeItem']),
    'meta_domain': ('코드·분류', '도메인', ['MetaDomain', 'MetaDomainValue']), 'meta_property': ('코드·분류', '코드 규칙', ['SystemProperty']), 'meta_synonym': ('코드·분류', '세부 상태', ['MetaDomainValue', 'MetaDomain']),
    'meta_transition': ('코드·분류', '상태 전이', ['MetaStatusTransition']), 'rule_priority': ('코드·분류', '우선순위 표', ['PriorityRule']),
    'vrt_save': ('코드·분류', '유형별 처리 방식', ['ProcessVariant']), 'obj_relation': ('코드·분류', '객체 관계', ['ObjectRelationship']),
    'cmdb_type_attr_create': ('코드·분류', '구성항목 속성', ['CiTypeAttribute']), 'cmdb_type_attr_update': ('코드·분류', '구성항목 속성', ['CiTypeAttribute']),
    'sla_calendar': ('SLA', '업무 달력', ['BusinessCalendar']), 'sla_policy': ('SLA', '응답·해결 목표', ['SLAPolicy']), 'kpi_policy': ('SLA', '적기처리 목표', ['TimelinessPolicy']),
    'slm_kpidef_create': ('KPI', '지표', ['SlaKpiDefinition']), 'slm_kpidef_update': ('KPI', '지표', ['SlaKpiDefinition']),
    'manage_role_save': ('권한', '역할의 권한', ['RoleDefinition']), 'manage_role_delete': ('권한', '역할의 권한', ['RoleDefinition']),
    'obj_restriction': ('권한', '데이터 제한', ['DataRestriction']), 'obj_signature': ('권한', '동작별 권한', ['ObjectSignature']),
    'flow_publish': ('워크플로우·결재선', '게시', FLOW), 'obj_workflow': ('워크플로우·결재선', '업무 연결', ['ObjectProcessBinding']), 'flow_bind': ('워크플로우·결재선', '업무 연결', ['ProcessBinding']),
}
REVIEWED = ('flow_publish',)  # the draft was reviewed by another person before it could be published
VERSIONED = {'SLAPolicy': ('tenant_id', 'priority'), 'TimelinessPolicy': ('tenant_id', 'ticket_type')}  # only the latest version counts
NAMES = {'name': '이름', 'title': '이름', 'label': '이름', 'label_override': '표시 이름', 'description': '설명', 'active': '사용', 'required': '필수', 'options': '선택 값', 'position': '순서', 'sort_order': '순서', 'order': '순서', 'code': '코드',
         'key': '키', 'value': '값', 'internal_value': '내부 값', 'type': '유형', 'definition': '정의', 'definition_id': '정의', 'permissions': '권한', 'roles': '역할', 'condition': '조건', 'priority': '우선순위', 'impact': '영향도', 'urgency': '긴급도',
         'process': '업무', 'response_minutes': '응답 목표(분)', 'resolution_minutes': '해결 목표(분)', 'warning_percent': '경고 비율(%)', 'pause_on_pending': '보류 중 정지', 'calendar_id': '업무 달력', 'target_minutes': '목표(분)', 'basis': '기준',
         'ticket_type': '업무', 'timezone': '시간대', 'weekdays': '근무 요일', 'starts_at': '시작', 'ends_at': '끝', 'holidays': '휴일', 'version_id': '게시 버전', 'published_id': '게시 버전', 'workflow_id': '워크플로우', 'auto_start': '자동 시작', 'version': '버전',
         'graph': '내용', 'sections': '화면 구성', 'dialogs': '창', 'list_columns': '목록 항목', 'approval': '승인', 'full_plan': '전체 계획', 'work_orders': '작업지시', 'expedite': '먼저 처리', 'review_required': '사후검토', 'ci_required': '구성항목 필수',
         'data_type': '자료형', 'ci_type': '구성항목 유형', 'object_key': '업무 객체', 'reason': '사유', 'attribute': '속성', 'inputs': '입력 항목', 'from_values': '이전 상태', 'to_value': '다음 상태', 'to_status': '다음 상태', 'formula': '산식', 'direction': '방향',
         'period': '측정 주기', 'measure': '측정 방법', 'metric': '자동 산식', 'unit': '단위', 'is_default': '기본값', 'kind': '구분', 'menu': '메뉴', 'option': '동작', 'target_key': '대상 객체', 'group_id': '코드 그룹', 'domain_id': '도메인', 'object_id': '업무 객체',
         'tenant_id': '고객사', 'code_group_id': '코드 그룹', 'source': '출처', 'source_name': '연결 항목', 'digest': '내용 확인 값', 'system': '기본 제공', 'url': '주소', 'menu_key': '업무', 'locked': '잠금'}
HIDDEN = {'digest', 'draft', 'draft_author_id', 'validation_errors'}  # compared, not shown
MAX_LINES = 60


class _Trial(Exception):
    """Ends a trial: everything it wrote is taken back."""


# ---------------------------------------------------------------- the rows of a command

def _plain(value): return json.loads(json.dumps(value, cls=DjangoJSONEncoder))


def _snapshot(organization, names):
    with tenancy.everything():
        return {f'{name}:{row["id"]}': _plain(row) for name in dict.fromkeys(names) for row in _model(name).objects.filter(organization=organization).values()}


def _model(name): return apps.get_model('desk', name)


def _changed(before, after):
    """[{model, id, before, after}]: only the fields that differ; `before` is None for a new row and `after` for a deleted one."""
    out = []
    for ref in [*before, *(x for x in after if x not in before)]:
        old, new = before.get(ref), after.get(ref)
        if old == new: continue
        model, _, ident = ref.partition(':')
        if old and new:
            fields = [f for f in new if f not in NOISE and old.get(f) != new[f]]
            if not fields: continue
            old, new = {f: old[f] for f in fields}, {f: new[f] for f in fields}
        out.append(dict(model=model, id=ident, before=old, after=new))
    return out


def _meaning(rows):
    """What a list of rows says, without the ids given to new rows and the fields every command writes."""
    fresh = [r for r in rows if r['before'] is None]
    made = {r['id']: 'new' for r in fresh}
    def clean(values): return None if values is None else {k: made.get(v, v) if isinstance(v, str) else v for k, v in values.items() if k not in NOISE}
    fresh.sort(key=lambda r: json.dumps([r['model'], clean(r['after'])], sort_keys=True))  # by what they say: the database may return them in any order
    made = {r['id']: f'new:{n}' for n, r in enumerate(fresh)}
    return sorted((json.dumps([row['model'], made.get(row['id'], row['id']), clean(row['before']), clean(row['after'])], sort_keys=True, ensure_ascii=False) for row in rows))


def _carry_out(p, change, request_id):
    if change.reverts_to_id: return _restore(p, change.reverts_to, change, request_id)
    return s.mutate(p, change.operation, change.payload, request_id, change.target or None, change.subtarget or None)


def _run(p, change, request_id):
    """Carries the change out and returns the rows it wrote."""
    from .access_cache import clear
    from .standard_checks import watch
    names = OPS[change.operation][2]
    before = _snapshot(p.organization, names)
    with watch(p.organization, 'SAVE', change.operation): _carry_out(p, change, request_id)
    clear()
    return _changed(before, _snapshot(p.organization, names))


def _trial(p, change, request_id):
    from .access_cache import clear
    rows = []
    try:
        with transaction.atomic():
            rows = _run(p, change, request_id)
            raise _Trial
    except _Trial: pass
    clear()
    return rows


# ---------------------------------------------------------------- undoing

def _restore(p, original, change, request_id):
    """Writes the rows of an applied change back, as long as nobody changed them since."""
    if original.operation == 'flow_publish': return _publish_again(p, original, change, request_id)
    with tenancy.everything():
        for row in original.rows:
            model = _model(row['model'])
            if row['model'] in VERSIONED:
                _previous_version(p, model, row)
                continue
            found = model.objects.select_for_update(of=('self',)).filter(organization=p.organization, id=row['id']).first()
            if row['after'] is None:
                if found: _moved_on()
                _write(model(organization=p.organization), row['before'], p, row['id'])
                continue
            if not found: _moved_on()
            now = _plain({f: getattr(found, f) for f in row['after']})
            if any(now[f] != row['after'][f] for f in row['after'] if f not in NOISE): _moved_on()
            if row['before'] is not None: _write(found, row['before'], p)
            elif row['model'] == 'BusinessCalendar': s.fail('NOTHING_BEFORE', '업무 달력은 고치거나 지우지 않습니다. 응답·해결 목표와 적기처리 목표가 다른 달력을 쓰게 바꾸십시오.', 409)
            elif hasattr(found, 'active'): _write(found, {'active': False}, p)
            else:
                try: found.delete()
                except ProtectedError: s.fail('IN_USE', '이미 쓰고 있어 되돌릴 수 없습니다. 새 값으로 바꾸십시오.', 409)
    s.record(p, p.organization, 'SETTING_RESTORED', request_id, after={'change': str(original.id), 'title': original.title})


def _moved_on(): s.fail('SETTING_CHANGED', '그 뒤에 같은 설정이 다시 바뀌어 되돌릴 수 없습니다. 나중에 바꾼 것부터 되돌리거나 새 값으로 바꾸십시오.', 409)


def _write(obj, values, p, ident=None):
    from .models import RoleDefinition
    fields = {f.attname: f for f in obj._meta.concrete_fields}
    if isinstance(obj, RoleDefinition) and 'permissions' in values: _may_delegate(p, values['permissions'])
    for name, value in values.items():
        if name not in NOISE and name in fields: setattr(obj, name, fields[name].target_field.to_python(value) if fields[name].is_relation else fields[name].to_python(value))
    if ident: obj.id = uuid.UUID(ident)
    if 'updated_by_id' in fields: obj.updated_by_id = p.id
    if 'row_version' in fields: obj.row_version = 1 if ident else obj.row_version + 1
    try: obj.save(force_insert=bool(ident))
    except ObjectDoesNotExist: _moved_on()


def _may_delegate(p, permissions):
    from .models import RoleGrant
    from .permissions import effective
    if not RoleGrant.objects.filter(person=p, role='ORG_ADMIN').exists() and not set(permissions) <= effective(p): s.fail('CANNOT_DELEGATE', '자신에게 없는 권한을 위임할 수 없습니다.', 403)


def _previous_version(p, model, row):
    scope = {f: row['after'][f] for f in VERSIONED[row['model']]}
    versions = list(model.objects.filter(organization=p.organization, **scope).order_by('-version')[:1]) + list(model.objects.filter(organization=p.organization, version__lt=row['after']['version'], **scope).order_by('-version')[:1])
    if str(versions[0].id) != row['id']: _moved_on()
    if len(versions) < 2: s.fail('NOTHING_BEFORE', '이 설정에는 되돌릴 이전 값이 없습니다. 새 값으로 바꾸십시오.', 409)
    copy = versions[1]
    copy.pk, copy.version, copy.created_at = uuid.uuid4(), versions[0].version + 1, timezone.now()
    copy._state.adding = True
    copy.save(force_insert=True)


def _publish_again(p, original, change, request_id):
    """The version that was published before, as a new version: records that run on a version keep it."""
    from . import process_engine as engine
    from .models import ProcessDefinition, ProcessVersion
    row = next(r for r in original.rows if r['model'] == 'ProcessDefinition' and 'published_id' in (r['after'] or {}))
    value = ProcessDefinition.objects.select_for_update(of=('self',)).get(organization=p.organization, id=row['id'])
    if str(value.published_id) != row['after']['published_id']: _moved_on()
    if not (row['before'] or {}).get('published_id'): s.fail('NOTHING_BEFORE', '처음 게시한 버전이어서 되돌릴 이전 버전이 없습니다. 사용을 중지하거나 새 버전을 게시하십시오.', 409)
    earlier = ProcessVersion.objects.get(id=row['before']['published_id'])
    graph = engine.validate(p, value.kind, earlier.graph)
    engine.publish_version(p, value, graph, engine.digest(graph), change.decided_by or earlier.reviewed_by, change.reason, request_id, source='REVERT')


# ---------------------------------------------------------------- what it concerns

ENDED = ('CLOSED', 'CANCELLED', 'REJECTED', 'TRANSFERRED', 'RETIRED', 'DONE')
RECORDS = {'PROBLEM': 'Problem', 'CHANGE': 'ChangeRequest', 'RELEASE': 'Release', 'KNOWLEDGE': 'KnowledgeArticle', 'ASSET': 'Asset', 'CI': 'ConfigurationItem', 'WORK_ORDER': 'ChangeWorkOrder',
           'SLA_CONTRACT': 'SlaContract', 'SLA_EVALUATION': 'SlaEvaluation'}


def _open_records(organization, key):
    """Records of this kind that have not ended; 0 for the ones this product does not count."""
    from .models import Ticket
    found = Ticket.objects.filter(type=key) if key in ('INCIDENT', 'SERVICE_REQUEST') else _model(RECORDS[key]).objects.all() if key in RECORDS else None
    return found.filter(organization=organization).exclude(status__in=ENDED).count() if found is not None else 0


def impact(organization, change):
    """{new, kept, unit}: how many use the new value at once, and how many go on with the one they started with."""
    from .models import ConfigurationItem, CustomRoleGrant, Incident, ProcessRun, SlaContractKpi, Ticket
    op, rows = change.operation, change.rows
    first = next(iter(rows), None) or {}
    given = {**(first.get('before') or {}), **(first.get('after') or {})}
    def count(key): return _open_records(organization, key)
    new = kept = 0
    unit = '건'
    with tenancy.only(change.tenant) if change.tenant_id else tenancy.everything():
        if op.startswith('manage_role'):
            unit = '명'
            new = CustomRoleGrant.objects.filter(organization=organization, role_id=first.get('id'), active=True, person__active=True).count() if first else 0
        elif op == 'sla_policy': kept = Incident.objects.filter(ticket__organization=organization, priority=given.get('priority')).exclude(ticket__status__in=['CLOSED', 'CANCELLED']).count()
        elif op == 'kpi_policy': kept = Ticket.objects.filter(organization=organization, type=given.get('ticket_type')).exclude(status__in=['CLOSED', 'CANCELLED', 'REJECTED']).count()
        elif op == 'rule_priority': kept = count(change.payload.get('process') or _process(rows))
        elif op.startswith('cmdb_type'):
            of_type = ConfigurationItem.objects.filter(organization=organization).exclude(status='RETIRED')
            wanted = _row_value(first, 'ci_type')
            new = (of_type.filter(type=wanted) if wanted else of_type).count()
        elif op.startswith('slm_kpidef'): new = SlaContractKpi.objects.filter(kpi_id=first.get('id'), contract__status='ACTIVE').count() if first else 0
        elif op == 'vrt_save': new = count('CHANGE')
        elif op == 'flow_publish':
            graph = next((r['after']['graph'] for r in rows if r['model'] == 'ProcessVersion' and r['after']), {})
            start = next((n for n in graph.get('nodes', ()) if n.get('type') == 'START'), {})
            key = graph.get('object_key') or (graph.get('use') or {}).get('object')
            if graph.get('stage_only') and (start.get('settings') or {}).get('applies_to') != 'NEW': new = count(key)
            elif graph.get('use'): kept = _in_line(organization, graph['use'])
            elif key: kept = count(key)
        elif op == 'obj_workflow': kept = ProcessRun.objects.filter(organization=organization, object_key=change.target, status__in=['ACTIVE', 'BLOCKED']).count()
        elif op == 'flow_bind': kept = ProcessRun.objects.filter(organization=organization, ticket__isnull=False, status__in=['ACTIVE', 'BLOCKED']).count()
        elif op.startswith(('obj_', 'meta_')): new = count(change.target.partition(':')[0] or given.get('object_key', ''))
    return dict(new=new, kept=kept, unit=unit)


def _process(rows): return next((_row_value(r, 'process') for r in rows), None)


def _row_value(row, name):
    """A field of the row that is concerned, also when the change does not touch it."""
    values = {**(row.get('before') or {}), **(row.get('after') or {})}
    if name in values or not row: return values.get(name)
    with tenancy.everything(): return _model(row['model']).objects.filter(id=row['id']).values_list(name, flat=True).first()


def _in_line(organization, use):
    from .models import ApprovalRound
    return ApprovalRound.objects.filter(organization=organization, object_key=use['object'], status=use['status'], state='OPEN').count()


# ---------------------------------------------------------------- shown

def _named(model, ident):
    if ident in (None, ''): return '-'
    with tenancy.everything(): found = model.objects.filter(id=ident).first()
    if found is None: return '새로 만드는 값'
    if model.__name__ == 'ProcessVersion': return f'{found.definition.name} 버전 {found.version}'
    return str(next((getattr(found, f) for f in ('name', 'title', 'label', 'display_name', 'code') if getattr(found, f, '')), found.pk))


def _text(value):
    if value is None or value == '': return '-'
    if value is True or value is False: return '예' if value else '아니오'
    if isinstance(value, list) and all(isinstance(v, (str, int)) for v in value): return ', '.join(map(str, value)) or '-'
    return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)


def _row_name(row):
    model = _model(row['model'])
    if row['model'] == 'SystemProperty':
        with tenancy.everything(): key = (row['after'] or {}).get('key') or (row['before'] or {}).get('key') or model.objects.filter(id=row['id']).values_list('key', flat=True).first()
        return metadata.PROPERTIES.get(key, {}).get('label', key or '')
    values = row['after'] if row['before'] is None else row['before'] if row['after'] is None else None
    if values is None: return _priority_name(row) or _named(model, row['id'])
    if row['model'] == 'ProcessVersion': return f"새 버전 {values['version']}"
    if row['model'] == 'PriorityRule': return f"{values['process']} 영향도 {values['impact']} · 긴급도 {values['urgency']}"
    return str(next((values[f] for f in ('name', 'title', 'label', 'code', 'key', 'object_key', 'menu_key') if values.get(f)), ''))


def _priority_name(row):
    if row['model'] != 'PriorityRule': return ''
    with tenancy.everything(): found = _model('PriorityRule').objects.filter(id=row['id']).first()
    return f'{found.process} 영향도 {found.impact} · 긴급도 {found.urgency}' if found else ''


def lines(rows):
    """[[name, field, before, after]] of what changes, in words; kept with the change because names can change later."""
    from .package_releases import differences
    out = []
    for row in rows:
        name, model = _row_name(row), _model(row['model'])
        related = {f.attname: f.related_model for f in model._meta.concrete_fields if f.is_relation}
        if row['after'] is None:
            out.append([name, '삭제', '있음', '없음'])
            continue
        earlier = row['before'] or _earlier_policy(row)
        for field, after in row['after'].items():
            before = (earlier or {}).get(field)
            if field in NOISE or field in HIDDEN or earlier and not row['before'] and before == after or not earlier and (after in (None, '', [], {}, False) or field == 'system'): continue
            label = NAMES.get(field, field)
            if field in related: out.append([name, label, _named(related[field], before), _named(related[field], after)])
            elif field == 'graph': out += [[name, path or label, _text(b), _text(a)] for path, b, a in differences(_earlier_graph(row), after)]
            elif isinstance(before, (dict, list)) and isinstance(after, (dict, list)): out += [[name, f'{label} {path}'.strip(), _text(b), _text(a)] for path, b, a in differences(before, after)]
            else: out.append([name, label, _text(before), _text(after)])
    return [[str(part)[:500] for part in line] for line in out[:MAX_LINES]] + ([['', '', '', f'그 밖에 {len(out) - MAX_LINES}개 항목이 더 바뀝니다.']] if len(out) > MAX_LINES else [])


def _earlier_policy(row):
    """A policy is published as a new row; people compare it with the version that is in force."""
    if row['model'] not in VERSIONED: return None
    model = _model(row['model'])
    with tenancy.everything(): found = model.objects.filter(organization_id=row['after']['organization_id'], version__lt=row['after']['version'], **{f: row['after'][f] for f in VERSIONED[row['model']]}).order_by('-version').first()
    return _plain({f: getattr(found, f) for f in row['after']}) if found else None


def _earlier_graph(row):
    """What the version before the new one said."""
    found = _model('ProcessVersion').objects.filter(definition_id=row['after']['definition_id'], version__lt=row['after']['version']).order_by('-version').first()
    return found.graph if found else {}


def data(change, detail=False):
    out = dict(id=str(change.id), title=change.title, family=OPS[change.operation][0], what=OPS[change.operation][1], status=change.status, status_label=LABELS[change.status], reason=change.reason, starts_at=_iso(change.starts_at),
               created_by=change.created_by.display_name, created_at=_iso(change.created_at), decided_by=change.decided_by.display_name if change.decided_by_id else None, decided_at=_iso(change.decided_at),
               decision_reason=change.decision_reason, applied_at=_iso(change.applied_at), ended_at=_iso(change.ended_at), error=change.error, impact=change.impact, row_version=change.row_version,
               customer=change.tenant.name if change.tenant_id else '', reverts=bool(change.reverts_to_id), needs_approval=needs_approval(change))
    if detail: out.update(lines=[dict(name=n, field=f, before=b, after=a) for n, f, b, a in change.lines], reverts_id=str(change.reverts_to_id) if change.reverts_to_id else None)
    return out


def _iso(at): return at.isoformat() if at else None


def shown(organization, statuses=None):
    rows = SettingChange.objects.filter(organization=organization, **({'status__in': statuses} if statuses else {})).select_related('created_by', 'decided_by', 'tenant')
    return rows.order_by('-created_at', '-id')


def may_open(actor):
    """The people who may change one of the settings of OPS, and the people who approve."""
    from .permissions import allowed
    return allowed(actor, 'console.access') and any(allowed(actor, x) for x in ('config.manage', 'policy.approve', 'workflow.manage', 'iam.manage', 'service.manage', 'cmdb.manage'))


def visible(actor):
    """Everybody sees what they asked for; the people who set up or approve policies see all."""
    from .permissions import allowed
    rows = shown(actor.organization)
    return rows if allowed(actor, 'config.manage') or allowed(actor, 'policy.approve') else rows.filter(created_by=actor)


def require_reader(actor):
    if not may_open(actor):
        s.fail('FORBIDDEN', '설정 변경을 볼 권한이 없습니다.', 403)


def detail(actor, ident):
    from .permissions import allowed
    change = visible(actor).select_related('reverts_to').filter(id=s.identifier(ident)).first()
    if not change: s.fail('NOT_FOUND', '설정 변경을 찾을 수 없습니다.', 404)
    mine = change.created_by_id == actor.id
    again = SettingChange.objects.filter(reverts_to=change, status__in=OPEN).first()
    return dict(data(change, True), can_submit=mine and change.status == 'DRAFT', can_cancel=change.status in OPEN and (mine or allowed(actor, 'policy.approve')),
                can_decide=change.status == 'REVIEW' and not mine and allowed(actor, 'policy.approve'), can_revert=change.status == 'APPLIED' and not again and _may(actor, change), reverted_by=str(again.id) if again else None)


# ---------------------------------------------------------------- notices

def approvers(organization, *without):
    from .policies import approvers as people
    return people(organization, *without)


def _tell(change, people, what, skip=None):
    for person in {x.id: x for x in people if x and x.active and x.id != skip}.values():
        Notification.objects.create(organization_id=change.organization_id, recipient=person, kind='RECORD_NOTICE', subject=f'[{what}] {change.title}'[:200],
                                    body=f'사유: {change.reason}' + (f'\n승인 의견: {change.decision_reason}' if change.decision_reason else '') + (f'\n오류: {change.error}' if change.error else ''),
                                    link=f'/console/setting-changes/{change.id}', object_key='SYSTEM', object_id=change.id, dispatch_key=uuid.uuid4().hex)


# ---------------------------------------------------------------- commands

def held(p, operation, target=None, payload=None):
    """This command waits for an approval instead of writing."""
    if operation not in OPS or operation == 'meta_property' and not str(target).startswith('code_rule.'): return False
    from .policies import on
    if not on(p.organization, KEY): return False
    if operation == 'meta_app':  # where the blocks of a record stand is easily put back and applies at once (ADR-096)
        from .applications import only_arranges
        return not only_arranges(p.organization, target, payload)
    return True


def needs_approval(change): return change.operation not in REVIEWED or bool(change.reverts_to_id)


def request(p, operation, payload, request_id, target, subtarget):
    """Runs instead of the command: tells mistakes at once and keeps what would change."""
    change = SettingChange(organization=p.organization, tenant_id=tenancy.current() if tenancy.several(p.organization_id) else None, operation=operation, target=str(target or ''), subtarget=str(subtarget or ''),
                           payload=_plain(payload), reason=s.text(payload, 'reason', 500, False) or '화면에서 바꿈', created_by=p)
    _keep(p, change, request_id)
    return dict(setting_change=str(change.id), url=f'/console/setting-changes/{change.id}', message='바꾼 내용을 확인하고 승인을 요청하십시오. 아직 적용되지 않았습니다.'), 202


def _touched(change):
    """The settings a change writes. A new version of a policy counts as the policy of that customer and grade."""
    found = {f"{r['model']}:{r['id']}" for r in change.rows if r['before'] is not None}
    return found | {':'.join([r['model'], *(str(r['after'].get(f)) for f in VERSIONED[r['model']])]) for r in change.rows if r['model'] in VERSIONED and r['after']}


def _keep(p, change, request_id):
    metadata.ensure(p.organization)  # the catalog fills itself on first use: that is no part of the change
    change.rows = _trial(p, change, request_id)
    if not change.rows: s.fail('NOTHING_CHANGED', '현재 값과 같습니다.', 409)
    touched = _touched(change)
    with tenancy.everything(): waiting = list(shown(p.organization, OPEN))  # a shared table may wait for another customer
    for other in waiting:
        if touched & _touched(other):
            s.fail('SETTING_WAITING', f'같은 설정의 다른 변경이 {LABELS[other.status]} 상태입니다({other.created_by.display_name}). 끝나거나 취소한 뒤에 바꾸십시오.', 409)
    family, what, _ = OPS[change.operation]
    subject = next((name for name in map(_row_name, change.rows) if name), '')
    change.title = (f'{what} · {subject}' if subject else what)[:180] + (' 되돌리기' if change.reverts_to_id else '')
    change.lines = lines(change.rows)
    change.impact = impact(p.organization, change)
    change.save()
    s.record(p, change, 'SETTING_CHANGE_DRAFTED', request_id, after=dict(operation=change.operation, title=change.title, reason=change.reason))


def _get(p, ident, statuses, given):
    change = SettingChange.objects.select_for_update(of=('self',)).select_related('created_by', 'decided_by', 'tenant', 'reverts_to').filter(organization=p.organization, id=s.identifier(ident)).first()
    if not change: s.fail('NOT_FOUND', '설정 변경을 찾을 수 없습니다.', 404)
    s.version(change, given)
    if change.status not in statuses: s.fail('INVALID_STATE', f'{LABELS[change.status]} 상태에서는 할 수 없습니다.', 409)
    return change


def submit(p, given, request_id, target):
    """The person has seen what changes: applied, reserved, or sent to the approvers."""
    s.check_fields(given, ['confirmed', 'starts_at', 'reason', 'expected_version'], ['reason', 'expected_version'])
    change = _get(p, target, ('DRAFT',), given)
    if change.created_by_id != p.id: s.fail('FORBIDDEN', '설정을 바꾼 사람만 승인을 요청할 수 있습니다.', 403)
    if (change.impact.get('new') or change.impact.get('kept')) and given.get('confirmed') is not True: s.fail('IMPACT_NOT_CONFIRMED', '영향을 받는 건이 있습니다. 영향을 확인했다는 표시를 한 뒤 진행하십시오.', 409)
    from .change_control import moment
    starts, now = moment(given.get('starts_at'), 'starts_at'), timezone.now()
    if starts and not now < starts <= now + MAX_AHEAD: s.fail('INVALID_DATETIME', '적용 시작 일시는 지금부터 1년 안의 시각이어야 합니다.')
    change.starts_at, change.reason = starts, s.text(given, 'reason', 500)
    if not needs_approval(change): return _settle(p, change, request_id)
    people = approvers(p.organization, p.id)
    if not people: s.fail('NO_APPROVER', '설정 변경을 승인할 다른 사람이 없습니다. 역할 "정책 승인자"를 먼저 지정하십시오.', 409)
    change.status = 'REVIEW'
    s.bump(change)
    s.record(p, change, 'SETTING_CHANGE_SUBMITTED', request_id, after=dict(title=change.title, impact=change.impact))
    _tell(change, people, '설정 변경 승인 요청')
    return data(change), 200


def decide(p, given, request_id, target):
    s.check_fields(given, ['decision', 'reason', 'expected_version'], ['decision', 'expected_version'])
    change = _get(p, target, ('REVIEW',), given)
    if change.created_by_id == p.id: s.fail('SELF_APPROVAL', '설정을 바꾼 사람은 직접 승인할 수 없습니다.', 403)
    if given['decision'] not in ('APPROVE', 'REJECT'): s.fail('INVALID_INPUT', '승인 또는 승인 반려를 선택하십시오.')
    change.decided_by, change.decided_at = p, timezone.now()
    change.decision_reason = s.text(given, 'reason', 500, required=given['decision'] == 'REJECT') or ''
    if given['decision'] == 'APPROVE': return _settle(p, change, request_id)
    change.status, change.ended_at = 'REJECTED', timezone.now()
    s.bump(change)
    s.record(p, change, 'SETTING_CHANGE_REJECTED', request_id, after=dict(title=change.title, reason=change.decision_reason))
    _tell(change, [change.created_by], '설정 변경 승인 반려')
    return data(change), 200


def cancel(p, given, request_id, target):
    from .permissions import allowed
    s.check_fields(given, ['reason', 'expected_version'], ['reason', 'expected_version'])
    change = _get(p, target, OPEN, given)
    if change.created_by_id != p.id and not allowed(p, 'policy.approve'): s.fail('FORBIDDEN', '설정을 바꾼 사람이나 정책 승인자만 취소할 수 있습니다.', 403)
    change.status, change.ended_at = 'CANCELLED', timezone.now()
    s.bump(change)
    s.record(p, change, 'SETTING_CHANGE_CANCELLED', request_id, after=dict(title=change.title, reason=s.text(given, 'reason', 500)))
    return data(change), 200


def _may(p, change):
    try: s.authorize_command(p, change.operation, None if change.operation.startswith('manage_') else change.target or None)
    except s.BusinessError: return False
    return True


def revert(p, given, request_id, target):
    """One step: a change that puts the earlier value back. It is approved like every other one."""
    s.check_fields(given, ['reason', 'expected_version'], ['reason', 'expected_version'])
    original = _get(p, target, ('APPLIED',), given)
    s.authorize_command(p, original.operation, None if original.operation.startswith('manage_') else original.target or None)
    change = SettingChange(organization=p.organization, tenant=original.tenant, operation=original.operation, target=original.target, subtarget=original.subtarget, payload={}, reason=s.text(given, 'reason', 500), created_by=p, reverts_to=original)
    _keep(p, change, request_id)
    return data(change), 201


def _settle(p, change, request_id):
    if change.starts_at and change.starts_at > timezone.now():
        change.status = 'APPROVED'
        s.bump(change)
        s.record(p, change, 'SETTING_CHANGE_RESERVED', request_id, after=dict(title=change.title, starts_at=change.starts_at.isoformat()))
        return data(change), 200
    _apply(p, change, request_id)
    return data(change), 200


@contextmanager
def _as_asked(change):
    """The person who asked carries it out, for the customer that was chosen then, with the rights of today."""
    from .security_policy import expired
    p = change.created_by
    if not p.active or not p.user.is_active or expired(p): s.fail('REQUESTER_INACTIVE', '설정을 바꾼 사람의 계정이 사용 중이 아닙니다. 다른 사람이 다시 요청하십시오.', 409)
    if change.tenant_id and not tenancy.handles(p, change.tenant_id): s.fail('REQUESTER_INACTIVE', '설정을 바꾼 사람이 더 이상 이 고객사를 담당하지 않습니다. 다른 사람이 다시 요청하십시오.', 409)
    with tenancy.acting(p, change.tenant_id) if change.tenant_id else tenancy.everything():
        s.authorize_command(p, change.operation, None if change.reverts_to_id and change.operation.startswith('manage_') else change.target or None)
        yield p


def _apply(actor, change, request_id):
    with transaction.atomic(), _as_asked(change) as p:
        metadata.ensure(p.organization)
        done = _run(p, change, request_id)
        if _meaning(done) != _meaning(change.rows): s.fail('SETTING_CHANGED', '요청한 뒤에 설정이 바뀌어 승인한 내용과 달라졌습니다. 이 변경을 취소하고 다시 요청하십시오.', 409)
    now = timezone.now()
    change.rows, change.status, change.applied_at, change.error = done, 'APPLIED', now, ''
    s.bump(change)
    if change.reverts_to_id: SettingChange.objects.filter(id=change.reverts_to_id).update(status='PAST', ended_at=now)
    s.record(actor, change, 'SETTING_CHANGE_APPLIED', request_id, after=dict(title=change.title, operation=change.operation, requested_by=str(change.created_by_id), approved_by=str(change.decided_by_id or ''), reason=change.reason))
    _tell(change, [change.created_by, change.decided_by], '설정 변경 적용', skip=actor.id)


def apply_due(now=None):
    """Scheduled job: applies the reserved changes whose time has come. A failure leaves the settings as they are and is told."""
    now, done = now or timezone.now(), 0
    for ident, organization_id in list(SettingChange.objects.filter(status='APPROVED', starts_at__lte=now, organization__active=True).order_by('starts_at', 'created_at').values_list('id', 'organization_id')):
        with transaction.atomic():
            Organization.objects.select_for_update().get(pk=organization_id)
            change = SettingChange.objects.select_for_update(of=('self',)).select_related('created_by', 'decided_by', 'tenant', 'reverts_to').get(id=ident)
            if change.status != 'APPROVED': continue
            actor = change.decided_by or change.created_by
            try:
                with transaction.atomic(): _apply(actor, change, uuid.uuid4())
            except Exception as exc:  # noqa: BLE001 - whatever went wrong, the settings stay and people hear about it
                change = SettingChange.objects.select_related('created_by', 'decided_by').get(id=ident)
                change.status, change.ended_at = 'FAILED', timezone.now()
                change.error = (exc.message if isinstance(exc, s.BusinessError) else f'{type(exc).__name__}: {exc}')[:300]
                s.bump(change)
                s.record(actor, change, 'SETTING_CHANGE_FAILED', uuid.uuid4(), after=dict(title=change.title, error=change.error))
                _tell(change, [change.created_by, change.decided_by], '설정 변경 적용 실패')
            done += 1
    return done


COMMANDS = {'stc_submit': submit, 'stc_decide': decide, 'stc_cancel': cancel, 'stc_revert': revert}


def authorize(p, operation, target):
    from .permissions import require
    if operation not in COMMANDS: s.fail('INVALID_OPERATION', '지원하지 않는 설정 변경 작업입니다.')
    require(p, 'policy.approve' if operation == 'stc_decide' else 'console.access')


def mutate(p, operation, given, request_id, target): return COMMANDS[operation](p, given, request_id, target)
