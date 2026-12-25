"""Console page and API of 보관과 파기 (ADR-078)."""
from django.contrib.auth.decorators import login_required

from . import retention as r, services as s
from .api import command, endpoint, query
from .models import DestructionBatch, RetentionHold
from .permissions import require
from .sam_views import _render

SHOWN = 200


def _batches(p): return DestructionBatch.objects.filter(organization=p.organization).select_related('first_by', 'second_by').order_by('-month')


def _overview(p):
    from .policies import text_of, values
    require(p, 'retention.manage')
    given = values(p.organization, 'record.retention')
    return dict(policy=text_of('record.retention', given), on=given['use'] == 'ON', batches=[r.data(p, x) for x in _batches(p)[:24]],
                holds=[r.hold_data(x) for x in RetentionHold.objects.filter(organization=p.organization).select_related('created_by').order_by('released_at', '-created_at')[:SHOWN]])


@endpoint(['GET'])
def api(request):
    query(request, [])
    return _overview(request.actor)


@endpoint(['POST'])
def holds(request): return command(request, 'ret_hold')


@endpoint(['POST'])
def release(request, id): return command(request, 'ret_release', id)


@endpoint(['GET', 'POST'])
def act(request, id, action):
    if request.method == 'POST': return command(request, {'confirm': 'ret_confirm', 'cancel': 'ret_cancel'}.get(action, 'ret_invalid'), id)
    require(request.actor, 'retention.manage')
    row = _batches(request.actor).filter(id=id).first()
    if not row or action != 'items': s.fail('NOT_FOUND', '파기 목록을 찾을 수 없습니다.', 404)
    return s.page(request.actor, row.items.all(), query(request, ['limit', 'cursor']), r.item_data, f'destruction:{id}')


@login_required
def page(request): return _render(request, 'retention.html', lambda c, p: c.update(_overview(p)))


@login_required
def batch(request, id):
    def build(c, p):
        require(p, 'retention.manage')
        row = _batches(p).filter(id=id).first()
        if not row: s.fail('NOT_FOUND', '파기 목록을 찾을 수 없습니다.', 404)
        c.update(b=r.data(p, row), batch=row, rows=[dict(r.item_data(x), ended=x.ended_at) for x in row.items.order_by('ended_at')[:SHOWN]], shown=SHOWN)
    return _render(request, 'retention-batch.html', build)
