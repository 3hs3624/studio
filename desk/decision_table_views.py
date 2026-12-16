"""Decision tables: console pages and API (ADR-036)."""
import json

from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import decision_tables as dt, services as s
from .models import Group
from .sam_views import _render


@endpoint(['GET', 'POST', 'PATCH'])
def api(request, id=None):
    if request.method == 'POST' and id is None:
        return command(request, 'dt_create')
    if request.method == 'PATCH' and id is not None:
        return command(request, 'dt_update', str(id))
    if request.method != 'GET':
        s.fail('METHOD_NOT_ALLOWED', '허용되지 않은 메서드입니다.', 405)
    dt.require(request.actor)
    query(request, [])
    if id is None:
        return {'items': dt.listing(request.actor.organization), 'purposes': {k: dict(label=v[0], objects=list(v[1])) for k, v in dt.PURPOSES.items()},
                'strategies': dt.STRATEGIES}
    return dt.data(dt.get(request.actor, id))


@endpoint(['POST'])
def import_api(request):
    return command(request, 'dt_import')


@endpoint(['GET'])
def simulate(request, id):
    dt.require(request.actor)
    params = query(request, ['record'])
    if not params.get('record'): s.fail('INVALID_QUERY', '시험할 기록(record)을 지정하십시오.', 400)
    return dt.simulate(request.actor, dt.get(request.actor, id), params['record'])


@login_required
def page(request, id=None):
    def build(c, p):
        dt.require(p)
        org = p.organization
        c.update(purposes=[dict(key=k, label=v[0], objects=list(v[1])) for k, v in dt.PURPOSES.items()],
                 strategies=dt.STRATEGIES.items())
        if id is None:
            c.update(tables=dt.listing(org))
            return
        table = dt.get(p, id)
        item = dt.data(table)
        c.update(table=item, rows_json=json.dumps(table.rows, ensure_ascii=False, indent=2),
                 inputs=dt.fields(org, table.object_key, table.purpose),
                 groups=Group.objects.filter(organization=org, active=True).order_by('name'))
    return _render(request, 'decision-table-detail.html' if id else 'decision-tables.html', build)
