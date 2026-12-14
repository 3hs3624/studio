"""Generated screens for SYSTEM applications (Application Designer runtime, ADR-017).

Maximo has no hand-coded business screens: every application is a presentation definition over the
catalog. Studio's fixed list/detail pages are replaced the same way. A SYSTEM application keeps its
business rules in the existing business functions and commands; this module only lays them out:

- Values come from the business serializer of the object (so its visibility rules still decide what a
  reader sees) plus catalog extension attributes, redacted by data restrictions (engine P4).
- The list columns and the detail sections are the application definition (MetaApp.list_columns /
  sections), editable in the Application Designer; a section is either attributes or a related table
  ("related": key) registered below.
- Actions are signature-option dialogs that post to the object's business API, so every invariant,
  permission, history and audit rule of the command applies. Which dialogs show comes from the business
  serializer's allowed actions.

SCREENS registers, per object, how to query, read, and act. Adding an object here and pointing its
routes at the views in metadata_views moves it to generated screens; the fixed template is then removed.
"""
from django.db.models import Q

from . import services as s

PAGE_LIMIT = 25


# ---- display ----

def status_labels(organization, key):
    from .models import MetaAttribute, MetaDomainValue
    attr = MetaAttribute.objects.filter(organization=organization, object__key=key, key='status', domain__isnull=False).first()
    if not attr: return {}
    rows = list(MetaDomainValue.objects.filter(domain_id=attr.domain_id, active=True))
    return {v.internal_value: v.label for v in rows} | {v.value: v.label for v in rows}


def display(value, kind='text', labels=None):
    """Human text for a serialized business value (person dicts, statuses, booleans, timestamps)."""
    if value is None or value == '': return None
    if isinstance(value, dict): return value.get('display_name') or value.get('name') or value.get('code') or value.get('id')
    if kind == 'status' and labels: return labels.get(value, value)
    if isinstance(value, bool): return '예' if value else '아니오'
    if isinstance(value, list): return ', '.join(str(display(v)) for v in value)
    return value


# ---- per-object registry ----

def _asset_tabs():
    from . import assets
    from .models import StockAsset, AssetContractLink

    def history(p, obj, params):
        rows = s.page(p, assets.history_query(p, obj.id), params, lambda h: assets.history_data(h, p), 'asset_history:' + str(obj.id))
        from .templatetags.desk_tags import asset_label
        items = []
        for h in rows['items']:
            after = h.get('after') or {}
            detail = ' · '.join(str(x) for x in [asset_label(after.get('status')) if after.get('status') else None, after.get('location'),
                                                   display(after.get('custodian'))] if x)
            items.append(dict(title=asset_label(h['kind']), at=h['created_at'], actor=display(h.get('actor')), text=h.get('reason') or '', detail=detail,
                              link=dict(url=f"/portal/requests/{h['request']['id']}", label='관련 서비스 요청 →') if h.get('request') else None))
        return dict(kind='timeline', items=items, next_cursor=rows.get('next_cursor'), empty='조회 가능한 이력이 없습니다.')

    def stock(p, obj, params):
        row = StockAsset.objects.filter(asset=obj).select_related('stockroom', 'item').first()
        if not row or not assets.full_reader(p): return None
        return dict(kind='pairs', pairs=[('재고 품목', row.item.name), ('현재 보관 창고', row.stockroom.name if row.stockroom else '창고 외부')],
                    note='창고 간 이동은 재고 화면에서 처리합니다. 지급·반납·폐기는 재고 관리자 권한도 필요합니다.')

    def contracts(p, obj, params):
        if not assets.full_reader(p): return None
        links = AssetContractLink.objects.filter(asset=obj).select_related('contract__supplier')
        if not links: return None
        return dict(kind='table', columns=['계약', '공급사', '기간'],
                    rows=[[f'{l.contract.code} · {l.contract.name}', l.contract.supplier.name,
                           f"{l.contract.starts_on:%Y-%m-%d} ~ {l.contract.ends_on:%Y-%m-%d}"] for l in links])

    def cost(p, obj, params):
        if 'PROCUREMENT_MANAGER' not in s.roles(p): return None
        from .lifecycle import asset_cost
        c = asset_cost(obj)
        if not c: return None
        return dict(kind='pairs', pairs=[('발주', f"{c['order']} · {c['supplier']}"), ('단가', f"{c['currency']} {c['unit_price']}"), ('입고일', (c['received_at'] or '')[:10])])

    return {'stock': ('창고 연동', stock), 'contracts': ('관련 계약', contracts), 'history': ('자산 이력', history), 'cost': ('취득 원가', cost)}


