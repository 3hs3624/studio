"""Business settings in configuration packages (ADR-067): organization structure, roles, SLA, rules, service catalog.

packages.py carries what an application is made of; this module adds the settings that service managers and access
administrators keep on their own screens. The rules are the same as in ADR-015: symbolic references instead of
identifiers, one existing business command per change (so its permission check, validation and audit apply), no deletion.

People are never carried. Group members, role holders and a department's staff stay as they are in the target:
the assignment commands run without a person list, which leaves people untouched.

Versioned settings without a code (SLA policy, timeliness policy) are keyed by what they apply to and embed their
business calendar; an identical calendar in the target is reused, otherwise a new one is published.
"""
from . import services as s

# Kinds that must exist before the application configuration refers to them, and kinds that refer to it.
FIRST = ['department', 'group', 'role']
LAST = ['sla_policy', 'timeliness_policy', 'slm_kpi', 'ci_attribute', 'priority_matrix', 'transfer_route']
AFTER_PROCESS = ['process_variant', 'catalog', 'assignment_rule', 'decision_table']
# Menus and role assignments change what the importing person may do, so they come after everything else.
ACCESS = ['group_scope', 'role_scope', 'role_menu']
KINDS = FIRST + LAST + AFTER_PROCESS + ACCESS

CALENDAR_FIELDS = ('name', 'timezone', 'weekdays', 'starts_at', 'ends_at', 'holidays')
SLA_FIELDS = ('name', 'response_minutes', 'resolution_minutes', 'warning_percent', 'pause_on_pending')
KPI_FIELDS = ('name', 'description', 'formula', 'measure', 'metric', 'unit', 'direction', 'period', 'active')
CI_FIELDS = ('label', 'data_type', 'required', 'order', 'active')
LEGACY = {'read': 'LEGACY', 'write': 'LEGACY'}


def _pick(row, names):
    return {name: getattr(row, name) for name in names}


def _calendar(row):
    return dict(_pick(row, CALENDAR_FIELDS), **({'holiday_names': row.holiday_names} if row.holiday_names else {})) if row else None


def _latest(rows, key):
    """The newest version per key of rows ordered by version."""
    return {key(row): row for row in rows}


def _role_code(organization):
    """role key -> package key, for built-in roles and active custom roles."""
    from .models import RoleDefinition
    from .permissions import BUILTIN
    codes = {key: key for key in BUILTIN}
    codes.update({str(r.id): r.code for r in RoleDefinition.objects.filter(organization=organization, active=True)})
    return codes


def rule_keys(organization):
    """[(key, rule)] of the assignment rules. Rules have no code: object and name identify them, repeated names get #2, #3.
    Rules of inactive groups never apply (ADR-022), so they are left out."""
    from .models import AssignmentRule
    seen, out = {}, []
    rows = AssignmentRule.objects.filter(organization=organization, group__active=True).select_related(
        'catalog_item', 'department', 'group', 'assignee__user').order_by('order', 'created_at', 'id')
    for rule in rows:
        base = f'{rule.object_key}.{rule.name}'
        seen[base] = seen.get(base, 0) + 1
        out.append((base if seen[base] == 1 else f'{base}#{seen[base]}', rule))
    return out


# ---- export ----

def components(organization):
    """(kind, key, object_key, data) of every business setting."""
    from . import change_work, ci_attributes, slm
    # Defaults the product registers on first use: register them now so that two environments compare equal.
    change_work.ensure(organization); ci_attributes.ensure(organization); slm.ensure(organization)
    return [*_organization(organization), *_service_levels(organization), *_rules(organization), *_catalog(organization)]


