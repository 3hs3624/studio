"""Configuration packages: export and import of the metadata catalog (engine phase P5, ADR-015).

Maximo moves configuration between environments with Migration Manager packages. Studio exports an
organization's configuration as a JSON manifest of components and imports it into another organization
(or environment) by replaying each component through the same business command that an operator would
use, so every validation, permission check and audit record applies.

- Components are ordered so dependencies come first: code groups, entities, attributes, relationships,
  conditions, templates, actions, escalations, lists, signatures, restrictions, transitions, apps, start centers, properties.
- Business settings (organization structure, roles, SLA, rules, service catalog; package_business.py, ADR-067) travel in the same manifest.
- Organization-specific identifiers are exported symbolically: code groups by code (`@code:<CODE>`) and
  entity references by entity code (`@entity:<CODE>`), custom roles by code (`@role:<CODE>`), people by login ID
  (`@user:<username>`). A component that names one that does not exist fails validation and is reported.
- Import is all or nothing: every component runs in one transaction; with dry_run, or when any component
  fails, everything is rolled back and the per-component results are returned.
- A component equal to the current configuration is reported as unchanged and not replayed.

Workflow, approval and screen definitions (ADR-016) travel as their published graph with symbolic references
(`@process:<CODE>`, `@api:<CODE>`, `@user:<username>`, `@group:<CODE>`, `@dept:<CODE>`). Importing one saves
the draft and publishes it as a new version of the target's definition; running instances keep their version.
Publishing needs an independent review, so an import that changes any of them requires a package review of the
same manifest by another person with workflow.review. Object screen/workflow bindings and the service request
binding follow by process code.

Applying a package needs an approved release (package_releases.py, ADR-067) unless the organization switches the
property package.approval_required off; validating one (dry_run) does not.

Not included: running workflow instances, users and who holds which role, integration definitions and credentials,
security policy, reports, business data.
"""
import json
import uuid

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from . import package_business as business, services as s, tenancy

FORMAT = 'studio-package'
FORMAT_VERSION = 1
# status models of custom objects (state, transition) come before actions and workflows that run their transitions (K3)
ORDER = ['code_group', *business.FIRST, 'entity', 'domain', 'attribute', 'relationship', 'condition', 'state', 'synonym', 'transition', 'template', 'action', 'escalation',
         'list', 'signature', 'restriction', 'app', 'start_center', 'menu_layout', 'property', 'policy', *business.LAST,
         'process', 'object_screen', 'object_workflow', 'process_binding', *business.AFTER_PROCESS, *business.ACCESS]
PROCESS_KINDS = ('process', 'object_screen', 'object_workflow', 'process_binding')
VERSION_KEYS = ('screen_version_id', 'approval_version_id', 'version_id')
MAX_COMPONENTS = 5000
MAX_BYTES = 8 * 1024 * 1024  # request size of an import or review
ENVIRONMENT_PROPERTIES = {'package.approval_required', 'number.sequential', 'number.year', 'number.digits', 'customer.several', 'admin.join_all'}  # belong to one environment: never exported or imported
# Commands whose schema has no reason; the import reason stays on the PACKAGE_IMPORTED record.
NO_REASON = {'sla_calendar', 'sla_policy', 'catalog_publish', 'dt_create', 'sd_rule_create', 'sd_rule_update',
             'slm_kpidef_create', 'slm_kpidef_update', 'cmdb_type_attr_create', 'cmdb_type_attr_update'}


# ---- symbolic references ----

def _code_ref(organization, group_id):
    from .models import CommonCodeGroup
    group = CommonCodeGroup.objects.filter(organization=organization, id=group_id).first() if group_id else None
    return '@code:' + group.code if group else None


def _entity_ref(organization, entity_id):
    from .models import EntityDefinition
    entity = EntityDefinition.objects.filter(organization=organization, id=entity_id).first() if entity_id else None
    return '@entity:' + entity.code if entity else None


def _resolve(actor, value, prefix):
    """'@code:X' / '@entity:X' -> id in the importing organization (fails with the missing code)."""
    from .models import CommonCodeGroup, EntityDefinition
    if not isinstance(value, str) or not value.startswith(prefix): return value
    code = value[len(prefix):]
    model = CommonCodeGroup if prefix == '@code:' else EntityDefinition
    row = model.objects.filter(organization=actor.organization, code=code).first()
    if not row: s.fail('PACKAGE_REFERENCE', f'참조 대상 {value}이(가) 없습니다. 패키지에 포함하거나 먼저 만드십시오.', 422)
    return str(row.id)


def _role_refs(organization, roles):
    """Built-in role codes stay; custom role ids are exported as '@role:<code>'."""
    from .models import RoleDefinition
    from .permissions import BUILTIN
    codes = {str(r.id): r.code for r in RoleDefinition.objects.filter(organization=organization)}
    return [r if r in BUILTIN or r not in codes else '@role:' + codes[r] for r in roles or []]


def _resolve_roles(actor, roles):
    from .models import RoleDefinition
    out = []
    for r in roles if isinstance(roles, list) else []:
        if isinstance(r, str) and r.startswith('@role:'):
            row = RoleDefinition.objects.filter(organization=actor.organization, code=r[6:]).first()
            if not row: s.fail('PACKAGE_REFERENCE', f'참조 대상 {r}이(가) 없습니다. 역할을 먼저 만드십시오.', 422)
            r = str(row.id)
        out.append(r)
    return out if isinstance(roles, list) else roles


def _strip(expr):
    """Condition references are re-expanded on save: export only the reference, not its snapshot."""
    if isinstance(expr, dict):
        if 'ref' in expr: return {'ref': expr['ref']}
        return {k: _strip(v) for k, v in expr.items()}
    if isinstance(expr, list): return [_strip(v) for v in expr]
    return expr


