"""Application Designer and application runtime (engine phase P3, ADR-013).

An application is metadata over a catalog object (MetaApp):

- SYSTEM apps are registered for the ten system objects and open their native screens (their screens are
  still code; the catalog records them so that menus, packages and security see one list of apps).
- CUSTOM apps are generated for custom objects (published entities). Their list columns and detail
  sections are metadata; /apps/<code> renders list, detail, create and edit screens from it.

Access: an app with roles is open to holders of one of them; an app without roles needs entity.read
(view) or entity.write (create/edit). Row restrictions of the 'entities' data scope still apply.
Holding a role of an app also allows the object's screen actions, workflow start and value changes (K2, ADR-044).
"""
import json
import math
import re

from django.db.models import Q

from . import services as s
from .models import MetaApp, MetaAttribute, MetaObject, EntityDefinition

CODE = re.compile(r'[A-Z][A-Z0-9_]{0,39}')
PAGE_SIZE = 25
MAX_COLUMNS = 12
MAX_SECTIONS = 50  # a guard against runaway definitions, well above every screen the product ships (ADR-068)

# system object -> native list screen
SYSTEM_APPS = {
    'INCIDENT': '/work/incidents', 'SERVICE_REQUEST': '/work/requests', 'ASSET': '/assets', 'CI': '/cis',
    'PURCHASE_REQUISITION': '/procurement/requisitions', 'PURCHASE_ORDER': '/procurement/orders', 'CONTRACT': '/contracts',
    'PROBLEM': '/work/problems', 'CHANGE': '/work/changes', 'RELEASE': '/work/releases', 'WORK_ORDER': '/work/change-tasks', 'KNOWLEDGE': '/knowledge',
    'SLA_CONTRACT': '/slm/contracts', 'SLA_EVALUATION': '/slm/evaluations', 'FEEDBACK': '/feedback',
}


# ---- catalog registration ----

def sync(organization, counts):
    """Register SYSTEM apps (called from metadata.sync). Operator settings (title, menu, roles, active) are kept."""
    changed = 0
    for obj in MetaObject.objects.filter(organization=organization, kind='SYSTEM', key__in=SYSTEM_APPS):
        app = MetaApp.objects.filter(organization=organization, code=obj.key).first()
        if app is None:
            MetaApp.objects.create(organization=organization, code=obj.key, title=obj.label, object=obj, kind='SYSTEM', url=SYSTEM_APPS[obj.key])
            changed += 1
        elif (app.object_id, app.kind, app.url) != (obj.id, 'SYSTEM', SYSTEM_APPS[obj.key]):
            app.object, app.kind, app.url = obj, 'SYSTEM', SYSTEM_APPS[obj.key]
            app.row_version += 1; app.save(); changed += 1
    counts['apps'] = changed


# ---- designer ----

def attributes(app):
    return list(MetaAttribute.objects.filter(object=app.object, active=True).order_by('position', 'key'))


def default_layout(obj):
    keys = [a.key for a in MetaAttribute.objects.filter(object=obj, active=True).order_by('position', 'key')]
    return keys[:6], [dict(title='기본 정보', attributes=keys)]