def _organization(organization):
    from .models import Department, Group, GroupDepartment, RoleDataPolicy, RoleDefinition, RoleMenuPolicy, ScopedRoleGrant
    out = []
    for d in Department.objects.filter(organization=organization).select_related('parent').order_by('code'):
        out.append(('department', d.code, '', dict(name=d.name, description=d.description, active=d.active, parent='@dept:' + d.parent.code if d.parent_id else None)))
    for g in Group.objects.filter(organization=organization, deleted_at__isnull=True).order_by('code'):
        out.append(('group', g.code, '', dict(name=g.name, description=g.description, active=g.active, **({'security': True} if g.security else {}))))
    for r in RoleDefinition.objects.filter(organization=organization, system=False).order_by('code'):
        out.append(('role', r.code, '', dict(name=r.name, description=r.description, permissions=sorted(r.permissions), active=r.active)))
    links = {}
    for link in GroupDepartment.objects.filter(organization=organization, group__active=True, department__active=True).select_related('group', 'department'):
        links.setdefault(link.group.code, []).append(link)
    for code, rows in links.items():
        out.append(('group_scope', code, '', dict(departments=sorted('@dept:' + x.department.code for x in rows), include_children=any(x.include_children for x in rows))))
    roles, scopes = _role_code(organization), {}
    for grant in ScopedRoleGrant.objects.filter(organization=organization).select_related('department', 'group'):
        target = grant.department or grant.group
        if grant.role_key in roles and target.active: scopes.setdefault(roles[grant.role_key], []).append(grant)
    for code, rows in scopes.items():
        out.append(('role_scope', code, '', dict(departments=sorted('@dept:' + x.department.code for x in rows if x.department_id),
                                                groups=sorted('@group:' + x.group.code for x in rows if x.group_id), include_children=any(x.include_children for x in rows))))
    data = {}
    for rule in RoleDataPolicy.objects.filter(organization=organization):
        value = {'read': rule.read_scope, 'write': rule.write_scope}
        if value != LEGACY: data.setdefault(rule.role_key, {})[rule.menu_key] = value
    for m in RoleMenuPolicy.objects.filter(organization=organization):
        if m.role_key in roles:
            out.append(('role_menu', roles[m.role_key], '', dict(menu_keys=sorted(m.menu_keys), console_button=m.console_button, data_scopes=data.get(m.role_key, {}))))
    return out


def _service_levels(organization):
    from .models import CiTypeAttribute, SLAPolicy, SlaKpiDefinition, TimelinessPolicy
    out = []
    for priority, p in _latest(SLAPolicy.objects.filter(organization=organization, tenant__isnull=True).select_related('calendar').order_by('version'), lambda p: p.priority).items():
        out.append(('sla_policy', f'P{priority}', 'INCIDENT', dict(_pick(p, SLA_FIELDS), calendar=_calendar(p.calendar))))
    for kind, p in _latest(TimelinessPolicy.objects.filter(organization=organization, tenant__isnull=True).select_related('calendar').order_by('version'), lambda p: p.ticket_type).items():
        out.append(('timeliness_policy', kind, kind, dict(name=p.name, basis=p.basis, target_minutes=p.target_minutes, calendar=_calendar(p.calendar))))
    for k in SlaKpiDefinition.objects.filter(organization=organization):
        out.append(('slm_kpi', k.code, 'INCIDENT', _pick(k, KPI_FIELDS)))
    for a in CiTypeAttribute.objects.filter(organization=organization):
        out.append(('ci_attribute', f'{a.ci_type or "*"}.{a.key}', 'CI', _pick(a, CI_FIELDS)))
    return out