def _symbolic_field(organization, field):
    field = dict(field)
    if field.get('code_group_id'): field['code_group_id'] = _code_ref(organization, field['code_group_id'])
    if field.get('target_entity_id'): field['target_entity_id'] = _entity_ref(organization, field['target_entity_id'])
    return field


def _code_refs(value):
    """'@code:<CODE>' references anywhere in a component's data."""
    if isinstance(value, str): return {value} if value.startswith('@code:') else set()
    if isinstance(value, dict): value = list(value.values())
    if isinstance(value, list): return set().union(set(), *(_code_refs(v) for v in value))
    return set()


def _process_ref(organization, version_id):
    from .models import ProcessVersion
    row = ProcessVersion.objects.filter(organization=organization, id=version_id).select_related('definition').first() if version_id else None
    return '@process:' + row.definition.code if row else version_id


def _api_ref(organization, version_id):
    from .models import IntegrationVersion
    row = IntegrationVersion.objects.filter(organization=organization, id=version_id).select_related('definition').first() if version_id else None
    return '@api:' + row.definition.code if row else version_id


SELECTOR_REFS = {'USER': '@user:', 'ROLE': '@role:', 'GROUP': '@group:', 'DEPARTMENT': '@dept:'}


def _selector_ref(organization, kind, value):
    from .models import Person, Group, Department
    if kind == 'ROLE': return _role_refs(organization, [value])[0]
    if kind == 'USER':
        row = Person.objects.filter(organization=organization, id=value).select_related('user').first()
        return '@user:' + row.user.username if row else value
    row = (Group if kind == 'GROUP' else Department).objects.filter(organization=organization, id=value).first()
    return SELECTOR_REFS[kind] + row.code if row else value


def _symbolic_assignment(organization, then):
    """Outcome of a decision table row with its group and assignee as references."""
    out = dict(then)
    for field, kind in (('group_id', 'GROUP'), ('assignee_id', 'USER')):
        if out.get(field): out[field] = _selector_ref(organization, kind, out[field])
    return out


def _symbolic_rules(organization, rules):
    """{field: {read: [role], write: [role]}} with custom roles as references."""
    return {key: {access: _role_refs(organization, roles) for access, roles in rule.items()} for key, rule in rules.items()}


def _symbolic_graph(organization, value):
    """Published process graph with organization identifiers replaced by codes."""
    if isinstance(value, list): return [_symbolic_graph(organization, v) for v in value]
    if not isinstance(value, dict): return value
    out = {}
    for k, v in value.items():
        if k in VERSION_KEYS and isinstance(v, str): out[k] = _process_ref(organization, v)
        elif k == 'api_version_id' and isinstance(v, str): out[k] = _api_ref(organization, v)
        elif k == 'code_group_id' and v: out[k] = _code_ref(organization, v) or v
        elif k == 'target_entity_id' and v: out[k] = _entity_ref(organization, v) or v
        elif k in ('field_roles', 'group_roles') and isinstance(v, dict): out[k] = _symbolic_rules(organization, v)
        else: out[k] = _symbolic_graph(organization, v)
    if isinstance(out.get('kind'), str) and out['kind'] in SELECTOR_REFS and isinstance(out.get('ids'), list):
        out['ids'] = [_selector_ref(organization, out['kind'], i) for i in out['ids']]
    return out


def _resolve_graph(actor, value):
    """Inverse of _symbolic_graph in the importing organization; a missing target fails (and is retried)."""
    from .models import CatalogItem, ProcessDefinition, IntegrationDefinition, Person, Group, Department
    org = actor.organization
    if isinstance(value, list): return [_resolve_graph(actor, v) for v in value]
    if isinstance(value, str):
        if value.startswith('@process:'):
            row = ProcessDefinition.objects.filter(organization=org, code=value[9:], published__isnull=False).first()
            if not row: s.fail('PACKAGE_REFERENCE', f'게시된 정의 {value}이(가) 없습니다.', 422)
            return str(row.published_id)
        if value.startswith('@api:'):
            row = IntegrationDefinition.objects.filter(organization=org, code=value[5:], published__isnull=False).first()
            if not row: s.fail('PACKAGE_REFERENCE', f'게시된 API {value}이(가) 없습니다.', 422)
            return str(row.published_id)
        if value.startswith('@code:') or value.startswith('@entity:'):
            return _resolve(actor, value, '@code:' if value.startswith('@code:') else '@entity:')
        if value.startswith('@role:'): return _resolve_roles(actor, [value])[0]
        if value.startswith('@catalog:'):
            row = CatalogItem.objects.filter(organization=org, code=value[9:]).first()
            if not row: s.fail('PACKAGE_REFERENCE', f'서비스 카탈로그 항목 {value}이(가) 없습니다.', 422)
            return str(row.id)
        for prefix, (model, field) in {'@user:': (Person, 'user__username'), '@group:': (Group, 'code'), '@dept:': (Department, 'code')}.items():
            if value.startswith(prefix):
                row = model.objects.filter(organization=org, active=True, **{field: value[len(prefix):]}).first()
                if not row: s.fail('PACKAGE_REFERENCE', f'할당 대상 {value}이(가) 이 조직에 없습니다.', 422)
                return str(row.id)
        return value
    if not isinstance(value, dict): return value
    return {k: _resolve_graph(actor, v) for k, v in value.items()}


def _process_data(definition):
    return dict(kind=definition.kind, name=definition.name, active=definition.active,
                graph=_symbolic_graph(definition.organization, definition.published.graph))


def _binding_ref(version, current=None):
    """'@process:CODE' while the binding follows the published version; otherwise pinned to its version number."""
    ref = '@process:' + version.definition.code
    return ref if version.definition.published_id == version.id else f'{ref}#{version.version}'


