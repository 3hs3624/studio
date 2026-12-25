"""REST endpoints for problem, change and release management (ADR-006)."""
from .api import endpoint, command, query
from . import services as s, change_control as cc


def _listing(request, qs, serialize, scope, filters=('status',)):
    params = query(request, ['cursor', 'limit', *filters])
    for key in filters:
        if params.get(key): qs = qs.filter(**{key: params[key]})
    return s.page(request.actor, qs, params, serialize, scope)


@endpoint(['GET', 'POST'])
def problems(request):
    if request.method == 'POST': return command(request, 'prb_create')
    cc.require_staff(request.actor)
    return _listing(request, cc.problem_query(request.actor), lambda x: cc.problem_data(request.actor, x), 'problems')


@endpoint(['GET'])
def problem(request, id):
    return cc.problem_data(request.actor, cc.get_problem(request.actor, id), True)


@endpoint(['POST'])
def problem_command(request, id, action):
    ops = {'assign': 'prb_assign', 'incidents': 'prb_link', 'actions': 'prb_action'}
    if action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, ops[action], id)


@endpoint(['GET', 'POST'])
def changes(request):
    if request.method == 'POST': return command(request, 'chg_create')
    cc.require_staff(request.actor)
    return _listing(request, cc.change_query(request.actor), lambda x: cc.change_data(request.actor, x), 'changes', ('status', 'type', 'risk'))


@endpoint(['GET'])
def change(request, id):
    return cc.change_data(request.actor, cc.get_change(request.actor, id), True)


@endpoint(['POST'])
def change_command(request, id, action):
    ops = {'update': 'chg_update', 'cis': 'chg_ci', 'assign': 'chg_assign', 'actions': 'chg_action', 'decision': 'chg_decide',
           'work-orders': 'wo_create', 'ci-updates': 'wo_ci'}
    if action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, ops[action], id)


@endpoint(['GET', 'POST'])
def freezes(request, id=None):
    if request.method == 'POST': return command(request, 'chg_freeze', id)
    cc.require_staff(request.actor)
    from .models import ChangeFreeze
    return {'items': [cc.freeze_data(f) for f in ChangeFreeze.objects.filter(organization=request.actor.organization).order_by('-starts_at')[:200]]}


@endpoint(['GET', 'POST'])
def pre_approved(request, id=None):
    """The list of 단순 changes (ADR-070)."""
    if request.method == 'POST': return command(request, 'chg_allowed', id)
    cc.require_staff(request.actor)
    from . import change_rules as rules
    from .models import PreApprovedChange
    return {'items': [rules.work_data(r) for r in PreApprovedChange.objects.filter(organization=request.actor.organization).order_by('name')[:300]]}


@endpoint(['GET', 'POST'])
def releases(request):
    if request.method == 'POST': return command(request, 'rel_create')
    cc.require_staff(request.actor)
    return _listing(request, cc.release_query(request.actor), lambda x: cc.release_data(request.actor, x), 'releases')


@endpoint(['GET'])
def release(request, id):
    return cc.release_data(request.actor, cc.get_release(request.actor, id), True)


@endpoint(['POST'])
def release_command(request, id, action):
    ops = {'changes': 'rel_change', 'actions': 'rel_action'}
    if action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, ops[action], id)


# ---- change types, work orders, planned CI updates (ADR-019) ----

@endpoint(['GET'])
def work_orders(request):
    from . import change_work as cw
    qs = cw.work_query(request.actor)
    return _listing(request, qs.order_by('-created_at'), lambda x: cw.work_data(request.actor, x), 'work_orders')


@endpoint(['GET'])
def work_order(request, id):
    from . import change_work as cw
    return cw.work_data(request.actor, cw.get_work(request.actor, id), True)


@endpoint(['POST'])
def work_order_command(request, id, action):
    if action == 'pipeline-runs': return command(request, 'pl_run', id)  # ADR-027
    if action != 'actions': s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, 'wo_action', id)


@endpoint(['GET', 'POST'])
def process_variants(request, id=None):
    if request.method == 'POST': return command(request, 'vrt_save', id)
    from . import change_work as cw
    params = query(request, ['object'])
    key = params.get('object') or 'CHANGE'
    cw.ensure(request.actor.organization)
    from .models import ProcessVariant
    return {'items': [cw.variant_data(v) for v in ProcessVariant.objects.filter(organization=request.actor.organization, object_key=key).order_by('value')]}