def _rules(organization):
    from . import itsm_rules, stage_actions
    from .models import DecisionTable, PriorityRule, ProcessVariant, TransferRoute
    from .packages import _binding_ref, _strip, _symbolic_assignment
    out = []
    for process in sorted(set(PriorityRule.objects.filter(organization=organization, tenant__isnull=True).values_list('process', flat=True))):
        out.append(('priority_matrix', process, process, dict(matrix=itsm_rules.matrix(organization, process))))
    managed = {}
    for r in TransferRoute.objects.filter(organization=organization):
        if r.source_key not in managed: managed[r.source_key] = stage_actions.workflow(organization, r.source_key) is not None
        if (r.source_key, r.target_key) not in itsm_rules._defaults() or managed[r.source_key]: continue  # the workflow carries its own stages
        out.append(('transfer_route', f'{r.source_key}.{r.target_key}', r.source_key, dict(active=r.active, from_statuses=r.from_statuses)))
    for v in ProcessVariant.objects.filter(organization=organization).select_related('workflow__definition'):
        if v.system and not v.updated_by_id: continue  # the product's own type, untouched: every organization has it
        from .change_work import FLAGS
        out.append(('process_variant', f'{v.object_key}.{v.attribute}.{v.value}', v.object_key,
                    dict(_pick(v, ['name', 'description', 'active', *FLAGS]), workflow=_binding_ref(v.workflow) if v.workflow_id else None)))
    for key, r in rule_keys(organization):
        out.append(('assignment_rule', key, r.object_key, dict(
            name=r.name, order=r.order, keywords=r.keywords, max_priority=r.max_priority, notify=r.notify, active=r.active, group='@group:' + r.group.code,
            catalog_item='@catalog:' + r.catalog_item.code if r.catalog_item_id else None, department='@dept:' + r.department.code if r.department_id else None,
            assignee='@user:' + r.assignee.user.username if r.assignee_id else None)))
    for t in DecisionTable.objects.filter(organization=organization):
        rows = [dict(row, when=_strip(row['when']) if row.get('when') else None, then=_symbolic_assignment(organization, row['then'])) for row in t.rows]
        out.append(('decision_table', t.code, t.object_key, dict(name=t.name, object_key=t.object_key, purpose=t.purpose, description=t.description, rows=rows, active=t.active)))
    return out


def _catalog(organization):
    from .models import CatalogVersion
    from .packages import _binding_ref
    rows = CatalogVersion.objects.filter(organization=organization).select_related('item', 'fulfillment_group', 'approver__user', 'workflow_version__definition').order_by('version')
    out = []
    for code, v in _latest(rows, lambda v: v.item.code).items():
        out.append(('catalog', code, 'SERVICE_REQUEST', dict(
            name=v.name, description=v.description, fulfillment_group='@group:' + v.fulfillment_group.code, approval_required=v.approval_required,
            approver='@user:' + v.approver.user.username if v.approver_id else None, public_to_org=v.public_to_org, available=v.available, fields=v.fields,
            audience_groups=sorted('@group:' + a.group.code for a in v.audiences.select_related('group')),
            workflow=_binding_ref(v.workflow_version) if v.workflow_version_id else None, **({'asset_action': v.asset_action} if v.asset_action != 'NONE' else {}), **{name: getattr(v, name) for name in ('category', 'priority', 'target_minutes') if getattr(v, name)})))
    return out


# ---- import ----

def apply(actor, kind, key, data, run):
    """Apply one component; run(operation, target, payload) executes a business command as the importing person."""
    HANDLERS[kind](actor, key, data, run)


def _ref(actor, value):
    from .packages import _resolve_graph
    return _resolve_graph(actor, value) if value else None


def _version(row):
    return row.row_version if row else 0


def _target(row):
    return str(row.id) if row else None


def _access_version(actor):
    from .models import Organization
    return Organization.objects.values_list('access_version', flat=True).get(id=actor.organization_id)


def _department(actor, key, data, run):
    from .models import Department
    row = Department.objects.filter(organization=actor.organization, code=key).first()
    run('manage_org_department', _target(row), dict(code=key, name=data['name'], description=data.get('description', ''), active=data['active'],
                                                    parent_id=_ref(actor, data.get('parent')), expected_version=_access_version(actor)))


def _group(actor, key, data, run):
    from .models import Group
    row = Group.objects.filter(organization=actor.organization, code=key, deleted_at__isnull=True).first()
    run('manage_group_save', _target(row), dict(code=key, name=data['name'], description=data.get('description', ''), active=data['active'], expected_version=_version(row)))
    row = Group.objects.get(organization=actor.organization, code=key, deleted_at__isnull=True)
    if data.get('security') and not row.security: run('manage_group_security', str(row.id), dict(security=True, expected_version=row.row_version))


def _role(actor, key, data, run):
    from .models import RoleDefinition
    row = RoleDefinition.objects.filter(organization=actor.organization, code=key).first()
    run('manage_role_save', _target(row), dict(code=key, name=data['name'], description=data.get('description', ''), permissions=data['permissions'],
                                               active=data['active'], expected_version=_version(row)))


def _role_key(actor, code):
    from .packages import _resolve_roles
    from .permissions import BUILTIN
    return code if code in BUILTIN else _resolve_roles(actor, ['@role:' + code])[0]