# ---- export ----

def _package_of(key):
    from .metadata import OBJECT_PACKAGES
    if not key: return 'CORE'
    if key.startswith('ENT_'): return 'CUSTOM'
    return OBJECT_PACKAGES.get(key, 'CORE')


@tenancy.everything()  # a package holds the common configuration, whichever customer is chosen
def components(organization):
    """Every exportable component of the organization, as (kind, key, object_key, data)."""
    from .models import (CommonCodeGroup, EntityDefinition, ObjectAttribute, ObjectRelationship, ConditionDefinition, CommTemplate,
                         ActionDefinition, Escalation, ObjectList, ObjectSignature, DataRestriction, MetaStatusTransition, MetaApp, SystemProperty)
    from .entity_service import latest
    from .metadata import ensure
    ensure(organization)
    result = []
    used_groups = set()
    for entity in EntityDefinition.objects.filter(organization=organization).order_by('code'):
        schema = latest(entity)
        if not schema: continue
        fields = [_symbolic_field(organization, f) for f in schema.fields]
        used_groups |= {f['code_group_id'] for f in schema.fields if f.get('code_group_id')}
        result.append(('entity', entity.code, 'ENT_' + entity.code, dict(code=entity.code, name=schema.name, fields=fields, junction=schema.junction or {})))
    from .models import MetaDomain
    for d in MetaDomain.objects.filter(organization=organization, type__in=('NUMERIC', 'TABLE'), system=False).order_by('code'):
        definition = dict(d.definition or {})  # operator domains (R4, ADR-059); attributes refer to them by code
        if definition.get('condition'): definition['condition'] = _strip(definition['condition'])
        result.append(('domain', d.code, definition.get('object', ''), dict(name=d.name, type=d.type, definition=definition, active=d.active)))
    for a in ObjectAttribute.objects.filter(organization=organization).order_by('object_key', 'key'):
        options = {k: v for k, v in a.options.items() if k != 'code_group_id'}
        data = dict(key=a.key, label=a.label, type=a.type, required=a.required, active=a.active, options=options, position=a.position)
        if a.options.get('code_group_id'):
            data['code_group_id'] = _code_ref(organization, a.options['code_group_id']); used_groups.add(a.options['code_group_id'])
        result.append(('attribute', f'{a.object_key}.{a.key}', a.object_key, data))
    for r in ObjectRelationship.objects.filter(organization=organization).order_by('object_key', 'key'):
        result.append(('relationship', f'{r.object_key}.{r.key}', r.object_key, dict(key=r.key, name=r.name, target_key=r.target_key, source=r.source, source_name=r.source_name, active=r.active)))
    for c in ConditionDefinition.objects.filter(organization=organization).order_by('code'):
        result.append(('condition', c.code, c.object_key, dict(code=c.code, name=c.name, description=c.description, object_key=c.object_key, expression=_strip(c.expression), active=c.active)))
    for t in CommTemplate.objects.filter(organization=organization).order_by('code'):
        result.append(('template', t.code, t.object_key, dict(code=t.code, name=t.name, object_key=t.object_key, subject=t.subject, body=t.body, recipients=_symbolic_graph(organization, t.recipients), active=t.active)))
    actions = list(ActionDefinition.objects.filter(organization=organization).order_by('code'))
    for a in sorted(actions, key=lambda a: (a.kind == 'GROUP', a.code)):  # group members first
        result.append(('action', a.code, a.object_key, dict(code=a.code, name=a.name, object_key=a.object_key, kind=a.kind, params=a.params, invocable=a.invocable, dialog=a.dialog, active=a.active)))
    for e in Escalation.objects.filter(organization=organization).order_by('code'):
        data = dict(code=e.code, name=e.name, object_key=e.object_key, interval_minutes=e.interval_minutes, points=e.definition.get('points', []), active=e.active)
        if e.definition.get('condition'): data['condition'] = _strip(e.definition['condition'])
        result.append(('escalation', e.code, e.object_key, data))
    for l in ObjectList.objects.filter(organization=organization).order_by('code'):
        data = dict(code=l.code, name=l.name, columns=l.columns, sort_key=l.sort_key, sort_desc=l.sort_desc, page_size=l.page_size, active=l.active)
        if l.condition: data['condition'] = _strip(l.condition)
        result.append(('list', l.code, l.object_key, data))
    for g in ObjectSignature.objects.filter(organization=organization).order_by('object_key', 'option'):
        data = dict(option=g.option, roles=_role_refs(organization, g.roles), active=g.active)
        if g.condition: data['condition'] = _strip(g.condition)
        result.append(('signature', f'{g.object_key}.{g.option}', g.object_key, data))
    for r in DataRestriction.objects.filter(organization=organization).order_by('code'):
        data = dict(code=r.code, kind=r.kind, attribute=r.attribute, roles=_role_refs(organization, r.roles), active=r.active)
        if r.condition: data['condition'] = _strip(r.condition)
        result.append(('restriction', r.code, r.object_key, data))
    from .models import MetaObject
    for o in MetaObject.objects.filter(organization=organization, kind='CUSTOM').exclude(status_attribute='').order_by('key'):
        result.append(('state', o.key, o.key, dict(status_attribute=o.status_attribute)))
    from .models import MetaDomainValue
    from .objects import STATUS_DETAIL_OBJECTS
    from .metadata import STATUS_DOMAINS
    codes = {STATUS_DOMAINS[k][0]: k for k in STATUS_DETAIL_OBJECTS}
    for v in MetaDomainValue.objects.filter(organization=organization, system=False, domain__code__in=list(codes)).select_related('domain').order_by('domain__code', 'value'):
        key = codes[v.domain.code]  # detail statuses of system objects (R3, ADR-057)
        result.append(('synonym', f'{key}.{v.value}', key, dict(internal_value=v.internal_value, label=v.label, active=v.active)))
    for t in MetaStatusTransition.objects.filter(organization=organization).select_related('object').order_by('object__key', 'action'):
        if t.system and t.active and not t.roles and not t.condition and not t.label_override: continue  # registered default: nothing to carry
        data = dict(active=t.active, label_override=t.label_override, roles=_role_refs(organization, t.roles), condition=_strip(t.condition) if t.condition else None)
        if not t.system: data.update(from_values=t.from_values, to_value=t.to_value, label=t.label)  # custom objects carry the whole transition
        result.append(('transition', f'{t.object.key}.{t.action}', t.object.key, data))
    for app in MetaApp.objects.filter(organization=organization).select_related('object').order_by('code'):
        data = dict(object=app.object.key, title=app.title, description=app.description, roles=_role_refs(organization, app.roles), menu=app.menu, active=app.active)
        from .app_runtime import generated
        if app.kind == 'CUSTOM' or (generated(app.object.key) and (app.list_columns or app.sections)):  # generated SYSTEM screens (ADR-017)
            data.update(list_columns=app.list_columns, sections=app.sections)
        if app.kind == 'SYSTEM' and app.dialogs: data['dialogs'] = app.dialogs  # R2 (ADR-055)
        if app.layout: data['layout'] = app.layout  # ADR-096
        result.append(('app', app.code, app.object.key, data))
    from .models import StartCenter
    for c in StartCenter.objects.filter(organization=organization).order_by('code'):  # dashboards (ADR-060)
        actions = [dict(a, roles=_role_refs(organization, a['roles'])) if a.get('roles') else a for a in (c.actions or [])]
        result.append(('start_center', c.code, '', dict(name=c.name, area=c.area or 'HOME', roles=_role_refs(organization, c.roles), priority=c.priority,
                                                       portlets=c.portlets, actions=actions, active=c.active)))
    from .models import MenuLayout
    for m in MenuLayout.objects.filter(organization=organization, groups__isnull=False).order_by('area'):  # side menus (ADR-062)
        result.append(('menu_layout', m.area, '', dict(groups=m.groups)))
    from .metadata import PROPERTIES
    from .policies import POLICIES
    for p in SystemProperty.objects.filter(organization=organization).exclude(value='').exclude(key__in=ENVIRONMENT_PROPERTIES).order_by('key'):
        if p.key not in PROPERTIES: continue  # a property that became a policy
        result.append(('property', p.key, '', dict(value=p.value)))
    from .models import PolicyValue
    for p in PolicyValue.objects.filter(organization=organization, tenant__isnull=True, status='APPLIED').order_by('key'):  # values in force (ADR-071)
        if p.key not in POLICIES or POLICIES[p.key].get('environment'): continue  # joined with another policy, or chosen in every installation
        result.append(('policy', p.key, '', dict(values=p.values)))
    from .models import ProcessDefinition, ObjectScreen, ObjectProcessBinding, ProcessBinding
    for d in ProcessDefinition.objects.filter(organization=organization, published__isnull=False).select_related('published').order_by('code'):
        result.append(('process', d.code, d.published.graph.get('object_key') or '', _process_data(d)))
    for b in ObjectScreen.objects.filter(organization=organization).select_related('version__definition').order_by('object_key'):
        result.append(('object_screen', b.object_key, b.object_key, dict(process=_binding_ref(b.version))))
    for b in ObjectProcessBinding.objects.filter(organization=organization).select_related('version__definition').order_by('object_key'):
        result.append(('object_workflow', b.object_key, b.object_key, dict(process=_binding_ref(b.version), auto_start=b.auto_start, active=b.active)))
    for b in ProcessBinding.objects.filter(organization=organization).select_related('version__definition').order_by('menu_key'):
        result.append(('process_binding', b.menu_key, '', dict(process=_binding_ref(b.version))))
    result.extend(business.components(organization))
    codes = {ref[6:] for row in result for ref in _code_refs(row[3])}
    # Referenced groups, and every other group an operator can edit (locked groups are registered by the product).
    wanted = Q(id__in=used_groups) | Q(code__in=codes) | Q(locked=False, items__isnull=False)
    for group in CommonCodeGroup.objects.filter(organization=organization).filter(wanted).distinct().order_by('code'):
        items = [dict(code=i.code, label=i.label, description=i.description, sort_order=i.sort_order, active=i.active) for i in group.items.order_by('sort_order', 'code')]
        result.append(('code_group', group.code, '', dict(code=group.code, name=group.name, description=group.description, active=group.active, items=items)))
    result.sort(key=lambda c: (ORDER.index(c[0]), c[1]))
    return result


