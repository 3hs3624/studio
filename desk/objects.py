"""Object registry and Database Configuration for fixed business objects.

Maximo-style no-code configuration needs metadata about the business objects the product already
has (incidents, assets, purchasing ...). This registry describes them; operators then add
extension attributes, bind a designed screen and bind a workflow without code.

Rules (ADR-004):
- Extension values are validated against the attribute definitions with the shared data-type catalogue
  and stored in ObjectExtension.values; once Apply Configuration Changes created the physical column
  (ADR-011, desk/physical.py) every write also updates that column.
- Base attributes (status, assignee ...) are read-only to the no-code layer. Business commands
  keep their invariants; workflows, screens and actions only write extension attributes.
- Every read goes through the object's existing visibility function, every write through its
  existing change permission.
"""
import re
import uuid
from django.db import transaction
from . import services as s, tenancy
from .access_cache import read_cached
from .models import (ObjectAttribute, ObjectExtension, ObjectScreen, ObjectProcessBinding, ProcessRun,
                     Ticket, Asset, ConfigurationItem, PurchaseRequisition, PurchaseOrder, Contract,
                     Person, CommonCodeGroup, CommonCodeItem, Problem, ChangeRequest, Release, ChangeWorkOrder, KnowledgeArticle, SlaContract, SlaEvaluation, Feedback, DeliveryRecord)

KEY = re.compile(r'[a-z][a-z0-9_]{0,39}')


def _iso(value): return value.isoformat() if value else None
def _id(value): return str(value) if value else None
def _decimal(value): return format(value, 'f') if value is not None else None


def _incident_get(p, ident): return s.get_ticket(p, ident)
def _incident_write(p, t):
    from .data_access import can_write
    return (s.staff(p, t) or s.manager(p)) and can_write(p, 'incidents', t, 'requested_by', 'assignee_id')

def _request_get(p, ident):
    from .catalog import get_request
    return get_request(p, ident)
def _request_write(p, t):
    from .catalog import request_staff
    return request_staff(p, t)

def _asset_get(p, ident):
    from .assets import get_asset
    return get_asset(p, ident)
def _asset_write(p, a):
    from .assets import manager
    return manager(p)

def _ci_get(p, ident):
    obj = s.resources_query(p, ConfigurationItem).filter(id=ident).first()
    if not obj: s.fail('NOT_FOUND', '구성항목을 찾을 수 없습니다.', 404)
    return obj
def _ci_write(p, obj): return s.has_permission(p, 'asset.manage')

def _cc():
    from . import change_control
    return change_control
def _problem_get(p, ident): return _cc().get_problem(p, ident)
def _change_get(p, ident): return _cc().get_change(p, ident)
def _release_get(p, ident): return _cc().get_release(p, ident)
def _change_write(p, obj): return _cc().can_work(p, obj)
def _release_write(p, obj): return _cc().release_manager(p)
def _cw():
    from . import change_work
    return change_work
def _work_get(p, ident): return _cw().get_work(p, ident)
def _kb():
    from . import knowledge
    return knowledge
def _kb_get(p, ident): return _kb().get(p, ident)
def _kb_write(p, obj): return _kb().writer(p)
def _slm():
    from . import slm
    return slm
def _slm_get(p, ident): return _slm().get(p, ident)
def _slm_write(p, obj): return _slm().can_manage(p)
def _sle():
    from . import slm_evaluation
    return slm_evaluation
def _sle_get(p, ident): return _sle().get(p, ident)
def _sd():
    from . import service_desk
    return service_desk
def _fb_get(p, ident): return _sd().feedback_get(p, ident)
def _fb_write(p, obj): return _sd().handler(p)
def _work_write(p, obj): return _cw().can_do(p, obj) or _cw().can_manage(p, obj.parent_key, obj.parent)

def _buyer(p, obj):
    from .procurement import buyer
    return buyer(p)
def _buyer_only(p):
    from .procurement import buyer
    return buyer(p)
def _requisition_get(p, ident):
    from .procurement import get_request
    return get_request(p, ident)
def _order_get(p, ident):
    from .procurement import get_order
    return get_order(p, ident)
def _contract_get(p, ident):
    from .procurement import master_permission
    master_permission(p, 'contracts')
    obj = _contract_query(p).filter(id=ident).first()
    if not obj: s.fail('NOT_FOUND', '계약을 찾을 수 없습니다.', 404)
    return obj


def _incident_query(p): return s.ticket_query(p, True) | s.ticket_query(p, False)
def _request_query(p):
    from .catalog import request_query
    return request_query(p)
def _asset_query(p):
    from .assets import query
    return query(p)
def _ci_query(p): return s.resources_query(p, ConfigurationItem)
def _requisition_query(p):
    from .procurement import request_query
    return request_query(p)
def _order_query(p):
    from .procurement import order_query
    return order_query(p)
def _contract_state(c):
    from .lifecycle import contract_state
    return contract_state(c)


def _committed(c):
    from decimal import Decimal
    from django.db.models import Sum
    from .models import PurchaseOrder
    return PurchaseOrder.objects.filter(contract=c, status__in=['ORDERED', 'PART_RECEIVED', 'RECEIVED']).aggregate(total=Sum('total'))['total'] or Decimal(0)


def _contract_committed(c): return _decimal(_committed(c))


def _contract_query(p):
    from .procurement import master_permission
    try: master_permission(p, 'contracts')
    except s.BusinessError: return Contract.objects.none()
    from .object_security import row_filter
    return row_filter(p, 'CONTRACT', Contract.objects.filter(organization=p.organization))


def _ticket_base(extra=()):
    return [
        ('number', '번호', 'text', lambda t: t.number),
        ('title', '제목', 'text', lambda t: t.title),
        ('status', '상태', 'text', lambda t: t.status),
        *extra,
        ('group', '담당 그룹', 'text', lambda t: t.group.name),
        ('assignee', '담당자', 'person', lambda t: _id(t.assignee_id)),
        ('requested_by', '요청자', 'person', lambda t: _id(t.requested_by_id)),
        ('created_at', '등록 시각', 'datetime', lambda t: _iso(t.created_at)),
        ('updated_at', '변경 시각', 'datetime', lambda t: _iso(t.updated_at)),
    ]


def _request_flow(t):
    from .catalog import own_flow
    version = t.service_request.catalog_version
    return None if own_flow(version) else version.workflow_version_id


def _request_approvers(t):
    from .catalog import approval_for
    approval = approval_for(t)
    return [approval.approver_id] if approval else []


def _delivery_query(kind):
    """Provider observations (IT resources): delivery.read sees the organization's records, nobody else any (ADR-060 D2)."""
    def query(p):
        from .models import DeliveryRecord
        from .permissions import allowed
        if not allowed(p, 'delivery.read'): return DeliveryRecord.objects.none()
        from .object_security import row_filter
        return row_filter(p, 'SOURCE_CHANGE' if kind == 'SOURCE' else 'DEPLOYMENT', DeliveryRecord.objects.filter(organization=p.organization, kind=kind))
    return query


def _delivery_get(kind):
    def get(p, ident):
        obj = _delivery_query(kind)(p).filter(id=ident).first()
        if not obj: s.fail('NOT_FOUND', '소스 변경·배포 기록을 찾을 수 없습니다.', 404)
        return obj
    return get


def _read_only(p, obj):
    s.fail('READ_ONLY', '연계로 수신한 기록은 수정할 수 없습니다.', 409)


def _delivery_base(extra):
    return [('external_id', '외부 식별자', 'text', lambda o: o.external_id), ('title', '제목', 'text', lambda o: o.title), *extra,
            ('status', '상태', 'text', lambda o: o.status), ('external_actor', '외부 계정', 'text', lambda o: o.external_actor),
            ('external_url', '외부 링크', 'text', lambda o: o.external_url), ('occurred_at', '발생 시각', 'datetime', lambda o: _iso(o.occurred_at)),
            ('received_at', '수신 시각', 'datetime', lambda o: _iso(o.received_at))]


_DELIVERY_COLUMNS = dict(external_id='external_id', title='title', status='status', external_actor='external_actor', external_url='external_url',
                         occurred_at='occurred_at', received_at='received_at')