def _group_scope(actor, key, data, run):
    run('manage_org_group-targets', _ref(actor, '@group:' + key), dict(department_ids=[_ref(actor, d) for d in data['departments']],
        include_children=data['include_children'], expected_version=_access_version(actor)))


def _role_scope(actor, key, data, run):
    run('manage_org_role-targets', _role_key(actor, key), dict(department_ids=[_ref(actor, d) for d in data['departments']], group_ids=[_ref(actor, g) for g in data['groups']],
        include_children=data['include_children'], expected_version=_access_version(actor)))


def _role_menu(actor, key, data, run):
    from .models import RoleDataPolicy
    role = _role_key(actor, key)
    # The command only adds or changes scopes: one the package does not have goes back to the default.
    scopes = {menu: LEGACY for menu in RoleDataPolicy.objects.filter(organization=actor.organization, role_key=role).values_list('menu_key', flat=True)}
    run('manage_org_menus', role, dict(menu_keys=data['menu_keys'], console_button=data['console_button'], data_scopes={**scopes, **data['data_scopes']},
                                       expected_version=_access_version(actor)))


def _calendar_id(actor, data, run):
    from .models import BusinessCalendar
    values = {name: data[name] for name in CALENDAR_FIELDS} | ({'holiday_names': data['holiday_names']} if data.get('holiday_names') else {})
    for row in BusinessCalendar.objects.filter(organization=actor.organization, name=values['name']).order_by('-created_at'):
        if _calendar(row) == values: return str(row.id)
    return run('sla_calendar', None, values)['id']


def _sla_policy(actor, key, data, run):
    if key not in ('P1', 'P2', 'P3', 'P4', 'P5'): s.fail('INVALID_PACKAGE', f'{key}: SLA 정책의 우선순위는 P1~P5입니다.', 422)
    run('sla_policy', None, dict({name: data[name] for name in SLA_FIELDS}, priority=int(key[1]), calendar_id=_calendar_id(actor, data['calendar'], run)))


def _timeliness_policy(actor, key, data, run):
    from .models import TimelinessPolicy
    latest = TimelinessPolicy.objects.filter(organization=actor.organization, tenant__isnull=True, ticket_type=key).order_by('-version').values_list('version', flat=True).first()
    run('kpi_policy', None, dict(name=data['name'], ticket_type=key, basis=data['basis'], target_minutes=data['target_minutes'], expected_version=latest or 0,
                                 calendar_id=_calendar_id(actor, data['calendar'], run) if data.get('calendar') else None))


def _slm_kpi(actor, key, data, run):
    from .models import SlaKpiDefinition
    from . import slm
    slm.ensure(actor.organization)
    row = SlaKpiDefinition.objects.filter(organization=actor.organization, code=key).first()
    values = {name: data[name] for name in KPI_FIELDS}
    if not row: run('slm_kpidef_create', None, dict(values, code=key)); return
    if (row.measure, row.metric) != (values.pop('measure'), values.pop('metric')):
        s.fail('IMMUTABLE_FIELD', f'{key}: 대상 환경의 KPI와 측정 유형 또는 자동 산식이 다릅니다. 새 코드의 KPI로 등록하십시오.', 409)
    run('slm_kpidef_update', str(row.id), dict(values, expected_version=row.row_version))


def _ci_attribute(actor, key, data, run):
    from .models import CiTypeAttribute
    from .ci_attributes import ensure
    ensure(actor.organization)
    ci_type, _, name = key.rpartition('.')
    ci_type = '' if ci_type == '*' else ci_type
    row = CiTypeAttribute.objects.filter(organization=actor.organization, ci_type=ci_type, key=name).first()
    values = {field: data[field] for field in CI_FIELDS}
    if row: run('cmdb_type_attr_update', str(row.id), dict(values, expected_version=row.row_version))
    else: run('cmdb_type_attr_create', None, dict(values, ci_type=ci_type, key=name))


def _priority_matrix(actor, key, data, run):
    run('rule_priority', None, dict(process=key, matrix=data['matrix']))