def export(organization, packages=None):
    """Manifest of the organization's configuration, optionally limited to business packages (e.g. ITSM)."""
    from .metadata import CATALOG_VERSION, PACKAGES
    if packages:
        unknown = set(packages) - set(PACKAGES) - {'CORE', 'CUSTOM'}
        if unknown: s.fail('INVALID_PACKAGE', '알 수 없는 패키지: ' + ', '.join(sorted(unknown)), 422)
    rows = components(organization)
    if packages:
        keep = set(packages)
        rows = [r for r in rows if _package_of(r[2]) in keep or r[0] == 'code_group']
        groups = {ref for r in rows if r[0] != 'code_group' for ref in _code_refs(r[3])}
        rows = [r for r in rows if r[0] != 'code_group' or '@code:' + r[1] in groups]
    from .exception_transfer import exported
    allowed = exported(organization, rows)  # what the standard does not offer travels with its approval (C-52)
    return dict(**(dict(exceptions=allowed) if allowed else {}), format=FORMAT, version=FORMAT_VERSION, catalog_version=CATALOG_VERSION, exported_at=timezone.now().isoformat(), source=organization.name,
                packages=sorted(packages) if packages else ['ALL'],
                components=[dict(kind=k, key=key, object_key=obj, package=_package_of(obj), data=data) for k, key, obj, data in rows])