# key: label, model, model filter, visibility getter, write check, detail URL, base attributes, people roles;
# columns maps base attribute keys to ORM paths for database filtering (condition_query) and row restrictions.
OBJECTS = {
    'INCIDENT': dict(label='장애', model=Ticket, filter={'type': 'INCIDENT'}, get=_incident_get, write=_incident_write,
        columns=dict(number='number', title='title', status='status', priority='incident__priority', impact='incident__impact', urgency='incident__urgency', assignee='assignee_id', requested_by='requested_by_id', created_at='created_at', updated_at='updated_at'),
        query=_incident_query, natural='number', search=['number', 'title'],
        url=lambda o: f'/work/incidents/{o.id}', portal_path='/portal/incidents/{id}',
        base=_ticket_base([('priority', '우선순위', 'integer', lambda t: t.incident.priority),
                           ('impact', '영향도', 'integer', lambda t: t.incident.impact),
                           ('urgency', '긴급도', 'integer', lambda t: t.incident.urgency)]),
        people={'requester': 'requested_by_id', 'assignee': 'assignee_id'}),
    'SERVICE_REQUEST': dict(label='서비스 요청', model=Ticket, filter={'type': 'SERVICE_REQUEST'}, get=_request_get, write=_request_write,
        columns=dict(number='number', title='title', status='status', assignee='assignee_id', requested_by='requested_by_id', created_at='created_at', updated_at='updated_at'),
        query=_request_query, natural='number', search=['number', 'title'],
        url=lambda o: f'/portal/requests/{o.id}', base=_ticket_base(), approvers=lambda o: _request_approvers(o), flow=lambda o: _request_flow(o),
        people={'requester': 'requested_by_id', 'assignee': 'assignee_id'}),
    'ASSET': dict(label='자산', model=Asset, filter={}, get=_asset_get, write=_asset_write, url=lambda o: f'/assets/{o.id}',
        columns=dict(asset_no='asset_no', name='name', model='model', location='location', manufacturer='manufacturer', serial_number='serial_number', status='status', custodian='custodian_id', created_at='created_at', updated_at='updated_at'),
        query=_asset_query, natural='asset_no', search=['asset_no', 'name', 'serial_number'],
        base=[('asset_no', '자산번호', 'text', lambda a: a.asset_no), ('name', '자산 이름', 'text', lambda a: a.name),
              ('model', '모델', 'text', lambda a: a.model), ('location', '위치', 'text', lambda a: a.location),
              ('manufacturer', '제조사', 'text', lambda a: a.manufacturer), ('serial_number', '일련번호', 'text', lambda a: a.serial_number),
              ('status', '상태', 'text', lambda a: a.status), ('custodian', '사용자', 'person', lambda a: _id(a.custodian_id)),
              ('department', '사용 부서', 'text', lambda a: a.department.name if a.department_id else ''),
              ('created_at', '등록 시각', 'datetime', lambda a: _iso(a.created_at)), ('updated_at', '변경 시각', 'datetime', lambda a: _iso(a.updated_at))],
        people={'custodian': 'custodian_id'}),
    'CI': dict(label='구성항목', model=ConfigurationItem, filter={}, get=_ci_get, write=_ci_write, url=lambda o: f'/cis/{o.id}',
        columns=dict(ci_no='ci_no', name='name', type='type', status='status', created_at='created_at'),
        query=_ci_query, natural='ci_no', search=['ci_no', 'name'],
        base=[('ci_no', 'CI 번호', 'text', lambda c: c.ci_no), ('name', '이름', 'text', lambda c: c.name),
              ('type', '유형', 'text', lambda c: c.type), ('status', '상태', 'text', lambda c: c.status),
              ('owner_group', '담당 그룹', 'text', lambda c: c.owner_group.name if c.owner_group_id else ''), ('critical_line', '핵심 서비스', 'text', lambda c: '핵심 서비스' if c.critical else '아니오'), ('public_line', '요청자 공개', 'text', lambda c: '공개' if c.portal_visible else '비공개'),
              ('created_at', '등록 시각', 'datetime', lambda c: _iso(c.created_at))],
        people={}),
    'PURCHASE_REQUISITION': dict(label='구매 요청', model=PurchaseRequisition, filter={}, get=_requisition_get, write=_buyer,
        columns=dict(quantity='quantity', currency='currency', status='status', requester='requester_id', approver='approver_id', created_at='created_at'),
        query=_requisition_query, natural=None, search=['item__name'],
        url=lambda o: f'/procurement/requisitions/{o.id}',
        base=[('item', '품목', 'text', lambda r: r.item.name), ('quantity', '수량', 'integer', lambda r: r.quantity),
              ('currency', '통화', 'text', lambda r: r.currency), ('max_unit_price', '최대 단가', 'decimal', lambda r: _decimal(r.max_unit_price)),
              ('status', '상태', 'text', lambda r: r.status), ('requester', '요청자', 'person', lambda r: _id(r.requester_id)),
              ('approver', '승인자', 'person', lambda r: _id(r.approver_id)), ('max_total', '예산 합계 한도', 'decimal', lambda r: _decimal(r.max_unit_price * r.quantity)),
              ('reason', '구매 사유', 'textarea', lambda r: r.reason), ('created_at', '등록 시각', 'datetime', lambda r: _iso(r.created_at))],
        people={'requester': 'requester_id', 'approver': 'approver_id'}),
    'PURCHASE_ORDER': dict(label='발주', model=PurchaseOrder, filter={}, get=_order_get, write=_buyer,
        columns=dict(number='number', quantity='quantity', received_quantity='received_quantity', status='status', created_at='created_at'),
        query=_order_query, natural='number', search=['number', 'supplier__name'],
        url=lambda o: f'/procurement/orders/{o.id}',
        base=[('number', '발주번호', 'text', lambda o: o.number), ('item', '품목', 'text', lambda o: o.requisition.item.name),
              ('supplier', '공급사', 'text', lambda o: o.supplier.name),
              ('currency', '통화', 'text', lambda o: o.currency), ('quantity', '수량', 'integer', lambda o: o.quantity),
              ('unit_price', '단가', 'decimal', lambda o: _decimal(o.unit_price)), ('total', '합계', 'decimal', lambda o: _decimal(o.total)),
              ('received_quantity', '입고 수량', 'integer', lambda o: o.received_quantity),
              ('remaining_quantity', '입고 잔량', 'integer', lambda o: o.quantity - o.received_quantity), ('status', '상태', 'text', lambda o: o.status),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at))],
        restricted=({'currency', 'unit_price', 'total'}, _buyer_only),  # same rule as procurement.order_data
        people={'requester': 'requisition__requester_id'}),
    'CONTRACT': dict(label='계약', model=Contract, filter={}, get=_contract_get, write=_buyer, url=lambda o: '/contracts',
        columns=dict(code='code', name='name', created_at='created_at', starts_on='starts_on', ends_on='ends_on'),
        query=_contract_query, natural='code', search=['code', 'name'],
        base=[('code', '계약 코드', 'text', lambda c: c.code), ('name', '계약명', 'text', lambda c: c.name),
              ('supplier', '공급사', 'text', lambda c: c.supplier.name), ('starts_on', '시작일', 'date', lambda c: _iso(c.starts_on)),
              ('ends_on', '종료일', 'date', lambda c: _iso(c.ends_on)), ('currency', '통화', 'text', lambda c: c.currency),
              ('amount', '금액', 'decimal', lambda c: _decimal(c.amount)), ('state', '계약 상태', 'text', _contract_state),
              ('committed', '확정 발주', 'decimal', _contract_committed), ('remaining', '잔여 한도', 'decimal', lambda c: _decimal(c.amount - _committed(c))),
              ('notes', '계약 메모', 'textarea', lambda c: c.notes), ('created_at', '등록 시각', 'datetime', lambda c: _iso(c.created_at))],
        restricted=({'currency', 'amount', 'committed', 'remaining', 'notes'}, _buyer_only),  # same rule as procurement.master_data
        people={}),
    'PROBLEM': dict(label='문제', model=Problem, filter={}, get=_problem_get, write=_change_write,
        columns=dict(number='number', title='title', status='status', priority='priority', assignee='assignee_id', created_by='created_by_id', created_at='created_at', updated_at='updated_at'),
        query=lambda p: _cc().problem_query(p), natural='number', search=['number', 'title'],
        url=lambda o: f'/work/problems/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('title', '제목', 'text', lambda o: o.title),
              ('status', '상태', 'text', lambda o: o.status), ('priority', '우선순위', 'integer', lambda o: o.priority),
              ('group', '담당 그룹', 'text', lambda o: o.group.name), ('assignee', '담당자', 'person', lambda o: _id(o.assignee_id)),
              ('created_by', '등록자', 'person', lambda o: _id(o.created_by_id)),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)), ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        people={'assignee': 'assignee_id', 'creator': 'created_by_id'}),
    'CHANGE': dict(label='변경 요청', model=ChangeRequest, filter={}, get=_change_get, write=_change_write,
        columns=dict(number='number', title='title', type='type', status='status', risk='risk', impact='impact', likelihood='likelihood', outcome='outcome', assignee='assignee_id', requested_by='requested_by_id', created_at='created_at', updated_at='updated_at', planned_start='planned_start', planned_end='planned_end'),
        query=lambda p: _cc().change_query(p), natural='number', search=['number', 'title'],
        url=lambda o: f'/work/changes/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('title', '제목', 'text', lambda o: o.title),
              ('type', '변경 유형', 'text', lambda o: o.type), ('status', '상태', 'text', lambda o: o.status),
              ('risk', '위험도', 'text', lambda o: o.risk), ('impact', '영향도', 'integer', lambda o: o.impact),
              ('likelihood', '발생 가능성', 'integer', lambda o: o.likelihood), ('outcome', '결과', 'text', lambda o: o.outcome),
              ('planned_start', '시작 예정', 'datetime', lambda o: _iso(o.planned_start)), ('planned_end', '종료 예정', 'datetime', lambda o: _iso(o.planned_end)),
              ('group', '담당 그룹', 'text', lambda o: o.group.name), ('assignee', '담당자', 'person', lambda o: _id(o.assignee_id)),
              ('requested_by', '요청자', 'person', lambda o: _id(o.requested_by_id)),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)), ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        approvers=lambda o: _cc().approver_ids(o), approve_permission='change.manage', voted=lambda *a: _cc().record_vote(*a),
        live={'approval_required': ('승인 필요', 'boolean', lambda o: _cc()._flags(o)['approval'])},
        people={'requester': 'requested_by_id', 'assignee': 'assignee_id'}),
    'RELEASE': dict(label='릴리스', model=Release, filter={}, get=_release_get, write=_release_write,
        columns=dict(number='number', name='name', status='status', owner='owner_id', created_at='created_at', planned_start='planned_start', planned_end='planned_end'),
        query=lambda p: _cc().release_query(p), natural='number', search=['number', 'name'],
        url=lambda o: f'/work/releases/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('name', '이름', 'text', lambda o: o.name),
              ('type', '유형', 'text', lambda o: o.type), ('outcome', '배포 결과', 'text', lambda o: o.outcome), ('test_result', '시험 결과', 'text', lambda o: o.test_result),
              ('status', '상태', 'text', lambda o: o.status), ('owner', '책임자', 'person', lambda o: _id(o.owner_id)),
              ('planned_start', '시작 예정', 'datetime', lambda o: _iso(o.planned_start)), ('planned_end', '종료 예정', 'datetime', lambda o: _iso(o.planned_end)),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at))],
        people={'owner': 'owner_id'}),
    'WORK_ORDER': dict(label='작업지시', model=ChangeWorkOrder, filter={}, get=_work_get, write=_work_write,
        columns=dict(number='number', title='title', status='status', assignee='assignee_id', planned_start='planned_start', planned_end='planned_end', actual_start='actual_start', actual_end='actual_end',
                     created_by='created_by_id', created_at='created_at'),
        query=lambda p: _cw().work_query(p), natural='number', search=['number', 'title'],
        url=lambda o: f'/work/change-tasks/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('title', '제목', 'text', lambda o: o.title),
              ('status', '상태', 'text', lambda o: o.status), ('change', '원 건', 'text', lambda o: o.parent.number),
              ('group', '작업그룹', 'text', lambda o: o.group.name), ('assignee', '작업자', 'person', lambda o: _id(o.assignee_id)),
              ('planned_start', '시작 예정', 'datetime', lambda o: _iso(o.planned_start)), ('planned_end', '종료 예정', 'datetime', lambda o: _iso(o.planned_end)),
              ('actual_start', '실제 시작', 'datetime', lambda o: _iso(o.actual_start)), ('actual_end', '실제 종료', 'datetime', lambda o: _iso(o.actual_end)),
              ('created_by', '지시자', 'person', lambda o: _id(o.created_by_id)), ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at))],
        people={'assignee': 'assignee_id', 'creator': 'created_by_id'}),
    'KNOWLEDGE': dict(label='지식', model=KnowledgeArticle, filter={}, get=_kb_get, write=_kb_write,
        columns=dict(number='number', title='title', kind='kind', status='status', category='category', audience='audience', published_at='published_at',
                     created_by='created_by_id', created_at='created_at', updated_at='updated_at'),
        query=lambda p: _kb().query(p), natural='number', search=['number', 'title', 'keywords'],
        url=lambda o: f'/knowledge/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('title', '제목', 'text', lambda o: o.title),
              ('kind', '유형', 'text', lambda o: o.kind), ('status', '상태', 'text', lambda o: o.status),
              ('category', '분류', 'text', lambda o: o.category), ('keywords', '검색어', 'text', lambda o: o.keywords),
              ('audience', '공개 범위', 'text', lambda o: o.audience), ('source_number', '출처', 'text', lambda o: o.source_number),
              ('created_by', '작성자', 'person', lambda o: _id(o.created_by_id)), ('published_at', '게시 시각', 'datetime', lambda o: _iso(o.published_at)),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)), ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        people={'creator': 'created_by_id'}),
    'FEEDBACK': dict(label='피드백', model=Feedback, filter={}, get=_fb_get, write=_fb_write,
        columns=dict(number='number', kind='kind', title='title', status='status', page='page', created_by='created_by_id',
                     created_at='created_at', updated_at='updated_at'),
        query=lambda p: _sd().feedback_query(p), natural='number', search=['number', 'title'],
        url=lambda o: f'/feedback/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('kind', '유형', 'text', lambda o: o.kind), ('title', '제목', 'text', lambda o: o.title),
              ('status', '상태', 'text', lambda o: o.status), ('page', '화면', 'text', lambda o: o.page),
              ('created_by', '작성자', 'person', lambda o: _id(o.created_by_id)), ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)),
              ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        people={'creator': 'created_by_id'}),
    'SLA_CONTRACT': dict(label='SLA 계약', model=SlaContract, filter={}, get=_slm_get, write=_slm_write,
        columns=dict(number='number', code='code', degree='degree', name='name', customer='customer', provider='provider', status='status',
                     starts_on='starts_on', ends_on='ends_on', created_by='created_by_id', created_at='created_at', updated_at='updated_at'),
        query=lambda p: _slm().query(p), natural='number', search=['number', 'code', 'name', 'customer'],
        url=lambda o: f'/slm/contracts/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('code', '계약 코드', 'text', lambda o: o.code), ('degree', '차수', 'integer', lambda o: o.degree),
              ('name', '계약명', 'text', lambda o: o.name), ('customer', '고객(수요 기관)', 'text', lambda o: o.customer),
              ('provider', '서비스 제공자', 'text', lambda o: o.provider), ('status', '상태', 'text', lambda o: o.status),
              ('starts_on', '계약 시작일', 'date', lambda o: o.starts_on.isoformat()), ('ends_on', '계약 종료일', 'date', lambda o: o.ends_on.isoformat()),
              ('created_by', '등록자', 'person', lambda o: _id(o.created_by_id)), ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)),
              ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        people={'creator': 'created_by_id'}),
    'SLA_EVALUATION': dict(label='SLA 월 평가', model=SlaEvaluation, filter={}, get=_sle_get, write=_slm_write,
        columns=dict(number='number', month='month', revision='revision', status='status', score='score', finalized_at='finalized_at', created_by='created_by_id', created_at='created_at', updated_at='updated_at'),
        query=lambda p: _sle().query(p), natural='number', search=['number', 'contract__name', 'contract__code'],
        url=lambda o: f'/slm/evaluations/{o.id}',
        base=[('number', '번호', 'text', lambda o: o.number), ('contract', 'SLA 계약', 'text', lambda o: f'{o.contract.name} ({o.contract.degree}차)'),
              ('month', '평가 월', 'date', lambda o: o.month.isoformat()), ('revision', '정정 차수', 'integer', lambda o: o.revision),
              ('status', '상태', 'text', lambda o: o.status), ('score', '종합점수', 'decimal', lambda o: _slm()._dec(o.score)),
              ('created_by', '등록자', 'person', lambda o: _id(o.created_by_id)), ('finalized_at', '확정 시각', 'datetime', lambda o: _iso(o.finalized_at)),
              ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)), ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
        people={'creator': 'created_by_id'}),
    # IT resources (ADR-060 D2): read-only provider observations, so dashboards can count and list them
    'SOURCE_CHANGE': dict(label='소스 변경', model=DeliveryRecord, filter={'kind': 'SOURCE'}, get=_delivery_get('SOURCE'), write=_read_only,
        columns=dict(_DELIVERY_COLUMNS, repository='repository', branch='branch', revision='revision', build_status='build_status'),
        query=_delivery_query('SOURCE'), natural='external_id', search=['external_id', 'title', 'repository'],
        url=lambda o: f'/resources/changes/{o.id}',
        base=_delivery_base([('repository', '저장소', 'text', lambda o: o.repository), ('branch', '브랜치', 'text', lambda o: o.branch),
                             ('revision', '리비전', 'text', lambda o: o.revision), ('build_status', '빌드 상태', 'text', lambda o: o.build_status)]),
        people={}),
    'DEPLOYMENT': dict(label='배포', model=DeliveryRecord, filter={'kind': 'DEPLOYMENT'}, get=_delivery_get('DEPLOYMENT'), write=_read_only,
        columns=dict(_DELIVERY_COLUMNS, service='service', version='version', environment='environment'),
        query=_delivery_query('DEPLOYMENT'), natural='external_id', search=['external_id', 'title', 'service'],
        url=lambda o: f'/resources/deployments/{o.id}',
        base=_delivery_base([('service', '서비스', 'text', lambda o: o.service), ('version', '배포 버전', 'text', lambda o: o.version),
                             ('environment', '대상 환경', 'text', lambda o: o.environment)]),
        people={}),
}


