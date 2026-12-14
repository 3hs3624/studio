"""Software asset management (roadmap phase F, ADR-010): product normalization, entitlements,
assignments and license position.

- Installs arrive from CMDB reconciliation (record ``software: [{name, version}]``) or the API and are
  normalized to products by rules: the discovered name contains the rule pattern (case-insensitive)
  and, when given, the version starts with the rule's version prefix. Lower priority number wins,
  then the longer pattern.
- Position per product = active entitlements (date range) - consumption. DEVICE metric consumes one
  per active CI with an install of the product; USER metric consumes one per active person assignment.
  The result carries its evidence: entitlements, consuming CIs/people and unassigned installs.
"""
from datetime import date

from django.db.models import Q, Sum
from django.utils import timezone

from . import services as s
from .models import (ConfigurationItem, Contract, Entitlement, LicenseAssignment, Person, SoftwareInstall, SoftwareProduct,
                     SoftwareRule, LICENSE_METRICS)

MAX_SOFTWARE_PER_CI = 500
EVIDENCE_LIMIT = 200


def manager(p): return s.has_permission(p, 'license.manage')


def require_manager(p):
    if not manager(p): s.fail('FORBIDDEN', '라이선스 관리자 권한이 필요합니다.', 403)


def _get(model, p, raw, label):
    obj = model.objects.filter(organization=p.organization, id=s.identifier(raw)).first()
    if not obj: s.fail('NOT_FOUND', f'{label}을(를) 찾을 수 없습니다.', 404)
    return obj


# ---------------------------------------------------------------- normalization

def _rules(org):
    rules = list(SoftwareRule.objects.filter(organization=org, active=True, product__active=True).select_related('product'))
    return sorted(rules, key=lambda r: (r.priority, -len(r.pattern)))


def normalize(rules, raw_name, raw_version):
    name, version = raw_name.lower(), (raw_version or '')
    for rule in rules:
        if rule.pattern.lower() in name and version.startswith(rule.version_prefix):
            return rule.product
    return None


def record_installs(org, ci, software, source):
    """Upsert the discovered software of one CI (called from CMDB reconciliation)."""
    if not isinstance(software, list) or len(software) > MAX_SOFTWARE_PER_CI: s.fail('INVALID_RECORD', f'소프트웨어 목록은 CI당 최대 {MAX_SOFTWARE_PER_CI}개입니다.')
    rules, now, count = _rules(org), timezone.now(), 0
    for item in software:
        if not isinstance(item, dict) or not isinstance(item.get('name'), str) or not item['name'].strip() or len(item['name']) > 300:
            s.fail('INVALID_RECORD', '소프트웨어는 {"name", "version"} 형식입니다.')
        version = str(item.get('version') or '')[:80]
        row, _ = SoftwareInstall.objects.get_or_create(organization=org, ci=ci, raw_name=item['name'].strip(), raw_version=version,
                                                       defaults={'source': source, 'last_seen_at': now})
        row.product = normalize(rules, row.raw_name, row.raw_version); row.source = source; row.last_seen_at = now
        row.save(update_fields=['product', 'source', 'last_seen_at']); count += 1
    return count


def renormalize(org):
    rules, changed = _rules(org), 0
    for row in SoftwareInstall.objects.filter(organization=org):
        product = normalize(rules, row.raw_name, row.raw_version)
        if product != row.product:
            row.product = product; row.save(update_fields=['product']); changed += 1
    return changed


# ---------------------------------------------------------------- serializers

def product_data(x):
    return {'id': str(x.id), 'publisher': x.publisher, 'name': x.name, 'version': x.version, 'metric': x.metric, 'active': x.active,
            'version_no': x.row_version, 'label': f'{x.publisher} {x.name}' + (f' {x.version}' if x.version else '')}


def entitlement_data(e):
    return {'id': str(e.id), 'product': str(e.product_id), 'quantity': e.quantity, 'starts_on': e.starts_on.isoformat(),
            'ends_on': e.ends_on.isoformat() if e.ends_on else None, 'contract': e.contract.code if e.contract_id else None,
            'reference': e.reference, 'active': e.active, 'version': e.row_version}