# ---- import ----

def _current(organization):
    return {(k, key): data for k, key, _, data in components(organization)}


def _refs(expr):
    """Library condition codes referenced anywhere in a component's data."""
    if isinstance(expr, dict):
        found = {expr['ref']} if isinstance(expr.get('ref'), str) else set()
        for value in expr.values(): found |= _refs(value)
        return found
    if isinstance(expr, list): return set().union(*(_refs(v) for v in expr)) if expr else set()
    return set()


def _process_refs(value):
    """Definition codes named as '@process:<CODE>' (optionally '#<version>') anywhere in a component's data."""
    if isinstance(value, str): return {value[9:].partition('#')[0]} if value.startswith('@process:') else set()
    if isinstance(value, dict): value = list(value.values())
    if isinstance(value, list): return set().union(set(), *(_process_refs(v) for v in value))
    return set()


def _reviewed(item):
    """Components that need the independent review of another person: definitions and policy values with approval."""
    if item['kind'] == 'policy':
        from .policies import POLICIES
        return POLICIES.get(item['key'], {}).get('control') == 'REVIEW'
    return item['kind'] == 'process'


def _stale_processes(items, current):
    """Definitions the package republishes: changed ones and, transitively, those that reference them."""
    graphs = {i['key']: i['data'] for i in items if i['kind'] == 'process'}
    stale = {code for code, data in graphs.items() if current.get(('process', code)) != data}
    while True:
        more = {code for code, data in graphs.items() if code not in stale and _process_refs(data) & stale}
        if not more: return stale
        stale |= more


def _dependencies_first(items, pending):
    """Pending definitions ordered so a referenced definition publishes before the ones that use it."""
    processes = [i for i in pending if items[i]['kind'] == 'process']
    if len(processes) < 2: return pending
    by_code = {items[i]['key']: i for i in processes}
    ordered, seen = [], set()

    def visit(index, path=()):
        if index in seen or index in path: return
        for code in sorted(_process_refs(items[index]['data'])):
            if code in by_code: visit(by_code[code], path + (index,))
        seen.add(index); ordered.append(index)
    for index in processes: visit(index)
    slots = iter(ordered)
    return [next(slots) if items[i]['kind'] == 'process' else i for i in pending]


def _stale_conditions(items, current):
    """Condition codes the package changes, directly or through a condition they reference."""
    conditions = {i['key']: i['data'] for i in items if i['kind'] == 'condition'}
    stale = {code for code, data in conditions.items() if current.get(('condition', code)) != data}
    while True:
        more = {code for code, data in conditions.items() if code not in stale and _refs(data) & stale}
        if not more: return stale
        stale |= more


