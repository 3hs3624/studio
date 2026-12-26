"""No-code ITSM rule tables (ADR-030).

- Priority matrix: per process (incident, service request), each impact x urgency cell maps to a priority P1~P5.
  Cells without a row use the built-in rule impact + urgency - 1, so existing organizations behave as before.
- Transfer routes: the code supports a fixed set of transfers (itsm_flow.ROUTES), because each target needs code
  to create its record. Operators can switch a supported route off and choose the source statuses in which it
  is offered, but cannot add routes the code does not support. Once the standard workflow of the source process
  is published, its stages decide (stage_actions, ADR-063) and this API only reads.
Both tables are edited by service managers on the "ITSM 규칙" console page; every change is audited.
"""
from . import services as s, tenancy
from .models import PriorityRule, TransferRoute

PROCESSES = {'INCIDENT': '장애', 'SERVICE_REQUEST': '서비스 요청'}
LEVELS = {1: '높음', 2: '보통', 3: '낮음'}


def require(p):
    if not s.manager(p): s.fail('FORBIDDEN', 'ITSM 규칙은 서비스 관리자가 설정합니다.', 403)


# ---- priority matrix ------------------------------------------------------------------------------------

def priority(org, process, impact, urgency, ticket=None):
    from .decision_tables import priority as table_priority  # an active PRIORITY decision table decides first (ADR-036)
    tenant_id = tenancy.of(ticket) if ticket is not None else tenancy.current()
    if not _own_matrix(org, process, tenant_id):  # the table is a common setting: a customer's own matrix goes before it
        level = table_priority(org, process, impact, urgency, ticket)
        if level: return level
    return matrix(org, process, tenant_id)[impact - 1][urgency - 1]


def _own_matrix(org, process, tenant_id):
    return bool(tenant_id) and PriorityRule.objects.filter(organization=org, tenant_id=tenant_id, process=process).exists()


def matrix(org, process, tenant_id=None):
    """The matrix of a customer (the one this request is about when none is named), or the common one."""
    rows = tenancy.own(PriorityRule.objects.filter(organization=org, process=process), tenant_id or tenancy.current())
    saved = {(r.impact, r.urgency): r.priority for r in rows}
    return [[saved.get((i, u), i + u - 1) for u in (1, 2, 3)] for i in (1, 2, 3)]


def lowest(org, process):
    """The least urgent priority this organization uses; a decision table may use all five (ADR-036)."""
    from .decision_tables import active_table
    if active_table(org, process, 'PRIORITY') and not _own_matrix(org, process, tenancy.current()): return 5
    return max(v for row in matrix(org, process) for v in row)


def save_matrix(p, data, request_id, target):
    require(p)
    s.check_fields(data, ['process', 'matrix', 'reason'], ['process', 'matrix', 'reason'])
    process = data['process']
    if process not in PROCESSES: s.fail('INVALID_PROCESS', '프로세스는 INCIDENT 또는 SERVICE_REQUEST입니다.')
    grid = data['matrix']
    if (not isinstance(grid, list) or len(grid) != 3 or any(not isinstance(row, list) or len(row) != 3 for row in grid)
            or any(type(v) is not int or not 1 <= v <= 5 for row in grid for v in row)):
        s.fail('INVALID_MATRIX', '우선순위 표는 영향도 3행 x 긴급도 3열, 값은 1~5입니다.')
    before = matrix(p.organization, process)
    for i in (1, 2, 3):
        for u in (1, 2, 3):
            PriorityRule.objects.update_or_create(organization=p.organization, tenant_id=tenancy.current(), process=process, impact=i, urgency=u,
                                                  defaults={'priority': grid[i - 1][u - 1], 'updated_by': p})
    s.record(p, p.organization, 'PRIORITY_MATRIX_SAVED', request_id, before={'process': process, 'matrix': before},
             after={'process': process, 'matrix': grid, 'reason': s.text(data, 'reason', 500)})
    return {'process': process, 'matrix': grid}, 200


# ---- transfer routes ------------------------------------------------------------------------------------