# ---------------------------------------------------------------- commands

def authorize(p, op, target):
    require_manager(p)


def mutate(p, op, data, request_id, target):
    handlers = {'sam_product': save_product, 'sam_rule': save_rule, 'sam_install': save_installs, 'sam_entitlement': save_entitlement,
                'sam_assign': assign, 'sam_revoke': revoke}
    if op not in handlers: s.fail('INVALID_OPERATION', '지원하지 않는 라이선스 동작입니다.', 400)
    return handlers[op](p, data, request_id, target)


def save_product(p, data, request_id, target):
    s.check_fields(data, ['publisher', 'name', 'version', 'metric', 'active', 'expected_version', 'reason'], ['publisher', 'name', 'metric', 'expected_version', 'reason'])
    if data['metric'] not in LICENSE_METRICS: s.fail('INVALID_METRIC', '측정 기준은 DEVICE 또는 USER입니다.')
    row = _get(SoftwareProduct, p, target, '제품') if target else None
    if type(data['expected_version']) is not int or data['expected_version'] != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '제품 정보가 변경되었습니다.', 409)
    publisher, name, version = s.text(data, 'publisher', 200), s.text(data, 'name', 200), s.text(data, 'version', 80, False)
    clash = SoftwareProduct.objects.filter(organization=p.organization, publisher=publisher, name=name, version=version)
    if row: clash = clash.exclude(id=row.id)
    if clash.exists(): s.fail('DUPLICATE_PRODUCT', '같은 제조사·제품·버전이 있습니다.', 409)
    if row and row.metric != data['metric'] and Entitlement.objects.filter(product=row).exists():
        s.fail('METRIC_LOCKED', '사용권이 있는 제품의 측정 기준은 바꿀 수 없습니다.', 409)
    row = row or SoftwareProduct(organization=p.organization, row_version=0)
    row.publisher, row.name, row.version, row.metric = publisher, name, version, data['metric']
    active = data.get('active', True)
    if type(active) is not bool: s.fail('INVALID_INPUT', '사용 여부를 확인하십시오.')
    row.active = active; row.row_version += 1; row.save()
    s.record(p, row, 'SOFTWARE_PRODUCT_SAVED', request_id, after={**product_data(row), 'reason': s.text(data, 'reason', 500)})
    return product_data(row), 200


def save_rule(p, data, request_id, target):
    s.check_fields(data, ['pattern', 'version_prefix', 'product_id', 'priority', 'active', 'reason'], ['pattern', 'product_id', 'reason'])
    product = _get(SoftwareProduct, p, data['product_id'], '제품')
    pattern = s.text(data, 'pattern', 200).strip()
    if len(pattern) < 2: s.fail('INVALID_RULE', '패턴은 2자 이상입니다.')
    prefix = s.text(data, 'version_prefix', 80, False)
    priority = data.get('priority', 100)
    if type(priority) is not int or not 1 <= priority <= 999: s.fail('INVALID_RULE', '우선순위는 1~999입니다.')
    active = data.get('active', True)
    if type(active) is not bool: s.fail('INVALID_RULE', '사용 여부를 확인하십시오.')
    row, _ = SoftwareRule.objects.update_or_create(organization=p.organization, pattern=pattern, version_prefix=prefix,
                                                   defaults={'product': product, 'priority': priority, 'active': active, 'created_by': p})
    changed = renormalize(p.organization)
    s.record(p, row, 'SOFTWARE_RULE_SAVED', request_id, after={'pattern': pattern, 'version_prefix': prefix, 'product': product_data(product)['label'],
                                                                 'renormalized': changed, 'reason': s.text(data, 'reason', 500)})
    return {'id': str(row.id), 'renormalized': changed}, 200