# Detail status (user synonym of the internal status, engine R3, ADR-057): a read-only base attribute of every
# system object with a status domain. Kept equal to metadata.STATUS_DOMAINS by test.
STATUS_DETAIL_OBJECTS = ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE', 'WORK_ORDER', 'KNOWLEDGE', 'FEEDBACK',
                         'SLA_CONTRACT', 'SLA_EVALUATION', 'ASSET', 'CI', 'PURCHASE_REQUISITION', 'PURCHASE_ORDER')


def _status_detail(key):
    def getter(obj):
        from .status_detail import value_of
        return value_of(key, obj)
    return getter


for _key in STATUS_DETAIL_OBJECTS:
    _base = list(OBJECTS[_key]['base'])
    _at = next(i for i, b in enumerate(_base) if b[0] == 'status') + 1
    OBJECTS[_key]['base'] = _base[:_at] + [('status_detail', '세부 상태', 'text', _status_detail(_key))] + _base[_at:]


CUSTOM_PREFIX = 'ENT_'
_CUSTOM = {}


def is_custom(key):
    return isinstance(key, str) and key.startswith(CUSTOM_PREFIX)


def _custom_spec(key):
    """Custom catalog object (published entity, engine P4): records are EntityRecord rows of that entity code."""
    code = key[len(CUSTOM_PREFIX):]
    from .models import EntityRecord

    def query(p):
        from .entity_service import records_query
        from .object_security import row_filter
        return row_filter(p, key, records_query(p).filter(entity__code=code))

    def get(p, ident):
        obj = query(p).filter(id=ident).first()
        if not obj: s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
        return obj

    def write(p, obj):
        # entity.write, or a role of an active app built on this object (K2, ADR-044): the people who may enter
        # records through the app may also run its screen actions, workflows and value changes. The data scope
        # of 'entities' applies either way.
        from .data_access import can_write as scope_allows
        from .permissions import allowed
        from .applications import app_grants_write
        return (allowed(p, 'entity.write') or app_grants_write(p, key)) and scope_allows(p, 'entities', obj, 'created_by')

    def url(obj):
        from .models import MetaApp
        app = MetaApp.objects.filter(organization_id=obj.organization_id, object__key=key, kind='CUSTOM', active=True).order_by('code').first()
        return f'/apps/{app.code}/{obj.id}' if app else f'/console/entities/{obj.entity_id}'

    return dict(label=code, model=EntityRecord, filter={'entity__code': code}, get=get, write=write, url=url, query=query, custom=True,
                columns=dict(created_at='created_at', updated_at='updated_at', created_by='created_by_id', updated_by='updated_by_id'),
                natural=None, search=[],
                base=[('created_by', '등록자', 'person', lambda o: _id(o.created_by_id)), ('created_at', '등록 시각', 'datetime', lambda o: _iso(o.created_at)),
                      ('updated_by', '수정자', 'person', lambda o: _id(o.updated_by_id)), ('updated_at', '변경 시각', 'datetime', lambda o: _iso(o.updated_at))],
                people={'creator': 'created_by_id', 'updater': 'updated_by_id'})