def _layout(obj, columns, sections, related=(), actor=None, extra=((), ())):
    """extra: (list columns, detail attributes) the generated screen provides beside the catalog (app_runtime.screen_fields)."""
    keys = {a.key for a in MetaAttribute.objects.filter(object=obj, active=True)}
    if not isinstance(columns, list) or len(columns) > MAX_COLUMNS or any(c not in keys and c not in extra[0] for c in columns) or len(set(columns)) != len(columns):
        s.fail('INVALID_APP', f'목록 컬럼은 객체의 사용 중인 속성 {MAX_COLUMNS}개 이하로 선택하십시오.')
    if not isinstance(sections, list) or len(sections) > MAX_SECTIONS:
        s.fail('INVALID_APP', f'상세 섹션은 {MAX_SECTIONS}개 이하입니다.')
    from .block_layout import section_width
    result, used, used_relations = [], set(), set()
    for section in sections:
        if not isinstance(section, dict) or set(section) - {'title', 'attributes', 'related', 'relationship', 'columns', 'condition', 'width'}: s.fail('INVALID_APP', '상세 섹션 형식을 확인하십시오.')
        title, items = section.get('title'), section.get('attributes')
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 100: s.fail('INVALID_APP', '섹션 제목은 1~100자입니다.')
        width = section_width(section)
        section = {k: v for k, v in section.items() if k != 'width'}
        if 'relationship' in section:  # a related table defined by an object relationship (R5, ADR-058)
            if actor is None or obj.kind != 'SYSTEM': s.fail('INVALID_APP', '관계 표는 생성 화면을 쓰는 시스템 앱에 배치합니다.')
            from .relation_tables import validate as relation_section
            result.append({**relation_section(actor, obj.key, section, used_relations), **width}); used_relations.add(section['relationship']); continue
        if 'related' in section:  # a related table of a generated SYSTEM screen (ADR-017)
            if 'attributes' in section or section['related'] not in related or section['related'] in used:
                s.fail('INVALID_APP', '관련 표는 이 앱에서 제공하는 항목을 한 번씩만 배치합니다.')
            used.add(section['related']); result.append(dict(title=title.strip(), related=section['related'], **width)); continue
        if not isinstance(items, list) or any(k not in keys and k not in extra[1] for k in items) or used & set(items) or len(set(items)) != len(items):
            s.fail('INVALID_APP', '섹션 속성은 객체의 사용 중인 속성이며 한 번씩만 배치합니다.')
        used |= set(items)
        result.append(dict(title=title.strip(), attributes=items, **width))
    return columns, result


def save(actor, code, data, request_id):
    """Create (expected_version 0) or update an application."""
    from .object_security import _roles
    s.check_fields(data, ['object', 'title', 'description', 'list_columns', 'sections', 'dialogs', 'layout', 'roles', 'menu', 'active', 'expected_version', 'reason'],
                   ['title', 'expected_version', 'reason'])
    if not isinstance(code, str) or not CODE.fullmatch(code): s.fail('INVALID_APP', '앱 코드는 영문 대문자로 시작하는 대문자·숫자·밑줄 40자 이내입니다.')
    org = actor.organization
    from .metadata import ensure
    ensure(org)
    app = MetaApp.objects.select_for_update().filter(organization=org, code=code).first()
    expected = data.get('expected_version')
    s.current(expected, app, '다른 사용자가 먼저 변경했습니다. 다시 확인하십시오.')
    reason = s.text(data, 'reason', 500)
    before = data_of(app) if app else {}
    if app is None:
        obj = MetaObject.objects.filter(organization=org, key=data.get('object'), active=True).first()
        if not obj or obj.kind != 'CUSTOM': s.fail('INVALID_APP', '앱은 사용 중인 사용자 객체(게시된 엔티티)에 만듭니다.')
        columns, sections = default_layout(obj)
        app = MetaApp(organization=org, code=code, object=obj, kind='CUSTOM', list_columns=columns, sections=sections, row_version=0)
    elif 'object' in data and data['object'] != app.object.key:
        s.fail('INVALID_APP', '앱의 객체는 바꿀 수 없습니다.')
    app.title = s.text(data, 'title', 200)
    if 'description' in data: app.description = s.text(data, 'description', 500, required=False) or ''
    if app.kind == 'CUSTOM' and ('list_columns' in data or 'sections' in data):
        app.list_columns, app.sections = _layout(app.object, data.get('list_columns', app.list_columns), data.get('sections', app.sections))
    elif app.kind == 'SYSTEM' and ('list_columns' in data or 'sections' in data):
        from .app_runtime import generated, related_keys, screen_fields
        if not generated(app.object.key): s.fail('INVALID_APP', '이 시스템 앱은 제품이 정한 화면을 쓰므로 목록 열과 섹션을 바꿀 수 없습니다.')
        # empty lists restore the default presentation of the generated screen
        app.list_columns, app.sections = _layout(app.object, data.get('list_columns', app.list_columns), data.get('sections', app.sections),
                                                 related_keys(app.object.key), actor=actor, extra=screen_fields(app.object.key))
    if 'dialogs' in data:  # R2 (ADR-055): presentation of the processing dialogs of a generated SYSTEM screen
        from .app_runtime import generated
        from .app_dialogs import validate
        if app.kind != 'SYSTEM' or not generated(app.object.key): s.fail('INVALID_APP', '대화상자 정의는 생성 화면을 쓰는 시스템 앱에만 지정합니다.')
        app.dialogs = validate(app.object.key, data['dialogs'])
    if 'layout' in data:  # columns of the record and of its entry forms (ADR-096)
        from .app_runtime import generated
        from .block_layout import validate as valid_layout
        if app.kind == 'SYSTEM' and not generated(app.object.key): s.fail('INVALID_APP', '이 시스템 앱은 제품이 정한 화면을 쓰므로 배치를 바꿀 수 없습니다.')
        app.layout = valid_layout(data['layout'], app.object.key if app.kind == 'SYSTEM' else None, actor.organization)
    if 'roles' in data: app.roles = _roles(actor, data['roles'])
    for flag in ('menu', 'active'):
        if flag in data:
            if type(data[flag]) is not bool: s.fail('INVALID_APP', '메뉴 표시·사용 여부를 확인하십시오.')
            setattr(app, flag, data[flag])
    app.row_version += 1
    app.save()
    s.record(actor, app, 'APPLICATION_SAVED', request_id, before=before, after=dict(data_of(app), reason=reason))
    return data_of(app), 201 if expected == 0 else 200


