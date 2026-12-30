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
import json
from django.db.models import Q

from . import app_dialogs, block_layout, clock, contacts, list_view, lookups, people_names, record_history, services as s, stage_fields, tenancy
from .itsm_flow import api_url as itsm_api_url
from .templatetags.desk_tags import figure, money
from .status_detail import options as detail_options, available as detail_available, keys as detail_keys

PAGE_LIMIT = 25


# ---- display ----

def status_labels(organization, key):
    from .models import MetaAttribute, MetaDomainValue
    attr = MetaAttribute.objects.filter(organization=organization, object__key=key, key='status', domain__isnull=False).first()
    if not attr: return {}
    rows = list(MetaDomainValue.objects.filter(domain_id=attr.domain_id, active=True))
    out = {v.internal_value: v.label for v in rows if v.system} | {v.value: v.label for v in rows}
    from .stage_actions import SPEC, profile
    if key in SPEC:  # stages renamed in the workflow (ADR-064) rename the statuses behind them
        from .service_desk import STAGES
        renamed = profile(organization, key)['renamed']
        for code, _, statuses in STAGES[key]:
            if code in renamed: out.update({st: renamed[code] + (' · 배정됨' if st == 'ASSIGNED' else '') for st in statuses if st not in ('PENDING', 'INACTIVE')})
    return out


def display(value, kind='text', labels=None):
    """Human text for a serialized business value (person dicts, statuses, booleans, timestamps)."""
    if value is None or value == '': return None
    if isinstance(value, dict): return value.get('display_name') or value.get('name') or value.get('code') or value.get('id')
    if kind == 'status' and labels: return labels.get(value, value)
    if isinstance(value, bool): return '예' if value else '아니오'
    if isinstance(value, list): return ', '.join(str(display(v)) for v in value)
    return value


# ---- per-object registry ----

HISTORY = '처리 이력'  # one name on every record (ADR-111)


def _asset_tabs():
    from . import assets, resource_rules as rules
    from .cmdb import RELATION_LABELS, reader as cmdb_reader
    from .models import AssetContractLink, CIRelation, ConfigurationItem, StockAsset

    def history(p, obj, params):
        rows = s.page(p, assets.history_query(p, obj.id), params, lambda h: assets.history_data(h, p), 'asset_history:' + str(obj.id))
        from .templatetags.desk_tags import asset_label
        items = []
        for h in rows['items']:
            after = h.get('after') or {}
            detail = ' · '.join(str(x) for x in [asset_label(after.get('status')) if after.get('status') else None, after.get('location'),
                                                   display(after.get('custodian')) or display(after.get('department')), rules.CONDITIONS.get(after.get('condition')),
                                                   after.get('vendor'), f"비용 {after['cost']}" if after.get('cost') else None] if x)
            items.append(dict(title=asset_label(h['kind']), at=h['created_at'], actor=display(h.get('actor')), text=h.get('reason') or '', detail=detail,
                              link=dict(url=f"/portal/requests/{h['request']['id']}", label='관련 서비스 요청 →') if h.get('request') else None))
        return dict(kind='timeline', items=items, next_cursor=rows.get('next_cursor'), empty='처리 이력이 없습니다.')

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
        return dict(kind='pairs', pairs=[('발주', f"{c['order']} · {c['supplier']}"), ('단가', money(c['unit_price'], c['currency'])), ('입고일', (c['received_at'] or '')[:10])])

    def items(p, obj, params):
        # The CIs that stand for the asset and, one step further, what runs on them (a server and its middleware and databases).
        if not (assets.full_reader(p) or cmdb_reader(p)): return None
        # An asset manager sees them all; the page of a CI opens for those who may read it.
        from .object_security import row_filter
        every, labels = row_filter(p, 'CI', ConfigurationItem.objects.filter(organization=p.organization)), status_labels(p.organization, 'CI')
        seen = set(s.resources_query(p, ConfigurationItem).values_list('id', flat=True))
        def line(ci, how): return [dict(text=ci.ci_no, url=f'/cis/{ci.id}') if ci.id in seen else ci.ci_no, ci.name, ci.type, labels.get(ci.status, ci.status), how]
        rows = []
        for ci in every.filter(asset=obj).order_by('ci_no'):
            rows.append(line(ci, '이 자산'))
            rows += [line(x.source, f'{ci.ci_no} · {RELATION_LABELS[x.type]}') for x in CIRelation.objects.filter(target=ci, source__in=every).select_related('source').order_by('source__ci_no')]
        return dict(kind='table', columns=['구성항목', '이름', '유형', '운영 구분', '연결'], empty='연결된 구성항목이 없습니다. 구성항목 상세의 자산 연결에서 연결합니다.', rows=rows)
    return {'items': ('연결된 구성항목', items), 'stock': ('창고 연동', stock), 'contracts': ('관련 계약', contracts), 'history': (HISTORY, history), 'cost': ('취득 원가', cost)}


def _asset_links(p):
    from . import assets, policies
    return [('/assets/import', '엑셀 일괄 등록')] if assets.manager(p) and policies.on(p.organization, 'asset.import') else []


def _asset_choices(p, obj):
    from .asset_views import candidates
    from .models import Department, Stockroom
    return {
        'people': lookups.options(p, 'person'),
        'departments': [dict(value=str(d.id), label=d.name) for d in Department.objects.filter(organization=p.organization, active=True).order_by('name')],
        'requests': [dict(value=str(t.id), label=f'{t.title} · {t.requested_by.display_name}', extra={'expected_request_version': t.row_version}) for t in candidates(p)],
        'stockrooms': [dict(value=str(r.id), label=r.name) for r in Stockroom.objects.filter(organization=p.organization)],
    }


def _asset():
    from . import assets
    from . import resource_rules as rules
    from .models import ASSET_STATUSES
    from django.utils import timezone

    def serialize(o, p):
        d = assets.data(o, p)
        if d.get('waits_accept'): d['accept_line'] = '새 사용자의 확인을 기다림'
        if d.get('lost_at'): d['lost_line'] = f"{timezone.localtime(o.lost_at):%Y-%m-%d %H:%M} · {o.lost_note}"
        return dict(d, by_manager=assets.manager(p), to_department=rules.setting(p.organization, 'ASSET', 'issue_to') == 'DEPARTMENT', to_person=rules.setting(p.organization, 'ASSET', 'issue_to') == 'PERSON')
    reason = dict(key='reason', label='처리 사유', type='textarea', required=True)
    due = dict(key='return_due', label='반납 예정일', type='date')
    location = dict(key='location', label='처리 후 위치', type='text', default='location', required=True)
    request = dict(key='service_request_id', label='서비스 요청 연결 · 선택', type='select', choices='requests', null_empty=True,
                   help='처리 중인 요청과 수령자가 일치해야 합니다.')
    return dict(
        object='ASSET', base='/assets', eyebrow='IT ASSET MANAGEMENT', title='IT 자산', description='자산 현황과 지급·반납 이력을 확인하십시오.',
        list_title='자산 목록', empty='표시할 자산이 없습니다.', page_scope='Asset',
        query=assets.query, serialize=serialize, get=lambda p, ident: assets.get_asset(p, ident),
        search=lambda q: Q(name__icontains=q) | Q(asset_no__icontains=q), search_label='자산번호 · 이름',
        filter=dict(param='status', label='자산 상태', values=ASSET_STATUSES, field='status', error='자산 상태를 확인하십시오.'),
        list_columns=['name', 'status', 'model', 'location', 'custodian'], link_sub='asset_no', empty_values={'custodian': '미지급'},
        heading=dict(eyebrow='asset_no', title='name', subtitle='model', subtitle_empty='모델 미등록', badge='status'),
        sections=[dict(title='자산 정보', attributes=['asset_no', 'model', 'location', 'manufacturer', 'serial_number', 'custodian', 'department', 'return_due', 'accept_line', 'lost_line']),
                  dict(title='연결된 구성항목', related='items'), dict(title='창고 연동', related='stock'), dict(title='관련 계약', related='contracts'),
                  dict(title=HISTORY, related='history'), dict(title='취득 원가', related='cost')],
        notices={'UNVERIFIED': ('입고 확인을 기다립니다.', '등록한 자산입니다. 자산 관리자가 실물과 보관 위치를 확인하고 입고 확인을 하면 재고가 됩니다.')},
        tabs=_asset_tabs, choices=_asset_choices, links=_asset_links, detail_labels={'return_due': '반납 예정일', 'accept_line': '인수 확인', 'lost_line': '분실'},
        actions=dict(url='/api/v1/assets/{id}/actions', field='action', allowed='allowed_actions', label='자산 처리',
                     leave=lambda d, action: '/my-assets' if action == 'RETURN' and not d['by_manager'] else None,
                     notes={'RETURN': lambda d: None if d['by_manager'] else '자산 관리자에게 알림이 갑니다. 관리자가 자산을 받아 상태를 확인하면 반납이 끝납니다.',
                            'RETIRE': lambda d: '사용 중인 자산은 분실 신고 뒤에만 폐기할 수 있습니다. 운영 단계인 구성항목이 연결된 자산은 구성항목을 먼저 폐기합니다.'},
                     inputs={'VERIFY': [location, reason],
                             'ISSUE': [dict(key='person_id', label='수령자', type='select', choices='people', required=True, when='to_person'),
                                       dict(key='person_id', label='수령자 · 부서에 지급하면 비움', type='select', choices='people', when='to_department', null_empty=True),
                                       dict(key='department_id', label='받는 부서 · 사람에게 지급하면 비움', type='select', choices='departments', when='to_department', null_empty=True), location, due, request, reason],
                             'REASSIGN': [dict(key='person_id', label='새 사용자', type='select', choices='people', required=True, when='to_person'),
                                          dict(key='person_id', label='새 사용자 · 부서로 넘기면 비움', type='select', choices='people', when='to_department', null_empty=True),
                                          dict(key='department_id', label='새 부서 · 사람에게 넘기면 비움', type='select', choices='departments', when='to_department', null_empty=True), location, due, reason],
                             'ACCEPT': [dict(reason, label='확인한 내용', required=False)], 'LOSE': [dict(key='lost_at', label='분실 일시', type='datetime', required=True), dict(reason, label='경위')],
                             'FOUND': [dict(reason, label='찾은 경위')], 'CANCEL': [dict(reason, label='취소 사유')],
                             'RETURN': [dict(location, when='by_manager'), dict(request, when='by_manager'), dict(key='stockroom_id', label='반납 창고', type='select', choices='stockrooms', required=True, when='warehouse_managed'), reason],
                             'MOVE': [location, reason], 'RETIRE': [reason], 'REPAIR': [dict(reason, label='증상'), dict(key='vendor', label='수리 업체', type='text')],
                             'REPAIRED': [dict(reason, label='수리 결과'), dict(key='vendor', label='수리 업체', type='text'), dict(key='cost', label='비용', type='number')],
                             'CHECK': [dict(key='condition', label='확인한 상태', type='select', required=True, options=[dict(value=k, label=v) for k, v in rules.CONDITIONS.items()]), dict(key='stockroom_id', label='보관 창고', type='select', choices='stockrooms', required=True, when='needs_room'), location, dict(reason, label='확인 내용')]}),
        edit=dict(when='can_update', method='PUT', url='/api/v1/assets/{id}', title='기본 정보 수정', button='정보 수정',
                  fields=[dict(key='name', label='자산 이름', type='text', required=True), dict(key='model', label='모델', type='text', readonly_when=('model_locked', True)),
                          dict(key='manufacturer', label='제조사', type='text', readonly_when=('identity_locked', True)),
                          dict(key='serial_number', label='일련번호', type='text', readonly_when=('identity_locked', True)),
                          dict(key='reason', label='수정 사유', type='textarea', required=True, value=''),
                          dict(key='portal_visible', label='기본 자산 정보 공개', type='checkbox')]),
        create=dict(allowed=assets.manager, url='/api/v1/assets', modal=True, title='자산 등록', eyebrow='ASSET REGISTRATION', button='자산 등록', link='+ 자산 등록',
                    description='입고 확인을 사용하면 입고 단계로, 사용하지 않으면 재고 단계로 시작하며 등록 이력이 남습니다.',
                    fields=[dict(key='asset_no', label='자산번호', type='text', required=True), dict(key='name', label='자산 이름', type='text', required=True),
                            dict(key='manufacturer', label='제조사', type='text'), dict(key='model', label='모델', type='text', asked=lambda p: not rules.model_needed(p.organization)),
                            dict(key='model', label='모델', type='text', required=True, asked=lambda p: rules.model_needed(p.organization)),
                            dict(key='serial_number', label='일련번호', type='text'), dict(key='location', label='보관 위치', type='text', required=True, asked=lambda p: not rules.checked(p.organization)),
                            dict(key='reason', label='등록 사유', type='textarea', required=True),
                            dict(key='portal_visible', label='조직 직원에게 기본 자산 정보 공개', type='checkbox',
                                 help='공개해도 다른 직원의 사용자 정보와 지급 이력은 표시하지 않습니다.')]),
    )


def _failed_command(when, choices):
    """Settles a value a closed change could not write (ADR-082), on the change and on the CI."""
    from .change_work import FAILED_CHOICES
    from .cmdb import manager
    return dict(key='wo_ci_failed', label='반영 실패 정리', title='반영하지 못한 구성정보 변경', dialog=True, url='/api/v1/cmdb/failed-updates', choices=choices, when=lambda p, d: manager(p) and when(p, d),
                note='원인을 없앤 뒤 다시 반영하거나, 반영하지 않음으로 정리합니다. 변경의 상태는 바뀌지 않습니다.',
                fields=[dict(key='update_id', label='변경 값', type='select', choices='ci_failed', required=True, no_blank=True),
                        dict(key='decision', label='처리', type='radio', required=True, options=[dict(value=k, label=v) for k, v in FAILED_CHOICES.items()]), dict(key='reason', label='사유 (반영하지 않음은 필수)', type='textarea')])