def _asset_choices(p, obj):
    from .asset_views import candidates
    from .models import Person, Stockroom
    people = Person.objects.filter(organization=p.organization, active=True, user__is_active=True).order_by('profile__full_name')
    return {
        'people': [dict(value=str(x.id), label=x.display_name) for x in people],
        'requests': [dict(value=str(t.id), label=f'{t.title} · {t.requested_by.display_name}', extra={'expected_request_version': t.row_version}) for t in candidates(p)],
        'stockrooms': [dict(value=str(r.id), label=r.name) for r in Stockroom.objects.filter(organization=p.organization)],
    }


def _asset():
    from . import assets
    from .models import ASSET_STATUSES
    reason = dict(key='reason', label='처리 사유', type='textarea', required=True)
    location = dict(key='location', label='처리 후 위치', type='text', default='location', required=True)
    request = dict(key='service_request_id', label='서비스 요청 연결 · 선택', type='select', choices='requests', null_empty=True,
                   help='처리 중인 요청과 수령자가 일치해야 합니다.')
    return dict(
        object='ASSET', base='/assets', eyebrow='IT ASSET MANAGEMENT', title='IT 자산', description='자산 현황과 지급·반납 이력을 확인하십시오.',
        list_title='자산 목록', empty='표시할 자산이 없습니다.', page_scope='Asset',
        query=assets.query, serialize=lambda o, p: assets.data(o, p), get=lambda p, ident: assets.get_asset(p, ident),
        search=lambda q: Q(name__icontains=q) | Q(asset_no__icontains=q), search_label='자산번호 · 이름',
        filter=dict(param='status', label='자산 상태', values=ASSET_STATUSES, field='status', error='자산 상태를 확인하십시오.'),
        list_columns=['name', 'status', 'model', 'location', 'custodian'], link_sub='asset_no', empty_values={'custodian': '미지급'},
        heading=dict(eyebrow='asset_no', title='name', subtitle='model', subtitle_empty='모델 미등록', badge='status'),
        sections=[dict(title='자산 정보', attributes=['asset_no', 'model', 'location', 'manufacturer', 'serial_number', 'custodian']),
                  dict(title='창고 연동', related='stock'), dict(title='관련 계약', related='contracts'),
                  dict(title='자산 이력', related='history'), dict(title='취득 원가', related='cost')],
        notices={'UNVERIFIED': ('보유 상태 확인이 필요합니다.', '기존 조회 자료에서 가져온 자산입니다. 자산 관리자가 실제 보관 상태를 확인한 뒤 입고 확인을 진행하십시오.')},
        tabs=_asset_tabs, choices=_asset_choices,
        actions=dict(url='/api/v1/assets/{id}/actions', field='action', allowed='allowed_actions', label='자산 처리',
                     note='지급 중인 자산은 반납 후 다시 지급할 수 있습니다. 폐기 처리는 보관 중인 자산에만 가능합니다.',
                     inputs={'VERIFY': [location, reason],
                             'ISSUE': [dict(key='person_id', label='수령자', type='select', choices='people', required=True), location, request, reason],
                             'RETURN': [location, request, dict(key='stockroom_id', label='반납 창고', type='select', choices='stockrooms', required=True, when='warehouse_managed'), reason],
                             'MOVE': [location, reason], 'RETIRE': [reason]}),
        edit=dict(when='can_update', method='PUT', url='/api/v1/assets/{id}', title='기본 정보 수정', button='정보 수정',
                  fields=[dict(key='name', label='자산 이름', type='text', required=True), dict(key='model', label='모델', type='text'),
                          dict(key='manufacturer', label='제조사', type='text', readonly_when=('status', 'IN_USE')),
                          dict(key='serial_number', label='일련번호', type='text', readonly_when=('status', 'IN_USE')),
                          dict(key='reason', label='수정 사유', type='textarea', required=True, value=''),
                          dict(key='portal_visible', label='기본 자산 정보 공개', type='checkbox')]),
        create=dict(allowed=assets.manager, url='/api/v1/assets', title='자산 등록', eyebrow='ASSET REGISTRATION', button='자산 등록', link='+ 자산 등록',
                    description='등록한 자산은 보관 상태로 시작하며 등록 이력이 남습니다.',
                    fields=[dict(key='asset_no', label='자산번호', type='text', required=True), dict(key='name', label='자산 이름', type='text', required=True),
                            dict(key='manufacturer', label='제조사', type='text'), dict(key='model', label='모델', type='text'),
                            dict(key='serial_number', label='일련번호', type='text'), dict(key='location', label='보관 위치', type='text', required=True),
                            dict(key='reason', label='등록 사유', type='textarea', required=True),
                            dict(key='portal_visible', label='조직 직원에게 기본 자산 정보 공개', type='checkbox',
                                 help='공개해도 다른 직원의 사용자 정보와 지급 이력은 표시하지 않습니다.')]),
    )