def save_installs(p, data, request_id, target):
    s.check_fields(data, ['ci_id', 'software', 'source', 'reason'], ['ci_id', 'software', 'reason'])
    from .cmdb import get_ci
    ci = get_ci(p, data['ci_id']) if s.has_permission(p, 'resource.read') or s.has_permission(p, 'cmdb.manage') else _get(ConfigurationItem, p, data['ci_id'], 'CI')
    count = record_installs(p.organization, ci, data['software'], s.text(data, 'source', 40, False) or 'MANUAL')
    s.record(p, ci, 'SOFTWARE_INSTALLS_RECORDED', request_id, after={'count': count, 'reason': s.text(data, 'reason', 500)})
    return {'ci': ci.ci_no, 'count': count}, 200


def save_entitlement(p, data, request_id, target):
    s.check_fields(data, ['product_id', 'quantity', 'starts_on', 'ends_on', 'contract_id', 'reference', 'active', 'expected_version', 'reason'],
                   ['quantity', 'starts_on', 'expected_version', 'reason'] + ([] if target else ['product_id']))
    row = _get(Entitlement, p, target, '사용권') if target else None
    if type(data['expected_version']) is not int or data['expected_version'] != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '사용권이 변경되었습니다.', 409)
    from .procurement import day
    qty = data['quantity']
    if type(qty) is not int or not 1 <= qty <= 10_000_000: s.fail('INVALID_QUANTITY', '수량은 1 이상의 정수입니다.')
    starts = day(data['starts_on']); ends = day(data['ends_on']) if data.get('ends_on') else None
    if ends and ends < starts: s.fail('INVALID_DATE', '종료일은 시작일 이후여야 합니다.')
    contract = _get(Contract, p, data['contract_id'], '계약') if data.get('contract_id') else None
    if row is None:
        row = Entitlement(organization=p.organization, product=_get(SoftwareProduct, p, data['product_id'], '제품'), created_by=p, row_version=0)
    elif data.get('product_id') and str(row.product_id) != str(data['product_id']): s.fail('IMMUTABLE_PRODUCT', '사용권의 제품은 바꿀 수 없습니다.')
    active = data.get('active', True)
    if type(active) is not bool: s.fail('INVALID_INPUT', '사용 여부를 확인하십시오.')
    used = LicenseAssignment.objects.filter(entitlement=row, revoked_at__isnull=True).count() if row.pk else 0
    if qty < used: s.fail('QUANTITY_BELOW_ASSIGNED', f'이미 할당된 {used}건보다 적게 줄일 수 없습니다. 먼저 회수하십시오.', 409)
    row.quantity, row.starts_on, row.ends_on, row.contract, row.active = qty, starts, ends, contract, active
    row.reference = s.text(data, 'reference', 120, False); row.row_version += 1; row.save()
    s.record(p, row, 'ENTITLEMENT_SAVED', request_id, after={**entitlement_data(row), 'reason': s.text(data, 'reason', 500)})
    return entitlement_data(row), 200


def assign(p, data, request_id, target):
    s.check_fields(data, ['entitlement_id', 'person_id', 'ci_id', 'reason'], ['entitlement_id', 'reason'])
    e = _get(Entitlement, p, data['entitlement_id'], '사용권')
    if not e.active or (e.ends_on and e.ends_on < timezone.localdate()): s.fail('INVALID_STATE', '유효한 사용권에만 할당할 수 있습니다.', 409)
    person = _get(Person, p, data['person_id'], '사용자') if data.get('person_id') else None
    ci = _get(ConfigurationItem, p, data['ci_id'], 'CI') if data.get('ci_id') else None
    if bool(person) == bool(ci): s.fail('INVALID_TARGET', '사용자 또는 CI 중 하나에 할당하십시오.')
    if person and (not person.active or e.product.metric != 'USER'): s.fail('INVALID_TARGET', '사용자 기준 제품의 활성 사용자에게만 할당합니다.')
    if ci and e.product.metric != 'DEVICE': s.fail('INVALID_TARGET', '장치 기준 제품만 CI에 할당합니다.')
    if LicenseAssignment.objects.filter(entitlement=e, revoked_at__isnull=True).count() >= e.quantity: s.fail('ENTITLEMENT_EXHAUSTED', '사용권 수량을 모두 할당했습니다.', 409)
    if LicenseAssignment.objects.filter(entitlement=e, revoked_at__isnull=True).filter(Q(person=person) if person else Q(ci=ci)).exists():
        s.fail('DUPLICATE_ASSIGNMENT', '이미 할당되어 있습니다.', 409)
    row = LicenseAssignment.objects.create(organization=p.organization, entitlement=e, person=person, ci=ci, assigned_by=p, reason=s.text(data, 'reason', 500))
    s.record(p, row, 'LICENSE_ASSIGNED', request_id, after={'product': product_data(e.product)['label'], 'person': str(person.id) if person else None, 'ci': ci.ci_no if ci else None})
    return {'id': str(row.id)}, 201