def only_arranges(organization, code, data):
    """The save changes nothing but where the blocks of a record stand (columns, order, width) and which counts its status screen
    shows. What a form asks for, the columns of an entry form and what a record shows stay as they are."""
    from .block_layout import of
    app = MetaApp.objects.filter(organization=organization, code=code).select_related('object').first()
    if not app or not isinstance(data, dict): return False
    now, stored = data_of(app), app.sections
    if app.kind == 'SYSTEM':
        from .app_runtime import columns_of, generated, screen, sections_of
        if not generated(app.object.key): return False
        sc = screen(app.object.key)
        now['list_columns'], stored = columns_of(app, sc), sections_of(app, sc)  # nothing stored: what the product shows
    layout, sections = data.get('layout', app.layout or {}), data.get('sections', stored)
    if not isinstance(layout, dict) or not isinstance(sections, list) or not all(isinstance(x, dict) for x in sections): return False
    if any((data[k] or now[k]) != now[k] if k == 'list_columns' else data[k] != now[k] for k in ('title', 'description', 'object', 'list_columns', 'dialogs', 'roles', 'menu', 'active') if k in data): return False
    if {**of(app), **layout}.get('form_columns') != of(app)['form_columns']: return False
    def shown(rows): return sorted(json.dumps({k: v for k, v in x.items() if k != 'width'}, sort_keys=True, ensure_ascii=False, default=str) for x in rows)
    return shown(sections) == shown(stored)


def data_of(app):
    return dict(code=app.code, title=app.title, description=app.description, object=app.object.key, kind=app.kind, url=app.url or f'/apps/{app.code}',
                list_columns=app.list_columns, sections=app.sections, dialogs=app.dialogs or {}, layout=app.layout or {}, roles=app.roles, menu=app.menu, active=app.active, version=app.row_version)


def all_apps(organization):
    from .metadata import ensure
    ensure(organization)
    return list(MetaApp.objects.filter(organization=organization).select_related('object').order_by('kind', 'code'))


# ---- runtime ----

def can_open(person, app, write=False):
    if not app.active or not app.object.active: return False
    if app.roles:
        from .object_security import role_keys
        return bool(set(app.roles) & role_keys(person))
    if app.kind == 'SYSTEM': return not write
    from .permissions import allowed
    return allowed(person, 'entity.write' if write else 'entity.read')