def spec(key, organization=None):
    """Object registry entry. System objects come from OBJECTS; custom objects (ENT_<code>) from published
    entities. Pass `organization` where the key comes from input, so an unknown custom object is refused."""
    if is_custom(key) and re.fullmatch(r'ENT_[A-Z][A-Z0-9_]{0,39}', key):
        if organization is not None:
            from .models import EntitySchemaVersion
            if not EntitySchemaVersion.objects.filter(organization=organization, entity__code=key[len(CUSTOM_PREFIX):]).exists():
                s.fail('UNKNOWN_OBJECT', '게시된 사용자 객체를 선택하십시오.', 404)
        if key not in _CUSTOM: _CUSTOM[key] = _custom_spec(key)
        return _CUSTOM[key]
    if not isinstance(key, str) or key not in OBJECTS: s.fail('UNKNOWN_OBJECT', '지원하는 업무 객체를 선택하십시오.', 404)
    return OBJECTS[key]


def catalogue(organization=None):
    result = [dict(key=key, label=value['label']) for key, value in OBJECTS.items()]
    if organization is not None:
        from .models import MetaObject
        result += [dict(key=o.key, label=o.label_override or o.label) for o in MetaObject.objects.filter(organization=organization, kind='CUSTOM', active=True).order_by('key')]
    return result


def base_fields(key):
    return [dict(key=k, label=label, type=type_, required=False, base=True) for k, label, type_, _ in spec(key)['base']]


def _schema_attributes(organization, key):
    """Fields of a custom object's latest published schema, shaped like ObjectAttribute rows (references excluded)."""
    from types import SimpleNamespace
    from .models import EntitySchemaVersion
    schema = EntitySchemaVersion.objects.filter(organization=organization, entity__code=key[len(CUSTOM_PREFIX):]).order_by('-version').first()
    if not schema: return []
    plain = ('key', 'label', 'type', 'required')
    return [SimpleNamespace(key=f['key'], label=f.get('label') or f['key'], type=f.get('type', 'text'), required=bool(f.get('required')), active=True, position=i,
                            options={k: v for k, v in f.items() if k not in plain and k not in ('target_entity_id', 'relationship')})
            for i, f in enumerate(schema.fields) if f.get('type') != 'reference']


@read_cached('object_attributes')
def attributes(organization, key, active=True):
    if is_custom(key): return _schema_attributes(organization, key)
    query = ObjectAttribute.objects.filter(organization=organization, object_key=key)
    return list(query.filter(active=True) if active else query)


def attribute_field(attribute):
    return dict(key=attribute.key, label=attribute.label, type=attribute.type, required=attribute.required, **attribute.options)