SCREENS = {'ASSET': _asset}


def screen(key):
    if key not in SCREENS: s.fail('NOT_FOUND', '생성 화면이 없는 객체입니다.', 404)
    return SCREENS[key]()


def generated(key):
    return key in SCREENS


def related_keys(key):
    return list(screen(key)['tabs']()) if generated(key) else []


# ---- application definition (designer) ----

def app_for(person, key):
    from .metadata import ensure
    from .models import MetaApp
    ensure(person.organization)
    app = MetaApp.objects.filter(organization=person.organization, object__key=key, kind='SYSTEM').select_related('object').first()
    if not app: s.fail('NOT_FOUND', '애플리케이션을 찾을 수 없습니다.', 404)
    from .applications import can_open
    if not can_open(person, app): s.fail('FORBIDDEN', '이 앱을 사용할 권한이 없습니다.', 403)
    return app


def columns_of(app, sc):
    return list(app.list_columns) or list(sc['list_columns'])


def sections_of(app, sc):
    return list(app.sections) or list(sc['sections'])


def labels(person, key):
    from .objects import fields
    return {f['key']: f['label'] for f in fields(person.organization, key)}


# ---- values ----

def values(person, key, obj, sc):
    """Business serializer values plus extension attributes the reader may see."""
    data = sc['serialize'](obj, person)
    from .objects import values as object_values, hidden_keys
    hidden = hidden_keys(person, key, obj)
    try: ext = object_values(person.organization, key, obj)
    except s.BusinessError: ext = {}
    from .objects import fields
    base = {f['key'] for f in fields(person.organization, key) if f.get('base')}
    shown = {k: v for k, v in ext.items() if k not in base and k not in hidden}
    for k in hidden: data.pop(k, None)
    return data, shown


def cell(data, ext, key, kinds, status, empty=None):
    if key in data: return display(data[key], 'status' if key == 'status' else kinds.get(key, 'text'), status) or (empty or {}).get(key)
    return display(ext.get(key), kinds.get(key, 'text'))


# ---- pages ----

def list_page(person, key, params):
    sc = screen(key)
    app = app_for(person, key)
    qs = sc['query'](person)
    flt = sc.get('filter')
    selected = params.get(flt['param'], '') if flt else ''
    if selected:
        if selected not in flt['values']: s.fail('INVALID_STATUS', flt['error'], 400)
        qs = qs.filter(**{flt['field']: selected})
    q = params.get('q', '')[:200]
    if q: qs = qs.filter(sc['search'](q))
    from .objects import fields
    meta = {f['key']: f for f in fields(person.organization, key)}
    names = labels(person, key)
    status = status_labels(person.organization, key)
    cols = [k for k in columns_of(app, sc) if k in meta]
    kinds = {k: meta[k]['type'] for k in meta}

    def row(obj):
        data, ext = values(person, key, obj, sc)
        return dict(id=str(obj.id), url=f"{sc['base']}/{obj.id}", sub=data.get(sc.get('link_sub')) if sc.get('link_sub') else None,
                    status=data.get('status'), cells=[dict(key=k, value=cell(data, ext, k, kinds, status)) for k in cols])
    result = s.page(person, qs, params, row, sc['page_scope'])
    filters = [dict(value=v, label=status.get(v, v)) for v in flt['values']] if flt else []
    return dict(sc=sc, app=app, columns=[dict(key=k, label=names.get(k, k)) for k in cols], items=result['items'],
                next_cursor=result.get('next_cursor'), total=qs.count(), q=q, selected=selected, filters=filters,
                can_create=bool(sc.get('create') and sc['create']['allowed'](person)))