def app_grants_write(person, object_key):
    """True when an active custom app on the object lists one of the person's roles (K2, ADR-044)."""
    from .models import MetaApp
    from .object_security import role_keys
    apps = MetaApp.objects.filter(organization=person.organization, object__key=object_key, kind='CUSTOM', active=True, object__active=True)
    keys = None
    for app in apps:
        if not app.roles: continue  # apps without roles follow entity.read / entity.write
        keys = keys if keys is not None else role_keys(person)
        if set(app.roles) & keys: return True
    return False


def visible(person):
    return [a for a in all_apps(person.organization) if a.menu and can_open(person, a)]


def get_app(person, code, write=False):
    from .metadata import ensure
    ensure(person.organization)
    app = MetaApp.objects.filter(organization=person.organization, code=code).select_related('object').first()
    if not app or not app.active or not app.object.active: s.fail('NOT_FOUND', '앱을 찾을 수 없습니다.', 404)
    if not can_open(person, app, write): s.fail('FORBIDDEN', '이 앱을 사용할 권한이 없습니다.', 403)
    return app


def entity_of(app):
    if app.kind != 'CUSTOM': s.fail('INVALID_APP', '시스템 앱은 업무 화면에서 사용합니다.', 409)
    entity = EntityDefinition.objects.filter(organization=app.organization, id=app.object.source).first()
    if not entity: s.fail('NOT_FOUND', '앱의 객체를 찾을 수 없습니다.', 404)
    return entity


def fields(app):
    """Schema fields of the latest published version, in catalog order (key -> field definition)."""
    from .entity_service import latest
    schema = latest(entity_of(app))
    return {f['key']: f for f in (schema.fields if schema else [])}, schema


def _display(field, value):
    if value is None or value == '': return None
    if field and field.get('type') == 'boolean': return '예' if value is True else '아니오' if value is False else value
    if isinstance(value, list): return ', '.join(str(v) for v in value)
    return value


def _search(person, app, entity, query):
    from .objects import spec
    rows = spec(app.object.key)['query'](person)  # data scope and ROW restrictions (engine P4)
    if not query: return rows
    from .physical import qn
    obj = app.object
    texts = [a.column for a in MetaAttribute.objects.filter(object=obj, applied=True, active=True, type__in=['text', 'textarea', 'email', 'phone', 'url', 'choice', 'code'])]
    if obj.table and texts:
        from django.db.models.expressions import RawSQL
        from .physical import _id
        where = ' OR '.join(f'LOWER({qn(c)}) LIKE %s' for c in texts)
        needle = '%' + query.lower().replace('\\', '').replace('%', '').replace('_', '') + '%'
        return rows.filter(pk__in=RawSQL(f'SELECT id FROM {qn(obj.table)} WHERE organization_id = %s AND ({where})', [_id(app.organization_id)] + [needle] * len(texts)))  # nosec B608,B611
    ids = [r.id for r in rows.order_by('-created_at')[:1000] if query.lower() in ' '.join(str(v) for v in r.values.values()).lower()]
    return rows.filter(id__in=ids)


def records(person, app, query='', page=1):
    entity = entity_of(app)
    schema_fields, _ = fields(app)
    labels = {a.key: a.label_override or a.label for a in attributes(app)}
    columns = [dict(key=k, label=labels.get(k, k)) for k in app.list_columns if k in labels]
    rows = _search(person, app, entity, (query or '').strip()[:100])
    total = rows.count()
    pages = max(1, math.ceil(total / PAGE_SIZE))
    page = min(max(1, page), pages)
    items = rows.order_by('-created_at', '-id')[(page - 1) * PAGE_SIZE: page * PAGE_SIZE]
    from .objects import hidden_keys
    def shown(r):
        hidden = hidden_keys(person, app.object.key, r)  # full object context (base attributes included)
        return [None if c['key'] in hidden else _display(schema_fields.get(c['key']), r.values.get(c['key'])) for c in columns]
    return dict(columns=columns, total=total, page=page, pages=pages,
                rows=[dict(id=str(r.id), url=f'/apps/{app.code}/{r.id}', values=shown(r)) for r in items])