def fields(organization, key, relations=False):
    """Base attributes (read-only) followed by active extension attributes, in data-type catalogue form.
    relations=True adds relationship fields (`rel.attr`, `rel.count`) for conditions, lists and templates."""
    result = base_fields(key) + ([CUSTOMER] if _divided(organization, key) else []) + [attribute_field(a) for a in attributes(organization, key)]
    from .metadata import label_overrides
    overrides = label_overrides(organization, key)
    if overrides: result = [dict(f, label=overrides[f['key']]) if f['key'] in overrides else f for f in result]
    if relations:
        from .object_lists import relation_fields
        result += relation_fields(organization, key)
    return result


CUSTOMER = dict(key='tenant', label='고객사', type='text', required=False, base=True)


def _divided(organization, key):
    """Objects whose records name their customer, from the second customer of the organization on (ADR-081)."""
    return spec(key)['model'].__name__ in {*tenancy.OWN, *tenancy.SETTING} and tenancy.several(getattr(organization, 'id', organization))


def queryset(organization, key):
    item = spec(key)
    return item['model'].objects.filter(organization=organization, **item['filter'])


EXTRA_RECORDS = {'STD_EXCEPTION': 'StandardException'}  # records of the console that an approval line decides on; no business objects


def system_get(organization, key, ident):
    """System lookup for workflows and escalations: organization scoped, no personal visibility."""
    if key in EXTRA_RECORDS:
        from django.apps import apps
        found = apps.get_model('desk', EXTRA_RECORDS[key]).objects.filter(organization=organization, id=ident).first()
        if not found: s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
        return found
    obj = queryset(organization, key).filter(id=ident).first()
    if not obj: s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
    return obj


def extension(organization, key, obj_id):
    return ObjectExtension.objects.filter(organization=organization, object_key=key, object_id=obj_id).first()


def values(organization, key, obj, relations=False):
    """Base and extension values keyed by attribute key; used by screens, workflows and conditions."""
    result = {k: getter(obj) for k, _, _, getter in spec(key)['base']}
    if _divided(organization, key): result['tenant'] = tenancy.name_of(obj)
    active = {a.key for a in attributes(organization, key)}
    row = obj if is_custom(key) else extension(organization, key, obj.id)
    if row: result.update({k: v for k, v in row.values.items() if k in active})
    if relations:
        from .object_lists import relation_values
        result.update(relation_values(organization, key, obj))
    return result


STAGED = ('INCIDENT', 'SERVICE_REQUEST', 'PROBLEM', 'CHANGE', 'RELEASE', 'KNOWLEDGE', 'ASSET', 'CI', 'SLA_CONTRACT', 'SLA_EVALUATION')  # objects with a standard workflow (stage_actions.SPEC)


def hidden_keys(person, key, obj=None, data=None):
    """Attributes this person may not read even when the object itself is visible: the business rule of the
    object (e.g. prices for non-buyers) plus HIDDEN data restrictions whose condition holds for `obj`."""
    restricted = spec(key).get('restricted')
    result = set()
    if restricted:
        keys, allowed = restricted
        if person is None or not allowed(person): result |= set(keys)
    if person is not None and obj is not None:
        from .object_security import restricted_attributes
        result |= restricted_attributes(person, key, obj, data)[0]
    if obj is not None and key in STAGED:
        from .stage_fields import hidden
        result |= hidden(key, obj)  # hidden in the present stage by the workflow (ADR-070)
    return result


def readable_values(person, key, obj, relations=False):
    """values() with field-level restrictions applied for one reader. Use for anything shown or returned to a person."""
    data = values(person.organization, key, obj)
    hidden = hidden_keys(person, key, obj, data)
    from .contacts import shown
    result = shown(person, obj, {k: v for k, v in data.items() if k not in hidden})
    if relations:
        from .object_lists import relation_values
        result.update(relation_values(person.organization, key, obj, person))
    return result


def parse_target(target):
    if not isinstance(target, str) or ':' not in target: s.fail('INVALID_TARGET', '업무 객체를 지정하십시오.', 400)
    key, ident = target.split(':', 1)
    spec(key)
    return key, s.identifier(ident)


def visible(actor, key, ident):
    obj = spec(key)['get'](actor, ident)
    from .object_security import row_hidden
    if row_hidden(actor, key, obj): s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
    return obj


def can_write(actor, key, obj):
    return bool(spec(key)['write'](actor, obj))


# ---- attribute definition (Database Configuration) ----

def extension_types():
    from .data_types import SCREEN_TYPES
    return SCREEN_TYPES - {'entityset'}


def validate_attribute(actor, key, data, existing):
    from .data_types import metadata
    s.check_fields(data, ['key', 'label', 'type', 'required', 'active', 'options', 'code_group_id', 'position', 'expected_version', 'reason'],
                   ['key', 'label', 'type', 'required', 'active', 'expected_version', 'reason'])
    code = data['key']
    if not isinstance(code, str) or not KEY.fullmatch(code) or code in {CUSTOMER['key'], *(f['key'] for f in base_fields(key))}:
        s.fail('INVALID_ATTRIBUTE', '속성 키는 영문 소문자·숫자·밑줄이며 기본 속성과 겹칠 수 없습니다.')
    if data['type'] not in extension_types(): s.fail('INVALID_ATTRIBUTE', '지원하는 자료형을 선택하십시오.')
    if existing and existing.type != data['type']: s.fail('IMMUTABLE_TYPE', '저장된 값과의 호환을 위해 속성 자료형은 변경할 수 없습니다.')
    if type(data['required']) is not bool or type(data['active']) is not bool: s.fail('INVALID_ATTRIBUTE', '필수·사용 여부를 확인하십시오.')
    options = data.get('options', {})
    if not isinstance(options, dict): s.fail('INVALID_ATTRIBUTE', '속성 옵션을 확인하십시오.')
    domain = data['code_group_id'] if 'code_group_id' in data else options.get('code_group_id')
    bound = options.get('domain')
    plain = {k: v for k, v in options.items() if k not in ('code_group_id', 'domain')}
    from .formulas import KEYS as FORMULA_KEYS, validate_options as formula_options
    s.check_fields(plain, ['max_length', 'precision', 'scale', 'minimum', 'maximum', 'description', 'default', 'default_function', *FORMULA_KEYS])
    result = metadata(dict({k: v for k, v in plain.items() if k not in FORMULA_KEYS}, type=data['type'], label=s.text(data, 'label', 100)))
    if any(k in plain for k in FORMULA_KEYS):
        if 'formula' in plain and data['required'] is True: s.fail('INVALID_FORMULA', '계산 속성은 필수로 지정할 수 없습니다.')
        result.update(formula_options(plain, {f['key'] for f in fields(actor.organization, key)} | {code}, code))
    if existing and data['type'] == 'decimal':
        from .models import MetaAttribute
        shape = (result.get('precision', 18), result.get('scale', 2))
        applied = MetaAttribute.objects.filter(organization=actor.organization, object__key=key, key=code, applied=True).first()
        if applied and (applied.options.get('precision', 18), applied.options.get('scale', 2)) != shape:
            s.fail('IMMUTABLE_TYPE', '구성 적용으로 컬럼이 만들어진 고정소수 속성의 정밀도·소수 자리는 바꿀 수 없습니다.')
    if domain is not None:
        if data['type'] != 'text': s.fail('INVALID_DOMAIN', '공통코드 도메인은 문자 속성에만 연결합니다.')
        group = CommonCodeGroup.objects.filter(organization=actor.organization, id=s.identifier(domain), active=True).first()
        if not group: s.fail('INVALID_DOMAIN', '현재 조직의 사용 중인 공통코드 그룹을 선택하십시오.')
        result['code_group_id'] = str(group.id)
        if 'default' in result and not group.items.filter(code=result['default'], active=True).exists():
            s.fail('INVALID_DOMAIN', '기본값은 도메인의 사용 중인 코드여야 합니다.')
    if bound is not None:
        if domain is not None: s.fail('INVALID_DOMAIN', '공통코드와 숫자·테이블 도메인을 함께 연결할 수 없습니다.')
        from .domains import check_binding
        siblings = {a.key for a in attributes(actor.organization, key)}
        result['domain'] = check_binding(actor, key, code, data['type'], bound, siblings, result.get('default'))
    position = data.get('position', 0)
    if type(position) is not int or not 0 <= position <= 9999: s.fail('INVALID_ATTRIBUTE', '표시 순서는 0~9999입니다.')
    return code, result, position



