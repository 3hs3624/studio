"""Asset lifecycle completion (roadmap phase E, ADR-009): stock counts, supplier returns, contract
renewal and expiry notices, and cost views.

Commands are dispatched from ``procurement`` (``stock_count_*``, ``buy_return``, ``buy_contract_renew``)
so they share its role checks, idempotency and audit path.
"""
from collections import defaultdict
from datetime import timedelta
from decimal import Decimal

from django.db.models import Sum
from django.utils import timezone

from . import numbers, services as s, tenancy
from .models import (Asset, AssetContractLink, Contract, ContractRenewal, GoodsReceipt, Notification, Person, PurchaseOrder,
                     StockAsset, StockBalance, StockCount, StockCountLine, StockItem, Stockroom, SupplierReturn)

EXPIRY_THRESHOLDS = (30, 7, 0)  # days before ends_on; 0 = on the end date [기본값]
SPENT = ['ORDERED', 'PART_RECEIVED', 'RECEIVED']


def _p():
    from . import procurement
    return procurement


# ---------------------------------------------------------------- stock counts (INV-02)

def count_query(p):
    if not _p().stock_manager(p): return StockCount.objects.none()
    return StockCount.objects.filter(organization=p.organization).select_related('stockroom', 'opened_by', 'posted_by')


def get_count(p, ident, lock=False):
    query = count_query(p)
    if lock: query = query.select_for_update(of=('self',))
    obj = query.filter(id=s.identifier(ident) if isinstance(ident, str) else ident).first()
    if not obj: s.fail('NOT_FOUND', '재고 실사를 찾을 수 없습니다.', 404)
    return obj


def count_data(c, detail=False):
    data = {'id': str(c.id), 'number': c.number, 'status': c.status, 'stockroom': {'id': str(c.stockroom_id), 'name': c.stockroom.name},
            'opened_by': c.opened_by.display_name, 'posted_by': c.posted_by.display_name if c.posted_by_id else None,
            'posted_at': c.posted_at.isoformat() if c.posted_at else None, 'reason': c.reason, 'version': c.row_version,
            'created_at': c.created_at.isoformat()}
    if detail:
        lines = list(c.lines.select_related('item', 'counted_by').order_by('item__code'))
        data['lines'] = [{'id': str(l.id), 'item': {'id': str(l.item_id), 'code': l.item.code, 'name': l.item.name},
                          'book_quantity': l.book_quantity, 'counted_quantity': l.counted_quantity,
                          'variance': None if l.counted_quantity is None else l.counted_quantity - l.book_quantity,
                          'counted_by': l.counted_by.display_name if l.counted_by_id else None} for l in lines]
        data['counted'] = sum(1 for l in lines if l.counted_quantity is not None)
        data['variance_lines'] = sum(1 for l in lines if l.counted_quantity is not None and l.counted_quantity != l.book_quantity)
    return data


def open_count(p, data, request_id):
    s.check_fields(data, ['stockroom_id', 'reason'], ['stockroom_id', 'reason'])
    room = _p().get(Stockroom, p, data['stockroom_id'])
    if StockCount.objects.filter(stockroom=room, status='OPEN').exists(): s.fail('COUNT_IN_PROGRESS', '이 창고에 진행 중인 실사가 있습니다.', 409)
    c = StockCount.objects.create(organization=p.organization, stockroom=room, number=numbers.new(p.organization, 'CNT'),
                                  opened_by=p, reason=s.text(data, 'reason'))
    balances = {b.item_id: b for b in StockBalance.objects.filter(organization=p.organization, stockroom=room)}
    for item in StockItem.objects.filter(organization=p.organization, tracking='BULK').order_by('code'):
        b = balances.get(item.id)
        StockCountLine.objects.create(organization=p.organization, count=c, item=item, book_quantity=b.quantity if b else 0,
                                      balance_version=b.row_version if b else 0)
    s.record(p, c, 'STOCK_COUNT_OPENED', request_id, after={'stockroom': room.code, 'lines': c.lines.count()})
    return count_data(c, True), 201


