"""Integration operations console: page and API (ADR-033)."""
from django.contrib.auth.decorators import login_required

from .api import endpoint, command, query
from . import integration_health as health
from .sam_views import _render


def _jsonable(rows):
    return [{k: (v.isoformat() if hasattr(v, 'isoformat') else v) for k, v in r.items()} for r in rows]


@endpoint(['GET', 'POST'])
def api(request, kind=None):
    if request.method == 'POST':
        return command(request, {'retry': 'ih_retry'}.get(kind, 'ih_invalid'))
    query(request, [])
    rows = health.overview(request.actor)
    return {'summary': health.summary(rows), 'connections': _jsonable(rows), 'failures': _jsonable(health.failures(request.actor))}


@login_required
def page(request):
    def build(c, p):
        rows = health.overview(p)
        c.update(connections=rows, summary=[dict(key=k, label=label, count=health.summary(rows)[k]) for k, label in health.STATES.items()],
                 failures=health.failures(p))
    return _render(request, 'integration-health.html', build)