def domain_options(attribute_options, organization, person=None):
    if attribute_options.get('domain'):
        from .domains import options
        return options(person, attribute_options)
    group_id = attribute_options.get('code_group_id')
    if not group_id: return None
    return list(CommonCodeItem.objects.filter(organization=organization, group_id=group_id, active=True).values('code', 'label'))


def validate_value(organization, field, value, actor=None):
    """One extension value against its attribute definition. None clears a non-required value."""
    from .data_types import scalar
    if value is None:
        if field['required']: s.fail('REQUIRED_FIELD', field['label'] + ' 항목을 입력하십시오.')
        return None
    if field['type'] == 'person':
        try: ok = Person.objects.filter(organization=organization, id=uuid.UUID(str(value)), active=True, user__is_active=True).exists()
        except (ValueError, TypeError): ok = False
        if not ok: s.fail('INVALID_ASSIGNEE', field['label'] + ': 현재 조직의 활성 사용자를 지정하십시오.')
        return str(uuid.UUID(str(value)))
    result = scalar(dict(field, **({'max_length': 2000} if field['type'] == 'text' and 'max_length' not in field else {})), value)
    if field.get('code_group_id') and not CommonCodeItem.objects.filter(organization=organization, group_id=field['code_group_id'], code=result, active=True).exists():
        s.fail('INVALID_DOMAIN', field['label'] + ': 도메인에 등록된 코드만 입력할 수 있습니다.')
    if field.get('domain'):
        from .domains import check
        if actor is None: s.fail('INVALID_DOMAIN', field['label'] + ': 도메인 값은 입력한 사람 기준으로 검증합니다.')
        check(actor, field, result)
    return result


def _crossover(actor, definitions, updates, merged):
    """Copy CROSSOVER values of TABLE domains into other attributes not set by the same request (R4)."""
    from .domains import crossover
    for name in updates:
        field = definitions[name]
        if not field.get('domain') or merged.get(name) in (None, ''): continue
        for target, value in crossover(actor, field, merged[name], set(definitions) - set(updates)).items():
            cleaned = validate_value(actor.organization, dict(definitions[target], required=False), value, actor) if value not in (None, '') else None
            if cleaned is None: merged.pop(target, None)
            else: merged[target] = cleaned


def store(actor, key, obj, updates, expected=None, source='USER', request_id=None):
    """Merge validated extension values. `expected` is the extension row version (0 = none yet)."""
    definitions = {a.key: attribute_field(a) for a in attributes(actor.organization, key)}
    if not isinstance(updates, dict) or set(updates) - set(definitions): s.fail('INVALID_VALUES', '사용 중인 확장 속성만 입력하십시오.')
    if is_custom(key): return _store_record(actor, key, obj, updates, definitions, expected, source, request_id)
    row = ObjectExtension.objects.select_for_update().filter(organization=actor.organization, object_key=key, object_id=obj.id).first()
    current = row.row_version if row else 0
    if expected is not None and expected != current: s.fail('VERSION_CONFLICT', '확장 속성이 변경되었습니다. 다시 확인하십시오.', 409)
    before = dict(row.values) if row else {}
    merged = dict(before)
    for name, value in updates.items():
        cleaned = validate_value(actor.organization, definitions[name], value, actor)
        if cleaned is None: merged.pop(name, None)
        else: merged[name] = cleaned
    _crossover(actor, definitions, updates, merged)
    from .data_types import default_value
    for name, field in definitions.items():
        if name not in merged and not row and ('default' in field or 'default_function' in field): merged[name] = default_value(field, actor)
    from .formulas import apply as apply_formulas
    apply_formulas(definitions, merged, set(updates), values(actor.organization, key, obj), creating=not row, check_required=source == 'USER')
    if source == 'USER':
        context = dict(values(actor.organization, key, obj), **merged)
        flags = screen_flags(actor.organization, key, context)
        missing = [f['label'] for n, f in definitions.items() if n not in merged and ((f['required'] and flags.get(n, (True,))[0]) or (n in flags and flags[n][2]))]
        if missing: s.fail('REQUIRED_FIELD', ', '.join(missing) + ' 항목을 입력하십시오.')
    if not row: row = ObjectExtension(organization=actor.organization, object_key=key, object_id=obj.id, row_version=0, updated_by=actor)
    row.values = merged; row.updated_by = actor; row.row_version += 1; row.save()
    from .physical import write_object
    write_object(actor.organization, key, obj.id, merged)
    from .object_lists import reindex
    reindex(actor.organization, key, obj.id, merged)
    changed = sorted(k for k in set(before) | set(merged) if before.get(k) != merged.get(k))
    s.record(actor, obj, 'OBJECT_ATTRIBUTES_CHANGED', request_id or uuid.uuid4(), before={'fields': changed},
             after={'object_key': key, 'fields': changed, 'source': source, 'version': row.row_version})
    if key == 'INCIDENT' and 'category' in changed:
        from .secret_incidents import classified
        classified(actor, obj, before, merged, request_id or uuid.uuid4())
    return row


def _store_record(actor, key, record, updates, definitions, expected, source, request_id):
    """Custom objects keep their values on the entity record itself (versioned, audited, written through)."""
    from django.utils import timezone
    record = type(record).objects.select_for_update().get(pk=record.pk)
    if expected is not None and expected != record.row_version: s.fail('VERSION_CONFLICT', '데이터가 변경되었습니다. 다시 확인하십시오.', 409)
    before = dict(record.values)
    merged = dict(before)
    for name, value in updates.items():
        field = definitions[name]
        cleaned = validate_value(actor.organization, field, value, actor)
        if cleaned is not None and field['type'] in ('choice', 'code') and not field.get('code_group_id') and cleaned not in (field.get('options') or []):
            s.fail('INVALID_ENTITY_VALUE', f"{field['label']}: 사용 가능한 선택지가 아닙니다.")  # same rule as entity_service.validate_values
        if cleaned is None: merged.pop(name, None)
        else: merged[name] = cleaned
    _crossover(actor, definitions, updates, merged)
    from .formulas import apply as apply_formulas
    apply_formulas(definitions, merged, set(updates), values(actor.organization, key, record), creating=False)
    from .statemachine import check_change
    check_change(actor, key, before, merged, record)
    record.values, record.updated_by, record.updated_at, record.row_version = merged, actor, timezone.now(), record.row_version + 1
    record.save(update_fields=['values', 'updated_by', 'updated_at', 'row_version'])
    from .physical import update_entity
    update_entity(record)
    changed = sorted(k for k in set(before) | set(merged) if before.get(k) != merged.get(k))
    s.record(actor, record, 'OBJECT_ATTRIBUTES_CHANGED', request_id or uuid.uuid4(), before={'fields': changed},
             after={'object_key': key, 'fields': changed, 'source': source, 'version': record.row_version})
    from .stages import follow
    follow(actor, key, record.id)
    return record


# ---- workflow on any object ----

def active_run(organization, key, obj_id):
    return ProcessRun.objects.filter(organization=organization, object_key=key, object_id=obj_id, status__in=['ACTIVE', 'BLOCKED']).first()


def start_workflow(actor, key, obj, binding, starter=None, graph=None, given=None):
    """`starter` is the person the run counts as started by when somebody else puts the record under a workflow;
    `graph` is the compiled version when the caller starts many runs of it; `given` are the answers of the request form."""
    from . import process_engine as engine
    version = binding.version if graph else engine.version(actor, binding.version_id, 'WORKFLOW', True)
    if active_run(actor.organization, key, obj.id): s.fail('RUN_EXISTS', '이 객체에 진행 중인 워크플로우가 있습니다.', 409)
    graph = graph or engine.compile_graph(actor, version)
    source = {**(given or {}), **values(actor.organization, key, obj)}
    declared = {f['key']: f for f in graph.get('fields', [])}
    initial = {k: v for k, v in source.items() if k in declared and v not in (None, '')}
    title = (spec(key)['label'] + ' · ' + str(source.get('number') or source.get('asset_no') or source.get('ci_no') or source.get('code') or source.get('title') or obj.id))[:300]
    run = ProcessRun.objects.create(organization=actor.organization, version=version, started_by=starter or actor, title=title,
                                    data=engine.values_validate(graph.get('fields', []), initial, actor=actor, apply_defaults=True),
                                    graph=graph, object_key=key, object_id=obj.id)
    engine.event(actor, run, 'STARTED', details={'version': str(version.id), 'digest': version.digest, 'object_key': key, 'object_id': str(obj.id)})
    from .stages import begin
    engine.advance(actor, run, [(begin(run, obj), [])])
    return run