def record_count(p, data, request_id, target):
    s.check_fields(data, ['values', 'expected_version'], ['values', 'expected_version'])
    c = get_count(p, target, lock=True); s.version(c, data)
    if c.status != 'OPEN': s.fail('INVALID_STATE', '진행 중인 실사만 입력할 수 있습니다.', 409)
    counts = data['values']
    if not isinstance(counts, dict) or not 1 <= len(counts) <= 1000: s.fail('INVALID_COUNT', '품목 ID별 실사 수량을 입력하십시오.')
    lines = {str(l.item_id): l for l in c.lines.all()}
    for item_id, value in counts.items():
        if item_id not in lines: s.fail('INVALID_COUNT', '실사 대상이 아닌 품목입니다.')
        if value is not None and (type(value) is not int or not 0 <= value <= 1_000_000_000): s.fail('INVALID_COUNT', '실사 수량은 0 이상의 정수입니다.')
        line = lines[item_id]; line.counted_quantity = value; line.counted_by = p if value is not None else None
        line.save(update_fields=['counted_quantity', 'counted_by'])
    s.bump(c)
    s.record(p, c, 'STOCK_COUNT_RECORDED', request_id, after={'items': len(counts)})
    return count_data(c, True), 200


def post_count(p, data, request_id, target):
    """Post variances as ADJUST_IN / ADJUST_OUT movements. Lines whose balance moved since opening block posting."""
    s.check_fields(data, ['action', 'reason', 'expected_version'], ['action', 'reason', 'expected_version'])
    c = get_count(p, target, lock=True); s.version(c, data)
    if c.status != 'OPEN': s.fail('INVALID_STATE', '진행 중인 실사만 처리할 수 있습니다.', 409)
    reason = s.text(data, 'reason')
    if data['action'] == 'CANCEL':
        c.status = 'CANCELLED'; s.bump(c)
        s.record(p, c, 'STOCK_COUNT_CANCELLED', request_id, after={'reason': reason})
        return count_data(c, True), 200
    if data['action'] != 'POST': s.fail('INVALID_ACTION', 'POST 또는 CANCEL을 선택하십시오.')
    lines = list(c.lines.select_related('item'))
    if any(l.counted_quantity is None for l in lines): s.fail('COUNT_INCOMPLETE', '모든 품목의 실사 수량을 입력한 뒤 반영하십시오.', 409)
    balances = {b.item_id: b for b in StockBalance.objects.select_for_update().filter(organization=p.organization, stockroom=c.stockroom)}
    moved = [l.item.code for l in lines if (balances[l.item_id].row_version if l.item_id in balances else 0) != l.balance_version]
    if moved: s.fail('STOCK_MOVED_DURING_COUNT', '실사 중 재고가 움직인 품목이 있습니다. 실사를 취소하고 다시 여십시오: ' + ', '.join(moved[:20]), 409)
    adjusted = 0
    for line in lines:
        delta = line.counted_quantity - line.book_quantity
        if not delta: continue
        _p().change_balance(p, c.stockroom, line.item, delta)
        kind = 'ADJUST_IN' if delta > 0 else 'ADJUST_OUT'
        line.movement = _p().movement(p, line.item, kind, abs(delta), f'실사 {c.number}: {reason}',
                                      source=c.stockroom if delta < 0 else None, target=c.stockroom if delta > 0 else None)
        line.save(update_fields=['movement']); adjusted += 1
    c.status = 'POSTED'; c.posted_by = p; c.posted_at = timezone.now(); s.bump(c)
    s.record(p, c, 'STOCK_COUNT_POSTED', request_id, after={'adjusted_items': adjusted, 'reason': reason})
    return count_data(c, True), 200


# ---------------------------------------------------------------- supplier returns (PRC-02)

def returned_quantity(order):
    return SupplierReturn.objects.filter(order=order).aggregate(total=Sum('quantity'))['total'] or 0