def _step(actor, kind, key, data, object_key=''):
    """(operation, target, payload) that applies one component through its business command."""
    from .models import (CommonCodeGroup, EntityDefinition, ObjectAttribute, ObjectRelationship, ConditionDefinition, CommTemplate,
                         ActionDefinition, Escalation, ObjectList, ObjectSignature, DataRestriction, MetaStatusTransition, MetaApp, SystemProperty)
    org = actor.organization
    payload = dict(data)
    if kind in ('signature', 'restriction', 'transition', 'app') and 'roles' in payload: payload['roles'] = _resolve_roles(actor, payload['roles'])
    if kind == 'template': payload['recipients'] = _resolve_graph(actor, payload.get('recipients'))
    version = lambda row: row.row_version if row else 0
    if kind == 'code_group':
        group = CommonCodeGroup.objects.filter(organization=org, code=data['code']).first()
        items = payload.pop('items', [])
        return [('code_group', str(group.id) if group else None, dict(payload, expected_version=version(group))), ('code_items', data['code'], dict(items=items))]
    if kind == 'entity':
        entity = EntityDefinition.objects.filter(organization=org, code=data['code']).first()
        fields = []
        for f in data['fields']:
            f = dict(f)
            if f.get('code_group_id'): f['code_group_id'] = _resolve(actor, f['code_group_id'], '@code:')
            if f.get('target_entity_id'): f['target_entity_id'] = _resolve(actor, f['target_entity_id'], '@entity:')
            fields.append(f)
        return [('entity_save', None, dict(code=data['code'], name=data['name'], fields=fields, junction=data.get('junction') or {}, expected_version=version(entity))),
                ('entity_publish', data['code'], {})]
    if kind in ('attribute', 'relationship', 'signature', 'transition', 'synonym'): object_key = key.split('.', 1)[0]
    if kind == 'synonym':
        return [('meta_synonym', key.replace('.', ':', 1), payload)]
    if kind == 'domain':
        from .models import MetaDomain
        row = MetaDomain.objects.filter(organization=org, code=key).first()
        return [('meta_domain', key, dict(payload, expected_version=version(row)))]
    if kind == 'state':
        from .models import MetaObject
        from .metadata import ensure
        ensure(org)  # an entity published earlier in this import becomes a catalog object here
        row = MetaObject.objects.filter(organization=org, key=key, kind='CUSTOM').first()
        if not row: s.fail('PACKAGE_REFERENCE', f'사용자 객체 {key}가 대상 조직에 없습니다. 엔티티를 함께 가져오십시오.', 422)
        return [('meta_status', key, dict(status_attribute=data.get('status_attribute', ''), expected_version=row.row_version))]
    if kind == 'attribute':
        row = ObjectAttribute.objects.filter(organization=org, object_key=object_key, key=data['key']).first()
        if payload.get('code_group_id'): payload['code_group_id'] = _resolve(actor, payload['code_group_id'], '@code:')
        return [('obj_attribute', object_key, dict(payload, expected_version=version(row)))]
    if kind == 'relationship':
        row = ObjectRelationship.objects.filter(organization=org, object_key=object_key, key=data['key']).first()
        return [('obj_relation', object_key, dict(payload, expected_version=version(row)))]
    if kind == 'condition':
        row = ConditionDefinition.objects.filter(organization=org, code=data['code']).first()
        return [('cond_save', None, dict(payload, expected_version=version(row)))]
    if kind in ('template', 'action', 'escalation'):
        model = {'template': CommTemplate, 'action': ActionDefinition, 'escalation': Escalation}[kind]
        row = model.objects.filter(organization=org, code=data['code']).first()
        return [('auto_' + kind, None, dict(payload, expected_version=version(row)))]
    if kind in ('list', 'restriction'):
        model = ObjectList if kind == 'list' else DataRestriction
        row = model.objects.filter(organization=org, code=data['code']).first()
        if not object_key: s.fail('INVALID_PACKAGE', f'{key}: 대상 객체(object_key)가 필요합니다.', 422)
        return [('obj_list' if kind == 'list' else 'obj_restriction', object_key, dict(payload, expected_version=version(row)))]
    if kind == 'signature':
        row = ObjectSignature.objects.filter(organization=org, object_key=object_key, option=data['option']).first()
        return [('obj_signature', object_key, dict(payload, expected_version=version(row)))]
    if kind == 'transition':
        action = key.split('.', 1)[1]
        row = MetaStatusTransition.objects.filter(organization=org, object__key=object_key, action=action).first()
        if not row and 'to_value' not in data: s.fail('NOT_FOUND', f'상태 전이 {key}가 이 버전에 없습니다.', 404)
        payload = {k: v for k, v in payload.items() if not (k == 'condition' and v is None)}
        return [('meta_transition', key.replace('.', ':', 1), dict(payload, expected_version=version(row)))]
    if kind == 'app':
        row = MetaApp.objects.filter(organization=org, code=key).first()
        if row and row.kind == 'SYSTEM': payload.pop('object', None)
        return [('meta_app', key, dict(payload, expected_version=version(row)))]
    if kind == 'start_center':
        from .models import StartCenter
        row = StartCenter.objects.filter(organization=org, code=key).first()
        payload['roles'] = _resolve_roles(actor, payload.get('roles'))
        payload['actions'] = [dict(a, roles=_resolve_roles(actor, a['roles'])) if isinstance(a, dict) and a.get('roles') else a for a in payload.get('actions') or []]
        if row: return [('sc_update', str(row.id), dict(payload, expected_version=row.row_version))]
        return [('sc_create', None, dict(payload, code=key))]
    if kind == 'menu_layout':
        from .menu_layout import saved
        return [('nav_save', key, dict(payload, expected_version=version(saved(org, key))))]
    if kind == 'property':
        from .metadata import LAUNCH
        if key in LAUNCH:
            from .launch_checks import refuse_locked
            refuse_locked(org, LAUNCH[key])
        if key in ENVIRONMENT_PROPERTIES: s.fail('ENVIRONMENT_PROPERTY', f'{key}은(는) 환경마다 따로 정하는 속성이라 패키지로 바꿀 수 없습니다.', 422)
        row = SystemProperty.objects.filter(organization=org, key=key).first()
        return [('meta_property', key, dict(value=data['value'], expected_version=version(row)))]
    s.fail('INVALID_PACKAGE', f'지원하지 않는 구성 요소 유형입니다: {kind}', 422)


def _apply_process(actor, key, data, reason, reviewer, request_id):
    """Save the imported graph as the draft, then publish it as a new version reviewed by the package reviewer."""
    from .models import ProcessDefinition
    from . import process_engine as engine
    if not isinstance(data.get('graph'), dict) or data.get('kind') not in ('WORKFLOW', 'APPROVAL', 'SCREEN'):
        s.fail('INVALID_PACKAGE', f'{key}: 정의 유형과 그래프를 확인하십시오.', 422)
    graph = _resolve_graph(actor, data['graph'])
    row = ProcessDefinition.objects.filter(organization=actor.organization, code=key).first()
    if row and row.kind != data['kind']: s.fail('IMMUTABLE_CODE', f'{key}: 대상 조직의 정의 유형이 다릅니다.', 409)
    _run(actor, 'flow_save', str(row.id) if row else None,
         dict(kind=data['kind'], code=key, name=data['name'], graph=graph, active=data['active'], expected_version=row.row_version if row else 0), request_id, reason)
    row = ProcessDefinition.objects.get(organization=actor.organization, code=key)
    if row.validation_errors: s.fail('INVALID_GRAPH', f'{key}: ' + '; '.join(row.validation_errors), 422)
    checked = engine.validate(actor, row.kind, row.draft)
    engine.publish_version(actor, row, checked, engine.digest(checked), reviewer, reason, request_id, source='PACKAGE')


def definition_version(actor, ref):
    """The published version a '@process:<CODE>' (optionally '#<version>') reference means in the importing organization."""
    from .models import ProcessDefinition
    if not isinstance(ref, str) or not ref.startswith('@process:'): s.fail('INVALID_PACKAGE', '연결할 정의 코드가 필요합니다.', 422)
    code, _, pinned = ref[9:].partition('#')
    definition = ProcessDefinition.objects.filter(organization=actor.organization, code=code, published__isnull=False).first()
    if not definition: s.fail('PACKAGE_REFERENCE', f'게시된 정의 @process:{code}이(가) 없습니다.', 422)
    version = definition.versions.filter(version=int(pinned)).first() if pinned.isdigit() else definition.published
    if not version: s.fail('PACKAGE_REFERENCE', f'{ref} 버전이 대상 조직에 없습니다.', 422)
    return version