def revoke(p, data, request_id, target):
    s.check_fields(data, ['reason'], ['reason'])
    row = LicenseAssignment.objects.select_for_update().filter(organization=p.organization, id=s.identifier(target), revoked_at__isnull=True).first()
    if not row: s.fail('NOT_FOUND', '회수할 할당을 찾을 수 없습니다.', 404)
    revoke_row(p, row, s.text(data, 'reason', 500), request_id)
    return {'id': str(row.id), 'revoked': True}, 200


def revoke_row(p, row, reason, request_id):
    row.revoked_at = timezone.now(); row.revoked_by = p; row.save(update_fields=['revoked_at', 'revoked_by'])
    s.record(p, row, 'LICENSE_REVOKED', request_id, after={'reason': reason})


# ---------------------------------------------------------------- position

def position(org, today=None, product=None):
    today = today or timezone.localdate()
    products = SoftwareProduct.objects.filter(organization=org, active=True).order_by('publisher', 'name', 'version')
    if product: products = products.filter(id=product.id)
    result = []
    for prod in products:
        rights = Entitlement.objects.filter(product=prod, active=True, starts_on__lte=today).filter(Q(ends_on__isnull=True) | Q(ends_on__gte=today)).select_related('contract')
        entitled = rights.aggregate(total=Sum('quantity'))['total'] or 0
        assignments = LicenseAssignment.objects.filter(entitlement__product=prod, revoked_at__isnull=True)
        if prod.metric == 'DEVICE':
            installed = set(SoftwareInstall.objects.filter(product=prod, ci__status='ACTIVE').values_list('ci_id', flat=True))
            assigned = set(assignments.filter(ci__isnull=False).values_list('ci_id', flat=True))
            consumers = installed | assigned
            cis = {c.id: c.ci_no for c in ConfigurationItem.objects.filter(id__in=consumers)}
            evidence = {'installed_cis': sorted(cis[i] for i in installed if i in cis)[:EVIDENCE_LIMIT],
                        'unassigned_installs': sorted(cis[i] for i in installed - assigned if i in cis)[:EVIDENCE_LIMIT],
                        'assigned_without_install': sorted(cis[i] for i in assigned - installed if i in cis)[:EVIDENCE_LIMIT]}
            consumed = len(consumers)
        else:
            people = list(assignments.filter(person__isnull=False, person__active=True).select_related('person'))
            consumed = len(people)
            evidence = {'assigned_people': sorted(a.person.display_name for a in people)[:EVIDENCE_LIMIT],
                        'inactive_assignments': assignments.filter(person__active=False).count()}
        result.append({'product': product_data(prod), 'metric': prod.metric, 'entitled': entitled, 'consumed': consumed,
                       'position': entitled - consumed, 'status': 'SHORTFALL' if consumed > entitled else 'OK',
                       'entitlements': [entitlement_data(e) for e in rights], 'evidence': evidence})
    unmatched = SoftwareInstall.objects.filter(organization=org, product__isnull=True).values('raw_name').distinct().count()
    return {'as_of': today.isoformat(), 'products': result, 'unmatched_names': unmatched,
            'shortfall': sum(1 for r in result if r['status'] == 'SHORTFALL')}