def supplier_return(p, data, request_id, target):
    """Send received goods back. The order's net received quantity drops, so a replacement can be received."""
    pr = _p()
    s.check_fields(data, ['stockroom_id', 'reference', 'quantity', 'asset_ids', 'reason', 'expected_version'],
                   ['stockroom_id', 'reference', 'quantity', 'reason', 'expected_version'])
    order = pr.get_order(p, target); s.version(order, data)
    if order.status not in ('PART_RECEIVED', 'RECEIVED'): s.fail('INVALID_STATE', '입고된 발주만 반품할 수 있습니다.', 409)
    qty = pr.quantity(data['quantity']); item = order.requisition.item
    if qty > order.received_quantity: s.fail('OVER_RETURN', '입고 수량을 초과해 반품할 수 없습니다.', 409)
    room = pr.get(Stockroom, p, data['stockroom_id']); reason = s.text(data, 'reason'); reference = s.text(data, 'reference', 80)
    if SupplierReturn.objects.filter(order=order, reference=reference).exists(): s.fail('DUPLICATE_REFERENCE', '같은 반품 번호가 있습니다.', 409)
    ids = []
    if item.tracking == 'SERIALIZED':
        pr.require(p, 'ASSET_MANAGER')
        raw = data.get('asset_ids')
        if not isinstance(raw, list) or len(raw) != qty: s.fail('INVALID_ASSETS', '반품할 개별 자산을 수량만큼 지정하십시오.')
        ids = [s.identifier(x) for x in raw]
        if len(set(ids)) != len(ids): s.fail('INVALID_ASSETS', '자산을 중복 없이 지정하십시오.')
        rows = list(StockAsset.objects.filter(organization=p.organization, asset_id__in=ids, item=item, stockroom=room, receipt__order=order).select_related('asset'))
        if len(rows) != qty: s.fail('INVALID_ASSETS', '이 발주로 입고되어 해당 창고에 보관 중인 자산만 반품할 수 있습니다.')
        from .assets import snapshot, log
        for row in rows:
            a = row.asset
            if a.status != 'STOCK' or a.custodian_id: s.fail('INVALID_ASSETS', '보관 중인 자산만 반품할 수 있습니다.', 409)
            before = snapshot(a); a.status = 'RETIRED'; s.bump(a); row.stockroom = None; row.save()
            log(p, a, 'RETIRE', f'공급업체 반품 {reference}: {reason}', request_id, before)
    elif data.get('asset_ids'): s.fail('INVALID_ASSETS', '수량 품목에는 개별 자산을 지정하지 마십시오.')
    pr.change_balance(p, room, item, -qty)
    move = pr.movement(p, item, 'VENDOR_RET', qty, f'공급업체 반품 {reference}: {reason}', source=room, asset_ids=[str(x) for x in ids])
    ret = SupplierReturn.objects.create(organization=p.organization, order=order, stockroom=room, reference=reference, quantity=qty,
                                        asset_ids=[str(x) for x in ids], returned_by=p, movement=move, reason=reason)
    order.received_quantity -= qty
    order.status = 'PART_RECEIVED' if order.received_quantity < order.quantity else 'RECEIVED'
    if order.received_quantity == 0: order.status = 'ORDERED'
    s.bump(order)
    s.record(p, ret, 'SUPPLIER_RETURNED', request_id, after={'order': order.number, 'quantity': qty, 'reference': reference})
    return {'id': str(ret.id), 'order': pr.order_data(order, p), 'quantity': qty, 'reference': reference, 'asset_ids': ret.asset_ids}, 201


# ---------------------------------------------------------------- contracts (CTR-01)

def contract_state(contract, today=None):
    today = today or timezone.localdate()
    if _has_renewal(contract): return 'RENEWED'
    if contract.ends_on < today: return 'EXPIRED'
    if contract.starts_on > today: return 'PLANNED'
    if (contract.ends_on - today).days <= EXPIRY_THRESHOLDS[0]: return 'EXPIRING'
    return 'ACTIVE'


def _has_renewal(contract):
    try: return contract.renewal is not None
    except ContractRenewal.DoesNotExist: return False


