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
    ops = {'update': 'chg_update', 'cis': 'chg_ci', 'assign': 'chg_assign', 'actions': 'chg_action', 'decision': 'chg_decide'}
    if action not in ops: s.fail('NOT_FOUND', '지원하지 않는 작업입니다.', 404)
    return command(request, ops[action], id)


@endpoint(['GET', 'POST'])
def freezes(request, id=None):
    if request.method == 'POST': return command(request, 'chg_freeze', id)
    cc.require_staff(request.actor)
    from .models import ChangeFreeze
    return {'items': [cc.freeze_data(f) for f in ChangeFreeze.objects.filter(organization=request.actor.organization).order_by('-starts_at')[:200]]}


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