def flow_version(actor, key, obj):
    """Workflow chosen for this very record: by its service in the catalog, or by its type (유형별 프로세스, ADR-019). It wins
    over the object-wide binding."""
    from .change_work import workflow_for
    own = spec(key, actor.organization).get('flow')
    chosen = own(obj) if own else None
    if chosen: return chosen
    variant = workflow_for(actor, key, obj)
    return variant.workflow_id if variant else None


def created(actor, key, obj, given=None):
    """Creation hook from business commands. A misconfigured workflow never blocks the business record."""
    binding = ObjectProcessBinding.objects.filter(organization=actor.organization, object_key=key, active=True, auto_start=True).first()
    chosen = flow_version(actor, key, obj)
    if chosen:
        from types import SimpleNamespace
        binding = SimpleNamespace(version_id=chosen)
    if not binding: return None
    try:
        with transaction.atomic():
            return start_workflow(actor, key, obj, binding, given=given)
    except s.BusinessError as exc:
        s.record(actor, obj, 'OBJECT_WORKFLOW_START_FAILED', uuid.uuid4(), after={'object_key': key, 'code': exc.code, 'message': exc.message})
        return None


def write_from_workflow(actor, run, attribute, value):
    if not run.object_key or not run.object_id: s.fail('OBJECT_REQUIRED', '업무 객체에 연결된 실행에서만 객체 속성을 갱신할 수 있습니다.', 409)
    obj = system_get(run.organization, run.object_key, run.object_id)
    store(actor, run.object_key, obj, {attribute: value}, source='WORKFLOW')


# ---- commands ----

def authorize(actor, operation, target):
    from .permissions import require
    if operation in ('obj_attribute', 'obj_relation', 'obj_import') and is_custom(target):
        s.fail('UNSUPPORTED_FOR_CUSTOM', '사용자 객체의 속성·관계·가져오기는 엔티티 관리에서 정의합니다.', 409)
    if operation in ('obj_attribute', 'obj_screen', 'obj_signature', 'obj_restriction', 'obj_list', 'obj_relation'):
        require(actor, 'config.manage'); spec(target, actor.organization)
    elif operation == 'obj_import':
        # Bulk change: configuration permission, then every row still goes through the object's write permission.
        require(actor, 'config.manage'); spec(target, actor.organization)
    elif operation in ('obj_workflow', 'obj_adopt'):
        require(actor, 'workflow.manage'); spec(target, actor.organization)
    elif operation in ('obj_values', 'obj_start', 'obj_action', 'obj_transition'):
        from .object_security import require_signature
        key, ident = parse_target(target)
        obj = visible(actor, key, ident)
        if not can_write(actor, key, obj): s.fail('FORBIDDEN', '이 업무 객체를 변경할 권한이 없습니다.', 403)
        if operation == 'obj_start': require(actor, 'workflow.use'); require_signature(actor, key, 'START_WORKFLOW', obj)
        if operation == 'obj_values': require_signature(actor, key, 'EDIT_ATTRIBUTES', obj)
    else:
        s.fail('INVALID_OPERATION', '지원하지 않는 객체 구성 작업입니다.')


def _binding_version(row, data):
    expected = data.get('expected_version')
    if type(expected) is not int or expected != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '연결 설정이 변경되었습니다. 다시 확인하십시오.', 409)


def validate_screen(actor, key, version):
    available = {f['key']: f for f in fields(actor.organization, key)}
    for field in version.graph['fields']:
        target = available.get(field['key'])
        if not target or target['type'] != field['type']:
            s.fail('SCREEN_FIELD_MISMATCH', f"화면 항목 {field['key']}은(는) 같은 자료형의 객체 속성이어야 합니다.")


def mutate(actor, operation, data, request_id, target):
    from . import process_engine as engine
    if not isinstance(data, dict): s.fail('INVALID_INPUT', '입력값을 확인하십시오.')
    if operation == 'obj_signature':
        from .object_security import save_signature
        return save_signature(actor, target, data, request_id)
    if operation == 'obj_restriction':
        from .object_security import save_restriction
        return save_restriction(actor, target, data, request_id)
    if operation == 'obj_list':
        from .object_lists import save_list
        return save_list(actor, target, data, request_id)
    if operation == 'obj_relation':
        from .object_lists import save_relationship
        return save_relationship(actor, target, data, request_id)
    if operation == 'obj_import':
        from .object_inbound import import_csv
        return import_csv(actor, target, data, request_id)
    if operation == 'obj_attribute':
        key = target
        code = data.get('key') if isinstance(data, dict) else None
        existing = ObjectAttribute.objects.select_for_update().filter(organization=actor.organization, object_key=key, key=code).first() if isinstance(code, str) else None
        expected = data.get('expected_version') if isinstance(data, dict) else None
        s.current(expected, existing, '속성 정의가 변경되었습니다. 다시 확인하십시오.')
        code, options, position = validate_attribute(actor, key, data, existing)
        reason = s.text(data, 'reason', 500)
        before = dict(label=existing.label, required=existing.required, active=existing.active, options=existing.options) if existing else {}
        row = existing or ObjectAttribute(organization=actor.organization, object_key=key, key=code, type=data['type'], row_version=0, updated_by=actor)
        row.label = s.text(data, 'label', 100); row.required = data['required']; row.active = data['active']; row.options = options
        row.position = position; row.updated_by = actor; row.row_version += 1; row.save()
        s.record(actor, row, 'OBJECT_ATTRIBUTE_SAVED', request_id, before=before,
                 after=dict(object_key=key, key=code, type=row.type, required=row.required, active=row.active, options=options, reason=reason))
        return {'id': str(row.id), 'version': row.row_version}, 200
    if operation == 'obj_screen':
        s.check_fields(data, ['version_id', 'expected_version', 'reason'], ['version_id', 'expected_version', 'reason'])
        row = ObjectScreen.objects.select_for_update().filter(organization=actor.organization, object_key=target).first()
        _binding_version(row, data); reason = s.text(data, 'reason', 500)
        if data['version_id'] is None:
            if row: row.delete()
            s.record(actor, actor, 'OBJECT_SCREEN_UNBOUND', request_id, after={'object_key': target, 'reason': reason})
            return {'id': None, 'version': 0}, 200
        version = engine.version(actor, data['version_id'], 'SCREEN', True)
        validate_screen(actor, target, version)
        row = row or ObjectScreen(organization=actor.organization, object_key=target, row_version=0, updated_by=actor, version=version)
        row.version = version; row.updated_by = actor; row.reason = reason; row.row_version += 1; row.save()
        s.record(actor, row, 'OBJECT_SCREEN_BOUND', request_id, after={'object_key': target, 'version_id': str(version.id), 'reason': reason})
        return {'id': str(row.id), 'version': row.row_version}, 200
    if operation == 'obj_adopt':
        from .stages import switch
        return switch(actor, target, data, request_id)
    if operation == 'obj_workflow':
        s.check_fields(data, ['version_id', 'auto_start', 'active', 'expected_version', 'reason'], ['version_id', 'auto_start', 'active', 'expected_version', 'reason'])
        row = ObjectProcessBinding.objects.select_for_update().filter(organization=actor.organization, object_key=target).first()
        _binding_version(row, data); reason = s.text(data, 'reason', 500)
        if type(data['auto_start']) is not bool or type(data['active']) is not bool: s.fail('INVALID_BINDING', '자동 시작·사용 여부를 확인하십시오.')
        version = engine.version(actor, data['version_id'], 'WORKFLOW', True)
        if version.graph.get('object_key') != target: s.fail('OBJECT_MISMATCH', '워크플로우 정의의 대상 객체가 일치해야 합니다.')
        row = row or ObjectProcessBinding(organization=actor.organization, object_key=target, row_version=0, updated_by=actor, version=version)
        row.version = version; row.auto_start = data['auto_start']; row.active = data['active']; row.updated_by = actor; row.reason = reason
        row.row_version += 1; row.save()
        s.record(actor, row, 'OBJECT_WORKFLOW_BOUND', request_id, after={'object_key': target, 'version_id': str(version.id), 'auto_start': row.auto_start, 'active': row.active, 'reason': reason})
        return {'id': str(row.id), 'version': row.row_version}, 200
    key, ident = parse_target(target)
    obj = visible(actor, key, ident)
    if operation == 'obj_values':
        s.check_fields(data, ['values', 'expected_version'], ['values', 'expected_version'])
        if type(data['expected_version']) is not int or data['expected_version'] < 0: s.fail('INVALID_VERSION', 'expected_version은 0 이상의 정수입니다.')
        updates = data['values']
        if not isinstance(updates, dict): s.fail('INVALID_VALUES', '입력 값을 확인하십시오.')
        writable = writable_keys(actor, key, obj)
        if set(updates) - writable: s.fail('READ_ONLY_FIELD', '화면에서 입력할 수 없는 항목이 포함되어 있습니다.', 403)
        row = store(actor, key, obj, updates, data['expected_version'], request_id=request_id)
        return {'id': str(obj.id), 'version': row.row_version, 'values': row.values}, 200
    if operation == 'obj_action':
        return invoke_action(actor, key, obj, data, request_id)
    if operation == 'obj_transition':
        s.check_fields(data, ['action'], ['action'])
        if not isinstance(data['action'], str): s.fail('INVALID_ACTION', '전이를 선택하십시오.')
        from .statemachine import run
        return run(actor, key, obj, data['action'], request_id), 200
    if operation == 'obj_start':
        s.check_fields(data, ['reason'], [])
        binding = ObjectProcessBinding.objects.filter(organization=actor.organization, object_key=key, active=True).first()
        if not binding: s.fail('BINDING_REQUIRED', '이 객체에 연결된 워크플로우가 없습니다.', 409)
        run = start_workflow(actor, key, obj, binding)
        return {'id': str(run.id), 'version': run.row_version}, 201
    s.fail('INVALID_OPERATION', '지원하지 않는 객체 작업입니다.')