def renew_contract(p, data, request_id, target):
    """Create the successor contract (contracts are immutable) and carry asset links over."""
    pr = _p()
    s.check_fields(data, ['code', 'name', 'starts_on', 'ends_on', 'amount', 'notes', 'reason'], ['code', 'ends_on', 'amount', 'reason'])
    previous = pr.get(Contract, p, target)
    if _has_renewal(previous): s.fail('ALREADY_RENEWED', '이미 갱신한 계약입니다.', 409)
    code = s.text(data, 'code', 80)
    if Contract.objects.filter(organization=p.organization, code=code).exists(): s.fail('DUPLICATE_CODE', '같은 계약 코드가 있습니다.', 409)
    starts = pr.day(data['starts_on']) if data.get('starts_on') else previous.ends_on + timedelta(days=1)
    ends = pr.day(data['ends_on'])
    if ends < starts: s.fail('INVALID_DATE', '종료일은 시작일 이후여야 합니다.')
    if starts <= previous.starts_on: s.fail('INVALID_DATE', '갱신 계약은 기존 계약 시작일 이후에 시작해야 합니다.')
    contract = Contract.objects.create(organization=p.organization, tenant_id=previous.tenant_id, supplier=previous.supplier, code=code,
                                       name=s.text(data, 'name', 200, False) or previous.name, starts_on=starts, ends_on=ends,
                                       currency=previous.currency, amount=pr.money(data['amount'], previous.currency),
                                       notes=s.text(data, 'notes', 5000, False))
    reason = s.text(data, 'reason')
    ContractRenewal.objects.create(organization=p.organization, previous=previous, contract=contract, actor=p, reason=reason)
    carried = 0
    for asset_id in AssetContractLink.objects.filter(contract=previous).values_list('asset_id', flat=True).distinct():
        if not Asset.objects.filter(id=asset_id, status='RETIRED').exists():
            AssetContractLink.objects.create(organization=p.organization, asset_id=asset_id, contract=contract, actor=p, reason=f'계약 갱신 {previous.code} → {code}')
            carried += 1
    s.record(p, contract, 'CONTRACT_RENEWED', request_id, after={'previous': previous.code, 'code': code, 'ends_on': ends.isoformat(), 'assets': carried, 'reason': reason})
    return pr.master_data(contract, p), 201


def expiry_notices(today=None):
    """Worker job: notify procurement managers 30/7/0 days before a contract ends, once per contract,
    end date and threshold. Renewed contracts are skipped."""
    from .permissions import people_with
    today = today or timezone.localdate()
    created = 0
    horizon = today + timedelta(days=EXPIRY_THRESHOLDS[0])
    for contract in Contract.objects.filter(ends_on__gte=today, ends_on__lte=horizon).select_related('supplier', 'organization'):
        if _has_renewal(contract) or not contract.organization.active: continue
        left = (contract.ends_on - today).days
        threshold = min(t for t in EXPIRY_THRESHOLDS if t >= left)
        key = f'{contract.id.hex[:16]}:{contract.ends_on:%Y%m%d}:{threshold}'
        subject = f'계약 만료 {"오늘" if left == 0 else f"{left}일 전"} · {contract.code}'
        body = f'{contract.name} ({contract.supplier.name}) 계약이 {contract.ends_on.isoformat()}에 끝납니다. 갱신 또는 종료를 결정하십시오.'
        for person in tenancy.handlers(people_with(contract.organization, 'procurement.manage'), contract):
            _, made = Notification.objects.get_or_create(organization=contract.organization, recipient=person, kind='CONTRACT_EXPIRY', dispatch_key=key,
                                                         defaults=dict(subject=subject[:200], body=body, link='/contracts', object_key='CONTRACT', object_id=contract.id))
            created += int(made)
    return created


# ---------------------------------------------------------------- costs (FIN-01)