def _ci():
    from . import change_work as cw, cmdb, resource_rules as rules
    from .models import ConfigurationItem, Group

    def query(p): return s.resources_query(p, ConfigurationItem)

    def get(p, ident):
        item = query(p).filter(id=ident).first()
        if not item: s.fail('NOT_FOUND', '대상을 찾을 수 없습니다.', 404)
        return item

    def serialize(o, p):
        d, manages = s.resource_data(o, p), cmdb.manager(p)
        live = o.status not in ('RETIRED', 'MERGED')
        d.update(owner_group=dict(id=str(o.owner_group_id), name=o.owner_group.name) if o.owner_group_id else None, group_id=str(o.owner_group_id or ''), version=o.row_version,
                 location=o.attributes.get('location'), note=o.attributes.get('description'), subtitle='담당 그룹 ' + o.owner_group.name if o.owner_group_id else '',
                 public=o.portal_visible, public_line='공개' if o.portal_visible else '비공개', critical=o.critical, critical_line='핵심 서비스' if o.critical else '아니오', failed=manages and cw.failed_updates(p, ci=o).exists(), can_describe=live and (manages or rules.owns(p, o)), can_control=live and manages, manages=manages, change_only=rules.change_only(p.organization))
        return d

    def choices(p, obj):
        return {'groups': [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')],
                'ci_assets': lookups.options(p, 'asset', [obj.asset] if obj else ()),
                'ci_failed': cw.failed_choices(p, ci=obj),
                'changes': [dict(value=ident, label=label) for ident, label in rules.running_changes(p, obj)]}
    url, reason = '/api/v1/cmdb/cis/{id}', dict(key='reason', label='사유', type='text', required=True)
    change = dict(key='change_id', label='처리 중인 변경', type='select', choices='changes', required=True, when='change_only')
    commands = [
        dict(key='ci_describe', label='정보 수정', title='이름 · 위치 · 설명 수정', dialog=True, url=url, version=True, choices=choices, when=lambda p, d: d.get('can_describe'),
             note='고친 앞뒤 값이 감사 기록에 남습니다.',
             fields=[dict(key='name', label='이름', type='text', required=True, default='name'), dict(key='location', label='위치', type='text', default='location', bag='attributes'),
                     dict(key='description', label='설명', type='textarea', default='note', bag='attributes'), reason]),
        dict(key='ci_owner', label='담당 그룹 지정', title='담당 그룹 지정', dialog=True, url=url, version=True, choices=choices, when=lambda p, d: d.get('can_control'),
             fields=[dict(key='owner_group_id', label='담당 그룹', type='select', choices='groups', null_empty=True, default='group_id'), reason]),
        dict(key='ci_asset', label='자산 연결', title='자산 연결', dialog=True, url=url, version=True, choices=choices, when=lambda p, d: d.get('can_control'),
             note='이 구성항목이 올라간 장비나 소프트웨어 자산입니다. 비우면 연결을 해제합니다.',
             fields=[dict(key='asset_id', label='연결할 자산', type='select', choices='ci_assets', null_empty=True), reason]),
        dict(key='ci_critical', label='핵심 서비스 지정 · 해제', title='핵심 서비스', dialog=True, url=url, version=True, when=lambda p, d: d.get('can_control'),
             note='멈추면 업무에 큰 영향을 주는 서비스에 표시합니다. 주요 장애 후보를 가릴 때 씁니다(정책 설정 INC-06).',
             fields=[dict(key='critical', label='핵심 서비스', type='checkbox', default='critical'), reason]),
        dict(key='ci_publish', label='요청자 공개 · 해제', title='요청자에게 공개', dialog=True, url=url, version=True, when=lambda p, d: d.get('can_control'),
             note='공개하면 장애·서비스 요청을 등록하는 모든 사용자가 대상 서비스로 고를 수 있습니다. 공개하지 않은 구성항목은 구성정보 조회 권한이 있는 사람만 봅니다.',
             fields=[dict(key='portal_visible', label='요청자에게 공개', type='checkbox', default='public'), reason]),
        dict(key='ci_switch', label='가동 · 중지', title='운영 구분 변경', dialog=True, url=url, version=True, choices=choices, when=lambda p, d: d.get('can_control'),
             fields=[dict(key='status', label='운영 구분', type='select', required=True, no_blank=True, default='status', options=[dict(value='ACTIVE', label='가동'), dict(value='INACTIVE', label='중지')]), change, reason]),
        dict(key='ci_retire', ends=True, label='폐기', title='구성항목 폐기', dialog=True, url=url, version=True, choices=choices, when=lambda p, d: d.get('can_control'),
             constants=lambda p, d: {'status': 'RETIRED'}, note='폐기한 구성항목은 장애와 변경에서 고를 수 없습니다. 대체 항목이 있으면 사유에 적으십시오.', fields=[change, dict(reason, label='폐기 사유', type='textarea')]),
        _failed_command(lambda p, d: d.get('failed'), choices),
    ]
    return dict(
        object='CI', base='/cis', eyebrow='ASSET & CONFIGURATION', title='구성항목 · CI', description='조회 권한이 있는 항목을 확인할 수 있습니다.',
        list_title='등록 목록', empty='표시할 항목이 없습니다.', page_scope='ConfigurationItem',
        query=query, serialize=serialize, list_serialize=lambda o, p: s.resource_data(o, p), get=get,
        search=lambda q: Q(name__icontains=q) | Q(ci_no__icontains=q), search_label='CI 번호 · 이름',
        filters=[dict(param='status', label='상태', values=[*cmdb.CI_STATUSES, 'MERGED'], field='status', error='상태를 확인하십시오.'),
                 dict(param='type', label='유형', values=lambda p: [k for k, _ in cmdb.type_choices(p.organization)], field='type', error='유형을 확인하십시오.', labels=lambda k: cmdb.TYPE_LABELS.get(k, k))],
        list_columns=['ci_no', 'name', 'type', 'status'],
        heading=dict(eyebrow_text='CONFIGURATION ITEM', title='name', subtitle='subtitle', subtitle_empty='조회 전용', badge='status'),
        choices=choices, commands=commands,
        sections=[dict(title='기본 정보', attributes=['ci_no', 'type', 'status', 'owner_group', 'critical_line', 'public_line']), dict(title='연결 자산 · 관계', related='relations'), dict(title='구성 속성', related='attributes'), dict(title='변경 예정', related='planned'),
                  dict(title='프로세스 이력', related='processes')],
        tabs=_ci_tabs, list_extras=_ci_attribute_panel,
    )


def _ci_attribute_panel(p):
    """CI base items and per-type attribute definitions (ADR-023), managed by CMDB managers on the CI list."""
    from . import cmdb, ci_attributes
    from .models import CiTypeAttribute, ConfigurationItem
    if not cmdb.manager(p): return dict(sections=[], commands=[])
    ci_attributes.ensure(p.organization)
    rows = list(CiTypeAttribute.objects.filter(organization=p.organization).order_by('ci_type', 'order', 'key'))
    section = dict(title='CI 기본항목·유형별 속성', add=['ci_attr'], edit=[[f'ci_attr_{str(d.id)[:8]}'] for d in rows], related=dict(kind='table', columns=['적용 유형', '키', '이름', '자료형', '필수', '순서', '사용'], empty='정의가 없습니다.',
        note='공통(기본항목)은 모든 CI에, 유형별 속성은 해당 유형 CI에 표시·검증됩니다. 값은 CI 속성으로 저장되어 대사·기준선·변경 예정과 함께 쓰입니다.',
        rows=[[ci_attributes.data(d)['scope'], d.key, d.label, ci_attributes.TYPES[d.data_type], '예' if d.required else '-', d.order, '사용' if d.active else '중지'] for d in rows]))
    types = sorted(set(ConfigurationItem.objects.filter(organization=p.organization).values_list('type', flat=True)) | {d.ci_type for d in rows if d.ci_type})
    kinds = [dict(value=k, label=v) for k, v in ci_attributes.TYPES.items()]
    commands = [dict(key='ci_attr', label='속성 등록', title='CI 속성 정의 등록', url='/api/v1/cmdb/type-attributes', inputs=[
        dict(key='ci_type', label='적용 유형 (비우면 공통 기본항목)', type='select', options=[dict(value=t, label=t) for t in types]),
        dict(key='key', label='속성 키 (영문 소문자)', type='text', required=True), dict(key='label', label='이름', type='text', required=True),
        dict(key='data_type', label='자료형', type='select', options=kinds, no_blank=True, required=True),
        dict(key='order', label='순서', type='integer', value=100), dict(key='required', label='필수', type='checkbox', value=False)])]
    for d in rows:
        commands.append(dict(key=f'ci_attr_{str(d.id)[:8]}', label='저장', title=f'속성 · {d.label} ({d.ci_type or "공통"})', url=f'/api/v1/cmdb/type-attributes/{d.id}',
                             constants=json.dumps({'expected_version': d.row_version}),
                             inputs=[dict(key='label', label='이름', type='text', value=d.label), dict(key='order', label='순서', type='integer', value=d.order),
                                     dict(key='required', label='필수', type='checkbox', value=d.required), dict(key='active', label='사용', type='checkbox', value=d.active)]))
    return dict(sections=[section], commands=commands)


def _ci_tabs():
    from . import change_work as cw
    from .templatetags.desk_tags import local_time

    def planned(p, obj, params):
        rows = cw.pending_for_ci(p, obj)
        if not rows: return None
        return dict(kind='table', note='진행 중인 변경이 종료되면 반영될 값입니다.', columns=['변경', '속성', '현재 값', '변경 값', '비고'],
                    rows=[[dict(text=r['change']['number'], url=f"/work/changes/{r['change']['id']}"), r['label'], _dash(r['current']), _dash(r['proposed']),
                           '계획 이후 현재 값이 바뀜' if r['drift'] else ''] for r in rows], empty='')

    def processes(p, obj, params):
        return dict(kind='table', columns=['구분', '티켓', '제목', '상태', '등록'], empty='이 구성항목을 사용한 프로세스가 없습니다.',
                    rows=[[x['kind'], dict(text=x['number'], url=x['url']), x['title'], x['status'], local_time(x['at'].isoformat())] for x in cw.ci_history(p, obj)])
    def attributes(p, obj, params):
        # Base items and per-type attributes (ADR-023); values are CMDB data, shown to CMDB readers only.
        from . import cmdb, ci_attributes
        if not cmdb.reader(p): return None
        return dict(kind='pairs', pairs=[(label, {True: '예', False: '아니오'}.get(value, _dash(value)) if isinstance(value, bool) else _dash(value)) for label, value in ci_attributes.section(obj)], empty='정의된 구성 속성이 없습니다.')
    def relations(p, obj, params):
        from . import assets
        from .cmdb import RELATION_LABELS
        from .models import CIRelation, ConfigurationItem
        labels, seen, rows = status_labels(p.organization, 'CI'), s.resources_query(p, ConfigurationItem), []
        if obj.asset_id:
            a, may = obj.asset, assets.query(p).filter(id=obj.asset_id).exists()
            rows.append(['연결 자산', dict(text=a.asset_no, url=f'/assets/{a.id}') if may else a.asset_no, a.name, '자산', status_labels(p.organization, 'ASSET').get(a.status, a.status) if may else '-'])
        def line(way, x): return [way, dict(text=x.ci_no, url=f'/cis/{x.id}'), x.name, x.type, labels.get(x.status, x.status)]
        rows += [line(f'{RELATION_LABELS[x.type]} (이 항목 → 상대)', x.target) for x in CIRelation.objects.filter(source=obj, target__in=seen).select_related('target').order_by('type', 'target__ci_no')]
        rows += [line(f'{RELATION_LABELS[x.type]} (상대 → 이 항목)', x.source) for x in CIRelation.objects.filter(target=obj, source__in=seen).select_related('source').order_by('type', 'source__ci_no')]
        return dict(kind='table', columns=['연결', '번호', '이름', '유형', '상태'], rows=rows, empty='연결된 자산이나 구성항목이 없습니다.')
    return {'relations': ('연결 자산 · 관계', relations), 'attributes': ('구성 속성', attributes), 'planned': ('변경 예정', planned), 'processes': ('프로세스 이력', processes)}


def _contract():
    from . import procurement
    from .models import Contract, Supplier, Asset, AssetContractLink, PurchaseOrder, ContractRenewal
    from .objects import _contract_query, _contract_get
    from .templatetags.desk_tags import contract_label

    def readable(p):
        procurement.master_permission(p, 'contracts')
        return _contract_query(p).select_related('supplier')

    def tabs():
        def linked_assets(p, obj, params):
            from . import assets
            if not assets.full_reader(p) and not procurement.buyer(p): return None
            rows = AssetContractLink.objects.filter(contract=obj, asset__in=assets.query(p)).select_related('asset').order_by('asset__asset_no')
            return dict(kind='table', columns=['자산번호', '자산 이름', '상태'], empty='연결된 자산이 없습니다.',
                        rows=[[l.asset.asset_no, l.asset.name, status_labels(p.organization, 'ASSET').get(l.asset.status, l.asset.status)] for l in rows])

        def orders(p, obj, params):
            if not procurement.buyer(p): return None
            rows = procurement.order_query(p).filter(contract=obj).order_by('-created_at')[:50]
            return dict(kind='table', columns=['발주번호', '상태', '금액'], empty='이 계약으로 낸 발주가 없습니다.',
                        rows=[[o.number, status_labels(p.organization, 'PURCHASE_ORDER').get(o.status, o.status), money(o.total, o.currency)] for o in rows])

        def renewals(p, obj, params):
            pairs = []
            visible = _contract_query(p)
            before = ContractRenewal.objects.filter(contract=obj, previous__in=visible).select_related('previous').first()
            after = ContractRenewal.objects.filter(previous=obj, contract__in=visible).select_related('contract').first()
            if before: pairs.append(('이전 계약', f'{before.previous.code} · {before.previous.name}'))
            if after: pairs.append(('후속 계약', f'{after.contract.code} · {after.contract.name}'))
            return dict(kind='pairs', pairs=pairs) if pairs else None
        return {'assets': ('연결 자산', linked_assets), 'orders': ('발주', orders), 'renewals': ('갱신 이력', renewals)}

    def asset_choices(p, obj):
        return {'assets': [dict(value=str(a.id), label=f'{a.asset_no} · {a.name}') for a in Asset.objects.filter(organization=p.organization).order_by('asset_no')]}

    def suppliers(p):
        return {'suppliers': [dict(value=str(v.id), label=v.name) for v in Supplier.objects.filter(organization=p.organization).order_by('name')]}
    currencies = [dict(value=c, label=c) for c in ('KRW', 'USD', 'EUR')]
    return dict(
        object='CONTRACT', base='/contracts', eyebrow='SUPPLIERS & CONTRACTS', title='공급업체 · 계약',
        description='구매 계약의 유효기간과 발주 한도를 관리하고 자산과 연결합니다.',
        list_title='계약 목록', empty='등록된 계약이 없습니다.', page_scope='buy_master:contracts',
        query=readable, serialize=lambda o, p: procurement.master_data(o, p), get=_contract_get,
        search=lambda q: Q(name__icontains=q) | Q(code__icontains=q), search_label='계약 코드 · 이름',
        list_columns=['name', 'supplier', 'starts_on', 'ends_on', 'state', 'amount', 'committed', 'remaining'], link_sub='code',
        value_labels={'state': lambda v, d: contract_label(v), 'amount': lambda v, d: money(v, d.get('currency')),
                      'committed': lambda v, d: money(v, d.get('currency')), 'remaining': lambda v, d: money(v, d.get('currency'))},
        heading=dict(eyebrow='code', title='name', subtitle='supplier', badge='state'),
        sections=[dict(title='계약 정보', attributes=['code', 'supplier', 'starts_on', 'ends_on', 'state', 'currency', 'amount', 'committed', 'remaining', 'notes']),
                  dict(title='갱신 이력', related='renewals'), dict(title='연결 자산', related='assets'), dict(title='발주', related='orders')],
        tabs=tabs,
        commands=[
            dict(key='renew', label='계약 갱신', url='/api/v1/procurement/contracts/{id}/renew', when=lambda p, d: procurement.buyer(p) and d.get('state') != 'RENEWED',
                 note='계약 기록은 바꾸지 않고 후속 계약을 새로 만들어 연결합니다. 연결된 자산(폐기 제외)은 후속 계약으로 이어집니다.',
                 fields=[dict(key='code', label='새 계약 코드', type='text', code_target='contract', required=True), dict(key='ends_on', label='새 종료일', type='date', required=True),
                         dict(key='amount', label='금액 한도', type='text', required=True), dict(key='reason', label='사유', type='textarea', required=True)]),
            dict(key='link', section='assets', label='자산 연결', url='/api/v1/procurement/asset-contracts', when=lambda p, d: 'ASSET_MANAGER' in s.roles(p),
                 hidden={'contract_id': '{id}'}, choices=asset_choices,
                 fields=[dict(key='asset_id', label='자산', type='select', choices='assets', required=True), dict(key='reason', label='연결 사유', type='textarea', required=True)]),
        ],
        create=dict(allowed=procurement.buyer, url='/api/v1/procurement/contracts', modal=True, title='계약 등록', eyebrow='SUPPLIERS & CONTRACTS', button='계약 등록',
                    link='+ 계약 등록', description='공급업체를 먼저 등록한 뒤 계약을 등록합니다.', choices=suppliers,
                    fields=[dict(key='code', label='계약 코드', type='text', code_target='contract', required=True), dict(key='name', label='계약 이름', type='text', required=True),
                            dict(key='supplier_id', label='계약 공급업체', type='select', choices='suppliers', required=True),
                            dict(key='starts_on', label='시작일', type='date', required=True), dict(key='ends_on', label='종료일', type='date', required=True),
                            dict(key='currency', label='계약 통화', type='select', options=currencies, required=True),
                            dict(key='amount', label='계약 금액 한도', type='number', required=True), dict(key='notes', label='계약 메모', type='textarea')],
                    extra=[dict(allowed=procurement.buyer, title='공급업체 등록', url='/api/v1/procurement/suppliers', button='공급업체 등록',
                                fields=[dict(key='code', label='공급업체 코드', type='text', code_target='supplier', required=True), dict(key='name', label='공급업체 이름', type='text', required=True),
                                        dict(key='contact', label='업무 연락처', type='text')])]),
    )


def _people_line(data):
    return f"{display(data.get('requester')) or '-'} · 승인자 {display(data.get('approver')) or '-'}"


def _requisition():
    from . import procurement
    from .models import StockItem, Supplier, Contract
    currencies = [dict(value=c, label=c) for c in ('KRW', 'USD', 'EUR')]

    def serialize(o, p):
        d = procurement.requisition_data(o, p)
        d['people_line'] = _people_line(d)
        d['can_cancel'] = o.requester_id == p.id and o.status in ('PENDING', 'APPROVED')
        return d

    def create_choices(p):
        from .catalog import request_query
        from .permissions import people_with
        return {'items': [dict(value=str(i.id), label=f'{i.code} · {i.name}') for i in StockItem.objects.filter(organization=p.organization).order_by('code')],
                'approvers': [dict(value=str(x.id), label=x.display_name) for x in people_with(p.organization, 'procurement.manage').exclude(id=p.id)],
                'sources': [dict(value=str(t.id), label=f'{t.title} · {t.requested_by.display_name}')
                            for t in request_query(p, 'queue').filter(status='IN_PROGRESS').select_related('requested_by')],
                'currencies': currencies}

    def order_choices(p, obj):
        return {'suppliers': [dict(value=str(v.id), label=v.name) for v in Supplier.objects.filter(organization=p.organization).order_by('name')],
                'contracts': [dict(value=str(c.id), label=f'{c.code} · {c.name}') for c in Contract.objects.filter(organization=p.organization).order_by('code')]}
    priced = lambda v, d: money(v, d.get('currency'))
    return dict(
        object='PURCHASE_REQUISITION', base='/procurement/requisitions', eyebrow='PURCHASING', title='구매 요청 · 승인',
        description='구매 수량과 예산을 승인받은 뒤 발주로 전환하십시오.', links=[('/procurement/orders', '발주 목록 →')],
        list_title='요청 목록', empty='표시할 구매 요청이 없습니다.', page_scope='purchase_requests',
        query=procurement.request_query, serialize=serialize, get=procurement.get_request,
        search=lambda q: Q(item__name__icontains=q), search_label='품목',
        list_columns=['item', 'quantity', 'max_total', 'approver', 'status'], link_sub='requester',
        value_labels={'max_unit_price': priced, 'max_total': priced},
        heading=dict(eyebrow_text='PURCHASE REQUEST', title='item', subtitle='people_line', badge='status'),
        sections=[dict(title='요청 내용', attributes=['quantity', 'max_unit_price', 'max_total', 'reason'])],
        tabs=lambda: {},
        commands=[
            dict(key='decide', main=True, label='구매 결정 저장', title='구매 승인', url='/api/v1/procurement/requisitions/{id}/decision', when=lambda p, d: d.get('can_decide'), version=True,
                 fields=[dict(key='decision', label='결정', type='select', options=[dict(value='APPROVE', label='승인'), dict(value='REJECT', label='반려')], required=True),
                         dict(key='reason', label='결정 사유 · 반려 시 필수', type='textarea')]),
            dict(key='order', main=True, label='발주 초안 생성', title='발주 초안 작성', url='/api/v1/procurement/orders', when=lambda p, d: d.get('can_order'), version=True,
                 hidden={'requisition_id': '{id}'}, choices=order_choices, redirect='/procurement/orders/',
                 fields=[dict(key='supplier_id', label='공급업체', type='select', choices='suppliers', required=True),
                         dict(key='contract_id', label='계약 · 선택', type='select', choices='contracts', null_empty=True),
                         dict(key='unit_price', label='발주 단가', type='number', required=True, help='승인 단가 한도를 넘을 수 없습니다.')]),
            dict(key='cancel', ends=True, label='요청 취소', title='구매 요청 취소', url='/api/v1/procurement/requisitions/{id}/cancel', when=lambda p, d: d.get('can_cancel'), version=True,
                 fields=[dict(key='reason', label='취소 사유', type='textarea', required=True)]),
        ],
        create=dict(allowed=lambda p: bool(s.roles(p) & {'PROCUREMENT_MANAGER', 'SERVICE_MANAGER'}), url='/api/v1/procurement/requisitions', title='구매 요청 작성',
                    eyebrow='PURCHASING', button='구매 요청', link='+ 구매 요청', description='승인자는 본인이 아닌 구매 관리자를 지정합니다.', choices=create_choices,
                    fields=[dict(key='item_id', label='품목', type='select', choices='items', required=True),
                            dict(key='quantity', label='수량', type='integer', required=True),
                            dict(key='currency', label='통화', type='select', choices='currencies', required=True),
                            dict(key='max_unit_price', label='승인 요청 단가 한도', type='number', required=True),
                            dict(key='approver_id', label='구매 승인자', type='select', choices='approvers', required=True),
                            dict(key='source_request_id', label='관련 서비스 요청 · 선택', type='select', choices='sources', null_empty=True),
                            dict(key='reason', label='구매 사유', type='textarea', required=True)]),
    )


def _order():
    from . import procurement
    from .models import Stockroom, StockAsset
    labels = {'RELEASE': '발주 확정', 'CANCEL': '발주 취소'}

    def serialize(o, p):
        d = procurement.order_data(o, p)
        d['serialized'] = d['item']['tracking'] == 'SERIALIZED'
        d['source_line'] = f"{d['supplier']} · {d.get('contract_code') or '계약 없음'}"
        d['allowed_actions'] = [a for a, ok in (('RELEASE', d['can_release']), ('CANCEL', d['can_cancel'])) if ok]
        return d

    def tabs():
        def receipts(p, obj, params):
            rows = [procurement.receipt_data(r) for r in obj.goodsreceipt_set.select_related('stockroom').order_by('-created_at')]
            return dict(kind='timeline', empty='아직 입고 기록이 없습니다.',
                        items=[dict(title=f"{r['reference']} · {r['quantity']}개", at=r['created_at'], actor=r['stockroom'],
                                    links=[dict(url=f"/assets/{a['id']}", label=f"{a['asset_no']} →") for a in r['assets']]) for r in rows])

        def returns(p, obj, params):
            rows = obj.returns.select_related('stockroom', 'returned_by').order_by('-created_at')
            if not rows: return None
            return dict(kind='timeline', empty='', items=[dict(title=f'{r.reference} · {r.quantity}개', at=r.created_at.isoformat(),
                                                             actor=f'{r.stockroom.name} · {r.returned_by.display_name}', text=r.reason) for r in rows])
        return {'receipts': ('입고 이력', receipts), 'returns': ('반품 이력', returns)}

    def choices(p, obj):
        return {'stockrooms': [dict(value=str(r.id), label=r.name) for r in Stockroom.objects.filter(organization=p.organization).order_by('name')],
                'returnable': [dict(value=str(r.asset_id), label=f'{r.asset.asset_no} · {r.stockroom.name}')
                               for r in StockAsset.objects.filter(receipt__order=obj, stockroom__isnull=False, asset__status='STOCK').select_related('asset', 'stockroom')]}
    priced = lambda v, d: money(v, d.get('currency'))
    reason = dict(key='reason', label='사유', type='textarea', required=True)
    return dict(
        object='PURCHASE_ORDER', base='/procurement/orders', eyebrow='PURCHASE ORDERS', title='발주 · 입고',
        description='확정된 발주의 입고 잔량과 부분 입고를 관리합니다.', links=[('/procurement/requisitions', '구매 요청 →')],
        list_title='발주 목록', empty='표시할 발주가 없습니다.', page_scope='purchase_orders',
        query=procurement.order_query, serialize=serialize, get=procurement.get_order,
        search=lambda q: Q(number__icontains=q) | Q(supplier__name__icontains=q), search_label='발주번호 · 공급업체',
        list_columns=['item', 'supplier', 'quantity', 'received_quantity', 'status', 'total'], link_sub='number',
        value_labels={'unit_price': priced, 'total': priced},
        heading=dict(eyebrow='number', title='item', subtitle='source_line', badge='status'),
        sections=[dict(title='발주 현황', attributes=['quantity', 'received_quantity', 'remaining_quantity', 'unit_price', 'total']),
                  dict(title='반품 이력', related='returns'), dict(title='입고 이력', related='receipts')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/procurement/orders/{id}/actions', field='action', allowed='allowed_actions', label='발주 처리', labels=labels,
                     inputs={'RELEASE': [reason], 'CANCEL': [reason]}),
        commands=[
            dict(key='receive', main=True, label='입고 확정', title='부분 입고 등록', url='/api/v1/procurement/orders/{id}/receipts', when=lambda p, d: d.get('can_receive'), version=True,
                 blocked=lambda p, d: '일련번호 장비 입고에는 자산 관리자 권한도 필요합니다.' if d['serialized'] and 'ASSET_MANAGER' not in s.roles(p) else None,
                 choices=choices, constants=lambda p, d: {} if d['serialized'] else {'serials': []},
                 asks=lambda p, d: stage_fields.inputs(p, 'ASSET', stage_fields.REGISTER) if d['serialized'] else [],
                 fields=[dict(key='stockroom_id', label='입고 창고', type='select', choices='stockrooms', required=True),
                         dict(key='quantity', label='이번 입고 수량', type='integer', required=True),
                         dict(key='reference', label='입고 참조번호', type='text', required=True),
                         dict(key='serials', label='개별 장비 · 한 줄에 자산번호,일련번호', type='lines', columns='asset_no,serial_number', required=True, when='serialized',
                              help='수량과 같은 개수의 새 자산이 생성됩니다. 한 번에 최대 100개입니다.'),
                         dict(key='reason', label='입고 사유', type='textarea', required=True)]),
            dict(key='return', label='반품 등록', title='공급업체 반품', url='/api/v1/procurement/orders/{id}/returns', when=lambda p, d: d.get('can_return'), version=True,
                 note='입고된 수량을 공급업체로 돌려보냅니다. 반품한 만큼 발주 잔량이 다시 열려 대체품을 입고할 수 있습니다. 장비는 개별 자산을 고르며 반품한 자산은 폐기 상태가 됩니다(자산 관리자 권한 필요).',
                 choices=choices,
                 fields=[dict(key='stockroom_id', label='보관 창고', type='select', choices='stockrooms', required=True),
                         dict(key='quantity', label='반품 수량', type='integer', required=True),
                         dict(key='reference', label='반품 번호', type='text', required=True),
                         dict(key='asset_ids', label='반품 자산', type='multiselect', choices='returnable', when='serialized'),
                         dict(key='reason', label='사유', type='text', required=True)]),
        ],
    )


def _asset_manager(p):
    from .assets import manager
    return manager(p)


def _service_request():
    from . import catalog
    from .models import REQUEST_STATUSES, Comment, StatusHistory, Membership
    from .templatetags.desk_tags import state_label, asset_label

    def serialize(o, p):
        d = catalog.request_data(p, o)
        d['requester_line'] = f"{display(d.get('requested_by')) or '-'} · 양식 v{d.get('catalog_version')}"
        o._screen_data = d
        return d

    def work_query(p):
        if not (s.group_ids(p) or s.manager(p)): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
        return catalog.request_query(p, 'queue')
    admin = lambda p: 'ORG_ADMIN' in s.roles(p)
    portal_desc = '서비스 신청부터 처리 완료까지 진행 상황을 확인하십시오.'
    modes = {
        'portal': dict(title=lambda p: '전체 서비스 요청' if admin(p) else '내 서비스 요청', managed=admin, open_title=lambda p: '서비스요청 현황' if admin(p) else '내 서비스 요청 · 진행 중', description=portal_desc,
                       query=lambda p: catalog.request_query(p, 'visible' if admin(p) else 'mine'), page_scope='requests'),
        'work': dict(title=lambda p: '서비스요청 관리 목록', description='권한 범위 안의 모든 상태의 서비스요청입니다.', query=work_query, page_scope='request_queue'),
        'approvals': dict(title=lambda p: '승인함', description='지정된 승인 요청을 확인하고 승인·반려하십시오.',
                          query=catalog.pending_approval_requests, page_scope='approvals'),
    }

    def tabs():
        def answers(p, obj, params):
            d = obj._screen_data
            pairs = [(f['label'], _dash(display(d['values'].get(f['key'])))) for f in d['fields']]
            return dict(kind='pairs', pairs=pairs, empty='추가 입력 항목이 없습니다.',
                        link=dict(url=f"/portal/requests/{d['resubmission_of']}", label='이전 요청 확인 →') if d.get('resubmission_of') else None)

        def workflow(p, obj, params):
            d = obj._screen_data
            if not d.get('process_run_id'): return None
            return dict(kind='pairs', pairs=[('진행 상태', d.get('process_status'))], note='신청 시 고정된 버전으로 진행합니다.',
                        link=dict(url=f"/processes/{d['process_run_id']}", label='업무·결재 진행 화면 →'))

        def assets(p, obj, params):
            d = obj._screen_data
            if not d['asset_events'] and not _can_issue(p, obj): return None
            return dict(kind='timeline', empty='연결된 자산 지급·반납 기록이 없습니다.',
                        items=[dict(title=e['name'], at=e['created_at'], actor=f"{e['asset_no']} · {asset_label(e['action'])}",
                                    link=dict(url=f"/assets/{e['asset_id']}", label='자산 보기 →') if e['can_view'] else None) for e in d['asset_events']])

        def approval(p, obj, params):
            from .approval_lines import rounds
            a = obj._screen_data.get('approval')
            if not a or rounds('SERVICE_REQUEST', obj).exists(): return None  # 결재 진행 shows the steps
            pairs = [('지정 승인자', display(a['approver'])), ('승인 상태', {'PENDING': '승인 대기', 'APPROVED': '승인'}[a['status']] if a['status'] in ('PENDING', 'APPROVED') else state_label(a['status']))]
            if a.get('reason'): pairs.append(('결정 사유', a['reason']))
            return dict(kind='pairs', pairs=pairs)

        def comments(p, obj, params):
            rows = Comment.objects.filter(ticket=obj).select_related('author').order_by('created_at')
            if not catalog.request_staff(p, obj): rows = rows.filter(visibility='PUBLIC')
            return dict(kind='timeline', empty='아직 댓글이 없습니다.',
                        items=[dict(title=c.author.display_name, at=c.created_at.isoformat(), actor=None, internal=c.visibility == 'INTERNAL', text=c.body) for c in rows])

        def history(p, obj, params):
            rows = StatusHistory.objects.filter(ticket=obj).select_related('actor').order_by('created_at')
            return dict(kind='timeline', empty='처리 이력이 없습니다.',
                        items=[dict(title=(f'{state_label(h.from_status)} → ' if h.from_status else '') + state_label(h.to_status), at=h.created_at.isoformat(), actor=h.actor.display_name if h.actor_id else None, text=h.reason) for h in rows])
        def survey(p, obj, params):
            from . import policies
            found = obj._screen_data.get('survey')
            if not found: return None
            if found['rating'] is None: return dict(kind='pairs', pairs=[('결과', '미응답 자동 종료' if found['automatic'] else '응답 없이 종료'), ('사유', found['comment'] or '-')])
            return dict(kind='pairs', pairs=[('만족도', f"{found['rating']}점 / {policies.values(obj, 'request.survey')['scale']}점"), ('의견', found['comment'] or '-')])
        return {'survey': ('만족도 조사', survey), 'workflow': ('적용 워크플로우', workflow), 'answers': ('신청 내용', answers), 'assets': ('자산 지급·반납', assets),
                'approval': ('승인 정보', approval), 'comments': ('댓글', comments), 'history': (HISTORY, history)}

    def _can_issue(p, obj):
        return _asset_manager(p) and obj.status == 'IN_PROGRESS' and (catalog.request_staff(p, obj) or catalog.asset_step(p, obj))

    def choices(p, obj):
        from .assets import query as asset_query
        members = tenancy.members(Membership.objects.filter(group=obj.group, person__active=True, person__user__is_active=True), obj).select_related('person')
        stock = asset_query(p).filter(status='STOCK')
        if 'STOCK_MANAGER' not in s.roles(p): stock = stock.filter(stock_record__isnull=True)
        return {'assignees': [dict(value=str(m.person.id), label=m.person.display_name) for m in members if 'AGENT' in s.roles(m.person)],
                'visibility': ([dict(value='INTERNAL', label='내부 · 처리 담당자만 표시')] if catalog.request_staff(p, obj) else []) + [dict(value='PUBLIC', label='공개 · 요청자에게 표시')],
                'held_assets': [dict(value=str(a.id), label=f'{a.asset_no} · {a.name}', extra={'expected_version': a.row_version}) for a in asset_query(p).filter(
                    custodian_id=obj.requested_by_id, status='IN_USE', stock_record__isnull=True)] if _can_issue(p, obj) else [],
                'stock_assets': [dict(value=str(a.id), label=f'{a.asset_no} · {a.name}', extra={'expected_version': a.row_version}) for a in stock] if _can_issue(p, obj) else []}

    def links(p, d):
        out = []
        if s.manager(p): out.append((f"/console/slm/agreements/{d['id']}", 'SLA 합의 시각·기한 관리'))
        if (d.get('requested_by') or {}).get('id') == str(p.id) and d.get('status') in ('REJECTED', 'CANCELLED'):
            out.append((f"/catalog/items/{d['catalog_item_id']}?resubmission_of={d['id']}", '다시 신청하기 →'))
        return out
    reason = dict(key='reason', label='사유', type='textarea')
    rate = [dict(key='satisfaction', label='만족도', type='select', number=True, required=True, options=SATISFACTION, when='ask_score_5'),
            dict(key='satisfaction', label='만족도', type='select', number=True, required=True, options=SATISFACTION_3, when='ask_score_3'), dict(key='comment', label='의견', type='textarea')]
    return dict(
        object='SERVICE_REQUEST', base='/portal/requests', eyebrow='SERVICE REQUESTS', title='서비스 요청', description=portal_desc,
        links=[('/catalog', '+ 요청 신청')], modes=modes,
        list_title='요청 목록', empty='표시할 요청이 없습니다.', page_scope='requests',
        query=lambda p: catalog.request_query(p, 'mine'), serialize=serialize, list_serialize=lambda o, p: catalog.request_data(p, o, False),
        get=catalog.get_request, search=lambda q: Q(title__icontains=q) | Q(number__icontains=q), search_label='번호 · 제목',
        filter=dict(param='status', label='요청 상태', values=REQUEST_STATUSES, field='status', error='요청 상태를 확인하십시오.'),
        list_columns=['title', 'status', 'assignee', 'group', 'created_at'], link_sub='number', empty_values={'assignee': '미지정'},
        value_labels={'created_at': lambda v, d: v[:10]},
        heading=dict(eyebrow='number', title='title', subtitle='requester_line', badge='status'),
        sections=[dict(title='적용 워크플로우', related='workflow'), dict(title='신청 내용', related='answers'), dict(title='자산 지급·반납', related='assets'),
                  dict(title='승인 정보', related='approval'), dict(title='담당 정보', attributes=['group', 'assignee']), dict(title='만족도 조사', related='survey'),
                  dict(title='댓글', related='comments'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices, record_links=links,
        actions=dict(url='/api/v1/requests/{id}/actions', field='action', allowed='allowed_actions', label='요청 처리',
                     decision=dict(url='/api/v1/requests/{id}/decision', allowed='can_decide'), blocked={'FULFILL': 'fulfill_blocked'},
                     labels={'APPROVE': '승인', 'REJECT': '반려', 'START': '접수', 'FULFILL': '처리완료', 'CLOSE': '확인 완료', 'EXPIRE': '응답 없이 종료',
                             'REOPEN': '재처리 요청', 'CANCEL': '신청 취소', 'RATE': '만족도 평가'},
                     notes={'CLOSE': lambda d: '처리 결과를 확인하고 만족도를 남기면 요청이 종료됩니다. 해결되지 않았다면 [재처리 요청]을 사용하십시오.',
                            'EXPIRE': lambda d: '요청자의 응답을 받지 않고 종료합니다. 만족도는 미응답으로 남습니다.'},
                     inputs={'RATE': rate, 'APPROVE': [dict(reason, label='의견')], 'REJECT': [dict(reason, label='반려 사유', required=True)],
                             'START': [], 'FULFILL': [dict(reason, label='처리 내용', required=True)],
                             'CLOSE': rate,
                             'EXPIRE': [dict(reason, required=True)], 'REOPEN': [dict(reason, label='해결되지 않은 내용', required=True)], 'CANCEL': [dict(reason, label='취소 사유', required=True)]}),
        commands=[
            dict(key='assign', label='배정 저장', title='담당자 배정', url='/api/v1/requests/{id}/assign', when=lambda p, d: d.get('can_assign'), version=True, choices=choices,
                 fields=[dict(key='assignee_id', label='담당자', type='select', choices='assignees', required=True)]),
            dict(key='issue', label='요청에 연결해 지급', title='자산 지급', url='', url_template='/api/v1/assets/{id}/actions', when=lambda p, d: d.get('status') == 'IN_PROGRESS' and (d['can_comment_internal'] or d.get('asset_action') in ('ISSUE', 'RETURN')) and _asset_manager(p),
                 note=lambda p, d: f"수령자: {display(d['requested_by'])}. 자산 지급 후에도 서비스 요청 완료는 별도로 기록합니다.", choices=choices,
                 constants=lambda p, d: {'action': 'ISSUE', 'person_id': d['requested_by']['id'], 'service_request_id': d['id'], 'expected_request_version': d['version']},
                 fields=[dict(key='asset_id', label='지급할 자산', type='select', choices='stock_assets', required=True, url_param=True),
                         dict(key='location', label='지급 후 위치', type='text', required=True), dict(key='reason', label='지급 사유', type='textarea', required=True)]),
            dict(key='take_back', label='요청에 연결해 반납', title='자산 반납', url='', url_template='/api/v1/assets/{id}/actions', choices=choices,
                 when=lambda p, d: d.get('status') == 'IN_PROGRESS' and (d['can_comment_internal'] or d.get('asset_action') in ('ISSUE', 'RETURN')) and _asset_manager(p) and d.get('asset_action') == 'RETURN',
                 note=lambda p, d: f"{display(d['requested_by'])}님이 사용 중인 자산입니다. 창고 관리 자산은 자산 화면에서 반납 창고를 고르고 이 요청에 연결하십시오.",
                 constants=lambda p, d: {'action': 'RETURN', 'service_request_id': d['id'], 'expected_request_version': d['version']},
                 fields=[dict(key='asset_id', label='반납할 자산', type='select', choices='held_assets', required=True, url_param=True),
                         dict(key='location', label='반납 후 위치', type='text', required=True), dict(key='reason', label='반납 사유', type='textarea', required=True)]),
            dict(key='comment', label='댓글 등록', title='댓글 작성', url='/api/v1/requests/{id}/comments', when=lambda p, d: True, version=True, choices=choices,
                 fields=[dict(key='body', label='댓글', type='textarea', required=True),
                         dict(key='visibility', label='공개 범위', type='select', choices='visibility', required=True, no_blank=True)]),
        ],
    )


def _incident():
    from .models import Comment, StatusHistory, Group, Membership, Asset, ConfigurationItem
    from .templatetags.desk_tags import state_label

    def serialize(o, p):
        d = s.ticket_data(p, o)
        d['requester_line'] = f"{display(d.get('requested_by')) or '-'} · {d['created_at'][:10]}"
        d['staff'] = s.staff(p, o)
        d['transition_actions'] = [a for a in d['allowed_actions'] if a != 'ASSIGN']
        o._screen_data = d
        return d

    def work_query(p):
        if not (s.group_ids(p) or s.manager(p)): s.fail('FORBIDDEN', '처리 권한이 없습니다.', 403)
        return s.ticket_query(p, True)
    modes = {
        'portal': dict(title=lambda p: '내 장애 요청', open_title=lambda p: '내 장애 요청 · 진행 중', description='장애를 등록하고 처리 상황을 확인하십시오.', query=lambda p: s.ticket_query(p, False),
                       page_scope='incidents', base='/portal/incidents', list_title='요청 목록'),
        'work': dict(title=lambda p: '장애 관리 목록', description='권한 범위 안의 모든 상태의 장애입니다.', query=work_query,
                     page_scope='incidents', base='/work/incidents', list_title='장애 목록'),
    }

    def sla_due(d):
        from .sla import goal_text
        return goal_text(d['sla']['resolution']) if d.get('sla') else '미적용'

    def tabs():
        def content(p, obj, params):
            d = obj._screen_data
            pairs = [('상세 내용', d['description'])]
            if d.get('resolution'): pairs.append(('해결 내용', d['resolution']))
            if d['staff'] and d.get('pending_reason'): pairs.append(('내부 대기 사유', d['pending_reason']))
            return dict(kind='pairs', pairs=pairs)

        def sla(p, obj, params):
            return dict(kind='template', template='desk/sla-card.html', ticket=obj._screen_data)

        def resources(p, obj, params):
            rows = obj._screen_data['resources']
            return dict(kind='table', columns=['유형', '이름'], empty='연결된 항목이 없습니다.', row_ids=[r['link_id'] for r in rows],
                        rows=[['자산' if r['resource_type'] == 'ASSET' else 'CI', r['name']] for r in rows])

        def comments(p, obj, params):
            rows = Comment.objects.filter(ticket=obj).select_related('author').order_by('created_at')
            if not obj._screen_data['staff']: rows = rows.filter(visibility='PUBLIC')
            return dict(kind='timeline', empty='아직 댓글이 없습니다.',
                        items=[dict(title=c.author.display_name, at=c.created_at.isoformat(), actor=None, internal=c.visibility == 'INTERNAL', text=c.body) for c in rows])

        def history(p, obj, params):
            internal = obj._screen_data['staff']
            rows = StatusHistory.objects.filter(ticket=obj).select_related('actor').order_by('created_at')
            return dict(kind='timeline', empty='처리 이력이 없습니다.',
                        items=[dict(title=(f'{state_label(h.from_status)} → ' if h.from_status else '') + state_label(h.to_status), at=h.created_at.isoformat(), actor=h.actor.display_name if h.actor_id else None,
                                    text=h.reason if internal else None) for h in rows])
        return {'content': ('장애 내용', content), 'sla': ('서비스 처리 목표', sla), 'resources': ('관련 자산 · CI', resources),
                'comments': ('댓글', comments), 'history': (HISTORY, history)}

    def resource_options(p):
        return ([dict(value=f'ASSET:{a.id}', label=f'자산 · {a.name}', extra={'resource_type': 'ASSET', 'resource_id': str(a.id)}) for a in s.resources_query(p, Asset)] +
                [dict(value=f'CI:{c.id}', label=f'CI · {c.name}', extra={'resource_type': 'CI', 'resource_id': str(c.id)}) for c in s.resources_query(p, ConfigurationItem)])

    def choices(p, obj):
        groups = Group.objects.filter(organization=p.organization, active=True)
        if not s.manager(p): groups = groups.filter(id=obj.group_id)
        assignees = []
        for g in groups:
            for m in tenancy.members(Membership.objects.filter(group=g, person__active=True, person__user__is_active=True), obj).select_related('person'):
                if 'AGENT' in s.roles(m.person):
                    assignees.append(dict(value=f'{g.id}:{m.person_id}', label=f'{g.name} / {m.person.display_name}', extra={'group_id': str(g.id), 'assignee_id': str(m.person_id)}))
        staff = s.staff(p, obj)
        return {'assignees': assignees, 'resources': resource_options(p) if staff else [],
                'linked': [dict(value=r['link_id'], label=f"{'자산' if r['resource_type'] == 'ASSET' else 'CI'} · {r['name']}") for r in obj._screen_data['resources']],
                'visibility': ([dict(value='INTERNAL', label='내부 · 담당자만 표시')] if staff else []) + [dict(value='PUBLIC', label='공개 · 요청자에게 표시')]}

    def create_choices(p):
        return {'resources': [dict(o, extra={'resources': [o['extra']]}) for o in resource_options(p)], 'levels': None}
    def levels_here(p):
        from .incident_rules import at_receipt
        return not at_receipt(p.organization, 'INCIDENT')
    from .incident_rules import can_answer_phone
    impact = [dict(value='1', label='높음 · 조직 전체'), dict(value='2', label='보통 · 일부 부서'), dict(value='3', label='낮음 · 개인 업무')]
    urgency = [dict(value='1', label='높음 · 업무 중단'), dict(value='2', label='보통 · 업무 지연'), dict(value='3', label='낮음 · 우회 가능')]
    reason = dict(key='reason', label='사유', type='textarea')
    editable = lambda p, d: d['staff'] and d.get('status') not in (None, 'CLOSED', 'CANCELLED', 'TRANSFERRED')
    return dict(
        object='INCIDENT', base='/portal/incidents', eyebrow='SERVICE OPERATIONS', title='장애', description='장애를 등록하고 처리 상황을 확인하십시오.',
        modes=modes, list_title='요청 목록', empty='표시할 장애가 없습니다.', page_scope='incidents',
        query=lambda p: s.ticket_query(p, False), serialize=serialize, list_serialize=lambda o, p: s.ticket_data(p, o, False), get=s.get_ticket,
        search=lambda q: Q(title__icontains=q) | Q(number__icontains=q), search_label='번호 · 제목',
        filter=dict(param='status', label='장애 상태', values=['NEW', 'ASSIGNED', 'IN_PROGRESS', 'PENDING', 'CLOSED', 'TRANSFERRED'], field='status', error='장애 상태를 확인하십시오.'),
        list_columns=['title', 'status', 'priority', 'assignee', 'group', 'sla_due', 'created_at'], link_sub='number', empty_values={'assignee': '미지정'},
        computed={'sla_due': ('SLA 해결 기한', sla_due)}, value_labels={'created_at': lambda v, d: v[:10]},
        heading=dict(eyebrow='number', title='title', subtitle='requester_line', badge='status'),
        sections=[dict(title='장애 내용', related='content'), dict(title='서비스 처리 목표', related='sla'),
                  dict(title='담당 정보', attributes=['group', 'assignee', 'priority']), dict(title='관련 자산 · CI', related='resources'),
                  dict(title='댓글', related='comments'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/incidents/{id}/transitions', field='action', allowed='transition_actions', label='업무 처리',
                     labels={'START': '접수', 'WAIT': '보류', 'RESUME': '보류 해제', 'RESOLVE': '처리완료', 'CLOSE': '종료', 'REOPEN': '재처리 요청'},
                     inputs={'START': [], 'WAIT': [dict(reason, label='보류 사유', required=True)], 'RESUME': [reason],
                             'RESOLVE': [dict(key='resolution', label='해결 내용', type='textarea', required=True), reason],
                             'CLOSE': [reason], 'REOPEN': [dict(reason, label='재처리 요청 사유', required=True)]}),
        commands=[
            dict(key='assign', label='배정 저장', title='담당자 배정', url='/api/v1/incidents/{id}/assign', when=lambda p, d: 'ASSIGN' in d['allowed_actions'], version=True, choices=choices,
                 fields=[dict(key='assignment', label='담당 그룹 / 담당자', type='select', choices='assignees', required=True, extra_only=True)]),
            dict(key='attach', label='연결', title='자산 · CI 연결', url='/api/v1/incidents/{id}/resources', section='resources', when=editable, version=True, choices=choices,
                 fields=[dict(key='resource', label='대상', type='select', choices='resources', required=True, extra_only=True)]),
            dict(key='detach', label='연결 해제', title='연결 해제', url='', url_template='/api/v1/incidents/{ticket}/resources/{id}', method='DELETE', section='resources', per_row=True,
                 when=lambda p, d: editable(p, d) and d['resources'], version=True, choices=choices,
                 fields=[dict(key='link', label='연결 항목', type='select', choices='linked', required=True, url_param=True)]),
            dict(key='comment', label='댓글 등록', title='댓글 작성', url='/api/v1/incidents/{id}/comments', when=lambda p, d: True, version=True, choices=choices,
                 fields=[dict(key='body', label='댓글', type='textarea', required=True),
                         dict(key='visibility', label='공개 범위', type='select', choices='visibility', required=True, no_blank=True)]),
        ],
        create=dict(allowed=lambda p: True, hints=True, url='/api/v1/incidents', title='장애 등록', eyebrow='NEW INCIDENT', button='장애 등록', link='+ 장애 등록',
                    description='발생한 현상을 알려주시면 담당자가 확인하겠습니다. 우선순위는 영향도와 긴급도를 기준으로 자동 계산됩니다.', choices=create_choices,
                    fields=[dict(key='title', label='제목', type='text', required=True), dict(key='description', label='상세 내용', type='textarea', required=True),
                            dict(key='impact', label='영향도', type='select', options=impact, required=True, number=True, asked=levels_here),
                            dict(key='urgency', label='긴급도', type='select', options=urgency, required=True, number=True, asked=levels_here),
                            dict(key='channel', label='접수 경로', type='select', required=True, no_blank=True, asked=can_answer_phone, options=[dict(value='SCREEN', label='화면'), dict(value='PHONE', label='전화로 받은 건')]),
                            dict(key='resource', label='관련 자산 또는 CI · 선택', type='select', choices='resources', extra_only=True)]),
    )


WORK_COLUMNS = ['작업지시', '순서', '작업그룹', '작업자', '상태', '시작 예정', '선행 작업']


def _work_rows(orders):
    """Table rows of the work orders of a record, in their order."""
    from .change_work import FOLLOW_UPS, LABELS, OUTCOMES
    from .templatetags.desk_tags import local_time
    return [[dict(text=f"{w['number']} · {w['title']}", url=f"/work/change-tasks/{w['id']}"), str(w['position']), w['group']['name'],
             display(w['assignee']) if w['assignee'] else '그룹 큐', LABELS.get(w['status'], w['status']) + (f" · {OUTCOMES[w['outcome']]}" if w['outcome'] else '') + (f"({FOLLOW_UPS[w['follow_up']]})" if w['follow_up'] else ''), local_time(w['planned_start']) or '-',
             ', '.join(f"{x['number']} ({LABELS[x['status']]})" for x in w['before']) or '-'] for w in orders]


def _change():
    from datetime import timedelta
    from django.utils import timezone
    from . import change_control as cc
    from .change_rules import GRADES, PARTS, at_receipt, listed, screen_data, valid_work, work_data
    from .change_steps import CHOICES as BACKOUT_CHOICES, KINDS as EMERGENCY_KINDS, member_choices, member_data, reviewed
    from .models import CabMember, ChangeFreeze, ConfigurationItem, Group, Person, PreApprovedChange, CHANGE_TYPES
    from .templatetags.desk_tags import change_label, local_time

    def local(value):
        from django.utils.dateparse import parse_datetime
        return timezone.localtime(parse_datetime(value)).strftime('%Y-%m-%d %H:%M') if value else ''

    def serialize(o, p):
        d = cc.change_data(p, o, True)
        d['heading_line'] = f"{d['number']} · {change_label(d['type'])} 변경"
        bits = [f"요청 {display(d['requested_by'])}", d['group']['name']]
        if d.get('assignee'): bits.append(f"담당 {display(d['assignee'])}")
        if d.get('problem'): bits.append(f"원인 문제 {d['problem']['number']}")
        if d.get('release'): bits.append(f"릴리스 {d['release']['number']}")
        d['subtitle'] = ' · '.join(bits)
        if d['not_started']: d['subtitle'] += ' · 예정 시작 전'
        d['planned_start_local'], d['planned_end_local'] = local(d['planned_start']), local(d['planned_end'])
        now = timezone.now()
        d['actual_start_local'] = local((o.actual_start or min(o.planned_start or now, now)).isoformat())
        screen_data(p, o, d)
        d['decide_by_local'] = local(d['decide_by'])
        d['outcome_default'] = d['deploy_outcome']  # what the deployment of its release came to
        d['cab_ids'] = [str(x.id) for x, _ in member_choices(o)] if d['confirms_cab'] else []
        o._screen_data = d
        return d

    def query(p):
        cc.require_staff(p)
        return cc.change_query(p)

    def get(p, ident):
        cc.require_staff(p)
        return cc.get_change(p, ident)

    def tabs():
        def risk(p, obj, params):
            d = obj._screen_data
            pairs = []
            if not d['graded']: pairs.append(('변경 등급', '변경계획에서 정합니다.'))
            elif all(k in d for k in ('risk', 'impact', 'likelihood')):
                pairs.append(('변경 등급', f"{GRADES[d['risk']]}등급"))
                pairs.append(('위험도', f"{change_label(d['risk'])} (영향도 {d['impact']} × 발생 가능성 {d['likelihood']}, 대상 CI {len(d['cis'])}개, CMDB 의존 포함 영향 CI {d['affected_cis']}개)"))
            if 'planned_start' in d and 'planned_end' in d:
                pairs.append(('작업 예정', f"{local_time(d['planned_start'])} ~ {local_time(d['planned_end'])}"))
            if d.get('actual_start'): pairs.append(('실제 작업', f"{local_time(d['actual_start'])} ~ {local_time(d['actual_end'])}"))
            if d.get('outcome'):
                pairs.append(('결과', ' · '.join(x for x in [change_label(d['outcome']), '복구 수행' if d.get('backout_performed') else '', d.get('outcome_notes') or ''] if x)))
            if d.get('review_notes'): pairs.append(('사후 검토', d['review_notes']))
            if d.get('pre_approved'): pairs.append(('허용된 작업', d['pre_approved']['name']))
            if d.get('emergency_kind'): pairs.append(('긴급 기준', f"{d['emergency_kind_label']} · {d['emergency_ref']}"))
            if d.get('emergency_reason'): pairs += [('긴급 사유', d['emergency_reason']), ('착수 보고', d['start_report'])]
            if d.get('first_completed_at') and d['approval_round'] and d.get('post_due_at'): pairs.append(('첫 처리완료', local_time(d['first_completed_at'])))
            if d.get('post_due_at') and d['status'] == 'POST_APPROVAL': pairs.append(('사후 결재 기한', local_time(d['post_due_at'])))
            if d.get('cab_review') is not None: pairs.append(('CAB 심의', ('예' if d['cab_review'] else '아니오') + (f" · 사유: {d['cab_skip_reason']}" if d.get('cab_skip_reason') else '')))
            if d.get('decide_by'): pairs.append(('되돌리기 결정 시각', local_time(d['decide_by'])))
            if d.get('backout_choice'): pairs.append(('되돌리기 결정', f"{d['backout_choice_label']} · {d['backout_reason']}" + (f" · 확인 {d['backout_confirmed_by']}" if d['backout_confirmed_by'] else ' · 변경 관리자 확인 전' if d['backout_choice'] == 'CONTINUE' else '')))
            if d.get('deploy_outcome'): pairs.append(('배포 결과', change_label(d['deploy_outcome'])))
            if d.get('freeze_override'): pairs.append(('동결 기간 진행 승인', f"{', '.join(d['freeze_override']['names'])} · {d['freeze_override']['by']}: {d['freeze_override']['reason']}"))
            if d.get('conflict_override'): pairs.append(('일정 충돌 승인', d['conflict_override']))
            if d.get('freezes'): pairs.append(('동결 기간과 겹침', ', '.join(f"{f['name']} ({local_time(f['starts_at'])} ~ {local_time(f['ends_at'])})" for f in d['freezes'])))
            if d.get('conflicts'): pairs.append(('같은 구성항목 일정 충돌', ', '.join(f"{x['number']} ({change_label(x['status'])})" for x in d['conflicts'])))
            return dict(kind='pairs', pairs=pairs) if pairs else None

        def plan(p, obj, params):
            d = obj._screen_data
            return dict(kind='pairs', pairs=[('변경 내용', d['description']), ('작업 계획', d['implementation_plan'] or '-'),
                                             ('복구 계획', d['backout_plan'] or '-'), ('시험 계획', d['test_plan'] or '-')])

        def approvals(p, obj, params):
            d = obj._screen_data
            if not d['approvals']: return None
            return dict(kind='timeline', empty='', note=f"{d['approval_round']}차 승인",
                        items=[dict(title=(f"{PARTS[a['part']]} · " if PARTS[a['part']] else '') + f"{display(a['approver'])} · {change_label(a['decision'])}", at=a['decided_at'], text=a.get('reason')) for a in d['approvals']])

        def cis(p, obj, params):
            return dict(kind='timeline', empty='대상 구성항목이 없습니다.',
                        items=[dict(title=f"{c['ci_no']} · {c['name']}", link=dict(url=f"/cis/{c['id']}", label='CI 보기 →')) for c in obj._screen_data['cis']])

        def history(p, obj, params):
            return dict(kind='timeline', empty='처리 이력이 없습니다.',
                        items=[dict(title=(f"{change_label(h['from'])} → " if h['from'] else '') + change_label(h['to']), at=h['at'], actor=h['actor'], text=h['reason'])
                               for h in cc.history_rows(p, 'CHANGE', obj)])

        def links(p, obj, params):
            from . import linked
            d = obj._screen_data
            items = []
            if d.get('problem'): items.append(linked.entry(p, 'PROBLEM', d['problem']['id'], '원인 문제'))
            if d.get('release'): items.append(linked.entry(p, 'RELEASE', d['release']['id'], '릴리스'))
            for x in d.get('conflicts') or []: items.append(linked.entry(p, 'CHANGE', x['id'], '일정이 겹치는 변경'))
            return dict(kind='timeline', empty='', items=items) if items else None
        def process(p, obj, params):
            d = obj._screen_data.get('process')
            if not d: return None
            f = d['flags']
            rules = [x for x, on in (('승인', f['approval']), ('작업·복구·시험 계획 필수', f['full_plan']), ('작업지시 필수' if d['work_order_mode'] == 'REQUIRED' else '작업지시 사용', d['uses_work_orders']),
                                      ('신속 처리', f['expedite']), ('사후 검토 필수', f['review_required']), ('대상 CI 필수', f['ci_required'])) if on]
            note = f"{d['type_name']} 변경 프로세스 · " + (', '.join(rules) or '추가 통제 없음')
            if d['uses_work_orders'] or d['work_orders']:
                done = sum(1 for w in d['work_orders'] if w['status'] in ('DONE', 'CANCELLED'))
                note += f" · 작업지시 {done}/{len(d['work_orders'])} 완료 (모두 완료·취소되어야 변경을 완료할 수 있습니다)"
            return dict(kind='table', note=note, columns=WORK_COLUMNS, rows=_work_rows(d['work_orders']),
                        empty='작업지시가 없습니다.' if d['uses_work_orders'] else '이 유형은 작업지시를 사용하지 않습니다.')

        def ci_updates(p, obj, params):
            d = obj._screen_data.get('process')
            if not d or not d['ci_updates']: return None
            labels = {'PENDING': '반영 예정', 'APPLIED': '반영됨', 'DISCARDED': '미반영', 'FAILED': '반영 실패'}
            rows = [[dict(text=f"{u['ci']['ci_no']} · {u['ci']['name']}", url=f"/cis/{u['ci']['id']}"), u['label'], _dash(u['current']), _dash(u['proposed']),
                     labels.get(u['status'], u['status']), ('현재 값이 계획 시점과 다름 · ' if u['drift'] else '') + (u['note'] or '')]
                    for u in d['ci_updates']]
            return dict(kind='table', note='변경이 성공 또는 부분 성공으로 종료되면 변경 값이 구성항목에 반영됩니다. 실패·반려·취소되면 반영하지 않습니다. 반영 실패는 구성 관리자가 다시 반영하거나 반영하지 않음으로 정리합니다.',
                        columns=['구성항목', '속성', '현재 값', '변경 값', '상태', '비고'], rows=rows, empty='')
        return {'risk': ('위험 · 일정', risk), 'plan': ('변경 내용 · 계획', plan), 'approvals': ('승인 현황', approvals),
                'cis': ('대상 구성항목', cis), 'process': ('유형별 프로세스 · 작업지시', process), 'ci_updates': ('구성정보 변경(예정)', ci_updates),
                'links': ('관련 기록', links), 'history': (HISTORY, history)}

    def choices(p, obj):
        from . import change_work as cw
        from .permissions import people_with
        members = Person.objects.filter(organization=p.organization, membership__group_id=obj.group_id, active=True, user__is_active=True).order_by('profile__full_name').distinct()
        from .change_work import CI_FIELDS
        keys = set()
        for attrs in s.resources_query(p, ConfigurationItem).exclude(attributes={}).values_list('attributes', flat=True)[:500]:
            keys.update(k for k in (attrs or {}) if isinstance(k, str))
        # CMDB attributes (ci.attributes, the "속성" table of the CI); no-code extension attributes are not change-planned
        extension = [dict(value=f'attributes.{k}', label=f'속성 {k} (CMDB)') for k in sorted(keys)[:100]]
        from .change_rules import refused_as_self
        return {'allowed_work': [dict(value=str(w.id), label=f'{w.name} (~{w.valid_until:%Y-%m-%d})') for w in valid_work(p.organization)],
                'approvers': [dict(value=str(x.id), label=x.display_name) for x in people_with(p.organization, 'change.manage').exclude(id=obj.requested_by_id).order_by('profile__full_name') if not refused_as_self(x, obj)],
                'cab_members': [dict(value=str(x.id), label=x.display_name + (f' (대리, 위원 {m.display_name})' if m.id != x.id else '')) for x, m in member_choices(obj)] if obj._screen_data['confirms_cab'] else [],
                'planned_items': [dict(value=i, label=label) for i, label in {u['ci']['id']: f"{u['ci']['ci_no']} · {u['ci']['name']}" for u in (obj._screen_data.get('process') or {}).get('ci_updates', []) if u['status'] == 'PENDING'}.items()],
                'ci_targets': lookups.options(p, 'ci'),
                'ci_attributes': [dict(value=k, label=v) for k, v in CI_FIELDS.items()] + extension,
                'ci_planned': [dict(value=f"{u['ci']['id']}|{u['attribute']}", label=f"{u['ci']['ci_no']} · {u['label']} → {u['proposed']}",
                                    extra={'ci_id': u['ci']['id'], 'attribute': u['attribute']})
                               for u in (obj._screen_data.get('process') or {}).get('ci_updates', []) if u['status'] == 'PENDING'],
                'ci_failed': cw.failed_choices(p, change=obj),
                'assignees': [dict(value=str(x.id), label=x.display_name) for x in members],
                'add_cis': lookups.options(p, 'ci', not_in_change=str(obj.id)),
                'linked_cis': [dict(value=c['id'], label=f"{c['ci_no']} · {c['name']}") for c in obj._screen_data['cis']]}

    def create_choices(p):
        return {'groups': [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')],
                'problems': [dict(value=str(x.id), label=f'{x.number} · {x.title}') for x in cc.problem_query(p).exclude(status__in=['CLOSED', 'CANCELLED']).order_by('-created_at')[:100]],
                'cis': lookups.options(p, 'ci')}

    def list_extras(p):
        start = timezone.localtime().replace(hour=0, minute=0, second=0, microsecond=0)
        scheduled, frozen = cc.schedule(p, start)
        rows = [['동결', f.name, local_time(f.starts_at), local_time(f.ends_at)] for f in frozen]
        rows += [[change_label(x.status), f'{x.number} · {x.title}', local_time(x.planned_start), local_time(x.planned_end)] for x in scheduled]
        sections = [dict(title='변경 일정 (오늘부터 14일)', related=dict(kind='table', columns=['구분', '내용', '시작', '종료'], rows=rows, empty='예정된 변경과 동결 기간이 없습니다.'))]
        commands = []

        def decision(row, title, url, text):
            return dict(key=f'agree_{str(row.id)[:8]}', label='확인', title=title, note=text, url=url, constants=json.dumps({'expected_version': row.row_version}),
                        inputs=[dict(key='decision', label=f'요청한 내용 · {text}', type='select', options=[dict(value='APPROVE', label='승인'), dict(value='REJECT', label='반려')], required=True),
                                dict(key='reason', label='의견 (반려는 필수)', type='text')])

        def services():
            from .objects import fields
            field = next((f for f in fields(p.organization, 'CHANGE') if f['key'] == 'service'), None)
            from .domains import options
            return [dict(value=o['code'], label=o['label']) for o in options(p, field or {}) or []]
        if cc.change_manager(p):
            freezes = ChangeFreeze.objects.filter(organization=p.organization).order_by('-starts_at')[:20]
            sections.append(dict(title='변경 동결 기간', add=['freeze'], related=dict(kind='table', columns=['이름', '기간', '적용'], empty='등록된 동결 기간이 없습니다.',
                                                                      rows=[[f.name, f'{local_time(f.starts_at)} ~ {local_time(f.ends_at)}', '적용' if f.active else '중지'] for f in freezes])))
            commands.append(dict(key='freeze', label='동결 기간 등록', title='변경 동결 기간 등록', url='/api/v1/change-freezes', constants=json.dumps({'expected_version': 0}),
                                 inputs=[dict(key='name', label='이름', type='text', required=True), dict(key='starts_at', label='시작', type='datetime', required=True),
                                         dict(key='ends_at', label='종료', type='datetime', required=True), dict(key='reason', label='사유', type='text', required=True),
                                         dict(key='active', label='적용', type='checkbox', value=True)]))
            works = list(PreApprovedChange.objects.filter(organization=p.organization).order_by('name')[:100])
            if works or listed(p.organization):
                sections.append(dict(title='단순 변경 허용 목록', add=['allowed_new'], edit=[[f'allowed_{str(w.id)[:8]}', f'agree_{str(w.id)[:8]}'] for w in works], related=dict(kind='table', columns=['작업', '설명', '유효 기간', '사용', '승인'], empty='등록된 작업이 없습니다. 워크플로우의 접수 단계에서 "허용 목록에 있는 작업만"을 고르면 이 목록에 있는 작업만 단순 변경으로 접수할 수 있습니다.',
                                                                             rows=[[w.name, w.description or '-', f'{w.valid_from} ~ {w.valid_until}', '사용' if w.active else '중지', f'{w.proposed_by.display_name} 요청 · 승인 대기' if w.pending is not None else '-'] for w in works])))

                def work_inputs(w=None):
                    value = work_data(w) if w else dict(active=True)
                    return [dict(f, value=value.get(f['key'])) for f in (
                        dict(key='name', label='작업 이름', type='text', required=True), dict(key='description', label='설명', type='textarea'),
                        dict(key='implementation_plan', label='작업 계획 · 접수하면 변경에 채워집니다', type='textarea'), dict(key='backout_plan', label='복구 계획 · 접수하면 변경에 채워집니다', type='textarea'),
                        dict(key='valid_from', label='유효 시작일', type='date', required=True), dict(key='valid_until', label='유효 종료일', type='date', required=True),
                        dict(key='active', label='사용', type='checkbox'), dict(key='reason', label='승인 근거 · 변경 사유', type='text', required=True))]
                commands.append(dict(key='allowed_new', label='작업 등록', title='단순 변경 허용 목록 등록', url='/api/v1/pre-approved-changes', constants=json.dumps({'expected_version': 0}), inputs=work_inputs()))
                commands += [dict(key=f'allowed_{str(w.id)[:8]}', label='저장', title=f'허용된 작업 · {w.name}', url=f'/api/v1/pre-approved-changes/{w.id}', constants=json.dumps({'expected_version': w.row_version}), inputs=work_inputs(w)) for w in works if w.pending is None]
                commands += [decision(w, f'허용된 작업 승인 · {w.name}', f'/api/v1/pre-approved-changes/{w.id}', f"유효 기간 {w.pending['valid_from']} ~ {w.pending['valid_until']}, {'사용' if w.pending['active'] else '중지'}. 사유: {w.pending.get('reason') or '-'}") for w in works if w.pending is not None and w.proposed_by_id != p.id]
            seats = list(CabMember.objects.filter(organization=p.organization).select_related('person', 'deputy', 'proposed_by').order_by('service', 'created_at')[:200])
            if seats or reviewed(p.organization, 'change.cab_members') or listed(p.organization):
                from .duties import PROCESS_MANAGERS
                deputies = {str(x.id): x.display_name for x in Person.objects.filter(organization=p.organization, id__in=[m.pending['deputy_id'] for m in seats if m.pending and m.pending['deputy_id']])}

                def staff(chosen=()): return lookups.options(p, 'person', chosen, permissions=[*PROCESS_MANAGERS, 'service.work'])
                sections.append(dict(title='CAB 위원과 대리자', add=['cab_new'], edit=[[f'cab_{str(m.id)[:8]}', f'agree_{str(m.id)[:8]}'] for m in seats], related=dict(kind='table', columns=['대상 서비스', '위원', '대리자', '사용', '승인'], empty='등록된 위원이 없습니다. CAB 작업그룹의 구성원이 심의합니다.',
                                                                          note='대상 서비스를 비우면 모든 변경에 참여합니다. 위원이 부재 위임 중이거나 변경의 등록자·담당자이면 대리자가 심의합니다.',
                                                                          rows=[[m.service or '모든 서비스', m.person.display_name, m.deputy.display_name if m.deputy_id else '-', '사용' if m.active else '중지',
                                                                                 f'{m.proposed_by.display_name} 요청 · 승인 대기' if m.pending is not None else '-'] for m in seats])))

                def seat_inputs(m=None):
                    first = [] if m else [dict(key='service', label='대상 서비스 · 비우면 모든 변경', type='select', options=services()), dict(key='person_id', label='위원', type='select', options=staff(), required=True)]
                    return first + [dict(key='deputy_id', label='대리자', type='select', options=staff([m.deputy] if m else []), value=str(m.deputy_id or '') if m else ''),
                                    dict(key='active', label='사용', type='checkbox', value=m.active if m else True), dict(key='reason', label='사유', type='text', required=True)]
                commands.append(dict(key='cab_new', label='위원 등록', title='CAB 위원 등록', url='/api/v1/cab-members', constants=json.dumps({'expected_version': 0}), inputs=seat_inputs()))
                commands += [dict(key=f'cab_{str(m.id)[:8]}', label='저장', title=f"CAB 위원 · {m.service or '모든 서비스'} · {m.person.display_name}", url=f'/api/v1/cab-members/{m.id}', constants=json.dumps({'expected_version': m.row_version}), inputs=seat_inputs(m)) for m in seats if m.pending is None]
                commands += [decision(m, f'CAB 위원 승인 · {m.person.display_name}', f'/api/v1/cab-members/{m.id}', f"{'사용' if m.pending['active'] else '중지'}, 대리자 {deputies.get(m.pending['deputy_id'], '없음')}. 사유: {m.pending.get('reason') or '-'}") for m in seats if m.pending is not None and m.proposed_by_id != p.id]
            from . import change_work as cw
            from .models import ProcessVariant
            cw.ensure(p.organization)
            names = {'approval': '승인', 'full_plan': '작업·복구·시험 계획 필수', 'work_orders': '작업지시 사용', 'expedite': '신속 처리(동결 예외·조기 착수)',
                     'review_required': '사후 검토 필수', 'ci_required': '대상 CI 필수'}
            variants = list(ProcessVariant.objects.filter(organization=p.organization, object_key='CHANGE').order_by('value'))
            sections.append(dict(title='변경 유형별 프로세스', edit=[[f'variant_{v.value.lower()}'] for v in variants], related=dict(kind='table', columns=['유형', '값', *names.values(), '사용'], empty='',
                note='유형마다 승인·계획·작업지시·사후 검토 통제를 켜고 끕니다. 진행 중인 변경에도 다음 단계부터 적용됩니다.',
                rows=[[v.name, v.value, *['예' if getattr(v, k) else '-' for k in names], '사용' if v.active else '중지'] for v in variants])))
            for v in variants:
                commands.append(dict(key=f'variant_{v.value.lower()}', label='저장', title=f'{v.name} 변경 프로세스 설정', url=f'/api/v1/process-variants/{v.id}',
                                     constants=json.dumps({'expected_version': v.row_version}),
                                     inputs=[dict(key='name', label='유형 이름', type='text', required=True, value=v.name),
                                             *[dict(key=k, label=label, type='checkbox', value=getattr(v, k)) for k, label in names.items()],
                                             dict(key='reason', label='변경 사유', type='text', required=True)]))
        return dict(sections=sections, commands=commands)
    levels = [dict(value='1', label='낮음'), dict(value='2', label='보통'), dict(value='3', label='높음')]
    schedule = [dict(key='planned_start', label='작업 시작', type='datetime', default='planned_start_local'), dict(key='planned_end', label='작업 종료', type='datetime', default='planned_end_local'),
                dict(key='override_reason', label='일정 충돌 시 진행 사유 (변경 관리자)', type='text', when='freeze_by_type'),
                dict(key='override_reason', label='일정 충돌·동결 기간에 진행하는 사유 (변경 관리자)', type='text', when='freeze_by_manager'),
                *[dict(key='decide_by', label=f'되돌리기 결정 시각{text} · 이 시각이 지나도 끝나지 않으면 계속할지 복구할지 정합니다', type='datetime', default='decide_by_local', **more)
                  for text, more in ((' (필수)', dict(when='need_decide_by', required=True)), ('', dict(when='may_decide_by', null_empty=True)))]]
    skip = dict(key='cab_skip_reason', label='CAB 심의를 하지 않는 사유 (변경 등급 1·2등급은 필수)', type='textarea', when='ask_skip_reason', default='cab_skip_reason', show_for='cab_review:N')
    plans = [dict(key='implementation_plan', label='작업 계획 (필수)', type='textarea', default='implementation_plan'), dict(key='backout_plan', label='복구 계획 (필수)', type='textarea', default='backout_plan'),
             dict(key='test_plan', label='시험 계획 (일반·긴급 변경은 필수)', type='textarea', default='test_plan')]
    reason = dict(key='reason', label='사유', type='text')
    type_options = [dict(value=t, label=change_label(t)) for t in ('NORMAL', 'EMERGENCY', 'STANDARD')]
    cab = dict(key='cab_review', label='CAB 심의 여부', type='radio', options=[dict(value='Y', label='예'), dict(value='N', label='아니오')], required=True, when='ask_cab', default='cab_answer')

    def approval_note(d):
        if d.get('line_name'): return f"결재선 '{d['line_name']}'에 따라 승인을 요청합니다. CAB 심의를 묻는 경우에는 답에 따라 결재선이 달라질 수 있습니다."
        named, every = d['name_approvers'], '1등급은 전원, 2·3등급은 과반'
        if d['ask_cab']:
            suggested = f" 변경 등급은 {d['grade']}등급이고 CAB 심의의 기본값은 '{'예' if d['grade'] < 3 else '아니오'}'이며 바꿀 수 있습니다."
            if named: return f"계획을 마치고 승인자에게 승인을 요청합니다. CAB 심의가 '예'이면 CAB({every})도 함께 승인합니다.{suggested}"
            return f"CAB 심의가 '예'이면 변경 관리자와 CAB({every})에, '아니오'이면 변경 관리자에게 승인을 요청합니다.{suggested}"
        if named: return '계획을 마치고 승인자에게 승인을 요청합니다.'
        if d['cab_off']: return '변경 관리자에게 승인을 요청합니다.'
        return '위험도에 따라 변경 관리자와 CAB에 승인을 요청합니다. 하: 변경 관리자, 중: 변경 관리자와 CAB 과반, 상: 변경 관리자와 CAB 전원.'

    type_details = [dict(key='pre_approved_id', label='허용된 작업 (단순 변경은 필수)', type='select', choices='allowed_work', when='ask_listed', default='pre_approved_id', source='pre_approved_id', show_for='type:STANDARD'),
                    dict(key='emergency_kind', label='긴급 기준 (긴급 변경은 필수)', type='select', options=[dict(value=k, label=v) for k, v in EMERGENCY_KINDS.items()], when='ask_criteria', default='emergency_kind', show_for='type:EMERGENCY'),
                    dict(key='emergency_ref', label='원인이 된 장애 번호 또는 근거 (긴급 변경은 필수)', type='text', when='ask_criteria', default='emergency_ref', show_for='type:EMERGENCY'),
                    dict(key='emergency_reason', label='긴급 사유 (긴급 변경은 필수)', type='textarea', when='ask_start', default='emergency_reason', show_for='type:EMERGENCY'),
                    dict(key='start_report', label='착수 보고 · 누구에게, 언제 (긴급 변경은 필수)', type='textarea', when='ask_start', default='start_report', show_for='type:EMERGENCY')]
    settle = [dict(key='type', label='변경 유형', type='select', options=type_options, when='ask_type', default='type', required=True, no_blank=True), *type_details]
    return dict(
        object='CHANGE', base='/work/changes', eyebrow='CHANGE MANAGEMENT', title='변경 관리 목록',
        description='변경 요청의 위험 평가, 승인, 작업 일정, 결과와 사후 검토를 관리합니다. 배포는 작업지시에서 등록된 Jenkins·GitHub 파이프라인으로 실행할 수 있습니다.',
        links=[('/work/changes/calendar', '변경 달력 →'), ('/work/releases', '릴리스 →')], list_extras=list_extras,
        list_title='변경 목록', empty='등록된 변경 요청이 없습니다.', page_scope='change_page',
        query=query, serialize=serialize, list_serialize=lambda o, p: cc.change_data(p, o), get=get,
        search=lambda q: Q(title__icontains=q) | Q(number__icontains=q), search_label='번호 · 제목',
        filters=[dict(param='status', label='상태', values=['DRAFT', 'ASSESSMENT', 'APPROVAL', 'SCHEDULED', 'IMPLEMENTING', 'POST_APPROVAL', 'REVIEW', 'CLOSED', 'CANCELLED'],
                      field='status', error='상태를 확인하십시오.', labels=change_label),
                 dict(param='type', label='유형', values=list(CHANGE_TYPES), field='type', error='유형을 확인하십시오.', labels=change_label),
                 dict(param='risk', label='위험도', values=['LOW', 'MEDIUM', 'HIGH'], field='risk', error='위험도를 확인하십시오.', labels=change_label)],
        list_columns=['title', 'type', 'risk', 'status', 'planned_start', 'group', 'assignee'], link_sub='number',
        value_labels={'type': lambda v, d: change_label(v), 'risk': lambda v, d: change_label(v) if d.get('graded', True) else '-', 'status': lambda v, d: change_label(v),
                      'planned_start': lambda v, d: local_time(v)},
        heading=dict(eyebrow='heading_line', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='위험 · 일정', related='risk'), dict(title='변경 내용 · 계획', related='plan'), dict(title='승인 현황', related='approvals'),
                  dict(title='대상 구성항목', related='cis'), dict(title='유형별 프로세스 · 작업지시', related='process'),
                  dict(title='구성정보 변경(예정)', related='ci_updates'), dict(title='관련 기록', related='links'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/changes/{id}/actions', field='action', allowed='allowed_actions', label='변경 처리',
                     decision=dict(url='/api/v1/changes/{id}/decision', allowed='can_decide'), blocked={'COMPLETE': 'complete_blocked'},
                     labels={'SUBMIT': '접수', 'REQUEST_APPROVAL': '계획완료', 'SCHEDULE': '계획완료', 'APPROVE': '승인', 'REJECT': '반려', 'RESCHEDULE': '일정 변경', 'REPLAN': '계획 변경', 'DECIDE': '되돌리기 결정', 'CONFIRM_CONTINUE': '계속 진행 확인',
                             'COMPLETE': '처리완료', 'CLOSE': '검토완료', 'CANCEL': '변경 취소'},
                     notes={'REQUEST_APPROVAL': approval_note, 'SCHEDULE': lambda d: '승인 단계가 없는 변경입니다. 계획을 마치면 바로 처리 단계가 됩니다.',
                            'REPLAN': lambda d: '변경계획으로 돌아가고 남은 결재를 회수합니다. 계획을 고친 뒤 [계획완료]로 다시 진행합니다. 등록한 작업지시는 그대로 남습니다.',
                            'DECIDE': lambda d: '계속을 고르면 변경 관리자가 확인해야 처리완료할 수 있습니다. 복구를 고르면 복구 계획으로 원복 작업지시를 추가합니다.',
                            'CONFIRM_CONTINUE': lambda d: f"담당자가 계속 진행하기로 했습니다. 사유: {d['backout_reason']}",
                            'APPROVE': lambda d: f"CAB 심의를 하지 않는 사유: {d['cab_skip_reason']}" if d.get('cab_skip_reason') else '승인하면 아래 위원에게 CAB 심의를 요청합니다.' if d.get('confirms_cab') else ''},
                     inputs={'SUBMIT': [*settle, dict(reason, label='접수 의견')], 'APPROVE': [dict(key='cab_ids', label='CAB 위원 확정 (복수 선택)', type='multiselect', choices='cab_members', default='cab_ids', when='confirms_cab'), dict(reason, label='의견')], 'REJECT': [dict(reason, label='반려 사유', required=True)],
                             'REQUEST_APPROVAL': [*plans, dict(key='approver_ids', label='승인자 (복수 선택, 위험도 높음은 2명 이상)', type='multiselect', choices='approvers', required=True, when='name_approvers'), cab, skip, *schedule, reason],
                             'REPLAN': [dict(reason, label='변경 사유 (필수)', required=True)], 'CONFIRM_CONTINUE': [dict(reason, label='의견')],
                             'DECIDE': [dict(key='backout_choice', label='결정', type='radio', options=[dict(value=k, label=v) for k, v in BACKOUT_CHOICES.items()], required=True), dict(reason, label='사유 (필수)', type='textarea', required=True)],
                             'SCHEDULE': [*plans, *schedule, reason], 'RESCHEDULE': [*schedule, dict(reason, label='사유 (필수)', required=True)],
                             'COMPLETE': [dict(key='outcome', label='결과', type='select', options=[dict(value='SUCCESSFUL', label='성공'), dict(value='PARTIAL', label='부분 성공'), dict(value='FAILED', label='실패')], required=True, no_blank=True, default='outcome_default'),
                                          dict(key='apply_ci_ids', label='값을 반영할 구성항목 (복수 선택) · 고르지 않은 항목은 반영하지 않습니다', type='multiselect', choices='planned_items', when='ask_items', show_for='outcome:PARTIAL'),
                                          dict(key='actual_start', label='실제 작업 시작 (작업지시가 있으면 가장 이른 작업 시작)', type='datetime', default='actual_start_local'),
                                          dict(key='backout_performed', label='복구(백아웃) 수행', type='checkbox'),
                                          dict(key='outcome_notes', label='결과 설명 (실패·부분 성공 시 필수)', type='textarea'), reason],
                             'CLOSE': [dict(key='review_notes', label='사후 검토 의견 (실패·부분 성공·긴급 변경은 필수)', type='textarea'), reason],
                             'CANCEL': [dict(reason, label='사유 (필수)', required=True)]}),
        edit=dict(when='can_edit', method='POST', url='/api/v1/changes/{id}/update', title='계획 · 일정 수정', button='수정 저장',
                  fields=[dict(key='type', label='유형', type='select', options=[dict(value=t, label=change_label(t)) for t in CHANGE_TYPES], required=True, no_blank=True),
                          dict(key='impact', label='영향도', type='select', options=levels, required=True, no_blank=True, number=True),
                          dict(key='likelihood', label='발생 가능성', type='select', options=levels, required=True, no_blank=True, number=True),
                          dict(key='implementation_plan', label='작업 계획', type='textarea'), dict(key='backout_plan', label='복구 계획', type='textarea'),
                          dict(key='test_plan', label='시험 계획', type='textarea'),
                          dict(key='planned_start', label='작업 시작 예정', type='datetime', source='planned_start_local'),
                          dict(key='planned_end', label='작업 종료 예정', type='datetime', source='planned_end_local'),
                          *type_details, dict(key='reason', label='유형을 바꾸는 사유', type='text')]),
        commands=[
            dict(key='assign', label='배정 저장', title='담당자 배정', url='/api/v1/changes/{id}/assign', when=lambda p, d: d.get('can_assign'), version=True, choices=choices,
                 fields=[dict(key='assignee_id', label='담당자', type='select', choices='assignees', null_empty=True)]),
            dict(key='add_ci', section='cis', label='추가', title='구성항목 추가', url='/api/v1/changes/{id}/cis', when=lambda p, d: d.get('can_change_ci'), version=True, choices=choices,
                 fields=[dict(key='ci_id', label='구성항목', type='select', choices='add_cis', required=True)]),
            dict(key='remove_ci', section='cis', label='제외', title='구성항목 제외', url='/api/v1/changes/{id}/cis', when=lambda p, d: d.get('can_change_ci') and d.get('cis'), version=True,
                 choices=choices, constants=lambda p, d: {'remove': True},
                 fields=[dict(key='ci_id', label='구성항목', type='select', choices='linked_cis', required=True)]),
            dict(key='wo_ci', section='cis', button='구성정보 변경 등록', label='변경 값 저장', title='구성정보 변경 등록', url='/api/v1/changes/{id}/ci-updates', version=True, choices=choices,
                 when=lambda p, d: (d.get('process') or {}).get('can_plan_ci'),
                 note='현재 값과 변경 값을 비교해 임시 저장합니다. 변경이 성공으로 종료될 때 구성항목에 반영됩니다. 상태 값은 ACTIVE·INACTIVE·RETIRED 중 하나입니다.',
                 fields=[dict(key='ci_id', label='구성항목', type='select', choices='ci_targets', required=True),
                         dict(key='attribute', label='속성', type='select', choices='ci_attributes', required=True, no_blank=True),
                         dict(key='value', label='변경 값', type='text', required=True)]),
            dict(key='wo_ci_remove', section='cis', button='구성정보 변경 철회', label='철회', title='구성정보 변경 철회', url='/api/v1/changes/{id}/ci-updates', version=True, choices=choices,
                 when=lambda p, d: (d.get('process') or {}).get('can_plan_ci') and any(u['status'] == 'PENDING' for u in d['process']['ci_updates']),
                 constants=lambda p, d: {'remove': True},
                 fields=[dict(key='wo_ci_planned', label='예정된 변경', type='select', choices='ci_planned', required=True, extra_only=True)]),
            _failed_command(lambda p, d: any(u['status'] == 'FAILED' for u in (d.get('process') or {}).get('ci_updates', [])), choices),
        ],
        create=dict(allowed=lambda p: cc.staff(p), url='/api/v1/changes', title='변경 등록', eyebrow='CHANGE MANAGEMENT', button='변경 등록', link='+ 변경 등록',
                    description='등록하면 접수 단계가 시작됩니다. 변경 관리자가 상세 화면에서 [접수]를 누르면 변경계획을 작성합니다.', choices=create_choices,
                    fields=[dict(key='title', label='제목', type='text', required=True), dict(key='description', label='변경 내용 · 사유', type='textarea', required=True),
                            dict(key='type', label='유형', type='select', no_blank=True, required=True, asked=lambda p: not at_receipt(p.organization),
                                 options=[dict(value='NORMAL', label='일반 · 승인 · 작업지시'), dict(value='STANDARD', label='단순 · 사전 승인'), dict(value='EMERGENCY', label='긴급 · 신속 승인 · 사후 검토')]),
                            dict(key='impact', label='영향도', type='select', options=levels, required=True, number=True, asked=plans_early),
                            dict(key='likelihood', label='발생 가능성', type='select', options=levels, required=True, number=True, asked=plans_early),
                            dict(key='group_id', label='담당 그룹', type='select', choices='groups', required=True, no_blank=True, asked=lambda p: names_group(p, 'CHANGE')),
                            dict(key='problem_id', label='원인 문제 · 선택', type='select', choices='problems', null_empty=True),
                            dict(key='ci_ids', label='대상 구성항목 (복수 선택)', type='multiselect', choices='cis'),
                            dict(key='implementation_plan', label='작업 계획', type='textarea', asked=plans_early), dict(key='backout_plan', label='복구(백아웃) 계획', type='textarea', asked=plans_early),
                            dict(key='test_plan', label='시험 계획', type='textarea', asked=plans_early)]),
    )



def names_group(p, key):
    """Does the form that registers a problem or a change ask the group, or does [접수] (C-04)?"""
    from .stage_actions import profile
    return profile(p.organization, key)['group_at'] == 'REGISTER'


def plans_early(p):
    from .stage_actions import profile
    return profile(p.organization, 'CHANGE')['plan_at'] == 'REGISTER'


def _problem():
    from . import change_control as cc
    from .models import Group, Person
    from .templatetags.desk_tags import change_label, state_label

    def serialize(o, p):
        d = cc.problem_data(p, o, True)
        bits = [f"P{d['priority']}", d['group']['name']]
        if d.get('assignee'): bits.append(display(d['assignee']))
        bits.append(f"등록 {display(d['created_by'])}")
        d['subtitle'] = ' · '.join(bits)
        o._screen_data = d
        return d

    def query(p):
        cc.require_staff(p)
        return cc.problem_query(p)

    def get(p, ident):
        cc.require_staff(p)
        return cc.get_problem(p, ident)

    def tabs():
        def content(p, obj, params):
            d = obj._screen_data
            return dict(kind='pairs', pairs=[('현상 · 영향', d['description']), ('근본 원인', d['root_cause'] or '-'),
                                             ('임시 해결책', d['workaround'] or '-'), ('해결 내용', d['resolution'] or '-'),
                                             *([('해결 구분', d['resolution_kind_label'])] if d.get('resolution_kind') else []),
                                             *([('재발 관찰 종료 예정', d['observed_until'][:10])] if d.get('observed_until') else []),
                                             *([('위험 수용 재검토일', d['review_on'])] if d.get('review_on') else [])])

        def incidents(p, obj, params):
            return dict(kind='timeline', empty='연결된 장애가 없습니다.',
                        items=[dict(title=f"{i['number']} · {i['title']} · {state_label(i['status'])}", link=dict(url=f"/work/incidents/{i['id']}", label='장애 보기 →'))
                               for i in obj._screen_data['incidents']])

        def changes(p, obj, params):
            return dict(kind='timeline', empty='연결된 변경이 없습니다. 변경 관리에서 이 문제를 원인으로 지정해 등록하십시오.',
                        items=[dict(title=' · '.join(x for x in [c['number'], c['title'], change_label(c['status']), change_label(c['outcome']) if c.get('outcome') else ''] if x),
                                    link=dict(url=f"/work/changes/{c['id']}", label='변경 보기 →')) for c in obj._screen_data['changes']])

        def history(p, obj, params):
            return dict(kind='timeline', empty='처리 이력이 없습니다.',
                        items=[dict(title=(f"{change_label(h['from'])} → " if h['from'] else '') + change_label(h['to']), at=h['at'], actor=h['actor'], text=h['reason'])
                               for h in cc.history_rows(p, 'PROBLEM', obj)])
        return {'content': ('문제 내용', content), 'incidents': ('관련 장애', incidents), 'changes': ('변경 요청', changes), 'history': (HISTORY, history)}

    def choices(p, obj):
        members = Person.objects.filter(organization=p.organization, membership__group_id=obj.group_id, active=True, user__is_active=True).order_by('profile__full_name').distinct()
        incidents = s.ticket_query(p, True).exclude(status__in=['CLOSED', 'CANCELLED', 'TRANSFERRED']).exclude(problem_links__problem=obj).order_by('-created_at')[:100]
        return {'assignees': [dict(value=str(x.id), label=x.display_name) for x in members],
                'incidents': [dict(value=str(t.id), label=f'{t.number} · {t.title}') for t in incidents]}

    def create_choices(p):
        from .itsm_rules import lowest
        names = ['매우 높음', '높음', '보통', '낮음', '매우 낮음'][:lowest(p.organization, 'INCIDENT')]
        return {'groups': [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')],
                'incidents': [dict(value=str(t.id), label=f'{t.number} · {t.title}') for t in s.ticket_query(p, True).exclude(status__in=['CLOSED', 'CANCELLED', 'TRANSFERRED']).order_by('-created_at')[:100]],
                'priorities': [dict(value=str(n), label=f'P{n} · {name}') for n, name in enumerate(names, 1)]}

    def levels_here(p):
        from .incident_rules import at_receipt
        return not at_receipt(p.organization, 'PROBLEM')
    reason = dict(key='reason', label='사유', type='text')
    required_reason = dict(reason, label='사유 (필수)', required=True)
    return dict(
        object='PROBLEM', base='/work/problems', eyebrow='PROBLEM MANAGEMENT', title='문제 관리 목록',
        description='반복되거나 영향이 큰 장애의 근본 원인을 분석하고, 알려진 오류와 임시 해결책을 관리합니다.',
        links=[('/work/changes', '변경 관리 →')], list_title='문제 목록', empty='등록된 문제가 없습니다.', page_scope='problem_page',
        query=query, serialize=serialize, list_serialize=lambda o, p: cc.problem_data(p, o), get=get,
        search=lambda q: Q(title__icontains=q) | Q(number__icontains=q), search_label='번호 · 제목',
        filters=[dict(param='status', label='상태', values=['NEW', 'ANALYSIS', 'KNOWN_ERROR', 'RESOLVED', 'CLOSING', 'CLOSED', 'CANCELLED'],
                      field='status', error='상태를 확인하십시오.')],
        list_columns=['title', 'status', 'priority', 'group', 'assignee', 'created_at'], link_sub='number', empty_values={'assignee': '미지정'},
        value_labels={'priority': lambda v, d: f'P{v}', 'created_at': lambda v, d: v[:10]},
        heading=dict(eyebrow='number', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='문제 내용', related='content'), dict(title='관련 장애', related='incidents'),
                  dict(title='변경 요청', related='changes'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/problems/{id}/actions', field='action', allowed='allowed_actions', label='문제 처리',
                     labels={'START': '접수', 'KNOWN_ERROR': '원인분석완료', 'RESOLVE': '조치완료', 'REOPEN': '다시 분석', 'CLOSE': '종료', 'CANCEL': '문제 취소'},
                     inputs={'START': [], 'CLOSE': [reason], 'REOPEN': [required_reason], 'CANCEL': [required_reason],
                             'KNOWN_ERROR': [dict(key='root_cause', label='근본 원인', type='textarea', required=True),
                                             dict(key='workaround', label='임시 해결책', type='textarea', required=True), reason],
                             'RESOLVE': [dict(key='resolution', label='해결 내용', type='textarea', required=True), reason]}),
        commands=[
            dict(key='assign', label='배정 저장', title='담당자 배정', url='/api/v1/problems/{id}/assign', when=lambda p, d: d.get('can_assign'), version=True, choices=choices,
                 fields=[dict(key='assignee_id', label='담당자', type='select', choices='assignees', null_empty=True)]),
            dict(key='link_incident', section='incidents', label='연결', title='장애 연결', url='/api/v1/problems/{id}/incidents', when=lambda p, d: d.get('can_link'), version=True, choices=choices,
                 fields=[dict(key='ticket_id', label='장애', type='select', choices='incidents', required=True)]),
        ],
        create=dict(allowed=lambda p: cc.staff(p), hints=True, url='/api/v1/problems', title='문제 등록', eyebrow='PROBLEM MANAGEMENT', button='문제 등록', link='+ 문제 등록',
                    description='등록 후 상세 화면에서 [접수]를 누르면 담당자가 정해지고 원인 분석을 시작합니다.', choices=create_choices,
                    fields=[dict(key='title', label='제목', type='text', required=True), dict(key='description', label='현상 · 영향', type='textarea', required=True),
                            dict(key='priority', label='우선순위', type='select', choices='priorities', value='3', required=True, no_blank=True, number=True, asked=levels_here),
                            dict(key='group_id', label='담당 그룹', type='select', choices='groups', required=True, no_blank=True, asked=lambda p: names_group(p, 'PROBLEM')),
                            dict(key='incident_ids', label='관련 장애 (복수 선택)', type='multiselect', choices='incidents')]),
    )


def _local_input(value):
    from django.utils import timezone
    from django.utils.dateparse import parse_datetime
    return timezone.localtime(parse_datetime(value)).strftime('%Y-%m-%d %H:%M') if value else ''


def _release():
    from . import change_control as cc
    from .models import RELEASE_STATUSES
    from .release_rules import OUTCOMES, RESULTS, TYPES, uses
    from .templatetags.desk_tags import change_label, local_time

    def serialize(o, p):
        d = cc.release_data(p, o, True)
        d['heading_line'] = f"{d['number']} · {TYPES[d['type']]} 릴리스"
        d['subtitle'] = f"책임 {display(d['owner'])} · 배포 예정 {local_time(d['planned_start']) or '-'} ~ {local_time(d['planned_end']) or '-'}"
        for name in ('planned_start', 'planned_end', 'actual_start'): d[f'{name}_local'] = _local_input(d.get(name))
        d['owner_id'], d['tester_id'] = d['owner']['id'], d['tester']['id'] if d['tester'] else ''
        if uses(o, 'TESTING') and d['tester']: d['subtitle'] += f" · 시험 담당 {display(d['tester'])}"
        d['can_name_tester'] = d['can_update'] and uses(o, 'TESTING')
        from .change_steps import shares_results
        d['ask_results'] = shares_results(o)
        if d['not_started']: d['subtitle'] += ' · 예정 시작 전'
        o._screen_data = d
        return d

    def query(p):
        cc.require_staff(p)
        return cc.release_query(p)

    def get(p, ident):
        cc.require_staff(p)
        return cc.get_release(p, ident)

    def tabs():
        def description(p, obj, params):
            d = obj._screen_data
            return dict(kind='pairs', pairs=[('설명', d['description'])]) if d.get('description') else None

        def changes(p, obj, params):
            return dict(kind='table', columns=['변경', '상태', '위험도', '작업 예정', '배포 결과'], empty='포함된 변경이 없습니다.',
                        rows=[[f"{c['number']} · {c['title']}", change_label(c['status']), change_label(c['risk']), local_time(c['planned_start']), OUTCOMES.get(c['deploy_outcome'], '-')]
                              for c in obj._screen_data['changes']])

        def history(p, obj, params):
            return dict(kind='timeline', empty='처리 이력이 없습니다.',
                        items=[dict(title=(f"{change_label(h['from'])} → " if h['from'] else '') + change_label(h['to']), at=h['at'], actor=h['actor'], text=h['reason'])
                               for h in cc.history_rows(p, 'RELEASE', obj)])

        def links(p, obj, params):
            from . import linked
            items = [linked.entry(p, 'CHANGE', c['id'], '포함 변경') for c in obj._screen_data['changes']]
            return dict(kind='timeline', empty='', items=items) if items else None
        def results(p, obj, params):
            d = obj._screen_data
            pairs = []
            if d['test_result']: pairs += [('시험 결과', RESULTS[d['test_result']]), ('시험 내용', d['test_notes'])]
            if d['approved_by']: pairs.append(('배포 승인', f"{display(d['approved_by'])} · {local_time(d['approved_at'])}"))
            if d['actual_start']: pairs.append(('실제 배포', f"{local_time(d['actual_start'])} ~ {local_time(d['actual_end'])}"))
            if d['outcome']: pairs.append(('배포 결과', ' · '.join(x for x in [OUTCOMES[d['outcome']], '되돌림 수행' if d['backout_performed'] else '', d['outcome_notes']] if x)))
            if d['review_notes']: pairs.append(('배포 검토', d['review_notes']))
            return dict(kind='pairs', pairs=pairs) if pairs else None
        return {'results': ('시험 · 배포 결과', results), 'description': ('설명', description), 'changes': ('포함 변경', changes), 'links': ('관련 기록', links), 'history': (HISTORY, history)}

    def choices(p, obj):
        from . import duties
        from .permissions import people_with
        candidates = cc.change_query(p).filter(Q(release__isnull=True) | Q(release__status='CANCELLED'), status__in=cc.OPEN_CHANGE).order_by('-created_at')[:100]
        return {'candidates': [dict(value=str(c.id), label=f'{c.number} · {c.title} ({change_label(c.status)})') for c in candidates],
                'included': [dict(value=c['id'], label=f"{c['number']} · {c['title']}") for c in obj._screen_data['changes']],
                'owners': [dict(value=str(x.id), label=x.display_name) for x in sorted(duties.people(p.organization, 'RELEASE'), key=lambda x: x.display_name)],
                'testers': [dict(value=str(x.id), label=x.display_name) for x in sorted(people_with(p.organization, 'service.work'), key=lambda x: x.display_name)]}
    picked = lambda names: [dict(value=k, label=v) for k, v in names.items()]
    reason = dict(key='reason', label='사유', type='text')
    return dict(
        object='RELEASE', base='/work/releases', eyebrow='RELEASE MANAGEMENT', title='릴리스 관리',
        description='여러 변경을 하나의 배포 묶음으로 계획합니다. 포함된 변경이 모두 승인된 뒤에만 배포할 수 있습니다. 시험·배포 승인·배포 검토 단계는 워크플로우 설정에서 켭니다.',
        links=[('/work/changes', '변경 관리 →')], list_title='릴리스 목록', empty='등록된 릴리스가 없습니다.', page_scope='release_page',
        query=query, serialize=serialize, list_serialize=lambda o, p: cc.release_data(p, o), get=get,
        search=lambda q: Q(name__icontains=q) | Q(number__icontains=q), search_label='번호 · 이름',
        filters=[dict(param='status', label='상태', values=RELEASE_STATUSES, field='status', error='상태를 확인하십시오.', labels=change_label),
                 dict(param='type', label='유형', values=list(TYPES), field='type', error='유형을 확인하십시오.', labels=TYPES.get)],
        list_columns=['name', 'type', 'status', 'change_count', 'planned_start', 'owner'], link_sub='number',
        computed={'change_count': ('포함 변경', lambda d: d['change_count'])},
        value_labels={'status': lambda v, d: change_label(v), 'type': lambda v, d: TYPES.get(v, v), 'planned_start': lambda v, d: local_time(v)},
        heading=dict(eyebrow='heading_line', title='name', subtitle='subtitle', badge='status'),
        sections=[dict(title='시험 · 배포 결과', related='results'), dict(title='설명', related='description'), dict(title='포함 변경', related='changes'),
                  dict(title='관련 기록', related='links'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/releases/{id}/actions', field='action', allowed='allowed_actions', label='릴리스 처리',
                     labels={'BUILD': '빌드 단계로', 'BUILT': '빌드완료', 'DEPLOY': '배포 단계로', 'TESTED': '시험완료', 'APPROVE': '승인', 'REJECT': '승인 반려', 'DEPLOYED': '배포완료',
                             'CLOSE': '배포완료', 'FINISH': '검토완료', 'CANCEL': '릴리스 취소'},
                     notes={'TESTED': lambda d: '합격이면 다음 단계로, 불합격이면 빌드 단계로 돌아갑니다.', 'APPROVE': lambda d: '포함된 변경이 모두 승인되었고 배포 일정이 동결 기간과 겹치지 않아야 합니다.',
                            'REJECT': lambda d: '바로 앞 단계로 돌려보냅니다. 릴리스는 끝나지 않습니다.', 'FINISH': lambda d: '포함된 변경과 작업지시가 모두 끝나야 종료할 수 있습니다.',
                            'CANCEL': lambda d: '진행 중인 포함 변경은 연결이 풀려 다른 릴리스에 넣을 수 있습니다. 포함했던 변경 번호는 이력에 남습니다.'},
                     inputs={**{a: [reason] for a in ('BUILD', 'BUILT', 'DEPLOY', 'APPROVE', 'CLOSE')},
                             **{a: [dict(reason, label='사유 (필수)', required=True)] for a in ('REJECT', 'CANCEL')},
                             'TESTED': [dict(key='test_result', label='시험 결과', type='select', options=picked(RESULTS), required=True), dict(key='test_notes', label='시험 내용', type='textarea', required=True)],
                             'DEPLOYED': [dict(key='outcome', label='배포 결과', type='select', options=picked(OUTCOMES), required=True), dict(key='backout_performed', label='되돌림(백아웃) 수행', type='checkbox'),
                                          *[dict(key=k, label=f'{text} (복수 선택)', type='multiselect', choices='included', when='ask_results', show_for='outcome:PARTIAL') for k, text in (('failed_change_ids', '실패했거나 되돌린 변경'), ('partial_change_ids', '부분 성공한 변경 · 고르지 않은 변경은 성공으로 기록합니다'))],
                                          dict(key='outcome_notes', label='결과 설명 (실패·부분 성공은 필수)', type='textarea'),
                                          dict(key='actual_start', label='실제 배포 시작 (비우면 가장 이른 작업 시작)', type='datetime'), dict(key='actual_end', label='실제 배포 종료 (비우면 가장 늦은 작업 종료)', type='datetime')],
                             'FINISH': [dict(key='review_notes', label='검토 의견', type='textarea', required=True)]}),
        edit=dict(when='can_edit_plan', method='POST', url='/api/v1/releases/{id}/update', title='릴리스 계획 수정', button='수정 저장',
                  fields=[dict(key='name', label='이름', type='text', required=True), dict(key='type', label='유형', type='select', options=picked(TYPES), required=True, no_blank=True),
                          dict(key='description', label='설명', type='textarea'),
                          dict(key='planned_start', label='배포 시작 예정', type='datetime', source='planned_start_local', null_empty=True),
                          dict(key='planned_end', label='배포 종료 예정', type='datetime', source='planned_end_local', null_empty=True)]),
        commands=[
            dict(key='rel_owner', label='책임자 변경', title='책임자 변경', dialog=True, url='/api/v1/releases/{id}/update', when=lambda p, d: d.get('can_update'), version=True, choices=choices,
                 fields=[dict(key='owner_id', label='책임자', type='select', choices='owners', default='owner_id', required=True, no_blank=True)]),
            dict(key='rel_tester', label='시험 담당 지정', title='시험 담당 지정', dialog=True, url='/api/v1/releases/{id}/update', when=lambda p, d: d.get('can_name_tester'), version=True, choices=choices,
                 note='시험 요청을 받고 시험 결과를 등록할 사람입니다. 비우면 책임자가 시험합니다.', fields=[dict(key='tester_id', label='시험 담당', type='select', choices='testers', default='tester_id', null_empty=True)]),
            dict(key='add_change', section='changes', label='추가', title='변경 추가', url='/api/v1/releases/{id}/changes', when=lambda p, d: d.get('can_edit'), version=True, choices=choices,
                 fields=[dict(key='change_id', label='변경', type='select', choices='candidates', required=True)]),
            dict(key='remove_change', section='changes', label='제외', title='변경 제외', url='/api/v1/releases/{id}/changes', when=lambda p, d: d.get('can_edit') and d.get('changes'), version=True,
                 choices=choices, constants=lambda p, d: {'remove': True},
                 fields=[dict(key='change_id', label='변경', type='select', choices='included', required=True)]),
        ],
        create=dict(allowed=lambda p: cc.release_manager(p), url='/api/v1/releases', title='릴리스 계획', eyebrow='RELEASE MANAGEMENT', button='릴리스 등록', link='+ 릴리스 등록',
                    description='등록 후 상세 화면에서 포함할 변경을 추가합니다.',
                    fields=[dict(key='name', label='이름', type='text', required=True), dict(key='type', label='유형', type='select', options=picked(TYPES), value='REGULAR', required=True, no_blank=True),
                            dict(key='description', label='설명', type='textarea'), dict(key='planned_start', label='배포 시작 예정', type='datetime', null_empty=True),
                            dict(key='planned_end', label='배포 종료 예정', type='datetime', null_empty=True)]),
    )

def _work_order():
    from . import change_work as cw, change_control as cc
    from .itsm_flow import scope_filter
    from .templatetags.desk_tags import change_label, local_time, state_label

    def serialize(o, p):
        from . import pipelines as pl
        d = cw.work_data(p, o, True)
        d['subtitle'] = ' · '.join([f"{d['parent']['label']} {d['parent']['number']}", d['group']['name'], f"작업자 {display(d['assignee'])}" if d['assignee'] else '그룹 큐'])
        d['before_ids'] = [x['id'] for x in d['before']]
        for name in ('planned_start', 'planned_end'): d[f'{name}_local'] = _local_input(d[name])
        d['can_run_pipeline'] = pl.can_run(p, o) and pl.pipelines_for(p).exists()
        o._screen_data = d
        return d

    def choices(p, obj):
        from . import pipelines as pl
        return {'pipelines': [dict(value=str(c.id), label=f'{c.name} · {pl.KIND_LABELS[c.kind]}') for c in pl.pipelines_for(p)],
                'before': [dict(value=str(w.id), label=f'{w.position}. {w.number} · {w.title}') for w in obj.parent.work_orders.exclude(id=obj.id).exclude(status='CANCELLED').order_by('position', 'created_at')]}

    def bundles(p):
        """작업 묶음: the templates people may add to a record, and their settings."""
        from . import work_bundles as wb
        from .models import CatalogItem, WorkTemplate
        if not wb.can_edit(p): return dict(sections=[], commands=[])
        rows = list(WorkTemplate.objects.filter(organization=p.organization).select_related('catalog_item').order_by('name')[:100])
        if not rows: return dict(sections=[], commands=[])
        items = [dict(value=str(i.id), label=wb._item_name(i)) for i in CatalogItem.objects.filter(organization=p.organization).order_by('code')[:300]]

        def inputs(t):
            found = [dict(key='name', label='묶음 이름', type='text', required=True, value=t.name), dict(key='description', label='설명', type='textarea', value=t.description)]
            if t.object_key == 'SERVICE_REQUEST':
                found.append(dict(key='catalog_item_id', label='접수하면 자동으로 추가할 서비스 항목', type='select', options=items, null_empty=True, value=str(t.catalog_item_id or '')))
            return found + [dict(key='active', label='사용', type='checkbox', value=t.active)]
        table = dict(kind='table', columns=['묶음', '업무', '작업', '자동으로 추가할 서비스 항목', '사용'], empty='',
                     note='변경·릴리스·서비스요청 화면의 [작업 묶음으로 저장]으로 만듭니다. 작업 내용을 바꾸려면 묶음을 추가한 건에서 고친 뒤 새 이름으로 저장하십시오.',
                     rows=[[t.name, wb.OBJECTS[t.object_key], ', '.join(f"{i}. {x['title']}" for i, x in enumerate(t.items, 1)), wb._item_name(t.catalog_item) if t.catalog_item_id else '-',
                            '사용' if t.active else '중지'] for t in rows])
        return dict(sections=[dict(title='작업 묶음', edit=[[f'bundle_{str(t.id)[:8]}'] for t in rows], related=table)],
                    commands=[dict(key=f'bundle_{str(t.id)[:8]}', label='저장', title=f'작업 묶음 · {t.name}', url=f'/api/v1/work-templates/{t.id}',
                                   constants=json.dumps({'expected_version': t.row_version}), inputs=inputs(t)) for t in rows])

    def tabs():
        def body(p, obj, params):
            d = obj._screen_data
            pairs = [('작업 지시 내용', d['instructions']), ('지시자', display(d['created_by']))]
            if d.get('result'): pairs.append(('작업 결과', (f"{cw.OUTCOMES[d['outcome']]} · " if d['outcome'] else '') + d['result']))
            if d['follow_up']: pairs.append(('실패 처리', f"{cw.FOLLOW_UPS[d['follow_up']]} · {d['follow_reason']}"))
            return dict(kind='pairs', pairs=pairs)

        def schedule(p, obj, params):
            d = obj._screen_data
            pairs = [('작업 예정', f"{local_time(d['planned_start']) or '-'} ~ {local_time(d['planned_end']) or '-'}"), ('순서', str(d['position']))]
            if d['before']: pairs.append(('선행 작업', ', '.join(f"{x['number']} ({cw.LABELS[x['status']]})" for x in d['before'])))
            if d['waiting_for']: pairs.append(('시작 대기', f"{', '.join(d['waiting_for'])} 완료 뒤 시작할 수 있습니다."))
            if d.get('actual_start'): pairs.append(('실제 작업', f"{local_time(d['actual_start'])} ~ {local_time(d['actual_end']) or '진행 중'}"))
            return dict(kind='pairs', pairs=pairs)

        def change(p, obj, params):
            c = obj._screen_data['parent']
            if c['object'] == 'SERVICE_REQUEST':
                from .catalog import request_query
                name = f"{c['label']} {c['number']} · {c['title']} ({state_label(c['status'])})"
                if not request_query(p).filter(id=obj.ticket_id).exists(): return dict(kind='pairs', pairs=[('원 건', name)])
                return dict(kind='timeline', empty='', items=[dict(title=name, link=dict(url=c['url'], label='요청 보기 →'))])
            if not cc.staff(p): return dict(kind='pairs', pairs=[(c['label'], f"{c['number']} · {c['title']} ({change_label(c['status'])})")])
            return dict(kind='timeline', empty='', items=[dict(title=f"{c['number']} · {c['title']} ({change_label(c['status'])})",
                                                               link=dict(url=c['url'], label=f"{c['label']} 보기 →"))])

        def runs(p, obj, params):
            from . import pipelines as pl
            rows = obj.pipeline_runs.select_related('connector', 'requested_by').order_by('-created_at')[:20]
            return dict(kind='table', columns=['파이프라인', '상태', '요청자', '요청 시각', '종료 시각', '실행 기록'], empty='이 작업지시에서 실행한 배포가 없습니다.',
                        note='작업 중인 작업지시의 작업자가 등록된 Jenkins 작업·GitHub Actions 워크플로를 실행합니다. 결과는 파이프라인 회신으로 갱신되며, 작업 완료는 작업자가 직접 처리합니다.',
                        rows=[[r.connector.name, pl.LABELS[r.status] + (f' ({r.last_error})' if r.last_error else ''), r.requested_by.display_name,
                               local_time(r.created_at.isoformat()), local_time(r.finished_at.isoformat()) if r.finished_at else '-',
                               dict(url=r.external_url, text='열기 →') if r.external_url else '-'] for r in rows])
        from .process_lists import work_steps
        return {'progress': ('처리 단계', work_steps), 'body': ('작업 내용', body), 'schedule': ('일정', schedule), 'change': ('원 건', change), 'pipelines': ('배포 실행', runs)}
    reason = dict(key='reason', label='메모', type='text')
    return dict(
        object='WORK_ORDER', base='/work/change-tasks', eyebrow='CHANGE MANAGEMENT', title='작업 목록',
        description='변경·릴리스·서비스요청을 처리하기 위해 작업그룹·작업자에게 내린 작업지시입니다. 모든 작업지시가 완료(또는 취소)되어야 원 건을 완료할 수 있습니다.',
        links=[('/work/changes', '변경 관리 →')], list_title='작업지시 목록', empty='표시할 작업지시가 없습니다.', page_scope='work_orders',
        query=cw.work_query, serialize=serialize, list_serialize=lambda o, p: cw.work_data(p, o), get=cw.get_work,
        search=lambda q: Q(title__icontains=q) | Q(number__icontains=q) | Q(change__number__icontains=q) | Q(release__number__icontains=q) | Q(ticket__number__icontains=q), search_label='번호 · 제목 · 원 건 번호',
        filters=[dict(param='status', label='단계', values=list(cw.LABELS), field='status', error='단계를 확인하십시오.', labels=cw.LABELS.get), scope_filter()],
        list_columns=['title', 'parent', 'status', 'group', 'assignee', 'planned_start'], link_sub='number',
        value_labels={'status': lambda v, d: cw.LABELS.get(v, v), 'planned_start': lambda v, d: local_time(v),
                      'change': lambda v, d: d['parent']['number']},
        computed={'parent': ('원 건', lambda d: f"{d['parent']['label']} {d['parent']['number']}")}, list_extras=bundles,
        heading=dict(eyebrow='number', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='처리 단계', related='progress'), dict(title='작업 내용', related='body'), dict(title='일정', related='schedule'), dict(title='원 건', related='change'),
                  dict(title='배포 실행', related='pipelines')],
        tabs=tabs, choices=choices,
        actions=dict(url='/api/v1/work-orders/{id}/actions', field='action', allowed='allowed_actions', label='작업 처리',
                     labels={'TAKE': '내가 맡기', 'START': '작업 시작', 'DONE': '작업 완료', 'GIVE_BACK': '그룹에 되돌리기', 'CANCEL': '작업지시 취소', 'FOLLOW_UP': '실패 처리 결정'},
                     notes={'FOLLOW_UP': lambda d: '재작업과 복구는 새 작업지시를 만들고, 다음 작업은 그 작업이 끝나야 시작합니다. 계속을 고르면 다음 작업을 바로 시작할 수 있습니다.',
                            'GIVE_BACK': lambda d: '담당자를 비우고 작업그룹 큐로 돌려보냅니다. 시작한 작업은 배정 단계로 돌아갑니다.'},
                     inputs={'TAKE': [reason], 'START': [reason], 'FOLLOW_UP': [dict(key='follow_up', label='처리', type='radio', options=[dict(value=k, label=v) for k, v in cw.FOLLOW_UPS.items()], required=True), dict(reason, label='사유 (필수)', required=True)],
                             'DONE': [dict(key='outcome', label='결과', type='radio', options=[dict(value=k, label=v) for k, v in cw.OUTCOMES.items()], required=True, when='ask_outcome'), dict(key='result', label='작업 내용 (필수)', type='textarea', required=True)],
                             'GIVE_BACK': [dict(reason, label='사유 (필수)', required=True)], 'CANCEL': [dict(reason, label='사유 (필수)', required=True)]}),
        commands=[dict(key='wo_arrange', label='순서 · 일정 변경', title='순서 · 선행 작업 · 일정 변경', dialog=True, url='/api/v1/work-orders/{id}/arrange', version=True, choices=choices,
                       when=lambda p, d: d.get('can_arrange'), note='시작하기 전까지 바꿀 수 있습니다. 선행 작업이 모두 끝나야 이 작업을 시작할 수 있습니다.',
                       fields=[dict(key='position', label='순서 (1~999)', type='integer', default='position', required=True),
                               dict(key='before_ids', label='선행 작업 (복수 선택)', type='multiselect', choices='before', default='before_ids'),
                               dict(key='planned_start', label='시작 예정', type='datetime', default='planned_start_local', null_empty=True),
                               dict(key='planned_end', label='종료 예정', type='datetime', default='planned_end_local', null_empty=True)]),
                  dict(key='pl_run', label='실행 요청', title='배포 파이프라인 실행', url='/api/v1/work-orders/{id}/pipeline-runs', version=True, choices=choices,
                       when=lambda p, d: d.get('can_run_pipeline'),
                       note='요청은 대기열에 쌓이고 플랫폼 작업자가 Jenkins·GitHub에 전달합니다. 변경·작업지시 번호와 실행 번호가 파라미터로 전달됩니다.',
                       fields=[dict(key='pipeline_id', label='파이프라인', type='select', choices='pipelines', required=True, no_blank=True)])],
    )


def _with_marks(key, build):
    """Returns, holds and cancelling (ADR-070): the buttons of 접수 반려, 다시 등록, 보류, 보류 해제 and 취소, and the
    statuses they lead to in the list filter. The reasons of a hold say whether the target clock stops."""
    def wrapped():
        from .process_marks import HOLD_REASONS
        sc = build()
        spec = dict(sc['actions'])
        reason = dict(key='reason', label='사유', type='textarea')
        required = lambda label: [dict(reason, label=label, required=True)]
        correct = [] if key == 'SERVICE_REQUEST' else [dict(key='title', label='제목', type='text', required=True, default='title'),
                                                       dict(key='description', label='상세 내용', type='textarea', required=True, default='description')]
        more = {'RETURN': required('접수 반려 사유'), 'RESUBMIT': correct, 'CANCEL': required('취소 사유')}
        if key in ('INCIDENT', 'SERVICE_REQUEST'):
            more.update(WAIT=[dict(key='hold_reason', label='보류 사유', type='select', required=True, options=[dict(value=k, label=v) for k, v in HOLD_REASONS.items()]),
                              dict(key='resume_on', label='재개 예정일', type='date', required=True), dict(reason, label='보류 내용 · 기타는 필수')], RESUME=[reason])
        spec['inputs'] = {**spec['inputs'], **more}
        spec['labels'] = {**(spec.get('labels') or {}), 'RETURN': '접수 반려', 'RESUBMIT': '다시 등록', 'CANCEL': '취소', 'WAIT': '보류', 'RESUME': '보류 해제', 'REJECT': '승인 반려'}
        spec['notes'] = {**(spec.get('notes') or {}), 'RETURN': lambda d: '등록한 사람에게 돌려보냅니다. 건은 끝나지 않으며, 등록자가 고쳐 [다시 등록]하거나 취소합니다.',
                         'RESUBMIT': lambda d: '같은 번호로 다시 등록합니다. 승인 단계가 있으면 승인부터 다시 진행합니다.',
                         'WAIT': lambda d: '요청자 답변·합의한 작업 시각·연결 변경을 기다리는 동안은 처리 목표 시간이 멈춥니다(워크플로우 설정). 요청자에게 알림이 갑니다.',
                         'REJECT': lambda d: '바로 앞 단계로 돌려보냅니다. 건은 끝나지 않습니다.'}
        sc['actions'] = spec
        for f in sc.get('filters') or [sc['filter']]:
            if f['param'] == 'status': f['values'] = list(dict.fromkeys(['RETURNED', *f['values'], *(['CANCELLED'] if key == 'INCIDENT' else [])]))
        return sc
    return wrapped


def _with_itsm(key, build):
    """Adds the shared ITSM work handling (ADR-018) to a process screen: take / group assignment / reassignment,
    process transfers, the transfer and assignment history sections and the my-work scope filter."""
    def wrapped():
        from . import itsm_flow as itsm
        sc = build()
        serialize, tabs = sc['serialize'], sc['tabs']
        sc['serialize'] = lambda o, p: itsm.screen_data(p, key, o, serialize(o, p))
        sc['tabs'] = lambda: {**tabs(), 'transfers': itsm.transfers_section(key), 'assignments': itsm.assignments_section(key)}
        sections = list(sc['sections'])
        sc['sections'] = sections[:-1] + [dict(title='이관 기록', related='transfers')] + sections[-1:]
        moving = ('itsm_dispatch', 'itsm_assign')  # the record may go to a group whose work this person cannot open
        sc['commands'] = [c for c in sc.get('commands', []) if c['key'] != 'assign'] + [dict(c, leave=sc['base']) if c['key'] in moving else c for c in itsm.screen_commands(key)]
        if key == 'INCIDENT':
            links = sc.get('record_links') or (lambda p, d: [])
            sc['record_links'] = lambda p, d: [*links(p, d), *([(f"/catalog?from_incident={d['id']}", '서비스 요청 이관 →')] if 'SERVICE_REQUEST' in (d.get('itsm_transfers') or []) else [])]
        sc['actions'] = dict(sc['actions'], leave=sc['base'])  # the buttons stand beside the title (ADR-064)
        if key in itsm.RECEIVING:
            receive = itsm.RECEIVE_ACTION.get(key, 'START')
            choices = sc['choices']
            def with_receivers(p, obj):
                from .work_groups import receive_choices
                groups, people = receive_choices(p, key, obj) if itsm.receiving(key, obj) else ([], [])
                return {**choices(p, obj), 'itsm_receive_groups': groups, 'itsm_receivers': people}
            sc['choices'] = with_receivers
            person = dict(key='assignee_id', label='담당자', type='select', choices='itsm_receivers', default='itsm_receiver')
            asked = sc['actions']['inputs'].get(receive, []) if key == 'CHANGE' else []  # the type is settled by [접수]
            sc['actions']['inputs'] = {**sc['actions']['inputs'], receive: asked + [
                dict(key='group_id', label='처리그룹', type='select', choices='itsm_receive_groups', when='itsm_ask_group', default='itsm_group', required=True, no_blank=True),
                dict(person, when='itsm_ask_person', filter='group_id', blank='그룹 작업함으로 보냄'), dict(person, when='itsm_need_person', required=True),
                dict(person, when='itsm_need_both', filter='group_id', required=True),
                *([dict(key='reason', label='접수 의견', type='textarea')] if key in ('SERVICE_REQUEST', 'PROBLEM') else [])]}
            sc['actions']['notes'] = {**(sc['actions'].get('notes') or {}), receive: lambda d: '처리할 담당자를 고르고 접수합니다.' if d.get('itsm_need_person') else '처리그룹과 담당자를 모두 고르고 접수합니다.' if d.get('itsm_need_both') else '처리그룹과 담당자를 고르고 접수합니다. 담당자를 비우면 그룹 작업함으로 가고, 그룹의 담당자가 가져갑니다.' if d.get('itsm_ask_person')
                                      else '처리그룹을 고르고 접수합니다. 그룹 작업함에서 담당자가 가져갑니다.'}
        sc['filters'] = (sc.get('filters') or ([sc['filter']] if sc.get('filter') else [])) + [itsm.scope_filter()]
        sc.pop('filter', None)
        sc['links'] = list(sc.get('links') or []) + [('/processes#delegation', '부재 · 대결 설정')]
        return sc
    return wrapped


def _with_work(key, build):
    """Work orders on change, release and service request screens (ADR-063, ADR-070): [작업 지시], the templates
    (작업 묶음) and, for releases and requests, the table of the work orders."""
    def wrapped():
        from . import change_work as cw, work_bundles as wb
        from .models import CatalogItem, Group
        sc = build()
        serialize, tabs, choices = sc['serialize'], sc['tabs'], sc['choices']
        api = {'CHANGE': '/api/v1/changes', 'RELEASE': '/api/v1/releases', 'SERVICE_REQUEST': '/api/v1/requests'}[key]

        def ser(o, p):
            d = serialize(o, p)
            d['can_order_work'] = cw.can_order(p, o, key)
            d['wo_timed'] = cw.scheduled(o, key)
            d['wo_free'] = not d['wo_timed']
            d['has_bundles'] = d['can_order_work'] and wb.usable(o, key).exists()
            d['can_keep_bundle'] = wb.can_edit(p) and cw.can_manage(p, key, o) and o.work_orders.exclude(status='CANCELLED').exists()
            return d
        sc['serialize'] = ser

        def works(p, obj, params):
            if not cw.can_manage(p, key, obj): return None  # the requester sees the request, not how the work is split
            rows = [cw.work_data(p, w) for w in obj.work_orders.select_related('group', 'assignee', 'change', 'release', 'ticket').prefetch_related('predecessors__before').order_by('position', 'created_at')]
            if not rows and not cw.uses_orders(obj, key): return None
            done = sum(1 for w in rows if w['status'] in ('DONE', 'CANCELLED'))
            return dict(kind='table', columns=WORK_COLUMNS, rows=_work_rows(rows), empty='작업지시가 없습니다.',
                        note=f"작업지시 {done}/{len(rows)} 완료 (모두 완료·취소되어야 {'배포를 완료' if key == 'RELEASE' else '요청을 처리 완료'}할 수 있습니다)" if rows else None)
        if key != 'CHANGE':  # the change screen shows them with the controls of its type
            sc['tabs'] = lambda: {**tabs(), 'works': ('작업지시', works)}
            sections = list(sc['sections'])
            sc['sections'] = sections[:-1] + [dict(title='작업지시', related='works')] + sections[-1:]

        def with_work(p, obj):
            found = choices(p, obj)
            found['wo_groups'] = [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')]
            found['wo_people'] = lookups.options(p, 'person', grouped=True)
            found['wo_before'] = [dict(value=str(w.id), label=f'{w.position}. {w.number} · {w.title}') for w in obj.work_orders.exclude(status='CANCELLED').order_by('position', 'created_at')]
            found['wo_bundles'] = [dict(value=str(t.id), label=f'{t.name} · 작업 {len(t.items)}건') for t in wb.usable(obj, key)]
            if key == 'SERVICE_REQUEST':
                found['wo_items'] = [dict(value=str(i.id), label=wb._item_name(i)) for i in CatalogItem.objects.filter(organization=p.organization).order_by('code')[:300]]
            return found
        window = [dict(key='planned_start', label='시작 예정', type='datetime'), dict(key='planned_end', label='종료 예정', type='datetime')]
        order = dict(key='wo_create', label='작업 지시 추가', title='작업 지시', decision='WORK_ORDER', url=api + '/{id}/work-orders', version=True, choices=with_work,
                     when=lambda p, d: d.get('can_order_work'),
                     note='작업자를 여러 명 고르면 사람마다 작업지시가 1건씩 만들어집니다. 비우면 작업그룹 큐로 1건을 보냅니다. 선행 작업을 고르면 그 작업이 모두 끝난 뒤에 시작할 수 있습니다.',
                     fields=[dict(key='title', label='작업 제목', type='text', required=True), dict(key='instructions', label='작업 지시 내용', type='textarea', required=True),
                             dict(key='group_id', label='작업그룹', type='select', choices='wo_groups', required=True, no_blank=True),
                             dict(key='assignee_ids', label='작업자 (복수 선택, 해당 작업그룹 구성원)', type='multiselect', choices='wo_people'),
                             *[dict(f, required=True, when='wo_timed') for f in window], *[dict(f, null_empty=True, when='wo_free') for f in window],
                             dict(key='position', label='순서 (1~999)', type='integer', value=1, required=True),
                             dict(key='before_ids', label='선행 작업 (복수 선택)', type='multiselect', choices='wo_before')])
        commands = list(sc.get('commands', []))
        at = next((i for i, c in enumerate(commands) if c['key'] == 'wo_ci'), len(commands))
        about = [dict(key='catalog_item_id', label='접수하면 자동으로 추가할 서비스 항목', type='select', choices='wo_items', null_empty=True)] if key == 'SERVICE_REQUEST' else []
        commands[at:at] = [order,
            dict(key='wo_bundle', label='작업 묶음 추가', title='작업 묶음 추가', dialog=True, url=api + '/{id}/work-templates', version=True, choices=with_work,
                 when=lambda p, d: d.get('has_bundles'), note='미리 만들어 둔 작업지시 여러 건을 순서와 선행 관계까지 한 번에 추가합니다. 작업그룹 큐로 보냅니다.',
                 fields=[dict(key='template_id', label='작업 묶음', type='select', choices='wo_bundles', required=True)]),
            dict(key='wo_keep', label='작업 묶음으로 저장', title='작업 묶음으로 저장', dialog=True, url='/api/v1/work-templates', choices=with_work,
                 when=lambda p, d: d.get('can_keep_bundle'), note='이 건의 작업지시를 이름을 붙여 저장합니다. 작업자는 저장하지 않습니다. 사용 여부는 작업 목록에서 바꿉니다.',
                 constants=lambda p, d: {'object': key, 'from_id': d['id'], 'expected_version': 0},
                 fields=[dict(key='name', label='묶음 이름', type='text', required=True), dict(key='description', label='설명', type='textarea'), *about])]
        sc['commands'] = commands
        return sc
    return wrapped


def _with_transfer(key, build):
    """Only the transfers of the shared work handling: a release has an owner instead of a work group."""
    def wrapped():
        from . import itsm_flow as itsm
        from .stage_actions import screen_rules
        sc = build()
        serialize, tabs = sc['serialize'], sc['tabs']

        def ser(o, p):
            d = serialize(o, p)
            d['itsm_transfers'], d['stage_rules'] = itsm.transfer_targets(p, key, o), screen_rules(key, o)
            return d
        sc['serialize'] = ser
        sc['tabs'] = lambda: {**tabs(), 'transfers': itsm.transfers_section(key)}
        sections = list(sc['sections'])
        sc['sections'] = sections[:-1] + [dict(title='이관 기록', related='transfers')] + sections[-1:]
        sc['commands'] = list(sc.get('commands', [])) + [c for c in itsm.screen_commands(key) if c['key'].startswith('itsm_transfer_')]
        sc['actions'] = dict(sc['actions'], leave=sc['base'])
        return sc
    return wrapped


def _with_knowledge(key, build):
    """Knowledge on incident, service request and problem screens: the linked articles as a read-only list, and the
    "지식 검색" / "지식 등록" buttons (ADR-063); the "지식 등록" choice when resolving; and the incident broadcast
    (장애 전파) command with its history (ADR-020)."""
    def wrapped():
        from . import knowledge as kb
        from .templatetags.desk_tags import local_time
        sc = build()
        serialize, tabs = sc['serialize'], sc['tabs']

        def ser(o, p):
            d = serialize(o, p)
            if key == 'INCIDENT': d['can_broadcast'] = kb.can_broadcast(p, o)
            d['kb_can_search'] = kb.can_search(p, key, o)
            d['kb_at_done'] = kb.at_done(o)
            d['kb_can_register'] = kb.can_register(p, key, o) and kb.may_register(key, o)
            if d['kb_can_register']:
                from .objects import hidden_keys
                hidden = hidden_keys(p, key, o)  # values this reader may not see are not copied into the draft
                source = {'cause': 'root_cause', 'symptom': 'description'}
                d.update({f'kb_{k}': '' if source.get(k, k) in hidden else v for k, v in kb.draft_values(key, o).items()})
            return d
        sc['serialize'] = ser

        def related(p, obj, params):
            rows = kb.linked(p, key, obj)
            if not rows: return None
            return dict(kind='lines', rows=[dict(url=f'/knowledge/{a.id}', text=f'{a.number} · {a.title}',
                                                 note=kb.KIND_LABELS[a.kind] + ('' if a.status == 'PUBLISHED' else f' · {kb.STATUS_LABELS[a.status]}')) for a in rows])

        def sent(p, obj, params):
            if not (s.staff(p, obj) or s.manager(p)): return None
            rows = kb.broadcasts(obj)
            if not rows: return None
            return dict(kind='timeline', empty='', items=[dict(title=f'{kb.POINTS[b.point]} · {b.recipients}명 · 읽음 {kb.read_count(b)}명', at=b.created_at.isoformat(), actor=b.sent_by.display_name, text=b.message,
                                                               facts=kb.broadcast_targets(b)) for b in rows])
        extra = {'knowledge': ('연결된 지식', related)}
        if key == 'INCIDENT': extra['broadcasts'] = ('장애 전파 이력', sent)
        sc['tabs'] = lambda: {**tabs(), **extra}
        sections = list(sc['sections'])
        add = [dict(title='연결된 지식', related='knowledge')] + ([dict(title='장애 전파 이력', related='broadcasts')] if key == 'INCIDENT' else [])
        sc['sections'] = sections[:-1] + add + sections[-1:]
        register = dict(key='register_knowledge', label='지식 등록 · 이 건으로 알려진 오류 초안을 만듭니다', type='checkbox', when='kb_at_done')
        inputs = dict(sc['actions']['inputs'])
        for action in ({'INCIDENT': ['RESOLVE'], 'PROBLEM': ['KNOWN_ERROR', 'RESOLVE']}.get(key, [])):
            if action in inputs: inputs[action] = list(inputs[action]) + [register]
        sc['actions'] = dict(sc['actions'], inputs=inputs)
        api = {'INCIDENT': 'incidents', 'SERVICE_REQUEST': 'requests', 'PROBLEM': 'problems'}[key]
        kinds = [dict(value=k, label=v) for k, v in kb.KIND_LABELS.items()]
        sc['commands'] = list(sc.get('commands', [])) + [
            dict(key='kb_search', label='지식 검색', title='지식 검색', url=f'/api/v1/itsm/{api}/{{id}}/knowledge-links', decision='KB_SEARCH', fields=[],
                 template='desk/record-knowledge-search.html', when=lambda p, d: d.get('kb_can_search'), panel=lambda p, obj: kb.suggest(p, key, obj)),
            dict(key='kb_register', label='지식 등록', title='지식 등록', url=f'/api/v1/itsm/{api}/{{id}}/knowledge', version=True, decision='KB_REGISTER',
                 when=lambda p, d: d.get('kb_can_register'), note='이 건의 내용으로 채운 초안입니다. 확인을 누르면 초안으로 등록되고, 서비스·변경 관리자가 검토해 게시합니다.',
                 fields=[dict(key='kind', label='유형', type='select', options=kinds, required=True, no_blank=True, default='kb_kind'),
                         dict(key='title', label='제목', type='text', required=True, default='kb_title'),
                         dict(key='symptom', label='증상', type='textarea', default='kb_symptom'),
                         dict(key='cause', label='원인', type='textarea', default='kb_cause'),
                         dict(key='resolution', label='해결 방법', type='textarea', required=True, default='kb_resolution'),
                         dict(key='keywords', label='검색어 (쉼표 구분)', type='text')])]
        if key == 'INCIDENT':
            def choices(p, obj):
                from .models import Group as G
                return {'brd_groups': [dict(value=str(g.id), label=g.name) for g in G.objects.filter(organization=p.organization, active=True).order_by('name')],
                        'brd_people': lookups.options(p, 'person')}
            sc['commands'] = list(sc.get('commands', [])) + [
                dict(key='broadcast', label='장애 전파', title='장애 전파', decision='BROADCAST', url='/api/v1/incidents/{id}/broadcasts', version=True, choices=choices,
                     when=lambda p, d: d.get('can_broadcast'),
                     note='접수 단계에서 영향 범위가 넓으면 전파합니다. 고른 작업그룹의 구성원과 사용자에게 알림함·메일·메신저(설정된 채널)로 보냅니다.',
                     fields=[dict(key='message', label='전파 내용 (영향 범위·우회 방법·예상 복구 시각)', type='textarea', required=True),
                             dict(key='group_ids', label='작업그룹 (복수 선택)', type='multiselect', choices='brd_groups'),
                             dict(key='person_ids', label='사용자 (복수 선택)', type='multiselect', choices='brd_people')])]
        return sc
    return wrapped


def _with_standard(key, build):
    """Functions of the standard process (ADR-070) on incident and problem screens: levels and the announcement asked by
    [접수], 주요 장애, 부모·자식, and for problems 알려진 오류 여부, 해결 구분, 재발 관찰 and the linked incidents."""
    def wrapped():
        from . import incident_rules as inc, problem_rules as prb
        from .templatetags.desk_tags import local_time, state_label
        sc = build()
        serialize, tabs = sc['serialize'], sc['tabs']
        spec = sc['actions'] = dict(sc['actions'])
        inputs, labels = spec['inputs'], spec.get('labels') or {}
        levels = [dict(value='1', label='높음'), dict(value='2', label='보통'), dict(value='3', label='낮음')]
        ask = [dict(key='impact', label='영향도', type='select', options=levels, when='ask_levels', required=True, number=True),
               dict(key='urgency', label='긴급도', type='select', options=levels, when='ask_levels', required=True, number=True)]
        sections = list(sc['sections'])
        api = {'INCIDENT': 'incidents', 'PROBLEM': 'problems'}[key]
        yes_no = lambda yes, no: [dict(value='Y', label=yes), dict(value='N', label=no)]

        if key == 'INCIDENT':
            choices = sc['choices']

            def ser(o, p):
                d = inc.screen_data(p, o, serialize(o, p))
                if s.staff(p, o): d.update(inc.major_data(p, o)); d.update(inc.family_data(p, o))
                return d

            def with_people(p, obj):
                out = choices(p, obj)
                if s.staff(p, obj):
                    from .models import Group
                    from .itsm_flow import group_manager
                    out['brd_groups'] = [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')]
                    out['brd_people'] = lookups.options(p, 'person')
                return out
            sc['choices'] = with_people
            spec['inputs'] = {**inputs, 'START': ask + inputs['START'] + [
                dict(key='broadcast', label='전파 여부', type='select', when='ask_broadcast', options=yes_no('전파함', '전파 안 함'), blank='우선순위에 따름 (기준 이내는 전파함)'),
                dict(key='broadcast_reason', label='전파하지 않는 사유 · 전파가 기본인 우선순위는 필수', type='textarea', when='ask_broadcast'),
                dict(key='broadcast_message', label='전파 내용', type='textarea', when='ask_broadcast', default='broadcast_draft'),
                dict(key='broadcast_groups', label='전파할 작업그룹 · 비우면 처리그룹', type='multiselect', choices='brd_groups', when='ask_broadcast'),
                dict(key='broadcast_people', label='전파할 사용자 · 비우면 P1은 서비스 관리자 포함', type='multiselect', choices='brd_people', when='ask_broadcast')]}

            def major(p, obj, params):
                m = obj._screen_data.get('major')
                if not m: return None
                pairs = [('책임자', m['lead']), ('지정', f"{m['declared_by']} · {local_time(m['at'])}"), ('사유 · 영향 범위', m['reason'])]
                return dict(kind='pairs', pairs=pairs + ([('사후 검토', m['review']), ('종료', local_time(m['ended_at']))] if m['ended_at'] else [('상태', '진행 중')]))

            def family(p, obj, params):
                d, rows = obj._screen_data, []
                if d.get('parent'): rows.append((d['parent'], '부모 장애 · 이 장애가 끝나면 함께 처리완료됩니다.'))
                rows += [(c, f"자식 장애 · {state_label(c['status'])}") for c in d.get('children') or []]
                return dict(kind='lines', rows=[dict(url=f"/work/incidents/{x['id']}", text=f"{x['number']} · {x['title']}", note=note) for x, note in rows]) if rows else None
            sc['tabs'] = lambda: {**tabs(), 'major': ('주요 장애', major), 'family': ('묶인 장애', family)}
            sc['sections'] = sections[:-1] + [dict(title='주요 장애', related='major'), dict(title='묶인 장애', related='family')] + sections[-1:]

            def leads(p, obj):
                people = lookups.around(p.organization, obj).order_by('profile__full_name', 'user__username')
                return {'major_leads': [dict(value=str(x.id), label=x.display_name) for x in people if s.staff(x, obj)]}

            def others(p, obj):
                from .models import IncidentParent
                linked = IncidentParent.objects.filter(organization=p.organization)
                rows = s.ticket_query(p, True).filter(status__in=inc.OPEN).exclude(id=obj.id).exclude(id__in=linked.values('child_id')).exclude(id__in=linked.values('parent_id')).order_by('-created_at')
                return {'child_candidates': [dict(value=str(t.id), label=f'{t.number} · {t.title}') for t in rows[:inc.MAX_CHILDREN] if s.staff(p, t)]}
            sc['commands'] = list(sc['commands']) + [
                dict(key='itsm_security', label='보안 사고로 보내기', title='보안 사고로 보내기', dialog=True, url='/api/v1/itsm/incidents/{id}/security', version=True, leave=sc['base'],
                     when=lambda p, d: d.get('can_mark_security'), note='보안 그룹으로 보내고 지금 담당자를 비웁니다. 접수 단계이면 보안 그룹이 [접수]를 누르고, 처리 단계이면 단계는 그대로이고 보안 그룹이 [내가 담당하기]로 이어서 처리합니다. 보내고 나면 보안 그룹과 등록한 사람만 이 장애를 볼 수 있습니다.',
                     fields=[dict(key='reason', label='사유 (필수)', type='textarea', required=True)]),
                dict(key='major_declare', label='주요 장애 지정', title='주요 장애 지정', dialog=True, url='/api/v1/itsm/incidents/{id}/major', version=True, choices=leads,
                     when=lambda p, d: d.get('can_declare_major'), constants=lambda p, d: {'action': 'DECLARE'}, note='책임자를 정하고 서비스 관리자에게 알립니다. 처리완료 뒤 사후 검토를 적어 끝냅니다.',
                     fields=[dict(key='lead_id', label='책임자', type='select', choices='major_leads', required=True), dict(key='reason', label='사유와 영향 범위', type='textarea', required=True)]),
                dict(key='major_end', label='주요 장애 사후 검토', title='주요 장애 사후 검토', dialog=True, url='/api/v1/itsm/incidents/{id}/major', version=True,
                     when=lambda p, d: d.get('can_end_major') and d['status'] == 'CLOSED', constants=lambda p, d: {'action': 'END'},
                     fields=[dict(key='review', label='검토 내용 (경과·원인·개선할 점)', type='textarea', required=True)]),
                dict(key='child_link', label='장애 묶기', title='같은 원인의 장애 묶기', dialog=True, url='/api/v1/itsm/incidents/{id}/children', version=True, choices=others,
                     when=lambda p, d: d.get('can_link_child'), constants=lambda p, d: {'action': 'LINK'}, note=f'고른 장애가 이 장애의 자식이 됩니다(한 단계, 최대 {inc.MAX_CHILDREN}건). 이 장애를 처리완료하면 함께 끝납니다.',
                     fields=[dict(key='ticket_ids', label='장애 (복수 선택)', type='multiselect', choices='child_candidates', required=True)]),
                dict(key='child_unlink', label='묶음 해제', title='묶음 해제', dialog=True, url='/api/v1/itsm/incidents/{id}/children', version=True, when=lambda p, d: d.get('can_unlink_child'),
                     choices=lambda p, obj: {'child_rows': [dict(value=c['id'], label=f"{c['number']} · {c['title']}") for c in obj._screen_data.get('children') or []]},
                     constants=lambda p, d: {'action': 'UNLINK'}, fields=[dict(key='ticket_ids', label='뺄 장애 (복수 선택)', type='multiselect', choices='child_rows', required=True)])]
            sc['value_labels'] = {**sc['value_labels'], 'priority': lambda v, d: '접수에서 확정' if d.get('levels_pending') else v}
        else:
            def ser(o, p):
                d = serialize(o, p)
                d['ask_levels'], d['ask_known_error'] = inc.levels_pending(key, o), inc.setting(o, key, 'known_error') == 'ASK'
                if d['ask_levels']: d['levels_pending'] = True
                d['finish_text'], d['kind_default'] = d.get('resolution') or d.get('workaround'), d.get('resolution_kind') or 'PERMANENT'
                if d.get('risk_button'): d['review_default'] = prb.review_date(o).isoformat()
                return d
            reason = lambda label: [dict(key='reason', label=label, type='textarea', required=True)]
            kinds, choices = [dict(value=k, label=v) for k, v in prb.KINDS.items() if k != 'UNKNOWN'], sc['choices']
            # [위험 수용] is a button of its own while the policy is on
            sc['choices'] = lambda p, obj: {**choices(p, obj), 'solution_kinds': [k for k in kinds if k['value'] != 'RISK_ACCEPTED' or not prb.can_accept_risk(obj)]}
            known = dict(key='known_error', label='알려진 오류 여부 · 예이면 담당자용 지식으로 등록', type='select', options=yes_no('예', '아니오'), when='ask_known_error', required=True)
            solution = [dict(key='resolution_kind', label='해결 구분', type='select', choices='solution_kinds', required=True, default='kind_default', no_blank=True)]
            spec['inputs'] = {**inputs, 'START': ask + inputs['START'], 'KNOWN_ERROR': inputs['KNOWN_ERROR'][:2] + [known] + inputs['KNOWN_ERROR'][2:],
                              'RESOLVE': inputs['RESOLVE'][:1] + solution + inputs['RESOLVE'][1:], 'RECUR': [dict(key='incident', label='재발한 장애 번호', type='text')] + reason('재발 내용'), 'GIVE_UP': reason('분석한 내용과 근거'),
                              'ACCEPT_RISK': [dict(key='reason', label='고치지 않는 사유', type='textarea', required=True), dict(key='workaround', label='우회 방법', type='textarea', required=True, default='workaround'),
                                              dict(key='review_on', label='재검토일', type='date', required=True, default='review_default')],
                              'CONFIRM': [dict(key='resolution_kind', label='해결 구분', type='select', options=[dict(value=k, label=v) for k, v in prb.KINDS.items()], required=True, default='kind_default', no_blank=True),
                                          dict(key='review_on', label='재검토일 · 위험 수용일 때', type='date', default='review_on'), dict(key='reason', label='확인 의견', type='textarea')],
                              'REANALYSE': reason('다시 분석할 내용')}
            spec['labels'] = {**labels, 'CLOSE': '관찰 종료', 'RECUR': '재발', 'GIVE_UP': '원인 미확인', 'ACCEPT_RISK': '위험 수용', 'CONFIRM': '종료 확인', 'REANALYSE': '다시 분석'}
            spec['notes'] = {**(spec.get('notes') or {}), 'RECUR': lambda d: '관찰하는 동안 같은 장애가 다시 생겼을 때 원인 분석으로 되돌립니다.', 'GIVE_UP': lambda d: '해결 구분을 "원인 미확인"으로 남기고 종료 단계로 보냅니다.',
                             'ACCEPT_RISK': lambda d: '재발 관찰 없이 종료 단계로 보냅니다. 재검토일에 문제 관리자에게 알립니다.', 'REANALYSE': lambda d: '해결 구분을 받아들이지 않고 원인 분석으로 되돌립니다.',
                             'CLOSE': lambda d: '관찰 기간을 채우지 않고 종료합니다.'}
            sc['commands'] = list(sc['commands']) + [
                dict(key='finish_incidents', label='연결 장애 처리완료', title='연결 장애 처리완료', dialog=True, url='/api/v1/itsm/problems/{id}/finish', version=True, when=lambda p, d: d.get('can_finish_incidents'),
                     choices=lambda p, obj: {'finish_rows': [dict(value=str(t.id), label=f'{t.number} · {t.title}') for t in prb.open_incidents(p, obj)[:prb.MAX_FINISH] if s.staff(p, t)]},
                     note='고른 장애를 이 문제의 해결 내용으로 함께 처리완료합니다.',
                     fields=[dict(key='incident_ids', label='장애 (복수 선택)', type='multiselect', choices='finish_rows', required=True),
                             dict(key='resolution', label='조치 내용', type='textarea', required=True, default='finish_text')])]
            sc['commands'].append(
                dict(key='risk_review', label='위험 수용 재검토', title='위험 수용 재검토', dialog=True, url='/api/v1/itsm/problems/{id}/risk', version=True, when=lambda p, d: d.get('can_review_risk'),
                     note='계속 받아들이면 다음 재검토일을 적습니다. 비우면 재검토를 끝냅니다. 고치기로 하면 새 문제로 등록합니다.',
                     fields=[dict(key='reason', label='재검토 의견', type='textarea', required=True), dict(key='review_on', label='다음 재검토일', type='date')]))
            priority = sc['value_labels']['priority']
            sc['value_labels'] = {**sc['value_labels'], 'priority': lambda v, d: '접수에서 확정' if d.get('levels_pending') else priority(v, d)}
        sc['serialize'] = ser
        return sc
    return wrapped


def _with_recommendations(key, build):
    """Recommendations (AI-01, ADR-051): similar records, knowledge and assignees with score and reasons, and the
    command that adopts or dismisses one. Shown only to the people who work the record, and only while
    the policy assist.recommend shows them. When it does not, the tab and command keys stay registered, so application
    definitions saved with them remain valid."""
    def wrapped():
        from . import recommend as rec

        def visible(p, obj):
            return rec.visible(p.organization) and rec.can_view(p, key, obj)
        sc = build()
        tabs = sc['tabs']

        def current(p, obj):
            if not hasattr(obj, '_recommendations'):
                obj._recommendations = rec.recommend(p, key, obj) if visible(p, obj) else None
            return obj._recommendations

        def section(p, obj, params):
            result = current(p, obj)
            if result is None: return None
            rows = []
            for i in result['categories'] + result['groups'] + result['assignees'] + result['similar'] + result['drafts']:
                label = dict(text=i['label'], url=i['url']) if i.get('url') else i['label']
                why = ' · '.join(i['reasons'])
                if i.get('resolution'): why += f" · 해결: {i['resolution'][:120]}"
                rows.append([rec.KIND_LABELS[i['kind']], label, str(i['score']), why])
            return dict(kind='table', columns=['구분', '추천', '점수', '근거'], rows=rows,
                        empty='추천할 항목이 없습니다.',
                        note='제목·본문 단어, 같은 구성항목·자산, 담당자의 유사 건 처리 이력과 현재 진행 건수로 계산합니다. 자동으로 적용되지 않으며, 채택·부적합 판단은 기록됩니다. 추천 지식은 상단 [지식 검색]에서 봅니다.')

        def decided(p, obj, params):
            if current(p, obj) is None: return None
            rows = rec.history(obj)
            if not rows: return None
            return dict(kind='timeline', empty='', items=[dict(title=f'{rec.KIND_LABELS[f.kind]} {rec.OUTCOME_LABELS[f.outcome]} · {f.target_label}', at=f.created_at.isoformat(),
                                                               actor=f.actor.display_name, text=f.note or ' · '.join(f.reasons)) for f in rows])
        sc['tabs'] = lambda: {**tabs(), 'recommendations': ('추천', section), 'recommendation_feedback': ('추천 채택 기록', decided)}
        sections = list(sc['sections'])
        sc['sections'] = sections[:-1] + [dict(title='추천', related='recommendations'), dict(title='추천 채택 기록', related='recommendation_feedback')] + sections[-1:]

        def choices(p, obj):
            result = current(p, obj) or dict(similar=[], knowledge=[], assignees=[], categories=[], groups=[], drafts=[])
            return {'rec_items': [dict(value=f"{i['kind']}:{i['id']}", label=f"{rec.KIND_LABELS[i['kind']]} · {i['label'][:80]} ({i['score']})",
                                       extra={'kind': i['kind'], 'target_id': i['id']}) for i in result['categories'] + result['groups'] + result['assignees'] + result['similar'] + result['drafts']]}
        outcomes = [dict(value='ADOPTED', label='채택 · 분류·처리그룹·담당자는 바로 바꿉니다'), dict(value='DISMISSED', label='부적합 · 다시 추천하지 않습니다')]
        sc['commands'] = list(sc.get('commands', [])) + [
            dict(key='recommendation', section='recommendations', button='채택 · 부적합', label='추천 판단 저장', title='추천 채택 · 부적합', url='/api/v1/recommendations/{id}', version=True, choices=choices,
                 when=lambda p, d: d.get('can_recommend'),
                 note='채택한 담당자는 작업그룹을 유지한 채 할당되고 처리 이력에 근거가 남습니다. 부적합은 사유가 필요합니다.',
                 fields=[dict(key='rec_item', label='추천 항목', type='select', choices='rec_items', required=True, extra_only=True),
                         dict(key='outcome', label='판단', type='select', options=outcomes, required=True, no_blank=True),
                         dict(key='note', label='메모 · 부적합 사유', type='textarea')])]
        serialize = sc['serialize']

        def ser(o, p):
            d = serialize(o, p)
            d['can_recommend'] = visible(p, o)
            return d
        sc['serialize'] = ser
        return sc
    return wrapped


def _knowledge():
    from . import knowledge as kb, knowledge_rules as rules
    from .models import Group
    from .templatetags.desk_tags import local_time

    def serialize(o, p):
        d = kb.data(p, o, True)
        d['group_ids'] = [g['id'] for g in d['groups']]
        d['subtitle'] = ' · '.join(x for x in [kb.KIND_LABELS[d['kind']], f"{d['revision']}판" if d['revision'] > 1 else '', d['category'],
                                               '지정 그룹: ' + ', '.join(g['name'] for g in d['groups']) if d['audience'] == 'GROUP' else rules.AUDIENCES[d['audience']],
                                               f"출처 {d['source']['number']}" if d.get('source') else ''] if x)
        o._screen_data = d
        return d

    def tabs():
        def body(p, obj, params):
            d = obj._screen_data
            pairs = [(label, d[k]) for k, label in (('symptom', '증상 · 질문'), ('cause', '원인'), ('resolution', '해결 · 답변 · 우회 방법')) if d.get(k)]
            return dict(kind='pairs', pairs=pairs)

        def compare(p, obj, params):
            if not obj.revises_id or obj.status not in ('DRAFT', 'REVIEW'): return None
            old = obj.revises
            rows = [(label, getattr(old, k) or '-') for k, label in (('title', '제목'), ('symptom', '증상 · 질문'), ('cause', '원인'), ('resolution', '해결 · 답변 · 우회 방법')) if getattr(old, k) != getattr(obj, k)]
            return dict(kind='pairs', pairs=rows, empty='공개 중인 판과 내용이 같습니다.', note=f'공개 중인 {old.revision}판({old.number})에서 달라진 항목의 이전 내용입니다. 승인하면 이 내용으로 바뀝니다.')

        def versions(p, obj, params):
            if not kb.writer(p): return None
            top = obj.revises or obj
            rows = [top, *top.revisions.exclude(status='RETIRED', published_at__isnull=True).order_by('-revision')]
            if len(rows) < 2: return None
            rows.sort(key=lambda a: (-a.revision, a.id != top.id))
            return dict(kind='table', columns=['판', '번호', '상태', '공개', '승인'], rows=[[f'{a.revision}판', dict(text=a.number, url=f'/knowledge/{a.id}') if a.id != obj.id else a.number,
                '공개 중' if a.status == 'PUBLISHED' else '이전 판' if a.status == 'RETIRED' and a.revises_id else kb.STATUS_LABELS[a.status],
                local_time(a.published_at) if a.published_at else '-', a.published_by.display_name if a.published_by_id else '-'] for a in rows], empty='')

        def rating(p, obj, params):
            d = obj._screen_data
            pairs = [('유효 확인 기한', d['valid_until'][:10])] if d['valid_until'] else []
            if d['rating']:
                r = d['rating']
                pairs += [('도움됨', f"{r['helpful']}명"), ('도움 안 됨', f"{r['unhelpful']}명"), ('조회', f"{r['views']}회")]
                if d.get('can_rate') or r['mine'] is not None: pairs.append(('내 평가', {True: '도움됨', False: '도움 안 됨'}.get(r['mine'], '-')))  # the author does not rate
            return dict(kind='pairs', pairs=pairs) if pairs and obj.status == 'PUBLISHED' else None

        def source(p, obj, params):
            d = obj._screen_data
            if not d.get('source'): return None
            src = d['source']
            return dict(kind='timeline', empty='', items=[dict(title=f"{src['number']} 에서 등록", link=dict(url=src['url'], label='원 건 보기 →') if src.get('url') else None)])

        def history(p, obj, params):
            found = _record_history('KNOWLEDGE', kb.STATUS_LABELS)(p, obj, params)
            return found if kb.writer(p) else dict(found, items=[dict(h, text='') for h in found['items']])  # what a reviewer wrote stays with the writers
        return {'history': (HISTORY, history), 'body': ('내용', body), 'compare': ('이전 판과 비교', compare), 'versions': ('판 이력', versions), 'rating': ('유효 기간 · 평가', rating), 'source': ('출처', source)}
    kinds = [dict(value=k, label=v) for k, v in kb.KIND_LABELS.items()]
    audience = [dict(value=k, label=v) for k, v in rules.AUDIENCES.items()]

    def choices(p, obj=None): return {'groups': [dict(value=str(g.id), label=g.name) for g in Group.objects.filter(organization=p.organization, active=True).order_by('name')]}
    def replaced(p, d): return d['status'] == 'RETIRED' and d.get('revises')
    fields = [dict(key='kind', label='유형', type='select', options=kinds, required=True, no_blank=True),
              dict(key='title', label='제목', type='text', required=True), dict(key='symptom', label='증상 · 질문', type='textarea'),
              dict(key='cause', label='원인', type='textarea'), dict(key='resolution', label='해결 · 답변 · 우회 방법', type='textarea', required=True),
              dict(key='keywords', label='검색어 (쉼표 구분)', type='text'), dict(key='category', label='분류', type='text')]
    scope = [dict(key='audience', label='공개 범위', type='select', options=audience, required=True, no_blank=True, default='audience', help='담당자용은 요청자에게 보이지 않습니다. 지정 그룹은 고른 작업그룹의 구성원에게, 전체는 공개한 뒤 포털 검색에서 모두에게 보입니다.'),
             dict(key='group_ids', label='공개할 작업그룹 · 1~10개', type='multiselect', choices='groups', default='group_ids', show_for='audience:GROUP')]
    reason = dict(key='reason', label='사유', type='text')
    return dict(
        object='KNOWLEDGE', base='/knowledge', eyebrow='KNOWLEDGE', title='지식 · FAQ',
        description='사용 방법, 자주 묻는 질문, 작업 안내, 알려진 오류를 찾습니다. 담당자가 작성하고, 서비스·변경 관리자가 게시하거나 검토해 공개를 승인합니다.',
        list_title='지식 목록', empty='찾는 지식이 없습니다.', page_scope='knowledge',
        modes={'kedb': dict(title=lambda p: '알려진 오류', description='원인과 우회 방법이 확인된 알려진 오류입니다.', page_scope='knowledge:kedb',
                            query=lambda p: rules.current_only(kb.query(p)).filter(kind='KEDB'))},
        query=lambda p: rules.current_only(kb.query(p)), opened=rules.opened, serialize=serialize, list_serialize=lambda o, p: kb.data(p, o), get=kb.get,
        search=lambda q: Q(title__icontains=q) | Q(keywords__icontains=q) | Q(symptom__icontains=q) | Q(number__icontains=q), search_label='제목 · 검색어 · 증상',
        filters=[dict(param='kind', label='유형', values=list(kb.KIND_LABELS), field='kind', error='유형을 확인하십시오.', labels=kb.KIND_LABELS.get),
                 dict(param='status', label='상태', values=list(kb.STATUS_LABELS), field='status', error='상태를 확인하십시오.', labels=kb.STATUS_LABELS.get)],
        list_columns=['title', 'kind', 'category', 'status', 'updated_at'], link_sub='number',
        value_labels={'kind': lambda v, d: kb.KIND_LABELS.get(v, v), 'status': lambda v, d: kb.STATUS_LABELS.get(v, v), 'updated_at': lambda v, d: local_time(v)},
        heading=dict(eyebrow='number', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='내용', related='body'), dict(title='이전 판과 비교', related='compare'), dict(title='유효 기간 · 평가', related='rating'), dict(title='판 이력', related='versions'), dict(title='출처', related='source')],
        tabs=tabs, choices=choices, record_links=lambda p, d: [(f"/knowledge/{d['revises']['id']}", '공개 중인 판 보기 →')] if replaced(p, d) or d.get('revises') else [],
        actions=dict(url='/api/v1/knowledge/{id}/actions', field='action', allowed='allowed_actions', label='지식 처리',
                     labels={'PUBLISH': '공개', 'REVISE': '개정', 'RETIRE': '폐기'},
                     notes={'REVISE': lambda d: '설정에 따라 이 지식을 초안으로 돌리거나, 공개 중인 판을 그대로 두고 개정본을 만듭니다.', 'CONFIRM': lambda d: '내용이 지금도 맞으면 누르십시오. 유효 기간이 오늘부터 다시 시작합니다.'},
                     inputs={'SUBMIT': [reason], 'APPROVE': [dict(reason, label='검토 의견')], 'REJECT': [dict(reason, label='반려 사유 (필수)', required=True)], 'CONFIRM': [reason], 'PUBLISH': [reason], 'REVISE': [reason], 'RETIRE': [dict(reason, label='사유 (필수)', required=True)]}),
        edit=dict(when='can_edit', method='POST', url='/api/v1/knowledge/{id}/update', title='지식 수정', button='수정 저장', fields=fields + scope),
        commands=[
            dict(key='kb_rate', button='평가', label='평가 저장', title='도움이 되었습니까?', url='/api/v1/knowledge/{id}/ratings', when=lambda p, d: d.get('can_rate'),
                 fields=[dict(key='helpful', label='평가', type='select', required=True, options=[dict(value='Y', label='도움됨'), dict(value='N', label='도움 안 됨')])])],
        create=dict(allowed=lambda p: kb.writer(p), choices=choices, url='/api/v1/knowledge', title='지식 작성', eyebrow='KNOWLEDGE', button='지식 등록', link='+ 지식 등록',
                    description='등록하면 작성 단계로 저장됩니다. 상세 화면에서 검토를 요청하거나 공개합니다.', fields=fields + scope),
    )


def _sla_contract():
    """SLA contract (ADR-021): service catalog (group → service → KPI), monthly results and overall score per 차수."""
    from django.utils import timezone
    from . import slm
    from .models import SlaContract, SlaKpiDefinition, SlaKpiResult, Group as G
    from .templatetags.desk_tags import local_time

    def serialize(o, p):
        d = slm.data(p, o, True)
        d['heading_line'] = f"{d['number']} · {d['code']} · {d['degree']}차"
        d['subtitle'] = ' · '.join(x for x in [d['customer'], f"{d['starts_on']} ~ {d['ends_on']}", f"KPI {d['kpi_count']}개 · 가중치 합 {d['weight_total']}"] if x)
        o._screen_data = d
        return d

    def _year(params):
        try:
            y = int(params.get('year') or timezone.localdate().year)
            return y if 2000 <= y <= 2100 else timezone.localdate().year
        except ValueError:
            return timezone.localdate().year

    def tabs():
        def catalog(p, obj, params):
            d = obj._screen_data
            names = {n['id']: n for n in d['services']}
            rows = []
            for n in d['services']:
                if n['level'] != 'GROUP': continue
                services = [x for x in d['services'] if x['parent_id'] == n['id']]
                if not services: rows.append([n['name'], '-', '-', '', '', '', '', '', '', ''])
                for sv in services:
                    lines = [l for l in d['kpis'] if l['service_id'] == sv['id']]
                    if not lines: rows.append([n['name'], sv['name'], '-', '', '', '', '', '', '', ''])
                    for l in lines:
                        k = l['kpi']
                        rows.append([n['name'], sv['name'], f"{k['name']} ({k['code']})", slm.MEASURE_LABELS[k['measure']], slm.PERIOD_LABELS[k['period']],
                                     f"{l['target']} {k['unit']}", f"{l['minimum']} {k['unit']}", l['weight'], l['bands'] or '-', l['group']['name'] if l['group'] else '전체'])
            return dict(kind='table', columns=['서비스그룹', '서비스', 'KPI', '측정', '주기', '목표', '최소', '가중치', '구간표', '집계 범위'], rows=rows,
                        note=f"1단계 서비스그룹 → 2단계 서비스 → 3단계 KPI. 가중치 합계 {d['weight_total']} (적용하려면 100).",
                        empty='서비스그룹을 먼저 등록하십시오.')

        def results(p, obj, params):
            d = obj._screen_data
            if not d['kpis']: return None
            year = _year(params)
            found = {}
            l_shown = lambda r: slm.shown(r.contract_kpi.kpi, r.value)
            for r in SlaKpiResult.objects.filter(contract_kpi__contract=obj, period_end__year=year).select_related('contract_kpi__kpi'):
                found[(str(r.contract_kpi_id), r.period_end.month)] = r
            rows = []
            for l in d['kpis']:
                cells = [f"{l['kpi']['name']} ({l['kpi']['unit']})"]
                for m in range(1, 13):
                    r = found.get((l['id'], m))
                    cells.append('-' if not r else '제외' if r.excluded else '대상 없음' if r.value is None else f"{l_shown(r)} · {slm._dec(r.score)}점")
                rows.append(cells)
            return dict(kind='table', columns=['KPI', *[f'{m}월' for m in range(1, 13)]], rows=rows,
                        note=f'{year}년 실적 · 점수 계산: {slm.SCORING[slm.setting(obj.organization, "scoring")]}, 구간표가 있는 지표는 구간표. 분기·연 지표는 기간이 끝나는 월에 표시합니다. 다른 연도는 주소에 ?year=YYYY.',
                        empty='')

        def scores(p, obj, params):
            year = _year(params)
            months, total = slm.month_scores(obj, year)
            if not months: return dict(kind='table', columns=['월', '종합점수', '등급', '반영 가중치'], rows=[], empty=f'{year}년 집계된 실적이 없습니다.')
            rows = [[f'{year}-{m:02d}', slm._dec(v['score']), slm.grade(v['score']), f"{slm._dec(v['coverage'])}%"] for m, v in sorted(months.items())]
            return dict(kind='table', columns=['월', '종합점수', '등급', '반영 가중치'], rows=rows, empty='',
                        note=f'{year}년 종합점수 {slm._dec(total)}점 ({slm.grade(total)}) · 월 점수 = 실적이 있는 KPI 점수의 가중 평균, 연 점수 = 월 점수 평균. 등급: 탁월 95 · 우수 90 · 보통 80 · 미흡 70 이상, 그 미만 불량.')

        def degrees(p, obj, params):
            rows = SlaContract.objects.filter(organization=obj.organization, code=obj.code).order_by('degree')
            return dict(kind='timeline', empty='', items=[dict(title=f'{c.degree}차 · {c.starts_on} ~ {c.ends_on} · {slm.STATUS_LABELS[c.status]}', at=c.created_at.isoformat(),
                                                               link=dict(url=f'/slm/contracts/{c.id}', label='보기 →') if c.id != obj.id else None) for c in rows])

        def evaluations(p, obj, params):
            from . import slm_evaluation as ev
            rows = [ev.data(p, e) for e in ev.query(p).filter(contract=obj).order_by('-month', '-revision')[:36]]
            if not rows and not ev.used(obj.organization): return None
            return dict(kind='table', columns=['평가 월', '단계', '종합점수', '등급', '확정'], empty='아직 시작한 월 평가가 없습니다. 적용 중인 계약은 달마다 자동으로 시작합니다.',
                        rows=[[dict(text=e['month'] + (f" · 정정 {e['revision'] - 1}차" if e['revision'] > 1 else ''), url=f"/slm/evaluations/{e['id']}"),
                               ev.STATUS_LABELS[e['status']] + (f" · {e['mark']}" if e['mark'] else ''), e['score'] or '-', e['grade'], local_time(e['finalized_at']) if e['finalized_at'] else '-'] for e in rows])

        def compare(p, obj, params):
            if not obj.previous_id or obj.status not in ('DRAFT', 'APPLYING'): return None
            before = {(l['service'], l['kpi']): l['shown'] for l in _terms(obj.previous)}
            after = {(l['service'], l['kpi']): l['shown'] for l in _terms(obj)}
            rows = [[*key, before.get(key, '-'), after.get(key, '-')] for key in sorted({*before, *after}) if before.get(key) != after.get(key)]
            return dict(kind='table', columns=['서비스', 'KPI', f'{obj.previous.degree}차', f'{obj.degree}차'], rows=rows, empty='이전 차수와 지표·목표·가중치가 같습니다.')

        def _terms(contract):
            return [dict(service=l.service.name, kpi=l.kpi.name, shown=f'목표 {slm._dec(l.target)} · 최소 {slm._dec(l.minimum)} · 가중치 {slm._dec(l.weight)}' + (f' · {slm.bands_text(l.bands)}' if l.bands else ''))
                    for l in contract.kpis.select_related('service', 'kpi')]

        def live(p, obj, params):
            if obj.status != 'ACTIVE' or not obj._screen_data['kpis']: return None
            from . import slm_live
            snap = slm_live.snapshot(obj)
            rows = [[l['service'], f"{l['kpi']} ({l['code']})", f"{l['period_start']} ~ {l['period_end']}", f"{l['value'] or '-'} {l['unit']}",
                     f"{l['target']} / {l['minimum']}", l['score'] or '-', l['level_label'],
                     f"{l['at_risk']} / {l['breached']}" if 'at_risk' in l else '-', l['source']] for l in snap['lines']]
            return dict(kind='table', columns=['서비스', 'KPI', '기간', '현재 값', '목표 / 최소', '점수', '수준', '위험 / 위반', '출처'], rows=rows, empty='',
                        note=f"현재 점수 {snap['score'] or '-'}{'점 · ' + snap['grade'] if snap['score'] else ''} · 이번 측정 기간을 지금까지 계산한 값입니다(저장하지 않음). "
                             f"위험은 해결 기한이 {slm_live.WARN_HOURS}시간 안에 끝나는 미해결 장애, 위반은 기한이 지난 미해결 장애입니다. 전체 계약은 실시간 SLA 현황(/slm/live).")
        return {'catalog': ('서비스 카탈로그 · KPI', catalog), 'live': ('실시간 현황', live), 'results': ('월별 실적', results), 'scores': ('종합점수', scores), 'degrees': ('차수 이력', degrees), 'evaluations': ('월 평가', evaluations), 'compare': ('이전 차수와 비교', compare), 'history': (HISTORY, _record_history('SLA_CONTRACT', slm.STATUS_LABELS))}

    def choices(p, obj):
        d = obj._screen_data
        slm.ensure(p.organization)
        return {'slm_groups': [dict(value=n['id'], label=n['name']) for n in d['services'] if n['level'] == 'GROUP'],
                'slm_services': [dict(value=n['id'], label=n['name']) for n in d['services'] if n['level'] == 'SERVICE'],
                'slm_pool': [dict(value=str(k.id), label=f'{k.name} ({k.code} · {slm.MEASURE_LABELS[k.measure]} · {k.unit})')
                             for k in SlaKpiDefinition.objects.filter(organization=p.organization, active=True).order_by('code')],
                'slm_scope': [dict(value=str(g.id), label=g.name) for g in G.objects.filter(organization=p.organization, active=True).order_by('name')],
                'slm_items': [dict(value=l['id'], label=f"KPI · {l['kpi']['name']}") for l in d['kpis']] + [dict(value=n['id'], label=f"{'서비스그룹' if n['level'] == 'GROUP' else '서비스'} · {n['name']}") for n in d['services']],
                'slm_manual': [dict(value=l['id'], label=f"{l['kpi']['name']} ({slm.PERIOD_LABELS[l['kpi']['period']]} · {l['kpi']['unit']})") for l in d['kpis'] if l['kpi']['measure'] == 'MANUAL']}

    version = lambda p, d: {}
    reason = dict(key='reason', label='사유', type='text')
    fields = [dict(key='name', label='계약명', type='text', required=True), dict(key='customer', label='고객(수요 기관)', type='text'),
              dict(key='provider', label='서비스 제공자', type='text'), dict(key='starts_on', label='계약 시작일', type='date', required=True),
              dict(key='ends_on', label='계약 종료일', type='date', required=True), dict(key='description', label='설명', type='textarea')]
    month = dict(key='month', label='측정 월 (YYYY-MM)', type='text', required=True)
    url = '/api/v1/slm/contracts/{id}/'
    return dict(
        object='SLA_CONTRACT', base='/slm/contracts', eyebrow='SERVICE LEVEL', title='SLA 계약 · KPI 실적',
        description='SLA 계약을 차수별로 관리하고, 서비스그룹 → 서비스 → KPI 3단계 카탈로그의 목표·최소 수준·가중치와 월 실적, 계약 종합점수를 확인합니다.',
        list_title='SLA 계약 목록', empty='등록된 SLA 계약이 없습니다.', page_scope='slm_contract_page',
        query=slm.query, serialize=serialize, list_serialize=lambda o, p: slm.data(p, o), get=slm.get,
        search=lambda q: Q(name__icontains=q) | Q(code__icontains=q) | Q(customer__icontains=q) | Q(number__icontains=q), search_label='계약명 · 코드 · 고객',
        filters=[dict(param='status', label='상태', values=list(slm.STATUS_LABELS), field='status', error='상태를 확인하십시오.', labels=slm.STATUS_LABELS.get)],
        list_columns=['name', 'degree', 'customer', 'starts_on', 'ends_on', 'status'], link_sub='number',
        value_labels={'status': lambda v, d: slm.STATUS_LABELS.get(v, v), 'degree': lambda v, d: f'{v}차'},
        heading=dict(eyebrow='heading_line', title='title', subtitle='subtitle', badge='status'),
        detail_labels={'description': '설명'},
        sections=[dict(title='계약 정보', attributes=['code', 'degree', 'customer', 'provider', 'starts_on', 'ends_on', 'description']),
                  dict(title='서비스 카탈로그 · KPI', related='catalog'), dict(title='실시간 현황', related='live'), dict(title='종합점수', related='scores'),
                  dict(title='월별 실적', related='results'), dict(title='월 평가', related='evaluations'), dict(title='이전 차수와 비교', related='compare'), dict(title='차수 이력', related='degrees'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices,
        actions=dict(url=url + 'actions', field='action', allowed='allowed_actions', label='계약 처리', leave='/slm/contracts', labels={'CLOSE': '계약 종료', 'CANCEL': '작성 취소'},
                     notes={'ACTIVATE': lambda d: '적용하면 같은 계약 코드의 이전 차수는 종료되고, 적용한 차수는 고칠 수 없습니다.', 'APPLY': lambda d: '작성자가 아닌 서비스 관리자에게 적용을 요청합니다.', 'CANCEL': lambda d: '쓰지 않을 차수를 지우지 않고 취소로 남깁니다. 취소한 차수 번호는 다시 쓰지 않습니다.'},
                     inputs={'APPLY': [reason], 'REJECT': [dict(reason, label='반려 사유 (필수)', required=True)], 'ACTIVATE': [dict(reason, label='의견')], 'CLOSE': [reason], 'CANCEL': [dict(reason, label='취소 사유 (필수)', required=True)]}),
        edit=dict(when='can_edit', method='POST', url=url + 'update', title='계약 정보 수정', button='수정 저장', fields=fields),
        commands=[
            dict(key='slm_group', section='catalog', label='서비스그룹 추가', title='1단계 · 서비스그룹 추가', url=url + 'services', version=True, when=lambda p, d: d.get('can_edit'),
                 constants=lambda p, d: {'level': 'GROUP'}, fields=[dict(key='name', label='서비스그룹명', type='text', required=True), dict(key='description', label='설명', type='text')]),
            dict(key='slm_service', section='catalog', label='서비스 추가', title='2단계 · 서비스 추가', url=url + 'services', version=True, when=lambda p, d: d.get('can_edit'), choices=choices,
                 constants=lambda p, d: {'level': 'SERVICE'}, fields=[dict(key='parent_id', label='서비스그룹', type='select', choices='slm_groups', required=True),
                                                                     dict(key='name', label='서비스명', type='text', required=True), dict(key='description', label='설명', type='text')]),
            dict(key='slm_kpi', section='catalog', label='KPI 추가', title='3단계 · KPI 추가', url=url + 'kpis', version=True, when=lambda p, d: d.get('can_edit'), choices=choices,
                 note='높을수록 좋은 지표는 최소 ≤ 목표, 낮을수록 좋은 지표는 최소 ≥ 목표로 입력합니다. 가중치 합계가 100이 되어야 적용할 수 있습니다.',
                 fields=[dict(key='service_id', label='서비스', type='select', choices='slm_services', required=True),
                         dict(key='kpi_id', label='KPI (Pool)', type='select', choices='slm_pool', required=True),
                         dict(key='target', label='목표 수준', type='number', required=True), dict(key='minimum', label='최소 수준', type='number', required=True),
                         dict(key='weight', label='가중치', type='number', required=True),
                         dict(key='bands', label='점수 구간표 (선택) · 예: 99.9=100, 99=80, 95=60', type='text'),
                         dict(key='group_id', label='집계 범위 · 작업그룹 (자동 지표, 비우면 전체)', type='select', choices='slm_scope')]),
            dict(key='slm_remove', section='catalog', label='삭제', title='카탈로그 항목 삭제', url=url + 'remove', version=True, when=lambda p, d: d.get('can_edit') and (d['kpis'] or d['services']), choices=choices,
                 fields=[dict(key='item_id', label='삭제할 항목 (하위 항목이 없어야 함)', type='select', choices='slm_items', required=True)]),
            dict(key='slm_aggregate', section='results', button='월 실적 집계', label='집계', title='월 실적 집계', url=url + 'aggregate', version=True, when=lambda p, d: d.get('can_measure') and not d['evaluated'],
                 note='자동 집계 지표를 다시 계산합니다(수기 지표는 그대로). 지난달 실적은 매월 초 자동으로 집계됩니다.', fields=[month]),
            dict(key='slm_result', section='results', button='실적 입력', label='실적 저장', title='수기 KPI 실적 입력', url=url + 'results', version=True, choices=choices,
                 when=lambda p, d: d.get('can_enter') and not d['evaluated'] and any(l['kpi']['measure'] == 'MANUAL' for l in d['kpis']),
                 note='분기 지표는 3·6·9·12월, 연 지표는 12월로 입력합니다.',
                 fields=[dict(key='line_id', label='KPI', type='select', choices='slm_manual', required=True), month,
                         dict(key='value', label='실적 값', type='number', required=True), dict(key='evidence', label='증빙 · 문서 이름과 보관 위치', type='text'), dict(key='note', label='근거 · 비고', type='text')]),
            dict(key='slm_eval_start', label='월 평가 시작', title='월 평가 시작', url=url + 'evaluations', version=True, when=lambda p, d: d.get('can_measure') and d['evaluated'],
                 redirect='/slm/evaluations/', redirect_field='id', note='적용 중인 계약의 이번 달과 지난달 평가는 자동으로 시작합니다. 그보다 앞선 달을 평가할 때만 씁니다.', fields=[month]),
            dict(key='slm_renew', label='다음 차수 만들기', title='차수 갱신', url=url + 'renew', version=True, when=lambda p, d: d.get('can_renew'),
                 redirect='/slm/contracts/', redirect_field='id',
                 note='서비스 카탈로그와 KPI를 복사한 다음 차수를 계약 작성 단계로 만듭니다. 적용하면 현재 차수는 종료됩니다.',
                 fields=[dict(key='starts_on', label='계약 시작일', type='date', required=True), dict(key='ends_on', label='계약 종료일', type='date', required=True)]),
        ],
        create=dict(allowed=lambda p: slm.can_manage(p), url='/api/v1/slm/contracts', title='SLA 계약 등록', eyebrow='SERVICE LEVEL', button='SLA 계약 등록', link='+ SLA 계약 등록',
                    description='1차 계약을 계약 작성 단계로 만든 뒤 서비스 카탈로그와 KPI를 등록하고 적용합니다.',
                    fields=[dict(key='code', label='계약 코드', type='text', code_target='sla_contract', required=True), *fields]),
    )


def _record_history(key, names):
    """Status history of a record that keeps it in the change history."""
    def history(p, obj, params):
        from . import change_control as cc
        return dict(kind='timeline', empty='처리 이력이 없습니다.', items=[dict(title=(f"{names.get(h['from'], h['from'])} → " if h['from'] else '') + names.get(h['to'], h['to']), at=h['at'], actor=h['actor'], text=h['reason'])
                                                             for h in cc.history_rows(p, key, obj)])
    return history


def _sla_evaluation():
    """Monthly evaluation of an SLA contract (ADR-070): results, their approval, the score, its confirmation and the improvements."""
    from . import slm, slm_evaluation as ev
    from .change_control import staff
    from .models import Group as G, SlaEvaluation
    from .templatetags.desk_tags import local_time

    def serialize(o, p):
        d = ev.data(p, o, True)
        d['heading_line'] = f"{d['number']} · {d['contract']['number']}"
        d['subtitle'] = ' · '.join(x for x in [d['customer'], f"종합점수 {d['score']}점 ({d['grade']})" if d['score'] else '', f"정정 사유: {d['correction_reason']}" if d['correction_reason'] else ''] if x)
        d['can_link'] = d['can_improve'] and staff(p)
        o._screen_data = d
        return d

    def tabs():
        def lines(p, obj, params):
            d = obj._screen_data
            with_score = ev.scored(obj)
            rows = []
            for l in d['lines']:
                basis = f" ({l['numerator']} / {l['denominator']})" if l['numerator'] and l['denominator'] else ''
                why = slm.EXCLUSIONS.get(l['excluded'], '')
                rows.append([l['service'], f"{l['kpi']} ({l['code']})", slm.MEASURE_LABELS[l['measure']], f"{l['value']} {l['unit']}{basis}" if l['value'] is not None else '-', f"{l['target']} / {l['minimum']}", l['weight'],
                             *([l['score'] or '-'] if with_score else []), ev.level_label(l['level']), ' · '.join(x for x in [why, l['evidence'], l['note']] if x) or '-'])
            return dict(kind='table', columns=['서비스', 'KPI', '측정', '실적', '목표 / 최소', '가중치', *(['점수'] if with_score else []), '판정', '증빙 · 사유'], rows=rows, empty='이 달에 평가하는 KPI가 없습니다.',
                        note='종합점수 = 점수가 있는 KPI의 가중 평균. 대상이 0건이거나 제외한 KPI는 빼고 가중치를 나머지에 나눕니다. 보류(미수집)인 KPI가 있으면 확정할 수 없습니다.')

        def improvements(p, obj, params):
            d = obj._screen_data
            if not d['improvements'] and obj.status not in ('REPORT', 'CLOSED'): return None
            rows = [[i['kpi'], i['plan'], i['owner'], i['due_on'], dict(text=i['link']['number'], url=i['link']['url']) if i['link'] else '-', f"완료 · {i['result']}" if i['done_at'] else '진행 중'] for i in d['improvements']]
            return dict(kind='table', columns=['KPI', '개선 조치', '담당자', '기한', '연결된 건', '결과'], rows=rows, empty='등록한 개선 조치가 없습니다.' if d['missed'] else '목표에 못 미친 지표가 없습니다.')

        def opinion(p, obj, params):
            pairs = [(k, v) for k, v in [('총평', obj.summary), ('고객 의견', obj.customer_opinion)] if v]
            return dict(kind='pairs', pairs=pairs) if pairs else None

        def revisions(p, obj, params):
            rows = list(SlaEvaluation.objects.filter(contract=obj.contract, month=obj.month).order_by('revision'))
            if len(rows) < 2: return None
            return dict(kind='timeline', empty='', items=[dict(title=('최초 평가' if e.revision == 1 else f'정정 {e.revision - 1}차') + f' · {ev.STATUS_LABELS[e.status]}' + (f' · {slm._dec(e.score)}점' if e.score is not None else ''),
                                                               at=e.created_at.isoformat(), text=e.correction_reason, link=dict(url=f'/slm/evaluations/{e.id}', label='보기 →') if e.id != obj.id else None) for e in rows])
        return {'lines': ('KPI 실적', lines), 'improvements': ('개선 조치', improvements), 'opinion': ('총평 · 고객 의견', opinion), 'revisions': ('정정 차수', revisions),
                'history': (HISTORY, _record_history('SLA_EVALUATION', ev.STATUS_LABELS))}

    def choices(p, obj):
        d = obj._screen_data
        named = lambda rows: [dict(value=l['line_id'], label=f"{l['service']} · {l['kpi']} ({l['unit']})") for l in rows]
        out = dict(sle_manual=named(l for l in d['lines'] if l['measure'] == 'MANUAL' and not l['excluded']), sle_lines=named(d['lines']), sle_missed=named(l for l in d['lines'] if l['level'] in ev.MISSED),
                   sle_open=[dict(value=i['id'], label=f"{i['kpi']} · {i['due_on']}") for i in d['improvements'] if not i['done_at']])
        out['sle_owners'] = [dict(value=str(x.id), label=x.display_name) for x in slm.managers(p.organization)]
        out['sle_groups'] = [dict(value=str(g.id), label=g.name) for g in G.objects.filter(organization=p.organization, active=True).order_by('name')]
        out['sle_follow'] = [dict(value=k, label=v) for k, v in ev.FOLLOW_UPS.items() if d['can_link']]
        return out
    reason = dict(key='reason', label='의견', type='text')
    refuse = dict(reason, label='반려 사유 (필수)', required=True)
    url = '/api/v1/slm/evaluations/{id}/'
    return dict(
        object='SLA_EVALUATION', base='/slm/evaluations', eyebrow='SERVICE LEVEL', title='SLA 실적 관리 · 월 평가',
        description='적용 중인 계약의 실적을 달마다 모아 승인하고, 점수를 확정한 뒤 개선 조치와 함께 보고합니다.',
        list_title='월 평가 목록', empty='월 평가가 없습니다. 월 평가 표준 워크플로우에서 켜면 달마다 자동으로 시작합니다.', page_scope='slm_evaluation_page',
        query=ev.query, serialize=serialize, list_serialize=lambda o, p: ev.data(p, o), get=ev.get,
        search=lambda q: Q(number__icontains=q) | Q(contract__name__icontains=q) | Q(contract__code__icontains=q), search_label='번호 · 계약명 · 코드',
        filters=[dict(param='status', label='단계', values=list(ev.STATUS_LABELS), field='status', error='단계를 확인하십시오.', labels=ev.STATUS_LABELS.get)],
        list_columns=['title', 'customer', 'status', 'mark', 'score', 'grade', 'updated_at'], link_sub='number',
        computed={'title': ('계약 · 월', lambda d: d['title']), 'customer': ('고객(수요 기관)', lambda d: d['customer'] or '-'), 'mark': ('표시', lambda d: d['mark'] or '-'), 'grade': ('등급', lambda d: d['grade'])},
        value_labels={'status': lambda v, d: ev.STATUS_LABELS.get(v, v), 'updated_at': lambda v, d: local_time(v)},
        heading=dict(eyebrow='heading_line', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='KPI 실적', related='lines'), dict(title='개선 조치', related='improvements'), dict(title='총평 · 고객 의견', related='opinion'),
                  dict(title='정정 차수', related='revisions'), dict(title=HISTORY, related='history')],
        tabs=tabs, choices=choices, record_links=lambda p, d: [(f"/slm/contracts/{d['contract']['id']}", 'SLA 계약 보기 →'), (f"/slm/evaluations/{d['id']}/report", '월간 보고서 →')],
        actions=dict(url=url + 'actions', field='action', allowed='allowed_actions', label='월 평가 처리', leave='/slm/evaluations',
                     notes={'SUBMIT': lambda d: '자동 집계 지표를 이 달 전체로 다시 계산한 뒤, 입력하지 않은 서비스 관리자에게 승인을 요청합니다.',
                            'FINALIZE': lambda d: '확정한 평가는 고칠 수 없습니다. 잘못된 점이 나중에 나오면 [정정]으로 새 차수를 만듭니다.'},
                     inputs={'SUBMIT': [reason], 'APPROVE': [reason], 'REJECT': [refuse], 'REQUEST': [dict(key='summary', label='총평', type='textarea', default='summary')], 'FINALIZE': [reason], 'SEND_BACK': [refuse],
                             'COMPLETE': [dict(key='customer_opinion', label='고객 의견', type='textarea', default='customer_opinion')]}),
        commands=[
            dict(key='sle_result', label='실적 입력', title='수기 KPI 실적 입력', dialog=True, section='lines', url=url + 'results', version=True, choices=choices,
                 when=lambda p, d: d['can_enter'] and any(l['measure'] == 'MANUAL' and not l['excluded'] for l in d['lines']),
                 fields=[dict(key='line_id', label='KPI', type='select', choices='sle_manual', required=True), dict(key='value', label='실적 값', type='number', required=True),
                         dict(key='evidence', label='증빙 · 문서 이름과 보관 위치', type='text'), dict(key='note', label='설명', type='text')]),
            dict(key='sle_aggregate', label='자동 집계', title='자동 집계 지표 다시 계산', dialog=True, section='lines', url=url + 'aggregate', version=True, fields=[],
                 when=lambda p, d: d['can_enter'] and d['can_manage'] and any(l['measure'] == 'AUTO' for l in d['lines']), note='이 달에 끝난 장애·요청·변경 기록으로 지금까지의 값을 다시 계산합니다.'),
            dict(key='sle_exclude', label='제외 · 제외 취소', title='KPI를 이 달 평가에서 제외', dialog=True, section='lines', url=url + 'exclusions', version=True, choices=choices, when=lambda p, d: d['can_enter'] and d['can_manage'] and d['lines'],
                 note='제외한 지표의 가중치는 나머지 지표에 나눕니다. 사유를 비우고 저장하면 제외를 취소합니다.',
                 fields=[dict(key='line_id', label='KPI', type='select', choices='sle_lines', required=True), dict(key='excluded', label='제외 사유', type='select', options=[dict(value=k, label=v) for k, v in slm.EXCLUSIONS.items()]),
                         dict(key='note', label='설명 (제외할 때 필수)', type='text')]),
            dict(key='sle_improve', label='개선 조치 등록', title='개선 조치 등록', dialog=True, section='improvements', url=url + 'improvements', version=True, choices=choices, when=lambda p, d: d['can_improve'],
                 fields=[dict(key='line_id', label='목표에 못 미친 KPI', type='select', choices='sle_missed', required=True), dict(key='plan', label='개선 조치', type='textarea', required=True),
                         dict(key='owner_id', label='담당자', type='select', choices='sle_owners', required=True), dict(key='due_on', label='기한', type='date', required=True),
                         dict(key='follow_up', label='문제 · 변경으로 진행', type='select', choices='sle_follow', when='can_link'),
                         dict(key='group_id', label='새 문제 · 변경의 작업그룹', type='select', choices='sle_groups', when='can_link', show_for='follow_up:PROBLEM,CHANGE'),
                         dict(key='number', label='연결할 문제 · 변경 번호', type='text', when='can_link', show_for='follow_up:LINK')]),
            dict(key='sle_improved', label='개선 결과 입력', title='개선 결과 입력', dialog=True, section='improvements', url=url + 'improvement-results', version=True, choices=choices, when=lambda p, d: d['open_improvements'],
                 fields=[dict(key='improvement_id', label='개선 조치', type='select', choices='sle_open', required=True), dict(key='result', label='결과', type='textarea', required=True)]),
            dict(key='sle_correct', label='정정', title='확정한 평가 정정', dialog=True, url=url + 'corrections', version=True, when=lambda p, d: d['can_correct'], redirect='/slm/evaluations/', redirect_field='id',
                 note='확정한 평가는 그대로 두고 다음 정정 차수를 실적 수집부터 시작합니다. 새 차수를 확정할 때까지 지금 점수가 유효합니다.', fields=[dict(key='reason', label='정정 사유', type='textarea', required=True)]),
        ],
    )


def _with_desk(key, build):
    """Service desk common functions (ADR-022): stage stepper, per-stage comments, handling time, service request
    priority and the rule-based assignment panel on the incident work list."""
    def wrapped():
        from . import service_desk as sd
        sc = build()
        tabs = sc['tabs']
        serialize = sc['serialize']
        extra = {'progress': ('처리 단계', sd.steps_section(key))}
        if key in ('INCIDENT', 'SERVICE_REQUEST'): extra['effort'] = ('처리 소요시간', sd.effort_section)
        if key == 'SERVICE_REQUEST':
            def ser(o, p):
                d = serialize(o, p)
                pr = sd.priority_of(o)
                d['priority'] = pr['priority'] if pr else None
                d['impact_default'], d['urgency_default'] = (str(pr['impact']), str(pr['urgency'])) if pr else ('2', '2')
                d['can_prioritize'] = sd.can_prioritize(p, o)
                return d
            sc['serialize'] = ser

            def priority(p, obj, params):
                pr = sd.priority_of(obj)
                if not pr: return dict(kind='pairs', pairs=[], empty='우선순위가 지정되지 않았습니다.')
                return dict(kind='pairs', pairs=[('우선순위', f"P{pr['priority']}"), ('영향도', sd.LEVELS[pr['impact']]), ('긴급도', sd.LEVELS[pr['urgency']])])
            extra['priority'] = ('우선순위', priority)
            levels = [dict(value='1', label='높음'), dict(value='2', label='보통'), dict(value='3', label='낮음')]
            sc['commands'] = list(sc.get('commands', [])) + [
                dict(key='sr_priority', label='저장', title='우선순위 지정', url='/api/v1/requests/{id}/priority', version=True, when=lambda p, d: d.get('can_prioritize'),
                     note='영향도와 긴급도로 우선순위(P1~P5)를 계산합니다. 장애와 같은 기준입니다.',
                     fields=[dict(key='impact', label='영향도', type='select', options=levels, number=True, no_blank=True, required=True, default='impact_default'),
                             dict(key='urgency', label='긴급도', type='select', options=levels, number=True, no_blank=True, required=True, default='urgency_default')])]

        def all_tabs():
            t = dict(tabs())
            return {**t, **extra}
        sc['tabs'] = all_tabs
        sections = list(sc['sections'])
        # 처리 소요시간 is not part of the default layout; an operator can still place it in the application designer.
        add = [dict(title='우선순위', related='priority')] if key == 'SERVICE_REQUEST' else []
        sc['sections'] = [dict(title='처리 단계', related='progress')] + sections[:-1] + add + sections[-1:]
        if key == 'INCIDENT':
            previous = sc.get('list_extras')

            def list_extras(p):
                out = previous(p) if previous else dict(sections=[], commands=[])
                if not sd.can_rules(p): return out
                return _intake_panel(p, _rules_panel(p, out))
            sc['list_extras'] = list_extras
        return sc
    return wrapped


def _intake_panel(p, out):
    """Mail and event intake channels (ADR-023) on the incident work list, for service managers."""
    from . import intake
    from .models import IntakeChannel, IntakeMessage
    if not intake.can_manage(p): return out
    channels = list(IntakeChannel.objects.filter(organization=p.organization).select_related('run_as').order_by('code'))
    recent = list(IntakeMessage.objects.filter(organization=p.organization).select_related('channel', 'ticket').order_by('-created_at')[:20])
    sections = list(out['sections']) + [
        dict(title='접수 채널 (메일·이벤트)', add=['intake'], edit=[[f'intake_{str(c.id)[:8]}'] for c in channels], related=dict(kind='table', columns=['코드', '이름', '종류', '수신 주소', '실행 계정', '기준', '토큰', '사용'],
             empty='등록된 접수 채널이 없습니다.', note='메일 게이트웨이·모니터링 도구가 채널 토큰(Bearer)으로 수신 주소에 JSON을 보내면 장애로 등록하거나 기존 장애에 추가합니다.',
             rows=[[c.code, c.name, intake.KIND_LABELS[c.kind] + (f' · {c.adapter}' if c.adapter else ''), f'POST /api/intake/{c.id}/{c.kind.lower()}', c.run_as.display_name,
                    f'영향 {c.impact}·긴급 {c.urgency}' if c.kind == 'EMAIL' else f'최소 {intake.SEVERITY_LABELS[c.min_severity]}',
                    '발급됨' if c.issued else '미발급', '사용' if c.active else '중지'] for c in channels])),
        dict(title='최근 접수 이력', related=dict(kind='table', columns=['채널', '수신 ID', '보낸 사람·경보 키', '제목', '처리', '장애', '비고'], empty='접수 이력이 없습니다.',
             rows=[[m.channel.code, m.external_id[:40], m.sender or m.alert_key, m.subject, intake.OUTCOME_LABELS[m.outcome],
                    dict(text=m.ticket.number[:20], url=f'/work/incidents/{m.ticket_id}') if m.ticket_id else '-', m.note] for m in recent]))]
    levels = [dict(value='1', label='높음'), dict(value='2', label='보통'), dict(value='3', label='낮음')]
    severities = [dict(value=k, label=v) for k, v in intake.SEVERITY_LABELS.items()]
    adapter_options = [dict(value=x.plugin_id, label=f"{x.name} ({intake.KIND_LABELS[x.intake_kind]})") for kind in ('EMAIL', 'EVENT') for x in intake.adapters(kind)]
    commands = list(out['commands']) + [dict(key='intake', label='채널 등록', title='접수 채널 등록', url='/api/v1/intake-channels', result=True,
        note='등록하면 토큰이 한 번만 표시됩니다. 안전한 곳에 보관하십시오.', inputs=[
        dict(key='kind', label='종류', type='select', no_blank=True, required=True, options=[dict(value='EMAIL', label='메일 접수'), dict(value='EVENT', label='이벤트 수신')]),
        dict(key='code', label='코드', type='text', code_target='intake_channel', required=True), dict(key='name', label='이름', type='text', required=True),
        dict(key='run_as_id', label='실행 계정 (모르는 보낸 사람·이벤트의 요청자)', type='select', options=lookups.options(p, 'person'), required=True),
        dict(key='impact', label='메일 장애 영향도', type='select', options=levels, number=True, no_blank=True, value='2'),
        dict(key='urgency', label='메일 장애 긴급도', type='select', options=levels, number=True, no_blank=True, value='2'),
        dict(key='min_severity', label='이벤트 최소 심각도', type='select', options=severities, no_blank=True, value='MINOR'),
        dict(key='adapter', label='원본 형식 어댑터 (비우면 표준 JSON)', type='select', options=adapter_options),
        dict(key='accept_unknown', label='등록되지 않은 보낸 사람 메일도 접수', type='checkbox', value=True)])]
    for c in channels:
        commands.append(dict(key=f'intake_{str(c.id)[:8]}', label='저장', title=f'채널 · {c.code}', url=f'/api/v1/intake-channels/{c.id}', result=True,
                             constants=json.dumps({'expected_version': c.row_version}),
                             inputs=[dict(key='adapter', label='원본 형식 어댑터', type='select', value=c.adapter,
                                          options=[dict(value=x.plugin_id, label=x.name) for x in intake.adapters(c.kind)]),
                                     dict(key='active', label='사용', type='checkbox', value=c.active),
                                     dict(key='rotate', label='토큰 재발급 (기존 토큰 즉시 무효)', type='checkbox', value=False)]))
    return dict(sections=sections, commands=commands)


def _rules_panel(p, out):
    from . import service_desk as sd
    from .models import AssignmentRule, CatalogItem, Department, Group as G
    from .templatetags.desk_tags import state_label
    rules = list(AssignmentRule.objects.filter(organization=p.organization).select_related('group', 'assignee', 'department').order_by('object_key', 'order', 'created_at'))
    names = {str(i.id): i.code for i in CatalogItem.objects.filter(organization=p.organization)}

    def cond(r):
        parts = []
        if r.keywords: parts.append(f'검색어 {r.keywords}')
        if r.max_priority: parts.append(f'우선순위 P{r.max_priority} 이상')
        if r.catalog_item_id: parts.append(f"서비스 {names.get(str(r.catalog_item_id), '')}")
        if r.department_id: parts.append(f'요청 부서 {r.department.name}')
        return ' · '.join(parts)
    sections = list(out['sections']) + [dict(title='자동 할당 규칙', add=['rule'], edit=[[f'rule_{str(r.id)[:8]}'] for r in rules], related=dict(kind='table', columns=['순서', '대상', '규칙', '조건', '배정', '통보', '사용'], empty='등록된 규칙이 없습니다. 새 장애·서비스 요청은 기본 접수 그룹(서비스 항목의 처리 그룹)으로 들어갑니다.',
        note='새 장애·서비스 요청(워크플로우 연결 서비스 제외)에 순서대로 적용해 처음 맞는 규칙의 작업그룹·담당자로 배정하고 알림을 보냅니다.',
        rows=[[r.order, '장애' if r.object_key == 'INCIDENT' else '서비스 요청', r.name, cond(r), r.group.name + (f' / {r.assignee.display_name}' if r.assignee_id else ''),
               '예' if r.notify else '-', '사용' if r.active else '중지'] for r in rules]))]
    groups = [dict(value=str(g.id), label=g.name) for g in G.objects.filter(organization=p.organization, active=True).order_by('name')]
    items = [dict(value=str(i.id), label=i.code) for i in CatalogItem.objects.filter(organization=p.organization).order_by('code')[:300]]
    deps = [dict(value=str(d.id), label=d.name) for d in Department.objects.filter(organization=p.organization, active=True).order_by('name')[:300]]
    prio = [dict(value=str(v), label=f'P{v} 이상') for v in range(1, 6)]
    commands = list(out['commands']) + [dict(key='rule', label='규칙 등록', title='자동 할당 규칙 등록', url='/api/v1/assignment-rules', inputs=[
        dict(key='object_key', label='대상', type='select', no_blank=True, required=True, options=[dict(value='INCIDENT', label='장애'), dict(value='SERVICE_REQUEST', label='서비스 요청')]),
        dict(key='name', label='규칙 이름', type='text', required=True), dict(key='order', label='순서 (작을수록 먼저)', type='integer', value=100),
        dict(key='keywords', label='검색어 (쉼표 구분, 제목·내용에 하나라도 있으면)', type='text'),
        dict(key='max_priority', label='장애 우선순위 조건', type='select', options=prio, number=True, null_empty=True),
        dict(key='catalog_item_id', label='서비스 항목 조건 (서비스 요청)', type='select', options=items, null_empty=True),
        dict(key='department_id', label='요청 부서 조건', type='select', options=deps, null_empty=True),
        dict(key='group_id', label='배정 작업그룹', type='select', options=groups, required=True),
        dict(key='assignee_id', label='담당자 (그룹 구성원, 비우면 그룹 큐)', type='select', options=lookups.options(p, 'person', grouped=True), null_empty=True),
        dict(key='notify', label='배정 알림 발송', type='checkbox', value=True)])]
    for r in rules:
        commands.append(dict(key=f'rule_{str(r.id)[:8]}', label='저장', title=f'규칙 · {r.name}', url=f'/api/v1/assignment-rules/{r.id}',
                             constants=json.dumps({'expected_version': r.row_version}),
                             inputs=[dict(key='order', label='순서', type='integer', value=r.order), dict(key='keywords', label='검색어', type='text', value=r.keywords),
                                     dict(key='notify', label='배정 알림 발송', type='checkbox', value=r.notify), dict(key='active', label='사용', type='checkbox', value=r.active)]))
    return dict(sections=sections, commands=commands)


def _feedback():
    from . import service_desk as sd
    from .templatetags.desk_tags import local_time

    def serialize(o, p):
        d = sd.feedback_data(p, o, True)
        d['kind_label'] = sd.FEEDBACK_KINDS[d['kind']]
        d['subtitle'] = ' · '.join(x for x in [d['kind_label'], d['created_by']['display_name'] if d.get('created_by') else '', d['page']] if x)
        d['author'] = d['created_by']['display_name'] if d.get('created_by') else ''
        o._screen_data = d
        return d

    def tabs():
        def body(p, obj, params):
            d = obj._screen_data
            pairs = [('내용', d['body'])] + ([('화면', d['page'])] if d['page'] else [])
            return dict(kind='pairs', pairs=pairs)

        def answer(p, obj, params):
            d = obj._screen_data
            if not d['response'] and d['status'] == 'NEW': return None
            return dict(kind='pairs', pairs=[('처리 상태', sd.FEEDBACK_LABELS[d['status']]), ('답변', d['response'] or '-'),
                                             ('처리자', d['handled_by']['display_name'] if d.get('handled_by') else '-')])
        return {'body': ('내용', body), 'answer': ('처리 결과', answer)}
    kinds = [dict(value=k, label=v) for k, v in sd.FEEDBACK_KINDS.items()]
    response = dict(key='response', label='답변', type='textarea')
    return dict(
        object='FEEDBACK', base='/feedback', eyebrow='FEEDBACK', title='피드백 · 개선 요청 · 결함 신고',
        description='시스템 사용 중 불편한 점, 개선 아이디어, 결함을 남깁니다. 운영자가 검토하고 답변합니다.',
        list_title='피드백 목록', empty='등록된 피드백이 없습니다.', page_scope='feedback_page',
        query=sd.feedback_query, serialize=serialize, list_serialize=lambda o, p: sd.feedback_data(p, o), get=sd.feedback_get,
        search=lambda q: Q(title__icontains=q) | Q(number__icontains=q), search_label='번호 · 제목',
        filters=[dict(param='status', label='상태', values=list(sd.FEEDBACK_LABELS), field='status', error='상태를 확인하십시오.', labels=sd.FEEDBACK_LABELS.get),
                 dict(param='kind', label='유형', values=list(sd.FEEDBACK_KINDS), field='kind', error='유형을 확인하십시오.', labels=sd.FEEDBACK_KINDS.get)],
        list_columns=['title', 'kind', 'status', 'created_by', 'created_at'], link_sub='number',
        value_labels={'kind': lambda v, d: sd.FEEDBACK_KINDS.get(v, v), 'status': lambda v, d: sd.FEEDBACK_LABELS.get(v, v),
                      'created_by': lambda v, d: v.get('display_name') if isinstance(v, dict) else v, 'created_at': lambda v, d: local_time(v)},
        heading=dict(eyebrow='number', title='title', subtitle='subtitle', badge='status'),
        sections=[dict(title='내용', related='body'), dict(title='처리 결과', related='answer')],
        tabs=tabs, choices=lambda p, obj: {},
        actions=dict(url='/api/v1/feedback/{id}/actions', field='action', allowed='allowed_actions', label='피드백 처리',
                     labels={'ACCEPT': '검토 시작', 'COMPLETE': '반영 완료', 'REJECT': '반려'},
                     inputs={'ACCEPT': [response], 'COMPLETE': [dict(response, required=True)], 'REJECT': [dict(response, label='반려 사유', required=True)]}),
        commands=[],
        create=dict(allowed=lambda p: True, url='/api/v1/feedback', title='피드백 남기기', eyebrow='FEEDBACK', button='등록', link='+ 피드백 남기기',
                    description='개선 요청이나 결함을 구체적으로 적어 주십시오. 결함은 재현 순서와 화면 주소가 있으면 빨리 처리됩니다.',
                    fields=[dict(key='kind', label='유형', type='select', options=kinds, required=True, no_blank=True),
                            dict(key='title', label='제목', type='text', required=True), dict(key='body', label='내용', type='textarea', required=True),
                            dict(key='page', label='화면 주소 (예: /work/incidents)', type='text')]),
    )


def _with_line(key, build):
    """The steps of the approval line a record is on (ADR-084)."""
    def wrapped():
        sc = build()
        tabs, sections = sc['tabs'], list(sc['sections'])

        def related(p, obj, params):
            from .approval_lines import panel
            return panel(key, obj)
        sc['tabs'] = lambda: {**tabs(), 'approval_line': ('결재 진행', related)}
        at = 1 if sections and sections[0].get('related') == 'progress' else 0
        sc['sections'] = sections[:at] + [dict(title='결재 진행', related='approval_line')] + sections[at:]
        return sc
    return wrapped


def _with_documents(key, build):
    """Files of a record: added on it in the stages its workflow says (ADR-115), and the documents of the web document box linked to it."""
    def wrapped():
        from . import documents as docs, record_files
        sc = build()
        tabs = sc['tabs']

        def related(p, obj, params):
            rows = docs.documents_for(p, key, obj)
            adds, why = record_files.may_add(p, obj), record_files.why_not(key, obj)
            if not rows and not adds: return None
            from django.template.defaultfilters import filesizeformat
            from .templatetags.desk_tags import local_time

            def file(d):
                v = d.current
                if not v: return [dict(text=d.title, url=f'/documents/{d.id}'), '-', people_names.full(d.created_by), local_time(d.updated_at)]
                return [dict(text=v.filename, url=f'/api/v1/documents/{d.id}/versions/{v.id}/content?download=1'), filesizeformat(v.size), people_names.full(v.uploaded_by), local_time(v.created_at)]
            return dict(kind='table', columns=['파일', '크기', '올린 사람', '올린 일시', '문서'], empty='올린 파일이 없습니다.', note=why if adds else None,
                        rows=[[*file(d), dict(text=d.number if d.current_id and d.title == d.current.filename else f'{d.number} · {d.title}', url=f'/documents/{d.id}')] for d in rows],
                        upload=dict(kind=key, object_id=str(obj.id), limits=docs.limits(p.organization)) if adds and not why else None)
        sc['tabs'] = lambda: {**tabs(), 'documents': ('관련 문서', related)}
        sections = list(sc['sections'])
        sc['sections'] = sections[:-1] + [dict(title='관련 문서', related='documents')] + sections[-1:] if key not in ('CI', 'WORK_ORDER', 'KNOWLEDGE') else sections + [dict(title='관련 문서', related='documents')]
        return sc
    return wrapped


def _with_talk(key, build):
    """댓글 and 처리 이력 on every record (ADR-111). A record without a history of its own reads the audit trail."""
    def wrapped():
        from . import record_comments as rc, service_desk as sd
        sc = build()
        tabs = sc['tabs']

        def all_tabs():
            t = dict(tabs())
            if key in rc.KEYS: t['comments'] = ('댓글', rc.tab(key))
            if key in sd.STAGES: t['comments'] = ('댓글', sd.with_stages(key, t['comments'][1]))
            t['comments'] = ('댓글', rc.until_closed(key, t['comments'][1]))
            t.setdefault('history', (HISTORY, record_history.logged(key)))
            return t
        sc['tabs'] = all_tabs
        if key in rc.KEYS: sc['commands'] = [*sc.get('commands', []), rc.command(key)]
        there = {x.get('related') for x in sc['sections']}
        sc['sections'] = [*sc['sections'], *(dict(title=title, related=name) for name, title in (('comments', '댓글'), ('history', HISTORY)) if name not in there)]
        return sc
    return wrapped


SCREENS = {'ASSET': _with_desk('ASSET', _asset), 'CI': _with_documents('CI', _with_desk('CI', _ci)), 'CONTRACT': _contract, 'PURCHASE_REQUISITION': _requisition, 'PURCHASE_ORDER': _order,
           'SERVICE_REQUEST': _with_documents('SERVICE_REQUEST', _with_line('SERVICE_REQUEST', _with_desk('SERVICE_REQUEST', _with_recommendations('SERVICE_REQUEST', _with_knowledge('SERVICE_REQUEST', _with_work('SERVICE_REQUEST', _with_itsm('SERVICE_REQUEST', _with_marks('SERVICE_REQUEST', _service_request)))))))),
           'INCIDENT': _with_documents('INCIDENT', _with_desk('INCIDENT', _with_recommendations('INCIDENT', _with_standard('INCIDENT', _with_knowledge('INCIDENT', _with_itsm('INCIDENT', _with_marks('INCIDENT', _incident))))))),
           'CHANGE': _with_documents('CHANGE', _with_line('CHANGE', _with_desk('CHANGE', _with_work('CHANGE', _with_itsm('CHANGE', _with_marks('CHANGE', _change)))))),
           'PROBLEM': _with_documents('PROBLEM', _with_desk('PROBLEM', _with_standard('PROBLEM', _with_knowledge('PROBLEM', _with_itsm('PROBLEM', _with_marks('PROBLEM', _problem)))))),
           'RELEASE': _with_documents('RELEASE', _with_line('RELEASE', _with_desk('RELEASE', _with_work('RELEASE', _with_transfer('RELEASE', _release))))), 'WORK_ORDER': _with_documents('WORK_ORDER', _work_order), 'KNOWLEDGE': _with_documents('KNOWLEDGE', _with_line('KNOWLEDGE', _with_desk('KNOWLEDGE', _knowledge))), 'SLA_CONTRACT': _with_line('SLA_CONTRACT', _with_desk('SLA_CONTRACT', _sla_contract)),
           'SLA_EVALUATION': _with_documents('SLA_EVALUATION', _with_line('SLA_EVALUATION', _with_desk('SLA_EVALUATION', _sla_evaluation))), 'FEEDBACK': _feedback}
SCREENS = {key: _with_talk(key, build) for key, build in SCREENS.items()}


def screen(key):
    if key not in SCREENS: s.fail('NOT_FOUND', '생성 화면이 없는 객체입니다.', 404)
    from .process_lists import KEYS, columns, registered_at
    sc = SCREENS[key]()
    if key not in KEYS: return sc
    return dict(sc, computed={**(sc.get('computed') or {}), **columns(key)}, value_labels={**(sc.get('value_labels') or {}), 'created_at': lambda v, d: registered_at(v)})


def generated(key):
    return key in SCREENS


def related_keys(key):
    return list(screen(key)['tabs']()) if generated(key) else []


def screen_fields(key):
    """Fields a generated screen ships beside the catalog attributes: computed list columns and serializer values shown in
    a detail section. The designer may place them, otherwise the screen's own defaults could not be saved (ADR-068)."""
    if not generated(key): return {}, {}
    sc = screen(key)
    return {k: value[0] for k, value in sc.get('computed', {}).items()}, dict(sc.get('detail_labels', {}))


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

def values(person, key, obj, sc, listing=False):
    """Business serializer values plus extension attributes the reader may see."""
    data = (sc.get('list_serialize') if listing and sc.get('list_serialize') else sc['serialize'])(obj, person)
    from .objects import values as object_values, hidden_keys
    hidden = hidden_keys(person, key, obj)
    try: ext = object_values(person.organization, key, obj)
    except s.BusinessError: ext = {}
    from .objects import fields
    base = {f['key'] for f in fields(person.organization, key) if f.get('base')}
    shown = contacts.shown(person, obj, {k: v for k, v in ext.items() if k not in base and k not in hidden})
    from .objects import STATUS_DETAIL_OBJECTS
    if key in STATUS_DETAIL_OBJECTS and 'status_detail' not in data and 'status' in data:  # R3 (ADR-057)
        from .status_detail import value_of
        data['status_detail'] = value_of(key, obj)
    for k in hidden: data.pop(k, None)
    return data, shown


def cell(data, ext, key, kinds, status, empty=None, value_labels=None):
    if key in data:
        if value_labels and key in value_labels and data[key] not in (None, ''): return value_labels[key](data[key], data)
        shown = display(data[key], 'status' if key in ('status', 'status_detail') else kinds.get(key, 'text'), status)
        return shown if shown is not None else (empty or {}).get(key)
    return display(ext.get(key), kinds.get(key, 'text'))


# ---- pages ----

def _dash(value):
    return '-' if value is None or value == '' else value


def _withheld(person, key):
    """Base attributes the business rules keep from this reader (columns are dropped, not shown empty)."""
    from .objects import spec
    restricted = spec(key).get('restricted')
    return restricted[0] if restricted and not restricted[1](person) else set()


NUMBERS = ('integer', 'decimal', 'number')
NUMBER_COLUMNS = {'position', 'incident_count', 'change_count', 'quantity', 'received_quantity', 'amount', 'committed', 'remaining_amount', 'total', 'max_total', 'price'}


def _numeric(key, kinds): return key != 'priority' and (kinds.get(key) in NUMBERS or key in NUMBER_COLUMNS)


def _list_cell(key, label, value, kinds, badge, raw=None):
    return dict(raw=raw, key=key, label=label, badge=badge, value=value, number=_numeric(key, kinds), priority=list_view.priority_class(value) if key == 'priority' else '')


def _bulk(person, key, mode, open_only, managed):
    from . import bulk_assign, itsm_flow
    from .work_groups import work_groups
    if not bulk_assign.offered(person, key, managed): return None
    return dict(url=f'/api/v1/itsm/{next(k for k, v in itsm_flow.API.items() if v == key)}/group', most=bulk_assign.MOST, mode=mode or '', open=open_only, groups=work_groups(person.organization))


COMMON_CONDITIONS = ('status', 'stage', 'scope', 'period')  # stand beside the search box; the others open with [상세 조건] (ADR-096)


def list_page(person, key, params, mode=None, open_only=False):
    """One list screen per object. `mode` picks the reader's population (own records, work queue ...); `open_only` is
    the status list (OO 현황): the same list limited to records in progress (my_work.FINAL)."""
    sc = screen(key)
    app = app_for(person, key)
    if callable(sc.get('links')): sc = dict(sc, links=sc['links'](person))
    view = sc['modes'][mode] if mode else None
    if view:  # one application, several work lists (Maximo: saved queries / start centre portlets)
        sc = dict(sc, title=view['title'](person), description=view['description'], query=view['query'], page_scope=view['page_scope'], create_base=sc['base'],
                  **{k: view[k] for k in ('base', 'list_title') if k in view})
    qs = sc['query'](person)
    board = []
    from .my_work import OPEN_TITLES as PROCESSES
    managed = key in PROCESSES and (mode in (None, 'work') or bool(view.get('managed') and view['managed'](person)))  # OO 관리 목록
    if open_only:
        from .my_work import FINAL, OPEN_TITLES, in_progress
        from .process_status import filters as status_filters, period_filter, stage_filters, summary, trend
        readable, qs = qs, in_progress(key, qs)
        filters = [dict(f, values=[v for v in f['values'] if v not in FINAL[key]]) if f['param'] == 'status' else f for f in sc.get('filters') or [sc['filter']]]
        from .process_lists import filters as list_filters
        filters = filters[:1] + stage_filters(person, key, filters[0]) + filters[1:] + status_filters(person, key) + list_filters(person, key) + [period_filter('ALL')]
        sc = dict(sc, title=view['open_title'](person) if view and 'open_title' in view else OPEN_TITLES[key], description='종료·취소되지 않은 모든 건입니다. 종료된 건은 관리 목록에서 확인하십시오.',
                  list_title='진행 중', page_scope=sc['page_scope'] + ':open', filters=filters, list_extras=None)
        board = summary(person, key, qs, filters) + trend(person, key, readable, base=sc['base'] if key != 'WORK_ORDER' else '')
    elif managed:
        from .process_status import filters as status_filters, period_filter, stage_filters
        from .process_lists import filters as list_filters
        given = sc.get('filters') or [sc['filter']]
        sc = dict(sc, filters=given[:1] + stage_filters(person, key, given[0]) + given[1:] + status_filters(person, key)[:1] + list_filters(person, key) + [period_filter()])
    from .menu_layout import title_of
    sc = dict(sc, title=title_of(person.organization, sc['base'] + ('/open' if open_only else ''), sc['title']))
    controls = []
    dated = any(flt['param'] == 'period' for flt in sc.get('filters') or [])
    start, end = list_view.between(params) if dated else (None, None)
    for flt in sc.get('filters') or ([sc['filter']] if sc.get('filter') else []):
        if callable(flt['values']): flt = dict(flt, values=flt['values'](person))
        chosen = params.get(flt['param'], '') or flt.get('default', '')
        if flt['param'] == 'period' and (start or end): chosen = 'ALL'  # the two dates say the period
        several = [v for v in chosen.split(',') if v]
        if any(v not in flt['values'] for v in several): s.fail('INVALID_STATUS', flt['error'], 400)

        def matching(v, flt=flt, qs=qs): return flt['apply'](person, qs, v) if flt.get('apply') else qs.filter(**{flt['field']: v})
        if len(several) == 1: qs = matching(chosen)
        elif several:  # any of the values of one condition, all of the conditions
            from django.db.models import Q
            any_of = Q()
            for v in several: any_of |= Q(id__in=matching(v).order_by().values('id'))
            qs = qs.filter(any_of)
        controls.append(dict(param=flt['param'], label=flt['label'], selected=chosen, values=flt['values'], labels=flt.get('labels'), default=flt.get('default'), on=several))
    qs = list_view.within(qs, start, end)
    selected = controls[0]['selected'] if controls else ''
    q = params.get('q', '').strip()[:200]
    if q: qs = qs.filter(sc['search'](q))
    from .objects import fields
    meta = {f['key']: f for f in fields(person.organization, key)}
    names = labels(person, key)
    status = status_labels(person.organization, key)
    computed = dict(sc.get('computed') or {})
    if 'tenant' in meta:
        customers = {t.id: t.name for t in tenancy.choices()}
        computed['tenant'] = (names['tenant'], lambda data, obj: customers.get(tenancy.of(obj)), 'tenant')
    cols = [k for k in columns_of(app, sc) if (k in meta or k in computed) and k not in _withheld(person, key)]
    if 'tenant' in meta and 'tenant' not in cols and len(customers) > 1 and not tenancy.picked(): cols.insert(1, 'tenant')  # the rows are of several customers
    lead = 'number' if 'number' in meta else sc.get('link_sub') if sc.get('link_sub') in meta and sc['link_sub'] != 'requester' else None  # what people call a record by stands first (ADR-095)
    if lead and lead not in _withheld(person, key): cols = [lead, *(k for k in cols if k != lead)]
    latest = [k for k in ('number', 'title', 'stage' if 'stage' in computed else 'status', 'assignee', 'created_at') if (k in meta or k in computed) and k not in _withheld(person, key)]
    kinds = {k: meta[k]['type'] for k in meta}
    badge = sc['heading'].get('badge')
    headers = {k: computed[k][0] if k in computed else names.get(k, k) for k in (*cols, *latest)}
    from .objects import hidden_keys as object_hidden

    def row(obj, cols=cols):
        data, ext = values(person, key, obj, sc, listing=True)
        hidden = object_hidden(person, key, obj) if any(len(computed[k]) > 2 for k in cols if k in computed) else set()

        def calculated(k):
            if len(computed[k]) == 2: return computed[k][1](data)
            return None if computed[k][2] in hidden else computed[k][1](data, obj)
        return dict(id=str(obj.id), url=f"{sc['base']}/{obj.id}", sub=display(data.get(sc.get('link_sub'))) if sc.get('link_sub') and sc['link_sub'] not in cols else None,
                    status=data.get(badge), tone=list_view.tone(key, data.get(badge)), cells=[_list_cell(k, headers[k], calculated(k) if k in computed else cell(data, ext, k, kinds, status, sc.get('empty_values'), sc.get('value_labels')), kinds, k == badge or k == 'stage', data.get(k)) for k in cols])
    if open_only:  # U-03: the five newest records, finished ones too
        newest = [row(obj, latest) for obj in readable.order_by('-created_at', '-id')[:5]]
        if newest: board.append(dict(type='RESULT_SET', title='최근 등록 5건', width='FULL', columns=[dict(label=headers[k]) for k in latest], rows=[dict(url=r['url'], values=[c['value'] for c in r['cells']]) for r in newest]))
    from .process_status import _readable
    total = qs.count()
    sorted_by = [k for k in cols if _readable(person, key, k)]
    qs, column, down = list_view.ordered(qs, key, params, sorted_by, status)
    rows, pages = list_view.paged(qs, params, total)
    items = [row(obj) for obj in rows]
    people = people_names.named([{c['key']: c['raw'] for c in item['cells']} for item in items])  # a list shows the name, the department on hover
    for item, full in zip(items, people):
        for c in item['cells']:
            raw, whole = c.pop('raw'), full[c['key']]
            if raw is not whole: c.update(whole=whole['display_name'], value=c['value'] + (' (사용 안 함)' if whole['display_name'].endswith('(사용 안 함)') else ''))
    if any(c['param'] == 'stage' for c in controls): controls = [c for c in controls if c['param'] != 'status' or c['on']]  # stages stand for statuses; a saved link by status still works
    for c in controls:
        c['common'] = c['param'] in COMMON_CONDITIONS or len(controls) <= 2
        c['options'] = [dict(value=v, label=c['labels'](v) if c['labels'] else status.get(v, v), on=v in c['on']) for v in c['values']]
    asked = [('q', q), *((c['param'], c['selected']) for c in controls if c['param'] != 'period' or not (start or end)), ('from', start and start.isoformat()), ('to', end and end.isoformat()),
             ('sort', params.get('sort') if column else ''), ('limit', pages['size'] if pages['size'] != list_view.SIZES[0] else '')]
    heads = [dict(key=k, label=headers[k], number=_numeric(k, kinds), sort='' if k not in sorted_by or list_view.ordering(key, qs.model, k, status) is None else list_view.link(asked, sort=k if k == column and down else f'-{k}'),
                  way='' if k != column else 'descending' if down else 'ascending') for k in cols]
    extras = sc['list_extras'](person) if sc.get('list_extras') else dict(sections=[], commands=[])
    can_create = bool(sc.get('create') and sc['create']['allowed'](person))
    return dict(portlets=board, managed=managed and not open_only, sc=sc, app=app, columns=heads, items=items, pages=pages, turns=list_view.turns(asked, pages), export_url=list_view.link(asked, export='xlsx'), conditions=list_view.conditions(asked, q, controls, start, end),
                more_conditions=dated or any(not c['common'] for c in controls), more_in_use=sum(1 for c in controls if not c['common'] and c['on'] and c['selected'] != c['default']) + bool(start or end),
                dated=dated, start=start, end=end, spans=list_view.spans() if dated else [], total=total, q=q, selected=selected, filters=controls[0]['options'] if controls else [],
                controls=controls, filter_query=list_view.link(asked)[1:], bulk=_bulk(person, key, mode, open_only, managed) if items else None,
                **placed(extras['sections'], extras['commands']),
                can_create=can_create, extra_forms=create_page(person, key)['extra_forms'] if can_create and sc['create'].get('modal') else [])



NOUNS = {'INCIDENT': '장애', 'SERVICE_REQUEST': '요청', 'PROBLEM': '문제', 'CHANGE': '변경', 'RELEASE': '릴리스', 'WORK_ORDER': '작업', 'KNOWLEDGE': '지식',
         'FEEDBACK': '피드백', 'PURCHASE_REQUISITION': '구매 요청', 'PURCHASE_ORDER': '발주', 'ASSET': '입고', 'SLA_CONTRACT': '계약'}


def placed(sections, commands):
    """The commands of a list page, each where its data is: a section's `add` keys stand beside its title, its `edit` keys (one list per
    row) in the row, and what no section names stays above the list (`loose_commands`). All of them open a dialog (ADR-093)."""
    opener = {'저장': '수정', '확인': '승인 · 반려'}
    by_key = {c['key']: dict(c, opener=opener.get(c['label'], c['label'])) for c in commands}
    used = set()

    def take(keys):
        used.update(keys)
        return [by_key[k] for k in keys if k in by_key]
    out = []
    for section in sections:
        rows = section['related']['rows']
        edits = [take(keys) for keys in section.get('edit') or [[] for _ in rows]]
        out.append(dict(section, full=bool(rows) and len(section['related'].get('columns') or []) > 3, add=take(section.get('add', [])), editable=any(edits), lines=[dict(cells=r, commands=e) for r, e in zip(rows, edits)]))
    out.sort(key=lambda x: not x['full'])  # wide tables first, then the short ones beside each other (ADR-096)
    return dict(extra_sections=out, extra_commands=commands, loose_commands=[c for k, c in by_key.items() if k not in used])


EXPORT_ROWS = 5000


def list_export(person, key, params, mode=None, open_only=False):
    """엑셀 내려받기: the rows and columns of the list as this person sees it, with the chosen filters (C-23)."""
    from .xlsx import workbook
    given, rows, columns = {k: v for k, v in params.items() if k not in ('export', 'page', 'limit')}, [], []
    number = 1
    while len(rows) < EXPORT_ROWS and number:
        page = list_page(person, key, {**given, 'limit': '100', 'page': str(number)}, mode, open_only)
        number = page['pages']['next']
        columns = [c['label'] for c in page['columns']]
        rows += [[*(['' if c['value'] in (None, '-') else c['value'] if c['number'] and isinstance(c['value'], (int, float)) else str(c['value']) for c in item['cells']]), item['sub'] or ''] for item in page['items']]
    sub = any(r[-1] for r in rows)
    notes = [] if not number else [[f'{EXPORT_ROWS}건까지만 내려받았습니다. 조건을 좁혀 다시 내려받으십시오.']]
    return page['sc']['title'], min(len(rows), EXPORT_ROWS), workbook([(page['sc']['title'], [columns + (['번호'] if sub else []), *(r if sub else r[:-1] for r in rows[:EXPORT_ROWS]), *notes])])


def _field_value(field, data):
    if 'value' in field: return field['value']
    return data.get(field.get('source') or field['key'])


def _with_saved(field):
    """A saved value that is no longer offered stays chosen and says so (G-34): otherwise the first of the list would be saved in its place."""
    from .models import Department, Group, Person
    value, options = field.get('value'), field.get('options')
    if field.get('type') != 'select' or not value or not isinstance(options, list) or any(str(o['value']) == str(value) for o in options): return field
    model = next((m for end, m in (('group_id', Group), ('department_id', Department), ('person_id', Person), ('owner_id', Person), ('assignee_id', Person), ('tester_id', Person)) if field['key'].endswith(end)), None)
    row = model.objects.filter(pk=value, active=False).first() if model else None
    return dict(field, options=[*options, dict(value=str(value), label=f"{getattr(row, 'display_name', None) or row.name} (사용 안 함)")]) if row else field


def _form_fields(fields, data):
    out = []
    for f in fields:
        item = dict(f, value=_field_value(f, data) if data is not None else f.get('value'))
        if f.get('readonly_when') and data is not None: item['readonly'] = data.get(f['readonly_when'][0]) == f['readonly_when'][1]
        out.append(_with_saved(item))
    return out


def _asked(command, data):
    """How a stage action is offered (workflow stage, ADR-063): behind an '... 여부' radio with its current answer, or
    directly as a button beside the title."""
    if not command.get('decision'): return {}
    found = (data.get('stage_rules') or {}).get(command['decision'])
    if not found or not found['ask']: return dict(dialog=True)
    return dict(dialog=False, chosen=found['chosen'], locked=found['locked'])


def _opener(command, over):
    """The name on the button that opens the dialog. The label names what is sent, so without `button` it serves only where it says enough."""
    if command.get('button') and not over.get('label'): return command['button']
    if command.get('dialog') or command.get('section') or command.get('decision'): return over.get('label') or command['label']
    return over.get('title') or command.get('title') or over.get('label') or command['label']


def _verb(command, over):
    """The name on the button that sends the dialog: the label where the opener says something shorter, else the title."""
    label = over.get('label') or command['label']
    return label if _opener(command, over) != label else over.get('title') or command.get('title') or label


def _command(person, obj, data, command, over=None):
    over = over or {}
    if over.get('hidden') or not command['when'](person, data): return None
    blocked = command['blocked'](person, data) if command.get('blocked') else None
    options = command['choices'](person, obj) if command.get('choices') and not blocked else {}
    fields = [] if blocked else [dict(f, options=options[f['choices']]) if f.get('choices') else dict(f) for f in command['fields'] if not f.get('when') or data.get(f['when'])]
    if command.get('asks') and not blocked: fields += command['asks'](person, data)
    for f in fields:
        if f.get('default') and 'value' not in f: f['value'] = data.get(f['default'])
    fields = [_with_saved(f) for f in fields]
    constants = command['constants'](person, data) if command.get('constants') else {}
    fields = app_dialogs.merge_fields(fields, over)
    return dict(command, url=command['url'].format(id=obj.id), url_template=(command.get('url_template') or '').replace('{ticket}', str(obj.id)),
                panel=command['panel'](person, obj) if command.get('panel') else None, **_asked(command, data),
                inputs=[] if blocked else fields, blocked=blocked, label=over.get('label') or command.get('label'), title=over.get('title') or command.get('title'),
                opener=_opener(command, over), verb=_verb(command, over),
                note=over['note'] if 'note' in over else (command['note'](person, data) if callable(command.get('note')) else command.get('note')),
                constants=json.dumps(constants) if constants else '',
                hidden=[(k, v.format(id=obj.id)) for k, v in command.get('hidden', {}).items()])


def _links(person, sc, data):
    try: return sc['record_links'](person, data) if sc.get('record_links') else []
    except KeyError: return []


# Main-column layout: what the record shows and the inputs that act on it are grouped by the stage they belong to,
# so a stage's information and its work sit together in one compact block instead of one long column of panels.
SATISFACTION = [dict(value='5', label='5점 · 매우 만족'), dict(value='4', label='4점 · 만족'), dict(value='3', label='3점 · 보통'), dict(value='2', label='2점 · 불만족'), dict(value='1', label='1점 · 매우 불만족')]
SATISFACTION_3 = [dict(value='3', label='3점 · 만족'), dict(value='2', label='2점 · 보통'), dict(value='1', label='1점 · 불만족')]
BACK_ACTIONS = ('RETURN', 'REJECT', 'SEND_BACK', 'GIVE_BACK')  # sending back stands at the right end, before giving up
END_ACTIONS = ('CANCEL', 'RETIRE')  # giving a record up stands last of all buttons (ADR-108)
SIDE_ACTIONS = {'WAIT', 'RESUME', 'REOPEN', 'RESCHEDULE', 'EXPIRE', 'RECUR', 'GIVE_UP', 'ACCEPT_RISK', 'REANALYSE', 'REPLAN', 'DECIDE', 'CONFIRM_CONTINUE', 'FOLLOW_UP', 'TAKE', *BACK_ACTIONS, *END_ACTIONS}  # buttons that do not complete the current stage
# where an object uses one of these names for something else: whether it completes the stage, stands beside, sends back or ends
PLACE_OF = {('ASSET', 'RETURN'): 'main', ('SLA_CONTRACT', 'CLOSE'): 'end',
            **{('ASSET', a): 'side' for a in ('REPAIR', 'REASSIGN', 'MOVE', 'LOSE', 'FOUND')}, **{('KNOWLEDGE', a): 'side' for a in ('REVISE', 'CONFIRM')}}
STAGE_GROUPS = [('request', '등록 내용'), ('approval', '승인'), ('assign', '배정 · 담당'), ('work', '처리'), ('transfer', '이관 · 연계'), ('files', '첨부 · 관련 문서')]
STAGE_OF = {
    'request': {'content', 'answers', 'description', 'sla', 'risk', 'plan', 'attributes', 'links:record'},
    'files': {'documents'},
    'approval': {'approval', 'approvals'},
    'assign': {'assignments', 'recommendations', 'recommendation_feedback', 'priority', 'cmd:itsm_take', 'cmd:itsm_assign',
               'cmd:recommendation', 'cmd:sr_priority', 'cmd:assign'},
    'transfer': {'transfers', 'links', 'cmd:itsm_transfer_incident', 'cmd:itsm_transfer_change', 'cmd:itsm_transfer_problem'},
}


def _stage_of(item_key, section=None):
    if section is not None and section.get('assignment'): return 'assign'
    if item_key.startswith('attr:'): return 'request'
    for stage, keys in STAGE_OF.items():
        if item_key in keys: return stage
    return 'work'  # processing records and every other input (actions, links, work orders, broadcasts ...)


def _place_in_sections(sections, commands):
    """Commands that belong to a related table (command 'section') sit on that table instead of in their own card: a button
    beside its title, or, with 'per_row', an x on every row. Without the table on the screen they keep their own card."""
    tables = {x['key']: x for x in sections if x.get('related') and x.get('key')}
    for c in commands:
        section = tables.get(c.get('section'))
        if not section: continue
        if not c.get('per_row'):
            section.setdefault('buttons', []).append(c)
        else:
            related = section['related']
            if not related.get('row_ids'): continue
            related['row_command'] = c
            related['row_items'] = [dict(id=i, cells=cells, label=' · '.join(str(v) for v in cells), url=c['url_template'].replace('{id}', str(i)))
                                    for i, cells in zip(related['row_ids'], related['rows'])]
        c['in_section'] = True


def _place(key, action):
    """Where a stage button stands in the row under the title (ADR-108)."""
    return PLACE_OF.get((key, action)) or ('end' if action in END_ACTIONS else 'back' if action in BACK_ACTIONS else 'side' if action in SIDE_ACTIONS else 'main')


def _stage_groups(sections, commands, links):
    """What the record shows, by stage, and the Y/N questions. Every other button stands beside the title or on its table."""
    items = {k: [] for k, _ in STAGE_GROUPS}
    for s in sections:
        if s.get('side'): continue
        items[_stage_of(s.get('key') or '', s)].append(dict(type='section', section=s))
    if links: items['request'].append(dict(type='links', links=links))
    choices = {}
    for c in commands:
        if 'chosen' not in c: continue
        stage = _stage_of('cmd:' + c['key'])  # the Y/N questions of one stage share a card
        if stage not in choices:
            choices[stage] = dict(type='choices', cmds=[], title={'transfer': '프로세스 이관'}.get(stage))
            items[stage].append(choices[stage])
        choices[stage]['cmds'].append(c)
        if stage != 'transfer': choices[stage]['title'] = ' · '.join(x['title'] for x in choices[stage]['cmds'])
    return [dict(key=k, title=title, items=items[k]) for k, title in STAGE_GROUPS if items[k]]


ALWAYS = {'progress': '처리 단계', 'comments': '댓글', 'history': HISTORY}  # on every record that has them, under these names, whatever the designer placed


def _action_bar(stage_buttons, commands, edit):
    """The one row of buttons under the title (ADR-108): what completes the stage, the other stage buttons, the other
    commands, 수정, and at the right end sending back and what gives the record up. Only the first of those that move the work on is emphasized."""
    rows = [(dict(main=0, side=1, back=4, end=5)[a['place']], dict(kind='stage', a=a, main=a['main'] and not a['blocked'])) for a in stage_buttons]
    rows += [(5 if c.get('ends') else 0 if c.get('main') else 2, dict(kind='command', cmd=c, main=bool(c.get('main')) and not c['blocked'])) for c in commands]
    if edit: rows.append((3, dict(kind='edit', main=False)))
    bar = [row for _, row in sorted(rows, key=lambda x: x[0])]
    first = next((row for row in bar if row['main']), None)
    for row in bar: row['style'] = 'primary' if row is first else 'secondary'
    return bar


SIDE_TABS = ('progress', 'comments', 'history', 'broadcasts', 'workflow')  # related tabs shown as vertical side tabs, in this order, instead of main sections


def _customer(obj):
    """고객사 in the line under the title, for a reader who handles more than one."""
    return [('고객사', tenancy.name_of(obj))] if len(tenancy.choices()) > 1 else []


def detail_page(person, key, ident, params, mode=None):
    from .stage_actions import SPEC
    sc = screen(key)
    if mode and sc['modes'][mode].get('base'): sc = dict(sc, base=sc['modes'][mode]['base'], list_title=sc['modes'][mode].get('list_title', sc['list_title']))
    app = app_for(person, key)
    obj = sc['get'](person, ident)
    if len(tenancy.choices()) > 1: clock.activate(tenancy.of(obj))  # the times of a record are those of its customer
    if sc.get('opened') and not params.get('_background'): sc['opened'](person, obj)
    data, ext = values(person, key, obj, sc)
    written = people_names.named([data])[0]
    from . import incident_rules
    from .objects import fields
    meta = {f['key']: f for f in fields(person.organization, key)}
    kinds = {k: meta[k]['type'] for k in meta}
    names = {**screen_fields(key)[1], **labels(person, key)}
    status = status_labels(person.organization, key)
    head = sc['heading']
    tabs = sc['tabs']()
    sections = []
    placed = sections_of(app, sc)
    placed += [dict(title=title, related=name) for name, title in ALWAYS.items() if name in tabs and not any(x.get('related') == name for x in placed)]
    for section in placed:
        if section.get('relationship'):  # R5 (ADR-058): related table from an object relationship
            from .relation_tables import table as relation_table
            content = relation_table(person, key, obj, section)
            if content: sections.append(dict(title=section['title'], related=content, key='relation:' + section['title'], side=None, width=section.get('width')))
            continue
        if section.get('related'):
            if section['related'] not in tabs: continue
            title, provider = tabs[section['related']]
            try:
                content = contacts.shown(person, obj, provider(person, obj, params))
                content = record_history.present(person, key, obj, section['related'], content)
            except KeyError: content = None  # the section needs an attribute that is hidden from this reader
            if content: sections.append(dict(title=ALWAYS.get(section['related']) or section.get('title') or title, related=content, key=section['related'], side=section['related'] if section['related'] in SIDE_TABS else None, width=section.get('width')))
        else:
            # values the business serializer left out (not visible to this reader) are not shown at all
            pairs = [(names.get(k, k), _dash(cell(written, ext, k, kinds, status, sc.get('empty_values'), sc.get('value_labels')))) for k in section['attributes'] if k in data or k in ext]
            if 'priority' in section['attributes'] and key in ('INCIDENT', 'PROBLEM'): pairs = [(n, v + incident_rules.how_set(key, obj)) if n == names.get('priority') and str(v).startswith('P') else (n, v) for n, v in pairs]
            if pairs: sections.append(dict(title=section['title'], pairs=pairs, key='attr:' + section['title'], assignment=bool({'group', 'assignee'} & set(section['attributes'])), width=section.get('width')))
    actions = []
    spec = sc.get('actions')
    choices = None
    if spec:
        from .stage_actions import profile
        stage_buttons = profile(obj, key)['buttons'] if key in SPEC else {}  # named in the workflow
        from .statemachine import TRANSITIONS
        from .templatetags.desk_tags import asset_label
        decision = spec.get('decision')  # approval buttons run the decision command instead of the action command
        decisions = ['APPROVE', 'REJECT'] if decision and data.get(decision['allowed']) else []
        for action in [*decisions, *(data.get(spec['allowed']) or [])]:
            inputs = [f for f in spec['inputs'].get(action, []) if not f.get('when') or data.get(f['when'])]
            if key in SPEC: inputs = inputs + _stage_inputs(person, key, obj, action, data)
            if any(f.get('choices') for f in inputs) and choices is None: choices = sc['choices'](person, obj)
            over = app_dialogs.entry(app, 'actions', action)
            if over.get('hidden'): continue  # presentation only: the command still decides who may run it
            target_status = (TRANSITIONS.get(key, {}).get(action) or (None, None, None))[1]
            details = detail_options(person.organization, key, target_status) if target_status else []
            if details:  # R3 (ADR-057): the detail status to enter with the business action
                inputs = inputs + [dict(key='status_detail', label='세부 상태', type='select', options=details, null_empty=False,
                                        help='비우면 세부 상태 없이 진행합니다.')]
            rendered = []
            for f in inputs:
                if f.get('ext'): rendered.append(f); continue  # an attribute of the stage: value and choices are already there
                item = dict(f, value=data.get(f['default']) if f.get('default') else None)
                if f.get('choices'): item['options'] = choices[f['choices']]
                rendered.append(item)
            note = (spec.get('notes') or {}).get(action)
            label = over.get('label') or stage_buttons.get(action) or (spec.get('labels') or {}).get(action) or (TRANSITIONS.get(key, {}).get(action) or (None, None, None))[2] or asset_label(action)
            route = decision if action in decisions else spec
            actions.append(dict(action=action, url=route['url'].format(id=obj.id), field='decision' if action in decisions else spec['field'], leave=spec['leave'](data, action) if callable(spec.get('leave')) else spec.get('leave'),
                                blocked=data.get((spec.get('blocked') or {}).get(action)), label=label, inputs=app_dialogs.merge_fields(rendered, over), main=_place(key, action) == 'main', place=_place(key, action),
                                note=over['note'] if 'note' in over else note and note(data),
                                title=f'{NOUNS.get(key, "")} 취소'.strip() if label == '취소' else label,  # not to be taken for the button that closes a dialog
                                final=action in ('CANCEL', 'RETIRE') and target_status not in {s for t in TRANSITIONS.get(key, {}).values() for s in t[0]}))
    commands = []
    detail_moves = detail_available(person, key, obj) if key in detail_keys() else []
    if detail_moves:  # R3 (ADR-057): detail transitions within the current status
        commands.append(dict(key='status_detail', label='세부 상태 변경', title='세부 상태', url=f'/api/v1/objects/{key}/{obj.id}/transitions', url_template='',
                             inputs=[dict(key='action', label='변경', type='select', required=True, no_blank=True,
                                          options=[dict(value=m['action'], label=m['label']) for m in detail_moves])],
                             blocked=None, note=None, constants='', hidden=[]))
    from .record_comments import closed
    for command in sc.get('commands', []):
        if command['key'] == 'comment' and closed(key, obj): continue  # the tab says why (rc.until_closed)
        try:
            built = _command(person, obj, data, command, app_dialogs.entry(app, 'commands', command['key']))
        except KeyError:  # an attribute the command needs is hidden from this reader (data restriction): no dialog
            continue
        if built: commands.append(built)
    # Comments and processing history sit beside the record as tabs, where the comment is written.
    comment = next((c for c in commands if c['key'] == 'comment'), None)
    if comment: comment['in_side'] = True  # rendered in the comments side tab, not as its own panel
    side_tabs = [dict(key=x['side'], label=x['title'], related=x['related'],
                      command=comment if x['side'] == 'comments' else None) for x in sections if x.get('side')]
    if comment and not any(x['key'] == 'comments' for x in side_tabs):
        side_tabs.append(dict(key='comments', label='댓글', related=None, command=comment))
    side_tabs.sort(key=lambda x: SIDE_TABS.index(x['key']))
    _place_in_sections(sections, commands)
    layout = block_layout.of(app)
    stage_groups = block_layout.place(_stage_groups(sections, commands, _links(person, sc, data)), layout)
    edit = None
    if sc.get('edit') and data.get(sc['edit']['when']):
        from .objects import hidden_keys
        hidden = hidden_keys(person, key, obj)  # a hidden value is neither shown nor sent back (the command keeps it)
        over = app_dialogs.entry(app, 'edit')
        given = [f for f in sc['edit']['fields'] if f['key'] not in hidden]
        if any(f.get('choices') for f in given):
            options = sc['choices'](person, obj)
            given = [dict(f, options=options[f['choices']]) if f.get('choices') else f for f in given]
        edit = dict(sc['edit'], fields=block_layout.form(app_dialogs.merge_fields(_form_fields(given, data), over), min(layout['form_columns'], 2)),
                    url=sc['edit']['url'].format(id=obj.id), title=over.get('title') or sc['edit'].get('title'))
    from .objects import hidden_keys as object_hidden, panel
    from .process_lists import facts, split_panel
    object_panel = panel(person, key, obj)
    past, panel_asks = split_panel(key, obj, object_panel) if key in SPEC else ([], False)
    if object_panel and past and not (object_panel['fields'] or object_panel['binding'] or object_panel['actions'] or object_panel['transitions']): object_panel = None
    notice = _notice(sc, key, data)
    stage_buttons = sorted(actions, key=lambda a: ('main', 'side', 'back', 'end').index(a['place']))
    record_buttons = [c for c in commands if not (c.get('in_side') or c.get('in_section') or 'chosen' in c)]
    return dict(layout=layout, sc=sc, app=app, item=data, obj=obj, version=data.get('version', getattr(obj, 'row_version', 0)),
                heading=dict(eyebrow=display(data.get(head['eyebrow'])) if head.get('eyebrow') else head.get('eyebrow_text'), title=display(data.get(head['title'])),
                             subtitle=(display(data.get(head['subtitle'])) if head.get('subtitle') else None) or head.get('subtitle_empty'),
                             badge=data.get(head.get('badge')), tone=list_view.tone(key, data.get(head.get('badge'))),
                             badge_label=cell(data, {}, head.get('badge'), kinds, status, None, sc.get('value_labels')) if head.get('badge') else None,
                             detail_label=status.get(data['status_detail']) if data.get('status_detail') and head.get('badge') == 'status' else None),
                notice=notice, sections=sections, side_tabs=side_tabs, stage_groups=stage_groups, actions=actions, commands=commands,
                edit=edit,
                decision_url=itsm_api_url(key, obj, 'decisions'), stage_buttons=stage_buttons, record_buttons=record_buttons, action_bar=_action_bar(stage_buttons, record_buttons, edit), record_links=_links(person, sc, data),
                object_panel=object_panel, panel_asks=panel_asks, past_stages=past, facts=_customer(obj) + facts(person, key, obj, object_hidden(person, key, obj)))


def _stage_inputs(person, key, obj, action, data):
    """What a button asks besides its own inputs: the answers of a returned request and the attributes of the stage."""
    from . import stage_fields
    out = []
    if key == 'SERVICE_REQUEST' and action == 'RESUBMIT':
        kinds = {'boolean': 'boolean', 'integer': 'integer', 'date': 'date', 'textarea': 'textarea'}
        for f in data.get('fields') or []:
            value = data['values'].get(f['key'])
            out.append(dict(key=f['key'], label=f['label'], type=kinds.get(f['type'], 'text'), required=f['required'], value='' if value is None else value, ext=True, bag='values',
                            choices=[dict(code=o, label=o) for o in f.get('options') or []] if f['type'] == 'choice' else None))
    if stage_fields.asks(key, action): out += stage_fields.inputs(person, key, stage_fields.stage_code(key, obj.status), obj)
    return out


def _notice(sc, key, data):
    """A line above the record: why it was sent back or is on hold."""
    if data.get('returned'):
        r = data['returned']
        return ('접수 반려되었습니다.' if r['kind'] == 'RECEIVE' else '승인 반려되었습니다.', f"{r['actor']} · 사유: {r['reason']}")
    if data.get('major') and not data['major']['ended_at']: return ('주요 장애입니다.', f"책임자 {data['major']['lead']} · {data['major']['reason']}")
    if data.get('major_candidate'): return ('주요 장애 후보입니다.', 'P1 장애입니다. 영향이 크면 [주요 장애 지정]으로 책임자를 정하십시오.')
    if data.get('observed_until'): return ('재발 관찰 중입니다.', f"{data['observed_until'][:10]}까지 재발이 없으면 자동으로 종료합니다.")
    if data.get('hold'):
        h = data['hold']
        return ('보류 중입니다.', f"{h['label']} · 재개 예정일 {h['resume_on']} · 처리 목표 시간은 " + ('멈춰 있습니다.' if h['stops_clock'] else '계속 갑니다.'))
    return (sc.get('notices') or {}).get(data.get('status'))


def create_page(person, key):
    sc = screen(key)
    app = app_for(person, key)
    create = sc.get('create')
    if not create or not create['allowed'](person): s.fail('FORBIDDEN', '등록 권한이 없습니다.', 403)
    choices = create['choices'](person) if create.get('choices') else {}
    def fill(fields):
        return [dict(f, options=choices[f['choices']]) if f.get('choices') else f for f in _form_fields(fields, None) if not f.get('asked') or f['asked'](person)]
    over = app_dialogs.entry(app, 'create')
    from . import stage_fields
    from .stage_actions import SPEC
    asked = stage_fields.inputs(person, key, stage_fields.REGISTER) if key in SPEC else []  # attributes of the 등록 stage (ADR-070)
    from . import documents, record_files
    return dict(sc=sc, app=app, file_limits=documents.limits(person.organization) if record_files.at_registration(person.organization, key) else None, create=dict(create, fields=block_layout.form(block_layout.required_first(app_dialogs.merge_fields(fill(create['fields']), over), asked), block_layout.of(app)['form_columns']), title=over.get('title') or create.get('title'),
                                             description=over['note'] if 'note' in over else create.get('description')),
                extra_forms=[dict(f, fields=fill(f['fields'])) for f in create.get('extra', []) if f['allowed'](person)])