def _defaults():
    """(source, target) -> (possible, default) statuses."""
    from .itsm_flow import ROUTES
    from .stage_actions import SPEC
    return {(src, to): SPEC[src][to] for src, targets in ROUTES.items() for to in targets}


def route(org, source, target):
    """(active, statuses) of a supported route, or None when the code does not support it."""
    default = _defaults().get((source, target))
    if default is None: return None
    from .stage_actions import configured
    statuses = configured(org, source)[target]
    return bool(statuses), statuses


def routes(org):
    from .itsm_flow import LABELS
    out = []
    saved = {(r.source_key, r.target_key): r for r in TransferRoute.objects.filter(organization=org)}
    from .stage_actions import workflow
    managed = {src: workflow(org, src) is not None for src, _ in _defaults()}
    for (src, to), (allowed, default) in _defaults().items():
        row = saved.get((src, to))
        if managed[src]:
            active, statuses = route(org, src, to)
            out.append(dict(source=src, target=to, source_label=LABELS[src], target_label=LABELS[to], allowed_statuses=allowed, active=active,
                            from_statuses=statuses, version=row.row_version if row else 0, managed_by='WORKFLOW'))
            continue
        out.append(dict(source=src, target=to, source_label=LABELS[src], target_label=LABELS[to], allowed_statuses=allowed,
                        active=row.active if row else True, from_statuses=[x for x in row.from_statuses if x in allowed] if row else default,
                        version=row.row_version if row else 0))
    return out


def save_route(p, data, request_id, target):
    require(p)
    s.check_fields(data, ['source', 'target', 'active', 'from_statuses', 'expected_version', 'reason'],
                   ['source', 'target', 'active', 'from_statuses', 'expected_version', 'reason'])
    known = _defaults().get((data['source'], data['target']))
    if known is None: s.fail('UNSUPPORTED_ROUTE', '코드가 지원하는 이관 경로만 설정할 수 있습니다.')
    allowed, default = known
    from .stage_actions import workflow
    if workflow(p.organization, data['source']):
        s.fail('MANAGED_BY_WORKFLOW', '이관 단계는 게시된 표준 워크플로우에서 설정합니다(워크플로우 관리).', 409)
    if type(data['active']) is not bool: s.fail('INVALID_FLAG', 'active는 참/거짓입니다.')
    statuses = data['from_statuses']
    if not isinstance(statuses, list) or not statuses or any(x not in allowed for x in statuses) or len(set(statuses)) != len(statuses):
        s.fail('INVALID_STATUSES', '이관 가능 상태는 ' + ', '.join(allowed) + ' 중에서 하나 이상 고릅니다.')
    row = TransferRoute.objects.select_for_update().filter(organization=p.organization, source_key=data['source'], target_key=data['target']).first()
    if data['expected_version'] != (row.row_version if row else 0): s.fail('VERSION_CONFLICT', '다른 변경이 있습니다. 새로고침하십시오.', 409)
    before = dict(active=row.active, from_statuses=row.from_statuses) if row else dict(active=True, from_statuses=default)
    if not row: row = TransferRoute(organization=p.organization, source_key=data['source'], target_key=data['target'], row_version=0)
    row.active, row.from_statuses, row.updated_by = data['active'], [x for x in allowed if x in statuses], p
    row.row_version += 1
    row.save()
    s.record(p, row, 'TRANSFER_ROUTE_SAVED', request_id, before=before,
             after=dict(active=row.active, from_statuses=row.from_statuses, reason=s.text(data, 'reason', 500)))
    return next(r for r in routes(p.organization) if r['source'] == row.source_key and r['target'] == row.target_key), 200


OPS = {'rule_priority': save_matrix, 'rule_route': save_route}


def authorize(p, op, target):
    if op not in OPS: s.fail('INVALID_OPERATION', '지원하지 않는 동작입니다.', 400)
    require(p)


def replay(p, op, data, result, target):
    require(p)
    return result


def mutate(p, op, data, request_id, target):
    return OPS[op](p, data, request_id, target)