def _field_value(field, data):
    if 'value' in field: return field['value']
    return data.get(field['key'])


def _form_fields(fields, data):
    out = []
    for f in fields:
        item = dict(f, value=_field_value(f, data) if data is not None else None)
        if f.get('readonly_when') and data is not None: item['readonly'] = data.get(f['readonly_when'][0]) == f['readonly_when'][1]
        out.append(item)
    return out


def detail_page(person, key, ident, params):
    sc = screen(key)
    app = app_for(person, key)
    obj = sc['get'](person, ident)
    data, ext = values(person, key, obj, sc)
    from .objects import fields
    meta = {f['key']: f for f in fields(person.organization, key)}
    kinds = {k: meta[k]['type'] for k in meta}
    names = labels(person, key)
    status = status_labels(person.organization, key)
    head = sc['heading']
    tabs = sc['tabs']()
    sections = []
    for section in sections_of(app, sc):
        if section.get('related'):
            if section['related'] not in tabs: continue
            title, provider = tabs[section['related']]
            content = provider(person, obj, params)
            if content: sections.append(dict(title=section.get('title') or title, related=content))
        else:
            # values the business serializer left out (not visible to this reader) are not shown at all
            pairs = [(names.get(k, k), cell(data, ext, k, kinds, status, sc.get('empty_values')) or '—') for k in section['attributes'] if k in data or k in ext]
            if pairs: sections.append(dict(title=section['title'], pairs=pairs))
    actions = []
    spec = sc.get('actions')
    if spec:
        choices = None
        from .statemachine import TRANSITIONS
        from .templatetags.desk_tags import asset_label
        for action in data.get(spec['allowed']) or []:
            inputs = [f for f in spec['inputs'].get(action, []) if not f.get('when') or data.get(f['when'])]
            if any(f.get('choices') for f in inputs) and choices is None: choices = sc['choices'](person, obj)
            rendered = []
            for f in inputs:
                item = dict(f, value=data.get(f['default']) if f.get('default') else None)
                if f.get('choices'): item['options'] = choices[f['choices']]
                rendered.append(item)
            label = (TRANSITIONS.get(key, {}).get(action) or (None, None, None))[2] or asset_label(action)
            actions.append(dict(action=action, label=label, inputs=rendered))
    edit = None
    if sc.get('edit') and data.get(sc['edit']['when']):
        from .objects import hidden_keys
        hidden = hidden_keys(person, key, obj)  # a hidden value is neither shown nor sent back (the command keeps it)
        edit = dict(sc['edit'], fields=_form_fields([f for f in sc['edit']['fields'] if f['key'] not in hidden], data), url=sc['edit']['url'].format(id=obj.id))
    from .objects import panel
    notice = (sc.get('notices') or {}).get(data.get('status'))
    return dict(sc=sc, app=app, item=data, obj=obj, version=data.get('version', getattr(obj, 'row_version', 0)),
                heading=dict(eyebrow=display(data.get(head['eyebrow'])), title=display(data.get(head['title'])),
                             subtitle=display(data.get(head['subtitle'])) or head.get('subtitle_empty'),
                             badge=data.get(head['badge']), badge_label=status.get(data.get(head['badge']), data.get(head['badge']))),
                notice=notice, sections=sections, actions=actions,
                action_spec=dict(spec, url=spec['url'].format(id=obj.id)) if spec else None, edit=edit,
                object_panel=panel(person, key, obj))


def create_page(person, key):
    sc = screen(key)
    app = app_for(person, key)
    create = sc.get('create')
    if not create or not create['allowed'](person): s.fail('FORBIDDEN', '등록 권한이 없습니다.', 403)
    return dict(sc=sc, app=app, create=dict(create, fields=_form_fields(create['fields'], None)))