def _apply_binding(actor, kind, key, data, reason, request_id):
    from .models import ObjectScreen, ObjectProcessBinding, ProcessBinding
    version = definition_version(actor, data.get('process'))
    model = {'object_screen': ObjectScreen, 'object_workflow': ObjectProcessBinding, 'process_binding': ProcessBinding}[kind]
    row = model.objects.filter(organization=actor.organization, **({'menu_key': key} if kind == 'process_binding' else {'object_key': key})).first()
    payload = dict(version_id=str(version.id), expected_version=row.row_version if row else 0)
    if kind == 'object_workflow': payload.update(auto_start=data.get('auto_start'), active=data.get('active'))
    _run(actor, {'object_screen': 'obj_screen', 'object_workflow': 'obj_workflow', 'process_binding': 'flow_bind'}[kind], key, payload, request_id, reason)


def manifest_digest(manifest):
    import hashlib
    said = manifest.get('components')
    if manifest.get('exceptions'): said = dict(components=said, exceptions=manifest['exceptions'])
    return hashlib.sha256(json.dumps(said, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode()).hexdigest()


def _run(actor, operation, target, payload, request_id, reason):
    from .models import CommonCodeGroup, EntityDefinition
    if operation == 'code_items':  # target is the group code; the group may have been created by the previous step
        group = CommonCodeGroup.objects.get(organization=actor.organization, code=target)
        target, payload = str(group.id), dict(payload, expected_version=group.row_version)
    if operation == 'entity_publish':
        target = str(EntityDefinition.objects.get(organization=actor.organization, code=target).id)
        payload = dict(expected_version=EntityDefinition.objects.get(id=target).row_version)
    if operation not in NO_REASON: payload = dict(payload, reason=reason)
    s.authorize_command(actor, operation, target)
    result, _ = s.mutate(actor, operation, payload, request_id, target, None)
    if operation.startswith('manage_'):  # later components are checked against the roles and groups as they are now
        from .access_cache import clear
        clear()
    return result


def _apply_component(actor, item, reason, reviewer):
    kind, key, data = item['kind'], item['key'], item['data']
    try:
        if kind == 'policy':
            from .policies import imported
            imported(actor, key, data['values'], reason, reviewer, uuid.uuid4())
        elif kind == 'process': _apply_process(actor, key, data, reason, reviewer, uuid.uuid4())
        elif kind in PROCESS_KINDS: _apply_binding(actor, kind, key, data, reason, uuid.uuid4())
        elif kind in business.KINDS: business.apply(actor, kind, key, data, lambda op, target, payload: _run(actor, op, target, payload, uuid.uuid4(), reason))
        else:
            for operation, target, payload in _step(actor, kind, key, data, item.get('object_key') or ''):
                _run(actor, operation, target, payload, uuid.uuid4(), reason)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:  # a hand-edited package; CalendarError is a ValueError
        s.fail('INVALID_PACKAGE', f'구성 요소 내용이 올바르지 않습니다: {exc}'[:300], 422)


def validate_manifest(manifest):
    if not isinstance(manifest, dict) or manifest.get('format') != FORMAT or manifest.get('version') != FORMAT_VERSION:
        s.fail('INVALID_PACKAGE', f'{FORMAT} 형식 버전 {FORMAT_VERSION}의 패키지가 필요합니다.', 422)
    items = manifest.get('components')
    if not isinstance(items, list) or len(items) > MAX_COMPONENTS: s.fail('INVALID_PACKAGE', f'구성 요소는 {MAX_COMPONENTS}개 이하의 목록입니다.', 422)
    for item in items:
        if not isinstance(item, dict) or item.get('kind') not in ORDER or not isinstance(item.get('key'), str) or not isinstance(item.get('data'), dict):
            s.fail('INVALID_PACKAGE', '구성 요소 형식(kind, key, data)을 확인하십시오.', 422)
    from .exception_transfer import validate
    validate(manifest)
    return sorted(items, key=lambda i: ORDER.index(i['kind']))


def apply(actor, data, request_id, review_digest=None, approver=None):
    """Import a manifest (command pkg_import). Returns per-component results; nothing is kept on dry_run or any failure.

    review_digest: a standard package install (K4) is reviewed as the shipped package version, whose digest
    differs from the subset of components the install applies.
    approver: the person who approved the release this import applies (ADR-067); the approval is the independent review."""
    s.check_fields(data, ['manifest', 'dry_run', 'reason'], ['manifest', 'reason'])
    reason = s.text(data, 'reason', 500)
    from .access_cache import clear as clear_access
    dry_run = data.get('dry_run', False)
    if type(dry_run) is not bool: s.fail('INVALID_INPUT', '검증만 실행 여부를 확인하십시오.')
    items = validate_manifest(data['manifest'])
    digest = manifest_digest(data['manifest'])
    current = _current(actor.organization)
    stale = _stale_conditions(items, current)
    changed_processes = _stale_processes(items, current)
    results, pending = [None] * len(items), []
    with transaction.atomic():
        for index, item in enumerate(items):
            kind, key = item['kind'], item['key']
            # A consumer stores a snapshot of each referenced library condition, so it is re-saved whenever
            # the package changes one of those conditions, even if its own definition is the same.
            # Bindings and consumers name a definition by code: when the package republishes it, they are
            # re-applied so they point at the new version.
            if _process_refs(item['data']) & changed_processes - {key if kind == 'process' else None}:
                pending.append(index); continue
            if kind == 'process' and key in changed_processes: pending.append(index); continue
            if current.get((kind, key)) == item['data'] and not (_refs(item['data']) & stale):
                results[index] = dict(kind=kind, key=key, status='UNCHANGED')
            else:
                pending.append(index)
        pending = _dependencies_first(items, pending)
        # Publishing a workflow, approval or screen definition needs an independent review: here, a package
        # review of this exact manifest by another person (ADR-016). A dry run validates without one.
        review, brought = None, bool(data['manifest'].get('exceptions'))
        if not approver and (brought or any(_reviewed(items[i]) for i in pending)):
            from .models import PackageReview
            review = PackageReview.objects.filter(organization=actor.organization, digest=review_digest or digest, consumed_at__isnull=True).exclude(reviewer=actor).select_related('reviewer__user').order_by('-created_at').first()
            if review and not _can_review(review.reviewer): review = None
            if not review and not dry_run:
                s.fail('PACKAGE_REVIEW_REQUIRED', '워크플로·화면 정의와 승인이 필요한 정책 값을 적용하려면 다른 검토자가 이 패키지를 먼저 검토해야 합니다.', 409)
        reviewer = approver or (review.reviewer if review else actor)
        from .exception_transfer import bring
        bring(actor, data['manifest'], items, request_id or uuid.uuid4())
        from .standard_checks import differences_now, refuse_new
        standing = None if review_digest else differences_now(actor.organization, 'PACKAGE')  # a standard package brings the standard itself
        # Components may depend on others of the same kind (a GROUP action on its members, an entity
        # reference, a library condition used by another): retry failed ones while each pass makes progress.
        errors = {}
        while pending:
            retry = []
            for index in pending:
                item = items[index]
                kind, key = item['kind'], item['key']
                try:
                    with transaction.atomic(): _apply_component(actor, item, reason, reviewer)
                    results[index] = dict(kind=kind, key=key, status='UPDATED' if (kind, key) in current else 'CREATED')
                except s.BusinessError as exc:
                    if kind in business.KINDS: clear_access()  # what the failed component changed is rolled back
                    errors[index] = exc; retry.append(index)
            if len(retry) == len(pending): break
            pending = retry
        if standing is not None and not pending: refuse_new(actor.organization, 'PACKAGE', standing)
        failed = 0
        for index in pending:
            if results[index] is None:
                failed += 1
                item, exc = items[index], errors[index]
                results[index] = dict(kind=item['kind'], key=item['key'], status='FAILED', code=exc.code, message=exc.message)
        counts = {status: sum(1 for r in results if r['status'] == status) for status in ('CREATED', 'UPDATED', 'UNCHANGED', 'FAILED')}
        applied = not dry_run and not failed
        if applied:
            org = actor.organization
            if review: review.consumed_at = timezone.now(); review.save(update_fields=['consumed_at'])
            s.record(actor, org, 'PACKAGE_IMPORTED', request_id, after=dict(packages=data['manifest'].get('packages'), counts=counts, reason=reason,
                                                                         digest=digest, review=str(review.id) if review else None, approver=str(approver.id) if approver else None))
        else:
            transaction.set_rollback(True)
    if not applied: clear_access()
    needs_review = brought or any(_reviewed(items[i]) and results[i]['status'] != 'UNCHANGED' for i in range(len(items)))
    return dict(applied=applied, dry_run=dry_run, counts=counts, results=results, digest=digest,
                review_required=needs_review, reviewed=bool(review or approver)), 200


def _can_review(person):
    from .permissions import allowed
    return person.active and person.user.is_active and allowed(person, 'workflow.review')


def review(actor, data, request_id):
    """Independent review of a manifest (command pkg_review); the import of that exact manifest may then publish definitions."""
    from .models import PackageReview
    s.check_fields(data, ['manifest', 'reason'], ['manifest', 'reason'])
    validate_manifest(data['manifest'])
    digest = manifest_digest(data['manifest'])
    row = PackageReview.objects.create(organization=actor.organization, digest=digest, reviewer=actor, reason=s.text(data, 'reason', 500))
    s.record(actor, row, 'PACKAGE_REVIEWED', request_id, after=dict(digest=digest, components=len(data['manifest']['components']), reason=row.reason))
    return dict(id=str(row.id), digest=digest), 201


def authorize(actor, operation, target):
    from .permissions import require
    if operation.startswith('pkg_release_'):
        from .package_releases import authorize as authorize_release
        authorize_release(actor, operation, target); return
    if operation not in ('pkg_import', 'pkg_review', 'pkg_std_install', 'pkg_std_review'): s.fail('INVALID_OPERATION', '지원하지 않는 패키지 작업입니다.')
    require(actor, 'workflow.review' if operation in ('pkg_review', 'pkg_std_review') else 'config.manage')


@tenancy.everything()
def mutate(actor, operation, data, request_id, target):
    if operation == 'pkg_std_install':
        from .standard_packages import install
        return install(actor, data, request_id)
    if operation == 'pkg_std_review':
        from .standard_packages import review as review_standard
        return review_standard(actor, data, request_id)
    if operation.startswith('pkg_release_'):
        from .package_releases import mutate as mutate_release
        return mutate_release(actor, operation, data, request_id, target)
    if operation == 'pkg_review': return review(actor, data, request_id)
    from .metadata import prop
    if data.get('dry_run') is not True and prop(actor.organization, 'package.approval_required'):
        s.fail('PACKAGE_APPROVAL_REQUIRED', '이 환경은 승인된 이관 요청으로만 구성을 바꿉니다. 구성 패키지 화면에서 이관 요청을 만들어 비교·승인 후 적용하십시오.', 409)
    return apply(actor, data, request_id)


def dumps(manifest):
    return json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=False)