def _avg_costs(org):
    """Weighted average unit cost per (item, currency) from goods receipts net of supplier returns."""
    totals = defaultdict(lambda: [0, Decimal(0)])
    for r in GoodsReceipt.objects.filter(organization=org).select_related('order__requisition'):
        key = (r.order.requisition.item_id, r.order.currency)
        totals[key][0] += r.quantity; totals[key][1] += r.order.unit_price * r.quantity
    for r in SupplierReturn.objects.filter(organization=org).select_related('order__requisition'):
        key = (r.order.requisition.item_id, r.order.currency)
        totals[key][0] -= r.quantity; totals[key][1] -= r.order.unit_price * r.quantity
    return {k: (v[1] / v[0]).quantize(Decimal('.01')) for k, v in totals.items() if v[0] > 0}


def _m(value):
    return str(Decimal(value).quantize(Decimal('.01')))


def costs(p):
    pr = _p()
    if not pr.buyer(p): s.fail('FORBIDDEN', '비용 현황은 구매 관리자만 볼 수 있습니다.', 403)
    org = p.organization
    orders = PurchaseOrder.objects.filter(organization=org, status__in=SPENT).select_related('supplier')
    returns = defaultdict(Decimal)
    for r in SupplierReturn.objects.filter(organization=org).select_related('order'):
        returns[r.order_id] += r.order.unit_price * r.quantity
    by_supplier, by_month = defaultdict(Decimal), defaultdict(Decimal)
    for o in orders:
        by_supplier[(o.supplier.name, o.currency)] += o.total
        by_month[(o.created_at.strftime('%Y-%m'), o.currency)] += o.total
    today = timezone.localdate()
    contracts = []
    for c in Contract.objects.filter(organization=org).select_related('supplier').order_by('ends_on'):
        used = PurchaseOrder.objects.filter(contract=c, status__in=SPENT).aggregate(total=Sum('total'))['total'] or Decimal(0)
        contracts.append({'id': str(c.id), 'code': c.code, 'name': c.name, 'supplier': c.supplier.name, 'currency': c.currency,
                          'amount': _m(c.amount), 'committed': _m(used), 'remaining': _m(c.amount - used),
                          'utilization': round(float(used / c.amount * 100), 1), 'ends_on': c.ends_on.isoformat(),
                          'days_left': (c.ends_on - today).days, 'state': contract_state(c, today)})
    avg = _avg_costs(org)
    inventory = []
    for b in StockBalance.objects.filter(organization=org, quantity__gt=0, item__tracking='BULK').select_related('item', 'stockroom'):
        for (item_id, cur), unit in avg.items():
            if item_id == b.item_id:
                inventory.append({'stockroom': b.stockroom.name, 'item': b.item.name, 'quantity': b.quantity, 'currency': cur,
                                  'unit_cost': _m(unit), 'value': _m(unit * b.quantity)})
    assets = defaultdict(lambda: [0, Decimal(0)])
    for row in StockAsset.objects.filter(organization=org).exclude(asset__status='RETIRED').select_related('receipt__order', 'asset'):
        key = (row.asset.status, row.receipt.order.currency)
        assets[key][0] += 1; assets[key][1] += row.receipt.order.unit_price
    def money_rows(d, label):
        return [{label: k[0], 'currency': k[1], 'amount': _m(v)} for k, v in sorted(d.items())]
    return {'spend_by_supplier': money_rows(by_supplier, 'supplier'), 'spend_by_month': money_rows(by_month, 'month'),
            'returned_value': [{'order_id': str(k), 'amount': _m(v)} for k, v in returns.items()],
            'contracts': contracts, 'inventory': inventory,
            'inventory_total': [{'currency': k, 'amount': _m(v)} for k, v in sorted(_sum_by(inventory).items())],
            'assets': [{'status': k[0], 'currency': k[1], 'count': v[0], 'cost': _m(v[1])} for k, v in sorted(assets.items())]}


def _sum_by(rows):
    totals = defaultdict(Decimal)
    for r in rows: totals[r['currency']] += Decimal(r['value'])
    return totals


def asset_cost(asset):
    row = StockAsset.objects.filter(asset=asset).select_related('receipt__order__supplier').first()
    if not row: return None
    o = row.receipt.order
    return {'order': o.number, 'supplier': o.supplier.name, 'currency': o.currency, 'unit_price': str(o.unit_price),
            'received_at': row.receipt.created_at.isoformat()}