def _transfer_route(actor, key, data, run):
    from .models import TransferRoute
    source, _, target = key.partition('.')
    row = TransferRoute.objects.filter(organization=actor.organization, source_key=source, target_key=target).first()
    run('rule_route', None, dict(source=source, target=target, active=data['active'], from_statuses=data['from_statuses'], expected_version=_version(row)))


def _process_variant(actor, key, data, run):
    from .change_work import FLAGS, ensure
    from .models import ProcessVariant
    from .packages import definition_version
    ensure(actor.organization)
    object_key, attribute, value = key.split('.', 2)
    row = ProcessVariant.objects.filter(organization=actor.organization, object_key=object_key, attribute=attribute, value=value).first()
    payload = {name: data[name] for name in ('name', 'description', 'active', *FLAGS)}
    payload.update(workflow_version_id=str(definition_version(actor, data['workflow']).id) if data.get('workflow') else None, expected_version=_version(row))
    if not row: payload.update(object=object_key, attribute=attribute, value=value)
    run('vrt_save', _target(row), payload)


def _catalog_item(actor, key, data, run):
    from .models import CatalogVersion
    from .packages import definition_version
    latest = CatalogVersion.objects.filter(organization=actor.organization, item__code=key).order_by('-version').values_list('version', flat=True).first()
    payload = {name: data[name] for name in ('name', 'description', 'approval_required', 'public_to_org', 'available', 'fields')}
    payload.update(code=key, fulfillment_group_id=_ref(actor, data['fulfillment_group']), approver_id=_ref(actor, data['approver']),
                   audience_group_ids=[_ref(actor, g) for g in data['audience_groups']], expected_version=latest or 0, asset_action=data.get('asset_action', 'NONE'))
    if data.get('workflow'): payload['workflow_version_id'] = str(definition_version(actor, data['workflow']).id)
    payload.update({name: data.get(name) for name in ('category', 'priority', 'target_minutes')})
    from .catalog_rules import reviewed
    with reviewed(): run('catalog_publish', None, payload)  # another person reviewed the package


def _assignment_rule(actor, key, data, run):
    row = dict(rule_keys(actor.organization)).get(key)
    payload = {name: data[name] for name in ('name', 'order', 'keywords', 'max_priority', 'notify', 'active')}
    payload.update(catalog_item_id=_ref(actor, data['catalog_item']), department_id=_ref(actor, data['department']),
                   group_id=_ref(actor, data['group']), assignee_id=_ref(actor, data['assignee']))
    if row: run('sd_rule_update', str(row.id), dict(payload, expected_version=row.row_version))
    else: run('sd_rule_create', None, dict(payload, object_key=key.partition('.')[0]))


def _decision_table(actor, key, data, run):
    from .models import DecisionTable
    from .packages import _resolve_graph
    rows = [dict(row, then=_resolve_graph(actor, row['then'])) for row in data['rows']]
    row = DecisionTable.objects.filter(organization=actor.organization, code=key).first()
    if not row:
        run('dt_create', None, dict(code=key, name=data['name'], object_key=data['object_key'], purpose=data['purpose'], description=data['description'], rows=rows))
        if not data['active']: return
        row = DecisionTable.objects.get(organization=actor.organization, code=key)
        run('dt_update', str(row.id), dict(active=True, expected_version=row.row_version)); return
    if (row.object_key, row.purpose) != (data['object_key'], data['purpose']):
        s.fail('IMMUTABLE_FIELD', f'{key}: 대상 환경의 결정 테이블과 대상 객체 또는 용도가 다릅니다.', 409)
    run('dt_update', str(row.id), dict(name=data['name'], description=data['description'], rows=rows, active=data['active'], expected_version=row.row_version))


HANDLERS = {'department': _department, 'group': _group, 'role': _role, 'group_scope': _group_scope, 'role_scope': _role_scope, 'role_menu': _role_menu,
            'sla_policy': _sla_policy, 'timeliness_policy': _timeliness_policy, 'slm_kpi': _slm_kpi, 'ci_attribute': _ci_attribute,
            'priority_matrix': _priority_matrix, 'transfer_route': _transfer_route, 'process_variant': _process_variant, 'catalog': _catalog_item,
            'assignment_rule': _assignment_rule, 'decision_table': _decision_table}
