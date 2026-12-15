"""No-code ITSM rule tables: console page and API (ADR-030)."""
from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import itsm_rules as rules
from .sam_views import _render


@endpoint(['GET', 'POST'])
def api(request, kind=None):
    if request.method == 'POST':
        return command(request, {'priority': 'rule_priority', 'routes': 'rule_route'}.get(kind, 'rule_invalid'))
    rules.require(request.actor)
    query(request, [])
    org = request.actor.organization
    return {'priority': {k: rules.matrix(org, k) for k in rules.PROCESSES}, 'routes': rules.routes(org)}


@login_required
def page(request):
    def build(c, p):
        rules.require(p)
        org = p.organization
        c.update(matrices=[dict(process=k, label=label, rows=[dict(impact=i, label=rules.LEVELS[i], cells=row) for i, row in zip((1, 2, 3), rules.matrix(org, k))])
                           for k, label in rules.PROCESSES.items()],
                 levels=rules.LEVELS.items(), routes=rules.routes(org))
    return _render(request, 'itsm-rules.html', build)