def record(person, app, record_id):
    """A visible record with values the reader may not see removed (ROW/HIDDEN restrictions, engine P4)."""
    from .entity_service import record_data
    from .objects import visible, hidden_keys
    entity_of(app)
    row = visible(person, app.object.key, s.identifier(record_id))
    data = record_data(row)
    hidden = hidden_keys(person, app.object.key, row)
    data['values'] = {k: v for k, v in data['values'].items() if k not in hidden}
    return row, data


def restrictions(person, app, row):
    """(hidden, read-only) attribute keys for this reader of this record."""
    from .object_security import restricted_attributes
    return restricted_attributes(person, app.object.key, row) if row is not None else (set(), set())


def layout(app, values=None, hidden=(), locked=(), person=None):
    """Detail sections with field definitions and current values for rendering the generated form."""
    schema_fields, schema = fields(app)
    from .domains import options as domain_choices
    labels = {a.key: a.label_override or a.label for a in attributes(app)}
    values = values or {}
    from .block_layout import form, of
    columns = of(app)['form_columns']
    sections = []
    for section in app.sections:
        items = [dict(key=k, label=labels.get(k, k), type=schema_fields[k].get('type', 'text'), required=bool(schema_fields[k].get('required')),
                      options=schema_fields[k].get('options') or [], value=values.get(k), display=_display(schema_fields[k], values.get(k)),
                      editable=schema_fields[k].get('type') != 'reference' and k not in locked and not schema_fields[k].get('formula'),
                      raw=json.dumps(values[k], ensure_ascii=False) if values.get(k) is not None and schema_fields[k].get('type') in ('json', 'entityset') else '',
                      choices=domain_choices(person, schema_fields[k]) if schema_fields[k].get('domain') else None, formula=bool(schema_fields[k].get('formula')))
                 for k in section['attributes'] if k in schema_fields and k not in hidden]
        if items: sections.append(dict(title=section['title'], items=form(items, columns)))
    return sections, schema


# ---- commands: app_record (create), app_record_update ----

def authorize(person, operation, target):
    if operation == 'app_record': get_app(person, target, write=True)
    elif operation == 'app_record_update': get_app(person, (target or '').partition(':')[0], write=True)
    else: s.fail('INVALID_OPERATION', '지원하지 않는 앱 작업입니다.')


def mutate(person, operation, data, request_id, target):
    from . import entity_service
    if operation == 'app_record':
        app = get_app(person, target, write=True)
        entity = entity_of(app)
        schema = entity_service.latest(entity)
        if schema is None: s.fail('ENTITY_UNPUBLISHED', '엔티티를 먼저 게시하십시오.', 409)
        s.check_fields(data, ['values'], ['values'])
        result, status = entity_service.create_record(person, dict(schema_version_id=str(schema.id), values=data['values']), request_id, entity.id)
        return dict(result, code=f"{app.code}/{result['id']}"), status
    code, _, record_id = target.partition(':')
    app = get_app(person, code, write=True)
    from .objects import visible
    from .object_security import require_signature
    row = visible(person, app.object.key, s.identifier(record_id))
    require_signature(person, app.object.key, 'EDIT_ATTRIBUTES', row)
    hidden, locked = restrictions(person, app, row)
    changes = data.get('values') if isinstance(data, dict) else None
    if isinstance(changes, dict) and any(k in hidden | locked and changes[k] != row.values.get(k) for k in changes):
        s.fail('READ_ONLY_FIELD', '읽기 전용이거나 볼 수 없는 항목은 바꿀 수 없습니다.', 403)
    if isinstance(changes, dict) and hidden:
        data = dict(data, values={k: v for k, v in changes.items() if k not in hidden})
    result, status = entity_service.update_record(person, entity_of(app), record_id, data, request_id)
    row.refresh_from_db()
    hidden = restrictions(person, app, row)[0]  # the response is a read: redact like GET
    return dict(result, values={k: v for k, v in result['values'].items() if k not in hidden}), status