# ---- screen rendering (Application Designer on fixed objects) ----

def screen_for(organization, key):
    row = ObjectScreen.objects.filter(organization=organization, object_key=key).select_related('version').first()
    return row.version.graph if row else None


def screen_flags(organization, key, data):
    """Conditional UI of the bound screen under `data`: key -> (visible, read_only, required)."""
    from .conditions import visible_flags
    screen = screen_for(organization, key)
    if not screen: return {}
    return {f['key']: visible_flags(f, data, screen['fields']) for f in screen['fields']}


def writable_keys(actor, key, obj, current=None):
    from .object_security import restricted_attributes
    current = current if current is not None else values(actor.organization, key, obj)
    hidden, locked = restricted_attributes(actor, key, obj, current)
    screen = screen_for(actor.organization, key)
    if key in STAGED:
        from .stage_fields import locked as stage_locked
        locked = set(locked) | stage_locked(key, obj)
    extension_keys = {a.key for a in attributes(actor.organization, key)} - hidden - locked
    if not screen: return extension_keys
    flags = screen_flags(actor.organization, key, current)
    keys = {f['key'] for f in screen['fields'] if flags[f['key']][0] and not flags[f['key']][1]} & extension_keys
    return keys - set(screen.get('read_only', []))


def panel(actor, key, obj):
    """Template context for the extension panel. Returns None when nothing is configured."""
    from .screen_layout import visible_groups
    screen = screen_for(actor.organization, key)
    all_fields = {f['key']: f for f in fields(actor.organization, key)}
    if screen: chosen = [all_fields[f['key']] for f in screen['fields'] if f['key'] in all_fields]
    else: chosen = [f for f in all_fields.values() if not f.get('base')]
    binding = ObjectProcessBinding.objects.filter(organization=actor.organization, object_key=key, active=True).select_related('version__definition').first()
    from .object_security import row_hidden, signature_allows
    current = values(actor.organization, key, obj)
    if row_hidden(actor, key, obj, current): s.fail('NOT_FOUND', '업무 객체를 찾을 수 없습니다.', 404)
    actions = invocable_actions(actor, key, obj, current)
    editable = can_write(actor, key, obj)
    from .statemachine import available
    transitions = available(actor, key, obj, current) if is_custom(key) and editable else []
    if not chosen and not binding and not actions and not transitions: return None
    writable = writable_keys(actor, key, obj, current) if editable else set()
    flags = screen_flags(actor.organization, key, current)
    from .lookups import person_field
    items = []
    hidden = hidden_keys(actor, key, obj, current)
    for field in chosen:
        visible, _, required = flags.get(field['key'], (True, False, field.get('required', False)))
        if not visible or field['key'] in hidden: continue
        item = dict(field, value=current.get(field['key'], ''), read_only=field['key'] not in writable or bool(field.get('formula')), required=required)
        if item['value'] is None: item['value'] = ''
        if field['type'] == 'person':
            item.update(person_field(actor, item['value']))
        domain = domain_options(field, actor.organization, actor)
        if domain is not None: item['choices'] = domain
        items.append(item)
    row = extension(actor.organization, key, obj.id)
    runs = ProcessRun.objects.filter(organization=actor.organization, object_key=key, object_id=obj.id).order_by('-created_at')[:10]
    return dict(object_key=key, object_id=str(obj.id), fields=items, groups=visible_groups(screen, items) if screen else [],
                version=row.row_version if row else 0, can_write=bool(writable) and signature_allows(actor, key, 'EDIT_ATTRIBUTES', obj, current), binding=binding,
                can_start=bool(binding) and editable and not active_run(actor.organization, key, obj.id) and signature_allows(actor, key, 'START_WORKFLOW', obj, current),
                runs=runs, actions=actions, transitions=transitions)


def invoke_action(actor, key, obj, data, request_id):
    """Run an invocable action from the detail panel with the values entered in its dialog."""
    from .models import ActionDefinition
    from .object_security import require_signature
    from . import process_engine as engine
    from .automation import execute
    s.check_fields(data, ['code', 'values'], ['code'])
    action = ActionDefinition.objects.filter(organization=actor.organization, object_key=key, code=data['code'], invocable=True, active=True).first()
    if not action: s.fail('NOT_FOUND', '실행할 수 있는 액션을 찾을 수 없습니다.', 404)
    require_signature(actor, key, 'ACTION:' + action.code, obj)
    raw = data.get('values', {})
    if not isinstance(raw, dict): s.fail('INVALID_VALUES', '대화상자 입력을 확인하십시오.')
    raw = {k: v for k, v in raw.items() if v is not None}  # blank dialog inputs arrive as null
    entered = engine.values_validate(action.dialog, raw, actor=actor) if action.dialog else {}
    if not action.dialog and raw: s.fail('INVALID_VALUES', '이 액션은 입력을 받지 않습니다.')
    execute(actor, action, key, obj, source='USER', dialog=entered, request_id=request_id)
    s.record(actor, obj, 'OBJECT_ACTION_INVOKED', request_id, after={'object_key': key, 'action': action.code, 'fields': sorted(entered)})
    return {'id': str(obj.id), 'action': action.code}, 200


def invocable_actions(actor, key, obj, current=None):
    """Invocable actions this person may run here (signature options applied), with their dialog fields."""
    from .models import ActionDefinition
    from .lookups import person_field
    from .object_security import signature_allows
    rows = list(ActionDefinition.objects.filter(organization=actor.organization, object_key=key, invocable=True, active=True).order_by('name'))
    if not rows or not can_write(actor, key, obj): return []
    current = current if current is not None else values(actor.organization, key, obj)
    result = []
    for action in rows:
        if not signature_allows(actor, key, 'ACTION:' + action.code, obj, current): continue
        if action.kind == 'CHANGE_STATUS' and not signature_allows(actor, key, 'STATUS:' + action.params['action'], obj, current): continue
        dialog = []
        for field in action.dialog:
            item = dict(field, value=field.get('default', ''), read_only=False)
            if field['type'] == 'person':
                item.update(person_field(actor, item['value']))
            dialog.append(item)
        result.append(dict(code=action.code, name=action.name, kind=action.kind, dialog=dialog))
    return result
